"""Independent requirement-learning verification; run Python -I -B with --artifacts --config --exe."""

import argparse
import ast
import copy
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

sys.dont_write_bytecode = True
ARTIFACTS = CONFIG = EXE = None
LIMIT, WORK_LIMIT, NODE_LIMIT, RULE_LIMIT = 1_000_000, 200_000, 64, 96
RULE_FIELDS = {"pattern", "action", "type", "slots", "left", "right"}
CHECKPOINT_FIELDS = {"schemaVersion", "architecture", "rules", "trainingResumeSupported"}
REPORT_FIELDS = {"schemaVersion", "experiment", "checkpointScope", "trainingResumeSupported", "learningProtocol",
                 "ruleCount", "demonstrationCount", "exactOverlap", "baseline", "memorization", "learned"}
METRICS = ("atomicTasks", "atomicCorrect", "compositeTasks", "compositeCorrect", "rejectionTasks", "rejectionCorrect",
           "accepted", "unknown", "ambiguous", "budget", "behaviorCases", "behaviorPassed")
TASK_FIELDS = {"id", "text", "expectedKey", "key", "source", "kind", "status", "work", "ruleCount", "cases", "passed",
               "structureCorrect"}
GENERATED_FIELDS = {"schemaVersion", "architecture", "status", "key", "work", "ruleCount", "source"}
NATIVE_CHECKS = ("ruleValidationChecked", "courseValidationChecked", "wordOrderChecked", "slotBindingChecked",
                 "nestedCompositionChecked", "unknownRejectedChecked", "typeRejectedChecked", "ambiguityRejectedChecked",
                 "noRootShortcutChecked", "copiesChecked", "restoreAtomicityChecked", "budgetsChecked",
                 "programReferencesChecked", "programExecutionChecked", "programSourceChecked", "heldoutReadOnlyChecked",
                 "demonstrationsChecked")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, name, minimum=0, maximum=None):
    # JSON numbers may use decimal/exponent notation; bool is not a number in the native contract.
    require((type(value) is int or (type(value) is float and math.isfinite(value) and value.is_integer()))
            and value >= minimum and (maximum is None or value <= maximum),
            f"{name}: expected integer in [{minimum}, {maximum}], got {value!r}")
    return int(value)


def fields(document, expected, name):
    require(type(document) is dict and set(document) == set(expected), f"{name}: unexpected fields")


def schema(document, name):
    require(integer(document.get("schemaVersion"), f"{name}.schemaVersion") == 1, f"{name}: unsupported schema")


def load_json(path):
    def pairs(items):
        result = {}
        for name, value in items:
            require(name not in result, f"{path}: duplicate JSON field {name}")
            result[name] = value
        return result

    def constant(value):
        raise ValueError(f"{path}: nonfinite JSON constant {value}")

    document = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=pairs, parse_constant=constant)
    require(type(document) is dict, f"{path}: expected JSON object")
    return document


def tokens(text, allow_empty=False):
    require(type(text) is str and len(text.encode("utf-8")) <= 1024, "requirement exceeds 1024 bytes")
    # ASCII-only conversion cannot turn Unicode lookalikes into legal English words.
    normalized = text.strip(" \t\r\n").translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))
    if normalized.endswith("."):
        normalized = normalized[:-1].strip(" \t\r\n")
    words = tuple(re.split(r"[ \t\r\n]+", normalized)) if normalized else ()
    require(len(words) <= 96, "requirement exceeds 96 tokens")
    require(allow_empty or bool(words), "requirement must contain words")
    require(all(re.fullmatch(r"[a-z]+|\{[01]\}", word) for word in words), "requirement must use ASCII words or placeholders")
    return words


def normalize(text, allow_empty=False):
    return " ".join(tokens(text, allow_empty))


def checked_value(value):
    if type(value) is int:
        return integer(value, "program integer", -LIMIT, LIMIT)
    require(type(value) is list and len(value) <= 64, "program value must be an integer or at most 64 integers")
    return [integer(item, "program list item", -LIMIT, LIMIT) for item in value]


def value_type(value):
    checked_value(value)
    return 0 if type(value) is int else 1


def read_value(document):
    require(type(document) is dict, "course value must be an object")
    kind = integer(document.get("type"), "value.type", 0, 1)
    if kind == 0:
        fields(document, {"type", "scalar"}, "integer value")
        return integer(document["scalar"], "value.scalar", -LIMIT, LIMIT)
    fields(document, {"type", "items"}, "sequence value")
    require(type(document["items"]) is list, "sequence items must be an array")
    return checked_value(document["items"])


def action_types(action):
    integer(action, "action", 0, 14)
    if action < 3:
        return (0,), 0
    if action < 8:
        return (0, 0), 0
    return (1,), 1 if action < 13 else 0


def apply_action(action, left, right=None):
    """Bounded semantics independent of Zan operations, generated source, and reported labels."""
    inputs, _ = action_types(action)
    require(value_type(left) == inputs[0], "wrong left operand type")
    if len(inputs) == 2:
        require(value_type(right) == 0, "binary integer operand required")
        if action == 3:
            result = left + right
        elif action == 4:
            result = left - right
        elif action == 5:
            result = left * right
        elif action == 6:
            result = min(left, right)
        else:
            result = max(left, right)
    else:
        require(right is None, "unary action cannot bind a right operand")
        if action == 0:
            result = -left
        elif action == 1:
            result = abs(left)
        elif action == 2:
            result = left * left
        elif action == 8:
            result = [-item for item in left]
        elif action == 9:
            result = [abs(item) for item in left]
        elif action == 10:
            result = [item * item for item in left]
        elif action == 11:
            result = [item for item in left if item > 0]
        elif action == 12:
            result = [item for item in left if item >= 0]
        elif action == 13:
            result = sum(left)
        else:
            result = len(left)
    return checked_value(result)


def validate_rule(rule):
    fields(rule, RULE_FIELDS, "grammar rule")
    pattern = rule["pattern"]
    words = tokens(pattern)
    require(pattern == " ".join(words) and len(words) <= 24, "grammar pattern must be normalized and at most 24 tokens")
    action = integer(rule["action"], "rule.action", -4, 14)
    output = integer(rule["type"], "rule.type", 0, 1)
    slots = rule["slots"]
    require(type(slots) is list and len(slots) <= 2, "grammar requires at most two slots")
    for slot in slots:
        integer(slot, "slot.type", 0, 1)
    placeholders = [word for word in words if word.startswith("{")]
    require(placeholders == [f"{{{index}}}" for index in range(len(slots))], "grammar slots must appear once in order")
    require(len(words) > len(slots), "grammar requires a literal")
    left = integer(rule["left"], "rule.left", -1, 1)
    right = integer(rule["right"], "rule.right", -1, 1)
    if -3 <= action <= -1:
        require(not slots and left == right == -1 and output == (1 if action == -3 else 0), "invalid leaf grammar")
    elif action == -4:
        require(slots == [output] and left == 0 and right == -1, "invalid identity grammar")
    else:
        inputs, expected_output = action_types(action)
        require(tuple(slots) == inputs and output == expected_output, "grammar operation type mismatch")
        if len(slots) == 2:
            require({left, right} == {0, 1}, "binary rule must bind both slots once")
        else:
            require(left == 0 and right == -1, "unary rule must bind its only slot")
    return rule


def signature(rule):
    return (rule["pattern"], rule["action"], rule["type"], tuple(rule["slots"]), rule["left"], rule["right"])


def expression(action, left=None, right=None):
    if -3 <= action <= -1:
        require(left is None and right is None, "leaf has no operands")
        return (action,)
    if action == -4:
        require(left is not None and right is None, "identity requires one operand")
        return left
    inputs, _ = action_types(action)
    require(left is not None and expression_type(left) == inputs[0], "expression left type mismatch")
    if len(inputs) == 2:
        require(right is not None and expression_type(right) == inputs[1], "expression right type mismatch")
        return action, left, right
    require(right is None, "unary expression cannot bind right")
    return action, left


def expression_type(tree):
    action = tree[0]
    return (1 if action == -3 else 0) if action < 0 else action_types(action)[1]


def key(tree):
    if tree is None:
        return ""
    if tree[0] < 0:
        return {-1: "x", -2: "y", -3: "values"}[tree[0]]
    return str(tree[0]) + "(" + ",".join(key(child) for child in tree[1:]) + ")"


def node_count(tree):
    return 1 + sum(node_count(child) for child in tree[1:])


def execute(tree, x, y, values):
    action = tree[0]
    if action < 0:
        return checked_value({-1: x, -2: y, -3: values}[action])
    operands = [execute(child, x, y, values) for child in tree[1:]]
    return apply_action(action, *operands)


def bind(rule, operands):
    if -3 <= rule["action"] <= -1:
        return expression(rule["action"])
    left = operands[rule["left"]]
    right = operands[rule["right"]] if rule["right"] >= 0 else None
    return expression(rule["action"], left, right)


def read_course(document):
    fields(document, {"schemaVersion", "lessons"}, "course")
    schema(document, "course")
    lessons = document["lessons"]
    require(type(lessons) is list and len(lessons) == 40, "course requires forty rules")
    counts, seen, identities = Counter(), set(), Counter()
    canonical = ("negate {0}", "absolute value of {0}", "square of {0}", "add {0} and {1}",
                 "subtract {0} from {1}", "multiply {0} and {1}", "minimum of {0} and {1}",
                 "maximum of {0} and {1}", "negate {0}", "absolute value of {0}", "square of {0}",
                 "positive items of {0}", "nonnegative items of {0}", "sum of {0}", "count of {0}")
    covered, identity_patterns = set(), set()
    for lesson in lessons:
        fields(lesson, {"rule", "examples"}, "lesson")
        rule = validate_rule(lesson["rule"])
        require(signature(rule) not in seen, "course repeats an exact rule")
        seen.add(signature(rule))
        counts[rule["action"]] += 1
        action = rule["action"]
        if action == -4:
            identities[rule["type"]] += 1
            identity_patterns.add((rule["type"], rule["pattern"]))
        else:
            expected_pattern = {-1: "x", -2: "y", -3: "values"}[action] if action < 0 else canonical[action]
            if rule["pattern"] == expected_pattern:
                require(action != 4 or (rule["left"], rule["right"]) == (1, 0), "canonical subtraction binding mismatch")
                covered.add(action)
        examples = lesson["examples"]
        require(type(examples) is list and len(examples) == 2, "rule requires exactly two validated examples")
        for demonstration in examples:
            fields(demonstration, {"inputs", "expected"}, "example")
            require(type(demonstration["inputs"]) is list, "example inputs must be an array")
            operands = [read_value(value) for value in demonstration["inputs"]]
            expected = read_value(demonstration["expected"])
            if -3 <= rule["action"] <= -1:
                require(tuple(map(value_type, operands)) == (0, 0, 1), "leaf example must supply x, y, values")
                actual = operands[-rule["action"] - 1]
            else:
                require(tuple(map(value_type, operands)) == tuple(rule["slots"]), "example slot types or arity differ")
                left = operands[rule["left"]]
                right = operands[rule["right"]] if rule["right"] >= 0 else None
                actual = left if rule["action"] == -4 else apply_action(rule["action"], left, right)
            require(type(actual) is type(expected) and actual == expected, "example contradicts supervised rule")
    require(counts == Counter({**{action: 2 for action in range(-3, 15)}, -4: 4}), "course action coverage differs")
    require(identities == Counter({0: 2, 1: 2}), "course requires two identity rules per type")
    require(covered == set(range(-3, 15)), "course is missing a canonical primitive")
    require(identity_patterns == {(kind, pattern) for kind in (0, 1) for pattern in ("return {0}", "compute {0}")},
            "course is missing a canonical identity phrasing")
    return lessons


def learned_rules(lessons):
    # Exact pattern plus semantic signature is the only deduplication key; conflicts stay present.
    result, seen = [], set()
    for lesson in lessons:
        rule = lesson["rule"]
        if signature(rule) not in seen:
            seen.add(signature(rule))
            result.append(copy.deepcopy(rule))
    return result


def demonstrations(lessons):
    result = []
    for lesson in lessons:
        rule = lesson["rule"]
        operands = [expression(-3 if kind == 1 else (-1 if index == 0 else -2))
                    for index, kind in enumerate(rule["slots"])]
        text = rule["pattern"]
        for index, operand in enumerate(operands):
            text = text.replace(f"{{{index}}}", key(operand))
        result.append((normalize(text), bind(rule, operands)))
    return result


def checkpoint(document):
    fields(document, CHECKPOINT_FIELDS, "grammar checkpoint")
    schema(document, "grammar checkpoint")
    require(document["architecture"] == "typed-compositional-grammar-v1", "unsupported grammar architecture")
    require(document["trainingResumeSupported"] is False, "grammar checkpoint must be inference-only")
    rules = document["rules"]
    require(type(rules) is list and len(rules) <= RULE_LIMIT, "grammar checkpoint rule budget exceeded")
    seen = set()
    for rule in rules:
        validate_rule(rule)
        require(signature(rule) not in seen, "checkpoint repeats an exact rule")
        seen.add(signature(rule))
    return rules


def checkpoint_document(rules):
    return {"schemaVersion": 1, "architecture": "typed-compositional-grammar-v1", "rules": copy.deepcopy(rules),
            "trainingResumeSupported": False}


def parse(rules, text):
    """Top-down typed span enumeration, independent of the native increasing-span chart.

    Every placeholder consumes a nonempty proper subspan because each rule has a literal.
    Full expressions are retained here instead of the native two-expression chart cap.
    This oracle covers the fixed evaluation grid; native work counters are checked as bounds.
    """
    words = tokens(text)
    compiled = [(rule, tokens(rule["pattern"])) for rule in rules]
    overflow = [False]

    @lru_cache(maxsize=None)
    def span(start, end, kind):
        candidates = {}
        for rule, pattern in compiled:
            if rule["type"] != kind or len(pattern) > end - start:
                continue

            def match(part, cursor, operands):
                if part == len(pattern):
                    if cursor == end:
                        tree = bind(rule, operands)
                        if node_count(tree) > NODE_LIMIT:
                            overflow[0] = True
                        else:
                            candidates[key(tree)] = tree
                    return
                word = pattern[part]
                if not word.startswith("{"):
                    if cursor < end and words[cursor] == word:
                        match(part + 1, cursor + 1, operands)
                    return
                slot = int(word[1])
                # Reserve at least one token for each remaining pattern component.
                stop = end - (len(pattern) - part - 1)
                for boundary in range(cursor + 1, stop + 1):
                    if boundary - cursor >= end - start:
                        continue
                    for child in span(cursor, boundary, rule["slots"][slot]):
                        match(part + 1, boundary, (*operands, child))

            match(0, start, ())
        return tuple(candidates.values())

    roots = {}
    if words:
        for kind in (0, 1):
            roots.update((key(tree), tree) for tree in span(0, len(words), kind))
    if overflow[0]:
        return 3, None
    if len(roots) > 1:
        return 2, None
    return (0, next(iter(roots.values()))) if roots else (1, None)


def memorize(examples, text):
    normalized = normalize(text)
    choices = {key(tree): tree for description, tree in examples if description == normalized}
    if len(choices) > 1:
        return 2, None
    return (0, next(iter(choices.values()))) if choices else (1, None)


X, Y, VALUES = expression(-1), expression(-2), expression(-3)


def fixture_tasks():
    # Frozen from the preregistered task definitions before the real teacher course is read.
    atomic = (
        ("negate x", expression(0, X)), ("absolute value of x", expression(1, X)), ("square of x", expression(2, X)),
        ("add x and y", expression(3, X, Y)), ("subtract y from x", expression(4, X, Y)),
        ("multiply x and y", expression(5, X, Y)), ("minimum of x and y", expression(6, X, Y)),
        ("maximum of x and y", expression(7, X, Y)), ("negate values", expression(8, VALUES)),
        ("absolute value of values", expression(9, VALUES)), ("square of values", expression(10, VALUES)),
        ("positive items of values", expression(11, VALUES)), ("nonnegative items of values", expression(12, VALUES)),
        ("sum of values", expression(13, VALUES)), ("count of values", expression(14, VALUES)),
    )
    compositions = (
        ("return negate subtract x from y", expression(0, expression(4, Y, X))),
        ("return negate subtract y from x", expression(0, expression(4, X, Y))),
        ("square of sum of values", expression(2, expression(13, VALUES))),
        ("sum of square of values", expression(13, expression(10, VALUES))),
        ("absolute value of sum of values", expression(1, expression(13, VALUES))),
        ("sum of absolute value of values", expression(13, expression(9, VALUES))),
        ("return positive items of negate values", expression(11, expression(8, VALUES))),
        ("return negate positive items of values", expression(8, expression(11, VALUES))),
        ("compute nonnegative items of negate values", expression(12, expression(8, VALUES))),
        ("compute negate nonnegative items of values", expression(8, expression(12, VALUES))),
        ("subtract sum of values from square of x", expression(4, expression(2, X), expression(13, VALUES))),
        ("subtract square of x from sum of values", expression(4, expression(13, VALUES), expression(2, X))),
        ("compute subtract x from subtract y from sum of values", expression(4, expression(4, expression(13, VALUES), Y), X)),
        ("compute subtract subtract x from y from sum of values", expression(4, expression(13, VALUES), expression(4, Y, X))),
        ("square of add x and y", expression(2, expression(3, X, Y))),
        ("add square of x and y", expression(3, expression(2, X), Y)),
        ("absolute value of subtract x from y", expression(1, expression(4, Y, X))),
        ("subtract absolute value of x from y", expression(4, Y, expression(1, X))),
        ("sum of positive items of square of values", expression(13, expression(11, expression(10, VALUES)))),
        ("sum of square of positive items of values", expression(13, expression(10, expression(11, VALUES)))),
        ("count of positive items of negate values", expression(14, expression(11, expression(8, VALUES)))),
        ("count of negate positive items of values", expression(14, expression(8, expression(11, VALUES)))),
        ("maximum of minimum of x and y and sum of values", expression(7, expression(6, X, Y), expression(13, VALUES))),
        ("minimum of x and maximum of y and sum of values", expression(6, X, expression(7, Y, expression(13, VALUES)))),
    )
    rejected = ("sort values", "sum of x", "subtract values from x", "absolute value of", "add x and values",
                "positive items of y", "multiply x and", "divide x by y")
    tasks = [(f"atomic-{index}", text, 0, tree) for index, (text, tree) in enumerate(atomic)]
    tasks.extend((f"composite-{index // 2:02d}-{'ab'[index % 2]}", text, 1, tree)
                 for index, (text, tree) in enumerate(compositions))
    tasks.extend((f"reject-{index}", text, 2, None) for index, text in enumerate(rejected))
    return tuple(tasks)


TASKS = fixture_tasks()
INPUTS = tuple(zip((-3, -2, 0, 1, 4, 3, -5, 2), (2, -4, 0, -1, 4, 0, 3, -2),
                   ([], [0], [-3, 0, 2, -3, 2], [1, 2, 3], [-1, -2, -3], [0, 0, 0],
                    [5, -5, 1, -1], [2, 2, 2, -2])))


def restricted_function(source, tree):
    """Execute only the AST generated independently from the accepted typed expression."""
    require(type(source) is str and 0 < len(source) <= 20000, "invalid generated Python source")
    lines = ["def solve(x,y,values):"]
    index = [0]

    def emit(current):
        action = current[0]
        children = [emit(child) for child in current[1:]]
        if action < 0:
            result = {-1: "x", -2: "y", -3: "[v for v in values]"}[action]
        else:
            left, right = children[0], children[1] if len(children) > 1 else ""
            result = (f"(-{left})", f"abs({left})", f"({left} * {left})", f"({left} + {right})",
                      f"({left} - {right})", f"({left} * {right})", f"min({left}, {right})", f"max({left}, {right})",
                      f"[-v for v in {left}]", f"[abs(v) for v in {left}]", f"[(v * v) for v in {left}]",
                      f"[v for v in {left} if v > 0]", f"[v for v in {left} if v >= 0]", f"sum({left})", f"len({left})")[action]
        name = f"n{index[0]}"
        index[0] += 1
        lines.append(f"    {name} = {result}")
        return name

    root = emit(tree)
    lines.append(f"    return {root}")
    expected = ast.parse("\n".join(lines) + "\n")
    actual = ast.parse(source)
    require(ast.dump(actual, include_attributes=False) == ast.dump(expected, include_attributes=False),
            "generated Python differs from typed expression bindings")
    namespace = {"__builtins__": {"abs": abs, "min": min, "max": max, "sum": sum, "len": len}}
    exec(compile(actual, "<restricted-requirement-program>", "exec"), namespace)
    return namespace["solve"]


def rule(pattern, action, kind=0, slots=(), left=-1, right=-1):
    return validate_rule({"pattern": pattern, "action": action, "type": kind, "slots": list(slots), "left": left, "right": right})


class IndependentGrammarTests(unittest.TestCase):
    def test_integer_matches_native_json_number_contract(self):
        for literal in ("1", "1.0", "1e0"):
            with self.subTest(literal=literal):
                value = json.loads(literal)
                actual = integer(value, "number", 1, 1)
                self.assertIs(type(actual), int)
                self.assertEqual(actual, 1)
                schema({"schemaVersion": value}, "numeric schema")
        for literal in ("true", "false", "1.5", "NaN", "Infinity", "-Infinity", "1e999", "-1e999",
                        '"1"', "null", "[]", "{}"):
            with self.subTest(literal=literal), self.assertRaises(ValueError):
                integer(json.loads(literal), "number", 0, 2)
        for value in (0, 2):
            with self.subTest(out_of_range=value), self.assertRaises(ValueError):
                integer(value, "number", 1, 1)

    def test_frozen_fixture_shape_and_contrasts(self):
        self.assertEqual(len(TASKS), 47)
        self.assertEqual(Counter(task[2] for task in TASKS), Counter({0: 15, 1: 24, 2: 8}))
        self.assertEqual(len({task[0] for task in TASKS}), 47)
        self.assertEqual(len(INPUTS), 8)
        self.assertNotEqual(key(TASKS[17][3]), key(TASKS[18][3]))
        self.assertEqual(execute(TASKS[17][3], 0, 0, [-3, 2]), 1)
        self.assertEqual(execute(TASKS[18][3], 0, 0, [-3, 2]), 13)

    def test_order_types_and_nested_ambiguity(self):
        rules = [rule("x", -1), rule("y", -2), rule("values", -3, 1),
                 rule("subtract {0} from {1}", 4, 0, (0, 0), 1, 0),
                 rule("square of {0}", 2, 0, (0,), 0), rule("square of {0}", 10, 1, (1,), 0),
                 rule("sum of {0}", 13, 0, (1,), 0)]
        self.assertEqual(parse(rules, "SUBTRACT X FROM Y."), (0, expression(4, Y, X)))
        self.assertEqual(parse(rules, "square of sum of values"), (0, expression(2, expression(13, VALUES))))
        self.assertEqual(parse(rules, "sum of square of values"), (0, expression(13, expression(10, VALUES))))
        self.assertEqual(parse(rules, "sum of x"), (1, None))
        self.assertEqual(parse(rules, "subtract x from subtract y from x"), (0, expression(4, expression(4, X, Y), X)))
        conflicts = rules + [rule("change {0}", 0, 0, (0,), 0), rule("change {0}", 1, 0, (0,), 0)]
        self.assertEqual(parse(conflicts, "square of change x"), (2, None))
        self.assertEqual(parse(rules, "{0}"), (1, None))
        for text in ("", "   "):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse(rules, text)

    def test_full_literal_root_cannot_override_conflicting_parse(self):
        rules = [rule("x", -1), rule("negate x", -2), rule("negate {0}", 0, 0, (0,), 0)]
        self.assertEqual(parse(rules, "negate x"), (2, None))
        rules = [rule("x", -1), rule("return x", -1), rule("return {0}", -4, 0, (0,), 0)]
        self.assertEqual(parse(rules, "return x"), (0, X))
        self.assertEqual(parse([rule("thing", -1), rule("thing", -3, 1)], "thing"), (2, None))
        self.assertEqual(memorize((("x", X), ("x", Y)), "X."), (2, None))

    def test_rule_signature_keeps_conflicting_semantics(self):
        first, second = rule("change {0}", 0, 0, (0,), 0), rule("change {0}", 1, 0, (0,), 0)
        self.assertEqual(learned_rules([{"rule": first}, {"rule": first}, {"rule": second}]), [first, second])
        self.assertEqual(checkpoint(checkpoint_document([first, second])), [first, second])
        with self.assertRaises(ValueError):
            checkpoint(checkpoint_document([first, first]))
        for malformed in ("{0}", "use {1}", "use {0} {0}", "x " * 25):
            with self.subTest(pattern=malformed), self.assertRaises(ValueError):
                rule(malformed.strip(), 0, 0, (0,), 0)


class RequirementLearningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_json(CONFIG)
        cls.report = load_json(ARTIFACTS / "results.json")
        cls.lessons = read_course(load_json(ARTIFACTS / "course.json"))
        cls.rules = learned_rules(cls.lessons)
        cls.examples = demonstrations(cls.lessons)
        cls.saved = checkpoint(load_json(ARTIFACTS / "student.json"))
        cls.predictions = {text: parse(cls.rules, text) for _, text, _, _ in TASKS}

    def assert_accounting(self, document, context):
        integer(document["status"], f"{context}/status", 0, 3)
        integer(document["work"], f"{context}/work", 0, WORK_LIMIT)
        integer(document["ruleCount"], f"{context}/ruleCount", 0)
        require(document["ruleCount"] <= document["work"] + 1, f"{context}: rule attempts exceed work accounting")

    def assert_behavior(self, source, predicted, expected, context):
        function = restricted_function(source, predicted)
        passed = 0
        for x, y, values in INPUTS:
            operands = list(values)
            actual = checked_value(function(x, y, operands))
            self.assertEqual(operands, values, f"{context}: generated Python mutated values")
            reference = execute(predicted, x, y, values)
            self.assertIs(type(actual), type(reference), context)
            self.assertEqual(actual, reference, context)
            if expected is not None:
                target = execute(expected, x, y, values)
                passed += type(actual) is type(target) and actual == target
        return passed

    def test_course_checkpoint_protocol_and_exact_overlap(self):
        fields(self.config, {"schemaVersion", "host", "port", "path", "model", "timeoutMs", "apiKeyEnvironment", "curriculumPath"},
               "requirement config")
        schema(self.config, "requirement config")
        integer(self.config["port"], "port", 1, 65535)
        integer(self.config["timeoutMs"], "timeoutMs", 1)
        for name in ("host", "path", "model", "apiKeyEnvironment", "curriculumPath"):
            self.assertIsInstance(self.config[name], str, name)
        fields(self.report, REPORT_FIELDS, "requirement report")
        schema(self.report, "requirement report")
        self.assertEqual(self.report["experiment"], "typed-compositional-requirement-learning-v1")
        self.assertEqual(self.report["checkpointScope"], "inference-only")
        self.assertIs(self.report["trainingResumeSupported"], False)
        self.assertEqual(self.report["learningProtocol"], "supervised-rules-with-validated-demonstrations")
        self.assertEqual(integer(self.report["ruleCount"], "ruleCount"), len(self.rules))
        self.assertEqual(integer(self.report["demonstrationCount"], "demonstrationCount"), len(self.examples))
        descriptions = {text for text, _ in self.examples}
        overlap = sum(normalize(text) in descriptions for _, text, _, _ in TASKS)
        self.assertEqual(integer(self.report["exactOverlap"], "exactOverlap"), overlap)
        self.assertEqual([signature(item) for item in self.saved], [signature(item) for item in self.rules])
        self.assertEqual(len(self.rules), 40)
        self.assertEqual(len(self.examples), 40)

    def test_empty_memorization_and_learned_all_metrics(self):
        predictors = (("baseline", lambda text: (1, None)),
                      ("memorization", lambda text: memorize(self.examples, text)),
                      ("learned", self.predictions.__getitem__))
        for name, predict in predictors:
            evaluation = self.report[name]
            fields(evaluation, {*METRICS, "tasks"}, name)
            self.assertIsInstance(evaluation["tasks"], list, name)
            self.assertEqual(len(evaluation["tasks"]), 47, name)
            metrics = Counter({field: 0 for field in METRICS})
            for row, (identifier, text, kind, expected) in zip(evaluation["tasks"], TASKS):
                context = f"{name}/{identifier}"
                with self.subTest(context=context):
                    fields(row, TASK_FIELDS, context)
                    self.assertEqual((row["id"], row["text"], row["kind"]), (identifier, text, kind), context)
                    integer(row["kind"], f"{context}/kind", 0, 2)
                    self.assert_accounting(row, context)
                    status, predicted = predict(text)
                    self.assertEqual(row["status"], status, context)
                    self.assertEqual(row["key"], key(predicted), context)
                    self.assertEqual(row["expectedKey"], key(expected), context)
                    correct = status == 1 if kind == 2 else predicted == expected
                    self.assertIs(row["structureCorrect"], correct, context)
                    cases = 0 if kind == 2 else 8
                    self.assertEqual(integer(row["cases"], f"{context}/cases"), cases, context)
                    passed = 0
                    if status == 0:
                        generated_passed = self.assert_behavior(row["source"], predicted, expected, context)
                        passed = generated_passed if kind != 2 else 0
                    else:
                        self.assertEqual(row["source"], "", context)
                    self.assertEqual(integer(row["passed"], f"{context}/passed", 0, cases), passed, context)
                    if name == "baseline":
                        self.assertEqual((row["work"], row["ruleCount"]), (0, 0), context)
                    elif name == "memorization":
                        self.assertEqual((row["work"], row["ruleCount"]), (len(self.examples), 0), context)
                    category = ("atomic", "composite", "rejection")[kind]
                    metrics[category + "Tasks"] += 1
                    metrics[category + "Correct"] += correct
                    metrics[("accepted", "unknown", "ambiguous", "budget")[status]] += 1
                    metrics["behaviorCases"] += cases
                    metrics["behaviorPassed"] += passed
            for field in METRICS:
                self.assertEqual(integer(evaluation[field], f"{name}/{field}"), metrics[field], f"{name}/{field}")
            self.assertEqual(sum(evaluation[field] for field in ("accepted", "unknown", "ambiguous", "budget")), 47)

    def preserve_failure(self, label, command, model, request, output, result, error):
        directory = ARTIFACTS / "python-failures" / re.sub(r"[^a-zA-Z0-9_-]+", "-", label)
        directory.mkdir(parents=True, exist_ok=True)
        for path, name in ((model, "checkpoint.json"), (request, "request.json"), (output, "output.json")):
            if path.is_file():
                shutil.copyfile(path, directory / name)
        for name in ("stdout", "stderr"):
            stream = getattr(result, name, "") if result is not None else getattr(error, name, "")
            if isinstance(stream, bytes):
                stream = stream.decode("utf-8", errors="replace")
            (directory / f"{name}.log").write_text(stream or "<empty>\n", encoding="utf-8")
        (directory / "command.json").write_text(json.dumps({"command": command,
            "returncode": result.returncode if result is not None else None, "error": str(error)}, indent=2), encoding="utf-8")

    @contextmanager
    def generated(self, model, request, output, label, malformed=False):
        command = [str(EXE), "requirement-generate", str(model), str(request), str(output)]
        before_model, before_request = model.read_bytes(), request.read_bytes()
        result = None
        try:
            self.assertFalse(output.exists(), f"{label}: output must start absent")
            result = subprocess.run(command, cwd=EXE.parent, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60, check=False)
            diagnostics = result.stdout + "\n" + result.stderr
            self.assertNotIn("memory leak detected", diagnostics.casefold(), label)
            self.assertEqual(result.returncode, 1 if malformed else 0, diagnostics)
            self.assertEqual(model.read_bytes(), before_model, label)
            self.assertEqual(request.read_bytes(), before_request, label)
            if malformed:
                self.assertIn("ERROR:", diagnostics, label)
                self.assertFalse(output.exists(), label)
                yield None
            else:
                self.assertTrue(output.is_file() and output.stat().st_size > 0, label)
                document = load_json(output)
                fields(document, GENERATED_FIELDS, label)
                schema(document, label)
                self.assertEqual(document["architecture"], "typed-compositional-program-v1", label)
                self.assert_accounting(document, label)
                self.assertIsInstance(document["key"], str, label)
                self.assertIsInstance(document["source"], str, label)
                if document["status"] != 0:
                    self.assertEqual((document["key"], document["source"]), ("", ""), label)
                yield document
        except Exception as error:
            self.preserve_failure(label, command, model, request, output, result, error)
            raise

    def test_checkpoint_cross_process_generate_all_forty_seven_tasks(self):
        original = ARTIFACTS / "student.json"
        original_bytes = original.read_bytes()
        with tempfile.TemporaryDirectory(prefix="requirement restore with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            model = directory / "inference grammar.json"
            shutil.copyfile(original, model)
            for row, (identifier, text, _, expected) in zip(self.report["learned"]["tasks"], TASKS):
                request, output = directory / f"{identifier} request.json", directory / f"{identifier} generated.json"
                request.write_text(json.dumps({"schemaVersion": 1, "text": text}), encoding="utf-8")
                with self.subTest(task=identifier), self.generated(model, request, output, identifier) as document:
                    status, predicted = self.predictions[text]
                    self.assertEqual(document["status"], status, identifier)
                    self.assertEqual(document["key"], key(predicted), identifier)
                    for field in ("status", "key", "work", "ruleCount", "source"):
                        self.assertEqual(document[field], row[field], f"{identifier}/{field}")
                    if status == 0:
                        self.assertEqual(self.assert_behavior(document["source"], predicted, expected, identifier), row["passed"])
            self.assertEqual(original.read_bytes(), original_bytes)

    def test_legal_unknown_ambiguous_and_budget_rejections_exit_zero(self):
        x = rule("x", -1)
        scenarios = [
            ("empty-grammar", [], "x", 1),
            ("placeholder-input", [x], "{0}", 1),
            ("conflicting-operators", [x, rule("change {0}", 0, 0, (0,), 0), rule("change {0}", 1, 0, (0,), 0)], "change x", 2),
            ("literal-root-conflict", [x, rule("negate x", -2), rule("negate {0}", 0, 0, (0,), 0)], "negate x", 2),
            ("two-root-types", [rule("thing", -1), rule("thing", -3, 1)], "thing", 2),
            ("node-budget", [x, rule("n {0}", 0, 0, (0,), 0)], "n " * 64 + "x", 3),
        ]
        alphabet = "abcdefghijklmnopqrstuvwxyz"
        expensive = [x] + [rule("x " * 20 + "label" + alphabet[index // 26] + alphabet[index % 26] + " {0} and {1}",
                                3, 0, (0, 0), 0, 1) for index in range(1, 96)]
        scenarios.append(("work-budget", expensive, " ".join(["x"] * 96), 3))
        with tempfile.TemporaryDirectory(prefix="requirement legal refusal ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, rules, text, status in scenarios:
                model, request, output = (directory / f"{label} {name}.json" for name in ("model", "request", "output"))
                model.write_text(json.dumps(checkpoint_document(rules)), encoding="utf-8")
                request.write_text(json.dumps({"schemaVersion": 1, "text": text}), encoding="utf-8")
                with self.subTest(case=label), self.generated(model, request, output, label) as document:
                    self.assertEqual(document["status"], status, label)
                    self.assertEqual((document["key"], document["source"]), ("", ""), label)

    def test_malformed_checkpoint_exit_one_without_output(self):
        valid = load_json(ARTIFACTS / "student.json")
        cases = {"truncated": "{", "not-object": "[]"}
        changes = {"schemaVersion": (2, True, 1.5), "architecture": ("unsupported", None),
                   "trainingResumeSupported": (True, "false"), "rules": (None, {}, [None], self.saved * 3,
                       [self.saved[0], self.saved[0]])}
        for name, values in changes.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(valid)
                malformed[name] = value
                with self.assertRaises(ValueError, msg=f"{name}/{index}"):
                    checkpoint(malformed)
                cases[f"invalid-{name}-{index}"] = json.dumps(malformed, allow_nan=False)
        for name in sorted(CHECKPOINT_FIELDS):
            malformed = copy.deepcopy(valid)
            del malformed[name]
            cases[f"missing-{name}"] = json.dumps(malformed)
        extra = copy.deepcopy(valid)
        extra["trainingHistory"] = []
        cases["extra-training-history"] = json.dumps(extra)
        invalid_rules = [
            {"pattern": "{0}", "action": -4, "type": 0, "slots": [0], "left": 0, "right": -1},
            {"pattern": "negate {0} {0}", "action": 0, "type": 0, "slots": [0], "left": 0, "right": -1},
            {"pattern": "add {1} and {0}", "action": 3, "type": 0, "slots": [0, 0], "left": 0, "right": 1},
            {"pattern": "negate {0}", "action": 0, "type": 0, "slots": [1], "left": 0, "right": -1},
            {"pattern": "x", "action": -1, "type": 1, "slots": [], "left": -1, "right": -1},
            {"pattern": "return {0}", "action": -4, "type": 0, "slots": [1], "left": 0, "right": -1},
            {"pattern": "add {0} and {1}", "action": 3, "type": 0, "slots": [0, 0], "left": 0, "right": 0},
        ]
        for field, values in {"action": (True, 15, -5, 0.5), "type": (True, 2), "slots": (None, [True], [2]),
                              "left": (True, 2), "right": (True, 2),
                              "pattern": (None, "", "bad {2}", "bad!", "word " * 25)}.items():
            for value in values:
                malformed_rule = copy.deepcopy(self.saved[0])
                malformed_rule[field] = value
                invalid_rules.append(malformed_rule)
        for field in sorted(RULE_FIELDS):
            malformed_rule = copy.deepcopy(self.saved[0])
            del malformed_rule[field]
            invalid_rules.append(malformed_rule)
        extra_rule = copy.deepcopy(self.saved[0])
        extra_rule["confidence"] = 1
        invalid_rules.append(extra_rule)
        for index, malformed_rule in enumerate(invalid_rules):
            malformed = copy.deepcopy(valid)
            malformed["rules"][-1] = malformed_rule
            with self.assertRaises(ValueError, msg=f"rule/{index}"):
                checkpoint(malformed)
            cases[f"invalid-rule-{index}"] = json.dumps(malformed)
        for literal in ("NaN", "1e999", "-1e999"):
            malformed = copy.deepcopy(valid)
            malformed["rules"][-1]["action"] = "NONFINITE_SENTINEL"
            cases[f"nonfinite-{literal}"] = json.dumps(malformed).replace('"NONFINITE_SENTINEL"', literal)
        with tempfile.TemporaryDirectory(prefix="requirement malformed checkpoints ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, text in cases.items():
                model, request, output = (directory / f"{label} {name}.json" for name in ("model", "request", "output"))
                model.write_text(text, encoding="utf-8")
                request.write_text(json.dumps({"schemaVersion": 1, "text": "sum of square of values"}), encoding="utf-8")
                with self.subTest(case=label), self.generated(model, request, output, f"reject-{label}", malformed=True):
                    pass

    def test_malformed_or_out_of_bounds_request_exit_one_without_output(self):
        cases = {"empty-text": {"schemaVersion": 1, "text": ""},
                 "blank-text": {"schemaVersion": 1, "text": " \t\r\n "},
                 "too-many-tokens": {"schemaVersion": 1, "text": " ".join(["x"] * 97)},
                 "too-many-bytes": {"schemaVersion": 1, "text": "x" * 1025},
                 "invalid-token": {"schemaVersion": 1, "text": "x!"},
                 "missing-text": {"schemaVersion": 1}, "null-text": {"schemaVersion": 1, "text": None},
                 "boolean-schema": {"schemaVersion": True, "text": "x"},
                 "extra-field": {"schemaVersion": 1, "text": "x", "expectedKey": "x"}}
        with tempfile.TemporaryDirectory(prefix="requirement malformed requests ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for label, document in cases.items():
                model, request, output = (directory / f"{label} {name}.json" for name in ("model", "request", "output"))
                shutil.copyfile(ARTIFACTS / "student.json", model)
                request.write_text(json.dumps(document), encoding="utf-8")
                with self.subTest(case=label), self.generated(model, request, output, label, malformed=True):
                    pass

    def test_native_checks_keep_legacy_gradient_and_fixed_replay(self):
        traces = []
        for variant in ("development", "release"):
            document = load_json(ARTIFACTS / f"selftest-{variant}.json")
            schema(document, "selftest")
            self.assertIs(document.get("passed"), True)
            self.assertIs(document.get("gridDisjoint"), True)
            gradient = document.get("maximumNormalizedGradientError")
            self.assertIn(type(gradient), (int, float))
            self.assertTrue(0 <= gradient <= 1e-5)
            replay = document.get("replay")
            self.assertIsInstance(replay, dict)
            self.assertEqual(integer(replay.get("capacity"), "replay.capacity"), 8)
            self.assertEqual(integer(replay.get("count"), "replay.count"), 8)
            self.assertGreaterEqual(integer(replay.get("duplicates"), "replay.duplicates"), 400)
            self.assertGreater(integer(replay.get("evictions"), "replay.evictions"), 0)
            self.assertEqual(integer(replay.get("conflictsRejected"), "replay.conflictsRejected"), 1)
            for name in ("activeSampling", "knowledgeRevision", "programLearning"):
                self.assertIs(document.get(name, {}).get("passed"), True, name)
            program_gradient = document["programLearning"].get("gradientError")
            self.assertIn(type(program_gradient), (int, float))
            self.assertTrue(0 <= program_gradient <= 1e-8)
            trace = document.get("requirementLearning")
            fields(trace, {"schemaVersion", "passed", *NATIVE_CHECKS}, "native requirement checks")
            schema(trace, "native requirement checks")
            self.assertIs(trace["passed"], True)
            for field in NATIVE_CHECKS:
                self.assertIs(trace[field], True, field)
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release requirement checks diverged")


def main():
    global ARTIFACTS, CONFIG, EXE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--exe", required=True, type=Path)
    arguments, remaining = parser.parse_known_args()
    ARTIFACTS, CONFIG, EXE = (path.resolve() for path in (arguments.artifacts, arguments.config, arguments.exe))
    if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not EXE.is_file():
        parser.error("--artifacts must be a directory; --config and --exe must be existing files")
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)


if __name__ == "__main__":
    main()
