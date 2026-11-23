"""Verify signed task-learning inbox rotation with a loopback coach."""

import argparse
from hashlib import sha256 as hash_bytes
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


_spec = importlib.util.spec_from_file_location("task_learning_inbox", Path(__file__).with_name("test_task_learning_inbox.py"))
inbox = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inbox)
queue = inbox.queue
routing = inbox.routing
load_json = inbox.load_json
sha256 = inbox.sha256
ROTATION = {"jobsPerSegment": 1, "maxSegments": 3}


def check_marker(test, root, policy, schema, **limits):
    marker = load_json(root / "inbox.json")
    for key in ("schemaVersion", *limits):
        test.assertIs(type(marker[key]), int)
    test.assertEqual({**marker, "workingDirectory": Path(marker["workingDirectory"])},
                     {"schemaVersion": schema, "policySha256": sha256(policy),
                      "workingDirectory": test.directory, **limits})


def durable_files(root):
    files = inbox.durable_files(root)
    for segment in root.glob("segment-*"):
        files.update(inbox.durable_files(segment))
        seal = segment / "seal.json"
        if seal.is_file():
            files[seal] = seal.read_bytes()
    return files


def check_seal(test, path, number, *receipts):
    seal = load_json(path)
    # The receipt files hold the canonical JSON objects used as array elements.
    canonical = b"[" + b",".join(inbox.result_path(path.parent, job).read_bytes()
                                for job in range(1, len(receipts) + 1)) + b"]"
    test.assertIs(type(seal["schemaVersion"]), int)
    test.assertIs(type(seal["segment"]), int)
    test.assertEqual(seal, {"schemaVersion": 1, "segment": number, "jobs": [row["batchSha256"] for row in receipts],
                            "receiptsSha256": hash_bytes(canonical).hexdigest(), "head": receipts[-1]["head"]})
    return seal


def reject_damage(test, label, policy, root, path, damaged, observed):
    original = path.read_bytes()
    calls = len(observed)
    try:
        path.write_bytes(damaged)
        before = durable_files(root)
        inbox.invoke(test, label, inbox.watch_command(test, policy, root), reject=True, timeout=inbox.WATCH_TIMEOUT)
        test.assertEqual(len(observed), calls, f"{label} contacted the coach")
        test.assertEqual(durable_files(root), before)
    finally:
        path.write_bytes(original)


def exercise_rotation(test, template, jobs, lessons):
    root = test.directory / "rotation"
    root.mkdir()
    segments = [root / f"segment-{number}" for number in (1, 2, 3)]
    first, second, third = segments
    first_attempt, interrupted, third_attempt = (queue.attempt(segment, 1) for segment in segments)
    retry = queue.attempt(second, 1, 2)
    first_batch, second_batch = (Path(job["batch"]["path"]) for job in jobs)
    known = [load_json(first_batch)["requests"][1], load_json(second_batch)["requests"][1]]
    third_batch = test.write("learned-batch", {"schemaVersion": 1, "requests": known})
    fourth_batch = test.documents / "distinct-batch-at-capacity.json"
    fourth_batch.write_bytes(third_batch.read_bytes() + b"\n")
    seals = [segment / "seal.json" for segment in segments]

    with queue.loopback((*lessons, lessons[1]), pause_at=1) as (port, observed, paused):
        policy = test.write("rotation-policy", {**template, "coach": {**template["coach"], "port": port},
                                               "idleTimeoutMs": 0, "rotation": ROTATION})
        command = inbox.watch_command(test, policy, root)
        with inbox.watcher(test, "rotation-first", policy, root) as (owner, log):
            inbox.wait_for_inbox(test, owner, log, root)
            check_marker(test, root, policy, 2, **ROTATION)
            test.assertEqual(list(root.glob("segment-*")), [])
            initial = inbox.submit(test, "rotation-submit-first", root, first_batch)
            test.assertEqual(initial["job"], 1)
            inbox.check_envelope(test, first, initial, first_batch)
            inbox.wait_for(test, owner, log, "first seal", seals[0].is_file)
            test.assertEqual(len(observed), 1)
            queue.check_request(test, observed[0], first_attempt, lessons[0])
            first_head = inbox.check_publication(test, "rotation-first", first_attempt, jobs[0],
                                                 template["parentSha256"], lessons[0])
            first_receipt = inbox.check_result(test, first, initial, "published", 1, first_head)
            first_seal = check_seal(test, seals[0], 1, first_receipt)
            test.assertEqual(set(root.glob("segment-*")), {first})
            test.assertIsNone(owner.poll(), "Expected a live watcher between segments")
            committed = durable_files(root)
        test.assertNotEqual(owner.returncode, 0, "Expected termination between sealed segments")
        test.assertEqual(durable_files(root), committed)

        with inbox.watcher(test, "rotation-interrupted", policy, root) as (owner, log):
            next_job = inbox.submit(test, "rotation-submit-second", root, second_batch)
            test.assertEqual(next_job["job"], 2)
            local_second = {**next_job, "job": 1}
            inbox.check_envelope(test, second, local_second, second_batch)
            inbox.wait_for(test, owner, log, "second coach POST", paused.is_set)
            test.assertEqual(len(observed), 2)
            queue.check_request(test, observed[1], interrupted, lessons[1])
            claim = load_json(interrupted / "attempt.json")
            test.assertEqual(claim["parentSha256"], first_head["sha256"])
            test.assertEqual(claim["batchSha256"], next_job["batchSha256"])
            test.assertFalse((interrupted / "decision.json").exists())
            test.assertFalse(inbox.result_path(second, 1).exists())
            test.assertFalse(seals[1].exists())
            pending = durable_files(root)
            test.assertEqual({path: pending[path] for path in committed}, committed)
            test.assertEqual(inbox.submit(test, "rotation-repeat-first", root, first_batch), initial)
            inbox.submit(test, "rotation-backpressure", root, third_batch, reject=True)
            test.assertFalse(third.exists())
            inbox.invoke(test, "rotation-locked", command, reject=True, timeout=10)
            test.assertIsNone(owner.poll(), "The lock contender must lose while the original watcher is alive")
            test.assertEqual(len(observed), 2)
            test.assertEqual(durable_files(root), pending)
        test.assertNotEqual(owner.returncode, 0, "Expected termination during the second coach POST")
        test.assertEqual(durable_files(root), pending)

        digest = first_seal["receiptsSha256"]
        altered = ("0" if digest[0] != "0" else "1") + digest[1:]
        reject_damage(test, "rotation-damaged-seal", policy, root, seals[0],
                      json.dumps({**first_seal, "receiptsSha256": altered}).encode("utf-8"), observed)
        index = Path(first_head["index"])
        index_bytes = committed[index]
        reject_damage(test, "rotation-damaged-index", policy, root, index,
                      index_bytes[:-1] + bytes([index_bytes[-1] ^ 1]), observed)
        test.assertFalse(retry.exists())
        test.assertEqual(durable_files(root), pending)

        with inbox.watcher(test, "rotation-resume", policy, root) as (owner, log):
            inbox.wait_for(test, owner, log, "second seal", seals[1].is_file)
            test.assertEqual(len(observed), 3, "Only the interrupted job should contact the coach again")
            queue.check_request(test, observed[2], retry, lessons[1])
            test.assertEqual(load_json(retry / "attempt.json"), claim)
            head = inbox.check_publication(test, "rotation-second", retry, jobs[1], first_head["sha256"], lessons[1])
            second_receipt = inbox.check_result(test, second, local_second, "published", 2, head)
            second_seal = check_seal(test, seals[1], 2, second_receipt)
            test.assertFalse(third.exists())
            last = inbox.submit(test, "rotation-submit-third", root, third_batch)
            test.assertEqual(last["job"], 3)
            local_third = {**last, "job": 1}
            inbox.check_envelope(test, third, local_third, third_batch)
            inbox.wait_for(test, owner, log, "third seal", seals[2].is_file)
            inbox.check_exit(test, log, owner.wait(timeout=inbox.COMMAND_TIMEOUT))
        test.assertEqual(len(observed), 3, "The third job should already be supported by the learned head")
        decision = queue.check_attempt(test, third_attempt, head["sha256"],
                                       {"batch": queue.reference(third_batch)}, "no-gap")
        test.assertEqual([row["status"] for row in decision["baseline"]], [0, 0])
        third_receipt = inbox.check_result(test, third, local_third, "no-gap", 1, head)
        third_seal = check_seal(test, seals[2], 3, third_receipt)
        test.assertEqual(set(root.glob("segment-*")), set(segments))
        test.assertEqual(list(root.glob("job-*")), [])
        for segment, attempts in zip(segments, ({first_attempt}, {interrupted, retry}, {third_attempt})):
            test.assertEqual(set(segment.glob("job-*")),
                             {segment / "job-1.json", inbox.result_path(segment, 1), *attempts})
        test.assertEqual({path: path.read_bytes() for path in pending}, pending)
        final = durable_files(root)
        for batch, reply in zip((first_batch, second_batch, third_batch), (initial, next_job, last)):
            test.assertEqual(inbox.submit(test, f"rotation-full-repeat-{reply['job']}", root, batch), reply)
        inbox.submit(test, "rotation-full-distinct", root, fourth_batch, reject=True)
        inbox.invoke(test, "rotation-full-reopen", command, timeout=inbox.WATCH_TIMEOUT)
        test.assertEqual(len(observed), 3, "Reopening a full inbox contacted the coach")
        test.assertEqual(set(root.glob("segment-*")), set(segments))
        test.assertEqual(durable_files(root), final)

        # Reconstruct the boundary after the last receipt commit and before its seal commit.
        # Leave the interrupted writer's staging name to exercise seal publication recovery.
        final_seal = seals[2]
        final_seal.replace(third / ".task-response-seal.json.pending")
        inbox.invoke(test, "rotation-recover-unsealed", command, timeout=inbox.WATCH_TIMEOUT)
        test.assertFalse((third / ".task-response-seal.json.pending").exists())
        test.assertEqual(len(observed), 3, "Recovering a seal must not contact the coach")
        test.assertEqual(durable_files(root), final)
    return first_head, head, {"coachCalls": len(observed), "policySha256": sha256(policy),
                              "receipts": [first_receipt, second_receipt, third_receipt],
                              "seals": [first_seal, second_seal, third_seal]}


def exercise_legacy(test, template, job):
    root = test.directory / "legacy"
    root.mkdir()
    prior_request = load_json(Path(job["batch"]["path"]))["requests"][0]
    batch = test.write("legacy-known-batch", {"schemaVersion": 1, "requests": [prior_request]})
    with queue.loopback(()) as (port, observed, _):
        policy = test.write("legacy-policy", {**template, "coach": {**template["coach"], "port": port},
                                             "idleTimeoutMs": 0})
        with inbox.watcher(test, "legacy-watch", policy, root) as (owner, log):
            inbox.wait_for_inbox(test, owner, log, root)
            check_marker(test, root, policy, 1)
            reply = inbox.submit(test, "legacy-submit", root, batch)
            test.assertEqual(reply["job"], 1)
            inbox.check_envelope(test, root, reply, batch)
            inbox.wait_for(test, owner, log, "legacy result", inbox.result_path(root, 1).is_file)
            receipt = inbox.check_result(test, root, reply, "no-gap", 1, inbox.seed_head(template))
            test.assertTrue(queue.attempt(root, 1).is_dir())
            test.assertEqual(list(root.glob("segment-*")), [])
            test.assertFalse((root / "seal.json").exists())
            with test.assertRaises(subprocess.TimeoutExpired):
                owner.wait(timeout=0.25)
        test.assertEqual(len(observed), 0)
    return {"coachCalls": len(observed), "policySha256": sha256(policy), "receipt": receipt}


def exercise_concurrent_rotation(test, template, job):
    root = test.directory / "concurrent-rotation"
    root.mkdir()
    prior = load_json(Path(job["batch"]["path"]))["requests"][0]
    path = test.write("concurrent-known-batch", {"schemaVersion": 1, "requests": [prior]})
    batches = [path]
    for number in range(1, 4):
        variant = test.documents / f"concurrent-known-variant-{number}.json"
        variant.write_bytes(path.read_bytes() + b"\n" * number)
        batches.append(variant)
    seals = []
    with queue.loopback(()) as (port, observed, _):
        policy = test.write("concurrent-rotation-policy", {**template, "coach": {**template["coach"], "port": port},
                                                          "idleTimeoutMs": 0,
                                                          "rotation": {"jobsPerSegment": 2, "maxSegments": 2}})
        with inbox.watcher(test, "concurrent-rotation", policy, root) as (owner, log):
            inbox.wait_for_inbox(test, owner, log, root)
            for segment in (1, 2):
                left, right = batches[(segment - 1) * 2:segment * 2]
                replies = inbox.submit_concurrently(test, f"segment-{segment}-submit", root, (left, right, left, right))
                test.assertEqual(replies[:2], replies[2:])
                test.assertEqual({row["job"] for row in replies[:2]}, {segment * 2 - 1, segment * 2})
                directory = root / f"segment-{segment}"
                seal = directory / "seal.json"
                inbox.wait_for(test, owner, log, f"segment {segment} concurrent seal", seal.is_file)
                receipts = {}
                for submitted, batch in zip(replies, (left, right)):
                    local = {**submitted, "job": submitted["job"] - (segment - 1) * 2}
                    inbox.check_envelope(test, directory, local, batch)
                    receipts[local["job"]] = inbox.check_result(test, directory, local, "no-gap", 1,
                                                                inbox.seed_head(template))
                seals.append(check_seal(test, seal, segment, receipts[1], receipts[2]))
            inbox.check_exit(test, log, owner.wait(timeout=inbox.COMMAND_TIMEOUT))
        test.assertEqual(len(observed), 0)
    return {"coachCalls": len(observed), "seals": seals}


def run(executable, output, openssl):
    test = queue.signatures.RequirementPublicationSignatureTests()
    test.exe = executable
    test.directory = output
    test.documents = output / "documents"
    test.snapshots = output / "snapshots"
    test.documents.mkdir(parents=True)
    test.snapshots.mkdir()
    test.list_checkpoint = routing.LIST_CHECKPOINT.resolve(strict=True)
    type(test).directory = output
    type(test).openssl = openssl
    exe_digest = sha256(executable)
    with tempfile.TemporaryDirectory(prefix="task-rotation-signing-") as keys:
        test.private_a = Path(keys).resolve() / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("seed", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        template, jobs, lessons, goals = inbox.fixtures(test, base, signature)
        seed = queue.check_holdouts(test, "seed", base, signature, goals, {"prior"})
        first, head, rotation = exercise_rotation(test, template, jobs, lessons)
        retained = queue.check_holdouts(test, "first", Path(first["index"]), first["signature"], goals,
                                        {"prior", "magnitude"})
        final = queue.check_holdouts(test, "final", Path(head["index"]), head["signature"], goals, set(goals))
        for name, expected in (("prior", seed["prior"]), ("magnitude", retained["magnitude"])):
            test.assertEqual(final[name]["responseSha256"], expected["responseSha256"])
        test.assertEqual(retained["prior"]["responseSha256"], seed["prior"]["responseSha256"])
        legacy = exercise_legacy(test, template, jobs[0])
        concurrent = exercise_concurrent_rotation(test, template, jobs[0])
        test.assertEqual(sha256(base), template["parentSha256"])
    test.assertEqual(sha256(executable), exe_digest)
    report = {"schemaVersion": 1, "exeSha256": exe_digest, "verifierSha256": sha256(Path(__file__)),
              "exportVerifierSha256": sha256(routing.EXPORT_VERIFIER), "rotation": rotation, "legacy": legacy,
              "concurrent": concurrent, "holdouts": {"seed": seed, "first": retained, "final": final}}
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task-learning inbox rotation verified: seals, signed heads, recovery, capacity and legacy layout")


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
