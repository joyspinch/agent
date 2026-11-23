"""Independent IO induction oracle. Run Python -I -B with --self-test or --artifacts --config --exe."""

import argparse
import copy
import importlib.util
import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
# Resolve the known sibling explicitly; isolated Python never extends sys.path.
_spec = importlib.util.spec_from_file_location("requirement_learning_oracle", Path(__file__).with_name("test_requirement_learning.py"))
legacy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(legacy)

ARTIFACTS = CONFIG = EXE = None
require, fields, integer = legacy.require, legacy.fields, legacy.integer
LESSON_FIELDS = {"pattern", "type", "slots", "examples"}
OUTCOME_FIELDS = {"pattern", "type", "slots", "status", "testedCandidates", "candidates"}
REPORT_FIELDS = {"schemaVersion", "experiment", "checkpointScope", "trainingResumeSupported", "learningProtocol",
                 "memorizationProtocol", "lessonCount", "ruleCount", "demonstrationCount", "exactOverlap", "induction",
                 "baseline", "memorization", "learned"}
NATIVE_CHECKS = ("anonymousPatternsChecked", "candidateOrderChecked", "primitiveSeparationChecked", "reverseBindingChecked",
                 "ambiguousWithheldChecked", "unknownWithheldChecked", "commutativeCanonicalChecked", "overflowExcludedChecked",
                 "malformedRejectedChecked", "courseBoundsChecked", "copiesChecked", "noSemanticCoverageChecked",
                 "demonstrationsChecked", "predictionIsolationChecked", "evaluationReadOnlyChecked")


def lesson_key(lesson):
    return lesson["pattern"], lesson["type"], tuple(lesson["slots"])


def validate_lesson(lesson, course=False):
    fields(lesson, LESSON_FIELDS, "IO lesson")
    words = legacy.tokens(lesson["pattern"])
    require(lesson["pattern"] == " ".join(words) and len(words) <= 24, "lesson pattern must be normalized, at most 24 tokens")
    output = integer(lesson["type"], "lesson.type", 0, 1)
    slots = lesson["slots"]
    require(type(slots) is list and len(slots) <= 2, "lesson requires zero to two slots")
    kinds = tuple(integer(slot, "lesson slot", 0, 1) for slot in slots)
    placeholders = [word for word in words if word.startswith("{")]
    require(placeholders == [f"{{{index}}}" for index in range(len(slots))] and len(words) > len(slots),
            "lesson needs ordered, unique placeholders and a literal")
    require(not kinds or (len(kinds) == 1 and (kinds[0] == 1 or output == 0))
            or (kinds == (0, 0) and output == 0), "unsupported lesson types")
    examples = lesson["examples"]
    require(type(examples) is list and (len(examples) == 4 if course else 1 <= len(examples) <= 4),
            "course requires four examples; inference permits one to four")
    expected_inputs = (0, 0, 1) if not kinds else kinds
    for example in examples:
        fields(example, {"inputs", "expected"}, "IO example")
        require(type(example["inputs"]) is list, "example inputs must be an array")
        operands = [legacy.read_value(value) for value in example["inputs"]]
        expected = legacy.read_value(example["expected"])
        require(tuple(map(legacy.value_type, operands)) == expected_inputs, "example input shape or types mismatch")
        require(legacy.value_type(expected) == output, "example expected type mismatch")
    return lesson


def read_course(document):
    fields(document, {"schemaVersion", "lessons"}, "IO course")
    require(integer(document["schemaVersion"], "course.schemaVersion", 2, 2) == 2, "expected IO course schema 2")
    lessons = document["lessons"]
    require(type(lessons) is list and len(lessons) == 40, "IO course requires forty lessons")
    seen = set()
    for lesson in lessons:
        validate_lesson(lesson, course=True)
        signature = lesson_key(lesson)
        require(signature not in seen, "duplicate pattern/type/slots lesson")
        seen.add(signature)
    return lessons


def candidate_rules(lesson):
    """Exhaustive finite families determined only by types, in protocol order."""
    output, slots, pattern = int(lesson["type"]), lesson["slots"], lesson["pattern"]
    if not slots:
        return [legacy.rule(pattern, action, output) for action in ((-1, -2) if output == 0 else (-3,))]
    if len(slots) == 2:
        return [legacy.rule(pattern, action, 0, (0, 0), left, right)
                for action, left, right in ((3, 0, 1), (4, 0, 1), (4, 1, 0), (5, 0, 1), (6, 0, 1), (7, 0, 1))]
    actions = (-4, 0, 1, 2) if slots == [0] else ((-4, 8, 9, 10, 11, 12) if output == 1 else (13, 14))
    return [legacy.rule(pattern, action, output, slots, 0) for action in actions]


def apply_candidate(rule, operands):
    """Uses the independent bounded primitive semantics, never native training or teacher text."""
    action = rule["action"]
    if -3 <= action <= -1:
        return copy.deepcopy(operands[-action - 1])
    if action == -4:
        return copy.deepcopy(operands[0])
    right = operands[rule["right"]] if rule["right"] >= 0 else None
    return legacy.apply_action(action, operands[rule["left"]], right)


def infer(lesson):
    # Validate every example before a candidate mismatch or overflow can short-circuit it.
    validate_lesson(lesson)
    candidates = candidate_rules(lesson)
    survivors = []
    for rule in candidates:
        matches = True
        for example in lesson["examples"]:
            operands = [legacy.read_value(value) for value in example["inputs"]]
            expected = legacy.read_value(example["expected"])
            try:
                actual = apply_candidate(rule, operands)
            except ValueError:
                # Inputs were already validated; a bounded operation result excludes this candidate.
                matches = False
                break
            if type(actual) is not type(expected) or actual != expected:
                matches = False
                break
        if matches:
            survivors.append(copy.deepcopy(rule))
    return {"pattern": lesson["pattern"], "type": int(lesson["type"]), "slots": list(lesson["slots"]),
            "status": 0 if len(survivors) == 1 else (1 if not survivors else 2),
            "testedCandidates": len(candidates), "candidates": survivors}


def learn(document):
    outcomes = [infer(lesson) for lesson in read_course(document)]
    rules = [copy.deepcopy(outcome["candidates"][0]) for outcome in outcomes if outcome["status"] == 0]
    counts = Counter(outcome["status"] for outcome in outcomes)
    return outcomes, rules, {"accepted": counts[0], "unknown": counts[1], "ambiguous": counts[2]}


def demonstrations(rules):
    # An optimistic exact-sentence lookup derived solely from accepted inferred rules.
    return legacy.demonstrations([{"rule": rule} for rule in rules])


def value_document(value):
    value = legacy.checked_value(value)
    return {"type": 0, "scalar": value} if type(value) is int else {"type": 1, "items": list(value)}


FIXTURE_X = (-3, 4, 0, 2)
FIXTURE_Y = (2, -1, 5, 2)
FIXTURE_VALUES = ((-3, 0, 2), (1, -2), (), (-1, 0, 3))


def fixture_rules():
    # Frozen before reading the real course; these are oracle definitions, never schema-2 training fields.
    first = ("negate {0}", "absolute value of {0}", "square of {0}", "add {0} and {1}",
             "subtract {0} from {1}", "multiply {0} and {1}", "minimum of {0} and {1}", "maximum of {0} and {1}",
             "negate {0}", "absolute value of {0}", "square of {0}", "positive items of {0}",
             "nonnegative items of {0}", "sum of {0}", "count of {0}")
    second = ("reverse sign of {0}", "remove sign of {0}", "square {0}", "total of {0} and {1}",
              "take {0} from {1}", "product of {0} and {1}", "smaller of {0} and {1}", "larger of {0} and {1}",
              "reverse sign of {0}", "remove sign of {0}", "square {0}", "keep positive items of {0}",
              "keep nonnegative items of {0}", "total of {0}", "length of {0}")
    rules = []
    for action in range(15):
        slots, kind = legacy.action_types(action)
        for pattern in (first[action], second[action]):
            rules.append(legacy.rule(pattern, action, kind, slots, 1 if action == 4 else 0,
                                     0 if action == 4 else (1 if len(slots) == 2 else -1)))
    for pattern, action in (("x", -1), ("first integer", -1), ("y", -2), ("second integer", -2),
                            ("values", -3), ("input list", -3)):
        rules.append(legacy.rule(pattern, action, int(action == -3)))
    rules.extend(legacy.rule(pattern, -4, kind, (kind,), 0) for kind in (0, 1) for pattern in ("return {0}", "compute {0}"))
    return rules


def fixture_lesson(rule):
    examples = []
    for x, y, values in zip(FIXTURE_X, FIXTURE_Y, FIXTURE_VALUES):
        if not rule["slots"]:
            operands = [x, y, list(values)]
        elif len(rule["slots"]) == 2:
            operands = [x, y]
        else:
            operands = [x if rule["slots"][0] == 0 else list(values)]
        examples.append({"inputs": [value_document(value) for value in operands],
                         "expected": value_document(apply_candidate(rule, operands))})
    return {"pattern": rule["pattern"], "type": rule["type"], "slots": list(rule["slots"]), "examples": examples}


def fixture_course():
    return {"schemaVersion": 2, "lessons": [fixture_lesson(rule) for rule in fixture_rules()]}


def zero_lesson(pattern, kind=0, slots=(0,), count=4):
    kinds = slots if slots else (0, 0, 1)
    return {"pattern": pattern, "type": kind, "slots": list(slots), "examples": [
        {"inputs": [value_document(0 if item == 0 else [0]) for item in kinds],
         "expected": value_document(0 if kind == 0 else [0])} for _ in range(count)]}


def single_lesson(pattern, kind, slots, operands, expected):
    return {"pattern": pattern, "type": kind, "slots": list(slots),
            "examples": [{"inputs": [value_document(value) for value in operands], "expected": value_document(expected)}]}


def malformed_courses():
    """Deterministic schema/shape/type/leakage corpus, fixed independently of the real course."""
    valid = fixture_course()
    cases = {"truncated": "{", "not-object": "[]"}

    def add(label, mutate):
        document = copy.deepcopy(valid)
        mutate(document)
        cases[label] = json.dumps(document, allow_nan=False)

    for value in (1, 3, True, 2.5, "2", None):
        add(f"schema-{value}", lambda doc, value=value: doc.update(schemaVersion=value))
    for name in ("schemaVersion", "lessons"):
        add(f"missing-{name}", lambda doc, name=name: doc.pop(name))
    add("extra-root", lambda doc: doc.update(ruleCount=40))
    for label, lessons in (("short-course", valid["lessons"][:-1]), ("long-course", valid["lessons"] + [valid["lessons"][0]]),
                           ("null-course", None), ("object-course", {})):
        add(label, lambda doc, lessons=lessons: doc.update(lessons=lessons))
    for name in sorted(LESSON_FIELDS):
        add(f"missing-lesson-{name}", lambda doc, name=name: doc["lessons"][0].pop(name))
    for name, value in (("action", 0), ("left", 0), ("right", -1), ("rule", fixture_rules()[0]), ("expectedKey", "0(x)")):
        add(f"semantic-label-{name}", lambda doc, name=name, value=value: doc["lessons"][0].update({name: value}))
    for name, values in {"pattern": (None, "", "{0}", "UPPER {0}", "bad!", "bad {2}", "bad {0} {0}", "bad {1}", "word " * 24 + "{0}"),
                         "type": (True, -1, 2, 0.5, "0"), "slots": (None, {}, [True], [2], [0, 0, 0], [1, 0]),
                         "examples": (None, {}, [], valid["lessons"][0]["examples"][:3], valid["lessons"][0]["examples"] * 2)}.items():
        for index, value in enumerate(values):
            add(f"lesson-{name}-{index}", lambda doc, name=name, value=value: doc["lessons"][0].update({name: value}))
    add("null-lesson", lambda doc: doc["lessons"].__setitem__(39, None))
    add("duplicate-lesson", lambda doc: doc["lessons"].__setitem__(1, copy.deepcopy(doc["lessons"][0])))
    add("reordered-placeholders", lambda doc: doc["lessons"][6].update(pattern="bad {1} and {0}"))
    add("unsupported-int-to-list", lambda doc: doc["lessons"][0].update(type=1))
    add("leaf-wrong-environment", lambda doc: doc["lessons"][30]["examples"][3].update(inputs=[value_document(0)]))
    for label, change in (
        ("missing-inputs", lambda ex: ex.pop("inputs")), ("missing-expected", lambda ex: ex.pop("expected")),
        ("extra-example", lambda ex: ex.update(action=0)), ("null-inputs", lambda ex: ex.update(inputs=None)),
        ("empty-inputs", lambda ex: ex.update(inputs=[])), ("extra-input", lambda ex: ex["inputs"].append(value_document(0))),
        ("null-input", lambda ex: ex["inputs"].__setitem__(0, None)),
        ("wrong-input-type", lambda ex: ex["inputs"].__setitem__(0, value_document([]))),
        ("null-expected", lambda ex: ex.update(expected=None)), ("wrong-expected-type", lambda ex: ex.update(expected=value_document([]))),
        ("out-of-bounds-input", lambda ex: ex["inputs"][0].update(scalar=1_000_001)),
        ("out-of-bounds-expected", lambda ex: ex["expected"].update(scalar=-1_000_001)),
        ("boolean-scalar", lambda ex: ex["inputs"][0].update(scalar=True)),
        ("fraction-scalar", lambda ex: ex["expected"].update(scalar=0.5)),
        ("extra-value-field", lambda ex: ex["inputs"][0].update(items=[])),
        ("invalid-value-kind", lambda ex: ex["inputs"][0].update(type=2)),
        ("missing-scalar", lambda ex: ex["inputs"][0].pop("scalar")),
    ):
        add(label, lambda doc, change=change: change(doc["lessons"][0]["examples"][3]))
    for label, value in (("long-list", [0] * 65), ("bad-list-item", [1_000_001]), ("boolean-list-item", [True]),
                         ("fraction-list-item", [0.25]), ("null-list", None)):
        add(label, lambda doc, value=value: doc["lessons"][16]["examples"][3]["inputs"][0].update(items=value))
    # These cannot be represented as Python dictionaries without losing duplicate keys.
    serialized = json.dumps(valid)
    cases["duplicate-root-field"] = serialized.replace('"schemaVersion": 2', '"schemaVersion": 2, "schemaVersion": 2', 1)
    cases["duplicate-lesson-field"] = serialized.replace('"pattern": "negate {0}"', '"pattern": "negate {0}", "pattern": "negate {0}"', 1)
    for literal in ("NaN", "1e999", "-1e999"):
        cases[f"nonfinite-{literal}"] = serialized.replace('"scalar": -3', f'"scalar": {literal}', 1)
    return cases


class IndependentInductionTests(unittest.TestCase):
    def test_frozen_course_and_all_twenty_typed_primitives(self):
        document = fixture_course()
        before = copy.deepcopy(document)
        outcomes, rules, counts = learn(document)
        self.assertEqual(counts, {"accepted": 40, "unknown": 0, "ambiguous": 0})
        self.assertEqual([legacy.signature(rule) for rule in rules], [legacy.signature(rule) for rule in fixture_rules()])
        self.assertEqual(len({(rule["action"], rule["type"]) for rule in rules}), 20)
        self.assertTrue(all(outcome["status"] == 0 for outcome in outcomes))
        self.assertEqual(document, before)
        self.assertEqual(len(legacy.TASKS), 47)
        self.assertEqual(Counter(task[2] for task in legacy.TASKS), {0: 15, 1: 24, 2: 8})
        self.assertEqual(sum(8 for task in legacy.TASKS if task[2] != 2), 312)

    def test_anonymous_patterns_and_familiar_words_do_not_select_actions(self):
        for reference in fixture_rules():
            lesson = fixture_lesson(reference)
            lesson["pattern"] = "opaque" + (" {0} beside {1}" if len(lesson["slots"]) == 2 else (" {0}" if lesson["slots"] else ""))
            with self.subTest(action=reference["action"], kind=reference["type"]):
                outcome = infer(lesson)
                self.assertEqual(outcome["status"], 0)
                self.assertEqual(outcome["candidates"][0]["action"], reference["action"])
        square = fixture_lesson(legacy.rule("negate {0}", 2, 0, (0,), 0))
        self.assertEqual(infer(square)["candidates"][0]["action"], 2)

    def test_candidate_families_and_stable_order(self):
        scenarios = (("opaque", 0, (), [-1, -2]), ("opaque", 1, (), [-3]),
                     ("opaque {0}", 0, (0,), [-4, 0, 1, 2]), ("opaque {0}", 1, (1,), [-4, 8, 9, 10, 11, 12]),
                     ("opaque {0}", 0, (1,), [13, 14]), ("opaque {0} beside {1}", 0, (0, 0), [3, 4, 4, 5, 6, 7]))
        for pattern, kind, slots, actions in scenarios:
            with self.subTest(kind=kind, slots=slots):
                candidates = candidate_rules(zero_lesson(pattern, kind, slots))
                self.assertEqual([rule["action"] for rule in candidates], actions)
                self.assertTrue(all(legacy.validate_rule(rule) for rule in candidates))
        binary = candidate_rules(zero_lesson("opaque {0} beside {1}", 0, (0, 0)))
        self.assertEqual([(rule["left"], rule["right"]) for rule in binary], [(0, 1), (0, 1), (1, 0), (0, 1), (0, 1), (0, 1)])

    def test_zero_ambiguity_unknown_and_later_example(self):
        outcome = infer(zero_lesson("opaque {0}"))
        self.assertEqual((outcome["status"], outcome["testedCandidates"]), (2, 4))
        self.assertEqual([rule["action"] for rule in outcome["candidates"]], [-4, 0, 1, 2])
        lesson = fixture_course()["lessons"][0]
        lesson["examples"][3]["expected"] = value_document(99)
        outcome = infer(lesson)
        self.assertEqual((outcome["status"], outcome["testedCandidates"], outcome["candidates"]), (1, 4, []))

    def test_forward_reverse_subtraction_and_commutative_equivalence(self):
        for left, right in ((0, 1), (1, 0)):
            lesson = fixture_lesson(legacy.rule("opaque {0} beside {1}", 4, 0, (0, 0), left, right))
            outcome = infer(lesson)
            self.assertEqual((outcome["status"], outcome["testedCandidates"]), (0, 6))
            self.assertEqual((outcome["candidates"][0]["left"], outcome["candidates"][0]["right"]), (left, right))
        for action in (3, 5, 6, 7):
            outcome = infer(fixture_lesson(legacy.rule("opaque {0} beside {1}", action, 0, (0, 0), 0, 1)))
            self.assertEqual((outcome["status"], len(outcome["candidates"])), (0, 1))

    def test_overflow_excludes_only_candidate(self):
        scenarios = ((single_lesson("opaque {0}", 0, (0,), [-1_000_000], -1_000_000), -4, 4),
                     (single_lesson("opaque {0}", 1, (1,), [[-1_000_000, 0, 2]], [-1_000_000, 0, 2]), -4, 6),
                     (single_lesson("opaque {0} beside {1}", 0, (0, 0), [1_000_000, 2], 1_000_000), 7, 6),
                     (single_lesson("opaque {0}", 0, (1,), [[1_000_000, 1_000_000]], 2), 14, 2))
        for lesson, action, count in scenarios:
            with self.subTest(action=action, slots=lesson["slots"]):
                outcome = infer(lesson)
                self.assertEqual((outcome["status"], outcome["testedCandidates"]), (0, count))
                self.assertEqual(outcome["candidates"][0]["action"], action)
        cancellation = single_lesson("opaque {0}", 0, (1,), [[1_000_000, 1_000_000, -1_000_000]], 1_000_000)
        self.assertEqual(infer(cancellation)["candidates"][0]["action"], 13)

    def test_all_examples_validated_before_candidate_short_circuit(self):
        lesson = fixture_course()["lessons"][0]
        lesson["examples"][0]["expected"] = value_document(99)
        lesson["examples"][3]["inputs"][0]["scalar"] = 1_000_001
        with self.assertRaises(ValueError):
            infer(lesson)

    def test_inference_one_to_four_course_exactly_four_and_forty(self):
        for count in range(1, 5):
            lesson = fixture_course()["lessons"][0]
            lesson["examples"] = lesson["examples"][:count]
            self.assertIn(infer(lesson)["status"], (0, 2))
        for count in (0, 5):
            with self.subTest(count=count), self.assertRaises(ValueError):
                infer(zero_lesson("opaque {0}", count=count))
        for count in (39, 41):
            document = fixture_course()
            document["lessons"] = (document["lessons"] * 2)[:count]
            with self.subTest(lessons=count), self.assertRaises(ValueError):
                learn(document)
        document = fixture_course()
        document["lessons"][0]["examples"].pop()
        with self.assertRaises(ValueError):
            learn(document)

    def test_no_semantic_coverage_filter_or_automatic_replacement(self):
        lessons = []
        for index in range(40):
            pattern = f"opaque {chr(97 + index // 26)}{chr(97 + index % 26)} {{0}}"
            lessons.append(fixture_lesson(legacy.rule(pattern, 0, 0, (0,), 0)))
        outcomes, rules, counts = learn({"schemaVersion": 2, "lessons": lessons})
        self.assertEqual(counts, {"accepted": 40, "unknown": 0, "ambiguous": 0})
        self.assertEqual({rule["action"] for rule in rules}, {0})
        lessons[0] = zero_lesson(lessons[0]["pattern"])
        for example in lessons[1]["examples"]:
            example["expected"] = value_document(99)
        outcomes, rules, counts = learn({"schemaVersion": 2, "lessons": lessons})
        self.assertEqual(counts, {"accepted": 38, "unknown": 1, "ambiguous": 1})
        self.assertEqual([item["status"] for item in outcomes[:2]], [2, 1])
        self.assertEqual(len(rules), 38)

    def test_no_input_mutation_and_deep_result_copies(self):
        document = fixture_course()
        before = copy.deepcopy(document)
        outcomes, rules, _ = learn(document)
        self.assertEqual(document, before)
        rules_before = copy.deepcopy(rules)
        document["lessons"][0]["slots"][0] = 1
        document["lessons"][16]["examples"][0]["inputs"][0]["items"][0] = 999
        outcomes[0]["candidates"][0]["slots"][0] = 1
        self.assertEqual(rules, rules_before)
        self.assertEqual(before["lessons"][16]["examples"][0]["inputs"][0]["items"][0], -3)

    def test_duplicate_shape_rejected_but_overloaded_surface_accepted(self):
        document = fixture_course()
        self.assertEqual(len(read_course(document)), 40)
        document["lessons"][1] = copy.deepcopy(document["lessons"][0])
        with self.assertRaises(ValueError):
            read_course(document)

    def test_schema_numeric_integer_contract(self):
        document = fixture_course()
        document["schemaVersion"] = 2.0
        document["lessons"][0]["type"] = 0.0
        document["lessons"][0]["slots"] = [0.0]
        document["lessons"][0]["examples"][0]["inputs"][0]["scalar"] = -3.0
        self.assertEqual(learn(document)[2]["accepted"], 40)
        for value in (True, 2.5, "2", math.inf, math.nan):
            malformed = fixture_course()
            malformed["schemaVersion"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                read_course(malformed)

    def test_schema2_malformed_corpus_and_semantic_label_leakage(self):
        for label, text in malformed_courses().items():
            with self.subTest(case=label), self.assertRaises(ValueError):
                def pairs(items):
                    document = {}
                    for name, value in items:
                        require(name not in document, "duplicate JSON field")
                        document[name] = value
                    return document
                document = json.loads(text, object_pairs_hook=pairs,
                                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
                read_course(document)

    def test_demonstrations_use_inferred_rules_and_fixed_parser_ast(self):
        _, rules, _ = learn(fixture_course())
        lookup = demonstrations(rules)
        self.assertEqual(len(lookup), 40)
        self.assertEqual(lookup[8], ("subtract x from y", legacy.expression(4, legacy.Y, legacy.X)))
        for _, text, _, expected in legacy.TASKS:
            status, tree = legacy.parse(rules, text)
            self.assertEqual((status, tree), (1, None) if expected is None else (0, expected))
        self.assertEqual(legacy.memorize(lookup, "subtract y from x"), (1, None))
        self.assertEqual(legacy.memorize(lookup, "subtract x from y"), (0, legacy.expression(4, legacy.Y, legacy.X)))
        source = "def solve(x,y,values):\n    n0 = y\n    n1 = x\n    n2 = (n0 - n1)\n    return n2\n"
        function = legacy.restricted_function(source, legacy.expression(4, legacy.Y, legacy.X))
        self.assertEqual(function(7, 2, []), -5)
        with self.assertRaises(ValueError):
            legacy.restricted_function("import os\n" + source, legacy.expression(4, legacy.Y, legacy.X))
        document = fixture_course()
        document["lessons"][0] = zero_lesson("negate {0}")
        for example in document["lessons"][1]["examples"]:
            example["expected"] = value_document(99)
        _, rules, _ = learn(document)
        lookup = demonstrations(rules)
        self.assertEqual(len(lookup), 38)
        self.assertNotIn("negate x", {text for text, _ in lookup})
        self.assertNotIn("reverse sign of x", {text for text, _ in lookup})


class RequirementInductionTests(legacy.RequirementLearningTests):
    @classmethod
    def setUpClass(cls):
        if ARTIFACTS is None:
            raise unittest.SkipTest("native artifacts not requested; use --artifacts --config --exe")
        cls.config = legacy.load_json(CONFIG)
        cls.report = legacy.load_json(ARTIFACTS / "results.json")
        cls.lessons = read_course(legacy.load_json(ARTIFACTS / "course.json"))
        cls.outcomes, cls.rules, cls.induction = learn({"schemaVersion": 2, "lessons": cls.lessons})
        cls.examples = demonstrations(cls.rules)
        cls.saved = legacy.checkpoint(legacy.load_json(ARTIFACTS / "student.json"))
        cls.predictions = {text: legacy.parse(cls.rules, text) for _, text, _, _ in legacy.TASKS}

    def test_course_checkpoint_protocol_and_exact_overlap(self):
        fields(self.config, {"schemaVersion", "host", "port", "path", "model", "timeoutMs", "apiKeyEnvironment", "curriculumPath"},
               "requirement induction config")
        legacy.schema(self.config, "requirement induction config")
        integer(self.config["port"], "port", 1, 65535)
        integer(self.config["timeoutMs"], "timeoutMs", 1)
        for name in ("host", "path", "model", "apiKeyEnvironment", "curriculumPath"):
            self.assertIsInstance(self.config[name], str, name)
        fields(self.report, REPORT_FIELDS, "induction report")
        legacy.schema(self.report, "induction report")
        self.assertEqual(self.report["experiment"], "example-induced-requirement-learning-v1")
        self.assertEqual(self.report["checkpointScope"], "inference-only")
        self.assertIs(self.report["trainingResumeSupported"], False)
        self.assertEqual(self.report["learningProtocol"], "finite-primitive-induction-from-input-output")
        self.assertEqual(self.report["memorizationProtocol"], "exact-sentence-lookup-from-inferred-rules")
        self.assertEqual(integer(self.report["lessonCount"], "lessonCount"), 40)
        self.assertEqual(integer(self.report["ruleCount"], "ruleCount"), len(self.rules))
        self.assertEqual(integer(self.report["demonstrationCount"], "demonstrationCount"), len(self.examples))
        descriptions = {text for text, _ in self.examples}
        overlap = sum(legacy.normalize(text) in descriptions for _, text, _, _ in legacy.TASKS)
        self.assertEqual(integer(self.report["exactOverlap"], "exactOverlap"), overlap)
        self.assertEqual([legacy.signature(rule) for rule in self.saved], [legacy.signature(rule) for rule in self.rules])
        trace = self.report["induction"]
        fields(trace, {"accepted", "unknown", "ambiguous", "outcomes"}, "induction summary")
        for name in ("accepted", "unknown", "ambiguous"):
            self.assertEqual(integer(trace[name], f"induction.{name}", 0, 40), self.induction[name])
        self.assertIsInstance(trace["outcomes"], list)
        self.assertEqual(len(trace["outcomes"]), 40)
        for actual, expected in zip(trace["outcomes"], self.outcomes):
            with self.subTest(pattern=expected["pattern"], kind=expected["type"], slots=expected["slots"]):
                fields(actual, OUTCOME_FIELDS, "induction outcome")
                integer(actual["type"], "outcome.type", 0, 1)
                integer(actual["status"], "outcome.status", 0, 2)
                integer(actual["testedCandidates"], "outcome.testedCandidates", 1, 6)
                self.assertIsInstance(actual["slots"], list)
                for slot in actual["slots"]:
                    integer(slot, "outcome.slot", 0, 1)
                self.assertIsInstance(actual["candidates"], list)
                for rule in actual["candidates"]:
                    legacy.validate_rule(rule)
                self.assertEqual(actual, expected)
        raw = legacy.load_json(ARTIFACTS / "course-raw.json")
        self.assertEqual(read_course(raw), self.lessons, "normalized course differs from validated IO teacher data")

    def test_native_checks_keep_legacy_gradient_and_fixed_replay(self):
        super().test_native_checks_keep_legacy_gradient_and_fixed_replay()
        traces = []
        for variant in ("development", "release"):
            document = legacy.load_json(ARTIFACTS / f"selftest-{variant}.json")
            trace = document.get("requirementInduction")
            fields(trace, {"schemaVersion", "passed", *NATIVE_CHECKS}, "native induction checks")
            legacy.schema(trace, "native induction checks")
            self.assertIs(trace["passed"], True)
            for name in NATIVE_CHECKS:
                self.assertIs(trace[name], True, name)
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release induction checks diverged")

    def test_malformed_checkpoint_exit_one_without_output(self):
        valid = legacy.checkpoint_document(fixture_rules())
        cases = {"truncated": "{", "not-object": "[]"}
        changes = {"schemaVersion": (2, True, 1.5), "architecture": ("unsupported", None),
                   "trainingResumeSupported": (True, "false"),
                   "rules": (None, {}, [None], valid["rules"] * 3, [valid["rules"][0], valid["rules"][0]])}
        for name, values in changes.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(valid)
                malformed[name] = value
                with self.assertRaises(ValueError):
                    legacy.checkpoint(malformed)
                cases[f"invalid-{name}-{index}"] = json.dumps(malformed)
        for name in sorted(legacy.CHECKPOINT_FIELDS):
            malformed = copy.deepcopy(valid)
            del malformed[name]
            cases[f"missing-{name}"] = json.dumps(malformed)
        malformed = copy.deepcopy(valid)
        malformed["trainingHistory"] = []
        cases["extra-history"] = json.dumps(malformed)
        invalid_rules = []
        for field, values in {"action": (True, 15, -5, 0.5), "type": (True, 2), "slots": (None, [True], [2]),
                              "left": (True, 2), "right": (True, 2),
                              "pattern": (None, "", "{0}", "bad {2}", "bad!", "word " * 25, "negate {0} {0}")}.items():
            for value in values:
                malformed_rule = copy.deepcopy(valid["rules"][0])
                malformed_rule[field] = value
                invalid_rules.append(malformed_rule)
        for field in sorted(legacy.RULE_FIELDS):
            malformed_rule = copy.deepcopy(valid["rules"][0])
            del malformed_rule[field]
            invalid_rules.append(malformed_rule)
        invalid_rules.extend([
            {"pattern": "add {1} and {0}", "action": 3, "type": 0, "slots": [0, 0], "left": 0, "right": 1},
            {"pattern": "add {0} and {1}", "action": 3, "type": 0, "slots": [0, 0], "left": 0, "right": 0},
            {"pattern": "x", "action": -1, "type": 1, "slots": [], "left": -1, "right": -1},
            {"pattern": "return {0}", "action": -4, "type": 0, "slots": [1], "left": 0, "right": -1},
            {**copy.deepcopy(valid["rules"][0]), "confidence": 1}])
        for index, malformed_rule in enumerate(invalid_rules):
            malformed = copy.deepcopy(valid)
            malformed["rules"][-1] = malformed_rule
            with self.assertRaises(ValueError):
                legacy.checkpoint(malformed)
            cases[f"invalid-rule-{index}"] = json.dumps(malformed)
        serialized = json.dumps(valid)
        cases["duplicate-root-field"] = serialized.replace('"schemaVersion": 1', '"schemaVersion": 1, "schemaVersion": 1', 1)
        cases["duplicate-rule-field"] = serialized.replace('"action": 0', '"action": 0, "action": 0', 1)
        for literal in ("NaN", "1e999", "-1e999"):
            cases[f"nonfinite-{literal}"] = serialized.replace('"action": 0', f'"action": {literal}', 1)
        with tempfile.TemporaryDirectory(prefix="induction malformed checkpoints ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, text in cases.items():
                model, request, output = (directory / f"{label} {name}.json" for name in ("model", "request", "output"))
                model.write_text(text, encoding="utf-8")
                request.write_text(json.dumps({"schemaVersion": 1, "text": "sum of values"}), encoding="utf-8")
                with self.subTest(case=label), self.generated(model, request, output, f"induction-{label}", malformed=True):
                    pass

    def run_local_course(self, directory, label, text, malformed=False):
        case = directory / label
        case.mkdir()
        course, plan, output = case / "input course.json", case / "plan.json", case / "output"
        course.write_text(text, encoding="utf-8")
        configuration = copy.deepcopy(self.config)
        configuration.update(curriculumPath=str(course.resolve()), apiKeyEnvironment="")
        plan.write_text(json.dumps(configuration), encoding="utf-8")
        output.mkdir()
        command = [str(EXE), "requirement-induction", str(plan), str(output)]
        before_course, before_plan = course.read_bytes(), plan.read_bytes()
        result = None
        try:
            result = subprocess.run(command, cwd=EXE.parent, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60, check=False)
            diagnostics = result.stdout + "\n" + result.stderr
            self.assertNotIn("memory leak detected", diagnostics.casefold(), label)
            self.assertEqual(result.returncode, 1 if malformed else 0, diagnostics)
            self.assertEqual(course.read_bytes(), before_course, label)
            self.assertEqual(plan.read_bytes(), before_plan, label)
            if malformed:
                self.assertIn("ERROR:", diagnostics, label)
                self.assertFalse((output / "results.json").exists(), label)
                self.assertFalse((output / "student.json").exists(), label)
                return None
            for name in ("results.json", "student.json", "course.json", "course-raw.json"):
                path = output / name
                self.assertTrue(path.is_file() and path.stat().st_size > 0, f"{label}/{name}")
            return output
        except Exception as error:
            evidence = ARTIFACTS / "python-failures" / f"course-{label}"
            evidence.mkdir(parents=True, exist_ok=True)
            for path in (course, plan, *(output / name for name in ("results.json", "student.json", "course.json", "course-raw.json"))):
                if path.is_file():
                    shutil.copyfile(path, evidence / path.name)
            for name in ("stdout", "stderr"):
                stream = getattr(result, name, "") if result is not None else getattr(error, name, "")
                if isinstance(stream, bytes):
                    stream = stream.decode("utf-8", errors="replace")
                (evidence / f"{name}.log").write_text(stream or "<empty>\n", encoding="utf-8")
            (evidence / "command.json").write_text(json.dumps({"command": command,
                "returncode": result.returncode if result is not None else None, "error": str(error)}, indent=2), encoding="utf-8")
            raise

    def test_schema2_malformed_course_action_leakage_rejected_without_results(self):
        with tempfile.TemporaryDirectory(prefix="induction malformed courses ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, text in malformed_courses().items():
                with self.subTest(case=label):
                    self.run_local_course(directory, label, text, malformed=True)

    def test_frozen_fixture_course_cli_and_withheld_unknown_ambiguity(self):
        variants = {"frozen-unique": fixture_course(), "withheld": fixture_course(), "no-coverage": fixture_course()}
        variants["withheld"]["lessons"][0] = zero_lesson("negate {0}")
        for example in variants["withheld"]["lessons"][1]["examples"]:
            example["expected"] = value_document(99)
        for index in range(40):
            pattern = f"opaque {chr(97 + index // 26)}{chr(97 + index % 26)} {{0}}"
            variants["no-coverage"]["lessons"][index] = fixture_lesson(legacy.rule(pattern, 0, 0, (0,), 0))
        with tempfile.TemporaryDirectory(prefix="induction frozen courses ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, course in variants.items():
                expected_outcomes, expected_rules, expected_counts = learn(course)
                with self.subTest(case=label):
                    output = self.run_local_course(directory, label, json.dumps(course))
                    # Reuse the same full report/AST/312-case verifier on every preregistered local fixture.
                    saved = {name: getattr(self, name) for name in ("report", "lessons", "outcomes", "rules", "induction", "examples", "saved", "predictions")}
                    try:
                        self.report = legacy.load_json(output / "results.json")
                        self.lessons = read_course(legacy.load_json(output / "course.json"))
                        self.outcomes, self.rules, self.induction = expected_outcomes, expected_rules, expected_counts
                        self.examples = demonstrations(expected_rules)
                        self.saved = legacy.checkpoint(legacy.load_json(output / "student.json"))
                        self.predictions = {text: legacy.parse(expected_rules, text) for _, text, _, _ in legacy.TASKS}
                        fields(self.report, REPORT_FIELDS, "fixture report")
                        self.assertEqual(self.report["induction"], {**expected_counts, "outcomes": expected_outcomes})
                        self.assertEqual([legacy.signature(rule) for rule in self.saved], [legacy.signature(rule) for rule in expected_rules])
                        self.assertEqual(self.lessons, course["lessons"])
                        self.assertEqual(self.report["ruleCount"], len(expected_rules))
                        self.assertEqual(self.report["demonstrationCount"], len(expected_rules))
                        self.test_empty_memorization_and_learned_all_metrics()
                        if label == "withheld":
                            self.assertEqual(expected_counts, {"accepted": 38, "unknown": 1, "ambiguous": 1})
                            self.assertEqual(self.predictions["negate x"], (1, None))
                    finally:
                        for name, value in saved.items():
                            setattr(self, name, value)


def main():
    global ARTIFACTS, CONFIG, EXE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run only independent Python checks; no native calls")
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
        legacy.ARTIFACTS, legacy.CONFIG, legacy.EXE = ARTIFACTS, CONFIG, EXE
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite((loader.loadTestsFromTestCase(legacy.IndependentGrammarTests),
                               loader.loadTestsFromTestCase(IndependentInductionTests)))
    if not arguments.self_test:
        suite.addTests(loader.loadTestsFromTestCase(RequirementInductionTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
