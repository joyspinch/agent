"""Verify frozen list compositions and legacy list-solve results with Python -I -B."""

import argparse
import ast
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

VERIFIER = Path(__file__).with_name("test_list_learning_active.py").resolve()
spec = importlib.util.spec_from_file_location("list_active_verifier", VERIFIER)
active = importlib.util.module_from_spec(spec)
spec.loader.exec_module(active)
legacy = active.legacy
FIXTURES = legacy.PROJECT / "config" / "list-semantics.json"
PREDICATES = (*legacy.PREDICATES, lambda value: value <= 0, lambda value: value == 0,
              lambda value: value != 0, lambda value: False)
REJECTIONS = ("value > 0", "value != 0", "value == 0")


def execution(plan, values):
    """Use the extrema of each accepted value's positions to derive order and work."""
    legacy.require(legacy.valid_values(values, plan["maxItems"]), "values exceed the list contract")
    positions = {}
    predicate = PREDICATES[plan["filter"]]
    for index, value in enumerate(values):
        if predicate(value):
            positions.setdefault(value, []).append(index)
    last = plan.get("occurrence") == 1
    boundary = {value: occurrences[-1 if last else 0] for value, occurrences in positions.items()}
    distinct = len(boundary)
    accepted = sum(map(len, positions.values()))
    algorithm = plan["algorithm"]
    bitmap = algorithm == 1 or (algorithm == 2 and distinct > 1)
    if algorithm == 0:
        if last:
            work = sum(min(len(values) - 1 - index, len(values) - boundary[value])
                       for value, occurrences in positions.items() for index in occurrences)
        else:
            work = sum(min(index, boundary[value] + 1)
                       for value, occurrences in positions.items() for index in occurrences)
    elif bitmap:
        work = legacy.BITMAP_WORDS + accepted + int(algorithm == 2)
    else:
        work = max(0, accepted - 1)
    if last and not plan["output"]:
        work += distinct // 2
    return {
        "items": [] if plan["output"] else sorted(boundary, key=boundary.__getitem__),
        "count": distinct,
        "work": work,
        "workspaceBytes": legacy.BITMAP_BYTES if bitmap else 0,
    }


def reference_result(case, values, checkpoint):
    plan = case.get("plan")
    if plan is not None:
        choice = checkpoint["choices"][legacy.bucket(plan["maxItems"])]
        plan = {**plan, "algorithm": choice if plan["workspaceBytes"] >= legacy.BITMAP_BYTES else 0}
    return {
        "status": case.get("status", 0),
        "detail": case.get("detail", ""),
        "version": checkpoint["version"],
        "plan": plan,
        "execution": None if plan is None else execution(plan, values),
    }


def replace_block(source, block, replacement):
    legacy.require(source.count(block) == 1, f"expected one generated block {block!r}")
    return source.replace(block, replacement, 1)


def python_ast(source, plan):
    """Match the additional blocks exactly, then allowlist the full normalized AST."""
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    normalized = source
    if plan.get("occurrence"):
        if plan["algorithm"]:
            normalized = replace_block(normalized, "    for value in reversed(values):\n", "    for value in values:\n")
        else:
            normalized = replace_block(normalized,
                "    for i in range(len(values) - 1, -1, -1):\n        value = values[i]\n",
                "    for i, value in enumerate(values):\n")
            normalized = replace_block(normalized,
                "        j = len(values) - 1\n        while j > i and values[j] != value:\n"
                "            j -= 1\n        if j > i:\n            continue\n",
                "        j = 0\n        while j < i and values[j] != value:\n"
                "            j += 1\n        if j < i:\n            continue\n")
        if not plan["output"]:
            normalized = replace_block(normalized, "    result.reverse()\n    return result\n", "    return result\n")
    if plan["filter"] >= 4:
        rejection = (*REJECTIONS, "True")[plan["filter"] - 4]
        normalized = replace_block(normalized, f"        if {rejection}:\n            continue\n", "")
        plan = {**plan, "filter": 0}
    active.python_ast(normalized, plan)
    return ast.parse(source, filename="<generated-list-semantics-python>")


def zan_source(source, plan):
    """Match new generated blocks and reuse the existing complete Zan allowlist."""
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Zan export length")
    normalized = source
    if plan.get("occurrence"):
        normalized = replace_block(normalized,
            "        for (int i = values.Length - 1; i >= 0; i = i - 1) {\n",
            "        for (int i = 0; i < values.Length; i = i + 1) {\n")
        if not plan["algorithm"]:
            normalized = replace_block(normalized,
                "            int j = values.Length - 1;\n            while (j > i && values[j] != value) {\n"
                "                j = j - 1;\n            }\n            if (j > i) {\n                continue;\n            }\n",
                "            int j = 0;\n            while (j < i && values[j] != value) {\n"
                "                j = j + 1;\n            }\n            if (j < i) {\n                continue;\n            }\n")
        if not plan["output"]:
            normalized = replace_block(normalized,
                "        result.Reverse();\n        return result.ToArray();\n", "        return result.ToArray();\n")
    if plan["filter"] >= 4:
        rejection = (*REJECTIONS, "true")[plan["filter"] - 4]
        normalized = replace_block(normalized, f"            if ({rejection}) {{\n                continue;\n            }}\n", "")
        plan = {**plan, "filter": 0}
    imports, _ = active.zan_source(normalized, plan)
    return imports, source[len(imports) + 1:]


class ListSemanticsTests(unittest.TestCase):
    assert_exact = legacy.ListLearningTests.assert_exact
    run_child = legacy.ListLearningTests.run_child

    @classmethod
    def setUpClass(cls):
        cls.fixtures = legacy.load_json(FIXTURES)
        cls.checkpoints = {name: legacy.load_json(path) for name, path in cls.paths.items()}

    def solve(self, executable, checkpoint, request, label, row, key):
        output = self.directory / f"{label}-response.json"
        request_before = request.read_bytes()
        checkpoint_before = checkpoint.read_bytes()
        child = self.run_child(label, [executable, "list-solve", checkpoint, request, output], self.directory)
        result = {"returnCode": child.returncode, "stdout": child.stdout, "stderr": child.stderr, "response": None}
        row[key] = result
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(request.read_bytes(), request_before, f"{label}: request changed")
        self.assertEqual(checkpoint.read_bytes(), checkpoint_before, f"{label}: checkpoint changed")
        if child.returncode:
            self.assertFalse(output.exists(), f"{label}: failed command wrote a response")
        else:
            self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
            result["response"] = legacy.load_json(output)
        return result

    def assert_solution(self, result, expected, label):
        self.assertEqual(result["returnCode"], 0, f"{label}\n{result['stdout']}\n{result['stderr']}")
        response = result["response"]
        self.assertIs(type(response), dict, label)
        self.assertEqual(response.keys(), expected.keys() | {"source"}, label)
        for key, value in expected.items():
            self.assert_exact(response[key], value, f"{label}.{key}")
        plan = expected["plan"]
        if plan is None:
            self.assert_exact(response["source"], "", f"{label}.source")
        elif plan["target"]:
            zan_source(response["source"], plan)
        else:
            python_ast(response["source"], plan)

    def check_cases(self, group):
        for case in self.fixtures[group]:
            values = case.get("values", self.fixtures["values"])
            inputs = {"text": case["text"], "values": values}
            request = self.directory / f"{case['id']}-request.json"
            legacy.write_json(request, inputs)
            for name, path in self.paths.items():
                label = f"{case['id']}-{name}"
                with self.subTest(case=case["id"], checkpoint=name):
                    expected = reference_result(case, values, self.checkpoints[name])
                    row = {"id": case["id"], "checkpoint": name, "request": inputs, "expected": expected}
                    self.report[group].append(row)
                    actual = self.solve(self.exe, path, request, label, row, "revised")
                    old = None
                    if self.baseline_exe is not None:
                        old = self.solve(self.baseline_exe, path, request, f"{label}-baseline", row, "baseline")
                    self.assert_solution(actual, expected, label)
                    if old is not None and group == "legacy":
                        self.assert_solution(old, expected, f"{label}-baseline")
                        self.assert_exact(actual["response"], old["response"], f"{label}: baseline parity")
                    if old is not None and group == "composed":
                        if old["returnCode"]:
                            self.assertIn("ERROR:", old["stdout"] + old["stderr"], label)
                        else:
                            self.assertIn(old["response"]["status"], (1, 2), f"{label}: baseline accepted new grammar")
                    if group == "composed" and expected["plan"] is not None:
                        plan = expected["plan"]
                        self.exports[plan["target"]].append({
                            "label": label, "plan": plan, "source": actual["response"]["source"], "values": values,
                        })

    def test_fixture_order_and_checkpoint_policies(self):
        self.assert_exact(self.checkpoints["initial"], active.checkpoint(0, [0, 0, 0]), "initial checkpoint")
        self.assert_exact(self.checkpoints["active"], active.checkpoint(2, [0, 2, 2]), "active checkpoint")
        if "fixed" in self.checkpoints:
            self.assert_exact(self.checkpoints["fixed"], active.checkpoint(1, [0, 1, 1]), "fixed checkpoint")
        cases = self.fixtures["legacy"] + self.fixtures["composed"]
        labels = {case["id"] for case in cases}
        self.assertEqual(len(labels), len(cases), "duplicate fixture label")
        self.assertEqual({case["plan"]["filter"] for case in self.fixtures["composed"] if "plan" in case}, set(range(8)))
        base = self.checkpoints["initial"]
        values = self.fixtures["values"]
        by_id = {case["id"]: case for case in cases}
        for label, ordered in (
            ("first-all-list", [3, -2, 1, 0, 2, -1, -3]),
            ("last-all-list", [3, -2, 0, 2, -3, 1, -1]),
            ("positive-first-zan", [3, 1, 2]),
            ("positive-last-zan", [3, 2, 1]),
            ("negative-last-scan-python", [-2, -3, -1]),
        ):
            self.assertEqual(reference_result(by_id[label], values, base)["execution"]["items"], ordered, label)

    def test_legacy_requests(self):
        self.check_cases("legacy")

    def test_composed_requests_and_exports(self):
        self.exports = {0: [], 1: []}
        self.check_cases("composed")
        with patch.object(legacy, "execution", execution):
            self.verify_python(self.exports[0])
            if self.verify_zan:
                self.verify_zan_exports(self.exports[1])

    def test_semantics_in_legacy_clause_envelope(self):
        # Keep the old punctuation and every unrelated clause fixed.
        template = ("Input is an integer list. {occurrence}. {filter}. Return the list. "
                    "At most 16 input items. Allow 256 workspace bytes. Use Python.")
        first = "Preserve the first occurrence of each value"
        last = "Preserve the last occurrence of each value"
        values = self.fixtures["values"]
        probes = (
            ("legacy-filter", first, "Keep only positive values", 1, 0, 0),
            ("negated-filter", first, "Keep values that are not nonpositive", 1, 0, 1),
            ("composed-filter", first, "Drop values that are negative or zero", 1, 0, 1),
            ("changed-filter", first, "Drop values that are positive or zero", 3, 0, 1),
            ("changed-occurrence", last, "Keep only positive values", 1, 1, 1),
        )
        path = self.paths["active"]
        for label, occurrence, predicate, filter_id, occurrence_id, baseline_status in probes:
            with self.subTest(case=label):
                text = template.format(occurrence=occurrence, filter=predicate)
                plan = {"filter": filter_id, "output": 0, "maxItems": 16, "workspaceBytes": 256, "target": 0}
                if occurrence_id:
                    plan["occurrence"] = occurrence_id
                expected = reference_result({"plan": plan}, values, self.checkpoints["active"])
                request = self.directory / f"{label}-request.json"
                inputs = {"text": text, "values": values}
                legacy.write_json(request, inputs)
                row = {"id": label, "checkpoint": "active", "request": inputs, "expected": expected}
                self.report["periodOnly"].append(row)
                self.assert_solution(self.solve(self.exe, path, request, label, row, "revised"), expected, label)
                if self.baseline_exe is not None:
                    old = self.solve(self.baseline_exe, path, request, f"{label}-baseline", row, "baseline")
                    self.assertEqual(old["returnCode"], 0, label)
                    self.assertEqual(old["response"]["status"], baseline_status, label)
        label = "malformed-comparison"
        predicate = "Keep values that are at least most zero"
        request = self.directory / f"{label}-request.json"
        inputs = {"text": template.format(occurrence=first, filter=predicate), "values": values}
        legacy.write_json(request, inputs)
        expected = reference_result({"status": 1, "detail": f"Unsupported clause: {predicate.lower()}"},
                                    values, self.checkpoints["active"])
        row = {"id": label, "checkpoint": "active", "request": inputs, "expected": expected}
        self.report["periodOnly"].append(row)
        self.assert_solution(self.solve(self.exe, path, request, label, row, "revised"), expected, label)

    def test_request_bounds(self):
        text = next(case["text"] for case in self.fixtures["composed"] if case["id"] == "equivalent-repeated-cues")
        for label, request_json in (
            ("outside-item-limit", {"text": text, "values": [1, 2]}),
            ("below-integer-domain", {"text": text, "values": [-1025]}),
            ("above-integer-domain", {"text": text, "values": [1024]}),
            ("unknown-request-field", {"text": text, "values": [1], "occurrence": 1}),
        ):
            with self.subTest(request=label):
                request = self.directory / f"{label}-request.json"
                legacy.write_json(request, request_json)
                row = {"id": label, "checkpoint": "active", "request": request_json}
                self.report["invalidRequests"].append(row)
                actual = self.solve(self.exe, self.paths["active"], request, label, row, "revised")
                self.assertNotEqual(actual["returnCode"], 0, label)
                self.assertIn("ERROR:", actual["stdout"] + actual["stderr"], label)

    def verify_python(self, entries):
        allowed = {"ValueError": ValueError, "type": type, "list": list, "int": int, "len": len,
                   "enumerate": enumerate, "bytearray": bytearray, "range": range, "reversed": reversed}
        for entry in entries:
            plan, label = entry["plan"], entry["label"]
            with self.subTest(export=label):
                tree = python_ast(entry["source"], plan)
                namespace = {"__builtins__": allowed}
                exec(compile(tree, "<generated-list-semantics-python>", "exec"), namespace)
                solve = namespace["solve"]
                for sample, expected in legacy.export_examples(plan, entry["values"]):
                    supplied = list(sample)
                    self.assert_exact(solve(supplied), expected, label)
                    self.assertEqual(supplied, sample, f"{label}: export mutated input")
                for invalid in (None, (), [True], [1.0], ["1"], [-1025], [1024], [0] * (plan["maxItems"] + 1)):
                    with self.assertRaises(ValueError, msg=label):
                        solve(invalid)
        self.report["pythonExports"] = len(entries)

    def verify_zan_exports(self, entries):
        helper = VERIFIER.with_name("verify_list_zan.ps1")
        directory = self.directory / "zan-exports"
        directory.mkdir()
        self.assertTrue(1 <= len(entries) <= 64, "Zan verifier supports 1 to 64 exports")
        with patch.object(legacy, "zan_source", zan_source):
            legacy.emit_zan_harness(directory, entries)
        commands = (
            ("compile", [self.pwsh, "-NoProfile", "-NonInteractive", "-File", helper,
                         "-Sdk", self.sdk, "-Directory", directory, "-SolutionCount", len(entries)], 2760),
            ("execute", [directory / "assert-list.exe"], 60),
        )
        for label, command, timeout in commands:
            child = self.run_child(label, command, directory, timeout=timeout)
            diagnostics = child.stdout + child.stderr
            self.assertEqual(child.returncode, 0, diagnostics)
            self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertIn(f"Verified {len(entries)} Zan exports", child.stdout)
        self.report["zanExports"] = len(entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--baseline-exe", type=Path)
    parser.add_argument("--initial", required=True, type=Path)
    parser.add_argument("--active", required=True, type=Path)
    parser.add_argument("--fixed", type=Path, help="also verify the historical immediate bitmap policy")
    parser.add_argument("--report", type=Path, help="write JSON evidence to a new file")
    parser.add_argument("--verify-zan", action="store_true", help="compile and execute generated Zan via the current SDK")
    parser.add_argument("--sdk", type=Path, default=legacy.PROJECT.parent / "zan-lang")
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    tests = ListSemanticsTests
    tests.exe = arguments.exe.resolve()
    tests.baseline_exe = arguments.baseline_exe.resolve() if arguments.baseline_exe else None
    tests.paths = {"initial": arguments.initial.resolve(), "active": arguments.active.resolve()}
    if arguments.fixed:
        tests.paths["fixed"] = arguments.fixed.resolve()
    for path in (tests.exe, tests.baseline_exe, *tests.paths.values()):
        if path is not None and not path.is_file():
            parser.error(f"required file does not exist: {path}")
    report_path = arguments.report.resolve() if arguments.report else None
    if report_path and (report_path.exists() or not report_path.parent.is_dir()):
        parser.error("--report must identify a new file in an existing directory")
    tests.verify_zan = arguments.verify_zan
    tests.sdk = arguments.sdk.resolve()
    tests.pwsh = shutil.which("pwsh")
    if tests.verify_zan and (tests.pwsh is None or not (tests.sdk / "scripts" / "build_gate.ps1").is_file()):
        parser.error("--verify-zan requires PowerShell 7 and the current Zan SDK")
    scratch_root = legacy.PROJECT / "_scratch"
    scratch_root.mkdir(exist_ok=True)
    tests.directory = Path(tempfile.mkdtemp(prefix="list-semantics-", dir=scratch_root))
    tests.report = {
        "legacy": [], "composed": [], "periodOnly": [], "invalidRequests": [], "pythonExports": 0, "zanExports": 0,
        "baselineExecutable": str(tests.baseline_exe) if tests.baseline_exe else None,
    }
    result = unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2, exit=False).result
    tests.report["passed"] = result.wasSuccessful()
    if report_path:
        with report_path.open("x", encoding="utf-8") as stream:
            json.dump(tests.report, stream, ensure_ascii=True, allow_nan=False, indent=2)
            stream.write("\n")
    if result.wasSuccessful():
        shutil.rmtree(tests.directory)
        return 0
    print(f"Retained verifier inputs, outputs and subprocess logs in {tests.directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
