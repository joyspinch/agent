"""Independent method-learning oracle. Run Python -I -B with --self-test or --artifacts --config --exe."""

import argparse
import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from functools import lru_cache, partial
from itertools import product
from pathlib import Path

sys.dont_write_bytecode = True
# Resolve the known sibling explicitly because isolated Python does not extend sys.path.
_spec = importlib.util.spec_from_file_location(
    "requirement_induction_oracle", Path(__file__).with_name("test_requirement_induction.py"))
induction = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(induction)
legacy = induction.legacy
require, fields, integer = legacy.require, legacy.fields, legacy.integer

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = CONFIG = EXE = None
RULE_FIELDS = {"pattern", "type", "slots", "body"}
REPORT_FIELDS = {"schemaVersion", "experiment", "checkpointScope", "trainingResumeSupported", "induction",
                 "baseRuleCount", "ruleCount", "demonstrationCount", "exactOverlap", "baseline", "memorization",
                 "learned", "regressionBase", "regressionLearned"}
OUTCOME_NAMES = ("accepted", "unknown", "ambiguous", "simpleOnly")
COMMUTATIVE = {3, 5, 6, 7}
ARCHITECTURE = "typed-compositional-grammar-v2"


def read_config(document):
    fields(document, {"schemaVersion", "baseCheckpoint", "lessons"}, "method config")
    legacy.schema(document, "method config")
    base = document["baseCheckpoint"]
    require(type(base) is str and bool(base), "baseCheckpoint must be a nonempty path")
    lessons = document["lessons"]
    require(type(lessons) is list and 1 <= len(lessons) <= 16, "method course requires one to sixteen lessons")
    seen = set()
    for lesson in lessons:
        induction.validate_lesson(lesson, course=True)
        require(bool(lesson["slots"]), "method lesson requires at least one slot")
        signature = induction.lesson_key(lesson)
        require(signature not in seen, "duplicate method lesson")
        seen.add(signature)
    return (ROOT / base).resolve(), lessons


@lru_cache(maxsize=None)
def typed_bodies(slots, output, operations):
    """Build every ordered, exact-size typed subtree before search canonicalization."""
    if operations == 0:
        return tuple((-index - 1,) for index, kind in enumerate(slots) if kind == output)
    bodies = []
    for action in range(15):
        kinds, result = legacy.action_types(action)
        if result != output:
            continue
        for sizes in product(range(operations), repeat=len(kinds)):
            if sum(sizes) != operations - 1:
                continue
            subtrees = [typed_bodies(slots, kind, size) for kind, size in zip(kinds, sizes)]
            for children in product(*subtrees):
                bodies.append(sum(children, ()) + (action,))
    return tuple(bodies)


def operation_count(body):
    return sum(token >= 0 for token in body)


def fold_body(body, operands, apply):
    """Evaluate a validated postfix body on primitive values, or substitute typed expression trees."""
    stack = []
    for token in body:
        if token < 0:
            stack.append(operands[-token - 1])
        else:
            kinds, _ = legacy.action_types(token)
            arity = len(kinds)
            children = stack[-arity:]
            del stack[-arity:]
            stack.append(apply(token, *children))
    return stack[0]


def canonical_search_body(body, slot_count):
    """Choose a representative for a search tree while retaining its operation budget."""
    def canonical_action(action, *children):
        if action == 5 and children[0][0] == 0 and children[0] == children[1]:
            return 1, -2, (children[0],)
        if action in COMMUTATIVE:
            children = sorted(children)
        return 1 + sum(child[0] for child in children), -action, tuple(children)

    def postfix(node):
        _, inverse_action, children = node
        return sum((postfix(child) for child in children), ()) + (-inverse_action,)

    slots = tuple((0, index + 1, ()) for index in range(slot_count))
    return postfix(fold_body(body, slots, canonical_action))


@lru_cache(maxsize=None)
def candidate_bodies(slots, output, operations):
    return tuple(sorted({canonical_search_body(body, len(slots))
                         for body in typed_bodies(slots, output, operations)
                         if all(-index - 1 in body for index in range(len(slots)))}))


def read_body(body, slots, output, minimum_operations):
    require(type(body) is list and 1 <= len(body) <= 7, "invalid method body length")
    body = tuple(integer(token, "body token", -len(slots), 14) for token in body)
    maximum_operations = 3 if slots == (0, 0) and output == 0 else 2
    require(minimum_operations <= operation_count(body) <= maximum_operations, "invalid method body operation count")
    stack, used = [], set()
    for token in body:
        if token < 0:
            index = -token - 1
            used.add(index)
            stack.append(slots[index])
        else:
            kinds, result = legacy.action_types(token)
            arity = len(kinds)
            require(tuple(stack[-arity:]) == kinds, "body underflow or operand type mismatch")
            del stack[-arity:]
            stack.append(result)
    require(stack == [output] and len(used) == len(slots), "body output or slot coverage mismatch")
    return body


def infer(lesson, *, three_operations=False):
    induction.validate_lesson(lesson, course=True)
    slots, output = tuple(map(int, lesson["slots"])), int(lesson["type"])
    require(bool(slots), "method lesson requires at least one slot")
    examples = [([legacy.read_value(value) for value in example["inputs"]], legacy.read_value(example["expected"]))
                for example in lesson["examples"]]
    maximum_operations = 3 if three_operations and slots == (0, 0) and output == 0 else 2
    candidates = [body for operations in range(maximum_operations + 1)
                  for body in candidate_bodies(slots, output, operations)]
    survivors = []
    for body in candidates:
        try:
            matches = all(fold_body(body, operands, legacy.apply_action) == expected for operands, expected in examples)
        except ValueError:
            # Types and inputs are already validated. An out-of-range intermediate or result excludes this tree.
            matches = False
        if matches:
            survivors.append(body)
    if not survivors:
        status = 1
    elif len(survivors) > 1:
        status = 2
    else:
        status = 0 if operation_count(survivors[0]) >= 2 else 3
    return {"pattern": lesson["pattern"], "type": output, "slots": list(slots), "status": status,
            "testedCandidates": len(candidates), "candidates": survivors}


def learn(lessons):
    outcomes = [infer(lesson) for lesson in lessons]
    counts = Counter(outcome["status"] for outcome in outcomes)
    rules = [{"pattern": row["pattern"], "type": row["type"], "slots": list(row["slots"]),
              "body": list(row["candidates"][0])} for row in outcomes if row["status"] == 0]
    return outcomes, rules, {name: counts[status] for status, name in enumerate(OUTCOME_NAMES)}


def method_signature(rule):
    fields(rule, RULE_FIELDS, "method rule")
    words = legacy.tokens(rule["pattern"])
    require(rule["pattern"] == " ".join(words) and len(words) <= 24, "invalid method pattern")
    output = integer(rule["type"], "method type", 0, 1)
    slots = rule["slots"]
    require(type(slots) is list and 1 <= len(slots) <= 2, "method rule requires one or two slots")
    slots = tuple(integer(slot, "method slot", 0, 1) for slot in slots)
    require([word for word in words if word.startswith("{")] == [f"{{{index}}}" for index in range(len(slots))]
            and len(words) > len(slots), "method pattern requires ordered, unique placeholders and a literal")
    return rule["pattern"], output, slots, read_body(rule["body"], slots, output, 2)


def normalize_legacy_rule(rule):
    pattern, action, output, slots, left, right = legacy.signature(rule)
    return {"pattern": pattern, "action": int(action), "type": int(output), "slots": list(map(int, slots)),
            "left": int(left), "right": int(right)}


def checkpoint(document, version):
    if version == 1:
        return [normalize_legacy_rule(rule) for rule in legacy.checkpoint(document)]
    fields(document, legacy.CHECKPOINT_FIELDS, "method checkpoint")
    integer(document["schemaVersion"], "method checkpoint schemaVersion", 2, 2)
    require(document["architecture"] == ARCHITECTURE, "unsupported method checkpoint architecture")
    require(document["trainingResumeSupported"] is False, "method checkpoint must be inference-only")
    rules = document["rules"]
    require(type(rules) is list and len(rules) <= legacy.RULE_LIMIT, "method checkpoint rule budget exceeded")
    signatures, normalized = set(), []
    for rule in rules:
        require(type(rule) is dict, "method checkpoint rule must be an object")
        if "body" in rule:
            signature = method_signature(rule)
            pattern, output, slots, body = signature
            normalized.append({"pattern": pattern, "type": output, "slots": list(slots), "body": list(body)})
        else:
            primitive = normalize_legacy_rule(legacy.validate_rule(rule))
            signature = legacy.signature(primitive)
            normalized.append(primitive)
        require(signature not in signatures, "checkpoint repeats an exact rule")
        signatures.add(signature)
    return normalized


def method_checkpoint(rules):
    return {"schemaVersion": 2, "architecture": ARCHITECTURE, "rules": copy.deepcopy(rules),
            "trainingResumeSupported": False}


def bind(rule, operands):
    if "body" in rule:
        return fold_body(tuple(map(int, rule["body"])), operands, legacy.expression)
    return legacy.bind(rule, operands)


def demonstrations(rules):
    result = []
    for rule in rules:
        operands = tuple(legacy.VALUES if kind == 1 else (legacy.X, legacy.Y)[index]
                         for index, kind in enumerate(rule["slots"]))
        text = rule["pattern"]
        for index, operand in enumerate(operands):
            text = text.replace(f"{{{index}}}", legacy.key(operand))
        result.append((legacy.normalize(text), bind(rule, operands)))
    return result


def parse(rules, text):
    """Enumerate typed root parses top-down and deduplicate by expanded expression."""
    if all("body" not in rule for rule in rules):
        return legacy.parse(rules, text)
    words = legacy.tokens(text)
    compiled = [(rule, legacy.tokens(rule["pattern"])) for rule in rules]
    overflow = False

    @lru_cache(maxsize=None)
    def span(start, end, kind):
        candidates = set()
        for rule, pattern in compiled:
            if rule["type"] != kind or len(pattern) > end - start:
                continue

            def match(part, cursor, operands):
                nonlocal overflow
                remaining = len(pattern) - part
                if end - cursor < remaining:
                    return
                if not remaining:
                    if cursor == end:
                        tree = bind(rule, operands)
                        if legacy.node_count(tree) > legacy.NODE_LIMIT:
                            overflow = True
                        else:
                            candidates.add(tree)
                    return
                word = pattern[part]
                if word.startswith("{"):
                    slot = int(word[1])
                    for boundary in range(cursor + 1, end - remaining + 2):
                        if boundary - cursor < end - start:
                            for child in span(cursor, boundary, rule["slots"][slot]):
                                match(part + 1, boundary, (*operands, child))
                elif cursor < end and words[cursor] == word:
                    match(part + 1, cursor + 1, operands)

            match(0, start, ())
        return candidates

    roots = span(0, len(words), 0) | span(0, len(words), 1)
    if overflow:
        return 3, None
    if len(roots) > 1:
        return 2, None
    return (0, next(iter(roots))) if roots else (1, None)


def fixture_lesson(pattern, slots, rows):
    return {"pattern": pattern, "slots": list(slots), "type": legacy.value_type(rows[0][1]), "examples": [
        {"inputs": [induction.value_document(value) for value in operands], "expected": induction.value_document(expected)}
        for operands, expected in rows]}


def fixture_lessons():
    # Names carry no action labels. These examples cover each publication outcome and all supported types.
    return [fixture_lesson("dax {0}", (0,), [((x,), x - abs(x)) for x in (-3, 4, 0, 2)]),
            fixture_lesson("tef {0} with {1}", (0, 0), [((x, y), y - x * y)
                           for x, y in zip(induction.FIXTURE_X, induction.FIXTURE_Y)]),
            fixture_lesson("wug {0}", (1,), [((list(values),), [-v for v in values if v < 0])
                           for values in induction.FIXTURE_VALUES]),
            fixture_lesson("zaf {0}", (1,), [((list(values),), sum(map(abs, values)))
                           for values in induction.FIXTURE_VALUES]),
            fixture_lesson("ged {0}", (1,), [((list(values),), sum(values))
                           for values in induction.FIXTURE_VALUES]),
            fixture_lesson("bem {0}", (0,), [((x,), abs(x)) for x in (-3, 4, 0, 2)]),
            fixture_lesson("kiv {0}", (0,), [((x,), 99) for x in (-3, 4, 0, 2)])]


def fixture_tasks():
    # Fixed independently of the reports and the learned rules.
    expr = legacy.expression
    x, y, values = legacy.X, legacy.Y, legacy.VALUES
    energy = expr(13, expr(10, values))
    tally = expr(14, expr(11, values))
    magnitudes = expr(11, expr(8, values))
    total = expr(2, expr(3, x, y))
    net = expr(1, expr(13, values))
    direct = (
        ("energy of values", energy),
        ("positive tally of values", tally),
        ("negative magnitudes of values", magnitudes),
        ("squared total of x with y", total),
        ("square adjusted x by y", expr(4, expr(2, x), y)),
        ("net magnitude of values", net),
    )
    transfer = (
        ("energy of negative magnitudes of values", expr(13, expr(10, magnitudes))),
        ("positive tally of negative magnitudes of values", expr(14, expr(11, magnitudes))),
        ("negative magnitudes of negate values", expr(11, expr(8, expr(8, values)))),
        ("squared total of sum of values with y", expr(2, expr(3, expr(13, values), y))),
        ("square adjusted positive tally of values by x", expr(4, expr(2, tally), x)),
        ("square of net magnitude of values", expr(2, net)),
        ("square adjusted squared total of x with y by energy of values", expr(4, expr(2, total), energy)),
        ("energy of the supplied list", energy),
    )
    rejected = ("squared gap between x and y", "plain total of values", "offset result of x", "energy of x",
                "squared total of values with x")
    return tuple((f"{prefix}-{index:02d}", text, kind, expected)
                 for kind, (prefix, tasks) in enumerate((("method", direct), ("transfer", transfer),
                     ("method-reject", tuple((text, None) for text in rejected))))
                 for index, (text, expected) in enumerate(tasks))


TASKS = fixture_tasks()
FROZEN_CONFIG = ROOT / "config/requirement-method-learning.json"
FROZEN_COUNTS = {"accepted": 6, "unknown": 1, "ambiguous": 1, "simpleOnly": 1}
METHOD_CHECKS = ("repeatedSlotBindingChecked", "typedBodyRejectedChecked", "uniquePublicationChecked",
                 "squareAliasChecked",
                 "ambiguityWithheldChecked", "simpleWithheldChecked", "unknownWithheldChecked",
                 "coreExamplesIsolatedChecked")


def config_document(base, lessons):
    return {"schemaVersion": 1, "baseCheckpoint": str(base), "lessons": copy.deepcopy(lessons)}


def malformed_configs(base):
    valid = config_document(base, fixture_lessons())
    cases = {"truncated": "{", "not-object": "[]"}

    def add(label, mutate):
        document = copy.deepcopy(valid)
        mutate(document)
        cases[label] = json.dumps(document)

    for key in valid:
        add(f"missing-{key}", lambda doc: doc.pop(key))
    for label, value in (("boolean-schema", True), ("future-schema", 2), ("fraction-schema", 1.5)):
        add(label, lambda doc: doc.update(schemaVersion=value))
    add("extra-root", lambda doc: doc.update(teacher="none"))
    add("null-base", lambda doc: doc.update(baseCheckpoint=None))
    add("empty-base", lambda doc: doc.update(baseCheckpoint=""))
    add("empty-course", lambda doc: doc.update(lessons=[]))
    oversized = [{**valid["lessons"][0], "pattern": f"opaque {chr(97 + index)} {{0}}"} for index in range(17)]
    add("oversized-course", lambda doc: doc.update(lessons=oversized))
    add("duplicate-lesson", lambda doc: doc["lessons"].append(doc["lessons"][0]))
    for key in induction.LESSON_FIELDS:
        add(f"missing-lesson-{key}", lambda doc: doc["lessons"][-1].pop(key))
    for key, value in (("action", 0), ("body", [-1, 1, 0]), ("expectedKey", "0(1(x))"), ("label", "negate")):
        add(f"lesson-label-{key}", lambda doc: doc["lessons"][-1].update({key: value}))
    for label, change in (
        ("empty-slots", {"pattern": "opaque", "slots": []}), ("boolean-slot", {"slots": [True]}),
        ("three-slots", {"slots": [0, 0, 0]}), ("int-to-list", {"type": 1}),
        ("missing-placeholder", {"pattern": "opaque"}), ("no-literal", {"pattern": "{0}"}),
        ("duplicate-placeholder", {"pattern": "opaque {0} {0}"}), ("unnormalized-pattern", {"pattern": "Opaque {0}"}),
    ):
        add(label, lambda doc: doc["lessons"][-1].update(change))
    add("mixed-binary-slots", lambda doc: doc["lessons"][1].update(slots=[0, 1]))
    for count in (3, 5):
        add(f"examples-{count}", lambda doc: doc["lessons"][-1].update(
            examples=(doc["lessons"][-1]["examples"] * 2)[:count]))
    for label, change in (
        ("labelled-example", lambda ex: ex.update(label="square")),
        ("wrong-input-count", lambda ex: ex.update(inputs=[])),
        ("wrong-input-type", lambda ex: ex.update(inputs=[induction.value_document([1])])),
        ("wrong-output-type", lambda ex: ex.update(expected=induction.value_document([]))),
        ("out-of-bounds-value", lambda ex: ex["inputs"][0].update(scalar=1_000_001)),
        ("boolean-value", lambda ex: ex["inputs"][0].update(scalar=True)),
        ("labelled-value", lambda ex: ex["expected"].update(label="offset")),
    ):
        add(label, lambda doc: change(doc["lessons"][-1]["examples"][-1]))
    add("oversized-list", lambda doc: doc["lessons"][2]["examples"][-1]["inputs"][0].update(items=[0] * 65))
    serialized = json.dumps(valid)
    cases["duplicate-root-field"] = serialized.replace('"schemaVersion": 1', '"schemaVersion": 1, "schemaVersion": 1', 1)
    cases["duplicate-lesson-field"] = serialized.replace('"pattern": "dax {0}"', '"pattern": "dax {0}", "pattern": "dax {0}"', 1)
    return cases


def malformed_checkpoints():
    _, methods, _ = learn(fixture_lessons())
    valid = method_checkpoint([legacy.rule("x", -1), *methods])
    cases = {"truncated": "{", "not-object": "[]"}

    def add(label, mutate):
        document = copy.deepcopy(valid)
        mutate(document)
        cases[label] = json.dumps(document)

    for key in valid:
        add(f"missing-{key}", lambda doc: doc.pop(key))
    add("extra-root", lambda doc: doc.update(trainingHistory=[]))
    add("bad-schema", lambda doc: doc.update(schemaVersion=1))
    add("bad-architecture", lambda doc: doc.update(architecture="typed-compositional-grammar-v1"))
    add("resume-flag", lambda doc: doc.update(trainingResumeSupported=True))
    add("null-rule", lambda doc: doc["rules"].append(None))
    add("duplicate-method", lambda doc: doc["rules"].append(doc["rules"][1]))
    add("duplicate-v1-rule", lambda doc: doc["rules"].append(doc["rules"][0]))
    add("bad-v1-rule", lambda doc: doc["rules"][0].update(left=0))
    add("extra-method-field", lambda doc: doc["rules"][1].update(action=0))
    for key in sorted(RULE_FIELDS):
        add(f"missing-method-{key}", lambda doc: doc["rules"][1].pop(key))
    add("reordered-pattern", lambda doc: doc["rules"][2].update(pattern="tef {1} with {0}"))
    for label, body in (
        ("null-body", None), ("empty-body", []), ("leaf-body", [-1]), ("primitive-body", [-1, 0]),
        ("four-operations", [-1, -1, 3, -1, 3, 0, 0]), ("one-slot-three-operations", [-1, 0, 0, 0]),
        ("operator-underflow", [0, -1, 0]), ("multiple-stack-results", [-1, -1, 0, 0]),
        ("foreign-slot", [-2, 0, 0]), ("external-reference", [-3, 0, 0]),
        ("unknown-action", [-1, 15, 0]), ("boolean-token", [-1, 0, True]),
        ("fractional-token", [-1, 0, 1.5]), ("wrong-operand-type", [-1, 8, 13]),
    ):
        add(label, lambda doc: doc["rules"][1].update(body=body))
    add("unused-slot", lambda doc: doc["rules"][2].update(body=[-1, 0, 0]))
    add("wrong-output-type", lambda doc: doc["rules"][3].update(body=[-1, 8, 13]))
    serialized = json.dumps(valid)
    cases["duplicate-body-field"] = serialized.replace('"body":', '"body": [], "body":', 1)
    cases["nonfinite-token"] = serialized.replace('[-1, -1, 1, 4]', '[-1, -1, 1e999, 4]', 1)
    return cases


class RequirementMethodsTests(unittest.TestCase):
    # Use the established AST and accounting contract for the shared evaluation format.
    assert_accounting = legacy.RequirementLearningTests.assert_accounting
    assert_behavior = legacy.RequirementLearningTests.assert_behavior

    @classmethod
    def setUpClass(cls):
        cls.config = legacy.load_json(CONFIG)
        cls.frozen = FROZEN_CONFIG.is_file() and cls.config == legacy.load_json(FROZEN_CONFIG)
        cls.base_path, cls.lessons = read_config(cls.config)
        cls.base_rules = checkpoint(legacy.load_json(cls.base_path), 1)
        cls.report = legacy.load_json(ARTIFACTS / "results.json")

    def assert_induction(self, trace, outcomes, counts):
        fields(trace, {*OUTCOME_NAMES, "outcomes"}, "method induction")
        for name in OUTCOME_NAMES:
            self.assertEqual(integer(trace[name], f"induction.{name}"), counts[name])
        self.assertIsInstance(trace["outcomes"], list)
        self.assertEqual(len(trace["outcomes"]), len(outcomes))
        for row, expected in zip(trace["outcomes"], outcomes):
            with self.subTest(pattern=expected["pattern"], kind=expected["type"], slots=expected["slots"]):
                fields(row, induction.OUTCOME_FIELDS, "method outcome")
                self.assertEqual(row["pattern"], expected["pattern"])
                output = integer(row["type"], "outcome.type", 0, 1)
                self.assertEqual(output, expected["type"])
                self.assertIsInstance(row["slots"], list)
                slots = tuple(integer(slot, "outcome.slot", 0, 1) for slot in row["slots"])
                self.assertEqual(list(slots), expected["slots"])
                self.assertEqual(integer(row["status"], "outcome.status", 0, 3), expected["status"])
                self.assertEqual(integer(row["testedCandidates"], "outcome.testedCandidates"), expected["testedCandidates"])
                self.assertIsInstance(row["candidates"], list)
                bodies = [read_body(body, slots, output, 0) for body in row["candidates"]]
                self.assertEqual(len(bodies), len(set(bodies)), "candidate bodies must be unique")
                self.assertEqual(set(bodies), set(expected["candidates"]))

    def assert_evaluation(self, report, name, tasks, predict, memory_work=None):
        summary = report[name]
        fields(summary, {*legacy.METRICS, "tasks"}, name)
        self.assertIsInstance(summary["tasks"], list, name)
        self.assertEqual(len(summary["tasks"]), len(tasks), name)
        metrics = Counter()
        for row, (identifier, text, kind, expected) in zip(summary["tasks"], tasks):
            context = f"{name}/{identifier}"
            with self.subTest(task=context):
                fields(row, legacy.TASK_FIELDS, context)
                self.assertEqual((row["id"], row["text"]), (identifier, text), context)
                self.assertEqual(integer(row["kind"], f"{context}/kind", 0, 2), kind, context)
                self.assert_accounting(row, context)
                status, predicted = predict(text)
                self.assertEqual(row["status"], status, context)
                self.assertEqual(row["key"], legacy.key(predicted), context)
                self.assertEqual(row["expectedKey"], legacy.key(expected), context)
                correct = status == 1 if kind == 2 else predicted == expected
                self.assertIs(row["structureCorrect"], correct, context)
                cases = 0 if kind == 2 else len(legacy.INPUTS)
                passed = 0
                if status == 0:
                    passed = self.assert_behavior(row["source"], predicted, expected, context)
                else:
                    self.assertEqual(row["source"], "", context)
                self.assertEqual(integer(row["cases"], f"{context}/cases", 0, cases), cases, context)
                self.assertEqual(integer(row["passed"], f"{context}/passed", 0, cases), passed, context)
                if memory_work is not None:
                    self.assertEqual((row["work"], row["ruleCount"]), (memory_work, 0), context)
                category = ("atomic", "composite", "rejection")[kind]
                metrics[category + "Tasks"] += 1
                metrics[category + "Correct"] += correct
                metrics[("accepted", "unknown", "ambiguous", "budget")[status]] += 1
                metrics["behaviorCases"] += cases
                metrics["behaviorPassed"] += passed
        for name in legacy.METRICS:
            self.assertEqual(integer(summary[name], name), metrics[name], name)

    def assert_report(self, report, directory, base, lessons):
        fields(report, REPORT_FIELDS, "method report")
        legacy.schema(report, "method report")
        self.assertEqual(report["experiment"], "bounded-requirement-method-learning-v2")
        self.assertEqual(report["checkpointScope"], "inference-only")
        self.assertIs(report["trainingResumeSupported"], False)
        outcomes, methods, counts = learn(lessons)
        self.assert_induction(report["induction"], outcomes, counts)
        extended = [*base, *methods]
        stored_base = checkpoint(legacy.load_json(directory / "base-student.json"), 1)
        self.assertEqual(stored_base, base, "base snapshot differs from the configured checkpoint")
        stored_extended = checkpoint(legacy.load_json(directory / "student.json"), 2)
        self.assertEqual([rule for rule in stored_extended if "body" not in rule], base,
                         "version 2 did not preserve the legacy rule sequence")
        self.assertEqual({method_signature(rule) for rule in stored_extended if "body" in rule},
                         {method_signature(rule) for rule in methods})
        examples = demonstrations(methods)
        texts = {text for text, _ in examples}
        overlap = sum(legacy.normalize(text) in texts for _, text, _, _ in TASKS)
        for name, expected in (("baseRuleCount", len(base)), ("ruleCount", len(extended)),
                               ("demonstrationCount", len(examples)), ("exactOverlap", overlap)):
            self.assertEqual(integer(report[name], name), expected, name)
        base_predict = partial(parse, base)
        extended_predict = partial(parse, extended)
        self.assert_evaluation(report, "baseline", TASKS, base_predict)
        self.assert_evaluation(report, "memorization", TASKS, lambda text: legacy.memorize(examples, text), len(examples))
        self.assert_evaluation(report, "learned", TASKS, extended_predict)
        self.assert_evaluation(report, "regressionBase", legacy.TASKS, base_predict)
        self.assert_evaluation(report, "regressionLearned", legacy.TASKS, extended_predict)

    def run_native(self, command, arguments, inputs, label, failure=False):
        before = {path: path.read_bytes() for path in inputs}
        result = subprocess.run([str(EXE), command, *map(str, arguments)], cwd=ROOT, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
        diagnostics = f"{label}\n{result.stdout}\n{result.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(result.returncode, 1 if failure else 0, diagnostics)
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents, f"{label}: changed input {path}")
        if failure:
            self.assertIn("ERROR:", diagnostics, diagnostics)

    def generate(self, model, request, output, text, failure=False):
        request.write_text(json.dumps({"schemaVersion": 1, "text": text}), encoding="utf-8")
        self.assertFalse(output.exists(), output)
        self.run_native("requirement-generate", (model, request, output), (model, request), output.stem, failure)
        if failure:
            self.assertFalse(output.exists(), output)
            return None
        document = legacy.load_json(output)
        fields(document, legacy.GENERATED_FIELDS, output.stem)
        legacy.schema(document, output.stem)
        self.assertEqual(document["architecture"], "typed-compositional-program-v1")
        self.assert_accounting(document, output.stem)
        return document

    def assert_restored(self, generated, prediction, expected, label):
        status, tree = prediction
        self.assertEqual(generated["status"], status, label)
        self.assertEqual(generated["key"], legacy.key(tree), label)
        if status == 0:
            return self.assert_behavior(generated["source"], tree, expected, label)
        self.assertEqual(generated["source"], "", label)
        return 0

    def test_report_and_both_checkpoints_match_independent_oracle(self):
        self.assert_report(self.report, ARTIFACTS, self.base_rules, self.lessons)

    def test_frozen_configuration_meets_original_targets(self):
        if not self.frozen:
            self.skipTest("full correctness is preregistered for the frozen configuration")
        trace = self.report["induction"]
        self.assertEqual({name: trace[name] for name in OUTCOME_NAMES}, FROZEN_COUNTS)
        for name, expected in (("learned", (6, 8, 5, 112)), ("regressionBase", (15, 24, 8, 312)),
                               ("regressionLearned", (15, 24, 8, 312))):
            with self.subTest(report=name):
                summary = self.report[name]
                for category, count in zip(("atomic", "composite", "rejection"), expected):
                    self.assertEqual((summary[f"{category}Correct"], summary[f"{category}Tasks"]), (count, count))
                self.assertEqual((summary["behaviorPassed"], summary["behaviorCases"]), (expected[3], expected[3]))

    def test_restore_all_new_tasks_with_v2_and_old_tasks_with_v1(self):
        _, methods, _ = learn(self.lessons)
        with tempfile.TemporaryDirectory(prefix="requirement method restore ") as temporary:
            directory = Path(temporary)
            request = directory / "requirement request.json"
            legacy_sample = legacy.TASKS[::16]
            extended = [*self.base_rules, *methods]
            v1, v2 = directory / "version one.json", directory / "version two.json"
            v1.write_bytes(self.base_path.read_bytes())
            v2.write_bytes((ARTIFACTS / "student.json").read_bytes())
            scenarios = ((v2, extended, TASKS, "learned"), (v2, extended, legacy_sample, "regressionLearned"),
                         (v1, self.base_rules, legacy_sample, "regressionBase"))
            for model, rules, tasks, name in scenarios:
                rows = {row["id"]: row for row in self.report[name]["tasks"]}
                for identifier, text, _, expected in tasks:
                    with self.subTest(model=model.name, task=identifier):
                        generated = self.generate(model, request, directory / f"{name} {identifier}.json", text)
                        prediction = parse(rules, text)
                        passed = self.assert_restored(generated, prediction, expected, identifier)
                        if self.frozen and name == "learned":
                            self.assertEqual(prediction, (1, None) if expected is None else (0, expected), identifier)
                            self.assertEqual(passed, 0 if expected is None else len(legacy.INPUTS), identifier)
                        for field in ("status", "key", "work", "ruleCount", "source"):
                            self.assertEqual(generated[field], rows[identifier][field], f"{identifier}/{field}")
                        self.assertEqual(passed, rows[identifier]["passed"], identifier)

    def test_restore_noncanonical_body_preserves_order_and_repeated_slot_multiply(self):
        x, y, expression = legacy.X, legacy.Y, legacy.expression
        expected = expression(3, expression(5, x, x), y)
        rules = [legacy.rule("x", -1), legacy.rule("y", -2),
                 {"pattern": "term {0} beside {1}", "type": 0, "slots": [0, 0], "body": [-1, -1, 5, -2, 3]}]
        with tempfile.TemporaryDirectory(prefix="requirement method operand order ") as temporary:
            directory = Path(temporary)
            model, request, output = (directory / f"{name}.json" for name in ("model", "request", "output"))
            model.write_text(json.dumps(method_checkpoint(rules)), encoding="utf-8")
            generated = self.generate(model, request, output, "term X beside Y.")
            self.assertEqual(self.assert_restored(generated, (0, expected), expected, "noncanonical body"), len(legacy.INPUTS))

    def test_malformed_checkpoints_fail_without_generated_code(self):
        with tempfile.TemporaryDirectory(prefix="requirement method malformed checkpoint ") as temporary:
            directory = Path(temporary)
            model, request, output = (directory / f"{name}.json" for name in ("model", "request", "output"))
            for label, serialized in malformed_checkpoints().items():
                with self.subTest(case=label):
                    model.write_text(serialized, encoding="utf-8")
                    self.generate(model, request, output, "x", failure=True)

    def test_malformed_courses_and_base_fail_without_artifacts(self):
        with tempfile.TemporaryDirectory(prefix="requirement method malformed config ") as temporary:
            directory = Path(temporary)
            base, config, output = directory / "base.json", directory / "config.json", directory / "output"
            base_rules = induction.fixture_rules()
            base.write_text(json.dumps(legacy.checkpoint_document(base_rules)), encoding="utf-8")
            output.mkdir()
            cases = malformed_configs(base)
            for label, document in (
                ("version-two-base", method_checkpoint(base_rules)), ("malformed-base", {"schemaVersion": 1}),
                ("full-base", legacy.checkpoint_document([
                    legacy.rule(f"leaf {chr(97 + index // 26)}{chr(97 + index % 26)}", -1)
                    for index in range(legacy.RULE_LIMIT)])),
            ):
                extra = directory / f"{label}.json"
                extra.write_text(json.dumps(document), encoding="utf-8")
                cases[label] = json.dumps(config_document(extra, fixture_lessons()))
            cases["missing-base-file"] = json.dumps(config_document(directory / "missing.json", fixture_lessons()))
            for label, serialized in cases.items():
                with self.subTest(case=label):
                    config.write_text(serialized, encoding="utf-8")
                    extra = directory / f"{label}.json"
                    inputs = (base, config, extra) if extra.is_file() else (base, config)
                    self.run_native("requirement-method-learning", (config, output), inputs, label, failure=True)
                    self.assertEqual(list(output.iterdir()), [], label)

    def test_offline_fixture_publishes_only_unique_methods_and_binds_repeated_slots(self):
        base_rules, lessons = induction.fixture_rules(), fixture_lessons()
        with tempfile.TemporaryDirectory(prefix="requirement method offline fixture ") as temporary:
            directory = Path(temporary)
            base, config = directory / "base source.json", directory / "config.json"
            base.write_text(json.dumps(legacy.checkpoint_document(base_rules)), encoding="utf-8")
            for label, course in (("mixed outcomes", lessons), ("all withheld", lessons[-3:])):
                with self.subTest(course=label):
                    output = directory / label
                    output.mkdir()
                    config.write_text(json.dumps(config_document(base, course)), encoding="utf-8")
                    self.run_native("requirement-method-learning", (config, output), (base, config), label)
                    self.assert_report(legacy.load_json(output / "results.json"), output, base_rules, course)
                    model, request, generated = output / "student.json", output / "request.json", output / "generated.json"
                    document = self.generate(model, request, generated, "dax square of x")
                    arg = legacy.expression(2, legacy.X)
                    expected = legacy.expression(4, arg, legacy.expression(1, arg))
                    if label == "mixed outcomes":
                        self.assertEqual(self.assert_restored(document, (0, expected), expected, label), len(legacy.INPUTS))
                    else:
                        self.assert_restored(document, (1, None), expected, label)

    def test_native_method_marker_gradients_and_fixed_replay(self):
        legacy.RequirementLearningTests.test_native_checks_keep_legacy_gradient_and_fixed_replay(self)
        traces = []
        for variant in ("development", "release"):
            document = legacy.load_json(ARTIFACTS / f"selftest-{variant}.json")
            trace = document.get("methodLearning")
            self.assertIsInstance(trace, dict, variant)
            legacy.schema(trace, f"{variant}/methodLearning")
            for name in ("passed", *METHOD_CHECKS):
                self.assertIs(trace.get(name), True, f"{variant}/methodLearning.{name}")
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release method self-tests diverged")


class IndependentMethodTests(unittest.TestCase):
    def test_all_supported_type_families_and_canonical_postfix(self):
        for slots, output, expected_sizes in (((0,), 0, (1, 7, 63)), ((0, 0), 0, (0, 6, 174)),
                                             ((1,), 0, (0, 2, 16)), ((1,), 1, (1, 5, 25))):
            counts = []
            for operations in range(3):
                candidates = candidate_bodies(slots, output, operations)
                for body in candidates:
                    self.assertEqual(read_body(list(body), slots, output, 0), body)
                    self.assertEqual(operation_count(body), operations)
                counts.append(len(candidates))
            self.assertEqual(tuple(counts), expected_sizes, (slots, output))
        binary = set(candidate_bodies((0, 0), 0, 2))
        for action in sorted(COMMUTATIVE):
            self.assertIn((-1, -2, 0, action), binary)
            self.assertNotIn((-2, 0, -1, action), binary)
            self.assertIn((-1, -2, action, 2), binary)
            self.assertNotIn((-2, -1, action, 2), binary)
        for body in ((-1, -2, 0, 4), (-2, 0, -1, 4), (-1, -2, 4, 2), (-2, -1, 4, 2)):
            self.assertIn(body, binary)
        self.assertIn((-1, -2, 5), candidate_bodies((0, 0), 0, 1))
        for raw, representative in (((-1, -1, 5, -2, 3), (-2, -1, 2, 3)),
                                    ((-2, -2, 5, -1, 3), (-1, -2, 2, 3))):
            self.assertIn(raw, typed_bodies((0, 0), 0, 2))
            self.assertEqual(canonical_search_body(raw, 2), representative)
            self.assertIn(representative, binary)
            self.assertNotIn(raw, binary)

    def test_square_and_repeated_slot_multiply_share_bounded_semantics(self):
        for body in ((-1, 2), (-1, -1, 5)):
            for value in (-1_000, 1_000):
                with self.subTest(body=body, value=value):
                    self.assertEqual(fold_body(body, (value,), legacy.apply_action), 1_000_000)
            for value in (-legacy.LIMIT, -1_001, 1_001, legacy.LIMIT):
                with self.subTest(body=body, value=value):
                    self.assertEqual(legacy.checked_value(value), value)
                    with self.assertRaises(ValueError):
                        fold_body(body, (value,), legacy.apply_action)
            for value in (-legacy.LIMIT - 1, legacy.LIMIT + 1):
                with self.subTest(body=body, value=value), self.assertRaises(ValueError):
                    fold_body(body, (value,), legacy.apply_action)

    def test_publication_outcomes_and_shorter_equivalents(self):
        lessons = fixture_lessons()
        before = copy.deepcopy(lessons)
        outcomes, rules, counts = learn(lessons)
        self.assertEqual(lessons, before)
        self.assertEqual(counts, {"accepted": 4, "unknown": 1, "ambiguous": 1, "simpleOnly": 1})
        self.assertEqual([row["body"] for row in rules], [[-1, -1, 1, 4], [-2, -1, -2, 5, 4], [-1, 8, 11], [-1, 9, 13]])
        self.assertEqual(outcomes[4]["candidates"], [(-1, 13)])
        self.assertIn((-1, 1), outcomes[5]["candidates"])
        self.assertIn((-1, 0, 1), outcomes[5]["candidates"])
        self.assertEqual(outcomes[6]["candidates"], [])
        identity = infer(fixture_lesson("tak {0}", (0,), [((x,), x) for x in (-3, 4, 0, 2)]))
        self.assertEqual(identity["status"], 2)
        self.assertIn((-1,), identity["candidates"])
        self.assertIn((-1, 0, 0), identity["candidates"])

    def test_frozen_course_publication_preserves_both_square_gap_directions(self):
        _, lessons = read_config(legacy.load_json(FROZEN_CONFIG))
        outcomes, _, counts = learn(lessons)
        self.assertEqual(counts, FROZEN_COUNTS)
        by_pattern = {outcome["pattern"]: outcome for outcome in outcomes}
        for pattern, status, bodies in (
            ("square adjusted {0} by {1}", 0, {(-1, 2, -2, 4)}),
            ("squared gap between {0} and {1}", 2, {(-1, -2, 4, 2), (-2, -1, 4, 2)}),
            ("plain total of {0}", 3, {(-1, 13)}),
            ("offset result of {0}", 1, set()),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(by_pattern[pattern]["status"], status)
                self.assertEqual(set(by_pattern[pattern]["candidates"]), bodies)

    def test_intermediate_overflow_excludes_a_candidate_even_with_bounded_final(self):
        body = (-1, -1, 3, -1, 4)
        small = [((x,), x) for x in (2, -4, 5, 6)]
        bounded_final = [*small[:3], ((750_001,), 750_001)]
        self.assertIn(body, infer(fixture_lesson("tak {0}", (0,), small))["candidates"])
        actual = infer(fixture_lesson("tak {0}", (0,), bounded_final))
        self.assertNotIn(body, actual["candidates"])
        self.assertIn((-1,), actual["candidates"])
        self.assertEqual(actual["testedCandidates"], 71)

    def test_postfix_binding_nests_and_preserves_structural_ambiguity(self):
        base = induction.fixture_rules()
        _, methods, _ = learn(fixture_lessons())
        rules = [*base, *methods]
        square = legacy.expression(2, legacy.Y)
        repeated = legacy.expression(4, square, legacy.expression(1, square))
        self.assertEqual(parse(rules, "DAX square of Y."), (0, repeated))
        self.assertEqual(parse(rules, "dax values"), (1, None))
        self.assertEqual(legacy.memorize(demonstrations(methods), "dax square of y"), (1, None))
        self.assertEqual(legacy.memorize(demonstrations(methods), "zaf values"),
                         (0, legacy.expression(13, legacy.expression(9, legacy.VALUES))))
        conflict = legacy.rule("dax {0}", 0, 0, (0,), 0)
        self.assertEqual(parse([*rules, conflict], "square of dax y"), (2, None))
        self.assertEqual(parse(rules, "dax " * 6 + "x"), (3, None))

    def test_malformed_config_and_checkpoint_fixtures(self):
        # Reuse the strict duplicate-key/nonfinite parser from the earlier artifact contract.
        with tempfile.TemporaryDirectory(prefix="requirement method oracle ") as temporary:
            path = Path(temporary) / "document.json"
            for cases, validate in ((malformed_configs("base.json"), read_config),
                                    (malformed_checkpoints(), lambda document: checkpoint(document, 2))):
                for label, serialized in cases.items():
                    with self.subTest(case=label), self.assertRaises(ValueError):
                        path.write_text(serialized, encoding="utf-8")
                        validate(legacy.load_json(path))
        absolute = ROOT / "base file.json"
        for base in (absolute, absolute.relative_to(ROOT)):
            path, lessons = read_config(config_document(base, fixture_lessons()))
            self.assertEqual(path, absolute)
            self.assertEqual(lessons, fixture_lessons())
        _, methods, _ = learn(fixture_lessons())
        self.assertEqual(checkpoint(method_checkpoint(methods), 2), methods)
        self.assertEqual(checkpoint(method_checkpoint([]), 2), [])
        historical = dict(methods[0], body=[-1, -1, 5, 0])
        self.assertEqual(checkpoint(method_checkpoint([historical]), 2), [historical])
        primitive = legacy.rule("reverse {0}", 0, 0, (0,), 0)
        numeric = dict(primitive, action=0.0, type=0.0, slots=[0.0], left=0.0, right=-1.0)
        for version, document in ((1, legacy.checkpoint_document([numeric])), (2, method_checkpoint([numeric]))):
            restored = checkpoint(document, version)
            self.assertEqual(restored, [primitive])
            self.assertEqual(bind(restored[0], [legacy.X]), legacy.expression(0, legacy.X))

    def test_frozen_task_shape_and_legacy_grid(self):
        self.assertEqual(len(TASKS), 19)
        self.assertEqual(len({identifier for identifier, _, _, _ in TASKS}), 19)
        self.assertEqual(Counter(kind for _, _, kind, _ in TASKS), {0: 6, 1: 8, 2: 5})
        self.assertEqual(len(legacy.TASKS), 47)
        self.assertEqual(len(legacy.INPUTS), 8)
        for _, _, _, expected in TASKS:
            if expected is not None:
                for x, y, values in legacy.INPUTS:
                    legacy.execute(expected, x, y, values)


def main():
    global ARTIFACTS, CONFIG, EXE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run the independent oracle tests without native calls")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--exe", type=Path)
    arguments = parser.parse_args()
    supplied = (arguments.artifacts, arguments.config, arguments.exe)
    if arguments.self_test:
        if any(path is not None for path in supplied):
            parser.error("--self-test cannot be combined with native artifact arguments")
    else:
        if any(path is None for path in supplied):
            parser.error("supply --self-test or all of --artifacts --config --exe")
        ARTIFACTS, CONFIG, EXE = (path.resolve() for path in supplied)
        if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not EXE.is_file():
            parser.error("--artifacts must be a directory; --config and --exe must be existing files")
        legacy.ARTIFACTS = ARTIFACTS
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite((loader.loadTestsFromTestCase(legacy.IndependentGrammarTests),
                               loader.loadTestsFromTestCase(IndependentMethodTests)))
    if not arguments.self_test:
        suite.addTests(loader.loadTestsFromTestCase(RequirementMethodsTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
