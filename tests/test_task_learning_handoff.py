"""Verify signed task-learning handoff with loopback coaches and an explicit executable."""

import argparse
from contextlib import contextmanager
from hashlib import sha256 as hash_bytes
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile


_spec = importlib.util.spec_from_file_location(
    "task_learning_rotation", Path(__file__).with_name("test_task_learning_rotation.py")
)
rotation = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rotation)
inbox = rotation.inbox
queue = inbox.queue
routing = inbox.routing
load_json = inbox.load_json
sha256 = inbox.sha256
ROTATION = {"jobsPerSegment": 1, "maxSegments": 2}


def compact(document):
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@contextmanager
def temporary_change(path, replacement):
    original = path.read_bytes()
    try:
        if replacement is None:
            path.unlink()
        else:
            path.write_bytes(replacement)
        yield
    finally:
        path.write_bytes(original)


def learn_and_seal(test, label, policy, root, observed, job, lesson, known_batch, parent_sha, history=()):
    first, second = (root / f"segment-{number}" for number in (1, 2))
    batch = Path(job["batch"]["path"])
    with inbox.watcher(test, f"{label}-watch", policy, root) as (owner, log):
        inbox.wait_for_inbox(test, owner, log, root)
        before = rotation.durable_files(root)
        for old_batch, old_reply in history:
            reply = inbox.submit(test, f"{label}-repeat-{old_reply['job']}", root, old_batch)
            test.assertEqual(reply, old_reply)
        test.assertEqual(rotation.durable_files(root), before)
        test.assertEqual(list(root.glob("segment-*")), [])
        test.assertEqual(len(observed), 0)

        published = inbox.submit(test, f"{label}-submit-learning", root, batch)
        test.assertEqual(published["job"], len(history) + 1)
        local = {**published, "job": 1}
        inbox.check_envelope(test, first, local, batch)
        seal = first / "seal.json"
        inbox.wait_for(test, owner, log, "published segment seal", seal.is_file)
        test.assertEqual(len(observed), 1)
        first_attempt = queue.attempt(first, 1)
        queue.check_request(test, observed[0], first_attempt, lesson)
        head = inbox.check_publication(test, label, first_attempt, job, parent_sha, lesson)
        receipt = inbox.check_result(test, first, local, "published", 1, head)
        rotation.check_seal(test, seal, 1, receipt)

        known = inbox.submit(test, f"{label}-submit-known", root, known_batch)
        test.assertEqual(known["job"], len(history) + 2)
        local = {**known, "job": 1}
        inbox.check_envelope(test, second, local, known_batch)
        inbox.check_exit(test, log, owner.wait(timeout=inbox.WATCH_TIMEOUT))
        test.assertEqual(len(observed), 1, "The known batch contacted the coach")
        decision = queue.check_attempt(test, queue.attempt(second, 1), head["sha256"],
                                       {"batch": queue.reference(known_batch)}, "no-gap")
        test.assertEqual([row["status"] for row in decision["baseline"]], [0, 0])
        receipt = inbox.check_result(test, second, local, "no-gap", 1, head)
        rotation.check_seal(test, second / "seal.json", 2, receipt)

    test.assertEqual(set(root.glob("segment-*")), {first, second})
    test.assertEqual(list(root.glob("job-*")), [])
    for segment in (first, second):
        test.assertEqual(set(segment.glob("job-*")), {segment / "job-1.json", inbox.result_path(segment, 1),
                                                     queue.attempt(segment, 1)})
    return head, [(batch, published), (known_batch, known)]


def handoff_command(test, policy, root, bundle):
    return [str(arg) for arg in (test.exe, "task-learn-handoff", policy, root, bundle,
                                 "--sign", test.private_a, test.trust_a)]


def export_bundle(test, policy, root, bundle, observed):
    command = handoff_command(test, policy, root, bundle)
    calls = len(observed)
    attempt = queue.attempt(root / "segment-1", 1) / "attempt.json"
    claim = load_json(attempt)
    digest = claim["configSha256"]
    changed_digest = ("0" if digest[0] != "0" else "1") + digest[1:]
    for label, path, replacement in (
        ("unsealed", root / "segment-2" / "seal.json", None),
        ("missing-result", inbox.result_path(root / "segment-2", 1), None),
        ("invalid-replay", attempt, compact({**claim, "configSha256": changed_digest})),
    ):
        with temporary_change(path, replacement):
            before = rotation.durable_files(root)
            inbox.invoke(test, f"export-{label}", command, reject=True, timeout=inbox.WATCH_TIMEOUT)
            test.assertEqual(len(observed), calls, f"Export with {label} source contacted the coach")
            test.assertEqual(list(bundle.iterdir()), [])
            test.assertEqual(rotation.durable_files(root), before)

    before = rotation.durable_files(root)
    nested = root / "nested-bundle"
    nested.mkdir()
    try:
        inbox.invoke(test, "export-nested", handoff_command(test, policy, root, nested),
                     reject=True, timeout=inbox.WATCH_TIMEOUT)
        test.assertEqual(list(nested.iterdir()), [])
    finally:
        nested.rmdir()

    inbox.invoke(test, "export-sealed", command, timeout=inbox.WATCH_TIMEOUT)
    files = {path.name: path.read_bytes() for path in bundle.iterdir()}
    # Simulate process interruption after installing the index and during ledger staging.
    partial = bundle.with_name("partial-bundle")
    partial.mkdir()
    (partial / "index.rgi").write_bytes(files["index.rgi"])
    (partial / ".task-response-acceptance.json.pending").write_bytes(files["acceptance.json"][:8])
    for label, destination, reading in (("retry", bundle, str(bundle) + "/"),
                                        ("resume-copy", partial, partial)):
        inbox.invoke(test, f"export-{label}", handoff_command(test, policy, root, reading),
                     timeout=inbox.WATCH_TIMEOUT)
        test.assertEqual({path.name: path.read_bytes() for path in destination.iterdir()}, files)
    with temporary_change(bundle / "index.rgi", None):
        inbox.invoke(test, "export-missing-committed-index", command, reject=True, timeout=inbox.WATCH_TIMEOUT)
        test.assertFalse((bundle / "index.rgi").exists())
    test.assertEqual(len(observed), calls, "Export or recovery contacted the coach")
    test.assertEqual(rotation.durable_files(root), before)


def check_bundle(test, bundle, head, ancestor_digests, history):
    manifest = bundle / "handoff.json"
    document = load_json(manifest)
    test.assertEqual(set(document), {"schemaVersion", "payload", "signature"})
    test.assertIs(type(document["schemaVersion"]), int)
    test.assertEqual(document["schemaVersion"], 1)
    acceptance = head["acceptance"]
    payload = document["payload"]
    test.assertIs(type(payload["schemaVersion"]), int)
    test.assertEqual(payload, {"schemaVersion": 1, "indexSha256": head["sha256"],
                               "indexSignature": head["signature"], "acceptanceSha256": acceptance["sha256"],
                               "acceptanceSignature": acceptance["signature"],
                               "batches": [reply["batchSha256"] for _, reply in history]})
    expected = {bundle / "index.rgi": head["sha256"], bundle / "acceptance.json": acceptance["sha256"]}
    expected.update({bundle / f"requirement-{digest}.rgi": digest for digest in ancestor_digests})
    test.assertEqual(set(bundle.iterdir()), {manifest, *expected})
    for path, digest in expected.items():
        test.assertEqual(sha256(path), digest, path.name)

    signature = document["signature"]
    test.assertRegex(signature, r"\A[0-9a-f]{512}\Z")
    message = test.documents / "handoff.message"
    signature_file = test.documents / "handoff.sig"
    digest = hash_bytes(compact(payload)).hexdigest()
    message.write_bytes(f"growth-task-learning-handoff-v1\n{digest}\n".encode("ascii"))
    signature_file.write_bytes(bytes.fromhex(signature))
    test.run_openssl("dgst", "-sha256", "-verify", test.trust_a, "-signature", signature_file,
                     "-sigopt", "rsa_padding_mode:pkcs1", message)
    return manifest


def reject_damaged_bundles(test, template, manifest, ancestor, observed):
    document = load_json(manifest)
    payload = document["payload"]
    reordered = {**document, "payload": {**payload, "batches": payload["batches"][::-1]}}
    ledger = manifest.with_name("acceptance.json")
    ancestor_bytes = ancestor.read_bytes()
    for name, path, replacement, repin in (
        # Whitespace changes the manifest digest while leaving the signed payload intact.
        ("manifest-digest", manifest, manifest.read_bytes() + b"\n", False),
        ("manifest-signature", manifest, compact(reordered), True),
        ("ledger", ledger, ledger.read_bytes() + b"\n", False),
        ("ancestor", ancestor, ancestor_bytes[:-1] + bytes([ancestor_bytes[-1] ^ 1]), False),
    ):
        label = f"reject-{name}"
        root = test.directory / label
        root.mkdir()
        with temporary_change(path, replacement):
            policy = test.write(label, {**template, "handoff": queue.reference(manifest)} if repin else template)
            inbox.invoke(test, label, inbox.watch_command(test, policy, root), reject=True,
                         timeout=inbox.WATCH_TIMEOUT)
            test.assertEqual(len(observed), 0, f"{label} contacted the coach")
            test.assertEqual(rotation.durable_files(root), {})
            test.assertEqual(path.read_bytes(), replacement)


def run(executable, output, openssl):
    test = queue.signatures.RequirementPublicationSignatureTests()
    test.exe = executable
    test.directory = output
    test.documents = output / "documents"
    source_workspace = output / "source"
    source = source_workspace / "inbox"
    test.snapshots = source_workspace / "snapshots"
    test.documents.mkdir(parents=True)
    source.mkdir(parents=True)
    test.snapshots.mkdir()
    bundle, target = output / "bundle", output / "target"
    bundle.mkdir()
    target.mkdir()
    test.list_checkpoint = routing.LIST_CHECKPOINT.resolve(strict=True)
    type(test).directory = output
    type(test).openssl = openssl
    exe_digest = sha256(executable)
    with tempfile.TemporaryDirectory(prefix="task-handoff-signing-") as keys:
        test.private_a = Path(keys).resolve() / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("seed", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        template, jobs, lessons, goals = inbox.fixtures(test, base, signature)
        prior_ledger = Path(template["priorAcceptance"]["path"]).replace(test.snapshots / "seed-acceptance.json")
        template = {**template, "priorAcceptance": queue.reference(prior_ledger),
                    "idleTimeoutMs": 0, "rotation": ROTATION}
        base_digest = sha256(base)
        seed = queue.check_holdouts(test, "seed", base, signature, goals, {"prior"})
        known_batches = []
        for name, job in zip(("source", "target"), jobs):
            requests = load_json(Path(job["batch"]["path"]))["requests"][:2]
            known_batches.append(test.write(f"{name}-known-batch", {"schemaVersion": 1, "requests": requests}))

        with queue.loopback(lessons[:1]) as (port, observed, _):
            policy = test.write("source-policy", {**template, "coach": {**template["coach"], "port": port}})
            head, history = learn_and_seal(test, "source", policy, source, observed, jobs[0], lessons[0],
                                           known_batches[0], base_digest)
            export_bundle(test, policy, source, bundle, observed)
        manifest = check_bundle(test, bundle, head, [base_digest], history)
        ancestor = bundle / f"requirement-{base_digest}.rgi"
        reference = queue.reference(manifest)
        source_workspace.rename(output / "source-isolated")
        for path in (source, base, prior_ledger, Path(head["index"]), Path(head["acceptance"]["path"])):
            test.assertFalse(path.exists(), path)
        carried = queue.check_holdouts(test, "carried", bundle / "index.rgi", head["signature"], goals,
                                       {"prior", "magnitude"})

        modules = template["modules"]
        policy = {key: value for key, value in template.items() if key not in {"parentSha256", "priorAcceptance"}}
        policy["modules"] = {key: modules[key] for key in ("schemaVersion", "listCheckpoint", "listMethod")
                             if key in modules}
        policy["handoff"] = reference
        with queue.loopback(lessons[1:]) as (port, observed, _):
            policy["coach"] = {**policy["coach"], "port": port}
            reject_damaged_bundles(test, policy, manifest, ancestor, observed)
            target_policy = test.write("target-policy", policy)
            final_head, submissions = learn_and_seal(test, "target", target_policy, target, observed, jobs[1], lessons[1],
                                                      known_batches[1], head["sha256"], history)
            forwarded = output / "forwarded-bundle"
            forwarded.mkdir()
            inbox.invoke(test, "export-forwarded", handoff_command(test, target_policy, target, forwarded),
                         timeout=inbox.WATCH_TIMEOUT)
            test.assertEqual(len(observed), 1, "Chained export contacted the coach")
        forwarded_manifest = check_bundle(test, forwarded, final_head, [head["sha256"], base_digest], history + submissions)
        final = queue.check_holdouts(test, "final", forwarded / "index.rgi", final_head["signature"], goals, set(goals))
        test.assertEqual(carried["prior"]["responseSha256"], seed["prior"]["responseSha256"])
        for name in ("prior", "magnitude"):
            test.assertEqual(final[name]["responseSha256"], carried[name]["responseSha256"])
        test.assertEqual(queue.reference(manifest), reference)
    test.assertEqual(sha256(executable), exe_digest)
    report = {"schemaVersion": 1, "exeSha256": exe_digest, "verifierSha256": sha256(Path(__file__)),
              "handoffSha256": reference["sha256"], "forwardedHandoffSha256": sha256(forwarded_manifest),
              "sourceSubmissions": [reply for _, reply in history],
              "targetSubmissions": [reply for _, reply in submissions],
              "holdouts": {"seed": seed, "carried": carried, "final": final}}
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task-learning handoff verified: sealed replay, signed package, historical numbering and retention")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    output = args.output.resolve()
    root = (routing.ROOT / "build/runs").resolve()
    if output.parent.parent != root or output.exists():
        parser.error("choose a fresh variant directory under build/runs/<name>/")
    openssl = shutil.which("openssl")
    if not openssl:
        parser.error("OpenSSL was not found on PATH")
    run(args.exe.resolve(strict=True), output, Path(openssl).resolve(strict=True))


if __name__ == "__main__":
    main()
