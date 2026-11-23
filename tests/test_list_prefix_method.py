"""Verify published list prefix methods across CLI processes with Python -I -B."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

OCCURRENCE_PATH = Path(__file__).with_name("test_list_occurrence.py").resolve()
spec = importlib.util.spec_from_file_location("list_occurrence_harness", OCCURRENCE_PATH)
occurrence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(occurrence)
legacy = occurrence.legacy

TEXT_CASE = {
    "text": "Keep the second occurrence of each value", "scope": "prefix", "minimum": 2, "maximum": 2,
    "maxItems": 66, "budget": occurrence.TABLE_BYTES, "counter": "byte-table",
}
SAMPLES = (
    [8, 4, 4, 8, 8, 4, 8, 4, 0, 0],
    [1023, -1024, -1024, 0, 1023, 0, -1024, 1023, 0],
    [],
)


def manifest(version):
    return {"schemaVersion": 1, "architecture": "bounded-list-prefix-method-v1", "version": version}


class ListPrefixMethodTests(unittest.TestCase):
    assert_exact = occurrence.ListOccurrenceTests.assert_exact
    run_child = occurrence.ListOccurrenceTests.run_child
    assert_response = occurrence.ListOccurrenceTests.assert_response
    verify_python_exports = occurrence.ListOccurrenceTests.verify_python_exports

    @classmethod
    def setUpClass(cls):
        cls.version = legacy.load_json(cls.checkpoint)["version"]

    def run_agent(self, label, *arguments):
        child = self.run_child(label, [self.exe, *arguments], self.directory)
        self.assertNotIn("memory leak detected", (child.stdout + child.stderr).casefold(), label)
        return child

    def assert_error(self, child, label):
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertNotEqual(child.returncode, 0, diagnostics)
        self.assertIn("ERROR:", diagnostics)

    def assert_published(self, child, path, version):
        self.assertEqual(child.returncode, 0, f"{path}\n{child.stdout}\n{child.stderr}")
        self.assertTrue(child.stdout.strip(), str(path))
        self.assert_exact(legacy.load_json(path), manifest(version), str(path))

    def publish(self, label, kind, version, path):
        child = self.run_agent(label, "list-method-publish", kind, path)
        self.assert_published(child, path, version)

    def solve(self, label, request, method=None, *, error=False):
        output = self.directory / f"{label}-response.json"
        arguments = ["list-solve", self.checkpoint, request, output]
        inputs = [self.checkpoint, request]
        if method is not None:
            arguments.append(method)
            inputs.append(method)
        before = {path: path.read_bytes() for path in inputs}
        child = self.run_agent(label, *arguments)
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents, f"{label}: {path.name} changed")
        if error:
            self.assert_error(child, label)
            self.assertFalse(output.exists(), f"{label}: failed command wrote a response")
            return
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertEqual(child.returncode, 0, diagnostics)
        self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
        return {"returnCode": child.returncode, "stdout": child.stdout, "stderr": child.stderr,
                "response": legacy.load_json(output)}

    def test_round_trip_and_rollback(self):
        scan, adaptive = self.directory / "method-a.json", self.directory / "method-b.json"
        self.publish("publish-scan", "scan", 1, scan)
        scan_bytes = scan.read_bytes()
        self.publish("publish-adaptive", "adaptive", 2, adaptive)
        adaptive_bytes = adaptive.read_bytes()
        self.assert_error(self.run_agent("publish-existing", "list-method-publish", "adaptive", scan), "publish-existing")
        self.assertEqual(scan.read_bytes(), scan_bytes)

        structured = {**TEXT_CASE, "maximum": 3, "target": "Zan"}
        low_budget = {**structured, "budget": occurrence.TABLE_BYTES - 1, "counter": "scan"}
        exports = {}
        for form, case in (("text", TEXT_CASE), ("structured", structured), ("low-budget", low_budget)):
            default_plan = occurrence.expected_plan(case)
            requirement = ({"text": occurrence.frequency.request_text(case)} if form == "text"
                           else {"requirement": occurrence.structured_requirement(default_plan)})
            for index, values in enumerate(SAMPLES):
                label = f"{form}-{index}"
                with self.subTest(case=label):
                    request = self.directory / f"{label}-request.json"
                    legacy.write_json(request, {**requirement, "values": values})
                    responses = {}
                    for name, method, version, counter in (
                        ("scan", scan, 1, "scan"),
                        ("adaptive", adaptive, 2, case["counter"]),
                        ("rollback", scan, 1, "scan"),
                        ("legacy", None, None, case["counter"]),
                    ):
                        step = f"{label}-{name}"
                        plan = occurrence.expected_plan({**case, "counter": counter})
                        expected = {"status": 0, "detail": "", "version": self.version, "plan": plan,
                                    "execution": occurrence.execution(plan, values)}
                        if version is not None:
                            expected["methodVersion"] = version
                        response = self.assert_response(self.solve(step, request, method), expected, step)
                        responses[name] = response
                        source = response["source"]
                        if plan["target"]:
                            occurrence.zan_source(source, plan)
                        else:
                            self.assertIs(type(source), str, step)
                            key = (json.dumps(plan, sort_keys=True), source)
                            exports.setdefault(key, {"label": step, "plan": plan, "source": source, "values": SAMPLES})
                    self.assert_exact(responses["rollback"], responses["scan"], f"{label}: rollback")
                    adaptive_response = responses["adaptive"].copy()
                    del adaptive_response["methodVersion"]
                    self.assert_exact(adaptive_response, responses["legacy"], f"{label}: legacy response")

        self.assertEqual(scan.read_bytes(), scan_bytes)
        self.assertEqual(adaptive.read_bytes(), adaptive_bytes)
        self.report = {"pythonExports": 0}
        with patch.multiple(occurrence.frequency, python_ast=occurrence.python_ast, export_examples=occurrence.export_examples):
            self.verify_python_exports(list(exports.values()))

    def test_rejects_malformed_methods_and_non_prefix_requests(self):
        request = self.directory / "invalid-method-request.json"
        legacy.write_json(request, {"text": occurrence.frequency.request_text(TEXT_CASE), "values": SAMPLES[0]})
        valid = manifest(2)
        encoded = json.dumps(valid)
        for label, contents in {
            "unknown-schema": json.dumps({**valid, "schemaVersion": 2}),
            "unknown-architecture": json.dumps({**valid, "architecture": "other"}),
            "unknown-version": json.dumps({**valid, "version": 3}),
            "duplicate-key": encoded[:-1] + ', "version": 2}',
            "extra-field": json.dumps({**valid, "extra": 0}),
            "truncated": encoded[:-1],
        }.items():
            with self.subTest(case=label):
                method = self.directory / f"{label}.json"
                method.write_text(contents, encoding="utf-8")
                self.solve(label, request, method, error=True)

        method = self.directory / "non-prefix-method.json"
        self.publish("publish-non-prefix-control", "adaptive", 2, method)
        for label, clause in (("whole-count", "Keep values that occur exactly twice"),
                              ("unique", "Preserve the first occurrence of each value")):
            with self.subTest(case=label):
                request = self.directory / f"{label}-request.json"
                text = occurrence.frequency.request_text({**TEXT_CASE, "text": clause, "filter": "all"})
                legacy.write_json(request, {"text": text, "values": SAMPLES[0]})
                control = self.solve(f"{label}-legacy", request)["response"]
                self.assert_exact(control["status"], 0, label)
                self.solve(label, request, method, error=True)

    def test_concurrent_publish_to_one_path(self):
        path = self.directory / "concurrent-method.json"
        start = Barrier(2, timeout=10)
        kinds = (("scan", 1), ("adaptive", 2))

        def publish(kind):
            start.wait()
            return self.run_agent(f"race-{kind}", "list-method-publish", kind, path)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(publish, (kind for kind, _ in kinds)))
        self.assertEqual(sum(child.returncode == 0 for child in results), 1)
        for (kind, version), child in zip(kinds, results):
            if child.returncode == 0:
                self.assert_published(child, path, version)
            else:
                self.assert_error(child, f"race-{kind}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    tests = ListPrefixMethodTests
    tests.exe, tests.checkpoint = arguments.exe.resolve(), arguments.checkpoint.resolve()
    for path in (tests.exe, tests.checkpoint):
        if not path.is_file():
            parser.error(f"required file does not exist: {path}")
    scratch_root = legacy.PROJECT / "_scratch"
    scratch_root.mkdir(exist_ok=True)
    tests.directory = Path(tempfile.mkdtemp(prefix="list-prefix-method-", dir=scratch_root))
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
