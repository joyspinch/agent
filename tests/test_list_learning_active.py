"""Independently verify a bounded active list-learning run with Python -I -B."""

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

LEGACY_PATH = Path(__file__).with_name("test_list_learning.py").resolve()
spec = importlib.util.spec_from_file_location("list_learning_legacy", LEGACY_PATH)
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)

ARTIFACTS = CONFIG = SDK = SCRATCH = None
ALGORITHMS = range(3)
VARIANT_FILES = {"baseline": "base-student.json", "fixed": "fixed-student.json", "learned": "student.json"}
ACTIVE_ARCHITECTURE = "bounded-list-policy-v2"
PROBE_SIZES = ((8, 16, 7, 15), (64, 128, 63, 127), (256, 512, 255, 511))
legacy_python_ast = legacy.python_ast
legacy_zan_source = legacy.zan_source


def execution(plan, values):
    if plan["algorithm"] < 2:
        return legacy.execution(plan, values)
    legacy.require(legacy.valid_values(values, plan["maxItems"]), "values exceed the list contract")
    accepted = list(filter(legacy.PREDICATES[plan["filter"]], values))
    unique = list(dict.fromkeys(accepted))
    needs_bitmap = len(unique) > 1
    work = legacy.BITMAP_WORDS + len(accepted) + 1 if needs_bitmap else max(0, len(accepted) - 1)
    return {
        "items": [] if plan["output"] else unique,
        "count": len(unique),
        "work": work,
        "workspaceBytes": legacy.BITMAP_BYTES if needs_bitmap else 0,
    }


def reference_result(text, values, knowledge):
    result = legacy.reference_result(text, values, knowledge)
    plan = result["plan"]
    if plan is not None and plan["algorithm"] == 2:
        result["execution"] = execution(plan, values)
    return result


def checkpoint(version, choices):
    result = legacy.checkpoint(version, choices)
    if 2 in choices:
        result.update(schemaVersion=2, architecture=ACTIVE_ARCHITECTURE)
    return result


def probe_work(values, algorithms=ALGORITHMS):
    plan = {"filter": 0, "output": 0, "maxItems": len(values)}
    return [execution({**plan, "algorithm": algorithm}, values)["work"] for algorithm in algorithms]


def expected_bucket(sizes, seed_work):
    seed, pool_size, repeat_size, distinct_size = sizes
    pool = (
        legacy.build_probe(pool_size),
        [legacy.MAX_VALUE] * pool_size,
        [legacy.MAX_VALUE] * (pool_size - 1) + [legacy.MIN_VALUE],
    )
    confirmation = (
        [legacy.MIN_VALUE] * repeat_size,
        [(113 * index + 17 + distinct_size) % 1024 - 512 for index in range(distinct_size)],
    )

    def measurement(values):
        return {"values": values, "work": probe_work(values), "correct": True}

    top_two = sorted(ALGORITHMS, key=lambda algorithm: (seed_work[algorithm], algorithm))[:2]
    # Predict the scores independently. The report records measurements only for the fixed and selected pool inputs.
    predicted = [probe_work(values, top_two) for values in pool]
    scores = [abs(first - second) for first, second in predicted]
    selected = scores.index(max(scores))
    fixed_probe, selected_probe = measurement(pool[0]), measurement(pool[selected])
    confirmed = [measurement(values) for values in confirmation]

    def best(probe):
        return min(ALGORITHMS, key=lambda algorithm: (seed_work[algorithm] + probe["work"][algorithm], algorithm))

    fixed, preferred = best(fixed_probe), best(selected_probe)
    confirmation_work = [sum(probe["work"][algorithm] for probe in confirmed) for algorithm in ALGORITHMS]
    expected = {
        "seed": measurement(legacy.build_probe(seed)),
        "fixedProbe": fixed_probe,
        "selectedProbe": selected_probe,
        "confirmation": confirmed,
        "scores": scores,
        "selectedIndex": selected,
        "fixedChoice": fixed,
        "activeChoice": preferred if confirmation_work[preferred] < confirmation_work[fixed] else fixed,
    }
    return expected, [expected["seed"]["values"], *pool, *confirmation]


def python_ast(source, plan):
    if plan["algorithm"] < 2:
        return legacy_python_ast(source, plan)
    legacy.require(type(source) is str and 0 < len(source) <= 8192, "invalid Python export length")
    initial = "count = 0" if plan["output"] else "result = []"
    append = "count += 1" if plan["output"] else "result.append(value)"
    result = "count" if plan["output"] else "result"
    rejection = legacy.FILTER_REJECTIONS[plan["filter"]]
    filter_lines = f"        if {rejection}:\n            continue\n" if rejection else ""
    minimum, maximum = legacy.MIN_VALUE, legacy.MAX_VALUE
    sentinel = minimum - 1
    expected = ast.parse(f'''def solve(values):
    if type(values) is not list or len(values) > {plan['maxItems']}:
        raise ValueError("Expected a list within the item limit")
    for value in values:
        if type(value) is not int or value < {minimum} or value > {maximum}:
            raise ValueError("List item is outside the integer domain")
    {initial}
    first = {sentinel}
    seen = None
    for value in values:
{filter_lines}        if seen is None:
            if value == first:
                continue
            if first == {sentinel}:
                first = value
                {append}
                continue
            seen = bytearray({legacy.BITMAP_BYTES})
            first_offset = first + {-minimum}
            seen[first_offset // 8] = 1 << (first_offset % 8)
        offset = value + {-minimum}
        slot = offset // 8
        mask = 1 << (offset % 8)
        if (seen[slot] & mask) != 0:
            continue
        seen[slot] |= mask
        {append}
    return {result}
''')
    actual = ast.parse(source, filename="<generated-list-python>")
    legacy.require(ast.dump(actual) == ast.dump(expected), "generated Python differs from the lazy plan's permitted AST")
    return actual


def zan_source(source, plan):
    if plan["algorithm"] < 2:
        return legacy_zan_source(source, plan)
    append = "count = count + 1;" if plan["output"] else "result.Add(value);"
    minimum = legacy.MIN_VALUE
    sentinel = minimum - 1
    eager = f"        int[] seen = new int[{legacy.BITMAP_WORDS}];\n"
    lazy = f"        int first = {sentinel};\n        int[] seen = null;\n"
    offset = f"            int offset = value + {-minimum};\n"
    transition = f"""            if (seen == null) {{
                if (value == first) {{
                    continue;
                }}
                if (first == {sentinel}) {{
                    first = value;
                    {append}
                    continue;
                }}
                seen = new int[{legacy.BITMAP_WORDS}];
                int firstOffset = first + {-minimum};
                seen[firstOffset / 32] = 1 << (firstOffset % 32);
            }}
{offset}"""
    legacy.require(type(source) is str and lazy in source and transition in source, "generated Zan lacks the lazy bitmap transition")
    # Verify the entire common structure with the legacy allowlist after matching both lazy-only blocks.
    normalized = source.replace(lazy, eager, 1).replace(transition, offset, 1)
    imports, _ = legacy_zan_source(normalized, {**plan, "algorithm": 1})
    return imports, source[len(imports) + 1:]


class ActiveListLearningTests(unittest.TestCase):
    assert_exact = legacy.ListLearningTests.assert_exact
    run_child = legacy.ListLearningTests.run_child
    solve = legacy.ListLearningTests.solve

    @classmethod
    def setUpClass(cls):
        cls.config = legacy.load_json(CONFIG)
        cls.report = legacy.load_json(ARTIFACTS / "results.json")
        cls.paths = {variant: ARTIFACTS / filename for variant, filename in VARIANT_FILES.items()}
        cls.checkpoints = {
            "baseline": checkpoint(0, [0, 0, 0]),
            "fixed": checkpoint(1, [0, 1, 1]),
            "learned": checkpoint(2, [0, 2, 2]),
        }

    def assert_solution(self, actual, text, values, knowledge, label):
        expected = reference_result(text, values, knowledge)
        self.assertIs(type(actual), dict, label)
        self.assertEqual(actual.keys(), expected.keys(), label)
        for field in expected.keys() - {"source"}:
            self.assert_exact(actual[field], expected[field], f"{label}.{field}")
        plan = expected["plan"]
        if plan is None:
            self.assert_exact(actual["source"], "", f"{label}.source")
        elif plan["target"] == 0:
            python_ast(actual["source"], plan)
        else:
            zan_source(actual["source"], plan)
        return plan

    def test_training_selection_confirmation_and_publication(self):
        self.assertEqual(self.report.keys(), {"experiment", "training", "during", "cases"})
        self.assert_exact(self.report["experiment"], "bounded-list-active-v2", "experiment")
        training = self.report["training"]
        self.assertEqual(training.keys(), {"passed", "foregroundThread", "workerThread", "buckets"})
        for field in ("foregroundThread", "workerThread"):
            self.assertIs(type(training[field]), int, field)
            self.assertGreater(training[field], 0, field)
        self.assertNotEqual(training["foregroundThread"], training["workerThread"])
        self.assertIs(type(training["buckets"]), list)
        self.assertEqual(len(training["buckets"]), len(PROBE_SIZES))

        fixed, active, probe_inputs = [], [], []
        correct = True
        for index, (bucket, sizes) in enumerate(zip(training["buckets"], PROBE_SIZES)):
            label = f"training.buckets[{index}]"
            self.assert_exact(bucket["seed"]["work"], probe_work(legacy.build_probe(sizes[0])), f"{label}.seed.work")
            expected, inputs = expected_bucket(sizes, bucket["seed"]["work"])
            self.assert_exact(bucket, expected, label)
            probe_inputs.extend(tuple(values) for values in inputs)
            fixed.append(expected["fixedChoice"])
            active.append(expected["activeChoice"])
            measured = [bucket[field] for field in ("seed", "fixedProbe", "selectedProbe")] + bucket["confirmation"]
            correct = correct and all(probe["correct"] for probe in measured)
        self.assertEqual(len(probe_inputs), len(set(probe_inputs)), "seed, pool and confirmation inputs must be distinct")
        held_out = {tuple(case["values"]) for case in self.config["cases"]}
        self.assertFalse(held_out.intersection(probe_inputs), "a held-out input occurs in the probe data")
        published = correct and active != fixed
        self.assert_exact(training["passed"], published, "training.passed")
        self.assertTrue(published, "the active run must demonstrate a confirmed improvement")
        self.assert_exact(checkpoint(1, fixed), self.checkpoints["fixed"], "fixed choices from training")
        self.assert_exact(checkpoint(2, active), self.checkpoints["learned"], "active choices from training")
        for variant, path in self.paths.items():
            self.assert_exact(legacy.load_json(path), self.checkpoints[variant], path.name)

    def test_held_out_results_and_foreground_snapshot(self):
        self.assertEqual(self.config.keys(), {"schemaVersion", "cases"})
        self.assert_exact(self.config["schemaVersion"], 2, "config.schemaVersion")
        cases, rows = self.config["cases"], self.report["cases"]
        self.assertIs(type(cases), list)
        self.assertTrue(1 <= len(cases) <= 32)
        self.assertIs(type(rows), list)
        self.assertEqual(len(rows), len(cases))
        ids, guarded, changed_buckets = set(), set(), set()
        total_fixed = total_learned = 0
        for case, row in zip(cases, rows):
            label = case["id"]
            self.assertEqual(case.keys(), {"id", "text", "values"})
            self.assertIs(type(label), str)
            self.assertTrue(1 <= len(label.encode("utf-8")) <= 64)
            self.assertNotIn(label, ids)
            ids.add(label)
            self.assertTrue(legacy.valid_values(case["values"]))
            self.assertEqual(row.keys(), case.keys() | self.checkpoints.keys())
            for field in case:
                self.assert_exact(row[field], case[field], f"{label}.{field}")
            for variant, policy in self.checkpoints.items():
                self.assert_solution(row[variant], case["text"], case["values"], policy, f"{label}.{variant}")
            plan = row["learned"]["plan"]
            if plan is None:
                continue
            fixed, learned = row["fixed"]["execution"], row["learned"]["execution"]
            total_fixed += fixed["work"]
            total_learned += learned["work"]
            if plan["algorithm"] == 2:
                changed_buckets.add(legacy.bucket(plan["maxItems"]))
            if learned["count"] <= 1:
                profile = "empty" if not case["values"] else "full-filter" if learned["count"] == 0 else "single"
                self.assertLessEqual(learned["work"], fixed["work"], f"{label}: {profile} work")
                self.assertLessEqual(learned["workspaceBytes"], fixed["workspaceBytes"], f"{label}: {profile} workspace")
                if plan["algorithm"] == 2:
                    guarded.add(profile)
        self.assertEqual(changed_buckets, {1, 2}, "held-out cases must exercise both changed buckets")
        self.assertEqual(guarded, {"empty", "full-filter", "single"}, "held-out lazy cases must exercise each guarded profile")
        self.assertLess(total_learned, total_fixed, "held-out total work must improve over the fixed policy")
        print(f"Held-out total work: fixed={total_fixed}, learned={total_learned}")
        first = rows[0]
        self.assert_exact(self.report["during"], {"id": first["id"], "result": first["fixed"]}, "during")

    def test_restore_checkpoints_in_fresh_processes(self):
        directory = SCRATCH / "restore with spaces"
        directory.mkdir()
        originals = {variant: path.read_bytes() for variant, path in self.paths.items()}
        restored = directory / "restored policy.json"
        for index, (case, row) in enumerate(zip(self.config["cases"], self.report["cases"])):
            request = directory / f"request-{index}.json"
            text, values = case["text"], case["values"]
            legacy.write_json(request, {"text": text, "values": values})
            # The same path is overwritten between processes, including rollback from schema 2 to schema 1.
            for variant in ("learned", "fixed", "baseline"):
                with self.subTest(case=case["id"], variant=variant):
                    restored.write_bytes(originals[variant])
                    label = f"case-{index}-{variant}"
                    actual = self.solve(restored, request, directory, label)
                    self.assert_solution(actual, text, values, self.checkpoints[variant], label)
                    self.assert_exact(actual, row[variant], label)
        for variant, path in self.paths.items():
            self.assertEqual(path.read_bytes(), originals[variant], path.name)

    def test_malformed_active_checkpoint_rejected_without_output(self):
        directory = SCRATCH / "bad-checkpoints"
        directory.mkdir()
        request = directory / "valid-request.json"
        legacy.write_json(request, {"text": legacy.canonical_text(129), "values": [1023, -1024]})
        old, new = (self.checkpoints[variant] for variant in ("fixed", "learned"))
        malformed = {
            "old-with-lazy": json.dumps({**old, "choices": new["choices"]}),
            "old-with-new-architecture": json.dumps({**old, "architecture": ACTIVE_ARCHITECTURE}),
            "new-with-old-architecture": json.dumps({**new, "architecture": old["architecture"]}),
            "new-without-lazy": json.dumps({**new, "choices": old["choices"]}),
            "zero-version-with-lazy": json.dumps({**new, "version": 0}),
            "truncated": '{"schemaVersion":2',
            "duplicate": json.dumps(new)[:-1] + ',"choices":[0,2,2]}',
            "extra": json.dumps({**new, "trainingHistory": []}),
        }
        malformed.update(legacy.mutated_objects(new, {
            "schemaVersion": (True, 3),
            "architecture": (None, "unknown"),
            "version": (-1, legacy.MAX_VERSION + 1, 2.5, True),
            "choices": (None, [0, 2], [0, 2, 2, 0], [0, 2, -1], [0, 2, 3], [0, 2, 1.5], [0, 2, True], [0, 2, "2"]),
            "trainingResumeSupported": (True, "false", 0),
        }))
        for label, document in malformed.items():
            with self.subTest(damage=label):
                path = directory / f"{label}.json"
                path.write_text(document, encoding="utf-8")
                self.solve(path, request, directory, label, malformed=True)

    def test_generated_python_and_zan(self):
        exports = {0: [], 1: []}
        for case, row in zip(self.config["cases"], self.report["cases"]):
            for variant, policy in self.checkpoints.items():
                label = f"{case['id']}/{variant}"
                response = row[variant]
                plan = self.assert_solution(response, case["text"], case["values"], policy, label)
                if plan is not None:
                    exports[plan["target"]].append({"source": response["source"], "plan": plan, "label": label, "values": case["values"]})
        for target, entries in exports.items():
            self.assertEqual({entry["plan"]["algorithm"] for entry in entries}, set(ALGORITHMS), f"target {target} algorithm coverage")
            self.assertEqual({entry["plan"]["output"] for entry in entries if entry["plan"]["algorithm"] == 2}, {0, 1},
                             f"target {target} lazy output coverage")

        python_directory = SCRATCH / "generated-python"
        python_directory.mkdir()
        manifest = python_directory / "exports.json"
        legacy.write_json(manifest, exports[0])
        child = self.run_child("execute-exports", [sys.executable, "-I", "-B", Path(__file__).resolve(), "--python-exports", manifest], python_directory)
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertIn(f"Verified {len(exports[0])} Python exports", child.stdout)

        helper = LEGACY_PATH.with_name("verify_list_zan.ps1")
        pwsh = shutil.which("pwsh")
        self.assertIsNotNone(pwsh, "PowerShell 7 is required for the SDK build gate")
        # The existing compiler helper accepts at most 64 solutions per invocation.
        for start in range(0, len(exports[1]), 64):
            entries = exports[1][start:start + 64]
            directory = SCRATCH / f"generated-zan-{start}"
            directory.mkdir()
            legacy.write_json(directory / "exports.json", entries)
            with patch.object(legacy, "zan_source", zan_source):
                legacy.emit_zan_harness(directory, entries)
            build = self.run_child("compile-exports", [pwsh, "-NoProfile", "-NonInteractive", "-File", helper,
                                                       "-Sdk", SDK, "-Directory", directory, "-SolutionCount", len(entries)],
                                   directory, timeout=2760)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            self.assertNotIn("memory leak detected", (build.stdout + build.stderr).casefold())
            exe = directory / "assert-list.exe"
            self.assertTrue(exe.is_file() and exe.stat().st_size > 0)
            child = self.run_child("execute-exports", [exe], directory)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
            self.assertNotIn("memory leak detected", (child.stdout + child.stderr).casefold())
            self.assertIn(f"Verified {len(entries)} Zan exports", child.stdout)


def main():
    global ARTIFACTS, CONFIG, SDK, SCRATCH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--sdk", type=Path, default=legacy.PROJECT.parent / "zan-lang")
    parser.add_argument("--python-exports", type=Path, help=argparse.SUPPRESS)
    arguments, remaining = parser.parse_known_args()
    if arguments.python_exports is not None:
        with patch.object(legacy, "python_ast", python_ast):
            legacy.verify_python_exports(arguments.python_exports.resolve())
        return 0
    if any(path is None for path in (arguments.artifacts, arguments.config, arguments.exe)):
        parser.error("--artifacts, --config and --exe are required")
    ARTIFACTS, CONFIG, legacy.EXE, SDK = (path.resolve() for path in (arguments.artifacts, arguments.config, arguments.exe, arguments.sdk))
    if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not legacy.EXE.is_file() or not (SDK / "scripts" / "build_gate.ps1").is_file():
        parser.error("--artifacts, --config, --exe and --sdk must identify an existing run, config, executable and SDK")
    scratch_root = legacy.PROJECT / "_scratch"
    scratch_root.mkdir(exist_ok=True)
    SCRATCH = Path(tempfile.mkdtemp(prefix="list-active-verifier-", dir=scratch_root))
    tests = unittest.main(argv=[sys.argv[0], *remaining], verbosity=2, exit=False)
    if tests.result.wasSuccessful():
        shutil.rmtree(SCRATCH)
        return 0
    print(f"Retained verifier inputs, outputs and subprocess logs in {SCRATCH}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
