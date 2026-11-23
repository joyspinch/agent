"""Verify a bounded list-learning run with Python -I -B and the current Zan SDK."""

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ARTIFACTS = CONFIG = EXE = SDK = SCRATCH = None
MIN_VALUE, MAX_VALUE = -1024, 1023
MAX_ITEMS, MAX_VERSION = 2048, 1_000_000
BITMAP_BYTES, BITMAP_WORDS = 256, 64
BUCKET_ENDS = (16, 128, MAX_ITEMS)
BUILD_SIZES = ((8, 16), (64, 128), (256, 512))
CONFIRMATION_SIZES = ((7, 15), (63, 127), (255, 511))
CHECKPOINT_FIELDS = {"schemaVersion", "architecture", "version", "choices", "trainingResumeSupported"}
DIMENSIONS = {
    "input": "integer list input",
    "unique": "stable uniqueness",
    "filter": "filter",
    "output": "output",
    "maxItems": "input item limit",
    "workspaceBytes": "workspace byte limit",
    "target": "target",
}
CLAUSE_GROUPS = {
    "input": [("input is an integer list", "given a list of integers")],
    "unique": [("preserve the first occurrence of each value", "remove duplicates in original order")],
    "filter": [
        ("keep all values", "keep every value"),
        ("keep only positive values", "keep values greater than zero"),
        ("keep only nonnegative values", "keep values at least zero"),
        ("keep only negative values", "keep values less than zero"),
    ],
    "output": [("return the list", "return the ordered list"), ("return the count", "return the number of unique values")],
    "target": [("target a portable script", "use python"), ("target a native build", "use zan")],
}
CLAUSES = {
    spelling: (field, value)
    for field, alternatives in CLAUSE_GROUPS.items()
    for value, spellings in enumerate(alternatives)
    for spelling in spellings
}
BOUNDS = (
    ("maxItems", r"(?:at most (-?[0-9]+) input items|limit input to (-?[0-9]+) items)", 1, MAX_ITEMS),
    ("workspaceBytes", r"(?:allow (-?[0-9]+) workspace bytes|workspace limit is (-?[0-9]+) bytes)", 0, 4096),
)
PREDICATES = (lambda value: True, lambda value: value > 0, lambda value: value >= 0, lambda value: value < 0)
FILTER_REJECTIONS = (None, "value <= 0", "value < 0", "value >= 0")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_json(path):
    def object_from_pairs(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f"{path}: duplicate JSON key")
        return result

    def reject_constant(token):
        raise ValueError(f"{path}: invalid JSON constant {token}")

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=object_from_pairs, parse_constant=reject_constant)


def write_json(path, value):
    path.write_text(json.dumps(value, allow_nan=False, ensure_ascii=True), encoding="utf-8")


def bucket(limit):
    return next(index for index, end in enumerate(BUCKET_ENDS) if limit <= end)


def parse_clauses(text):
    """Recognize the bounded clause grammar with anchored regular expressions and a set per dimension."""
    require(type(text) is str and len(text.encode("utf-8")) <= 1536, "invalid requirement text")
    require(re.fullmatch(r"[A-Za-z0-9 .\-\t\r\n]*", text) is not None, "invalid requirement character")
    assigned = {field: set() for field in DIMENSIONS}
    conflicts, unsupported = [], []
    for raw in re.split(r"[.\r\n]", text):
        clause = " ".join(raw.lower().split())
        if not clause:
            continue
        if clause in CLAUSES:
            field, value = CLAUSES[clause]
        else:
            for field, pattern, minimum, maximum in BOUNDS:
                match = re.fullmatch(pattern, clause)
                if match:
                    value = int(next(group for group in match.groups() if group is not None))
                    break
            else:
                unsupported.append(f"Unsupported clause: {clause}")
                continue
            if not minimum <= value <= maximum:
                unsupported.append(f"Out of range for {DIMENSIONS[field]}: {clause}")
                continue
        seen = assigned[field]
        if seen and value not in seen:
            conflicts.append(field)
        seen.add(value)
    if conflicts:
        return 2, f"Conflicting clauses for {DIMENSIONS[conflicts[0]]}", None
    if unsupported:
        return 1, unsupported[0], None
    missing = [DIMENSIONS[field] for field, seen in assigned.items() if not seen]
    if missing:
        return 1, "Missing clauses for " + ", ".join(missing), None
    return 0, "", {field: next(iter(assigned[field])) for field in ("filter", "output", "maxItems", "workspaceBytes", "target")}


def valid_values(values, maximum=MAX_ITEMS):
    return type(values) is list and len(values) <= maximum and all(type(value) is int and MIN_VALUE <= value <= MAX_VALUE for value in values)


def execution(plan, values):
    """Model stable order and scan cost through first positions, without executing either algorithm."""
    require(valid_values(values, plan["maxItems"]), "values exceed the list contract")
    predicate = PREDICATES[plan["filter"]]
    accepted = [(index, value) for index, value in enumerate(values) if predicate(value)]
    unique = list(dict.fromkeys(value for _, value in accepted))
    if plan["algorithm"] == 1:
        work = BITMAP_WORDS + len(accepted)
    else:
        first = {value: index for index, value in reversed(accepted)}
        work = sum(min(index, first[value] + 1) for index, value in accepted)
    return {
        "items": unique if plan["output"] == 0 else [],
        "count": len(unique),
        "work": work,
        "workspaceBytes": BITMAP_BYTES if plan["algorithm"] == 1 else 0,
    }


def reference_result(text, values, knowledge):
    status, detail, plan = parse_clauses(text)
    result = {"status": status, "detail": detail, "version": knowledge["version"], "plan": plan, "execution": None, "source": ""}
    if plan is not None:
        choice = knowledge["choices"][bucket(plan["maxItems"])]
        plan["algorithm"] = choice if plan["workspaceBytes"] >= BITMAP_BYTES else 0
        result["execution"] = execution(plan, values)
    return result


def checkpoint(version, choices):
    return {
        "schemaVersion": 1,
        "architecture": "bounded-list-policy-v1",
        "version": version,
        "choices": choices,
        "trainingResumeSupported": False,
    }


def build_probe(size):
    return [(29 * index + size) % 2048 - 1024 for index in range(size)]


def confirmation_probe(size):
    middle = [(113 * index + 17 + size) % 1024 - 512 for index in range(2, size - 3)]
    return [1023, -1024, *middle, 1023, 0, -1024]


def training_reference():
    evidence = {}
    winners = []
    for prefix, sizes, make_probe in (("build", BUILD_SIZES, build_probe), ("confirmation", CONFIRMATION_SIZES, confirmation_probe)):
        scan, bitmap = [], []
        inputs = []
        for group in sizes:
            probes = [make_probe(size) for size in group]
            inputs.extend(probes)
            works = [execution({"filter": 0, "output": 0, "maxItems": len(values), "algorithm": algorithm}, values)["work"]
                     for algorithm in (0, 1) for values in probes]
            scan.append(sum(works[:len(probes)]))
            bitmap.append(sum(works[len(probes):]))
        evidence[prefix + "Inputs"] = inputs
        evidence["scanWork" if prefix == "build" else "confirmationScanWork"] = scan
        evidence["bitmapWork" if prefix == "build" else "confirmationBitmapWork"] = bitmap
        winners.append([bitmap_work < scan_work for scan_work, bitmap_work in zip(scan, bitmap)])
    choices = [int(build and confirmation) for build, confirmation in zip(*winners)]
    return {"passed": True, "probes": len(evidence["buildInputs"]), "validationCases": len(evidence["confirmationInputs"]), **evidence}, choices


def python_ast(source, plan):
    """Allow exactly the plan-bound function AST before any generated Python can run."""
    require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    lines = [
        "def solve(values):",
        f"    if type(values) is not list or len(values) > {plan['maxItems']}:",
        '        raise ValueError("Expected a list within the item limit")',
        "    for value in values:",
        f"        if type(value) is not int or value < {MIN_VALUE} or value > {MAX_VALUE}:",
        '            raise ValueError("List item is outside the integer domain")',
        "    count = 0" if plan["output"] else "    result = []",
    ]
    if plan["algorithm"]:
        lines.extend([f"    seen = bytearray({BITMAP_BYTES})", "    for value in values:"])
    else:
        lines.append("    for i, value in enumerate(values):")
    rejection = FILTER_REJECTIONS[plan["filter"]]
    if rejection:
        lines.extend([f"        if {rejection}:", "            continue"])
    if plan["algorithm"]:
        lines.extend([
            f"        offset = value + {-MIN_VALUE}",
            "        slot = offset // 8",
            "        mask = 1 << (offset % 8)",
            "        if (seen[slot] & mask) != 0:",
            "            continue",
            "        seen[slot] |= mask",
        ])
    else:
        lines.extend([
            "        j = 0",
            "        while j < i and values[j] != value:",
            "            j += 1",
            "        if j < i:",
            "            continue",
        ])
    lines.extend(["        count += 1", "    return count"] if plan["output"] else ["        result.append(value)", "    return result"])
    actual = ast.parse(source, filename="<generated-list-python>")
    expected = ast.parse("\n".join(lines))
    require(ast.dump(actual) == ast.dump(expected), "generated Python differs from the plan's permitted AST")
    return actual


def zan_source(source, plan):
    """Check the entire source before placing the original artifact in an isolated namespace."""
    count_only, bitmap = plan["output"], plan["algorithm"]
    imports = "using System;\n" if count_only else "using System;\nusing System.Collections.Generic;\n"
    lines = [
        "public class ListSolution {",
        f"    public static {'int' if count_only else 'int[]'} Solve(int[] values) {{",
        f"        if (values == null || values.Length > {plan['maxItems']}) {{",
        '            throw new ArgumentException("Expected an array within the item limit");',
        "        }",
        "        for (int i = 0; i < values.Length; i = i + 1) {",
        "            int value = values[i];",
        f"            if (value < {MIN_VALUE} || value > {MAX_VALUE}) {{",
        '                throw new ArgumentException("List item is outside the integer domain");',
        "            }",
        "        }",
        "",
        "        int count = 0;" if count_only else "        List<int> result = new List<int>();",
    ]
    if bitmap:
        lines.append(f"        int[] seen = new int[{BITMAP_WORDS}];")
    lines.extend(["        for (int i = 0; i < values.Length; i = i + 1) {", "            int value = values[i];"])
    rejection = FILTER_REJECTIONS[plan["filter"]]
    if rejection:
        lines.extend([f"            if ({rejection}) {{", "                continue;", "            }"])
    if bitmap:
        lines.extend([
            f"            int offset = value + {-MIN_VALUE};",
            "            int word = offset / 32;",
            "            int mask = 1 << (offset % 32);",
            "            if ((seen[word] & mask) != 0) {",
            "                continue;",
            "            }",
            "            seen[word] = seen[word] | mask;",
        ])
    else:
        lines.extend([
            "            int j = 0;",
            "            while (j < i && values[j] != value) {",
            "                j = j + 1;",
            "            }",
            "            if (j < i) {",
            "                continue;",
            "            }",
        ])
    lines.extend([
        "            count = count + 1;" if count_only else "            result.Add(value);",
        "        }",
        "        return count;" if count_only else "        return result.ToArray();",
        "    }",
        "}",
        "",
    ])
    body = "\n".join(lines)
    require(source == imports + "\n" + body, "generated Zan differs from the plan's supported source")
    return imports, source[len(imports) + 1:]


def export_examples(plan, values):
    endpoints = [0, 1023, -1024, -993, -992, 31, 32, 1023, -1024, 0, -1, 1, 31, 32]
    for sample in (values, [], endpoints[:plan["maxItems"]], [0] * plan["maxItems"]):
        expected = execution(plan, sample)
        yield sample, expected["count"] if plan["output"] else expected["items"]


def verify_python_exports(manifest):
    require(sys.flags.isolated and sys.dont_write_bytecode, "generated Python requires -I -B")
    exports = load_json(manifest)
    for entry in exports:
        plan, label = entry["plan"], entry["label"]
        tree = python_ast(entry["source"], plan)
        allowed = {"ValueError": ValueError, "type": type, "list": list, "int": int, "len": len,
                   "enumerate": enumerate, "bytearray": bytearray}
        namespace = {"__builtins__": allowed}
        exec(compile(tree, "<generated-list-python>", "exec"), namespace)
        solve = namespace["solve"]
        for values, expected in export_examples(plan, entry["values"]):
            supplied = list(values)
            actual = solve(supplied)
            require(type(actual) is type(expected) and actual == expected, f"{label}: export produced {actual!r}, expected {expected!r}")
            require(supplied == values, f"{label}: export mutated input")
        invalid = (None, (), [True], [1.0], ["1"], [MIN_VALUE - 1], [MAX_VALUE + 1], [0] * (plan["maxItems"] + 1))
        for index, values in enumerate(invalid):
            try:
                solve(values)
            except ValueError:
                continue
            raise ValueError(f"{label}: Python export accepted invalid fixture {index}")
    print(f"Verified {len(exports)} Python exports")


def array_literal(values):
    if values and any(values):
        return "new int[] {" + ", ".join(map(str, values)) + "}"
    return f"new int[{len(values)}]"


def emit_zan_harness(directory, exports):
    case_functions, calls = [], []
    for index, entry in enumerate(exports):
        plan = entry["plan"]
        imports, body = zan_source(entry["source"], plan)
        (directory / f"solution-{index}.zan").write_text(f"{imports}\nnamespace Export{index};\n\n{body}", encoding="utf-8", newline="\n")
        solve = f"Export{index}.ListSolution.Solve"
        lines = [f"    private static void Check{index}() {{"]
        for case_index, (values, expected) in enumerate(export_examples(plan, entry["values"])):
            variables = f"values{case_index}"
            label = f"Export {index} sample {case_index}"
            lines.append(f"        int[] {variables} = {array_literal(values)};")
            if plan["output"]:
                lines.append(f'        AssertExports.Require({solve}({variables}) == {expected}, "{label} count");')
            else:
                lines.append(f'        AssertExports.Items({solve}({variables}), {array_literal(expected)}, "{label} items");')
            lines.append(f'        AssertExports.Items({variables}, {array_literal(values)}, "{label} input");')
        invalid = ("null", f"new int[{plan['maxItems'] + 1}]", array_literal([MIN_VALUE - 1]), array_literal([MAX_VALUE + 1]))
        for case_index, value in enumerate(invalid):
            rejected = f"rejected{case_index}"
            lines.extend([
                f"        bool {rejected} = false;",
                f"        try {{ {solve}({value}); }} catch (ArgumentException error) {{ {rejected} = true; }}",
                f'        AssertExports.Require({rejected}, "Export {index} accepted invalid sample {case_index}");',
            ])
        case_functions.extend([*lines, "    }", ""])
        calls.append(f"        AssertExports.Check{index}();")
    harness = [
        "using System;",
        "",
        "public class AssertExports {",
        "    private static void Require(bool condition, string detail) {",
        "        if (!condition) { throw new InvalidOperationException(detail); }",
        "    }",
        "",
        "    private static void Items(int[] actual, int[] expected, string detail) {",
        "        AssertExports.Require(actual != null && actual.Length == expected.Length, detail);",
        "        for (int i = 0; i < expected.Length; i = i + 1) {",
        "            AssertExports.Require(actual[i] == expected[i], detail);",
        "        }",
        "    }",
        "",
        *case_functions,
        "    public static int Main() {",
        *calls,
        f'        Console.WriteLine("Verified {len(exports)} Zan exports");',
        "        return 0;",
        "    }",
        "}",
        "",
    ]
    (directory / "assert-list.zan").write_text("\n".join(harness), encoding="utf-8", newline="\n")


def canonical_text(maximum=16, workspace=256):
    return ("Input is an integer list. Preserve the first occurrence of each value. Keep all values. Return the list. "
            f"At most {maximum} input items. Allow {workspace} workspace bytes. Use Python.")


def mutated_objects(document, replacements):
    for key in sorted(document):
        yield f"missing-{key}", json.dumps({name: value for name, value in document.items() if name != key})
    for key, values in replacements.items():
        for index, value in enumerate(values):
            yield f"invalid-{key}-{index}", json.dumps({**document, key: value})


class ListLearningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_json(CONFIG)
        cls.report = load_json(ARTIFACTS / "results.json")
        cls.training, choices = training_reference()
        cls.checkpoints = {"baseline": checkpoint(0, [0, 0, 0]), "learned": checkpoint(1, choices)}
        cls.paths = {"baseline": ARTIFACTS / "base-student.json", "learned": ARTIFACTS / "student.json"}

    def assert_exact(self, actual, expected, label):
        self.assertIs(type(actual), type(expected), label)
        if type(expected) is dict:
            self.assertEqual(actual.keys(), expected.keys(), label)
            for key in expected:
                self.assert_exact(actual[key], expected[key], f"{label}.{key}")
        elif type(expected) is list:
            self.assertEqual(len(actual), len(expected), label)
            for index, (item, reference) in enumerate(zip(actual, expected)):
                self.assert_exact(item, reference, f"{label}[{index}]")
        else:
            self.assertEqual(actual, expected, label)

    def run_child(self, label, command, directory, timeout=60):
        log = directory / f"{label}.log"
        command = [str(argument) for argument in command]
        result = None
        try:
            result = subprocess.run(
                command, cwd=directory, capture_output=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return result
        except (OSError, subprocess.TimeoutExpired) as error:
            result = error
            raise
        finally:
            stdout, stderr = getattr(result, "stdout", None), getattr(result, "stderr", None)
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            log.write_text(
                f"argv={json.dumps(command)}\ncwd={directory}\nreturncode={getattr(result, 'returncode', None)}\n"
                f"--- stdout ---\n{stdout or '<empty>'}\n--- stderr ---\n{stderr or '<empty>'}\n",
                encoding="utf-8",
            )

    def solve(self, checked, request, directory, label, *, malformed=False):
        output = directory / f"{label}-response.json"
        before_checkpoint, before_request = checked.read_bytes(), request.read_bytes()
        self.assertFalse(output.exists(), str(output))
        child = self.run_child(label, [EXE, "list-solve", checked, request, output], directory)
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(checked.read_bytes(), before_checkpoint, f"{label}: checkpoint changed")
        self.assertEqual(request.read_bytes(), before_request, f"{label}: request changed")
        if malformed:
            self.assertNotEqual(child.returncode, 0, diagnostics)
            self.assertIn("ERROR:", diagnostics)
            self.assertFalse(output.exists(), f"{label}: malformed input wrote a response")
            return None
        self.assertEqual(child.returncode, 0, diagnostics)
        self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
        return load_json(output)

    def assert_solution(self, actual, text, values, knowledge, label):
        expected = reference_result(text, values, knowledge)
        self.assertIs(type(actual), dict, label)
        self.assertEqual(actual.keys(), expected.keys(), label)
        for key in expected.keys() - {"source"}:
            self.assert_exact(actual[key], expected[key], f"{label}.{key}")
        if expected["status"]:
            self.assert_exact(actual["source"], "", f"{label}.source")
        elif expected["plan"]["target"] == 0:
            python_ast(actual["source"], expected["plan"])
        else:
            zan_source(actual["source"], expected["plan"])

    def test_training_split_costs_and_checkpoint_choices(self):
        self.assertEqual(self.report.keys(), {"experiment", "training", "during", "cases"})
        self.assertEqual(self.report["experiment"], "bounded-list-learning-v1")
        training = self.report["training"]
        self.assertEqual(training.keys(), self.training.keys() | {"foregroundThread", "workerThread"})
        for key, value in self.training.items():
            self.assert_exact(training[key], value, f"training.{key}")
        for field in ("foregroundThread", "workerThread"):
            self.assertIs(type(training[field]), int, field)
            self.assertGreater(training[field], 0, field)
        self.assertNotEqual(training["foregroundThread"], training["workerThread"])

        build, confirmation = [{tuple(values) for values in training[key]} for key in ("buildInputs", "confirmationInputs")]
        self.assertEqual(len(build), training["probes"])
        self.assertEqual(len(confirmation), training["validationCases"])
        frozen = {tuple(case["values"]) for case in self.config["cases"]}
        self.assertFalse(build & confirmation)
        self.assertFalse(frozen & (build | confirmation))
        for variant, path in self.paths.items():
            self.assert_exact(load_json(path), self.checkpoints[variant], path.name)

    def test_frozen_config_report_and_during_snapshot(self):
        self.assertEqual(self.config.keys(), {"schemaVersion", "cases"})
        self.assert_exact(self.config["schemaVersion"], 1, "config.schemaVersion")
        cases = self.config["cases"]
        self.assertIs(type(cases), list)
        self.assertTrue(1 <= len(cases) <= 32)
        self.assertIs(type(self.report["cases"]), list)
        self.assertEqual(len(self.report["cases"]), len(cases))
        ids, statuses, alias_fields, changed_buckets = set(), set(), set(), set()
        for case, row in zip(cases, self.report["cases"]):
            label = case["id"]
            with self.subTest(case=label):
                self.assertEqual(case.keys(), {"id", "text", "values"})
                self.assertIs(type(label), str)
                self.assertTrue(1 <= len(label.encode("utf-8")) <= 64)
                self.assertNotIn(label, ids)
                ids.add(label)
                self.assertTrue(valid_values(case["values"]))
                self.assertEqual(row.keys(), case.keys() | self.checkpoints.keys())
                for key in case:
                    self.assert_exact(row[key], case[key], f"{label}.{key}")
                for variant, knowledge in self.checkpoints.items():
                    self.assert_solution(row[variant], case["text"], case["values"], knowledge, f"{label}.{variant}")
                statuses.add(row["learned"]["status"])
                if row["learned"]["status"] == 0:
                    plan = row["learned"]["plan"]
                    if plan["algorithm"] != row["baseline"]["plan"]["algorithm"]:
                        changed_buckets.add(bucket(plan["maxItems"]))
                    normalized = {" ".join(clause.lower().split()) for clause in re.split(r"[.\r\n]", case["text"])}
                    for field, groups in CLAUSE_GROUPS.items():
                        if any(spelling in normalized for group in groups for spelling in group[1:]):
                            alias_fields.add(field)
        self.assertEqual(statuses, {0, 1, 2}, "frozen cases should cover acceptance, missing/unsupported, and conflict")
        self.assertTrue(alias_fields, "frozen cases must exercise accepted aliases")
        self.assertEqual(changed_buckets, {index for index, choice in enumerate(self.checkpoints["learned"]["choices"]) if choice})
        during = self.report["during"]
        first = self.report["cases"][0]
        self.assertEqual(first["baseline"]["status"], 0)
        self.assert_exact(during, {"id": first["id"], "result": first["baseline"]}, "during")

    def test_checkpoint_restore_and_rollback_in_fresh_processes(self):
        directory = SCRATCH / "restore with spaces"
        directory.mkdir()
        originals = {variant: path.read_bytes() for variant, path in self.paths.items()}
        restored = directory / "active policy.json"
        for index, (case, row) in enumerate(zip(self.config["cases"], self.report["cases"])):
            request = directory / f"request-{index}.json"
            write_json(request, {key: case[key] for key in ("text", "values")})
            for variant in ("learned", "baseline"):
                with self.subTest(case=case["id"], variant=variant):
                    restored.write_bytes(originals[variant])
                    label = f"case-{index}-{variant}"
                    actual = self.solve(restored, request, directory, label)
                    self.assert_solution(actual, case["text"], case["values"], self.checkpoints[variant], label)
                    self.assert_exact(actual, row[variant], label)
        request = directory / "rollback request.json"
        values = [1023, 0, -1024, 1023, 0]
        text = canonical_text(129)
        write_json(request, {"text": text, "values": values})
        for step, variant in enumerate(("baseline", "learned", "damaged", "baseline", "learned")):
            restored.write_bytes(originals[variant] if variant != "damaged" else b'{"version":1')
            label = f"rollback-{step}-{variant}"
            actual = self.solve(restored, request, directory, label, malformed=variant == "damaged")
            if variant != "damaged":
                self.assert_solution(actual, text, values, self.checkpoints[variant], label)
        for variant, path in self.paths.items():
            self.assertEqual(path.read_bytes(), originals[variant], path.name)

    def test_planning_boundaries_use_declared_limit_and_workspace(self):
        directory = SCRATCH / "planning"
        directory.mkdir()
        values = [31, 0, -1024, 31, -993, -992, 1023, 1023]
        for maximum, workspace in [(16, 256), (17, 256), (128, 256), (129, 255), (129, 256), (2048, 4096)]:
            label = f"limit-{maximum}-workspace-{workspace}"
            with self.subTest(maximum=maximum, workspace=workspace):
                text = canonical_text(maximum, workspace)
                request = directory / f"{label}-request.json"
                write_json(request, {"text": text, "values": values})
                actual = self.solve(self.paths["learned"], request, directory, label)
                self.assert_solution(actual, text, values, self.checkpoints["learned"], label)

    def test_malformed_checkpoint_rejected_without_output(self):
        directory = SCRATCH / "bad-checkpoints"
        directory.mkdir()
        request = directory / "valid-request.json"
        write_json(request, {"text": canonical_text(), "values": []})
        valid = self.checkpoints["learned"]
        self.assertEqual(valid.keys(), CHECKPOINT_FIELDS)
        malformed = {
            "empty": "", "truncated": "{", "non-object": "[]", "trailing-data": json.dumps(valid) + " null",
            "duplicate": json.dumps(valid)[:-1] + ',"version":1}',
            "extra": json.dumps({**valid, "trainingHistory": []}),
            "invalid-zero-version-bitmap": json.dumps(checkpoint(0, [0, 1, 0])),
            "nonfinite": json.dumps({**valid, "version": "OVERFLOW"}).replace('"OVERFLOW"', "1e999"),
        }
        malformed.update(mutated_objects(valid, {
            "schemaVersion": (2, True), "architecture": ("other", 1), "version": (-1, MAX_VERSION + 1, 1.5, True),
            "choices": ([], [0, 1], [0, 1, 1, 0], [0, 1, 2], [0, 1, -1], [0, 1, 0.5], [0, 1, True], [0, 1, "1"], None),
            "trainingResumeSupported": (True, "false", 0),
        }))
        for label, content in malformed.items():
            with self.subTest(damage=label):
                path = directory / f"{label}.json"
                path.write_text(content, encoding="utf-8")
                self.solve(path, request, directory, label, malformed=True)

    def test_malformed_request_rejected_without_output(self):
        directory = SCRATCH / "bad-requests"
        directory.mkdir()
        valid = {"text": canonical_text(), "values": []}
        malformed = {
            "empty": "", "truncated": "{", "non-object": "[]", "trailing-data": json.dumps(valid) + " null",
            "duplicate": json.dumps(valid)[:-1] + ',"values":[1]}',
            "extra": json.dumps({**valid, "id": "not-a-request-field"}),
            "nonfinite": json.dumps({**valid, "values": ["OVERFLOW"]}).replace('"OVERFLOW"', "1e999"),
        }
        malformed.update(mutated_objects(valid, {
            "text": (None, 1, valid["text"] + "!", valid["text"] + "é", "a" * 1537),
            "values": (None, {}, [False], [1.5], ["1"], [None], [MIN_VALUE - 1], [MAX_VALUE + 1], [0] * 17, [0] * (MAX_ITEMS + 1)),
        }))
        for label, content in malformed.items():
            with self.subTest(damage=label):
                path = directory / f"{label}.json"
                path.write_text(content, encoding="utf-8")
                self.solve(self.paths["learned"], path, directory, label, malformed=True)

    def test_generated_python_and_zan_from_full_artifacts(self):
        exports = {0: [], 1: []}
        for case, row in zip(self.config["cases"], self.report["cases"]):
            for variant, model in self.checkpoints.items():
                reference = reference_result(case["text"], case["values"], model)
                plan = reference["plan"]
                if plan is not None:
                    label = f"{case['id']}/{variant}"
                    source = row[variant]["source"]
                    exports[plan["target"]].append({"source": source, "plan": plan, "label": label, "values": case["values"]})
        for target, entries in exports.items():
            self.assertEqual({(entry["plan"]["algorithm"], entry["plan"]["output"]) for entry in entries},
                             {(0, 0), (0, 1), (1, 0), (1, 1)}, f"target {target}: frozen exports must exercise all algorithm / output pairs")

        python_directory = SCRATCH / "generated-python"
        python_directory.mkdir()
        manifest = python_directory / "exports.json"
        write_json(manifest, exports[0])
        python = self.run_child("execute-exports", [sys.executable, "-I", "-B", Path(__file__).resolve(), "--python-exports", manifest], python_directory)
        self.assertEqual(python.returncode, 0, python.stdout + python.stderr)
        self.assertIn(f"Verified {len(exports[0])} Python exports", python.stdout)

        zan_directory = SCRATCH / "generated-zan"
        zan_directory.mkdir()
        for index, entry in enumerate(exports[1]):
            print(f"Zan export {index}: {entry['label']}")
        emit_zan_harness(zan_directory, exports[1])
        helper = Path(__file__).with_name("verify_list_zan.ps1").resolve()
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell 7 is required for the SDK build gate")
        build = self.run_child("compile-exports", [pwsh, "-NoProfile", "-NonInteractive", "-File", helper,
                                                  "-Sdk", SDK, "-Directory", zan_directory, "-SolutionCount", len(exports[1])],
                               zan_directory, timeout=2760)
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        self.assertNotIn("memory leak detected", (build.stdout + build.stderr).casefold())
        exe = zan_directory / "assert-list.exe"
        self.assertTrue(exe.is_file() and exe.stat().st_size > 0)
        zan = self.run_child("execute-exports", [exe], zan_directory)
        self.assertEqual(zan.returncode, 0, zan.stdout + zan.stderr)
        self.assertNotIn("memory leak detected", (zan.stdout + zan.stderr).casefold())
        self.assertIn(f"Verified {len(exports[1])} Zan exports", zan.stdout)


def main():
    global ARTIFACTS, CONFIG, EXE, SDK, SCRATCH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--sdk", type=Path, default=PROJECT.parent / "zan-lang")
    parser.add_argument("--python-exports", type=Path, help=argparse.SUPPRESS)
    arguments, remaining = parser.parse_known_args()
    if arguments.python_exports is not None:
        verify_python_exports(arguments.python_exports.resolve())
        return 0
    if any(path is None for path in (arguments.artifacts, arguments.config, arguments.exe)):
        parser.error("--artifacts, --config and --exe are required")
    ARTIFACTS, CONFIG, EXE, SDK = (path.resolve() for path in (arguments.artifacts, arguments.config, arguments.exe, arguments.sdk))
    if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not EXE.is_file() or not (SDK / "scripts" / "build_gate.ps1").is_file():
        parser.error("--artifacts, --config, --exe and --sdk must identify an existing run, config, executable and SDK")
    scratch_root = PROJECT / "_scratch"
    scratch_root.mkdir(exist_ok=True)
    SCRATCH = Path(tempfile.mkdtemp(prefix="list-verifier-", dir=scratch_root))
    tests = unittest.main(argv=[sys.argv[0], *remaining], verbosity=2, exit=False)
    if tests.result.wasSuccessful():
        shutil.rmtree(SCRATCH)
        return 0
    print(f"Retained verifier inputs, outputs and subprocess logs in {SCRATCH}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
