"""Independent program-learning checks; invoke with Python -I -B and --artifacts --config --exe."""

import argparse
import ast
import copy
import importlib.util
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
from pathlib import Path

sys.dont_write_bytecode = True


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Checked against SDK stdlib/System/Random.zan: wrapping MMIX LCG, high32 multiply-high.
active = _load_module("agent_program_active", "test_active_sampling.py")
ProjectRandom, h = active.ProjectRandom, active.h
ARTIFACTS = CONFIG = EXE = None
WIDTH, PARAMETER_COUNT, LIMIT = 257, 3855, 1_000_000
SEEDS, EPOCHS, LEARNING_RATE = (101, 202, 303), 80, 0.2
BANK_ACTIONS = ((0, 1, 2), (3, 4, 5, 6, 7), (8, 9, 10, 11, 12), (13, 14))
CHECKPOINT_FIELDS = {"schemaVersion", "architecture", "featureVersion", "parameterCount", "weights",
                     "trainingResumeSupported"}
REPORT_FIELDS = {"schemaVersion", "experiment", "checkpointScope", "trainingResumeSupported",
                 "primitiveDescriptionOverlap", "baseline", "runs"}
EVALUATION_FIELDS = {"atomicTasks", "atomicCorrect", "compositeTasks", "compositeCorrect",
                     "behaviorCases", "behaviorPassed", "tasks"}
TASK_FIELDS = {"id", "actions", "expectedActions", "structureCorrect", "cases", "passed", "source"}
NATIVE_CHECKS = ("featuresChecked", "localityChecked", "irChecked", "updateAtomicityChecked", "copiesChecked",
                 "boundsChecked", "buildIndependentChecked", "supervisedMarginChecked")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, name, minimum=0, maximum=None):
    result = h.integer(value, name, minimum)
    require(maximum is None or result <= maximum, f"{name}: integer exceeds {maximum}")
    return result


def fields(document, expected, name):
    require(isinstance(document, dict) and set(document) == set(expected), f"{name}: unexpected fields")


def action_bank(action):
    integer(action, "action", 0, 14)
    return 0 if action < 3 else (1 if action < 8 else (2 if action < 13 else 3))


def features(text):
    require(isinstance(text, str) and 1 <= len(text.encode("utf-8")) <= 512, "invalid program text length")
    # ASCII case conversion avoids Unicode case-folding creating extra English tokens.
    normalized = text.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))
    words = re.findall(r"[a-z0-9]+", normalized)
    require(bool(words), "program text has no ASCII word")
    counts = Counter()
    for word in words:
        slot = 0
        for character in word:
            slot = (slot * 131 + ord(character)) % 256
        counts[slot + 1] += 1
    return [(0, 1.0), *((index, counts[index] / len(words)) for index in sorted(counts))]


def scores(weights, bank, encoded):
    result = []
    for action in BANK_ACTIONS[bank]:
        score = 0.0
        for feature, value in encoded:
            score += weights[action * WIDTH + feature] * value
        result.append(score)
    return result


def reconstruct(lessons, seed):
    """Train only from lesson action/text; input, other and expected never enter SGD."""
    weights = [0.0] * PARAMETER_COUNT
    encoded = [features(lesson["text"]) for lesson in lessons]
    random = ProjectRandom(seed + 5000)
    losses = []
    for _ in range(EPOCHS):
        order = list(range(45))
        for index in range(44, 0, -1):
            other = random.next_below(index + 1)
            order[index], order[other] = order[other], order[index]
        loss = 0.0
        for index in order:
            action = lessons[index]["action"]
            bank = action_bank(action)
            candidates = BANK_ACTIONS[bank]
            logits = scores(weights, bank, encoded[index])
            maximum = max(logits)
            exponentials = [math.exp(value - maximum) for value in logits]
            total = sum(exponentials)
            loss += maximum - logits[action - candidates[0]] + math.log(total)
            for local, candidate in enumerate(candidates):
                residual = exponentials[local] / total - (1.0 if candidate == action else 0.0)
                for feature, value in encoded[index]:
                    offset = candidate * WIDTH + feature
                    weights[offset] -= LEARNING_RATE * residual * value
        losses.append(loss / 45)
    return weights, losses[0], losses[-1]


def checked_value(value):
    if type(value) is int:
        integer(value, "program integer", -LIMIT, LIMIT)
        return value
    require(type(value) is list and len(value) <= 64, "program value must be an integer or at most 64 integers")
    for item in value:
        integer(item, "program list item", -LIMIT, LIMIT)
    return list(value)


def read_value(document):
    require(isinstance(document, dict), "course value must be an object")
    kind = integer(document.get("type"), "value.type", 0, 1)
    if kind == 0:
        fields(document, {"type", "scalar"}, "integer value")
        return integer(document["scalar"], "value.scalar", -LIMIT, LIMIT)
    fields(document, {"type", "items"}, "sequence value")
    require(type(document["items"]) is list, "value.items must be an array")
    return checked_value(document["items"])


def apply_action(action, left, right=None):
    """Independent semantics; no generated Python, task expected value or Zan oracle is used here."""
    bank = action_bank(action)
    left = checked_value(left)
    if bank == 1:
        require(type(left) is int and type(right) is int, "binary integer operands required")
        right = checked_value(right)
        if action == 3:
            result = left + right
        elif action == 4:
            result = left - right
        elif action == 5:
            result = left * right
        elif action == 6:
            result = left if left < right else right
        else:
            result = left if left > right else right
    else:
        require(right is None, "unary other must be null")
        if bank == 0:
            require(type(left) is int, "integer operand required")
            result = -left if action == 0 else (abs(left) if action == 1 else left * left)
        else:
            require(type(left) is list, "list operand required")
            if action == 8:
                result = [-value for value in left]
            elif action == 9:
                result = [abs(value) for value in left]
            elif action == 10:
                result = [value * value for value in left]
            elif action == 11:
                result = [value for value in left if value > 0]
            elif action == 12:
                result = [value for value in left if value >= 0]
            elif action == 13:
                result = sum(left)
            else:
                result = len(left)
    return checked_value(result)


def node(kind, kind_type, left=-1, right=-1, constant=0, text=""):
    return {"kind": kind, "type": kind_type, "left": left, "right": right, "constant": constant, "text": text}


def fixture_tasks():
    # Fixed independently of course.json; kept identical to the registered ProgramTasks fixtures.
    first = ("negate the integer", "absolute value of the integer", "square the integer", "add the two integers",
             "subtract the second integer from the first", "multiply both integers", "minimum of the two integers",
             "maximum of the two integers", "negate every list element", "absolute value of every list element",
             "square every list element", "keep strictly positive list elements", "keep nonnegative list elements",
             "sum all list elements", "count all list elements")
    second = ("reverse the sign of the number", "remove the sign from the number", "multiply the number by itself",
              "compute the sum of both numbers", "first number minus second number", "compute the product of the two numbers",
              "choose the smaller number", "choose the larger number", "reverse the sign of each item",
              "remove the sign from each item", "multiply each item by itself", "retain items greater than zero",
              "retain items greater than or equal to zero", "compute the total of the items", "compute the length of the list")

    def make(identifier, actions, texts, left, right):
        nodes = [node(0, 0), node(1, 0), node(2, 1)]
        for action, text, lhs, rhs in zip(actions, texts, left, right):
            nodes.append(node(4, 1 if action_bank(action) == 2 else 0, lhs, rhs, text=text))
        return {"id": identifier, "graph": {"schemaVersion": 1, "nodes": nodes}, "expectedActions": [-1] * 3 + list(actions)}

    tasks = []
    for action in range(15):
        bank = action_bank(action)
        for variation, texts in enumerate((first, second)):
            tasks.append(make(f"atomic-{action}-{variation}", [action], [texts[action]],
                              [2 if bank >= 2 else 0], [1 if bank == 1 else -1]))
    compositions = (
        ([3, 1], [first[3], second[1]], [0, 3], [1, -1]),
        ([4, 2], [first[4], second[2]], [0, 3], [1, -1]),
        ([1, 1, 7], [first[1], second[1], second[7]], [0, 1, 3], [-1, -1, 4]),
        ([11, 13], [second[11], first[13]], [2, 3], [-1, -1]),
        ([12, 14], [first[12], second[14]], [2, 3], [-1, -1]),
        ([10, 13], [first[10], second[13]], [2, 3], [-1, -1]),
        ([8, 11, 14], [second[8], first[11], first[14]], [2, 3, 4], [-1, -1, -1]),
        ([8, 9, 13], [first[8], second[9], first[13]], [2, 3, 4], [-1, -1, -1]),
        ([13, 3], [second[13], second[3]], [2, 3], [-1, 0]),
        ([13, 14, 7], [first[13], first[14], first[7]], [2, 2, 3], [-1, -1, 4]),
        ([10, 13, 2, 4, 1], [second[10], first[13], first[2], second[4], first[1]],
         [2, 3, 0, 4, 6], [-1, -1, -1, 5, -1]),
        ([2, 1, 6], [second[2], first[1], first[6]], [0, 1, 3], [-1, -1, 4]),
    )
    tasks.extend(make(f"compose-{index}", *specification) for index, specification in enumerate(compositions))
    return tasks


INPUTS = tuple((index - 4, 3 - index, values) for index, values in enumerate(
    ([], [0], [-3, 0, 2, -3, 2], [1, 2, 3], [-1, -2, -3], [0, 0, 0], [5, -5, 1, -1], [2, 2, 2, -2])))


def node_bank(nodes, current):
    left_type = nodes[current["left"]]["type"]
    if current["right"] != -1:
        require(left_type == 0 and nodes[current["right"]]["type"] == 0 and current["type"] == 0, "invalid binary bank")
        return 1
    if left_type == 0:
        require(current["type"] == 0, "invalid scalar bank")
        return 0
    return 2 if current["type"] == 1 else 3


def choose_graph(weights, graph):
    choices = []
    nodes = graph["nodes"]
    for current in nodes:
        if current["kind"] < 4:
            choices.append(-1)
            continue
        bank = node_bank(nodes, current)
        logits = scores(weights, bank, features(current["text"]))
        # max returns the first local action on a tie.
        choices.append(BANK_ACTIONS[bank][max(range(len(logits)), key=logits.__getitem__)])
    return choices


def execute_graph(graph, actions, x, y, values):
    x, y, values = checked_value(x), checked_value(y), checked_value(values)
    results = []
    for current, action in zip(graph["nodes"], actions):
        kind = current["kind"]
        if kind == 0:
            result = x
        elif kind == 1:
            result = y
        elif kind == 2:
            result = list(values)
        elif kind == 3:
            result = current["constant"]
        else:
            right = results[current["right"]] if current["right"] != -1 else None
            result = apply_action(action, results[current["left"]], right)
        results.append(checked_value(result))
    return results[-1]


def export_function(source, graph, actions):
    """Only execute the exact AST permitted by these typed IR bindings; never execute teacher text."""
    require(isinstance(source, str) and 0 < len(source) <= 20000, "invalid generated source")
    lines = ["def solve(x,y,values):"]
    for index, (current, action) in enumerate(zip(graph["nodes"], actions)):
        kind = current["kind"]
        if kind < 4:
            expression = ("x", "y", "[v for v in values]", str(current["constant"]))[kind]
        else:
            left, right = f"n{current['left']}", f"n{current['right']}"
            expressions = (f"(-{left})", f"abs({left})", f"({left} * {left})", f"({left} + {right})",
                           f"({left} - {right})", f"({left} * {right})", f"min({left}, {right})",
                           f"max({left}, {right})", f"[-v for v in {left}]", f"[abs(v) for v in {left}]",
                           f"[(v * v) for v in {left}]", f"[v for v in {left} if v > 0]",
                           f"[v for v in {left} if v >= 0]", f"sum({left})", f"len({left})")
            expression = expressions[action]
        lines.append(f"    n{index} = {expression}")
    lines.append(f"    return n{len(actions) - 1}")
    permitted = ast.parse("\n".join(lines) + "\n")
    actual = ast.parse(source)
    require(ast.dump(actual, include_attributes=False) == ast.dump(permitted, include_attributes=False),
            "generated Python differs from the restricted IR bindings")
    namespace = {"__builtins__": {"abs": abs, "min": min, "max": max, "sum": sum, "len": len}}
    exec(compile(actual, "<restricted-program-ir>", "exec"), namespace)
    return namespace["solve"]


def checkpoint(document):
    fields(document, CHECKPOINT_FIELDS, "student checkpoint")
    h.schema(document, "student checkpoint")
    require(document["architecture"] == "local-structure-student-v1", "unsupported student architecture")
    require(integer(document["featureVersion"], "featureVersion") == 1, "unsupported feature version")
    require(integer(document["parameterCount"], "parameterCount") == PARAMETER_COUNT, "incorrect parameter count")
    require(document["trainingResumeSupported"] is False, "checkpoint must be inference-only")
    weights = document["weights"]
    require(type(weights) is list and len(weights) == PARAMETER_COUNT, "incorrect weight shape")
    for index, value in enumerate(weights):
        require(abs(h.number(value, f"weight{index}")) <= 1000.0, "student weight exceeds coefficient bound")
    return weights


class ProgramLearningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = h.load_json(CONFIG)
        cls.report = h.load_json(ARTIFACTS / "results.json")
        cls.course = h.load_json(ARTIFACTS / "course.json")
        fields(cls.course, {"schemaVersion", "lessons"}, "course")
        h.schema(cls.course, "course")
        cls.lessons = cls.course["lessons"]
        require(type(cls.lessons) is list and len(cls.lessons) == 45, "expected exactly 45 lessons")
        cls.tasks = fixture_tasks()
        cls.models = {seed: checkpoint(h.load_json(ARTIFACTS / f"s{seed}.json")) for seed in SEEDS}
        cls.reconstructed = {}

    def reference(self, seed):
        if seed not in self.reconstructed:
            self.reconstructed[seed] = reconstruct(self.lessons, seed)
        return self.reconstructed[seed]

    def assert_close(self, actual, expected, context, tolerance=1e-10):
        h.number(actual, context)
        self.assertLessEqual(abs(actual - expected), tolerance, f"{context}: {actual!r} != {expected!r}")

    def preserve_failure(self, label, command, checkpoint_path, graph_path, output, returncode, stdout, stderr):
        directory = ARTIFACTS / "python-failures" / re.sub(r"[^a-zA-Z0-9_-]+", "-", label)
        directory.mkdir(parents=True, exist_ok=True)
        for path, name in ((checkpoint_path, "checkpoint.json"), (graph_path, "graph.json"), (output, "output.json")):
            if path.is_file():
                shutil.copyfile(path, directory / name)
        for stream, name in ((stdout, "stdout.log"), (stderr, "stderr.log")):
            if isinstance(stream, bytes):
                stream = stream.decode("utf-8", errors="replace")
            (directory / name).write_text(stream or "<empty>\n", encoding="utf-8")
        (directory / "command.json").write_text(json.dumps({"command": command, "returncode": returncode}, indent=2), encoding="utf-8")

    @contextmanager
    def generated(self, checkpoint_path, graph_path, output, label, rejected=False):
        command = [str(EXE), "program-generate", str(checkpoint_path), str(graph_path), str(output)]
        before_checkpoint, before_graph = checkpoint_path.read_bytes(), graph_path.read_bytes()
        result = None
        try:
            result = subprocess.run(command, cwd=EXE.parent, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=60, check=False)
            diagnostics = result.stdout + "\n" + result.stderr
            self.assertNotIn("memory leak detected", diagnostics.casefold(), label)
            self.assertEqual(result.returncode, 1 if rejected else 0, diagnostics)
            self.assertEqual(checkpoint_path.read_bytes(), before_checkpoint, label)
            self.assertEqual(graph_path.read_bytes(), before_graph, label)
            if rejected:
                self.assertIn("ERROR:", diagnostics, label)
                self.assertFalse(output.exists(), label)
                yield None
            else:
                self.assertTrue(output.is_file() and output.stat().st_size > 0, label)
                document = h.load_json(output)
                fields(document, {"schemaVersion", "architecture", "actions", "source"}, label)
                h.schema(document, label)
                self.assertEqual(document["architecture"], "structured-program-v1", label)
                yield document
        except Exception as error:
            code = result.returncode if result is not None else None
            stdout = result.stdout if result is not None else getattr(error, "stdout", "")
            stderr = result.stderr if result is not None else getattr(error, "stderr", "")
            self.preserve_failure(label, command, checkpoint_path, graph_path, output, code, stdout, stderr)
            raise

    def assert_actions(self, actual, expected, context):
        self.assertIsInstance(actual, list, context)
        for value in actual:
            integer(value, context, -1, 14)
        self.assertEqual(actual, expected, context)

    def assert_export_behavior(self, source, task, actions, context):
        function = export_function(source, task["graph"], actions)
        passed = 0
        for x, y, values in INPUTS:
            operands = list(values)
            actual = function(x, y, operands)
            self.assertEqual(operands, values, f"{context}: generated Python mutated values")
            actual = checked_value(actual)
            predicted = execute_graph(task["graph"], actions, x, y, values)
            self.assertIs(type(actual), type(predicted), context)
            self.assertEqual(actual, predicted, context)
            expected = execute_graph(task["graph"], task["expectedActions"], x, y, values)
            passed += actual == expected
        return passed

    def test_course_report_budget_and_description_overlap(self):
        config_fields = {"schemaVersion", "host", "port", "path", "model", "timeoutMs", "apiKeyEnvironment",
                         "curriculumPath", "seeds", "epochs", "learningRate"}
        fields(self.config, config_fields, "program config")
        h.schema(self.config, "program config")
        self.assertEqual(self.config["seeds"], list(SEEDS))
        for seed in self.config["seeds"]:
            integer(seed, "config.seed", 1)
        self.assertEqual(integer(self.config["epochs"], "epochs"), EPOCHS)
        self.assertEqual(h.number(self.config["learningRate"], "learningRate"), LEARNING_RATE)
        counts, descriptions = Counter(), set()
        for lesson in self.lessons:
            fields(lesson, {"action", "text", "input", "other", "expected"}, "lesson")
            action = integer(lesson["action"], "lesson.action", 0, 14)
            features(lesson["text"])
            self.assertNotIn(lesson["text"], descriptions)
            descriptions.add(lesson["text"])
            self.assertIsNone(re.search(r"\b(?:action|operation)\s*[-:#]?\s*[0-9]", lesson["text"], re.IGNORECASE))
            left = read_value(lesson["input"])
            if action_bank(action) == 1:
                self.assertIsNotNone(lesson["other"])
                right = read_value(lesson["other"])
            else:
                self.assertIsNone(lesson["other"])
                right = None
            expected = read_value(lesson["expected"])
            actual = apply_action(action, left, right)
            self.assertIs(type(actual), type(expected))
            self.assertEqual(actual, expected)
            counts[action] += 1
        self.assertEqual(counts, Counter({action: 3 for action in range(15)}))
        fields(self.report, REPORT_FIELDS, "program results")
        h.schema(self.report, "program results")
        self.assertEqual(self.report["experiment"], "local-structure-program-learning-v1")
        self.assertEqual(self.report["checkpointScope"], "inference-only")
        self.assertIs(self.report["trainingResumeSupported"], False)
        overlap = sum(task["graph"]["nodes"][3]["text"] in descriptions for task in self.tasks[:30])
        self.assertEqual(integer(self.report["primitiveDescriptionOverlap"], "primitiveDescriptionOverlap"), overlap)
        self.assertIsInstance(self.report["runs"], list)
        self.assertEqual(len(self.report["runs"]), 3)
        self.assertEqual([run["id"] for run in self.report["runs"]], [f"s{seed}" for seed in SEEDS])
        for run, seed in zip(self.report["runs"], SEEDS):
            fields(run, {"id", "seed", "updates", "initialLoss", "finalLoss", "evaluation"}, run["id"])
            self.assertEqual(integer(run["seed"], "run.seed"), seed)
            self.assertEqual(integer(run["updates"], "updates"), 3600)
        self.assertEqual({path.name for path in ARTIFACTS.glob("s[0-9]*.json")}, {f"s{seed}.json" for seed in SEEDS})

    def test_independent_sgd_losses_and_all_checkpoint_parameters(self):
        for seed, run in zip(SEEDS, self.report["runs"]):
            expected, initial, final = self.reference(seed)
            with self.subTest(seed=seed):
                self.assertEqual(run["id"], f"s{seed}")
                self.assert_close(run["initialLoss"], initial, f"s{seed}/initialLoss")
                self.assert_close(run["finalLoss"], final, f"s{seed}/finalLoss")
                for index, (actual, value) in enumerate(zip(self.models[seed], expected)):
                    self.assert_close(actual, value, f"s{seed}/weight{index}")

    def test_baseline_and_all_reported_metrics_from_independent_execution(self):
        measurements = [("baseline", self.report["baseline"], [0.0] * PARAMETER_COUNT)]
        measurements.extend((f"s{seed}", run["evaluation"], self.reference(seed)[0])
                            for seed, run in zip(SEEDS, self.report["runs"]))
        for context, evaluation, weights in measurements:
            with self.subTest(context=context):
                fields(evaluation, EVALUATION_FIELDS, context)
                self.assertIsInstance(evaluation["tasks"], list, context)
                self.assertEqual(len(evaluation["tasks"]), 42, context)
                atomic, composite, behavior = 0, 0, 0
                for index, (row, task) in enumerate(zip(evaluation["tasks"], self.tasks)):
                    label = f"{context}/{task['id']}"
                    fields(row, TASK_FIELDS, label)
                    self.assertEqual(row["id"], task["id"], label)
                    choices = choose_graph(weights, task["graph"])
                    self.assert_actions(row["actions"], choices, label)
                    self.assert_actions(row["expectedActions"], task["expectedActions"], label)
                    correct = choices == task["expectedActions"]
                    self.assertIs(row["structureCorrect"], correct, label)
                    self.assertEqual(integer(row["cases"], "task.cases"), 8, label)
                    passed = self.assert_export_behavior(row["source"], task, choices, label)
                    self.assertEqual(integer(row["passed"], "task.passed", 0, 8), passed, label)
                    behavior += passed
                    if index < 30:
                        atomic += correct
                    else:
                        composite += correct
                expected = {"atomicTasks": 30, "atomicCorrect": atomic, "compositeTasks": 12,
                            "compositeCorrect": composite, "behaviorCases": 336, "behaviorPassed": behavior}
                for name, value in expected.items():
                    self.assertEqual(integer(evaluation[name], f"{context}/{name}"), value, context)

    def test_all_checkpoints_cross_process_generate_twelve_compositions(self):
        with tempfile.TemporaryDirectory(prefix="program restore with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for seed, run in zip(SEEDS, self.report["runs"]):
                original = ARTIFACTS / f"s{seed}.json"
                checkpoint_path = directory / f"s{seed} inference weights.json"
                shutil.copyfile(original, checkpoint_path)
                original_bytes = original.read_bytes()
                for index, task in enumerate(self.tasks[30:]):
                    label = f"s{seed}-{task['id']}"
                    graph_path = directory / f"{label} graph.json"
                    graph_path.write_text(json.dumps(task["graph"], allow_nan=False), encoding="utf-8")
                    output = directory / f"{label} generated.json"
                    with self.subTest(seed=seed, task=task["id"]):
                        with self.generated(checkpoint_path, graph_path, output, label) as document:
                            choices = choose_graph(self.reference(seed)[0], task["graph"])
                            self.assert_actions(document["actions"], choices, label)
                            row = run["evaluation"]["tasks"][30 + index]
                            self.assertEqual(document["source"], row["source"], label)
                            passed = self.assert_export_behavior(document["source"], task, choices, label)
                            self.assertEqual(passed, row["passed"], label)
                            self.assertEqual(original.read_bytes(), original_bytes, label)

    def test_malformed_inference_checkpoints_are_explicitly_rejected(self):
        valid = h.load_json(ARTIFACTS / "s101.json")
        cases = {"truncated": "{", "not-object": "[]"}
        replacements = {"schemaVersion": (2, True), "architecture": ("unsupported",), "featureVersion": (2, True),
                        "parameterCount": (3854, True, 3855.5), "trainingResumeSupported": (True, "false"),
                        "weights": ([0.0] * 3854, [0.0] * 3856, [True] + [0.0] * 3854,
                                    ["NaN"] + [0.0] * 3854, [0.0] * 3854 + [1000.01])}
        for field, values in replacements.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(valid)
                malformed[field] = value
                with self.assertRaises(ValueError, msg=f"{field}/{index}"):
                    checkpoint(malformed)
                cases[f"invalid-{field}-{index}"] = json.dumps(malformed, allow_nan=False)
        for field in sorted(CHECKPOINT_FIELDS):
            malformed = copy.deepcopy(valid)
            del malformed[field]
            cases[f"missing-{field}"] = json.dumps(malformed, allow_nan=False)
        extra = copy.deepcopy(valid)
        extra["trainingHistory"] = []
        cases["extra-training-history"] = json.dumps(extra, allow_nan=False)
        for literal in ("1e999", "-1e999", "NaN"):
            malformed = copy.deepcopy(valid)
            malformed["weights"][-1] = "NONFINITE_SENTINEL"
            cases[f"nonfinite-{literal}"] = json.dumps(malformed).replace('"NONFINITE_SENTINEL"', literal)
        with tempfile.TemporaryDirectory(prefix="program malformed checkpoints ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            graph_path = directory / "valid composite graph.json"
            graph_path.write_text(json.dumps(self.tasks[30]["graph"], allow_nan=False), encoding="utf-8")
            checkpoint_path, output = directory / "malformed checkpoint.json", directory / "unexpected output.json"
            for name, text in cases.items():
                checkpoint_path.write_text(text, encoding="utf-8")
                with self.subTest(case=name):
                    with self.generated(checkpoint_path, graph_path, output, f"reject-{name}", rejected=True):
                        pass

    def test_native_program_checks_preserve_gradient_and_replay(self):
        traces = []
        for variant in ("development", "release"):
            document = h.load_json(ARTIFACTS / f"selftest-{variant}.json")
            h.schema(document, "selftest")
            self.assertIs(document.get("passed"), True)
            self.assertIs(document.get("gridDisjoint"), True)
            gradient = h.number(document.get("maximumNormalizedGradientError"), "legacy gradient error")
            self.assertGreaterEqual(gradient, 0.0)
            self.assertLessEqual(gradient, 1e-5)
            replay = document.get("replay")
            self.assertIsInstance(replay, dict)
            self.assertEqual(integer(replay.get("capacity"), "replay.capacity"), 8)
            self.assertEqual(integer(replay.get("count"), "replay.count"), 8)
            self.assertGreaterEqual(integer(replay.get("duplicates"), "replay.duplicates"), 400)
            self.assertGreater(integer(replay.get("evictions"), "replay.evictions"), 0)
            self.assertEqual(integer(replay.get("conflictsRejected"), "replay.conflictsRejected"), 1)
            self.assertIs(document.get("activeSampling", {}).get("passed"), True)
            self.assertIs(document.get("knowledgeRevision", {}).get("passed"), True)
            trace = document.get("programLearning")
            self.assertIsInstance(trace, dict)
            fields(trace, {"schemaVersion", "passed", "gradientError", "parameterCount", *NATIVE_CHECKS}, "native program checks")
            h.schema(trace, "native program checks")
            self.assertIs(trace.get("passed"), True)
            error = h.number(trace.get("gradientError"), "program gradient error")
            self.assertGreaterEqual(error, 0.0)
            self.assertLessEqual(error, 1e-8)
            self.assertEqual(integer(trace.get("parameterCount"), "native parameterCount"), PARAMETER_COUNT)
            for field in NATIVE_CHECKS:
                self.assertIs(trace.get(field), True, field)
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release program checks diverged")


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
