"""Verify the signed learning inbox with a loopback coach and an existing executable."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier, Event, Thread
import time


_spec = importlib.util.spec_from_file_location("task_learning_queue", Path(__file__).with_name("test_task_learning_queue.py"))
queue = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(queue)
load_json = queue.load_json
sha256 = queue.sha256
routing = queue.routing
WATCH_TIMEOUT = queue.QUEUE_TIMEOUT
COMMAND_TIMEOUT = 30


def fixtures(test, base, signature):
    manifest, lessons, goals = queue.fixtures(test, base, signature)
    jobs = manifest.pop("jobs")[:2]
    topics = []
    previous = load_json(Path(manifest["priorAcceptance"]["path"]))["cases"]
    for number, job in enumerate(jobs, 1):
        topic, = job["topics"]
        combined = load_json(Path(topic["acceptance"]["path"]))["cases"]
        test.assertEqual(combined[:len(previous)], previous)
        added = combined[len(previous):]
        test.assertTrue(added)
        delta = test.write(f"inbox-topic-{number}", {"schemaVersion": 1, "cases": added})
        topics.append({**topic, "acceptance": queue.reference(delta)})
        previous = combined
    return {**manifest, "topics": topics, "pollMs": 20, "idleTimeoutMs": 8000}, jobs, lessons, goals


def watch_command(test, policy, directory):
    return [str(arg) for arg in (test.exe, "task-learn-watch", policy, directory, *routing.VERIFY_EXPORT,
                                 "--sign", test.private_a, test.trust_a)]


def check_exit(test, log, code, *, reject=False):
    diagnostics = log.read_text(encoding="utf-8", errors="replace")
    test.assertEqual(code, 1 if reject else 0, f"{log.name}\n{diagnostics}")
    test.assertNotIn("memory leak detected", diagnostics.casefold(), f"{log.name}\n{diagnostics}")
    if reject:
        test.assertIn("ERROR:", diagnostics, log.name)


def invoke(test, label, command, *, reject=False, timeout=COMMAND_TIMEOUT):
    child = subprocess.run(command, cwd=test.directory, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=timeout, check=False)
    log = test.directory / f"{label}.log"
    log.write_text(f"argv={json.dumps(command)}\nreturncode={child.returncode}\n"
                   f"stdout:\n{child.stdout}\nstderr:\n{child.stderr}\n", encoding="utf-8")
    check_exit(test, log, child.returncode, reject=reject)
    return child.stdout


@contextmanager
def watcher(test, label, policy, directory):
    command = watch_command(test, policy, directory)
    log = test.directory / f"{label}.log"
    with log.open("wb") as stream:
        stream.write(f"argv={json.dumps(command)}\n".encode())
        stream.flush()
        child = subprocess.Popen(command, cwd=test.directory, stdout=stream, stderr=subprocess.STDOUT)
        try:
            yield child, log
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


def wait_for(test, child, log, description, ready):
    deadline = time.monotonic() + WATCH_TIMEOUT
    while not ready():
        if child.poll() is not None or time.monotonic() >= deadline:
            test.fail(f"Watcher did not reach {description} (exit {child.poll()})\n"
                      f"{log.read_text(encoding='utf-8', errors='replace')}")
        time.sleep(0.025)


def wait_for_inbox(test, child, log, directory):
    marker = directory / "inbox.json"
    wait_for(test, child, log, "inbox readiness", marker.is_file)
    test.assertIsInstance(load_json(marker), dict)


def submit(test, label, directory, batch, *, reject=False):
    stdout = invoke(test, label, [str(test.exe), "task-learn-submit", str(directory), str(batch)], reject=reject)
    if reject:
        return None
    reply = json.loads(stdout)
    test.assertEqual(reply, {"schemaVersion": 1, "job": reply["job"], "batchSha256": sha256(batch)}, label)
    test.assertIs(type(reply["job"]), int)
    test.assertGreater(reply["job"], 0)
    return reply


def submit_concurrently(test, label, directory, batches):
    gate = Barrier(len(batches), timeout=COMMAND_TIMEOUT)

    def send(number, batch):
        gate.wait()
        return submit(test, f"{label}-{number}", directory, batch)

    with ThreadPoolExecutor(max_workers=len(batches)) as pool:
        calls = [pool.submit(send, number, batch) for number, batch in enumerate(batches, 1)]
        return [call.result() for call in calls]


def check_envelope(test, directory, submission, batch):
    path = directory / f"job-{submission['job']}.json"
    envelope = load_json(path)
    test.assertEqual(set(envelope), {"schemaVersion", "batchSha256", "batchBase64"})
    test.assertEqual(envelope["schemaVersion"], 1)
    test.assertEqual(envelope["batchSha256"], submission["batchSha256"])
    test.assertEqual(base64.b64decode(envelope["batchBase64"], validate=True), batch.read_bytes())
    return path


def result_path(directory, job):
    return directory / f"job-{job}-result.json"


def check_result(test, directory, submission, status, attempts, head, *, retrieval_sha=None):
    receipt = load_json(result_path(directory, submission["job"]))
    fields = {"schemaVersion", "batchSha256", "status", "attempts", "head"}
    if retrieval_sha is not None:
        fields.add("retrievalSha256")
        test.assertEqual(receipt["retrievalSha256"], retrieval_sha)
    test.assertEqual(set(receipt), fields)
    test.assertEqual({key: receipt[key] for key in ("schemaVersion", "batchSha256", "status", "attempts")},
                     {"schemaVersion": 1, "batchSha256": submission["batchSha256"],
                      "status": status, "attempts": attempts})

    def native_paths(value):
        acceptance = value["acceptance"]
        return {**value, "index": Path(value["index"]), "acceptance": {**acceptance, "path": Path(acceptance["path"])}}

    test.assertEqual(native_paths(receipt["head"]), native_paths(head))
    return receipt


def check_publication(test, label, directory, job, parent_sha, lesson):
    topic, = job["topics"]
    expected = topic["acceptance"]
    ledger = directory / "acceptance.json"
    test.assertEqual(load_json(ledger), load_json(Path(expected["path"])))
    # The inbox serializes its cumulative ledger. Verify its bytes against the decision and its cases against the fixture.
    decision = load_json(directory / "decision.json")
    combined = {**job, "topics": [{**topic, "acceptance": {**expected, "sha256": decision["acceptanceSha256"]}}]}
    return queue.check_publication(test, label, directory, combined, parent_sha, lesson)


def durable_files(directory):
    paths = [directory / "inbox.json", *directory.glob("job-*.json"), *directory.glob("job-*-attempt-*/**/*")]
    return {path: path.read_bytes() for path in paths if path.is_file()}


def reject_tampering(test, label, policy, directory, path, changed, observed):
    original = path.read_bytes()
    calls = len(observed)
    try:
        path.write_text(json.dumps(changed), encoding="utf-8")
        before = durable_files(directory)
        attempts = set(directory.glob("job-*-attempt-*"))
        invoke(test, label, watch_command(test, policy, directory), reject=True, timeout=WATCH_TIMEOUT)
        test.assertEqual(len(observed), calls, f"{label} reached the coach")
        test.assertEqual(durable_files(directory), before)
        test.assertEqual(set(directory.glob("job-*-attempt-*")), attempts)
    finally:
        path.write_bytes(original)


def exercise_recovery(test, template, jobs, lessons):
    directory = test.directory / "recovery"
    directory.mkdir()
    first_batch, second_batch = (Path(job["batch"]["path"]) for job in jobs)
    second_copy = test.documents / "batch-2-copy.json"
    second_copy.write_bytes(second_batch.read_bytes())
    first = queue.attempt(directory, 1)
    interrupted = queue.attempt(directory, 2)
    retried = queue.attempt(directory, 2, 2)
    first_result, second_result = (result_path(directory, job) for job in (1, 2))
    with queue.loopback((*lessons, lessons[1]), pause_at=1) as (port, observed, paused):
        policy = test.write("recovery-policy", {**template, "coach": {**template["coach"], "port": port}})
        with watcher(test, "interrupted", policy, directory) as (owner, log):
            wait_for_inbox(test, owner, log, directory)
            initial = submit(test, "submit-first", directory, first_batch)
            test.assertEqual(initial["job"], 1)
            check_envelope(test, directory, initial, first_batch)
            wait_for(test, owner, log, first_result.name, first_result.is_file)
            test.assertEqual(len(observed), 1)
            first_commit = durable_files(directory)
            test.assertEqual(submit(test, "duplicate-completed-first", directory, first_batch), initial)
            test.assertEqual(durable_files(directory), first_commit)

            second, duplicate = submit_concurrently(test, "submit-second", directory, (second_batch, second_copy))
            test.assertEqual(second["job"], 2)
            test.assertEqual(duplicate, second)
            second_envelope = check_envelope(test, directory, second, second_batch)
            wait_for(test, owner, log, "the second coach POST", paused.is_set)
            test.assertEqual(len(observed), 2)
            queue.check_request(test, observed[0], first, lessons[0])
            queue.check_request(test, observed[1], interrupted, lessons[1])
            committed = load_json(first / "decision.json")
            test.assertEqual(committed["status"], "published")
            pending = load_json(interrupted / "attempt.json")
            test.assertEqual(pending["parentSha256"], committed["indexSha256"])
            test.assertEqual(pending["batchSha256"], second["batchSha256"])
            test.assertFalse((interrupted / "decision.json").exists())
            test.assertFalse(second_result.exists())
            before_lock = durable_files(directory)
            invoke(test, "locked", watch_command(test, policy, directory), reject=True, timeout=10)
            test.assertIsNone(owner.poll(), "The lock contender must lose while the original watcher is alive")
            test.assertEqual(len(observed), 2, "The lock contender contacted the coach")
            test.assertEqual(durable_files(directory), before_lock)
        test.assertNotEqual(owner.returncode, 0, "Expected termination during the second HTTP request")
        test.assertFalse((interrupted / "decision.json").exists())
        test.assertFalse(second_result.exists())
        test.assertEqual(durable_files(directory), before_lock)

        changed = {**load_json(second_envelope), "batchBase64": base64.b64encode(first_batch.read_bytes()).decode("ascii")}
        reject_tampering(test, "damaged-incoming-batch", policy, directory, second_envelope, changed, observed)
        test.assertEqual(durable_files(directory), before_lock)
        invoke(test, "resume", watch_command(test, policy, directory), timeout=WATCH_TIMEOUT)
        test.assertEqual(len(observed), 3, "Only the interrupted job should contact the coach again")
        queue.check_request(test, observed[2], retried, lessons[1])
        test.assertEqual(set(directory.glob("job-*-attempt-*")), {first, interrupted, retried})
        test.assertEqual({path: path.read_bytes() for path in before_lock}, before_lock)
        interrupted_claim, retry_claim = (load_json(path / "attempt.json") for path in (interrupted, retried))
        test.assertEqual(interrupted_claim, retry_claim)

        first_head = check_publication(test, "inbox-first", first, jobs[0], template["parentSha256"], lessons[0])
        head = check_publication(test, "inbox-second", retried, jobs[1], first_head["sha256"], lessons[1])
        receipts = [check_result(test, directory, initial, "published", 1, first_head),
                    check_result(test, directory, second, "published", 2, head)]
        final = durable_files(directory)
        test.assertEqual(submit(test, "duplicate-retried-second", directory, second_copy), second)
        changed = {**receipts[0], "attempts": 2}
        reject_tampering(test, "damaged-completed-receipt", policy, directory, first_result, changed, observed)
        invoke(test, "reopen", watch_command(test, policy, directory), timeout=WATCH_TIMEOUT)
        test.assertEqual(len(observed), 3, "Reopening a completed inbox contacted the coach")
        test.assertEqual(durable_files(directory), final)
    return first_head, head, {"coachCalls": len(observed), "receipts": receipts, "policySha256": sha256(policy)}


def seed_head(template):
    return {"index": template["modules"]["expressionCheckpoint"], "sha256": template["parentSha256"],
            "signature": template["modules"]["expressionSignature"]["signature"],
            "acceptance": template["priorAcceptance"]}


def exercise_concurrent_submissions(test, template, batch):
    directory = test.directory / "concurrent"
    directory.mkdir()
    variant = test.documents / "known-only-batch-with-newline.json"
    variant.write_bytes(batch.read_bytes() + b"\n")
    test.assertEqual(load_json(batch), load_json(variant))
    test.assertNotEqual(sha256(batch), sha256(variant))
    bad = test.write("empty-batch", {"schemaVersion": 1, "requests": []})
    head = seed_head(template)
    expected_paths = {result_path(directory, job) for job in (1, 2)}
    with queue.loopback(()) as (port, observed, _):
        document = {**template, "coach": {**template["coach"], "port": port}, "idleTimeoutMs": 0}
        for poll in (19, 5001):
            invalid = test.directory / f"poll-{poll}"
            invalid.mkdir()
            policy = test.write(f"invalid-poll-{poll}", {**document, "pollMs": poll})
            invoke(test, f"invalid-poll-{poll}", watch_command(test, policy, invalid), reject=True)
            test.assertFalse((invalid / "inbox.json").exists())
        policy = test.write("concurrent-policy", document)
        with watcher(test, "concurrent", policy, directory) as (owner, log):
            wait_for_inbox(test, owner, log, directory)
            before = durable_files(directory)
            submit(test, "invalid-batch", directory, bad, reject=True)
            test.assertEqual(durable_files(directory), before)
            left, right, duplicate_left, duplicate_right = submit_concurrently(
                test, "submit-distinct", directory, (batch, variant, batch, variant))
            test.assertEqual(left, duplicate_left)
            test.assertEqual(right, duplicate_right)
            test.assertEqual({left["job"], right["job"]}, {1, 2})
            check_envelope(test, directory, left, batch)
            check_envelope(test, directory, right, variant)
            wait_for(test, owner, log, "both no-gap receipts", lambda: all(path.is_file() for path in expected_paths))
            with test.assertRaises(subprocess.TimeoutExpired):
                owner.wait(timeout=0.25)
            receipts = [check_result(test, directory, row, "no-gap", 1, head)
                        for row in sorted((left, right), key=lambda row: row["job"])]
            test.assertEqual(set(directory.glob("job-*.json")), expected_paths | {directory / "job-1.json", directory / "job-2.json"})
            test.assertEqual(set(directory.glob("job-*-attempt-*")), {queue.attempt(directory, job) for job in (1, 2)})
            test.assertEqual(len(observed), 0, "Invalid and already-supported batches must not contact the coach")
    return {"coachCalls": len(observed), "receipts": receipts, "policySha256": sha256(policy)}


def exercise_retry_budget(test, template, learning_batch, known_batch, lesson):
    directory = test.directory / "retry-budget"
    directory.mkdir()
    observed = []
    release = Event()

    class StalledCoach(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            observed.append((self.path, "Authorization" in self.headers, payload))
            release.wait(queue.COACH_TIMEOUT_MS / 1000)

    with ThreadingHTTPServer(("127.0.0.1", 0), StalledCoach) as coach:
        thread = Thread(target=coach.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            policy = test.write("budget-policy", {**template, "coach": {**template["coach"], "port": coach.server_port}})
            first_result = result_path(directory, 1)
            attempts = [queue.attempt(directory, 1, number) for number in (1, 2)]
            for number, attempt in enumerate(attempts, 1):
                with watcher(test, f"budget-interrupt-{number}", policy, directory) as (owner, log):
                    wait_for_inbox(test, owner, log, directory)
                    if number == 1:
                        first = submit(test, "budget-submit-first", directory, learning_batch)
                        test.assertEqual(first["job"], 1)
                    wait_for(test, owner, log, f"attempt {number} POST", lambda: len(observed) >= number)
                    test.assertEqual(len(observed), number)
                    queue.check_request(test, observed[-1], attempt, lesson)
                    if number == 1:
                        second = submit(test, "budget-submit-second", directory, known_batch)
                        test.assertEqual(second["job"], 2)
                    test.assertIsNone(owner.poll())
                    test.assertFalse((attempt / "decision.json").exists())
                    test.assertFalse(first_result.exists())
                test.assertNotEqual(owner.returncode, 0)
                test.assertFalse((attempt / "decision.json").exists())
            before = durable_files(directory)
            invoke(test, "budget-resume", watch_command(test, policy, directory), timeout=WATCH_TIMEOUT)
            test.assertEqual(len(observed), 2, "The exhausted job was retried or the known job contacted the coach")
            test.assertEqual(set(directory.glob("job-*-attempt-*")), {*attempts, queue.attempt(directory, 2)})
            test.assertEqual({path: path.read_bytes() for path in before}, before)
            head = seed_head(template)
            receipts = [check_result(test, directory, first, "interrupted", 2, head),
                        check_result(test, directory, second, "no-gap", 1, head)]
        finally:
            release.set()
            coach.shutdown()
            thread.join()
    return {"coachCalls": len(observed), "receipts": receipts, "policySha256": sha256(policy)}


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
    with tempfile.TemporaryDirectory(prefix="task-inbox-signing-") as keys:
        test.private_a = Path(keys).resolve() / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("seed", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        template, jobs, lessons, goals = fixtures(test, base, signature)
        baseline = queue.check_holdouts(test, "seed", base, signature, goals, {"prior"})
        first, head, recovery = exercise_recovery(test, template, jobs, lessons)
        retained = queue.check_holdouts(test, "first", Path(first["index"]), first["signature"], goals, {"prior", "magnitude"})
        final = queue.check_holdouts(test, "final", Path(head["index"]), head["signature"], goals, set(goals))
        test.assertEqual(final["magnitude"]["responseSha256"], retained["magnitude"]["responseSha256"])
        test.assertEqual(final["prior"]["responseSha256"], baseline["prior"]["responseSha256"])
        test.assertEqual(retained["prior"]["responseSha256"], baseline["prior"]["responseSha256"])
        learning_batch = Path(jobs[0]["batch"]["path"])
        prior_request = load_json(learning_batch)["requests"][0]
        known_batch = test.write("known-only-batch", {"schemaVersion": 1, "requests": [prior_request]})
        concurrent = exercise_concurrent_submissions(test, template, known_batch)
        budget = exercise_retry_budget(test, template, learning_batch, known_batch, lessons[0])
        test.assertEqual(sha256(base), template["parentSha256"])
    test.assertEqual(sha256(executable), exe_digest)
    report = {"schemaVersion": 1, "exeSha256": exe_digest, "verifierSha256": sha256(Path(__file__)),
              "exportVerifierSha256": sha256(routing.EXPORT_VERIFIER), "recovery": recovery, "concurrent": concurrent,
              "retryBudget": budget, "holdouts": {"seed": baseline, "first": retained, "final": final}}
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task-learning inbox verified: signed cumulative learning, holdouts, concurrent submission, locking and recovery")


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
