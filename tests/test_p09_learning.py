"""Frozen offline curriculum selection and retention experiment for P09."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time


def load_signatures():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "p09_signatures", Path(__file__).with_name("test_requirement_publication_signatures.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


signatures = load_signatures()
routing = signatures.routing
CREATION_INPUTS = ([-4, -1, 0, 2, 3], [-7, -3], [], [0, 1, 4])
ACCEPTANCE_INPUTS = ([0], [-11, 5, 5], [-1024, 1023])
HELD_OUT_INPUTS = ([7, 7, -3], [-13, 0, 6], [0, 0, 0, -2])
PREFIX = "Given a list of integers, "
SUFFIX = ". Return an integer."


def pool():
    lessons = (
        ("negative magnitudes", "negative magnitudes under review of {0}",
         lambda values: [-value for value in values if value < 0], [-3, 8, 11]),
        ("squared net", "squared net of {0}", lambda values: sum(values) ** 2, [-3, 13, 2]),
        ("magnitude total", "magnitude total of {0}", lambda values: sum(map(abs, values)), [-3, 9, 13]),
        ("nonnegative tally", "nonnegative tally of {0}", lambda values: sum(value >= 0 for value in values), [-3, 12, 14]),
    )
    return tuple((name, routing.methods.fixture_lesson(pattern, (1,), [([v], oracle(v)) for v in CREATION_INPUTS]), body)
                 for name, pattern, oracle, body in lessons)


def ordered_by_brief(lessons, briefs):
    selected = []
    decisions = []
    for name, text, slots, result_type in briefs:
        candidates = []
        for lesson_name, lesson, _ in lessons:
            template = lesson["pattern"]
            prefix, placeholder, suffix = template.partition("{0}")
            if (lesson_name not in selected and placeholder and not suffix and text.startswith(prefix)
                    and lesson["slots"] == slots and lesson["type"] == result_type):
                outcome, rules, _ = routing.methods.learn([lesson])
                candidates.append({"lesson": lesson_name, "status": outcome[0]["status"]})
        viable = [candidate["lesson"] for candidate in candidates if candidate["status"] == 0]
        assert len(viable) == 1, (name, candidates)
        selected.append(viable[0])
        decisions.append({"brief": name, "candidates": candidates, "selected": viable[0]})
    return selected, decisions


def select_native(test, label, parent, signature, lessons, request, *, status, baseline=1, reject=False):
    config = test.write(label + "-selection-config", {
        "schemaVersion": 1, "parentIndex": str(parent), "parentSha256": signatures.sha256(parent),
        "expressionSignature": {"trustedKeys": str(test.trust_a), "signature": signature}, "lessons": lessons,
    })
    request_path = test.write(label + "-selection-request", request)
    output = test.documents / f"{label}-selection.json"
    test.run_native(label + "-selection", "task-course-select", config, request_path, output=output,
                    inputs=(config, request_path, parent, test.trust_a), reject=reject)
    if reject:
        return None
    decision = routing.expression.load_json(output)
    test.assertEqual(decision["status"], status)
    test.assertEqual(decision["baselineStatus"], baseline)
    test.assertEqual(decision["parentSha256"], signatures.sha256(parent))
    if status == "selected":
        test.assertEqual(decision["lesson"], lessons[decision["lessonIndex"]])
        test.assertEqual(sum(trial.get("planStatus") == 0 for trial in decision["trials"]), 1)
    else:
        test.assertNotIn("lesson", decision)
    return decision


def check_native_selection(test, parent, signature, lessons):
    def select(label, request, **options):
        return select_native(test, label, parent, signature, lessons, request, **options)

    unknown = task("compute the median of values", lambda values: 0)
    decision = select("unknown-course", unknown, status="no-match")
    test.assertEqual(decision["baseline"]["clarification"]["kind"], "unresolved")
    test.assertEqual(len(decision["trials"]), len(lessons))
    select("already-bound", task("sum of values", sum), status="not-applicable", baseline=0)
    ambiguous = task("count of values as a; count of values as b; return the result", len)
    decision = select("ambiguous-goal", ambiguous, status="not-applicable", baseline=2)
    test.assertNotIn("trials", decision)
    select_native(test, "invalid-parent-proof", parent, "0" * len(signature), lessons, unknown, status=None, reject=True)

    overloaded = routing.methods.fixture_lesson("magnitude total of {0}", (1,), [
        ([values], [-value for value in values if value < 0]) for values in CREATION_INPUTS])
    untyped = task("magnitude total of values", lambda values: sum(map(abs, values)))
    untyped["text"] = untyped["text"].removesuffix(SUFFIX) + "."
    decision = select_native(test, "two-courses", parent, signature, [*lessons, overloaded], untyped, status="ambiguous")
    test.assertEqual(sum(trial.get("planStatus") == 0 for trial in decision["trials"]), 2)
    untyped["text"] += " Return an integer."
    decision = select_native(test, "typed-course", parent, signature, [*lessons, overloaded], untyped, status="selected")
    untyped["acceptance"][0]["value"]["scalar"] += 1
    test.assertEqual(select_native(test, "different-acceptance", parent, signature, [*lessons, overloaded],
                                 untyped, status="selected"), decision)


def task(text, formula, cases=ACCEPTANCE_INPUTS):
    return {
        "schemaVersion": 4,
        "goalLanguage": "intent-v2",
        "text": PREFIX + text + SUFFIX,
        "input": {"values": [2, -3, 9]},
        "acceptance": [{"values": values, "value": {"type": 0, "scalar": formula(values)}} for values in cases],
    }


def solve(test, label, index, signature, request, status, oracle=None):
    request_path = test.write(label + "-request", request)
    started = time.perf_counter_ns()
    reply = test.task_solve(label, index, request_path, (test.trust_a, signature),
                           list_checkpoint=test.list_checkpoint)
    elapsed = (time.perf_counter_ns() - started) // 1000
    result = reply["result"]
    test.assertEqual(result["status"], status, (label, result))
    if status == 0:
        test.assertEqual(result["value"], {"type": 0, "scalar": oracle(request["input"]["values"])})
        test.assert_export(label, result["source"], [(values, oracle(values)) for values in HELD_OUT_INPUTS])
    else:
        test.assertEqual(result["source"], "")
        test.assertEqual(result["clarification"]["kind"], {1: "unresolved", 2: "ambiguous"}[status])
    return {"status": status, "elapsedMicroseconds": elapsed,
            "responseSha256": signatures.sha256(test.documents / f"{label}-routed.json")}


def measure_frozen_wording(test, index, signature):
    difference = lambda values: sum(values) - len(values)
    cases = (
        ("sum-control", "what is the sum of values", sum, 0),
        ("sum-heldout", "compute the total of the supplied values", sum, 1),
        ("composition-control", "compute count of values as tally; compute sum of values as total; "
         "return subtract result tally from result total", difference, 0),
        ("composition-heldout", "count the supplied values as tally, total them as total, and subtract tally from total", difference, 1),
        ("ambiguous", "compute count of values as a; compute count of values as b; return the result", len, 2),
        ("unknown-primitive", "compute the median of values", lambda values: 0, 1),
    )
    # Preserve the v1 inputs for the two composition requests and the original rejection controls.
    rows = {}
    for name, text, oracle, status in cases:
        samples = ([1, 1, -2],) if name.startswith("composition-") else ([], [-9, 1, 1])
        if name in ("ambiguous", "unknown-primitive"):
            samples = ([],)
        request = task(text, oracle, samples)
        if name == "ambiguous":
            request["input"]["values"] = [2, -3]
        rows[name] = solve(test, name, index, signature, request, status, oracle)
    return rows


def measure_course(test, base, signature, lessons, native_selection=False):
    briefs = (("need-scalar-magnitude", "magnitude total of an integer list", [1], 0),
              ("need-scalar-tally", "nonnegative tally of an integer list", [1], 0))
    started = time.perf_counter_ns()
    if native_selection:
        adaptive = [None] * len(briefs)
        decisions = []
    else:
        adaptive, decisions = ordered_by_brief(lessons, briefs)
    selection_us = (time.perf_counter_ns() - started) // 1000
    fixed = [row[0] for row in lessons[:len(briefs)]]
    lesson_by_name = {name: (lesson, body) for name, lesson, body in lessons}
    goals = {
        "prior": ("compute sum of values as total; return negate result total", lambda values: -sum(values)),
        "magnitude": ("return subtract count of values from magnitude total of values",
                      lambda values: sum(map(abs, values)) - len(values)),
        "tally": ("return add sum of values and nonnegative tally of values",
                  lambda values: sum(values) + sum(value >= 0 for value in values)),
    }
    requests = {name: task(text, oracle) for name, (text, oracle) in goals.items()}
    baseline = {name: solve(test, f"baseline-{name}", base, signature, request, int(name != "prior"), goals[name][1])
                for name, request in requests.items()}
    report = {"decisionMicroseconds": selection_us if not native_selection else 0,
              "decisions": decisions, "noLearning": baseline}
    pool_rows = [row[1] for row in lessons]
    if native_selection:
        check_native_selection(test, base, signature, pool_rows)
    for arm, order in (("adaptive", adaptive), ("fixed", fixed)):
        prior = test.write(arm + "-empty", {"schemaVersion": 1, "cases": []})
        parent, parent_sig, prior_sig = base, signature, None
        ledger = []
        rounds = []
        learned = set()
        for number, name in enumerate(order, 1):
            label = f"{arm}-{number}"
            if arm == "adaptive" and native_selection:
                target = ("magnitude", "tally")[number - 1]
                started = time.perf_counter_ns()
                decision = select_native(test, label, parent, parent_sig, pool_rows, requests[target], status="selected")
                elapsed = (time.perf_counter_ns() - started) // 1000
                report["decisionMicroseconds"] += elapsed
                name = lessons[decision["lessonIndex"]][0]
                decisions.append({"goal": target, "selected": name, "elapsedMicroseconds": elapsed,
                                  "baseline": decision["baseline"], "trials": decision["trials"]})
                lesson = decision["lesson"]
                body = lesson_by_name[name][1]
            else:
                lesson, body = lesson_by_name[name]
            learned.add(name)
            phrase = lesson["pattern"].replace("{0}", "values")
            ledger.append({"text": f"return {phrase}", "status": 0, "body": body})
            acceptance = test.write(label + "-acceptance", {"schemaVersion": 1, "cases": ledger})
            plan = test.extension_plan(parent, parent_sig, prior, acceptance, [lesson], prior_sig)
            started = time.perf_counter_ns()
            parent, parent_sig, prior_sig = test.extend(label, {**plan, "incremental": True})
            publication_us = (time.perf_counter_ns() - started) // 1000
            prior = acceptance
            reached = {"magnitude": "magnitude total" in learned, "tally": "nonnegative tally" in learned}
            results = {goal: solve(test, f"{label}-{goal}", parent, parent_sig, request,
                                   int(goal != "prior" and not reached[goal]), goals[goal][1])
                       for goal, request in requests.items()}
            test.assertEqual(results["prior"]["responseSha256"], baseline["prior"]["responseSha256"])
            if number > 1 and rounds[-1]["results"]["magnitude"]["status"] == 0:
                test.assertEqual(results["magnitude"]["responseSha256"],
                                 rounds[-1]["results"]["magnitude"]["responseSha256"])
            rounds.append({"lesson": name, "indexBytes": parent.stat().st_size, "indexSha256": signatures.sha256(parent),
                           "publicationMicroseconds": publication_us, "results": results})
        report[arm] = rounds
    return report


def run(executable, output, openssl, native_selection):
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
    lessons = pool()
    course = {tuple(values) for values in CREATION_INPUTS}
    acceptance = {tuple(values) for values in ACCEPTANCE_INPUTS}
    holdout = {tuple(values) for values in HELD_OUT_INPUTS}
    test.assertTrue(course.isdisjoint(acceptance | holdout | {(2, -3, 9)}))
    test.assertTrue(acceptance.isdisjoint(holdout | {(2, -3, 9)}))
    test.assertNotIn((2, -3, 9), holdout)
    fixture = test.write("curriculum", {"lessons": [row[1] for row in lessons], "rounds": 2,
                                        "nativeAcceptance": ACCEPTANCE_INPUTS, "executionHoldout": HELD_OUT_INPUTS})
    with tempfile.TemporaryDirectory(prefix="p09-signing-") as keys:
        test.private_a = Path(keys) / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("base", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        report = {"schemaVersion": 1, "exeSha256": before, "fixtureSha256": signatures.sha256(fixture),
                  "verifierSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  "indexSha256": signatures.sha256(base), "indexBytes": base.stat().st_size,
                  "selection": "native-planner" if native_selection else "provided-brief",
                  "wording": measure_frozen_wording(test, base, signature),
                  **measure_course(test, base, signature, lessons, native_selection)}
    test.assertEqual(signatures.sha256(executable), before)
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("P09 verified: 6 wording controls, 3 policy arms, 2 publication rounds per learning arm")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--native-selection", action="store_true", help="select courses from the unresolved goal with Zan")
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    output = args.output.resolve()
    root = (routing.ROOT / "build/runs").resolve()
    if not output.is_relative_to(root) or output.parent.parent != root or output.exists():
        parser.error("choose a fresh variant directory under build/runs/<name>/")
    openssl = shutil.which("openssl")
    if not openssl:
        parser.error("OpenSSL was not found on PATH")
    run(args.exe.resolve(strict=True), output, Path(openssl).resolve(), args.native_selection)


if __name__ == "__main__":
    main()
