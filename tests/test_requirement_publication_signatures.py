"""Verify signed requirement publication with Python -I -B, --exe and local OpenSSL."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest
import zlib


# Keep the routing test case in its own module so unittest only discovers this suite.
_spec = importlib.util.spec_from_file_location("task_routing_fixtures", Path(__file__).with_name("test_task_routing.py"))
routing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(routing)
_spec = importlib.util.spec_from_file_location("task_graph_fixtures", Path(__file__).with_name("test_task_graph.py"))
graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(graph)


def publication_message(digest, version=2):
    return f"ZAN-REQUIREMENT-INDEX-V{version}\nexport=REQUIREMENT-EXPORT-V1\nsha256={digest}\n".encode("ascii")


def acceptance_message(index_digest, acceptance_digest):
    return (f"ZAN-REQUIREMENT-ACCEPTANCE-V1\nindex-sha256={index_digest}\n"
            f"acceptance-sha256={acceptance_digest}\n").encode("ascii")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RequirementPublicationSignatureTests(unittest.TestCase):
    write = routing.TaskRoutingTests.write
    run_native = routing.TaskRoutingTests.run_native
    assert_exact = routing.TaskRoutingTests.assert_exact
    assert_index_version = routing.TaskRoutingTests.assert_index_version
    corrupt_bucket = routing.TaskRoutingTests.corrupt_bucket
    assert_expression = routing.TaskRoutingTests.assert_expression
    assert_accounting = routing.TaskRoutingTests.assert_accounting
    assert_behavior = routing.TaskRoutingTests.assert_behavior
    assert_pipeline = routing.TaskRoutingTests.assert_pipeline
    pipeline_function = routing.TaskRoutingTests.pipeline_function
    validate_source = graph.TaskGraphTests.validate_source
    assert_export = graph.TaskGraphTests.assert_export
    assert_graph_result = graph.TaskGraphTests.assert_graph_result

    @classmethod
    def setUpClass(cls):
        scratch = routing.ROOT / "_scratch"
        scratch.mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(prefix="publication signatures ", dir=scratch)
        cls.addClassCleanup(work.cleanup)
        keys = tempfile.TemporaryDirectory(prefix="requirement signing keys ")
        cls.addClassCleanup(keys.cleanup)
        cls.directory = Path(work.name)
        cls.documents = cls.directory / "documents"
        cls.snapshots = cls.directory / "snapshots"
        cls.documents.mkdir()
        cls.snapshots.mkdir()
        cls.private_a = Path(keys.name) / "publisher A.pem"
        cls.private_b = Path(keys.name) / "publisher B.pem"
        cls.trust_a = cls.directory / "trust A.pem"
        cls.trust_b = cls.directory / "trust B.pem"
        cls.trust_both = cls.directory / "trust A and B.pem"
        cls.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", cls.private_a)
        cls.run_openssl("genrsa", "-traditional", "-out", cls.private_b, "3072")
        for private, public in ((cls.private_a, cls.trust_a), (cls.private_b, cls.trust_b)):
            cls.run_openssl("pkey", "-in", private, "-pubout", "-out", public)
        cls.trust_both.write_bytes(cls.trust_a.read_bytes() + cls.trust_b.read_bytes())
        cls.base_source, _ = routing.methods.read_config(routing.expression.load_json(routing.COURSE))
        cls.rollback_json = Path(shutil.copyfile(routing.METHOD_CHECKPOINT, cls.snapshots / "rollback.json"))
        cls.list_checkpoint = Path(shutil.copyfile(routing.LIST_CHECKPOINT, cls.snapshots / "list.json"))
        cls.missing = cls.snapshots / "missing"

    @classmethod
    def run_openssl(cls, *arguments):
        child = subprocess.run([str(cls.openssl), *map(str, arguments)], cwd=cls.directory,
                               capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        if child.returncode != 0:
            raise AssertionError(f"OpenSSL {arguments[0]} exited {child.returncode}\n{child.stdout}{child.stderr}")

    def message_file(self, digest, version=2):
        path = self.directory / "publication-message.txt"
        path.write_bytes(publication_message(digest, version))
        return path

    def sign(self, digest, private_key, version=2):
        signature = self.directory / "openssl-signature.bin"
        self.run_openssl("dgst", "-sha256", "-sign", private_key, "-sigopt", "rsa_padding_mode:pkcs1",
                         "-out", signature, self.message_file(digest, version))
        return signature.read_bytes().hex()

    def task_solve(self, label, checkpoint, request, proof=None, *, list_checkpoint=None, digest=None, reject=False):
        list_path = list_checkpoint if list_checkpoint is not None else self.missing
        config = {"schemaVersion": 1, "listCheckpoint": str(list_path), "expressionCheckpoint": str(checkpoint)}
        inputs = (request, list_path, checkpoint)
        if proof is not None:
            trust, signature = proof
            config["expressionSignature"] = {"trustedKeys": str(trust), "signature": signature}
            inputs += (trust,)
        if digest is not None:
            config["expressionSha256"] = digest
        modules = self.write(f"{label}-modules", config)
        output = self.documents / f"{label}-routed.json"
        self.run_native(f"{label}-task-solve", "task-solve", modules, request, output=output,
                        inputs=(modules, *inputs), reject=reject)
        if not reject:
            return routing.expression.load_json(output)

    def expression_consumers(self, label, checkpoint, request, proof=None, *, digest=None, reject=False):
        output = self.documents / f"{label}-generated.json"
        inputs = (checkpoint, request)
        trailing = ()
        if proof is not None:
            trust, signature = proof
            trailing = ("--published-signature", trust, signature)
            inputs += (trust,)
        elif digest is not None:
            trailing = ("--published-sha256", digest)
        self.run_native(f"{label}-generate", "requirement-generate", checkpoint, request, output=output,
                        inputs=inputs, trailing=trailing, reject=reject)
        reply = self.task_solve(label, checkpoint, request, proof, digest=digest, reject=reject)
        if not reject:
            generated = routing.expression.load_json(output)
            self.assert_exact(reply, {"schemaVersion": 1, "module": "expression", "result": generated}, label)
            return generated

    def assert_foreign_publish_rejected(self, digest):
        output = self.snapshots / "foreign-publisher.rgi"
        checked = self.directory / "export-gate-receipt.txt"
        verifier = self.directory / "verify identical export.py"
        # The real verifier already accepted these exact bytes. Record that the gate ran
        # while the destination was absent before letting the signer authorization proceed.
        verifier.write_text(dedent(f'''\
            import hashlib
            from pathlib import Path
            import sys

            assert sys.flags.isolated and sys.flags.dont_write_bytecode
            _, index, digest = sys.argv[1:]
            pending = Path(index)
            assert pending.parent.name.startswith(".requirement-index-")
            assert not Path({str(output)!r}).exists()
            assert hashlib.sha256(pending.read_bytes()).hexdigest() == digest == {digest!r}
            receipt = f"REQUIREMENT-EXPORT-V1 {{digest}} tasks=66 cases=424"
            Path({str(checked)!r}).write_text(receipt, encoding="ascii")
            print(receipt)
            '''), encoding="utf-8")
        stdout = self.run_native("foreign-publish", "requirement-method-publish", routing.COURSE,
                                 output=output, inputs=(routing.COURSE, self.base_source, verifier,
                                                        self.private_b, self.trust_a), cwd=routing.ROOT,
                                 trailing=("--verify-export", routing.PYTHON, verifier,
                                           "--sign", self.private_b, self.trust_a), reject=True)
        self.assertIn("signing key is not authorized", stdout)
        self.assertEqual(checked.read_text(encoding="ascii"), f"REQUIREMENT-EXPORT-V1 {digest} tasks=66 cases=424")
        self.assertNotIn("Signature:", stdout)

    def test_signed_publication_interoperates_with_openssl_and_both_consumers(self):
        published = self.snapshots / "published.rgi"
        stdout = self.run_native("signed-publish", "requirement-method-publish", routing.COURSE,
                                 output=published, inputs=(routing.COURSE, self.base_source, routing.EXPORT_VERIFIER,
                                                           self.private_a, self.trust_a), cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", self.private_a, self.trust_a))
        data = published.read_bytes()
        self.assert_index_version(data, 2)
        digest = hashlib.sha256(data).hexdigest()
        lines = stdout.splitlines()
        self.assertEqual(lines[:2], ["Requirement methods verified and published", f"SHA-256: {digest}"])
        self.assertEqual(len(lines), 3, stdout)
        self.assertTrue(lines[2].startswith("Signature: "), stdout)
        signature = lines[2][len("Signature: "):]
        self.assertRegex(signature, r"\A[0-9a-f]{512}\Z")
        raw = self.directory / "native-signature.bin"
        raw.write_bytes(bytes.fromhex(signature))
        self.run_openssl("dgst", "-sha256", "-verify", self.trust_a, "-signature", raw,
                         "-sigopt", "rsa_padding_mode:pkcs1", self.message_file(digest))

        text, tree = routing.PUBLISHED_TASK
        request = self.write("published-request", {"schemaVersion": 1, "text": text})
        proof = (self.trust_a, signature)
        generated = self.expression_consumers("signed", published, request, proof)
        self.assert_expression(generated, 0, tree, "signed expression")
        with self.subTest(case="foreign publisher after export gate"):
            self.assert_foreign_publish_rejected(digest)

        next_signature = self.sign(digest, self.private_b)
        for label, trust, candidate, reject in (
            ("rotation-old-trusted", self.trust_both, signature, False),
            ("rotation-new-trusted", self.trust_both, next_signature, False),
            ("rotation-new-only", self.trust_b, next_signature, False),
            ("rotation-old-removed", self.trust_b, signature, True),
            ("rotation-new-not-added", self.trust_a, next_signature, True),
        ):
            with self.subTest(case=label):
                result = self.expression_consumers(label, published, request, (trust, candidate), reject=reject)
                if not reject:
                    self.assert_exact(result, generated, label)

        with self.subTest(case="untouched bucket damaged"):
            query_slots = {routing.scale.slot_for(word) for word in routing.expression.tokens(text)}
            self.assertNotIn(routing.scale.slot_for("x"), query_slots)
            damaged = self.corrupt_bucket("damaged", data, "x")
            self.assert_exact(self.expression_consumers("damaged-plain", damaged, request), generated, "untouched query")
            self.expression_consumers("damaged-signed", damaged, request, proof, reject=True)

        with self.subTest(case="malformed proof"):
            self.assertNotEqual(signature.upper(), signature)
            self.expression_consumers("uppercase-proof", published, request, (self.trust_a, signature.upper()), reject=True)
            bad_trust = self.directory / "trust with trailing data.pem"
            bad_trust.write_bytes(self.trust_a.read_bytes() + b"not a PEM block\n")
            self.expression_consumers("malformed-trust", published, request, (bad_trust, signature), reject=True)
            self.task_solve("conflicting-proofs", published, request, proof, digest=digest, reject=True)

        with self.subTest(case="signed pipeline"):
            pipeline = self.write("pipeline-request", {"schemaVersion": 1,
                                  "text": f"{routing.LIST_TEXT}; Then compute {text}", "values": routing.VALUES})
            reply = self.task_solve("signed-pipeline", published, pipeline, proof, list_checkpoint=self.list_checkpoint)
            plan = routing.prefix.expected_plan(routing.prefix.requirement(3, 3, 66, 768), None)
            self.assert_pipeline(reply, plan, tree, routing.VALUES)
            self.task_solve("untrusted-pipeline", published, pipeline, (self.trust_b, signature),
                            list_checkpoint=self.list_checkpoint, reject=True)

        with self.subTest(case="list route skips signature trust file"):
            list_request = self.write("list-request", {"schemaVersion": 1, "text": routing.LIST_TEXT,
                                      "values": routing.VALUES})
            plain = self.task_solve("plain-list", self.missing, list_request, list_checkpoint=self.list_checkpoint)
            reply = self.task_solve("signed-list", self.missing, list_request, (self.missing, signature),
                                   list_checkpoint=self.list_checkpoint)
            self.assertEqual(plain["module"], "list")
            self.assertEqual(plain["result"]["status"], 0)
            self.assert_exact(reply, plain, "list route with absent expression files")

    def extension_plan(self, parent, signature, prior, acceptance, lessons, prior_signature=None):
        plan = {"schemaVersion": 1, "parentIndex": str(parent), "parentSha256": sha256(parent),
                "parentSignature": signature, "priorAcceptance": str(prior), "priorAcceptanceSha256": sha256(prior),
                "acceptance": str(acceptance), "acceptanceSha256": sha256(acceptance), "lessons": lessons}
        if prior_signature is not None:
            plan["priorAcceptanceSignature"] = prior_signature
        return plan

    def extend(self, label, plan, *, reject=False, signer=None, verifier=None, signed=True, diagnostic=None):
        config = self.write(label + "-plan", plan)
        output = self.snapshots / f"{label}.rgi"
        verifier = routing.EXPORT_VERIFIER if verifier is None else verifier
        signer = self.private_a if signer is None else signer
        inputs = tuple(Path(plan[key]) for key in ("parentIndex", "priorAcceptance", "acceptance"))
        signing = ("--sign", signer, self.trust_a) if signed else ()
        stdout = self.run_native(label, "requirement-method-extend", config, output=output,
                                 inputs=(config, verifier, signer, self.trust_a, *inputs),
                                 trailing=("--verify-export", routing.PYTHON, verifier, *signing), reject=reject)
        if reject:
            self.assertNotIn("Signature:", stdout)
            if diagnostic is not None:
                self.assertIn(diagnostic, (self.directory / f"{label}.log").read_text(encoding="utf-8"))
            return
        self.assert_index_version(output.read_bytes(), 3 if plan.get("incremental") else 2)
        lines = stdout.splitlines()
        self.assertEqual(lines[:2], ["Requirement methods verified and published", f"SHA-256: {sha256(output)}"])
        self.assertEqual(len(lines), 4, stdout)
        self.assertRegex(lines[2], r"\ASignature: [0-9a-f]{512}\Z")
        self.assertRegex(lines[3], r"\AAcceptance Signature: [0-9a-f]{512}\Z")
        return output, lines[2].split()[-1], lines[3].split()[-1]

    def check_extension_snapshot(self, parent, parent_sig, child, child_sig):
        root = self.directory / "extension store"
        root.mkdir()
        active = root / "active.json"
        request = self.write("extension-planner", {"schemaVersion": 3, "values": [-4, -2, 0, 1, 4],
                             "text": "Keep values between 1 and 4. Compute magnitude total of the result as total. "
                                     "Compute nonnegative tally of values as tally. Return subtract result tally from result total."})

        def command(name, version, *arguments):
            child_process = subprocess.run([str(self.exe), "task-snapshot-" + name, str(root), version, *map(str, arguments)],
                                           cwd=self.directory, capture_output=True, encoding="utf-8", errors="replace",
                                           timeout=60, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            diagnostics = child_process.stdout + child_process.stderr
            self.assertEqual(child_process.returncode, 0, diagnostics)
            self.assertNotIn("memory leak detected", diagnostics.casefold())

        def solve(label):
            output = self.documents / f"{label}.json"
            self.run_native(label, "task-solve", active, request, output=output, inputs=(active, request))
            return output.read_bytes(), routing.expression.load_json(output)

        for version, index, signature in (("base", parent, parent_sig), ("new", child, child_sig)):
            modules = self.write("extension-snapshot-" + version, {"schemaVersion": 1,
                                 "listCheckpoint": str(self.list_checkpoint), "expressionCheckpoint": str(index),
                                 "expressionSignature": {"trustedKeys": str(self.trust_a), "signature": signature}})
            before = active.read_bytes() if active.exists() else None
            command("publish", version, modules)
            self.assertEqual(active.read_bytes() if active.exists() else None, before)
            if version == "base":
                command("activate", version)
        previous_pointer = active.read_bytes()
        before, rejected = solve("extension-before")
        self.assertEqual((rejected["module"], rejected["result"]["status"], rejected["result"]["stage"]), ("text-graph", 1, 1))
        command("activate", "new")
        _, accepted = solve("extension-after")
        self.assertEqual(accepted["result"]["status"], 0)
        self.assertEqual(accepted["result"]["value"], {"type": 0, "scalar": 2})
        stages = accepted["result"]["stages"]
        self.assertEqual((stages[1]["values"], stages[1]["key"]), (0, "13(9(values))"))
        self.assertEqual((stages[2]["values"], stages[2]["key"]), (-1, "14(12(values))"))
        command("activate", "base")
        self.assertEqual(active.read_bytes(), previous_pointer)
        self.assertEqual(solve("extension-rollback")[0], before)

    def test_signed_additive_releases_keep_cumulative_acceptance(self):
        base = self.snapshots / "extension-base.rgi"
        stdout = self.run_native("extension-base", "requirement-method-publish", routing.COURSE,
                                 output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", self.private_a, self.trust_a))
        base_signature = stdout.splitlines()[-1].split()[-1]
        values = ([-4, -1, 0, 2, 3], [-7, -3], [], [0, 1, 4])
        magnitude = routing.methods.fixture_lesson("magnitude total of {0}", (1,), [([v], sum(map(abs, v))) for v in values])
        tally = routing.methods.fixture_lesson("nonnegative tally of {0}", (1,), [([v], sum(x >= 0 for x in v)) for v in values])
        magnitude_case = {"text": "magnitude total of the supplied list", "status": 0, "body": [-3, 9, 13]}
        bad_type = {"text": "magnitude total of x", "status": 1, "body": []}
        tally_case = {"text": "nonnegative tally of negate values", "status": 0, "body": [-3, 8, 12, 14]}
        empty = self.write("extension-empty", {"schemaVersion": 1, "cases": []})
        first_cases = self.write("extension-cases-one", {"schemaVersion": 1, "cases": [magnitude_case, bad_type]})
        second_cases = self.write("extension-cases-two", {"schemaVersion": 1, "cases": [magnitude_case, bad_type, tally_case]})
        first_plan = self.extension_plan(base, base_signature, empty, first_cases, [magnitude])
        first, first_signature, first_acceptance = self.extend("extension-first", first_plan)
        second_plan = self.extension_plan(first, first_signature, first_cases, second_cases, [tally], first_acceptance)
        second, second_signature, second_acceptance = self.extend("extension-second", second_plan)
        for index, cases, signature, expected_count in ((first, first_cases, first_acceptance, 47),
                                                         (second, second_cases, second_acceptance, 48)):
            self.assertEqual(routing.scale.HEADER.unpack_from(index.read_bytes())[2], expected_count)
            message = self.directory / "acceptance-message.txt"
            message.write_bytes(acceptance_message(sha256(index), sha256(cases)))
            raw = self.directory / "acceptance-signature.bin"
            raw.write_bytes(bytes.fromhex(signature))
            self.run_openssl("dgst", "-sha256", "-verify", self.trust_a, "-signature", raw, message)
        self.check_extension_snapshot(base, base_signature, second, second_signature)

        replacement = self.write("extension-substituted-prior", {"schemaVersion": 1, "cases": [magnitude_case]})
        replacement_child = self.write("extension-substituted-current", {"schemaVersion": 1, "cases": [magnitude_case, tally_case]})
        self.extend("extension-substituted", self.extension_plan(first, first_signature, replacement,
                    replacement_child, [tally], first_acceptance), reject=True, diagnostic="acceptance signature did not verify")
        self.extend("extension-reset", self.extension_plan(first, first_signature, empty, replacement_child, [tally]),
                    reject=True, diagnostic="requires its signed acceptance ledger")
        self.extend("extension-drop-prior", {**second_plan, "acceptance": str(replacement_child),
                    "acceptanceSha256": sha256(replacement_child)}, reject=True, diagnostic="must append acceptance cases")
        self.extend("extension-duplicate", {**second_plan, "lessons": [magnitude]}, reject=True, diagnostic="Duplicate grammar rule")
        conflicting_lesson = {**tally, "pattern": magnitude["pattern"]}
        self.extend("extension-breaks-prior", {**second_plan, "lessons": [conflicting_lesson]},
                    reject=True, diagnostic="acceptance structure failed: magnitude total of the supplied list")
        self.extend("extension-bad-digest", {**first_plan, "parentSha256": "0" * 64}, reject=True)
        self.extend("extension-bad-parent-signature", {**first_plan, "parentSignature": self.sign(sha256(base), self.private_b)},
                    reject=True)
        self.extend("extension-no-sign", first_plan, signed=False, reject=True)
        malformed = self.corrupt_bucket("extension-unvisited-damage", base.read_bytes(), "x")
        self.extend("extension-malformed", self.extension_plan(malformed, self.sign(sha256(malformed), self.private_a),
                    empty, first_cases, [magnitude]), reject=True)
        legacy = self.snapshots / "extension-v1.rgi"
        self.run_native("extension-v1", "requirement-index-build", self.rollback_json, output=legacy)
        self.extend("extension-legacy-parent", self.extension_plan(legacy, self.sign(sha256(legacy), self.private_a),
                    empty, first_cases, [magnitude]), reject=True)
        verifier = self.directory / "extension-legacy-receipt.py"
        verifier.write_text('import sys\nprint(f"REQUIREMENT-EXPORT-V1 {sys.argv[3]} tasks=66 cases=424")\n', encoding="utf-8")
        self.extend("extension-legacy-receipt", first_plan, verifier=verifier, reject=True)

    def assert_delta(self, path, parent_digest, expected_rules):
        data = path.read_bytes()
        header, record = routing.scale.HEADER, routing.scale.RECORD
        entry = struct.Struct("<IQIIII")
        magic, version, count, size, slots, crc = header.unpack_from(data)
        self.assertEqual((magic, version, count, size), (b"ZANRIDX1", 3, len(expected_rules), path.stat().st_size))
        self.assertEqual(crc, zlib.crc32(data[:header.size - 4]))
        self.assertEqual(data[header.size:header.size + 64], parent_digest.encode("ascii"))
        self.assertGreaterEqual(slots, 1)
        self.assertLessEqual(slots, count)
        directory = header.size + 64
        position = directory + slots * entry.size
        previous_slot = -1
        rules = {}
        for i in range(slots):
            start = directory + i * entry.size
            slot, offset, length, local_count, checksum, entry_crc = entry.unpack_from(data, start)
            self.assertTrue(previous_slot < slot < routing.scale.SLOTS)
            self.assertEqual(entry_crc, zlib.crc32(data[start + 4:start + entry.size - 4]) ^ slot)
            self.assertEqual(offset, position)
            self.assertGreater(local_count, 0)
            self.assertEqual(checksum, routing.scale.fnv32(data[offset:offset + length]))
            previous_slot, previous_ordinal = slot, -1
            for _ in range(local_count):
                ordinal, anchor_size, json_size = record.unpack_from(data, position)
                anchor_start = position + record.size
                json_start = anchor_start + anchor_size
                position = json_start + json_size
                self.assertTrue(previous_ordinal < ordinal < count)
                self.assertNotIn(ordinal, rules)
                previous_ordinal = ordinal
                anchor = data[anchor_start:json_start].decode("ascii")
                self.assertEqual(routing.scale.slot_for(anchor), slot)
                rule = json.loads(data[json_start:position])
                self.assertIn(anchor, routing.expression.tokens(rule["pattern"]))
                rules[ordinal] = rule
            self.assertEqual(position, offset + length)
        self.assertEqual(position, size)
        self.assertEqual(rules, dict(enumerate(expected_rules)))
        return size

    def assert_verifier_rejects_parent(self, index, plan, diagnostic):
        arguments = [str(routing.PYTHON), "-I", "-B", str(routing.EXPORT_VERIFIER), str(self.exe),
                     str(index), sha256(index), "--extension"]
        arguments.extend(plan[key] for key in ("parentSha256", "priorAcceptance", "priorAcceptanceSha256",
                                               "acceptance", "acceptanceSha256"))
        child = subprocess.run(arguments, cwd=self.directory, capture_output=True, encoding="utf-8", errors="replace",
                               timeout=30, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(child.returncode, 1, child.stdout + child.stderr)
        self.assertEqual(child.stdout, "")
        self.assertIn(diagnostic, child.stderr)

    def check_incremental_depth_limit(self, second_index):
        # Reuse an accepted sparse payload to exercise the reader bound independently of learning.
        data = second_index.read_bytes()
        parent_digest = sha256(second_index)
        (self.snapshots / f"requirement-{parent_digest}.rgi").write_bytes(data)
        request = self.write("depth-base-expression", {"schemaVersion": 1, "text": "add x and y"})
        for depth in range(3, 10):
            payload = data[:32] + parent_digest.encode("ascii") + data[96:]
            digest = hashlib.sha256(payload).hexdigest()
            head = self.snapshots / f"requirement-{digest}.rgi"
            head.write_bytes(payload)
            if depth == 8:
                reply = self.expression_consumers("depth-eight", head, request, digest=digest)
                expr = routing.expression
                self.assert_expression(reply, 0, expr.expression(3, expr.X, expr.Y), "eight deltas")
            if depth == 9:
                self.expression_consumers("depth-nine", head, request, digest=digest, reject=True)
                log = (self.directory / "depth-nine-generate.log").read_text(encoding="utf-8")
                self.assertIn("Invalid requirement index publication delta depth", log)
            parent_digest = digest

    def check_incremental_snapshots(self, source, first, second, ancestors, request, expected):
        root = self.directory / "incremental store"
        root.mkdir()
        active = root / "active.json"

        def command(name, version, *arguments, reject=False):
            child = subprocess.run([str(self.exe), "task-snapshot-" + name, str(root), version, *map(str, arguments)],
                                   cwd=self.directory, capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=60, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            diagnostics = child.stdout + child.stderr
            self.assertEqual(child.returncode, 1 if reject else 0, diagnostics)
            self.assertNotIn("memory leak detected", diagnostics.casefold())
            if reject:
                self.assertIn("ERROR:", diagnostics)
            return diagnostics

        releases = (("second", second), ("first", first), ("rollback", first), ("other", second))
        for version, (index, signature, _) in releases:
            modules = self.write(f"incremental-snapshot-modules-{version}", {
                "schemaVersion": 1, "listCheckpoint": str(self.list_checkpoint), "expressionCheckpoint": str(index),
                "expressionSignature": {"trustedKeys": str(self.trust_a), "signature": signature}})
            command("publish", version, modules)
            self.assertFalse(active.exists())
            self.assertEqual((root / f"release-{version}" / "expression.rgi").read_bytes(), index.read_bytes())
            self.assertEqual({path.name: sha256(path) for path in root.glob("requirement-*.rgi")}, ancestors)

        source.rename(source.with_name("offline incremental source"))

        def solve(label, status, tree):
            output = self.documents / f"incremental-snapshot-{label}.json"
            self.run_native(f"incremental-snapshot-{label}", "task-solve", active, request, output=output,
                            inputs=(active, request))
            reply = routing.expression.load_json(output)
            self.assertEqual(reply["module"], "expression")
            self.assert_expression(reply["result"], status, tree, label)
            return output.read_bytes()

        command("activate", "first")
        previous_pointer = active.read_bytes()
        previous_result = solve("first", 1, None)
        command("activate", "second")
        saved_pointer = root / "second-pointer.json"
        saved_pointer.write_bytes(active.read_bytes())
        solve("second", 0, expected)
        graph = self.write("incremental-snapshot-graph", {
            "schemaVersion": 3, "values": [-4, -1, 0, 2, 3],
            "text": "Return add magnitude total of values and nonnegative tally of magnitude total of values."})
        graph_output = self.documents / "incremental-snapshot-graph-result.json"
        self.run_native("incremental-snapshot-graph", "task-solve", active, graph, output=graph_output,
                        inputs=(active, graph))
        reply = routing.expression.load_json(graph_output)
        self.assertEqual(reply["module"], "text-graph")
        self.assertEqual(reply["result"]["status"], 0)
        self.assertEqual(reply["result"]["value"], {"type": 0, "scalar": 12})
        command("activate", "first")
        self.assertEqual(active.read_bytes(), previous_pointer)
        self.assertEqual(solve("rollback", 1, None), previous_result)

        first_head = root / "release-first" / "expression.rgi"
        first_digest = sha256(first_head)
        first_dependency = root / f"requirement-{first_digest}.rgi"
        first_dependency.unlink()
        command("activate", "second", reject=True)
        self.assertEqual(active.read_bytes(), previous_pointer)
        self.assertEqual(solve("failed-activation", 1, None), previous_result)
        first_dependency.write_bytes(first_head.read_bytes())

        apply = "--apply-quiescent"
        journal = root / ".retire.json"
        second_release = root / "release-second"
        unrelated = root / ("requirement-" + "a" * 64 + ".rgi")
        unrelated.write_bytes(b"outside the retired dependency chain")
        command("retire", "first", "rollback", apply, reject=True)
        command("retire", "rollback", "rollback", apply, reject=True)
        command("retire", "second", "missing", apply, reject=True)
        self.assertFalse(journal.exists())
        self.assertEqual(json.loads(command("retire", "second", "rollback"))["ancestorDigests"], [])
        unexpected = second_release / "keep.txt"
        unexpected.write_bytes(b"unmanaged file")
        command("retire", "second", "rollback", apply, reject=True)
        self.assertEqual(unexpected.read_bytes(), b"unmanaged file")
        unexpected.unlink()
        self.assertTrue((second_release / "release.json").exists())
        self.assertFalse(journal.exists())

        # An inactive committed version also keeps its ancestors reachable.
        self.assertEqual(json.loads(command("retire", "other", "rollback", apply))["ancestorDigests"], [])
        self.assertFalse((root / "release-other").exists())
        self.assertTrue(first_dependency.exists())
        preview = json.loads(command("retire", "second", "rollback"))
        self.assertEqual(preview, {"schemaVersion": 1, "version": "second", "active": "first",
                                   "rollback": "rollback", "ancestorDigests": [first_digest],
                                   "resumed": False, "applied": False})

        if os.name == "nt":
            # The open handle denies delete sharing and forces a real partial-removal failure.
            with (second_release / "expression.rgi").open("rb"):
                command("retire", "second", "rollback", apply, reject=True)
                self.assertTrue(journal.is_file())
                self.assertFalse((second_release / "release.json").exists())
                self.assertTrue(first_dependency.exists())
                command("activate", "rollback", reject=True)
                command("publish", "fresh", self.documents / "unused.json", reject=True)
                self.assertEqual(solve("while-retiring", 1, None), previous_result)
            command("retire", "second", "first", apply, reject=True)
            self.assertTrue(json.loads(command("retire", "second", "rollback"))["resumed"])

        result = json.loads(command("retire", "second", "rollback", apply))
        self.assertTrue(result["applied"])
        self.assertEqual(result["resumed"], os.name == "nt")
        self.assertFalse(second_release.exists())
        self.assertFalse(journal.exists())
        self.assertFalse(first_dependency.exists())
        self.assertEqual(unrelated.read_bytes(), b"outside the retired dependency chain")
        for name, digest in ancestors.items():
            if digest != first_digest:
                self.assertEqual(sha256(root / name), digest)
        self.assertEqual(active.read_bytes(), previous_pointer)
        self.assertEqual(solve("after-retire", 1, None), previous_result)
        command("activate", "second", reject=True)
        self.run_native("retired-pointer", "task-solve", saved_pointer, request,
                        output=self.documents / "retired-pointer-result.json", inputs=(saved_pointer, request), reject=True)
        command("activate", "rollback")
        self.assertEqual(solve("retained-rollback", 1, None), previous_result)

    def test_signed_incremental_releases_bind_parents_and_merge_grammar(self):
        self.snapshots = self.directory / "incremental source"
        self.snapshots.mkdir()
        base = self.snapshots / "base.rgi"
        stdout = self.run_native("incremental-base", "requirement-method-publish", routing.COURSE,
                                 output=base, inputs=(routing.COURSE, self.base_source, routing.EXPORT_VERIFIER),
                                 cwd=routing.ROOT, trailing=(*routing.VERIFY_EXPORT, "--sign", self.private_a, self.trust_a))
        self.assert_index_version(base.read_bytes(), 2)
        base_digest = sha256(base)
        base_signature = stdout.splitlines()[-1].split()[-1]
        values = ([-4, -1, 0, 2, 3], [-7, -3], [], [0, 1, 4])
        pattern = "magnitude total of {0}"
        phrase = "magnitude total of the supplied list"
        magnitude = routing.methods.fixture_lesson(pattern, (1,), [([v], sum(map(abs, v))) for v in values])
        negative = routing.methods.fixture_lesson(pattern, (1,), [([v], [-x for x in v if x < 0]) for v in values])
        tally = routing.methods.fixture_lesson("nonnegative tally of {0}", (1,), [([v], sum(x >= 0 for x in v)) for v in values])
        _, first_rules, _ = routing.methods.learn([magnitude])
        _, second_rules, _ = routing.methods.learn([tally, negative])
        self.assertEqual([rule["body"] for rule in first_rules], [[-1, 9, 13]])
        self.assertEqual([rule["body"] for rule in second_rules], [[-1, 12, 14], [-1, 8, 11]])
        scalar = {"text": f"add x and {phrase}", "status": 0, "body": [-1, -3, 9, 13, 3]}
        composed = {"text": f"add {phrase} and nonnegative tally of {phrase}", "status": 0,
                    "body": [-3, 9, 13, -3, 8, 11, 12, 14, 3]}
        ambiguous = {"text": phrase, "status": 2, "body": []}
        empty = self.write("incremental-empty", {"schemaVersion": 1, "cases": []})
        first_cases = self.write("incremental-cases-first", {"schemaVersion": 1, "cases": [scalar]})
        second_cases = self.write("incremental-cases-second", {"schemaVersion": 1, "cases": [scalar, composed, ambiguous]})
        first_plan = self.extension_plan(base, base_signature, empty, first_cases, [magnitude])
        first = self.extend("incremental-first", {**first_plan, "incremental": True})
        first_index, first_sig, first_acceptance = first
        first_digest = sha256(first_index)
        second_plan = self.extension_plan(first_index, first_sig, first_cases, second_cases, [tally, negative], first_acceptance)
        second = self.extend("incremental-second", {**second_plan, "incremental": True})
        second_index, second_sig, second_acceptance = second
        second_digest = sha256(second_index)

        first_size = self.assert_delta(first_index, base_digest, first_rules)
        second_size = self.assert_delta(second_index, first_digest, second_rules)
        self.assertTrue(first_size < second_size < 1024, (first_size, second_size))
        base_size = base.stat().st_size
        self.assertLess(first_size + second_size, base_size // 1000)
        ancestors = {f"requirement-{digest}.rgi": digest for digest in (base_digest, first_digest)}
        self.assertEqual({path.name: sha256(path) for path in self.snapshots.glob("requirement-*.rgi")}, ancestors)
        for (index, signature, acceptance_sig), cases in ((first, first_cases), (second, second_cases)):
            digest = sha256(index)
            self.assertEqual(signature, self.sign(digest, self.private_a, version=3))
            message = self.directory / "incremental-acceptance-message.txt"
            message.write_bytes(acceptance_message(digest, sha256(cases)))
            raw = self.directory / "incremental-acceptance-signature.bin"
            raw.write_bytes(bytes.fromhex(acceptance_sig))
            self.run_openssl("dgst", "-sha256", "-verify", self.trust_a, "-signature", raw,
                             "-sigopt", "rsa_padding_mode:pkcs1", message)

        request = self.write("incremental-composition", {"schemaVersion": 1, "text": composed["text"]})
        ambiguity = self.write("incremental-ambiguity", {"schemaVersion": 1, "text": phrase})
        scalar_request = self.write("incremental-scalar", {"schemaVersion": 1, "text": scalar["text"]})
        expr, items, x = routing.expression.expression, routing.expression.VALUES, routing.expression.X
        magnitude_tree = expr(13, expr(9, items))
        composed_tree = expr(3, magnitude_tree, expr(14, expr(12, expr(11, expr(8, items)))))
        self.assert_expression(self.expression_consumers("incremental-first-bare", first_index, ambiguity,
                               (self.trust_a, first_sig)), 0, magnitude_tree, "first bare parse")
        self.assert_expression(self.expression_consumers("incremental-second-bare", second_index, ambiguity,
                               digest=second_digest), 2, None, "cross-segment ambiguity")
        self.assert_expression(self.expression_consumers("incremental-second-scalar", second_index, scalar_request,
                               (self.trust_a, second_sig)), 0, expr(3, x, magnitude_tree), "typed scalar parse")
        openssl_signature = self.sign(second_digest, self.private_b, version=3)
        self.assert_expression(self.expression_consumers("incremental-cross-segment", second_index, request,
                               (self.trust_b, openssl_signature)), 0, composed_tree, "cross-segment composition")
        self.expression_consumers("incremental-unverified", second_index, request, reject=True)
        self.expression_consumers("incremental-v2-domain", second_index, request,
                                  (self.trust_a, self.sign(second_digest, self.private_a)), reject=True)

        rebound = self.snapshots / "rebound.rgi"
        data = second_index.read_bytes()
        rebound.write_bytes(data[:32] + base_digest.encode("ascii") + data[96:])
        self.expression_consumers("incremental-rebound", rebound, request, (self.trust_a, second_sig), reject=True)
        self.assert_verifier_rejects_parent(rebound, second_plan, "staged index parent SHA-256 mismatch")
        first_dependency = self.snapshots / f"requirement-{first_digest}.rgi"
        base_dependency = self.snapshots / f"requirement-{base_digest}.rgi"
        proof = (self.trust_a, second_sig)
        for ancestor, wrong in ((first_dependency, base), (base_dependency, first_index)):
            saved = ancestor.with_suffix(".saved")
            ancestor.rename(saved)
            try:
                self.expression_consumers(f"incremental-missing-{ancestor.stem}", second_index, request, proof, reject=True)
                if ancestor == first_dependency:
                    self.assert_verifier_rejects_parent(second_index, second_plan, ancestor.name)
                shutil.copyfile(wrong, ancestor)
                self.expression_consumers(f"incremental-wrong-{ancestor.stem}", second_index, request, proof, reject=True)
                if ancestor == first_dependency:
                    self.assert_verifier_rejects_parent(second_index, second_plan, "staged index parent file SHA-256 mismatch")
            finally:
                saved.replace(ancestor)
        alias = {**magnitude, "pattern": "foldrise of {0}"}
        alias_case = {"text": "foldrise of the supplied list", "status": 0, "body": [-3, 9, 13]}
        flattened_cases = self.write("incremental-cases-full", {
            "schemaVersion": 1, "cases": [scalar, composed, ambiguous, alias_case]})
        flattened, flattened_sig, _ = self.extend("incremental-full", self.extension_plan(
            second_index, second_sig, second_cases, flattened_cases, [alias], second_acceptance))
        self.assertEqual(routing.scale.HEADER.unpack_from(flattened.read_bytes())[2], 50)
        self.assertEqual(flattened_sig, self.sign(sha256(flattened), self.private_a))
        standalone = self.directory / "flattened standalone.rgi"
        shutil.copyfile(flattened, standalone)
        self.assert_expression(self.expression_consumers("incremental-flattened", standalone, request,
                               (self.trust_a, flattened_sig)), 0, composed_tree, "standalone v2 composition")
        self.check_incremental_depth_limit(second_index)
        self.check_incremental_snapshots(self.snapshots, first, second, ancestors, request, composed_tree)
        print(f"Index file sizes (bytes): v2 base={base_size}, v3 first={first_size}, "
              f"v3 second={second_size}, v2 full={standalone.stat().st_size}")

    def test_signed_extension_transfers_a_typed_fragment_to_held_out_composition(self):
        base = self.snapshots / "fragment-base.rgi"
        stdout = self.run_native("fragment-base", "requirement-method-publish", routing.COURSE,
                                 output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", self.private_a, self.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        pattern = "murmur of {0}"
        training = [-7, 2, 3]
        targets = [([training], sum(training) ** 2)]
        lesson = routing.methods.fixture_lesson(pattern, (1,), targets)
        # Repeating the same single row fits the frozen oracle's course shape without adding evidence.
        oracle_lesson = routing.methods.fixture_lesson(pattern, (1,), targets * 4)
        self.assertEqual(routing.methods.infer(oracle_lesson)["candidates"], [(-1, 13, 2)])
        self.assertNotIn(training, [values for _, _, values in routing.expression.INPUTS])

        witnesses = ["negate square of sum of values", "subtract x from square of sum of negate values"]
        text = "murmur of positive items of values"
        bad_type = "murmur of x"
        empty = self.write("fragment-empty", {"schemaVersion": 1, "cases": []})
        transfer_cases = [{"text": text, "status": 0, "body": [-3, 11, 13, 2]},
                          {"text": bad_type, "status": 1, "body": []}]
        acceptance = self.write("fragment-acceptance", {"schemaVersion": 1, "cases": transfer_cases})
        frozen_plan = self.extension_plan(base, signature, empty, acceptance, [lesson])
        plan = {**frozen_plan, "fragmentWitnesses": witnesses}
        published, proof, _ = self.extend("fragment-transfer", plan)
        self.assertEqual(routing.scale.HEADER.unpack_from(published.read_bytes())[2],
                         routing.scale.HEADER.unpack_from(base.read_bytes())[2] + 1)
        request = self.write("fragment-held-out", {"schemaVersion": 1, "text": text})
        self.assert_expression(self.expression_consumers("fragment-parent", base, request, (self.trust_a, signature)),
                               1, None, "parent held-out composition")
        restored = self.expression_consumers("fragment-child", published, request, (self.trust_a, proof))
        expr = routing.expression.expression
        expected = expr(2, expr(13, expr(11, routing.expression.VALUES)))
        self.assert_expression(restored, 0, expected, "restored held-out composition")
        solve = routing.expression.restricted_function(restored["source"], expected)
        for held_out in ([-17, 4, 11, 0], [9, 5, -2], [-30, -1], list(range(-8, 12))):
            self.assertNotEqual(held_out, training)
            self.assertNotIn(held_out, [values for _, _, values in routing.expression.INPUTS])
            self.assertEqual(solve(137, -234, held_out), sum(value for value in held_out if value > 0) ** 2)

        ambiguous = routing.methods.fixture_lesson(pattern, (1,), [([[-13, 13]], 0)])
        direct_only = self.write("fragment-direct-only", {"schemaVersion": 1, "cases": [
            {"text": "murmur of values", "status": 0, "body": [-3, 13, 2]}]})
        overlap = self.write("fragment-witness-overlap", {"schemaVersion": 1, "cases": [*transfer_cases,
            {"text": "negate square of sum of the supplied list", "status": 0, "body": [-3, 13, 2, 0]}]})
        for label, mutation, diagnostic in (
            ("fragment-disabled", frozen_plan, "Invalid array length: examples"),
            ("fragment-unparsed", {**plan, "fragmentWitnesses": [witnesses[0], "sum of x"]}, "unique parent parse"),
            ("fragment-duplicate", {**plan, "fragmentWitnesses": [witnesses[0], witnesses[0].upper() + "."]},
             "distinct expressions"),
            ("fragment-same-consumer", {**plan, "fragmentWitnesses": [witnesses[0],
             "negate square of sum of positive items of values"]}, "lacks independent fragment support"),
            ("fragment-ambiguous", {**plan, "lessons": [ambiguous]}, "No unique requirement methods to publish"),
            ("fragment-no-composition", {**plan, "acceptance": str(direct_only), "acceptanceSha256": sha256(direct_only)},
             "no independent task coverage"),
            ("fragment-overlap", {**plan, "acceptance": str(overlap), "acceptanceSha256": sha256(overlap)},
             "witness overlaps a new acceptance case"),
        ):
            with self.subTest(case=label):
                self.extend(label, mutation, reject=True, diagnostic=diagnostic)

    def test_signed_fragment_infers_argument_roles_and_transfers_three_operations(self):
        methods, expr = routing.methods, routing.expression
        pattern = "margin of {0} against {1}"
        target = (-1, 2, -2, 1, 4)
        training = ((3, -8), (-7, 3), (1, -9), (0, 4))
        lesson = methods.fixture_lesson(pattern, (0, 0), list(zip(training, (1, 46, -8, -4))))
        ambiguous = methods.fixture_lesson(pattern, (0, 0), [((1, 1), 0)] * 4)
        first = "negate subtract absolute value of y from square of x"
        second = "add subtract absolute value of x from square of y and sum of values"
        control = "negate subtract y from square of x"
        held_out = (
            ("change the sign of margin of y against x", [-2, 2, -1, 1, 4, 0],
             "negate subtract absolute value of x from square of y", lambda x, y, values: abs(x) - y * y),
            ("MaRgIn of sum of values against negate x.", [-3, 13, 2, -1, 0, 1, 4],
             "subtract absolute value of negate x from square of sum of values", lambda x, y, values: sum(values) ** 2 - abs(x)),
        )
        invalid_type = "margin of values against x"
        cases = [{"text": text, "status": 0, "body": body} for text, body, _, _ in held_out]
        cases.append({"text": invalid_type, "status": 1, "body": []})
        inputs = ((13, -16, [-8, 2, 3]), (-13, 11, [11, -8, 1]), (31, -22, []), (19, 0, [-12, 12]))
        inferred = methods.infer(lesson, three_operations=True)
        self.assertEqual(inferred["testedCandidates"], 4464)
        self.assertEqual(inferred["candidates"], [target])
        self.assertEqual(methods.infer(lesson)["candidates"], [])
        self.assertEqual(methods.infer(ambiguous, three_operations=True)["status"], 2)

        base = self.snapshots / "margin-base.rgi"
        stdout = self.run_native("margin-base", "requirement-method-publish", routing.COURSE,
                                 output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", self.private_a, self.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        prior = self.write("margin-empty", {"schemaVersion": 1, "cases": []})
        acceptance = self.write("margin-acceptance", {"schemaVersion": 1, "cases": cases})
        frozen = self.extension_plan(base, signature, prior, acceptance, [lesson])
        for name, selection, diagnostic in (
            ("zero", {}, "No unique requirement methods to publish"),
            ("single", {"fragmentWitnesses": [first]}, "two to sixteen witness texts"),
            ("ablation", {"fragmentWitnesses": [first, control]}, "lacks independent fragment support"),
            ("same-arguments", {"fragmentWitnesses": [first,
              "add subtract absolute value of x from square of x and sum of values"]}, "lacks independent fragment support"),
            ("ambiguous", {"fragmentWitnesses": [first, second, control], "lessons": [ambiguous]},
             "No unique requirement methods to publish"),
        ):
            with self.subTest(control=name):
                self.extend(f"margin-{name}", {**frozen, **selection}, reject=True, diagnostic=diagnostic)

        published, proof, _ = self.extend("margin-transfer", {**frozen, "incremental": True,
                                                               "fragmentWitnesses": [first, second, control]})
        rule = {"pattern": pattern, "type": 0, "slots": [0, 0], "body": list(target)}
        self.assert_delta(published, sha256(base), [rule])
        base_rules = methods.checkpoint(routing.expression.load_json(self.rollback_json), 2)
        json_model = self.write("margin-json-model", methods.method_checkpoint([*base_rules, rule]))
        parent_proof, child_proof = (self.trust_a, signature), (self.trust_a, proof)
        for index, (text, body, expanded, oracle) in enumerate(held_out):
            expected = methods.fold_body(body, (expr.X, expr.Y, expr.VALUES), expr.expression)
            request = self.write(f"margin-held-out-{index}", {"schemaVersion": 1, "text": text})
            gone = self.expression_consumers(f"margin-parent-{index}", base, request, parent_proof)
            self.assert_expression(gone, 1, None, text)
            explicit = self.write(f"margin-explicit-{index}", {"schemaVersion": 1, "text": expanded})
            original = self.expression_consumers(f"margin-expansion-{index}", base, explicit, parent_proof)
            self.assert_expression(original, 0, expected, expanded)
            child = self.expression_consumers(f"margin-child-{index}", published, request, child_proof)
            self.assert_expression(child, 0, expected, text)
            restored_json = self.expression_consumers(f"margin-json-{index}", json_model, request)
            self.assert_expression(restored_json, 0, expected, text)
            self.assertEqual(restored_json["source"], child["source"], text)
            solve = expr.restricted_function(child["source"], expected)
            for x, y, values in inputs:
                self.assertNotIn((x, y), training)
                self.assertNotIn((x, y, values), expr.INPUTS)
                self.assertEqual(solve(x, y, values), oracle(x, y, values), text)
        invalid = self.write("margin-invalid-type", {"schemaVersion": 1, "text": invalid_type})
        self.assert_expression(self.expression_consumers("margin-invalid", published, invalid, child_proof),
                               1, None, invalid_type)

        parameters = [("base", "integer"), ("cost", "integer")]
        entry = graph.function_body(parameters, [graph.step("answer", graph.expr_stage("margin of $base against $cost"))],
                                    "answer")
        boundary = [([1000, -1_000_000], 0), ([-1000, -3], 999_997)]
        valid = graph.function_request([], entry, boundary[0][0], boundary[1:])
        request = self.write("margin-checked", valid)
        reply = self.task_solve("margin-checked", published, request, child_proof)
        source = self.assert_graph_result("margin-checked", reply, module="functions",
                                          architecture="typed-task-functions-v1", value=0)
        # The final result could fit after subtraction. The square must still reject at its own operation boundary.
        rejected = ([1001, 1_000_000], [-1001, -1_000_000])
        for index, sample in enumerate(rejected):
            request = self.write(f"margin-overflow-{index}", {**valid, "input": sample})
            self.task_solve(f"margin-overflow-{index}", published, request, child_proof, reject=True)
        self.assert_export("margin-checked", source, boundary, rejected=rejected, function_arity=2)
        print("P05 margin: 4464 candidates, zero/single/ablation rejected, signed v3 restored, "
              "2 novel structures and 8 held-out executions passed, 2 valid and 2 invalid checked boundaries")

    def test_explicit_rollback_remains_available(self):
        old_index = self.snapshots / "rollback.rgi"
        self.run_native("build-v1-index", "requirement-index-build", self.rollback_json,
                        output=old_index, inputs=(self.rollback_json,))
        self.assert_index_version(old_index.read_bytes(), 1)
        text, tree = routing.PUBLISHED_TASK
        request = self.write("rollback-request", {"schemaVersion": 1, "text": text})
        for label, checkpoint in (("v1-index", old_index), ("json", self.rollback_json)):
            with self.subTest(artifact=label):
                result = self.expression_consumers(f"rollback-{label}", checkpoint, request)
                self.assert_expression(result, 0, tree, label)
                digest = hashlib.sha256(checkpoint.read_bytes()).hexdigest()
                proof = (self.trust_a, self.sign(digest, self.private_a))
                self.expression_consumers(f"strict-{label}", checkpoint, request, proof, reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--openssl", type=Path, help="path to OpenSSL, defaulting to the local PATH")
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    executable = args.exe.resolve()
    if not executable.is_file():
        parser.error(f"executable does not exist: {executable}")
    openssl = args.openssl or shutil.which("openssl.exe") or shutil.which("openssl")
    if not openssl or not Path(openssl).is_file():
        parser.error("OpenSSL was not found, pass its local path with --openssl")
    RequirementPublicationSignatureTests.exe = executable
    RequirementPublicationSignatureTests.openssl = Path(openssl).resolve()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RequirementPublicationSignatureTests)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
