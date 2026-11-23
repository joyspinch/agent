"""Independent frozen verification of one native task-learning round."""

import argparse
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time


def load_p09():
    spec = importlib.util.spec_from_file_location("p09_learning", Path(__file__).with_name("test_p09_learning.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


p09 = load_p09()
routing = p09.routing
signatures = p09.signatures


def native(test, label, *args, exit_code=0):
    started = time.perf_counter_ns()
    child = subprocess.run([str(test.exe), *map(str, args)], cwd=routing.ROOT, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=120, check=False)
    diagnostics = child.stdout + child.stderr
    (test.directory / f"{label}.log").write_text(diagnostics, encoding="utf-8")
    test.assertEqual(child.returncode, exit_code, diagnostics)
    test.assertNotIn("memory leak detected", diagnostics.casefold())
    return (time.perf_counter_ns() - started) // 1000


def lesson_response(lesson):
    content = json.dumps({"schemaVersion": 2, "lessons": [lesson]})
    return json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode()


def learn(test, label, config, batch, expected, *, reply=None, phase=None, expected_pattern="magnitude total of {0}"):
    observed = []
    status, body = reply if reply is not None else (500, b"")

    class Coach(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request = self.rfile.read(int(self.headers["Content-Length"]))
            observed.append((self.path, "Authorization" in self.headers, request))
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/second-request")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Coach) as coach:
        config = copy.deepcopy(config)
        config["coach"]["port"] = coach.server_port
        config_file = test.write(f"{label}-config", config)
        batch_file = test.write(f"{label}-batch", {"schemaVersion": 1, "requests": batch})
        directory = test.directory / label
        directory.mkdir()
        thread = Thread(target=coach.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            elapsed = native(test, label, "task-learn", config_file, batch_file, directory,
                             *routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a)
        finally:
            coach.shutdown()
            thread.join()
    decision = routing.expression.load_json(directory / "decision.json")
    test.assertEqual(decision["status"], expected, decision)
    if phase is not None:
        test.assertEqual(decision["phase"], phase, decision)
    test.assertEqual(decision["parentSha256"], config["parentSha256"])
    receipt = routing.expression.load_json(directory / "attempt.json")
    for key, path in (("configSha256", config_file), ("batchSha256", batch_file)):
        test.assertEqual(receipt[key], signatures.sha256(path))
    test.assertEqual(len(observed), int(reply is not None), observed)
    test.assertEqual((directory / "index.rgi").exists(), expected == "published")
    test.assertFalse((directory / "response.json").exists())
    if expected != "published":
        test.assertEqual(list(directory.glob("*.rgi")), [])
    if observed:
        received_path, authenticated, payload = observed[0]
        test.assertEqual(received_path, "/v1/chat/completions")
        test.assertFalse(authenticated)
        test.assertEqual(payload, (directory / "request.json").read_bytes())
        message = json.loads(payload)["messages"][1]["content"]
        test.assertIn(expected_pattern, message)
        scrubbed_message = message.replace("slots:[0]", "").replace("slots:[1]", "").replace("slots:[0,0]", "")
        for request in [*batch, *(task for topic in config["topics"] for task in topic["holdout"])]:
            test.assertNotIn(request["text"], message)
            for row in request["acceptance"]:
                test.assertNotIn(json.dumps(row["values"], separators=(",", ":")), scrubbed_message)
        for private in ("nonnegative tally", "parentSha256", "ledger", "intentionsecret", str(test.private_a)):
            test.assertNotIn(private, message)
    return directory, {**decision, "coachCalls": len(observed), "elapsedMicroseconds": elapsed}


def snapshot_cycle(test, base, base_signature, child, child_signature, request):
    root = test.snapshots / "active-versions"
    root.mkdir()
    active = root / "active.json"
    for version, index, signature in (("base", base, base_signature), ("learned", child, child_signature)):
        modules = test.write(f"snapshot-{version}-modules", {
            "schemaVersion": 1, "listCheckpoint": str(test.list_checkpoint), "expressionCheckpoint": str(index),
            "expressionSignature": {"trustedKeys": str(test.trust_a), "signature": signature},
        })
        native(test, f"publish-{version}", "task-snapshot-publish", root, version, modules)
        test.assertFalse(active.exists())
    request_file = test.write("snapshot-holdout-request", request)
    checks = []
    pointers = []
    for label, version, status in (("before", "base", 1), ("learned", "learned", 0), ("rollback", "base", 1)):
        native(test, f"activate-{label}", "task-snapshot-activate", root, version)
        pointers.append(active.read_bytes())
        result = test.documents / f"snapshot-{label}-result.json"
        native(test, f"solve-{label}", "task-solve", active, request_file, result)
        test.assertEqual(routing.expression.load_json(result)["result"]["status"], status)
        checks.append({"version": version, "status": status, "responseSha256": signatures.sha256(result)})
    test.assertEqual(pointers[0], pointers[-1])
    test.assertEqual(checks[0]["responseSha256"], checks[-1]["responseSha256"])
    return checks


def experiment(test, base, signature):
    _, magnitude, body = p09.pool()[2]
    _, tally, tally_body = p09.pool()[3]
    total = lambda values: sum(map(abs, values))
    nonnegative = lambda values: sum(value >= 0 for value in values)
    combine = lambda values: total(values) - len(values)
    count = lambda values: nonnegative(values) + sum(values)
    first = p09.task("compute magnitude total of values", total)
    second = p09.task("compute magnitude total of values as intentionsecret; return negate result intentionsecret",
                      lambda values: -total(values))
    duplicate = copy.deepcopy(first)
    duplicate["input"]["values"] = [-27]
    old = p09.task("compute sum of values as total; return negate result total", lambda values: -sum(values))
    other = p09.task("compute nonnegative tally of values", nonnegative)
    ambiguous = p09.task("count of values as a; count of values as b; return the result", len)
    unrelated = p09.task("compute the median of values", lambda values: 0)
    holdout_inputs = ([-19, 9, 2], [-6, -6, 4, 4], [11, 11, -4, 0])
    holdout = p09.task("return subtract count of values from magnitude total of values", combine, holdout_inputs)
    holdout["input"]["values"] = [21, -10, 0]
    sequence_inputs = ([31, -8], [-41, 13, 0], [-12, 1, 6, 0])
    sequence = p09.task("count of values as items, then compute magnitude total of values as magnitude, "
                        "then subtract result items from result magnitude", combine, sequence_inputs)
    sequence["input"]["values"] = [-16, 32, -7]
    disjoint = (p09.CREATION_INPUTS, p09.ACCEPTANCE_INPUTS, holdout_inputs, sequence_inputs, p09.HELD_OUT_INPUTS,
                (holdout["input"]["values"], first["input"]["values"], sequence["input"]["values"]))
    sets = [set(map(tuple, values)) for values in disjoint]
    for i, subset in enumerate(sets):
        test.assertTrue(all(subset.isdisjoint(previous) for previous in sets[:i]))
    prior = test.write("prior-acceptance", {"schemaVersion": 1, "cases": []})

    def reference(path):
        return {"path": str(path), "sha256": signatures.sha256(path)}

    def topic(lesson, postfix, goal):
        pattern = lesson["pattern"]
        ledger = test.write(pattern.split()[0] + "-ledger", {"schemaVersion": 1, "cases": [
            {"text": "return " + pattern.replace("{0}", "values"), "status": 0, "body": postfix}]})
        return {"pattern": pattern, "type": 0, "acceptance": reference(ledger), "holdout": [goal]}

    config = {
        "schemaVersion": 1, "parentSha256": signatures.sha256(base), "priorAcceptance": reference(prior),
        "modules": {"schemaVersion": 1, "listCheckpoint": str(test.list_checkpoint), "expressionCheckpoint": str(base),
                    "expressionSignature": {"trustedKeys": str(test.trust_a), "signature": signature}},
        "coach": {"schemaVersion": 1, "host": "127.0.0.1", "port": 1, "path": "/v1/chat/completions",
                  "model": "loopback-fixture", "timeoutMs": 4000, "apiKeyEnvironment": "", "curriculumPath": ""},
        "transport": "loopback-http", "topics": [topic(tally, tally_body, p09.task(
            "return add sum of values and nonnegative tally of values", count)), topic(magnitude, body, holdout)],
    }
    config["topics"][1]["holdout"].append(sequence)
    equivalent = copy.deepcopy(second)
    equivalent["text"] = second["text"].replace("; return", ", then return")
    explicit = copy.deepcopy(second)
    explicit["text"] = second["text"].replace("; return", "; then return")
    discovery = [old, first, duplicate, other, ambiguous, unrelated, second]
    baseline = p09.solve(test, "holdout-baseline", base, signature, holdout, 1)
    sequence_baseline = p09.solve(test, "sequence-before", base, signature, sequence, 1)
    prior_result = p09.solve(test, "old-baseline", base, signature, old, 0, lambda values: -sum(values))
    runs = {}
    _, runs["duplicateOnly"] = learn(test, "duplicate-only", config, [old, first, duplicate], "no-gap")
    test.assertEqual(runs["duplicateOnly"]["topicVotes"], [0, 1])
    _, runs["sequenceDuplicate"] = learn(test, "sequence-duplicate", config, [explicit, equivalent], "no-gap")
    test.assertEqual(runs["sequenceDuplicate"]["topicVotes"], [0, 1])
    test.assertEqual([(row["status"], row["stage"], row["topicIndex"], row["counted"])
                      for row in runs["sequenceDuplicate"]["baseline"]], [(1, 0, 1, True), (1, 0, 1, False)])
    tied = p09.task("compute nonnegative tally of values as tally; return negate result tally",
                    lambda values: -nonnegative(values))
    _, runs["tiedTopics"] = learn(test, "tied-topics", config, [*discovery, tied], "ambiguous-topic")
    test.assertEqual(runs["tiedTopics"]["topicVotes"], [2, 2])
    _, runs["redirect"] = learn(test, "redirect", config, discovery, "rejected", reply=(307, b""), phase="coach")
    _, runs["oversize"] = learn(test, "oversize", config, discovery, "rejected", reply=(200, b" " * 20000), phase="coach")
    _, runs["wrongCourse"] = learn(test, "wrong-course", config, discovery, "rejected",
                                   reply=(200, lesson_response(tally)), phase="course")
    wrong_method = {**tally, "pattern": magnitude["pattern"]}
    _, runs["wrongMethod"] = learn(test, "wrong-method", config, discovery, "rejected",
                                    reply=(200, lesson_response(wrong_method)), phase="publication")
    wrong_holdout = copy.deepcopy(config)
    wrong_holdout["topics"][1]["holdout"][0]["acceptance"][0]["value"]["scalar"] += 1
    correct_reply = (200, lesson_response(magnitude))
    _, runs["wrongHoldout"] = learn(test, "wrong-holdout", wrong_holdout, discovery, "rejected",
                                    reply=correct_reply, phase="verification")
    directory, runs["published"] = learn(test, "learned", config, discovery, "published", reply=correct_reply)
    receipt = runs["published"]
    test.assertEqual(receipt["support"], 2)
    test.assertEqual(receipt["topicVotes"], [1, 2])
    test.assertEqual([row["status"] for row in receipt["baseline"]], [0, 1, 1, 1, 2, 1, 1])
    index = directory / "index.rgi"
    test.assertEqual(receipt["indexSha256"], signatures.sha256(index))
    test.assertEqual(signatures.sha256(base), config["parentSha256"])
    index_signature = receipt["indexSignature"]
    holdout_result = p09.solve(test, "holdout-after", index, index_signature, holdout, 0, combine)
    sequence_result = p09.solve(test, "sequence-after", index, index_signature, sequence, 0, combine)
    retained = p09.solve(test, "old-after", index, index_signature, old, 0, lambda values: -sum(values))
    test.assertEqual(retained["responseSha256"], prior_result["responseSha256"])

    # Verify autonomous residual-span and type abduction when pattern and type are omitted from topics.
    def untyped(goal):
         independent = copy.deepcopy(goal)
         independent["text"] = independent["text"].removesuffix(p09.SUFFIX) + "."
         return independent

    positive_total = lambda values: sum(abs(value) for value in values if value > 0)
    compound_inner = untyped(p09.task(
        "compute magnitude total of positive items of values as score; return negate result score",
        lambda values: -positive_total(values)))
    conditional_gap = untyped(p09.task(
        "if subtract count of values from magnitude total of values is positive, "
        "then return sum of positive items of values, otherwise return count of values",
        lambda values: sum(value for value in values if value > 0) if total(values) - len(values) > 0 else len(values)))
    unconstrained_holdout = untyped(p09.task("return magnitude total of values", total, holdout_inputs))
    unconstrained_holdout["input"]["values"] = [21, -10, 0]
    ambiguous_autonomous = copy.deepcopy(config)
    for entry in ambiguous_autonomous["topics"]:
        entry.pop("pattern")
        entry.pop("type")
    ambiguous_autonomous["topics"][1]["holdout"] = [unconstrained_holdout]
    _, runs["autonomousAmbiguousType"] = learn(
        test, "autonomous-ambiguous-type", ambiguous_autonomous, [old, untyped(first), compound_inner], "no-gap")
    test.assertEqual(runs["autonomousAmbiguousType"]["topicVotes"], [0, 2])
    _, runs["autonomousConstrained"] = learn(
        test, "autonomous-learned", ambiguous_autonomous,
        [old, compound_inner, conditional_gap, other, unrelated], "published", reply=correct_reply)
    test.assertEqual(runs["autonomousConstrained"]["topic"], magnitude["pattern"])
    test.assertEqual(runs["autonomousConstrained"]["support"], 2)
    test.assertEqual(runs["autonomousConstrained"]["topicVotes"], [1, 2])

    positive_count = lambda values: sum(value > 0 for value in values)
    cross_trailing = untyped(p09.task(
        "compute positive items of values. Then compute magnitude total", positive_total))
    cross_interior = untyped(p09.task(
        "compute positive items of values as picked. Then subtract magnitude total from count of result picked",
        lambda values: positive_count(values) - positive_total(values)))
    cross_after_ref = untyped(p09.task(
        "compute positive items of values as picked. Then subtract count of result picked from magnitude total",
        lambda values: positive_total(values) - positive_count(values)))
    cross_holdout = untyped(p09.task(
        "compute positive items of values; if count of values is positive, then compute magnitude total, otherwise return count of values",
        lambda values: positive_total(values) if len(values) > 0 else len(values), holdout_inputs))
    cross_holdout["input"]["values"] = [21, -10, 0]
    cross_autonomous = copy.deepcopy(ambiguous_autonomous)
    cross_autonomous["topics"][1]["holdout"] = [cross_holdout]
    _, runs["autonomousCrossClause"] = learn(
        test, "autonomous-cross-clause", cross_autonomous,
        [old, cross_trailing, cross_interior, cross_after_ref], "published", reply=correct_reply)
    test.assertEqual(runs["autonomousCrossClause"]["topic"], magnitude["pattern"])
    test.assertEqual(runs["autonomousCrossClause"]["support"], 3)
    test.assertEqual(runs["autonomousCrossClause"]["topicVotes"], [0, 3])

    def autonomous_topic(name, text, postfix, holdout_goals):
        ledger = test.write(name + "-ledger", {"schemaVersion": 1, "cases": [{"text": text, "status": 0, "body": postfix}]})
        return {"acceptance": reference(ledger), "holdout": holdout_goals}

    def autonomous_config(topics):
        cfg = copy.deepcopy(ambiguous_autonomous)
        cfg["topics"] = topics
        return cfg

    # Verify autonomous scalar-slot ([0] -> 0) prefix, cross-clause omission, suffix slot, and ambiguity rejection.
    fourth_lesson = routing.methods.fixture_lesson("fourth power of {0}", (0,), [([-3], 81), ([-1], 1), ([0], 0), ([2], 16)])
    fourth_g1 = untyped(p09.task("compute fourth power of count of values", lambda values: len(values) ** 4))
    fourth_g2 = untyped(p09.task("compute sum of values as total. Then compute fourth power of result total", lambda values: sum(values) ** 4))
    fourth_g3 = untyped(p09.task("compute count of values. Then compute fourth power", lambda values: len(values) ** 4))
    fourth_holdout = untyped(p09.task(
        "if count of values is positive, then compute fourth power of count of values, otherwise return count of values",
        lambda values: len(values) ** 4 if len(values) > 0 else len(values), holdout_inputs))
    fourth_holdout["input"]["values"] = [21, -10, 0]
    fourth_cfg = autonomous_config([
        ambiguous_autonomous["topics"][0],
        autonomous_topic("fourth-power", "return fourth power of count of values", [-3, 14, 2, 2], [fourth_holdout]),
    ])
    scalar_dir, runs["autonomousScalarPrefix"] = learn(
        test, "autonomous-scalar-prefix", fourth_cfg,
        [old, fourth_g1, fourth_g2, fourth_g3], "published",
        reply=(200, lesson_response(fourth_lesson)), expected_pattern=fourth_lesson["pattern"])
    test.assertEqual(runs["autonomousScalarPrefix"]["topic"], fourth_lesson["pattern"])
    test.assertEqual(runs["autonomousScalarPrefix"]["support"], 3)
    test.assertEqual(runs["autonomousScalarPrefix"]["topicVotes"], [0, 3])
    p09.solve(test, "autonomous-scalar-prefix-holdout", scalar_dir / "index.rgi", runs["autonomousScalarPrefix"]["indexSignature"],
              fourth_holdout, 0, lambda values: len(values) ** 4 if len(values) > 0 else len(values))

    cubed_lesson = routing.methods.fixture_lesson("{0} cubed", (0,), [([-3], -27), ([-1], -1), ([0], 0), ([2], 8)])
    cubed_g1 = untyped(p09.task("compute count of values cubed", lambda values: len(values) ** 3))
    cubed_g2 = untyped(p09.task("compute sum of values as total; return result total cubed",
                                lambda values: sum(values) ** 3))
    cubed_holdout = untyped(p09.task("return count of values cubed", lambda values: len(values) ** 3, holdout_inputs))
    cubed_holdout["input"]["values"] = [21, -10, 0]
    cubed_cfg = autonomous_config([
        ambiguous_autonomous["topics"][0],
        autonomous_topic("cubed-suffix", "return count of values cubed", [-3, 14, -3, 14, 2, 5], [cubed_holdout]),
    ])
    cubed_dir, runs["autonomousScalarSuffix"] = learn(
        test, "autonomous-scalar-suffix", cubed_cfg,
        [old, cubed_g1, cubed_g2], "published",
        reply=(200, lesson_response(cubed_lesson)), expected_pattern=cubed_lesson["pattern"])
    test.assertEqual(runs["autonomousScalarSuffix"]["topic"], cubed_lesson["pattern"])
    test.assertEqual(runs["autonomousScalarSuffix"]["support"], 2)
    test.assertEqual(runs["autonomousScalarSuffix"]["topicVotes"], [0, 2])
    p09.solve(test, "autonomous-scalar-suffix-holdout", cubed_dir / "index.rgi", runs["autonomousScalarSuffix"]["indexSignature"],
              cubed_holdout, 0, lambda values: len(values) ** 3)

    # Verify autonomous two-slot binary ([0, 0] -> 0) infix abduction, induction, publication, and holdout execution.
    bin_lesson = routing.methods.fixture_lesson("{0} squared less {1}", (0, 0), [((-3, 2), 7), ((0, -4), 4), ((2, 5), -1), ((-1, -1), 2)])
    bin_g1 = untyped(p09.task("compute count of values squared less sum of values", lambda values: len(values) ** 2 - sum(values)))
    bin_g2 = untyped(p09.task("compute count of values as a; compute sum of values as b; return result a squared less result b",
                              lambda values: len(values) ** 2 - sum(values)))
    bin_holdout = untyped(p09.task("return sum of values squared less count of values",
                                   lambda values: sum(values) ** 2 - len(values), holdout_inputs))
    bin_holdout["input"]["values"] = [21, -10, 0]
    bin_cfg = autonomous_config([
        ambiguous_autonomous["topics"][0],
        autonomous_topic("squared-less", "return count of values squared less sum of values", [-3, 14, 2, -3, 13, 4], [bin_holdout]),
    ])
    bin_dir, runs["autonomousBinaryInfix"] = learn(
        test, "autonomous-binary-infix", bin_cfg,
        [old, bin_g1, bin_g2], "published",
        reply=(200, lesson_response(bin_lesson)), expected_pattern=bin_lesson["pattern"])
    test.assertEqual(runs["autonomousBinaryInfix"]["topic"], bin_lesson["pattern"])
    test.assertEqual(runs["autonomousBinaryInfix"]["support"], 2)
    test.assertEqual(runs["autonomousBinaryInfix"]["topicVotes"], [0, 2])
    p09.solve(test, "autonomous-binary-infix-holdout", bin_dir / "index.rgi", runs["autonomousBinaryInfix"]["indexSignature"],
              bin_holdout, 0, lambda values: sum(values) ** 2 - len(values))

    # Verify multi-mode ambiguity across list/scalar modes is rejected without invoking the coach.
    amb_g1 = untyped(p09.task("compute positive items of values as picked; return result picked lifted", lambda values: 0))
    amb_g2 = untyped(p09.task("compute nonnegative items of values as kept; return result kept lifted", lambda values: 0))
    amb_holdout = untyped(p09.task("compute positive items of values as items; return result items lifted", lambda values: 0, holdout_inputs))
    amb_holdout["input"]["values"] = [21, -10, 0]
    amb_cfg = autonomous_config([
        ambiguous_autonomous["topics"][0],
        autonomous_topic("multi-mode-ambiguous", "return count of values", [-3, 14], [amb_holdout]),
    ])
    _, runs["autonomousMultiModeAmbiguous"] = learn(
        test, "autonomous-multi-mode-ambiguous", amb_cfg, [old, amb_g1, amb_g2], "no-gap")
    test.assertEqual(runs["autonomousMultiModeAmbiguous"]["topicVotes"], [0, 2])
    test.assertEqual(runs["autonomousMultiModeAmbiguous"]["coachCalls"], 0)

    return {"runs": runs, "parentIndexBytes": base.stat().st_size, "learnedIndexBytes": index.stat().st_size,
            "holdoutBaseline": baseline, "holdoutAfter": holdout_result, "oldBefore": prior_result, "oldAfter": retained,
            "sequenceHoldoutBaseline": sequence_baseline, "sequenceHoldoutAfter": sequence_result,
            "rollback": snapshot_cycle(test, base, signature, index, index_signature, holdout)}


def run(executable, output, openssl):
    test = signatures.RequirementPublicationSignatureTests()
    test.exe = executable
    test.directory = output
    test.documents = output / "documents"
    test.snapshots = output / "snapshots"
    test.documents.mkdir(parents=True)
    test.snapshots.mkdir()
    test.list_checkpoint = routing.LIST_CHECKPOINT.resolve()
    type(test).directory = output
    type(test).openssl = openssl
    before = signatures.sha256(executable)
    with tempfile.TemporaryDirectory(prefix="task-learning-signing-") as keys:
        test.private_a = Path(keys) / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("base", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        report = {"schemaVersion": 1, "exeSha256": before, "verifierSha256": signatures.sha256(Path(__file__)),
                  **experiment(test, base, stdout.splitlines()[-1].split()[-1])}
    test.assertEqual(signatures.sha256(executable), before)
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task learning verified: no-gap and tie, bounded coach, course and holdout rejection, signed transfer, retention and rollback")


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
    run(args.exe.resolve(strict=True), output, Path(openssl).resolve())


if __name__ == "__main__":
    main()
