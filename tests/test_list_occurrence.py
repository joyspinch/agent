"""Verify bounded kth-occurrence requests and generated solutions with Python -I -B."""

import argparse
import ast
from collections import defaultdict
import importlib.util
from itertools import permutations
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

FREQUENCY_PATH = Path(__file__).with_name("test_list_frequency.py").resolve()
spec = importlib.util.spec_from_file_location("list_frequency_harness", FREQUENCY_PATH)
frequency = importlib.util.module_from_spec(spec)
spec.loader.exec_module(frequency)
legacy = frequency.legacy
whole_python_ast, whole_zan_source = frequency.python_ast, frequency.zan_source

FIXTURES = legacy.PROJECT / "config" / "list-occurrence.json"
BASELINE = legacy.PROJECT / "build" / "runs" / "list-occurrence" / "baseline.exe"
TABLE_BYTES = frequency.TABLE_BYTES


def occurrence_case(case):
    """Adapt the frozen fixture fields to the frequency request and plan helpers."""
    return {
        **case,
        "text": case["clause"],
        "maxItems": case.get("maximum", 16),
        "minimum": case.get("rank"),
        "maximum": case.get("rank"),
        "scope": "prefix",
        **({"filter": case["sign"]} if "sign" in case else {}),
    }


def expected_plan(case):
    plan = frequency.expected_plan(case)
    if "scope" in case:
        plan["frequency"]["scope"] = case["scope"]
    return plan


def prefix_items(plan, values):
    """Select independently by indexing each value's original positions."""
    legacy.require(legacy.valid_values(values, plan["maxItems"]), "oracle input exceeds the list contract")
    sign = legacy.PREDICATES[plan["filter"]]
    positions = defaultdict(list)
    for index, value in enumerate(values):
        if sign(value):
            positions[value].append(index)
    interval = plan["frequency"]
    start, stop = interval["minimum"] - 1, interval["maximum"]
    ranked = sorted((index, value) for value, indices in positions.items() for index in indices[start:stop])
    return [value for _, value in ranked]


def structured_requirement(plan):
    interval = plan["frequency"]
    return {
        "filter": plan["filter"], "output": plan["output"], "target": plan["target"],
        "maxItems": plan["maxItems"], "workspaceBytes": plan["workspaceBytes"],
        "frequency": {key: interval[key] for key in ("scope", "minimum", "maximum")},
    }


def execution(plan, values):
    if plan["frequency"].get("scope") != "prefix":
        return frequency.execution(plan, values)
    items = prefix_items(plan, values)
    table = plan["frequency"]["counter"] == "byte-table"
    result = {"items": [] if plan["output"] else items, "count": len(items), "workspaceBytes": TABLE_BYTES if table else 0}
    if table:
        sign = legacy.PREDICATES[plan["filter"]]
        result["work"] = TABLE_BYTES + sum(map(sign, values))
    elif not values:
        result["work"] = 0
    return result


def export_examples(plan, samples):
    for values in samples:
        result = execution(plan, values)
        yield values, result["count"] if plan["output"] else result["items"]


def python_ast(source, plan, *, adjacent=False):
    counter = plan["frequency"]
    if counter.get("scope") != "prefix":
        return whole_python_ast(source, plan)
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    lines = [
        "def solve(values):",
        f"    if type(values) is not list or len(values) > {plan['maxItems']}:",
        '        raise ValueError("Expected a list within the item limit")',
        "    for value in values:",
        f"        if type(value) is not int or value < {legacy.MIN_VALUE} or value > {legacy.MAX_VALUE}:",
        '            raise ValueError("List item is outside the integer domain")',
    ]
    if adjacent:
        lines.extend([f"    if len(values) < {counter['minimum']}:",
                      "        return 0" if plan["output"] else "        return []"])
    lines.append("    count = 0" if plan["output"] else "    result = []")
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = [f"        if {rejection}:", "            continue"] if rejection else []
    if counter["counter"] == "byte-table":
        lines.extend([
            f"    frequencies = bytearray({TABLE_BYTES})",
            "    for value in values:",
            *filter_lines,
            f"        offset = value + {-legacy.MIN_VALUE}",
            f"        if frequencies[offset] < {counter['saturation']}:",
            "            frequencies[offset] += 1",
            "        occurrences = frequencies[offset]",
        ])
    elif adjacent:
        cap = counter["saturation"]
        lines.extend([
            "    previous_count = 0",
            "    for i, value in enumerate(values):",
            *filter_lines,
            "        occurrences = 1",
            f"        if i > 0 and {cap} > 1:",
            "            if values[i - 1] == value:",
            f"                occurrences = previous_count + 1 if previous_count < {cap} else {cap}",
            "            else:",
            "                for j in range(i - 2, -1, -1):",
            f"                    if occurrences >= {cap}:",
            "                        break",
            "                    if values[j] == value:",
            "                        occurrences += 1",
            "        previous_count = occurrences",
        ])
    else:
        lines.extend([
            "    for i, value in enumerate(values):",
            *filter_lines,
            "        occurrences = 1",
            "        for j in range(i - 1, -1, -1):",
            f"            if occurrences >= {counter['saturation']}:",
            "                break",
            "            if values[j] == value:",
            "                occurrences += 1",
        ])
    lines.extend([
        f"        if occurrences < {counter['minimum']} or occurrences > {counter['maximum']}:",
        "            continue",
        "        count += 1" if plan["output"] else "        result.append(value)",
        "    return count" if plan["output"] else "    return result",
    ])
    actual = ast.parse(source, filename="<generated-list-occurrence-python>")
    expected = ast.parse("\n".join(lines))
    legacy.require(ast.dump(actual) == ast.dump(expected), "generated Python differs from the prefix plan's permitted AST")
    return actual


def zan_source(source, plan, *, adjacent=False):
    counter = plan["frequency"]
    if counter.get("scope") != "prefix":
        return whole_zan_source(source, plan)
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Zan export length")
    count_only = plan["output"]
    imports = "using System;\n" if count_only else "using System;\nusing System.Collections.Generic;\n"
    forward = "        for (int i = 0; i < values.Length; i = i + 1) {"
    lines = [
        "public class ListSolution {",
        f"    public static {'int' if count_only else 'int[]'} Solve(int[] values) {{",
        f"        if (values == null || values.Length > {plan['maxItems']}) {{",
        '            throw new ArgumentException("Expected an array within the item limit");',
        "        }",
        forward,
        "            int value = values[i];",
        f"            if (value < {legacy.MIN_VALUE} || value > {legacy.MAX_VALUE}) {{",
        '                throw new ArgumentException("List item is outside the integer domain");',
        "            }",
        "        }",
        "",
    ]
    if adjacent:
        lines.extend([f"        if (values.Length < {counter['minimum']}) {{",
                      "            return 0;" if count_only else "            return new int[0];", "        }"])
    lines.append("        int count = 0;" if count_only else "        List<int> result = new List<int>();")
    if counter["counter"] == "byte-table":
        lines.append(f"        byte[] frequencies = new byte[{TABLE_BYTES}];")
    elif adjacent:
        lines.append("        int previousCount = 0;")
    lines.extend([forward, "            int value = values[i];"])
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    if rejection:
        lines.extend([f"            if ({rejection}) {{", "                continue;", "            }"])
    if counter["counter"] == "byte-table":
        lines.extend([
            f"            int offset = value + {-legacy.MIN_VALUE};",
            "            int occurrences = frequencies[offset] & 255;",
            f"            if (occurrences < {counter['saturation']}) {{",
            "                occurrences = occurrences + 1;",
            "                frequencies[offset] = (byte)occurrences;",
            "            }",
        ])
    elif adjacent:
        cap = counter["saturation"]
        lines.extend([
            "            int occurrences = 1;",
            f"            if (i > 0 && {cap} > 1) {{",
            "                if (values[i - 1] == value) {",
            f"                    occurrences = previousCount < {cap} ? previousCount + 1 : {cap};",
            "                } else {",
            f"                    for (int k = i - 2; k >= 0 && occurrences < {cap}; k = k - 1) {{",
            "                        if (values[k] == value) {",
            "                            occurrences = occurrences + 1;",
            "                        }",
            "                    }",
            "                }",
            "            }",
            "            previousCount = occurrences;",
        ])
    else:
        lines.extend([
            "            int occurrences = 1;",
            "            for (int k = i - 1; k >= 0; k = k - 1) {",
            f"                if (occurrences >= {counter['saturation']}) {{",
            "                    break;",
            "                }",
            "                if (values[k] == value) {",
            "                    occurrences = occurrences + 1;",
            "                }",
            "            }",
        ])
    lines.extend([
        f"            if (occurrences < {counter['minimum']} || occurrences > {counter['maximum']}) {{",
        "                continue;",
        "            }",
        "            count = count + 1;" if count_only else "            result.Add(value);",
        "        }",
        "        return count;" if count_only else "        return result.ToArray();",
        "    }",
        "}",
        "",
    ])
    body = "\n".join(lines)
    legacy.require(source == imports + "\n" + body, "generated Zan differs from the prefix plan's permitted source")
    return imports, body


class ListOccurrenceTests(unittest.TestCase):
    assert_exact = frequency.ListFrequencyTests.assert_exact
    run_child = frequency.ListFrequencyTests.run_child
    solve = frequency.ListFrequencyTests.solve
    assert_response = frequency.ListFrequencyTests.assert_response
    assert_baseline_rejection = frequency.ListFrequencyTests.assert_baseline_rejection
    verify_python_exports = frequency.ListFrequencyTests.verify_python_exports
    verify_zan_exports = frequency.ListFrequencyTests.verify_zan_exports

    @classmethod
    def setUpClass(cls):
        cls.fixture = legacy.load_json(FIXTURES)
        cls.version = legacy.load_json(cls.checkpoint)["version"]

    def check_case(self, case, samples, group, exports):
        status = case.get("status", 0)
        plan = None if status else expected_plan(case)
        requirement = {"requirement": structured_requirement(plan)} if group == "structured" else {"text": frequency.request_text(case)}
        for index, values in enumerate(samples):
            label = f"{group}-{case['id']}-{index}"
            with self.subTest(case=label):
                inputs = {**requirement, "values": values}
                request = self.directory / f"{label}-request.json"
                legacy.write_json(request, inputs)
                expected = {"status": status, "detail": case.get("detail", ""), "version": self.version, "plan": plan,
                            "execution": execution(plan, values) if plan else None}
                row = {"id": label, "request": inputs, "expected": expected}
                self.report[group].append(row)
                actual = self.solve(self.exe, request, label, row, "revised")
                if group == "frozen":
                    old = self.solve(self.baseline_exe, request, f"{label}-baseline", row, "baseline")
                    self.assertEqual(old["returnCode"], 0, f"{label} baseline\n{old['stdout']}\n{old['stderr']}")
                    self.assert_baseline_rejection(old, label)
                response = self.assert_response(actual, expected, label)
                if plan is not None:
                    source = response["source"]
                    (zan_source if plan["target"] else python_ast)(source, plan)
                    key = (json.dumps(plan, sort_keys=True), source)
                    entry = exports[plan["target"]].setdefault(key, {
                        "label": case["id"], "plan": plan, "source": source, "values": [],
                    })
                    if values not in entry["values"]:
                        entry["values"].append(values)

    def test_occurrence_requests_and_exports(self):
        self.assert_exact(self.fixture["schemaVersion"], 1, "fixture version")
        cases = {case["id"]: occurrence_case(case) for case in self.fixture["cases"]}
        self.assertEqual(len(cases), len(self.fixture["cases"]), "duplicate frozen case id")
        self.assertEqual({case.get("status", 0) for case in cases.values()}, {0, 1, 2})
        values = self.fixture["values"]
        exports = {0: {}, 1: {}}
        for case in cases.values():
            if "status" not in case:
                self.assert_exact(prefix_items(expected_plan(case), values), case["expected"], case["id"])
            self.check_case(case, [values], "frozen", exports)

        grid = [[a, b, b, c, c, a, c, c, c] for a, b, c in permutations((-11, 0, 17))]
        overflow = [legacy.MIN_VALUE] * 253 + [legacy.MAX_VALUE] * 254 + [legacy.MIN_VALUE] * 6
        cap = legacy.MAX_ITEMS
        heldout = (
            ("second", [[], *grid]),
            ("second-table", [[], *grid]),
            ("third", [[], grid[0]]),
            ("second-table-zan", [[], grid[0]]),
            ("positive-third", [[], grid[-1]]),
            ("negative-second-table", [[], grid[0]]),
            ("saturated", [overflow]),
            ("outside-byte-counter", [overflow]),
            ("max-rank", [[0] * (cap - 1), [0] * cap]),
        )
        probe_sizes = {size for pair in (*legacy.BUILD_SIZES, *legacy.CONFIRMATION_SIZES) for size in pair}
        for case_id, samples in heldout:
            self.assertTrue(all(sample != values and len(sample) not in probe_sizes for sample in samples), case_id)
            self.check_case(cases[case_id], samples, "heldout", exports)
        for case_id, sample in (("positive-third", grid[0]), ("negative-second-table", grid[0]), ("saturated", overflow)):
            case = {**cases[case_id], "id": f"{case_id}-python", "target": "Python"}
            self.check_case(case, [sample], "heldout", exports)

        control = [8, 4, 4, 8, 8]
        prefix = {**cases["second-table"], "id": "prefix-second-positive", "filter": "positive"}
        whole = {
            "id": "whole-exactly-twice", "text": "Keep values that occur exactly twice",
            "minimum": 2, "maximum": 2, "maxItems": prefix["maxItems"], "budget": prefix["budget"],
            "counter": "byte-table", "filter": "positive",
        }
        for case, items in ((prefix, [4, 8]), (whole, [4])):
            self.assert_exact(execution(expected_plan(case), control)["items"], items, case["id"])
            self.check_case(case, [control], "controls", exports)

        self.check_structured_intervals(exports)
        with patch.multiple(frequency, python_ast=python_ast, zan_source=zan_source, export_examples=export_examples):
            self.verify_python_exports(list(exports[0].values()))
            if self.verify_zan:
                self.verify_zan_exports(list(exports[1].values()))

    def check_structured_intervals(self, exports):
        interval = {"id": "second-and-third", "scope": "prefix", "minimum": 2, "maximum": 3,
                    "maxItems": 66, "budget": 0, "counter": "scan"}
        interleaved = [8, 4, 4, 8, 8, 4, 8, 4]
        self.assert_exact(prefix_items(expected_plan(interval), interleaved), [4, 8, 8, 4], interval["id"])
        samples = [interleaved, [], [8], [8, 8], [8, 8, 8, 8], [-1, 0, 0, -1, -1, 0]]
        for target in ("Python", "Zan"):
            for budget, counter in ((0, "scan"), (2048, "byte-table")):
                case = {**interval, "id": f"{target}-{counter}", "target": target,
                        "budget": budget, "counter": counter}
                self.check_case(case, samples, "structured", exports)
        counted = {**interval, "id": "negative-count", "filter": "negative", "output": "count",
                   "budget": 2048, "counter": "byte-table", "target": "Zan"}
        self.check_case(counted, [samples[-1]], "structured", exports)
        for maximum, counter in ((254, "byte-table"), (255, "scan")):
            edge = {**interval, "id": f"upper-{maximum}", "minimum": maximum - 1, "maximum": maximum,
                    "maxItems": 256, "budget": 2048, "counter": counter}
            self.check_case(edge, [[-1024] * 256], "structured", exports)
        full_span = {**interval, "id": "all-positions", "minimum": 1, "maximum": 66,
                     "budget": 2048, "counter": "byte-table"}
        self.check_case(full_span, [[1023] * 66], "structured", exports)

    def test_invalid_structured_requests(self):
        requirement = {"filter": 0, "output": 0, "target": 0, "maxItems": 66, "workspaceBytes": 2048,
                       "frequency": {"scope": "prefix", "minimum": 2, "maximum": 3}}
        cases = {
            "reverse-range": ({**requirement, "frequency": {"scope": "prefix", "minimum": 3, "maximum": 2}}, []),
            "unknown-scope": ({**requirement, "frequency": {**requirement["frequency"], "scope": "whole"}}, []),
            "fractional-bound": ({**requirement, "frequency": {**requirement["frequency"], "maximum": 3.5}}, []),
            "invalid-filtered-value": ({**requirement, "filter": 1}, [-1025]),
            "beyond-declared-limit": ({**requirement, "maxItems": 2}, [0, 0, 0]),
        }
        requests = {label: {"requirement": spec, "values": values} for label, (spec, values) in cases.items()}
        requests["mixed-form"] = {"requirement": requirement, "text": "", "values": []}
        for label, inputs in requests.items():
            with self.subTest(case=label):
                request = self.directory / f"{label}-request.json"
                legacy.write_json(request, inputs)
                row = {"id": label, "request": inputs, "expected": "command error without a response"}
                self.report["invalidRequests"].append(row)
                actual = self.solve(self.exe, request, label, row, "revised")
                self.assertNotEqual(actual["returnCode"], 0)
                self.assertIn("ERROR:", actual["stdout"] + actual["stderr"])

    def test_input_cap_rejects_one_extra_item(self):
        case = next(case for case in self.fixture["cases"] if case["id"] == "max-rank")
        label = "beyond-input-cap"
        inputs = {"text": frequency.request_text(occurrence_case(case)), "values": [0] * (legacy.MAX_ITEMS + 1)}
        request = self.directory / f"{label}-request.json"
        legacy.write_json(request, inputs)
        row = {"id": label, "request": inputs, "expected": "command error without a response"}
        self.report["invalidRequests"].append(row)
        actual = self.solve(self.exe, request, label, row, "revised")
        self.assertNotEqual(actual["returnCode"], 0, label)
        self.assertIn("ERROR:", actual["stdout"] + actual["stderr"], label)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--baseline-exe", type=Path, default=BASELINE)
    parser.add_argument("--report", type=Path, help="write JSON evidence to a new file")
    parser.add_argument("--verify-zan", action="store_true", help="compile and execute generated Zan via the current SDK")
    parser.add_argument("--sdk", type=Path, default=legacy.PROJECT.parent / "zan-lang")
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    tests = ListOccurrenceTests
    tests.exe, tests.checkpoint, tests.baseline_exe = (path.resolve() for path in (arguments.exe, arguments.checkpoint, arguments.baseline_exe))
    for path in (tests.exe, tests.checkpoint, tests.baseline_exe):
        if not path.is_file():
            parser.error(f"required file does not exist: {path}")
    if tests.exe.samefile(tests.baseline_exe):
        parser.error("--baseline-exe must be a separately preserved executable")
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
    tests.directory = Path(tempfile.mkdtemp(prefix="list-occurrence-", dir=scratch_root))
    tests.report = {
        "frozen": [], "heldout": [], "controls": [], "structured": [], "invalidRequests": [],
        "pythonExports": 0, "zanExports": 0, "zanVerification": {},
        "executable": str(tests.exe), "baselineExecutable": str(tests.baseline_exe), "checkpoint": str(tests.checkpoint),
    }
    result = unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2, exit=False).result
    tests.report["passed"] = result.wasSuccessful()
    if report_path:
        with report_path.open("x", encoding="utf-8") as stream:
            json.dump(tests.report, stream, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            stream.write("\n")
    if result.wasSuccessful():
        shutil.rmtree(tests.directory)
        return 0
    print(f"Retained verifier inputs, outputs and subprocess logs in {tests.directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
