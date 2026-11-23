"""Verify task snapshot publication, activation and reads with Python -I -B and --exe."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest


_spec = importlib.util.spec_from_file_location("task_routing_fixtures", Path(__file__).with_name("test_task_routing.py"))
routing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(routing)

PUBLISHED_INDEX = routing.EVIDENCE / "runs/requirement-export-gate/methods.rgi"
SIGNED_PUBLICATION = routing.EVIDENCE / "runs/requirement-signed-publication"
PLAIN = "plain-1"
METHOD = "method-3"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_bytes())


def file_bytes(path):
    return path.read_bytes() if path.is_file() else None


class TaskSnapshotTests(unittest.TestCase):
    write = routing.TaskRoutingTests.write
    run_native = routing.TaskRoutingTests.run_native
    assert_exact = routing.TaskRoutingTests.assert_exact
    corrupt_bucket = routing.TaskRoutingTests.corrupt_bucket

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="task snapshots ")
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name).resolve()
        self.documents = self.directory / "documents"
        self.snapshots = self.directory / "import files"
        self.root = self.directory / "snapshot root"
        self.reader_cwd = self.directory / "reader cwd"
        for directory in (self.documents, self.snapshots, self.root, self.reader_cwd):
            directory.mkdir()
        self.active = self.root / "active.json"
        self.list_source = Path(shutil.copyfile(routing.LIST_CHECKPOINT, self.snapshots / "student.json"))
        self.method_source = Path(shutil.copyfile(routing.LIST_METHOD, self.snapshots / "induced.json"))
        self.index_source = Path(shutil.copyfile(PUBLISHED_INDEX, self.snapshots / "methods.rgi"))
        self.index_digest = sha256(self.index_source.read_bytes())
        knowledge = read_json(self.list_source)
        self.list_version = knowledge["version"]
        self.plain_list = self.snapshots / "plain student.json"
        self.plain_list.write_text(json.dumps({**knowledge, "version": self.list_version + 1}), encoding="utf-8")

        text, _ = routing.PUBLISHED_TASK
        list_request = {"schemaVersion": 1, "text": routing.LIST_TEXT, "values": routing.VALUES}
        whole = {"text": "Keep values that occur exactly twice", "minimum": 2, "maximum": 2,
                 "maxItems": 66, "budget": 768, "counter": "scan", "output": "count"}
        self.requests = {
            "prefix": self.write("prefix-request", list_request),
            "whole": self.write("whole-request", {**list_request, "text": routing.occurrence.frequency.request_text(whole)}),
            "expression": self.write("expression-request", {"schemaVersion": 1, "text": text}),
            "pipeline": self.write("pipeline-request", {**list_request, "text": f"{routing.LIST_TEXT}; Then compute {text}"}),
            "graph": self.write("graph-request", {"schemaVersion": 2, "values": list_request["values"], "stages": [
                {"kind": "list", "input": -1, "text": routing.LIST_TEXT},
                {"kind": "expression", "text": text, "values": 0},
                {"kind": "expression", "text": "x", "x": 1},
            ]}),
            "text-graph": self.write("text-graph-request", {
                "schemaVersion": 3, "values": list_request["values"],
                "text": f"{routing.LIST_TEXT}. Compute count of the result. Compute negate the result as flipped. "
                        f"Compute {text.replace('values', 'result flipped')} as score. Return result score",
            }),
        }

    def release(self, version):
        return self.root / f"release-{version}"

    def modules_document(self, *, method=True, relative=False):
        def path(source):
            return source.relative_to(self.directory).as_posix() if relative else str(source)

        document = {"schemaVersion": 1,
                    "listCheckpoint": path(self.list_source if method else self.plain_list),
                    "expressionCheckpoint": path(self.index_source), "expressionSha256": self.index_digest}
        if method:
            document["listMethod"] = path(self.method_source)
        return document

    def run_snapshot(self, command, root, version, *arguments, cwd, reject):
        argv = [str(self.exe), f"task-snapshot-{command}", str(root), version, *map(str, arguments)]
        child = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                               check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        diagnostics = f"cwd={cwd}\nargv={argv!r}\n{child.stdout}\n{child.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(child.returncode, 1 if reject else 0, diagnostics)
        if reject:
            self.assertIn("ERROR:", diagnostics)

    def publish(self, version, modules, *, root=None, reject=False):
        root = self.root if root is None else root
        pointer = self.directory / root / "active.json"
        before = file_bytes(pointer)
        self.run_snapshot("publish", root, version, modules, cwd=self.directory, reject=reject)
        self.assertEqual(file_bytes(pointer), before, "publish changed active.json")

    def activate(self, version, *, root=None, reject=False):
        root = self.root if root is None else root
        pointer = self.reader_cwd / root / "active.json"
        if reject:
            before = file_bytes(pointer)
            self.run_snapshot("activate", root, version, cwd=self.reader_cwd, reject=True)
            self.assertEqual(file_bytes(pointer), before, "failed activation changed active.json")
        else:
            self.run_snapshot("activate", root, version, cwd=self.reader_cwd, reject=False)
            manifest = (pointer.parent / f"release-{version}" / "release.json").read_bytes()
            active = read_json(pointer)
            self.assertIs(type(active["schemaVersion"]), int)
            self.assertEqual(active["schemaVersion"], 2)
            self.assertEqual(active["version"], version)
            self.assertEqual(active["manifestSha256"], sha256(manifest))

    def solve(self, label, route, *, modules=None, reject=False, switching=False):
        request = self.requests[route]
        if modules is None:
            cwd = self.reader_cwd
            modules = Path("..") / self.root.name / "active.json"
        else:
            cwd = self.directory
        inputs = (request,) if switching else (request, cwd / modules)
        output = self.documents / f"{label}-reply.json"
        self.run_native(label, "task-solve", modules, request, output=output, inputs=inputs, cwd=cwd, reject=reject)
        if not reject:
            return read_json(output)

    def assert_release(self, version, *, method=True):
        release = self.release(version)
        components = {"list.json": self.list_source if method else self.plain_list,
                      "expression.rgi": self.index_source}
        if method:
            components["method.json"] = self.method_source
        self.assertEqual({path.name for path in release.iterdir()}, {*components, "release.json"})
        manifest = read_json(release / "release.json")
        self.assertEqual(manifest["version"], version)
        for name, source in components.items():
            original = source.read_bytes()
            self.assertEqual((release / name).read_bytes(), original, name)
            self.assertEqual(manifest[f"{Path(name).stem}Sha256"], sha256(original), name)
        if not method:
            self.assertNotIn("methodSha256", manifest)

    def assert_prefix_version(self, reply, *, method):
        self.assertEqual(reply["schemaVersion"], 1)
        self.assertEqual(reply["module"], "list")
        result = reply["result"]
        self.assertEqual(result["status"], 0)
        self.assertEqual(result["execution"]["items"], [7, 4])
        self.assertEqual(result["version"], self.list_version if method else self.list_version + 1)
        if method:
            self.assertEqual(result["methodVersion"], 3)
        else:
            self.assertNotIn("methodVersion", result)

    def test_publish_activate_and_rollback_from_another_cwd(self):
        plain = self.write("plain-modules", self.modules_document(method=False, relative=True))
        method = self.write("method-modules", self.modules_document())
        old = self.solve("legacy-plain", "prefix", modules=plain)
        new = {route: self.solve(f"legacy-method-{route}", route, modules=method) for route in self.requests}
        self.assert_prefix_version(old, method=False)
        self.assert_prefix_version(new["prefix"], method=True)
        for route in ("expression", "pipeline", "graph", "text-graph"):
            self.assertEqual(new[route]["module"], route)
            self.assertEqual(new[route]["result"]["status"], 0)
        expected = {"type": 0, "scalar": sum(v ** 4 for v in (7, 4))}
        self.assertEqual(new["pipeline"]["result"]["value"], expected)
        self.assertEqual(new["graph"]["result"]["value"], expected)
        self.assertEqual(new["text-graph"]["result"]["value"], expected)

        self.publish(PLAIN, plain.relative_to(self.directory), root=self.root.relative_to(self.directory))
        self.assert_release(PLAIN, method=False)
        self.assertFalse(self.active.exists())
        self.solve("before-activation", "prefix", reject=True)
        self.activate(PLAIN, root=Path("..") / self.root.name)
        self.assert_exact(self.solve("plain-active", "prefix"), old, "first activation")

        self.publish(METHOD, method)
        self.assert_release(METHOD)
        self.assert_exact(self.solve("after-publish", "prefix"), old, "publication alone")
        committed = {path: path.read_bytes() for path in self.release(PLAIN).iterdir()}
        self.publish(PLAIN, method, reject=True)
        self.assertEqual({path: path.read_bytes() for path in self.release(PLAIN).iterdir()}, committed)

        # Leave neither the legacy documents nor their original artifact files available to readers.
        plain.unlink()
        method.unlink()
        shutil.rmtree(self.snapshots)
        self.activate(METHOD)
        for route, expected in new.items():
            with self.subTest(route=route):
                self.assert_exact(self.solve(f"relocated-{route}", route), expected, route)
        self.activate(PLAIN)
        self.assert_exact(self.solve("rolled-back", "prefix"), old, "rollback")

    def test_import_accepts_already_signed_index(self):
        proof = read_json(SIGNED_PUBLICATION / "modules.json")["expressionSignature"]
        # The publisher trust bundle remains available as an external policy input.
        trust = Path(shutil.copyfile(SIGNED_PUBLICATION / "publisher.pem", self.documents / "publisher.pem"))
        document = self.modules_document(relative=True)
        del document["expressionSha256"]
        document["expressionSignature"] = {**proof, "trustedKeys": trust.relative_to(self.directory).as_posix()}
        signed = self.write("signed-modules", document)
        expected = self.solve("legacy-signed", "expression", modules=signed)
        self.assertEqual(expected["result"]["status"], 0)

        signature = proof["signature"]
        wrong = ("0" if signature[0] != "0" else "1") + signature[1:]
        invalid = self.write("invalid-signature", {**document, "expressionSignature": {
            **document["expressionSignature"], "signature": wrong}})
        self.publish("invalid-signature", invalid, reject=True)
        self.assertFalse((self.release("invalid-signature") / "release.json").exists())

        self.publish("signed", signed)
        self.assert_release("signed")
        signed.unlink()
        shutil.rmtree(self.snapshots)
        self.activate("signed")
        self.assert_exact(self.solve("signed-snapshot", "expression"), expected, "signed snapshot after import")

    def test_root_must_exist_and_versions_are_safe(self):
        modules = self.write("valid-modules", self.modules_document())
        missing = self.directory / "missing root"
        self.publish(PLAIN, modules, root=missing, reject=True)
        self.activate(PLAIN, root=missing, reject=True)
        self.assertFalse(missing.exists())

        for version in ("0", "a" + "-" * 62 + "9"):
            with self.subTest(valid_version=version):
                self.publish(version, modules)
                self.activate(version)
        committed = {path.name for path in self.root.iterdir()}
        for version in ("", "-start", "end-", "UPPER", "with_underscore", "with space", "é", "a" * 65,
                        "..", "../escaped", "nested/version", r"nested\version"):
            with self.subTest(invalid_version=version):
                self.publish(version, modules, reject=True)
                self.activate(version, reject=True)
                self.assertEqual({path.name for path in self.root.iterdir()}, committed)
        self.activate("missing-version", reject=True)

    def test_invalid_imports_never_commit(self):
        valid = self.modules_document()
        self.publish(PLAIN, self.write("initial-modules", valid))
        self.activate(PLAIN)
        bad_json = self.write("bad-checkpoint", "{")
        bad_index = self.snapshots / "bad.rgi"
        bad_index.write_bytes(b"not a requirement index")
        absent = self.snapshots / "absent.json"
        wrong_digest = ("0" if self.index_digest[0] != "0" else "1") + self.index_digest[1:]
        no_proof = {key: value for key, value in valid.items() if key != "expressionSha256"}
        for label, document in (
            ("no-proof", no_proof),
            ("wrong-digest", {**valid, "expressionSha256": wrong_digest}),
            ("wrong-schema", {**valid, "schemaVersion": 2}),
            ("missing-list", {**valid, "listCheckpoint": str(absent)}),
            ("invalid-list", {**valid, "listCheckpoint": str(bad_json)}),
            ("missing-method", {**valid, "listMethod": str(absent)}),
            ("invalid-method", {**valid, "listMethod": str(bad_json)}),
            ("missing-index", {**valid, "expressionCheckpoint": str(self.snapshots / "absent.rgi")}),
            ("invalid-index", {**valid, "expressionCheckpoint": str(bad_index),
                               "expressionSha256": sha256(bad_index.read_bytes())}),
        ):
            with self.subTest(import_case=label):
                self.publish(label, self.write(label, document), reject=True)
                self.assertFalse((self.release(label) / "release.json").exists())
                self.activate(label, reject=True)

    def test_republish_interrupted_release_and_replace_stale_activation(self):
        plain = self.write("plain-modules", self.modules_document(method=False))
        method = self.write("method-modules", self.modules_document())
        self.publish(PLAIN, plain)
        self.activate(PLAIN)
        expected = self.solve("before-interruption", "prefix")
        self.assert_prefix_version(expected, method=False)

        release = self.release(METHOD)
        release.mkdir()
        for filename in ("list.json", "method.json", "expression.rgi", ".release.pending"):
            (release / filename).write_bytes(b"partial write")
        pending = self.root / ".active.pending"
        pending.write_bytes(b'{"schemaVersion":2,"version":')
        self.activate(METHOD, reject=True)
        self.assert_exact(self.solve("interrupted-read", "prefix"), expected, "interrupted activation")

        unexpected = release / "unrelated.txt"
        unexpected.write_bytes(b"keep this file")
        self.publish(METHOD, method, reject=True)
        self.assertEqual(unexpected.read_bytes(), b"keep this file")
        self.assertFalse((release / "release.json").exists())
        unexpected.unlink()
        self.publish(METHOD, method)
        self.assert_release(METHOD)
        self.assert_exact(self.solve("resumed-publish", "prefix"), expected, "before resumed activation")
        pending.write_bytes(b'{"schemaVersion":2,"version":')
        self.activate(METHOD)
        self.assert_prefix_version(self.solve("resumed-activate", "prefix"), method=True)

    def test_activation_checks_all_components_and_solves_check_only_selected_ones(self):
        self.publish(PLAIN, self.write("plain-modules", self.modules_document(method=False)))
        self.publish(METHOD, self.write("method-modules", self.modules_document()))
        self.activate(METHOD)
        expected = {route: self.solve(f"clean-{route}", route) for route in self.requests}
        for route, reply in expected.items():
            self.assertEqual(reply["result"]["status"], 0, route)
        text, _ = routing.PUBLISHED_TASK
        slots = {routing.scale.slot_for(word) for word in routing.expression.tokens(text)}
        self.assertNotIn(routing.scale.slot_for("x"), slots)
        # Damage an unqueried index bucket so selected reads need the whole-file hash to detect it.
        damaged_index = self.corrupt_bucket("damaged", self.index_source.read_bytes(), "x").read_bytes()
        for filename, selected in (
            ("list.json", {"prefix", "whole", "pipeline", "graph", "text-graph"}),
            ("method.json", {"prefix", "pipeline", "graph", "text-graph"}),
            ("expression.rgi", {"expression", "pipeline", "graph", "text-graph"}),
        ):
            artifact = self.release(METHOD) / filename
            original = artifact.read_bytes()
            if filename == "expression.rgi":
                changed = damaged_index
            else:
                document = json.loads(original)
                changed = json.dumps(dict(reversed(document.items())), separators=(",", ":")).encode("utf-8")
                self.assertEqual(json.loads(changed), document)
            self.assertNotEqual(changed, original)
            self.assertEqual(len(changed), len(original))
            for fault in ("changed", "missing"):
                with self.subTest(component=filename, fault=fault):
                    self.activate(METHOD)
                    try:
                        if fault == "changed":
                            artifact.write_bytes(changed)
                        else:
                            artifact.unlink()
                        for route, reply in expected.items():
                            label = f"{filename}-{fault}-{route}"
                            result = self.solve(label, route, reject=route in selected)
                            if route not in selected:
                                self.assert_exact(result, reply, label)
                        self.activate(PLAIN)
                        self.activate(METHOD, reject=True)
                    finally:
                        artifact.write_bytes(original)

    def test_solve_binds_the_exact_manifest_to_the_active_pointer(self):
        self.publish(PLAIN, self.write("plain-modules", self.modules_document(method=False)))
        self.publish(METHOD, self.write("method-modules", self.modules_document()))
        self.activate(METHOD)
        manifest = self.release(METHOD) / "release.json"
        original = manifest.read_bytes()
        active = self.active.read_bytes()
        pointer = json.loads(active)

        manifest.write_bytes(original + b"\n")
        self.solve("manifest-byte-change", "prefix", reject=True)
        manifest.unlink()
        self.solve("manifest-missing", "prefix", reject=True)
        self.activate(METHOD, reject=True)

        # A matching digest is insufficient if the manifest is incomplete or names another version.
        document = json.loads(original)
        for label, altered in (
            ("incomplete", {key: value for key, value in document.items() if key != "listSha256"}),
            ("wrong-version", {**document, "version": PLAIN}),
        ):
            with self.subTest(manifest=label):
                data = json.dumps(altered).encode("utf-8")
                manifest.write_bytes(data)
                self.active.write_text(json.dumps({**pointer, "manifestSha256": sha256(data)}), encoding="utf-8")
                self.solve(f"manifest-{label}", "prefix", reject=True)
                self.activate(METHOD, reject=True)
        manifest.write_bytes(original)

        for label, document in (
            ("wrong-schema", {**pointer, "schemaVersion": 3}),
            ("wrong-version", {**pointer, "version": PLAIN}),
            ("unsafe-version", {**pointer, "version": "../method-3"}),
            ("missing-digest", {key: value for key, value in pointer.items() if key != "manifestSha256"}),
            ("wrong-digest", {**pointer, "manifestSha256": sha256(b"unrelated manifest")}),
        ):
            with self.subTest(pointer=label):
                self.active.write_text(json.dumps(document), encoding="utf-8")
                self.solve(f"pointer-{label}", "prefix", reject=True)
        self.active.write_bytes(active)
        self.assert_prefix_version(self.solve("pointer-restored", "prefix"), method=True)

    def test_interleaved_solvers_see_only_complete_versions(self):
        expected = {}
        for version, method in ((PLAIN, False), (METHOD, True)):
            modules = self.write(f"{version}-modules", self.modules_document(method=method))
            expected[version] = self.solve(f"legacy-{version}", "prefix", modules=modules)
            self.assert_prefix_version(expected[version], method=method)
            self.publish(version, modules)
            self.activate(version)
            self.assert_exact(self.solve(f"stable-{version}", "prefix"), expected[version], version)

        def read_during_switch(start, label):
            start.wait(timeout=30)
            return self.solve(label, "prefix", switching=True)

        def switch(start, version):
            start.wait(timeout=30)
            self.activate(version)

        # Either complete response is valid at the boundary. The post-switch read must see the target.
        with ThreadPoolExecutor(max_workers=3) as pool:
            for turn, version in enumerate((PLAIN, METHOD) * 3):
                with self.subTest(turn=turn, target=version):
                    start = Barrier(3)
                    readers = [pool.submit(read_during_switch, start, f"turn-{turn}-reader-{index}") for index in range(2)]
                    writer = pool.submit(switch, start, version)
                    writer.result()
                    for reader in readers:
                        self.assertIn(reader.result(), expected.values())
                    self.assert_exact(self.solve(f"turn-{turn}-settled", "prefix"), expected[version], version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    TaskSnapshotTests.exe = args.exe.resolve()
    if not TaskSnapshotTests.exe.is_file():
        parser.error(f"executable does not exist: {TaskSnapshotTests.exe}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TaskSnapshotTests)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
