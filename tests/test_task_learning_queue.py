"""Verify the signed task-learning queue with a real loopback coach and an existing executable."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time


_spec = importlib.util.spec_from_file_location("task_learning", Path(__file__).with_name("test_task_learning.py"))
task_learning = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(task_learning)
p09 = task_learning.p09
routing = p09.routing
signatures = p09.signatures
load_json = routing.expression.load_json
sha256 = signatures.sha256
COACH_PATH = "/v1/chat/completions"
COACH_TIMEOUT_MS = 30_000
QUEUE_TIMEOUT = 270


def reference(path):
    return {"path": str(path), "sha256": sha256(path)}


def fixtures(test, base, signature):
    _, _, (_, magnitude, magnitude_body), (_, tally, tally_body) = p09.pool()

    def total(values):
        return sum(map(abs, values))

    def nonnegative(values):
        return sum(value >= 0 for value in values)

    def magnitude_transfer(values):
        return total(values) - len(values)

    def tally_transfer(values):
        return sum(values) + nonnegative(values)

    def prior(values):
        return -sum(values)

    discovery = [p09.task("compute " + lesson["pattern"].replace("{0}", "values"), oracle)
                 for lesson, oracle in ((magnitude, total), (tally, nonnegative))]
    followup = [p09.task(f"compute {lesson['pattern'].replace('{0}', 'values')} as selected; "
                         "return negate result selected", lambda values, oracle=oracle: -oracle(values))
                for lesson, oracle in ((magnitude, total), (tally, nonnegative))]
    holdout_cases = ([-19, 9, 2], [-6, -6, 4, 4], [11, 11, -4, 0])
    goals = {
        "magnitude": (p09.task("return subtract count of values from magnitude total of values",
                               magnitude_transfer, holdout_cases), magnitude_transfer),
        "tally": (p09.task("return add sum of values and nonnegative tally of values",
                           tally_transfer, holdout_cases), tally_transfer),
        "prior": (p09.task("compute sum of values as total; return negate result total", prior, holdout_cases), prior),
    }
    for (request, _), values in zip(goals.values(), ([21, -10, 0], [-24, 14, 0, 0], [5, -19, 2])):
        request["input"]["values"] = values
    groups = (p09.CREATION_INPUTS, p09.ACCEPTANCE_INPUTS, ([2, -3, 9],), holdout_cases,
              tuple(request["input"]["values"] for request, _ in goals.values()), p09.HELD_OUT_INPUTS)
    used = set()
    for inputs in groups:
        current = set(map(tuple, inputs))
        test.assertTrue(used.isdisjoint(current), (used, current))
        used.update(current)

    cases = []
    prior_ledger = test.write("seed-acceptance", {"schemaVersion": 1, "cases": cases})
    topics = []
    for name, lesson, body in (("magnitude", magnitude, magnitude_body), ("tally", tally, tally_body)):
        pattern = lesson["pattern"]
        cases.append({"text": "return " + pattern.replace("{0}", "values"), "status": 0, "body": body})
        ledger = test.write(f"{name}-acceptance", {"schemaVersion": 1, "cases": cases})
        topics.append({"pattern": pattern, "type": 0, "acceptance": reference(ledger), "holdout": [goals[name][0]]})
    prior_request = p09.task("compute sum of values as total; return negate result total", prior)
    rounds = (([prior_request, discovery[0], followup[0]], topics[0]),
              ([discovery[0], discovery[1], followup[1]], topics[1]),
              (discovery, topics[1]))
    jobs = [{"batch": reference(test.write(f"batch-{number}", {"schemaVersion": 1, "requests": requests})),
             "topics": [topic]}
            for number, (requests, topic) in enumerate(rounds, 1)]
    manifest = {
        "schemaVersion": 1, "intervalMs": 0,
        "modules": {"schemaVersion": 1, "listCheckpoint": str(test.list_checkpoint), "expressionCheckpoint": str(base),
                    "expressionSignature": {"trustedKeys": str(test.trust_a), "signature": signature}},
        "parentSha256": sha256(base), "priorAcceptance": reference(prior_ledger), "jobs": jobs,
        "coach": {"schemaVersion": 1, "host": "127.0.0.1", "port": 1, "path": COACH_PATH,
                  "model": "loopback-fixture", "timeoutMs": COACH_TIMEOUT_MS,
                  "apiKeyEnvironment": "", "curriculumPath": ""},
        "transport": "loopback-http",
    }
    return manifest, (magnitude, tally), goals


@contextmanager
def loopback(lessons, *, pause_at=None):
    replies = [task_learning.lesson_response(lesson) for lesson in lessons]
    observed = []
    request_lock = Lock()
    paused, release = Event(), Event()

    class Coach(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            with request_lock:
                number = len(observed)
                observed.append((self.path, "Authorization" in self.headers, payload))
            if number == pause_at:
                paused.set()
                release.wait(COACH_TIMEOUT_MS / 1000)
                return
            expected = number < len(replies)
            body = replies[number] if expected else b""
            self.send_response(200 if expected else 500)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Coach) as coach:
        thread = Thread(target=coach.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield coach.server_port, observed, paused
        finally:
            release.set()
            coach.shutdown()
            thread.join()


def queue_command(test, manifest, directory):
    return [str(arg) for arg in (test.exe, "task-learn-queue", manifest, directory, *routing.VERIFY_EXPORT,
                                 "--sign", test.private_a, test.trust_a)]


def invoke(test, label, manifest, directory, *, reject=False, timeout=QUEUE_TIMEOUT):
    log = test.directory / f"{label}.log"
    with log.open("wb") as stream:
        child = subprocess.run(queue_command(test, manifest, directory), cwd=test.directory,
                               stdout=stream, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    diagnostics = log.read_text(encoding="utf-8", errors="replace")
    test.assertEqual(child.returncode, 1 if reject else 0, f"{label}\n{diagnostics}")
    test.assertNotIn("memory leak detected", diagnostics.casefold(), f"{label}\n{diagnostics}")
    if reject:
        test.assertIn("ERROR:", diagnostics, label)


def attempt(directory, job, number=1):
    return directory / f"job-{job}-attempt-{number}"


def check_request(test, observation, directory, lesson):
    path, authenticated, payload = observation
    test.assertEqual(path, COACH_PATH)
    test.assertFalse(authenticated)
    test.assertEqual(payload, (directory / "request.json").read_bytes())
    test.assertIn(lesson["pattern"], json.loads(payload)["messages"][1]["content"])
    test.assertFalse((directory / "response.json").exists())


def immutable_files(directory):
    paths = (directory / "queue.json", directory / "result.json")
    paths = (*paths, *directory.glob("job-*-attempt-*/**/*"))
    return {path: path.read_bytes() for path in paths if path.is_file()}


def interrupt_second_job(test, manifest, directory, observed, paused, lessons):
    log = test.directory / "interrupted.log"
    with log.open("wb") as stream:
        owner = subprocess.Popen(queue_command(test, manifest, directory), cwd=test.directory,
                                 stdout=stream, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + QUEUE_TIMEOUT
            while not paused.wait(0.05):
                if owner.poll() is not None or time.monotonic() >= deadline:
                    test.fail(f"Queue did not reach the second HTTP request (exit {owner.poll()})\n"
                              f"{log.read_text(encoding='utf-8', errors='replace')}")
            first, second = attempt(directory, 1), attempt(directory, 2)
            test.assertEqual(len(observed), 2)
            for call, path, lesson in zip(observed, (first, second), lessons):
                check_request(test, call, path, lesson)
            committed = load_json(first / "decision.json")
            test.assertEqual(committed["status"], "published")
            test.assertTrue((first / "acceptance.json").is_file())
            pending = load_json(second / "attempt.json")
            test.assertEqual(pending["parentSha256"], committed["indexSha256"])
            test.assertEqual(pending["batchSha256"], load_json(manifest)["jobs"][1]["batch"]["sha256"])
            test.assertFalse((second / "decision.json").exists())
            test.assertFalse((directory / "result.json").exists())
            before_lock = immutable_files(directory)
            invoke(test, "locked", manifest, directory, reject=True, timeout=10)
            test.assertIsNone(owner.poll(), "The lock contender must lose while the owner is alive")
            test.assertEqual(len(observed), 2, "The lock contender contacted the coach")
            test.assertEqual(immutable_files(directory), before_lock)
        finally:
            if owner.poll() is None:
                owner.kill()
            owner.wait(timeout=10)
    test.assertNotEqual(owner.returncode, 0, "Expected abrupt termination during the second HTTP request")
    test.assertFalse((attempt(directory, 2) / "decision.json").exists())


def check_attempt(test, directory, parent_sha, job, status):
    receipt = load_json(directory / "attempt.json")
    test.assertEqual(receipt["schemaVersion"], 1)
    test.assertEqual(receipt["parentSha256"], parent_sha)
    test.assertEqual(receipt["batchSha256"], job["batch"]["sha256"])
    test.assertRegex(receipt["configSha256"], r"\A[0-9a-f]{64}\Z")
    decision = load_json(directory / "decision.json")
    test.assertEqual(decision["schemaVersion"], 1)
    test.assertEqual(decision["parentSha256"], parent_sha)
    test.assertEqual(decision["status"], status, decision)
    test.assertFalse((directory / "response.json").exists())
    return decision


def check_publication(test, label, directory, job, parent_sha, lesson):
    decision = check_attempt(test, directory, parent_sha, job, "published")
    test.assertEqual(decision["phase"], "complete")
    test.assertEqual(decision["topic"], lesson["pattern"])
    test.assertEqual([row["status"] for row in decision["baseline"]], [0, 1, 1])
    test.assertEqual(load_json(directory / "course.json"), lesson)
    index, ledger = directory / "index.rgi", directory / "acceptance.json"
    expected = job["topics"][0]["acceptance"]
    test.assertFalse(ledger.samefile(Path(expected["path"])), "Committed acceptance must have its own file")
    test.assertFalse(ledger.is_symlink())
    test.assertEqual(sha256(ledger), expected["sha256"])
    digest = sha256(index)
    test.assertNotEqual(digest, parent_sha)
    test.assertEqual(decision["indexSha256"], digest)
    for kind, signature, message in (
        ("index", decision["indexSignature"], signatures.publication_message(digest, version=3)),
        ("acceptance", decision["acceptanceSignature"], signatures.acceptance_message(digest, sha256(ledger))),
    ):
        test.assertRegex(signature, r"\A[0-9a-f]{512}\Z")
        message_path = test.documents / f"{label}-{kind}.message"
        signature_path = test.documents / f"{label}-{kind}.sig"
        message_path.write_bytes(message)
        signature_path.write_bytes(bytes.fromhex(signature))
        test.run_openssl("dgst", "-sha256", "-verify", test.trust_a, "-signature", signature_path,
                         "-sigopt", "rsa_padding_mode:pkcs1", message_path)
    return {"index": str(index), "sha256": digest, "signature": decision["indexSignature"],
            "acceptance": {**reference(ledger), "signature": decision["acceptanceSignature"]}}


def check_drained(test, label, manifest, directory, observed, lessons, second_attempt):
    document = load_json(manifest)
    jobs = document["jobs"]
    first, second, third = attempt(directory, 1), attempt(directory, 2, second_attempt), attempt(directory, 3)
    expected_attempts = {first, second, third}
    if second_attempt == 2:
        expected_attempts.add(attempt(directory, 2))
    test.assertEqual(set(directory.glob("job-*-attempt-*")), expected_attempts)
    test.assertEqual(len(observed), 1 + second_attempt)
    check_request(test, observed[0], first, lessons[0])
    check_request(test, observed[-1], second, lessons[1])
    first_head = check_publication(test, f"{label}-first", first, jobs[0], document["parentSha256"], lessons[0])
    head = check_publication(test, f"{label}-second", second, jobs[1], first_head["sha256"], lessons[1])
    no_gap = check_attempt(test, third, head["sha256"], jobs[2], "no-gap")
    test.assertEqual(no_gap["topicVotes"], [0])
    test.assertEqual([row["status"] for row in no_gap["baseline"]], [0, 0])
    for name in ("request.json", "course.json", "index.rgi", "acceptance.json"):
        test.assertFalse((third / name).exists(), name)
    claim = load_json(directory / "queue.json")
    manifest_digest = sha256(manifest)
    test.assertEqual(claim["schemaVersion"], 1)
    test.assertEqual(claim["manifestSha256"], manifest_digest)
    result = load_json(directory / "result.json")
    test.assertEqual(set(result), {"schemaVersion", "manifestSha256", "status", "jobs", "head"})
    test.assertEqual(result["schemaVersion"], 1)
    test.assertEqual(result["manifestSha256"], manifest_digest)
    test.assertEqual(result["status"], "drained")
    test.assertEqual(result["jobs"], [{"status": "published", "attempts": 1},
                                     {"status": "published", "attempts": second_attempt},
                                     {"status": "no-gap", "attempts": 1}])
    # Compare paths using native path semantics, including Windows separators and case.
    actual_head = result["head"]
    actual_acceptance = actual_head["acceptance"]
    test.assertEqual({**actual_head, "index": Path(actual_head["index"]),
                      "acceptance": {**actual_acceptance, "path": Path(actual_acceptance["path"])}},
                     {**head, "index": Path(head["index"]),
                      "acceptance": {**head["acceptance"], "path": Path(head["acceptance"]["path"])}})
    return first_head, head, result["jobs"]


def exercise_queue(test, template, lessons, *, interrupted):
    label = "recovery" if interrupted else "uninterrupted"
    directory = test.directory / label
    directory.mkdir()
    replies = (*lessons, lessons[1]) if interrupted else lessons
    with loopback(replies, pause_at=1 if interrupted else None) as (port, observed, paused):
        document = {**template, "coach": {**template["coach"], "port": port}}
        manifest = test.write(label + "-manifest", document)
        if interrupted:
            interrupt_second_job(test, manifest, directory, observed, paused, lessons)
            first = attempt(directory, 1)
            committed = immutable_files(directory)
            committed = {path: data for path, data in committed.items() if path.is_relative_to(first)}
            index = first / "index.rgi"
            original = committed[index]
            index.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            try:
                invoke(test, "damaged-committed-index", manifest, directory, reject=True)
                test.assertEqual(len(observed), 2, "Corrupted committed index reached the coach")
                test.assertFalse(attempt(directory, 2, 2).exists())
                test.assertFalse((directory / "result.json").exists())
            finally:
                index.write_bytes(original)

        invoke(test, label, manifest, directory)
        if interrupted:
            test.assertEqual({path: path.read_bytes() for path in committed}, committed)
        first, head, jobs = check_drained(test, label, manifest, directory, observed, lessons, 2 if interrupted else 1)
        before = immutable_files(directory)
        calls = len(observed)
        invoke(test, label + "-reopen", manifest, directory)
        test.assertEqual(len(observed), calls, "Reopening a drained queue contacted the coach")
        test.assertEqual(immutable_files(directory), before)
        if not interrupted:
            bad = test.directory / "wrong-batch-digest"
            bad.mkdir()
            first_job, *other_jobs = document["jobs"]
            wrong_digest = "0" * 64
            test.assertNotEqual(first_job["batch"]["sha256"], wrong_digest)
            bad_job = {**first_job, "batch": {**first_job["batch"], "sha256": wrong_digest}}
            bad_manifest = test.write("wrong-batch-manifest", {**document, "jobs": [bad_job, *other_jobs]})
            invoke(test, "wrong-batch-digest", bad_manifest, bad, reject=True)
            test.assertEqual(len(observed), calls, "Wrong batch digest reached the coach")
            test.assertFalse((bad / "result.json").exists())
    publications = []
    for published in (first, head):
        path = Path(published["index"]).parent
        publications.append({"indexSha256": published["sha256"],
                             "acceptanceSha256": published["acceptance"]["sha256"],
                             "attemptSha256": sha256(path / "attempt.json"),
                             "decisionSha256": sha256(path / "decision.json")})
    return first, head, {"coachCalls": calls, "manifestSha256": sha256(manifest),
                         "resultSha256": sha256(directory / "result.json"),
                         "jobs": jobs, "publications": publications}


def check_holdouts(test, label, index, signature, goals, reached):
    return {name: p09.solve(test, f"{label}-{name}", index, signature, request, int(name not in reached), oracle)
            for name, (request, oracle) in goals.items()}


def run(executable, output, openssl):
    test = signatures.RequirementPublicationSignatureTests()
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
    with tempfile.TemporaryDirectory(prefix="task-queue-signing-") as keys:
        test.private_a = Path(keys).resolve() / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("seed", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        manifest, lessons, goals = fixtures(test, base, signature)
        baseline = check_holdouts(test, "seed", base, signature, goals, {"prior"})
        _, _, uninterrupted = exercise_queue(test, manifest, lessons, interrupted=False)
        first, head, recovered = exercise_queue(test, manifest, lessons, interrupted=True)
        retained = check_holdouts(test, "first", Path(first["index"]), first["signature"], goals, {"prior", "magnitude"})
        final = check_holdouts(test, "final", Path(head["index"]), head["signature"], goals, set(goals))
        test.assertEqual(final["magnitude"]["responseSha256"], retained["magnitude"]["responseSha256"])
        test.assertEqual(final["prior"]["responseSha256"], baseline["prior"]["responseSha256"])
        test.assertEqual(retained["prior"]["responseSha256"], baseline["prior"]["responseSha256"])
        test.assertEqual(sha256(base), manifest["parentSha256"])
    test.assertEqual(sha256(executable), exe_digest)
    report = {"schemaVersion": 1, "exeSha256": exe_digest, "verifierSha256": sha256(Path(__file__)),
              "exportVerifierSha256": sha256(routing.EXPORT_VERIFIER),
              "uninterrupted": uninterrupted, "recovered": recovered,
              "holdouts": {"seed": baseline, "first": retained, "final": final}}
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task-learning queue verified: two signed rounds, independent holdouts, no-gap, locking, recovery, reentry and integrity")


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
