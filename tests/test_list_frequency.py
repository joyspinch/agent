"""Verify bounded list-frequency requests and generated solutions with Python -I -B."""

import argparse
import ast
from collections import Counter
import importlib.util
from itertools import permutations
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

LEGACY_PATH = Path(__file__).with_name("test_list_learning.py").resolve()
spec = importlib.util.spec_from_file_location("list_learning_legacy", LEGACY_PATH)
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)

FIXTURES = legacy.PROJECT / "config" / "list-frequency.json"
BASELINE = legacy.PROJECT / "build" / "runs" / "list-frequency" / "baseline.exe"
TABLE_BYTES = 2048
LARGE_VALUES = (-1024, 0, 1023, 1)
FILTERS = {
    "all": (0, "Keep all values"),
    "positive": (1, "Keep only positive values"),
    "nonnegative": (2, "Keep only nonnegative values"),
    "negative": (3, "Keep only negative values"),
}
OUTPUTS = {"list": 0, "count": 1}
TARGETS = {"Python": 0, "Zan": 1}

# Supplement the frozen cases with branch and planner-boundary coverage.
GRID_CASES = (
    {"id": "scan-last-python", "text": "Keep values that occur exactly twice", "minimum": 2, "maximum": 2,
     "maxItems": 46, "budget": 2048, "counter": "scan", "occurrence": "last"},
    {"id": "scan-last-python-count", "text": "Keep values that occur at least 3 times", "minimum": 3, "maximum": 2048,
     "maxItems": 47, "budget": 2047, "counter": "scan", "occurrence": "last", "filter": "negative", "output": "count"},
    {"id": "table-last-python-count", "text": "Keep items that appear at most 2 times", "minimum": 1, "maximum": 2,
     "maxItems": 47, "budget": 2048, "counter": "byte-table", "filter": "nonnegative", "output": "count", "occurrence": "last"},
    {"id": "scan-last-zan", "text": "Keep values that occur exactly twice", "minimum": 2, "maximum": 2,
     "maxItems": 46, "budget": 2048, "counter": "scan", "target": "Zan", "occurrence": "last"},
    {"id": "scan-first-zan-count", "text": "Keep values that occur at least 3 times", "minimum": 3, "maximum": 2048,
     "maxItems": 47, "budget": 2047, "counter": "scan", "target": "Zan", "output": "count"},
    {"id": "table-last-zan", "text": "Keep items that appear at most 2 times", "minimum": 1, "maximum": 2,
     "maxItems": 47, "budget": 2048, "counter": "byte-table", "target": "Zan", "occurrence": "last"},
)


def request_text(case):
    clauses = ["Input is an integer list", case["text"]]
    if "filter" in case:
        clauses.append(FILTERS[case["filter"]][1])
    if case.get("occurrence") == "last":
        clauses.append("Preserve the last occurrence of each value")
    clauses.extend([
        f"Return the {case.get('output', 'list')}",
        f"At most {case.get('maxItems', 16)} input items",
        f"Allow {case.get('budget', 0)} workspace bytes",
        f"Use {case.get('target', 'Python')}",
    ])
    return ". ".join(clauses) + "."


def expected_plan(case):
    minimum, maximum, max_items = case["minimum"], case["maximum"], case["maxItems"]
    plan = {
        "filter": FILTERS[case.get("filter", "all")][0],
        "output": OUTPUTS[case.get("output", "list")],
        "maxItems": max_items,
        "workspaceBytes": case["budget"],
        "target": TARGETS[case.get("target", "Python")],
        "algorithm": 3,
        "frequency": {
            "minimum": minimum,
            "maximum": maximum,
            "saturation": maximum + 1 if maximum < max_items else minimum,
            "counter": case["counter"],
        },
    }
    if case.get("occurrence") == "last":
        plan["occurrence"] = 1
    return plan


def execution(plan, values):
    """Use exact multiplicities and original positions for an independent result."""
    legacy.require(legacy.valid_values(values, plan["maxItems"]), "oracle fixture exceeds the list contract")
    frequency = plan["frequency"]
    counts = Counter(values)
    sign = legacy.PREDICATES[plan["filter"]]
    if plan.get("occurrence"):
        positions = {value: index for index, value in enumerate(values)}
    else:
        positions = {}
        for index, value in enumerate(values):
            positions.setdefault(value, index)
    chosen = sorted(
        (value for value, count in counts.items() if sign(value) and frequency["minimum"] <= count <= frequency["maximum"]),
        key=positions.__getitem__,
    )
    count = len(chosen)
    table = frequency["counter"] == "byte-table"
    expected = {"items": [] if plan["output"] else chosen, "count": count, "workspaceBytes": TABLE_BYTES if table else 0}
    if table:
        accepted = sum(count for value, count in counts.items() if sign(value))
        swaps = count // 2 if plan.get("occurrence") and not plan["output"] else 0
        expected["work"] = TABLE_BYTES + 2 * accepted + swaps
    elif not values:
        expected["work"] = 0
    return expected


def export_examples(plan, samples):
    for values in samples:
        result = execution(plan, values)
        yield values, result["count"] if plan["output"] else result["items"]


def python_ast(source, plan):
    """Require exactly the plan-bound function AST before compiling it."""
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    lines = [
        "def solve(values):",
        f"    if type(values) is not list or len(values) > {plan['maxItems']}:",
        '        raise ValueError("Expected a list within the item limit")',
        "    for value in values:",
        f"        if type(value) is not int or value < {legacy.MIN_VALUE} or value > {legacy.MAX_VALUE}:",
        '            raise ValueError("List item is outside the integer domain")',
        "    count = 0" if plan["output"] else "    result = []",
    ]
    frequency = plan["frequency"]
    last = plan.get("occurrence") == 1
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = [f"        if {rejection}:", "            continue"] if rejection else []
    if frequency["counter"] == "byte-table":
        lines.extend([
            f"    frequencies = bytearray({TABLE_BYTES})",
            "    for value in values:",
            *filter_lines,
            f"        offset = value + {-legacy.MIN_VALUE}",
            f"        if frequencies[offset] < {frequency['saturation']}:",
            "            frequencies[offset] += 1",
            "    for value in reversed(values):" if last else "    for value in values:",
            *filter_lines,
            f"        offset = value + {-legacy.MIN_VALUE}",
            "        occurrences = frequencies[offset]",
            "        frequencies[offset] = 0",
        ])
    else:
        if last:
            lines.extend(["    for i in range(len(values) - 1, -1, -1):", "        value = values[i]"])
        else:
            lines.append("    for i, value in enumerate(values):")
        start, earlier, step = ("len(values) - 1", "j > i", "j -= 1") if last else ("0", "j < i", "j += 1")
        lines.extend([
            *filter_lines,
            f"        j = {start}",
            f"        while {earlier} and values[j] != value:",
            f"            {step}",
            f"        if {earlier}:",
            "            continue",
            "        occurrences = 1",
            "        for j in range(i - 1, -1, -1):" if last else "        for j in range(i + 1, len(values)):",
            f"            if occurrences >= {frequency['saturation']}:",
            "                break",
            "            if values[j] == value:",
            "                occurrences += 1",
        ])
    lines.extend([
        f"        if occurrences < {frequency['minimum']} or occurrences > {frequency['maximum']}:",
        "            continue",
        "        count += 1" if plan["output"] else "        result.append(value)",
    ])
    if last and not plan["output"]:
        lines.append("    result.reverse()")
    lines.append("    return count" if plan["output"] else "    return result")
    actual = ast.parse(source, filename="<generated-list-frequency-python>")
    expected = ast.parse("\n".join(lines))
    legacy.require(ast.dump(actual) == ast.dump(expected), "generated Python differs from the frequency plan's permitted AST")
    return actual


def zan_source(source, plan):
    """Require the full plan-bound source before compiling it in the legacy harness."""
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Zan export length")
    count_only = plan["output"]
    imports = "using System;\n" if count_only else "using System;\nusing System.Collections.Generic;\n"
    lines = [
        "public class ListSolution {",
        f"    public static {'int' if count_only else 'int[]'} Solve(int[] values) {{",
        f"        if (values == null || values.Length > {plan['maxItems']}) {{",
        '            throw new ArgumentException("Expected an array within the item limit");',
        "        }",
        "        for (int i = 0; i < values.Length; i = i + 1) {",
        "            int value = values[i];",
        f"            if (value < {legacy.MIN_VALUE} || value > {legacy.MAX_VALUE}) {{",
        '                throw new ArgumentException("List item is outside the integer domain");',
        "            }",
        "        }",
        "",
        "        int count = 0;" if count_only else "        List<int> result = new List<int>();",
    ]
    frequency = plan["frequency"]
    last = plan.get("occurrence") == 1
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = [f"            if ({rejection}) {{", "                continue;", "            }"] if rejection else []
    forward = "        for (int i = 0; i < values.Length; i = i + 1) {"
    ordered = "        for (int i = values.Length - 1; i >= 0; i = i - 1) {" if last else forward
    if frequency["counter"] == "byte-table":
        lines.extend([
            f"        byte[] frequencies = new byte[{TABLE_BYTES}];",
            forward,
            "            int value = values[i];",
            *filter_lines,
            f"            int offset = value + {-legacy.MIN_VALUE};",
            "            int occurrences = frequencies[offset] & 255;",
            f"            if (occurrences < {frequency['saturation']}) {{",
            "                frequencies[offset] = (byte)(occurrences + 1);",
            "            }",
            "        }",
            ordered,
            "            int value = values[i];",
            *filter_lines,
            f"            int offset = value + {-legacy.MIN_VALUE};",
            "            int occurrences = frequencies[offset] & 255;",
            "            frequencies[offset] = 0;",
        ])
    else:
        start, earlier, step = ("values.Length - 1", "j > i", "j - 1") if last else ("0", "j < i", "j + 1")
        lines.extend([
            ordered,
            "            int value = values[i];",
            *filter_lines,
            f"            int j = {start};",
            f"            while ({earlier} && values[j] != value) {{",
            f"                j = {step};",
            "            }",
            f"            if ({earlier}) {{",
            "                continue;",
            "            }",
            "            int occurrences = 1;",
            "            for (int k = i - 1; k >= 0; k = k - 1) {" if last
            else "            for (int k = i + 1; k < values.Length; k = k + 1) {",
            f"                if (occurrences >= {frequency['saturation']}) {{",
            "                    break;",
            "                }",
            "                if (values[k] == value) {",
            "                    occurrences = occurrences + 1;",
            "                }",
            "            }",
        ])
    lines.extend([
        f"            if (occurrences < {frequency['minimum']} || occurrences > {frequency['maximum']}) {{",
        "                continue;",
        "            }",
        "            count = count + 1;" if count_only else "            result.Add(value);",
        "        }",
    ])
    if last and not count_only:
        lines.append("        result.Reverse();")
    lines.extend(["        return count;" if count_only else "        return result.ToArray();", "    }", "}", ""])
    body = "\n".join(lines)
    legacy.require(source == imports + "\n" + body, "generated Zan differs from the frequency plan's permitted source")
    return imports, body


class ListFrequencyTests(unittest.TestCase):
    assert_exact = legacy.ListLearningTests.assert_exact
    run_child = legacy.ListLearningTests.run_child

    @classmethod
    def setUpClass(cls):
        cls.fixture = legacy.load_json(FIXTURES)
        cls.version = legacy.load_json(cls.checkpoint)["version"]

    def solve(self, executable, request, label, row, key):
        output = self.directory / f"{label}-response.json"
        checkpoint_before, request_before = self.checkpoint.read_bytes(), request.read_bytes()
        child = self.run_child(label, [executable, "list-solve", self.checkpoint, request, output], self.directory)
        result = {"returnCode": child.returncode, "stdout": child.stdout, "stderr": child.stderr, "response": None}
        row[key] = result
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(self.checkpoint.read_bytes(), checkpoint_before, f"{label}: checkpoint changed")
        self.assertEqual(request.read_bytes(), request_before, f"{label}: request changed")
        if child.returncode:
            self.assertFalse(output.exists(), f"{label}: failed command wrote a response")
        else:
            self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
            result["response"] = legacy.load_json(output)
        return result

    def assert_response(self, result, expected, label):
        self.assertEqual(result["returnCode"], 0, f"{label}\n{result['stdout']}\n{result['stderr']}")
        response = result["response"]
        self.assertIs(type(response), dict, label)
        self.assertEqual(response.keys(), expected.keys() | {"source"}, label)
        for key in expected.keys() - {"execution"}:
            self.assert_exact(response[key], expected[key], f"{label}.{key}")
        if expected["plan"] is None:
            self.assert_exact(response["execution"], None, f"{label}.execution")
            self.assert_exact(response["source"], "", f"{label}.source")
        else:
            actual = response["execution"]
            self.assertIs(type(actual), dict, label)
            self.assertEqual(actual.keys(), expected["execution"].keys() | {"work"}, label)
            self.assertIs(type(actual["work"]), int, f"{label}.work")
            self.assertGreaterEqual(actual["work"], 0, f"{label}.work")
            for key, value in expected["execution"].items():
                self.assert_exact(actual[key], value, f"{label}.execution.{key}")
        return response

    def assert_baseline_rejection(self, result, label):
        if result["returnCode"]:
            self.assertIn("ERROR:", result["stdout"] + result["stderr"], label)
            return
        response = result["response"]
        self.assertIs(type(response["status"]), int, label)
        self.assertIn(response["status"], (1, 2), f"{label}: baseline accepted the frequency request")
        self.assert_exact(response["version"], self.version, label)
        self.assert_exact(response["plan"], None, label)
        self.assert_exact(response["execution"], None, label)
        self.assert_exact(response["source"], "", label)

    def check_frequency_case(self, case, samples, group, exports):
        text = request_text(case)
        status = case.get("status", 0)
        plan = expected_plan(case) if status == 0 else None
        detail = ""
        if status == 1:
            detail = "Unsupported frequency clause: " + case["text"].lower()
        elif status == 2:
            detail = "Conflicting clauses for frequency"
        for index, values in enumerate(samples):
            label = f"{case['id']}-{index}"
            with self.subTest(case=label):
                inputs = {"text": text, "values": values}
                request = self.directory / f"{label}-request.json"
                legacy.write_json(request, inputs)
                expected = {"status": status, "detail": detail, "version": self.version, "plan": plan,
                            "execution": execution(plan, values) if plan else None}
                row = {"id": label, "request": inputs, "expected": expected}
                self.report[group].append(row)
                actual = self.solve(self.exe, request, label, row, "revised")
                if index == 0:
                    old = self.solve(self.baseline_exe, request, f"{label}-baseline", row, "baseline")
                    self.assert_baseline_rejection(old, label)
                response = self.assert_response(actual, expected, label)
                if plan is not None:
                    source = response["source"]
                    (zan_source if plan["target"] else python_ast)(source, plan)
                    key = (json.dumps(plan, sort_keys=True), source)
                    export = exports[plan["target"]].setdefault(key, {
                        "label": case["id"], "plan": plan, "source": source, "values": [],
                    })
                    if values not in export["values"]:
                        export["values"].append(values)

    def test_frequency_requests_and_exports(self):
        self.assert_exact(self.fixture["schemaVersion"], 1, "fixture version")
        frozen = self.fixture["cases"]
        examples = self.fixture["examples"]
        large = [[value for value, size in zip(LARGE_VALUES, lengths) for _ in range(size)]
                 for lengths in self.fixture["largeExamples"]]
        grid = [[first, second, second, third, third, first, third, third, third]
                for first, second, third in permutations((-11, 0, 17))]
        self.assertFalse({tuple(values) for values in grid} & {tuple(values) for values in [*examples, *large]})
        # The active policy uses the same probe sizes as the fixed policy.
        probe_sizes = {size for group in (*legacy.BUILD_SIZES, *legacy.CONFIRMATION_SIZES) for size in group}
        self.assertTrue(all(len(values) not in probe_sizes for values in grid), "grid overlaps a training probe size")
        self.assertEqual({case.get("status", 0) for case in frozen}, {0, 1, 2})
        all_cases = [*frozen, *GRID_CASES]
        self.assertEqual(len({case["id"] for case in all_cases}), len(all_cases), "duplicate request case id")
        self.report["gridInputs"] = grid
        exports = {0: {}, 1: {}}
        for case in frozen:
            samples = ([values for values in [*examples, *large] if len(values) <= case["maxItems"]]
                       if "status" not in case else [examples[0]])
            self.check_frequency_case(case, samples, "frozen", exports)
        for case in GRID_CASES:
            self.check_frequency_case(case, grid, "grid", exports)
        expected_pairs = {(counter, output) for counter in ("scan", "byte-table") for output in OUTPUTS.values()}
        for target, programs in exports.items():
            entries = list(programs.values())
            self.assertEqual({(entry["plan"]["frequency"]["counter"], entry["plan"]["output"]) for entry in entries},
                             expected_pairs, f"target {target}: counter/output coverage")
            self.assertEqual({(entry["plan"]["frequency"]["counter"], entry["plan"].get("occurrence", 0)) for entry in entries},
                             expected_pairs, f"target {target}: counter/occurrence coverage")
        self.verify_python_exports(list(exports[0].values()))
        if self.verify_zan:
            self.verify_zan_exports(list(exports[1].values()))

    def test_invalid_requests(self):
        text = request_text(self.fixture["cases"][0])
        invalid_clauses = (
            ("bad-singular", text.replace("exactly once", "exactly 1 times"), 1,
             "Unsupported frequency clause: keep values that occur exactly 1 times"),
            ("missing-output", text.replace(" Return the list.", ""), 1, "Missing clauses for output"),
            ("conflicting-occurrence", text + " Preserve the first occurrence of each value."
             " Preserve the last occurrence of each value.", 2, "Conflicting clauses for stable uniqueness"),
        )
        for label, clauses, status, detail in invalid_clauses:
            with self.subTest(request=label):
                request = self.directory / f"{label}-request.json"
                inputs = {"text": clauses, "values": []}
                legacy.write_json(request, inputs)
                expected = {"status": status, "detail": detail, "version": self.version, "plan": None, "execution": None}
                row = {"id": label, "request": inputs, "expected": expected}
                self.report["invalidRequests"].append(row)
                actual = self.solve(self.exe, request, label, row, "revised")
                self.assert_response(actual, expected, label)
        malformed = {
            "beyond-declared-limit": {"text": text, "values": [0] * 17},
            "below-domain": {"text": text, "values": [legacy.MIN_VALUE - 1]},
            "above-domain": {"text": text, "values": [legacy.MAX_VALUE + 1]},
            "boolean-item": {"text": text, "values": [True]},
            "fractional-item": {"text": text, "values": [1.5]},
            "extra-field": {"text": text, "values": [], "frequency": 2},
        }
        for label, inputs in malformed.items():
            with self.subTest(request=label):
                request = self.directory / f"{label}-request.json"
                legacy.write_json(request, inputs)
                row = {"id": label, "request": inputs, "expected": "command error without a response"}
                self.report["invalidRequests"].append(row)
                actual = self.solve(self.exe, request, label, row, "revised")
                self.assertNotEqual(actual["returnCode"], 0, label)
                self.assertIn("ERROR:", actual["stdout"] + actual["stderr"], label)

    def verify_python_exports(self, entries):
        legacy.require(sys.flags.isolated and sys.dont_write_bytecode, "generated Python requires -I -B")
        allowed = {"ValueError": ValueError, "type": type, "list": list, "int": int, "len": len,
                   "enumerate": enumerate, "bytearray": bytearray, "range": range, "reversed": reversed}
        for entry in entries:
            plan, label = entry["plan"], entry["label"]
            with self.subTest(python_export=label):
                tree = python_ast(entry["source"], plan)
                namespace = {"__builtins__": allowed}
                exec(compile(tree, "<generated-list-frequency-python>", "exec"), namespace)
                solve = namespace["solve"]
                for sample, expected in export_examples(plan, entry["values"]):
                    supplied = list(sample)
                    self.assert_exact(solve(supplied), expected, f"{label}: export result")
                    self.assert_exact(supplied, sample, f"{label}: export mutated input")
                for invalid in (None, (), [True], [1.0], ["1"], [legacy.MIN_VALUE - 1], [legacy.MAX_VALUE + 1],
                                [0] * (plan["maxItems"] + 1)):
                    with self.assertRaises(ValueError, msg=label):
                        solve(invalid)
                self.report["pythonExports"] += 1

    def verify_zan_exports(self, entries):
        helper = LEGACY_PATH.with_name("verify_list_zan.ps1")
        directory = self.directory / f"zan-exports-{self.id().rsplit('.', 1)[-1]}"
        directory.mkdir()
        self.assertTrue(1 <= len(entries) <= 64, "Zan verifier supports 1 to 64 exports")
        with patch.object(legacy, "zan_source", zan_source), patch.object(legacy, "export_examples", export_examples):
            legacy.emit_zan_harness(directory, entries)
        commands = (
            ("compile", [self.pwsh, "-NoProfile", "-NonInteractive", "-File", helper,
                         "-Sdk", self.sdk, "-Directory", directory, "-SolutionCount", len(entries)], 2760),
            ("execute", [directory / "assert-list.exe"], 60),
        )
        self.report["zanExportLabels"] = [entry["label"] for entry in entries]
        for label, command, timeout in commands:
            child = self.run_child(label, command, directory, timeout=timeout)
            self.report["zanVerification"][label] = {"returnCode": child.returncode, "stdout": child.stdout, "stderr": child.stderr}
            diagnostics = child.stdout + child.stderr
            self.assertEqual(child.returncode, 0, diagnostics)
            self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertIn(f"Verified {len(entries)} Zan exports", child.stdout)
        self.report["zanExports"] = len(entries)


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
    tests = ListFrequencyTests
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
    tests.directory = Path(tempfile.mkdtemp(prefix="list-frequency-", dir=scratch_root))
    tests.report = {
        "frozen": [], "grid": [], "invalidRequests": [], "pythonExports": 0, "zanExports": 0, "zanVerification": {},
        "executable": str(tests.exe), "baselineExecutable": str(tests.baseline_exe), "checkpoint": str(tests.checkpoint),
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
