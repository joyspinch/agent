"""Verify induced list-prefix methods across CLI processes with Python -I -B."""

import argparse
import ast
import importlib.util
from itertools import zip_longest
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

PREFIX_PATH = Path(__file__).with_name("test_list_prefix_method.py").resolve()
prefix_spec = importlib.util.spec_from_file_location("list_prefix_method_harness", PREFIX_PATH)
prefix = importlib.util.module_from_spec(prefix_spec)
prefix_spec.loader.exec_module(prefix)
occurrence = prefix.occurrence
legacy = occurrence.legacy

LOW, HIGH, LIMIT = legacy.MIN_VALUE, legacy.MAX_VALUE, legacy.MAX_ITEMS
BYTES_PER_BIT = 2048 // 8


def requirement(minimum, maximum, max_items, budget, *, filter_code=0, output=0, target=0):
    return {
        "filter": filter_code, "output": output, "target": target,
        "maxItems": max_items, "workspaceBytes": budget,
        "frequency": {"scope": "prefix", "minimum": minimum, "maximum": maximum},
    }


def manifest(bits):
    return {**prefix.manifest(3), "schemaVersion": 2, "counterBits": bits}


def expected_plan(spec, bits):
    interval = spec["frequency"]
    cap = interval["maximum"] + 1 if interval["maximum"] < spec["maxItems"] else interval["minimum"]
    counter = "scan" if bits is None else "byte-table" if bits == 8 else "packed-table"
    frequency = {**interval, "saturation": cap, "counter": counter}
    if counter == "packed-table":
        frequency["counterBits"] = bits
    return {**spec, "algorithm": 3, "frequency": frequency}


def expected_execution(plan, values, bits):
    # The oracle groups original positions and slices exact ranks, without any counter saturation.
    items = occurrence.prefix_items(plan, values)
    payload = 0 if bits is None else BYTES_PER_BIT * bits
    expected = {"items": [] if plan["output"] else items, "count": len(items), "workspaceBytes": payload}
    if bits is not None:
        expected["work"] = payload + sum(map(legacy.PREDICATES[plan["filter"]], values))
    elif not values:
        expected["work"] = 0
    return expected


def interleave(*groups):
    """Exercise neighboring slots with different update schedules."""
    return [value for row in zip_longest(*([value] * count for value, count in groups))
            for value in row if value is not None]


def python_ast(source, plan):
    interval = plan["frequency"]
    if interval["counter"] != "packed-table":
        return occurrence.python_ast(source, plan)
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    bits = interval["counterBits"]
    count_only = plan["output"]
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = [f"        if {rejection}:", "            continue"] if rejection else []
    lines = [
        "def solve(values):",
        f"    if type(values) is not list or len(values) > {plan['maxItems']}:",
        '        raise ValueError("Expected a list within the item limit")',
        "    for value in values:",
        f"        if type(value) is not int or value < {LOW} or value > {HIGH}:",
        '            raise ValueError("List item is outside the integer domain")',
        "    count = 0" if count_only else "    result = []",
        f"    frequencies = bytearray({BYTES_PER_BIT * bits})",
        "    for value in values:",
        *filter_lines,
        f"        bit = (value + {-LOW}) * {bits}",
        "        offset = bit // 8",
        "        shift = bit % 8",
        f"        width = shift + {bits}",
        "        window = frequencies[offset]",
        "        if width > 8:",
        "            window |= frequencies[offset + 1] << 8",
        "        if width > 16:",
        "            window |= frequencies[offset + 2] << 16",
        f"        occurrences = (window >> shift) & {(1 << bits) - 1}",
        f"        if occurrences < {interval['saturation']}:",
        "            occurrences += 1",
        "            window += 1 << shift",
        "            frequencies[offset] = window & 255",
        "            if width > 8:",
        "                frequencies[offset + 1] = (window >> 8) & 255",
        "            if width > 16:",
        "                frequencies[offset + 2] = (window >> 16) & 255",
        f"        if occurrences < {interval['minimum']} or occurrences > {interval['maximum']}:",
        "            continue",
        "        count += 1" if count_only else "        result.append(value)",
        "    return count" if count_only else "    return result",
    ]
    actual = ast.parse(source, filename="<generated-packed-prefix-python>")
    expected = ast.parse("\n".join(lines))
    legacy.require(ast.dump(actual) == ast.dump(expected), "generated Python differs from the packed-prefix AST")
    return actual


def zan_source(source, plan):
    interval = plan["frequency"]
    if interval["counter"] != "packed-table":
        return occurrence.zan_source(source, plan)
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Zan export length")
    bits = interval["counterBits"]
    count_only = plan["output"]
    imports = "using System;\n" if count_only else "using System;\nusing System.Collections.Generic;\n"
    forward = "        for (int i = 0; i < values.Length; i = i + 1) {"
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = [f"            if ({rejection}) {{", "                continue;", "            }"] if rejection else []
    lines = [
        "public class ListSolution {",
        f"    public static {'int' if count_only else 'int[]'} Solve(int[] values) {{",
        f"        if (values == null || values.Length > {plan['maxItems']}) {{",
        '            throw new ArgumentException("Expected an array within the item limit");',
        "        }",
        forward,
        "            int value = values[i];",
        f"            if (value < {LOW} || value > {HIGH}) {{",
        '                throw new ArgumentException("List item is outside the integer domain");',
        "            }",
        "        }",
        "",
        "        int count = 0;" if count_only else "        List<int> result = new List<int>();",
        f"        byte[] frequencies = new byte[{BYTES_PER_BIT * bits}];",
        forward,
        "            int value = values[i];",
        *filter_lines,
        f"            int bit = (value + {-LOW}) * {bits};",
        "            int offset = bit / 8;",
        "            int shift = bit % 8;",
        f"            int width = shift + {bits};",
        "            int window = frequencies[offset] & 255;",
        "            if (width > 8) {",
        "                window = window | ((frequencies[offset + 1] & 255) << 8);",
        "            }",
        "            if (width > 16) {",
        "                window = window | ((frequencies[offset + 2] & 255) << 16);",
        "            }",
        f"            int occurrences = (window >> shift) & {(1 << bits) - 1};",
        f"            if (occurrences < {interval['saturation']}) {{",
        "                occurrences = occurrences + 1;",
        "                window = window + (1 << shift);",
        "                frequencies[offset] = (byte)(window & 255);",
        "                if (width > 8) {",
        "                    frequencies[offset + 1] = (byte)((window >> 8) & 255);",
        "                }",
        "                if (width > 16) {",
        "                    frequencies[offset + 2] = (byte)((window >> 16) & 255);",
        "                }",
        "            }",
        f"            if (occurrences < {interval['minimum']} || occurrences > {interval['maximum']}) {{",
        "                continue;",
        "            }",
        "            count = count + 1;" if count_only else "            result.Add(value);",
        "        }",
        "        return count;" if count_only else "        return result.ToArray();",
        "    }",
        "}",
        "",
    ]
    body = "\n".join(lines)
    legacy.require(source == imports + "\n" + body, "generated Zan differs from the packed-prefix source")
    return imports, body


class ListPrefixInductionTests(unittest.TestCase):
    assert_exact = prefix.ListPrefixMethodTests.assert_exact
    run_child = prefix.ListPrefixMethodTests.run_child
    run_agent = prefix.ListPrefixMethodTests.run_agent
    assert_error = prefix.ListPrefixMethodTests.assert_error
    assert_response = prefix.ListPrefixMethodTests.assert_response
    assert_published = prefix.ListPrefixMethodTests.assert_published
    publish = prefix.ListPrefixMethodTests.publish
    solve = prefix.ListPrefixMethodTests.solve
    verify_python_exports = occurrence.ListOccurrenceTests.verify_python_exports
    verify_zan_exports = occurrence.ListOccurrenceTests.verify_zan_exports

    @classmethod
    def setUpClass(cls):
        cls.version = legacy.load_json(cls.checkpoint)["version"]

    def induce(self, label, seed, *, bits=None, output=None, version=3):
        spec_path = self.directory / f"{label}-seed.json"
        if isinstance(seed, str):
            spec_path.write_text(seed, encoding="utf-8")
        else:
            legacy.write_json(spec_path, seed)
        if output is None:
            output = self.directory / f"{label}-method.json"
        original_seed = spec_path.read_bytes()
        original_output = output.read_bytes() if output.exists() else None
        flags = {3: (), 4: ("--actual-length",), 5: ("--reuse-adjacent",)}[version]
        child = self.run_agent(label, "list-method-induce", spec_path, output, *flags)
        self.assertEqual(spec_path.read_bytes(), original_seed, f"{label}: seed changed")
        if bits is None:
            self.assert_error(child, label)
            if original_output is None:
                self.assertFalse(output.exists(), f"{label}: failed induction published a snapshot")
            else:
                self.assertEqual(output.read_bytes(), original_output, f"{label}: previous snapshot changed")
            return None
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertEqual(child.returncode, 0, diagnostics)
        self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
        expected = {**manifest(bits), "schemaVersion": version - 1, "version": version}
        self.assert_exact(legacy.load_json(output), expected, label)
        return output

    def request(self, label, spec, values):
        path = self.directory / f"{label}-request.json"
        legacy.write_json(path, {"requirement": spec, "values": values})
        return path

    def check_solution(self, label, method, spec, values, *, bits=None, method_version=3, request=None):
        if request is None:
            request = self.request(label, spec, values)
        plan = expected_plan(spec, bits)
        expected = {
            "status": 0, "detail": "", "version": self.version, "methodVersion": method_version,
            "plan": plan, "execution": expected_execution(plan, values, bits),
        }
        response = self.assert_response(self.solve(label, request, method), expected, label)
        if method_version == 5 and bits is None:
            validator = occurrence.zan_source if plan["target"] else occurrence.python_ast
            validator(response["source"], plan, adjacent=True)
        else:
            (zan_source if plan["target"] else python_ast)(response["source"], plan)
        return response

    def test_induced_widths_and_exports(self):
        first = [LOW, LOW + 1, LOW, LOW + 1, HIGH - 1, HIGH, HIGH - 1, HIGH, 0, 0]
        self.assert_exact(occurrence.prefix_items(requirement(2, 2, 41, 768), first),
                          [LOW, LOW + 1, HIGH - 1, HIGH, 0], "rank oracle control")
        three = interleave((LOW, 5), (LOW + 1, 4), (LOW + 2, 9), (LOW + 3, 6),
                           (0, 3), (1, 4), (HIGH - 1, 2), (HIGH, 8))
        nine = interleave((LOW, 514), (LOW + 1, 3), (0, 2), (HIGH - 1, 3), (HIGH, 510))
        # The HIGH - 2 counter starts at bit seven and needs a third byte above rank 511.
        eleven = interleave((HIGH - 3, 6), (HIGH - 2, 1027), (HIGH - 1, 5), (HIGH, 11))
        cases = (
            (1, requirement(1, 25, 25, 256), first + [LOW, HIGH] * 7 + [0]),
            (3, requirement(5, 6, 41, 768), three),
            (8, requirement(253, 254, 256, 2048), [HIGH] * 256),
            (9, requirement(255, 510, len(nine), 2304, output=1), nine),
            (11, requirement(1023, 1024, len(eleven), 2816), eleven),
            (12, requirement(LIMIT, LIMIT, LIMIT, 3072), [HIGH] * LIMIT),
        )
        exports = {0: [], 1: []}
        for bits, spec, values in cases:
            with self.subTest(bits=bits):
                label = f"width-{bits}"
                method = self.induce(f"induce-{label}", spec, bits=bits)
                samples = [values, []]
                if bits == 12:
                    edge = values[:-1]
                    self.check_solution(f"{label}-shorter", method, spec, edge, bits=bits)
                    samples.append(edge)
                if bits == 3:
                    self.check_solution(f"{label}-empty", method, spec, [], bits=bits)
                requests = [(label, spec, samples)]
                if bits == 3:
                    requests.append((f"{label}-zan", {**spec, "target": 1, "filter": 3}, samples))
                if bits == 11:
                    adjacent = interleave((LOW, 2), (LOW + 1, 5), (LOW + 2, 7), (LOW + 3, 4),
                                          (LOW + 4, 3), (LOW + 5, 6), (LOW + 6, 3), (LOW + 7, 8))
                    requests.extend((
                        (f"{label}-zan", {**spec, "target": 1, "output": 1}, samples),
                        (f"{label}-reuse", requirement(2, 4, 100, 2816), [adjacent, []]),
                    ))
                for export_label, requested, examples in requests:
                    response = self.check_solution(export_label, method, requested, examples[0], bits=bits)
                    exports[requested["target"]].append({"label": export_label, "plan": response["plan"],
                                                          "source": response["source"], "values": examples})
        self.report = {"pythonExports": 0, "zanExports": 0, "zanVerification": {}}
        with patch.multiple(occurrence.frequency, python_ast=python_ast, zan_source=zan_source,
                            export_examples=occurrence.export_examples):
            self.verify_python_exports(exports[0])
            if self.compile_zan:
                self.verify_zan_exports(exports[1])

    def test_reuse_and_fallback(self):
        spec = requirement(5, 6, 41, 768)
        method = self.induce("induce-reusable", spec, bits=3)
        wide_spec = requirement(LIMIT, LIMIT, LIMIT, 3072)
        wide = self.induce("induce-wide", wide_spec, bits=12)
        values = [LOW, LOW, 0, 1, HIGH, HIGH, 0, 1, 1] * 3
        for label, candidate, requested, bits in (
            ("lower-saturation", method, requirement(1, 41, 41, 768, filter_code=1, output=1), 3),
            ("over-width", method, requirement(7, 7, 66, 2048), None),
            ("under-budget", method, requirement(1, 41, 41, 767), None),
            ("unprofitable", method, requirement(1, 40, 40, 768), None),
            ("unreachable-minimum", wide, requirement(101, 101, 100, 3072), None),
        ):
            with self.subTest(case=label):
                self.check_solution(label, candidate, requested, values, bits=bits)

        for label, values in (("below-domain", [LOW - 1]), ("above-domain", [HIGH + 1]),
                              ("above-item-limit", [0] * 42)):
            with self.subTest(case=label):
                requested = {**spec, "filter": 1}
                self.solve(label, self.request(label, requested, values), method, error=True)

    def test_legacy_snapshots_and_rollback(self):
        seed = requirement(2, 3, 66, 2048)
        induced = self.induce("induce-rollback", seed, bits=3)
        scan = self.directory / "rollback-scan-method.json"
        adaptive = self.directory / "rollback-adaptive-method.json"
        self.publish("publish-rollback-scan", "scan", 1, scan)
        self.publish("publish-rollback-adaptive", "adaptive", 2, adaptive)
        values = [HIGH, LOW, LOW, HIGH, HIGH, LOW, HIGH, LOW, 0, 0]
        request = self.request("rollback", seed, values)
        scan_before = self.check_solution("scan-before", scan, seed, values, method_version=1, request=request)
        self.check_solution("adaptive-legacy", adaptive, seed, values, bits=8, method_version=2, request=request)
        induced_before = self.check_solution("induced-before", induced, seed, values, bits=3, request=request)
        self.induce("replace-induced", requirement(255, 510, 511, 2304), output=induced)
        after = self.check_solution("induced-after", induced, seed, values, bits=3, request=request)
        self.assert_exact(after, induced_before, "failed publication preserved the induced method")
        scan_after = self.check_solution("scan-after", scan, seed, values, method_version=1, request=request)
        self.assert_exact(scan_after, scan_before, "rollback restored the legacy scan response")

        text_case = {**prefix.TEXT_CASE, "budget": 768}
        text_path = self.directory / "induced-text-request.json"
        legacy.write_json(text_path, {"text": occurrence.frequency.request_text(text_case), "values": values})
        self.check_solution("induced-text", induced, requirement(2, 2, 66, 768), values, bits=3, request=text_path)
        whole = {**text_case, "text": "Keep values that occur exactly twice"}
        legacy.write_json(text_path, {"text": occurrence.frequency.request_text(whole), "values": values})
        self.solve("reject-whole", text_path, induced, error=True)

    def test_actual_length_snapshot_and_exports(self):
        seed = requirement(2, 3, 384, 768)
        legacy_method = self.induce("length-declared", seed, bits=3)
        actual_method = self.induce("length-actual", seed, bits=3, version=4)
        short = [HIGH, LOW, LOW, HIGH, HIGH, LOW, HIGH, LOW]
        long = short * 11
        request = self.request("length-rollback", seed, short)
        before = self.check_solution("length-before", legacy_method, seed, short, bits=3, request=request)
        self.check_solution("length-short", actual_method, seed, short, method_version=4, request=request)
        after = self.check_solution("length-after", legacy_method, seed, short, bits=3, request=request)
        self.assert_exact(after, before, "rollback preserved the declared-length response")
        self.check_solution("length-empty", actual_method, seed, [], method_version=4)
        self.check_solution("length-low-budget", actual_method, {**seed, "workspaceBytes": 767}, long,
                            method_version=4)
        wider = requirement(2, 7, 384, 768, output=1)
        self.check_solution("length-declared-saturation", actual_method, wider, long, method_version=4)
        over_limit = self.request("length-over-limit", {**seed, "maxItems": 6}, short)
        self.solve("length-reject-over-limit", over_limit, actual_method, error=True)
        self.induce("length-replace", seed, output=actual_method, version=4)
        self.induce("length-impossible-seed", {**seed, "maxItems": 40}, version=4)
        invalid_flag_output = self.directory / "length-invalid-flag-method.json"
        child = self.run_agent("length-invalid-flag", "list-method-induce", self.directory / "length-actual-seed.json",
                               invalid_flag_output, "--unknown")
        self.assert_error(child, "length-invalid-flag")
        self.assertFalse(invalid_flag_output.exists())

        self.report = {"pythonExports": 0, "zanExports": 0, "zanVerification": {}}
        with patch.multiple(occurrence.frequency, python_ast=python_ast, zan_source=zan_source,
                            export_examples=occurrence.export_examples):
            for target in (0, 1):
                exports = []
                for name, values, bits in (("scan", short, None), ("packed", long, 3)):
                    label = f"length-export-{target}-{name}"
                    spec = {**seed, "target": target}
                    response = self.check_solution(label, actual_method, spec, values, bits=bits, method_version=4)
                    exports.append({"label": label, "plan": response["plan"], "source": response["source"],
                                    "values": [[], short, long, short * 48]})
                if target == 0:
                    self.verify_python_exports(exports)
                elif self.compile_zan:
                    self.verify_zan_exports(exports)

    def test_adjacent_scan_snapshot_and_exports(self):
        seed = requirement(2, 3, 384, 768)
        old = self.induce("adjacent-v4", seed, bits=3, version=4)
        new = self.induce("adjacent-v5", seed, bits=3, version=5)
        values = [LOW, LOW, LOW, LOW, HIGH, HIGH, LOW, LOW]
        request = self.request("adjacent-rollback", seed, values)
        before = self.check_solution("adjacent-before", old, seed, values, method_version=4, request=request)
        after = self.check_solution("adjacent-new", new, seed, values, method_version=5, request=request)
        self.assertEqual(after["execution"]["work"], 14)
        self.assertLess(after["execution"]["work"], before["execution"]["work"])
        rollback = self.check_solution("adjacent-after", old, seed, values, method_version=4, request=request)
        self.assert_exact(rollback, before, "v4 rollback response")
        self.check_solution("adjacent-table", new, seed, values * 12, bits=3, method_version=5)
        saturated = requirement(1, 384, 384, 0)
        zero_work = self.check_solution("adjacent-cap-one", new, saturated, values, method_version=5)
        self.assertEqual(zero_work["execution"]["work"], 0)
        self.induce("adjacent-replace", seed, output=new, version=5)

        self.report = {"pythonExports": 0, "zanExports": 0, "zanVerification": {}}
        for target in (0, 1):
            exports = []
            for output in (0, 1):
                label = f"adjacent-export-{target}-{output}"
                spec = requirement(9, 11, 384, 0, filter_code=3, output=output, target=target)
                response = self.check_solution(label, new, spec, values, method_version=5)
                self.assertEqual(response["execution"]["work"], 0)
                samples = [[], values, [LOW] * 9, values * 12, values * 48]
                exports.append({"label": label, "plan": response["plan"], "source": response["source"],
                                "values": samples})
            with patch.multiple(occurrence.frequency,
                                python_ast=lambda source, plan: occurrence.python_ast(source, plan, adjacent=True),
                                zan_source=lambda source, plan: occurrence.zan_source(source, plan, adjacent=True),
                                export_examples=occurrence.export_examples):
                if target == 0:
                    self.verify_python_exports(exports)
                elif self.compile_zan:
                    self.verify_zan_exports(exports)

    def test_rejects_malformed_or_unprofitable_seeds(self):
        valid = requirement(5, 6, 41, 768)
        interval = valid["frequency"]
        encoded = json.dumps(valid)
        for label, seed in (
            ("seed-below-budget", {**valid, "workspaceBytes": 767}),
            ("seed-cost-loss", {**valid, "maxItems": 40}),
            ("seed-rank-unreachable", requirement(101, 101, 100, 3072)),
            ("seed-values-field", {**valid, "values": []}),
            ("seed-solve-wrapper", {"requirement": valid, "values": []}),
            ("seed-wrong-scope", {**valid, "frequency": {**interval, "scope": "whole"}}),
            ("seed-reversed-ranks", {**valid, "frequency": {**interval, "minimum": 7}}),
            ("seed-fractional-rank", {**valid, "frequency": {**interval, "maximum": 6.5}}),
            ("seed-missing-budget", {key: value for key, value in valid.items() if key != "workspaceBytes"}),
            ("seed-duplicate-key", encoded[:-2] + ', "maximum": 6}}'),
            ("seed-truncated", encoded[:-1]),
        ):
            with self.subTest(case=label):
                self.induce(label, seed)

    def test_rejects_malformed_induced_snapshots(self):
        request = self.request("snapshot-validation", requirement(5, 6, 41, 768), [])
        valid = manifest(3)
        encoded = json.dumps(valid)
        for label, contents in (
            ("schema-one-v3", prefix.manifest(3)),
            ("schema-two-v2", {**valid, "version": 2}),
            ("unknown-schema", {**valid, "schemaVersion": 5}),
            ("schema-four-v4", {**valid, "schemaVersion": 4, "version": 4}),
            ("schema-four-v5-invalid-width", {**valid, "schemaVersion": 4, "version": 5, "counterBits": 13}),
            ("schema-three-v3", {**valid, "schemaVersion": 3}),
            ("schema-two-v4", {**valid, "version": 4}),
            ("schema-three-invalid-version", {**valid, "schemaVersion": 3, "version": 5}),
            ("schema-three-invalid-width", {**valid, "schemaVersion": 3, "version": 4, "counterBits": 0}),
            ("unknown-architecture", {**valid, "architecture": "other"}),
            ("missing-width", {key: value for key, value in valid.items() if key != "counterBits"}),
            ("zero-width", {**valid, "counterBits": 0}),
            ("too-wide", {**valid, "counterBits": 13}),
            ("boolean-width", {**valid, "counterBits": True}),
            ("fractional-width", {**valid, "counterBits": 3.5}),
            ("extra-field", {**valid, "extra": 0}),
            ("duplicate-width", encoded[:-1] + ', "counterBits": 3}'),
            ("truncated-snapshot", encoded[:-1]),
        ):
            with self.subTest(case=label):
                method = self.directory / f"{label}-method.json"
                if isinstance(contents, str):
                    method.write_text(contents, encoding="utf-8")
                else:
                    legacy.write_json(method, contents)
                self.solve(label, request, method, error=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--compile-zan", action="store_true", help="verify generated Zan through the shared SDK gate")
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    tests = ListPrefixInductionTests
    tests.exe, tests.checkpoint = arguments.exe.resolve(), arguments.checkpoint.resolve()
    for path in (tests.exe, tests.checkpoint):
        if not path.is_file():
            parser.error(f"required file does not exist: {path}")
    tests.compile_zan = arguments.compile_zan
    if tests.compile_zan:
        tests.sdk = legacy.PROJECT.parent / "zan-lang"
        tests.pwsh = shutil.which("pwsh")
        if tests.pwsh is None or not (tests.sdk / "scripts" / "build_gate.ps1").is_file():
            parser.error("--compile-zan requires PowerShell 7 and the current Zan SDK")
    scratch_root = legacy.PROJECT / "_scratch"
    scratch_root.mkdir(exist_ok=True)
    test_directory = tempfile.mkdtemp(prefix="list-prefix-induction-", dir=scratch_root)
    tests.directory = Path(test_directory)
    result = unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2, exit=False).result
    if result.wasSuccessful():
        shutil.rmtree(tests.directory)
        return 0
    failures = "\n".join(f"{test}\n{traceback}" for test, traceback in (*result.failures, *result.errors))
    (tests.directory / "failures.log").write_text(f"{result}\n{failures}", encoding="utf-8")
    print(f"Retained verifier inputs, outputs and subprocess logs in {tests.directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
