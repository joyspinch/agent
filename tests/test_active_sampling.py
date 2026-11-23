"""Independent active-sampling verification; invoke with Python -I -B and path arguments."""

import argparse
import copy
import hashlib
import importlib.util
import json
import math
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Reuse the existing process/evidence contract as well as its oracle and inference helpers.
legacy = _load_module("agent_active_results", "test_results.py")
h = legacy._helpers
feature = legacy._feature
MODES = ("uniform", "coverage", "disagreement")
ARTIFACTS = CONFIG = EXE = None
DECISION_FIELDS = {"operation", "fitIndices", "selectionIndices", "selectionMse", "selectedFeature", "coefficients"}


class ProjectRandom:
    """System/Random.zan: wrapping MMIX LCG, high 32 bits, then multiply-high NextBelow."""

    def __init__(self, seed):
        self.state = seed or 1

    def next_below(self, bound):
        if bound <= 0:
            return 0
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
        return ((self.state >> 32) * bound) >> 32


def identity_checkpoint():
    return {"schemaVersion": 1, "architecture": h.BASIS_ARCHITECTURE,
            "featureLibraryVersion": 1, "operationCount": 4, "featureKinds": [0] * 4,
            "coefficients": [0.0, 1.0, 0.0] * 4, "trainingResumeSupported": False}


class ActiveSamplingTests(unittest.TestCase):
    agent_command = legacy.ArtifactTests.agent_command

    def preserve_command_evidence(self, command, config, checkpoint, output, returncode, stdout, stderr, reason):
        streams = [value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")
                   for value in (stdout, stderr)]
        diagnostics = "\n".join(streams)
        if (reason == "rejected" and returncode == 1 and not output.exists()
                and "memory leak detected" not in diagnostics.casefold() and "ERROR:" in diagnostics):
            return
        legacy.ArtifactTests.preserve_command_evidence(
            self, command, config, checkpoint, output, returncode, stdout, stderr, reason)

    @classmethod
    def setUpClass(cls):
        cls.artifacts = ARTIFACTS
        cls.config_path = CONFIG
        cls.config = h.load_json(CONFIG)
        h.validate_config(cls.config)
        cls.report = h.load_json(ARTIFACTS / "results.json")
        cls.runs = cls.report.get("runs")
        if not isinstance(cls.runs, list) or not cls.runs:
            raise ValueError("active results.runs must be a nonempty array")
        plan = cls.config.get("activeSampling")
        if not isinstance(plan, dict):
            raise ValueError("config.activeSampling must be an object")
        cls.size = h.integer(cls.config.get("trainingGridSize"), "trainingGridSize", 16)
        cls.fit_budget = h.integer(plan.get("fitLabelsPerOperation"), "fitLabelsPerOperation", 4)
        cls.selection_budget = h.integer(plan.get("selectionLabelsPerOperation"), "selectionLabelsPerOperation", 4)
        cls.reconstructed = {}

    def assert_close(self, actual, expected, context, tolerance=h.PREDICTION_TOLERANCE):
        h.number(actual, context)
        h.number(expected, context)
        self.assertLessEqual(abs(actual - expected), tolerance, f"{context}: {actual!r} != {expected!r}")

    def checkpoint(self, run):
        document = h.load_json(ARTIFACTS / f"{run['id']}.json")
        h.basis_checkpoint(document)
        return document

    def reconstruct(self, run, size=None, fit_budget=None, selection_budget=None, label=None, order=None):
        """Reveal only each acquired fit label; rebuild all three OLS fits after every fourth-or-later label."""
        size = self.size if size is None else size
        fit_budget = self.fit_budget if fit_budget is None else fit_budget
        selection_budget = self.selection_budget if selection_budget is None else selection_budget
        if label is None:
            label = lambda value, operation: h.oracle_step(self.config, value, operation)
        if order is None:
            order = list(range(4)) if run["order"] == "forward" else list(reversed(range(4)))
        grid = [-1.0 + 2.0 * index / (size - 1) for index in range(size)]
        selection = [(2 * index + 1) * size // (2 * selection_budget) for index in range(selection_budget)]
        self.assertEqual(len(set(selection)), selection_budget)
        random = ProjectRandom(h.integer(run["seed"], "seed", 1) + 1000)
        self.assertEqual(len(run["decisions"]), 4)
        checkpoint = identity_checkpoint()
        stages = []
        for operation, decision in zip(order, run["decisions"]):
            context = f"{run['mode']}/s{run['seed']}/op{operation}"
            self.assertEqual(set(decision), DECISION_FIELDS, context)
            self.assertEqual(h.integer(decision["operation"], context), operation)
            self.assertEqual(decision["selectionIndices"], selection, context)
            indices = decision["fitIndices"]
            self.assertIsInstance(indices, list, context)
            self.assertEqual(len(indices), fit_budget, context)
            targets, counts, acquired = [0.0] * size, [0] * size, []
            used = set(selection)
            candidates = None
            for step, index in enumerate(indices):
                h.integer(index, context)
                self.assertLess(index, size, context)
                self.assertNotIn(index, used, context)
                remaining = [candidate for candidate in range(size) if candidate not in used]
                if step < 4:
                    target = step * (size - 1) // 3
                    expected = min(remaining, key=lambda candidate: (abs(candidate - target), candidate))
                elif run["mode"] == "uniform":
                    expected = remaining[random.next_below(len(remaining))]
                else:
                    best_score, expected = -1.0, None
                    for candidate in remaining:
                        if run["mode"] == "coverage":
                            score = min(abs(candidate - previous) for previous in acquired)
                        else:
                            predictions = [feature.coefficient_step(candidates[kind], grid[candidate], kind)
                                           for kind in range(3)]
                            score = max(predictions) - min(predictions)
                        if score > best_score + 1e-12:
                            best_score, expected = score, candidate
                self.assertEqual(index, expected, f"{context}/fit[{step}]")
                acquired.append(index)
                used.add(index)
                targets[index] = h.number(label(grid[index], operation), context)
                counts[index] = 1
                if step >= 3:
                    candidates = [feature.weighted_fit(grid, targets, counts, kind, acquired) for kind in range(3)]
            scores = []
            for kind in range(3):
                errors = [feature.coefficient_step(candidates[kind], grid[index], kind)
                          - label(grid[index], operation) for index in selection]
                scores.append(math.fsum(error * error for error in errors) / selection_budget)
            self.assertEqual(len(decision["selectionMse"]), 3, context)
            selected = 0
            for kind, score in enumerate(scores):
                self.assert_close(decision["selectionMse"][kind], score, f"{context}/selectionMse[{kind}]")
                if score < scores[selected] - 1e-12:
                    selected = kind
            self.assertEqual(h.integer(decision["selectedFeature"], context), selected, context)
            self.assertEqual(len(decision["coefficients"]), 3, context)
            for index, coefficient in enumerate(candidates[selected]):
                self.assert_close(decision["coefficients"][index], coefficient, f"{context}/coefficient[{index}]")
            checkpoint["featureKinds"][operation] = selected
            checkpoint["coefficients"][3 * operation:3 * operation + 3] = candidates[selected]
            h.basis_checkpoint(checkpoint)
            stages.append(copy.deepcopy(checkpoint))
        return stages

    def stages(self, run):
        if run["id"] not in self.reconstructed:
            self.reconstructed[run["id"]] = self.reconstruct(run)
        return self.reconstructed[run["id"]]

    def assert_metrics(self, measurement, metrics, mode, context):
        self.assertEqual(measurement.get("mode"), mode, context)
        self.assertEqual(len(measurement.get("singleMae", [])), 4, context)
        for operation in range(4):
            self.assert_close(measurement["singleMae"][operation], metrics["singleMae"][operation], context)
        for field in h.METRIC_FIELDS:
            self.assert_close(measurement.get(field), metrics[field], f"{context}/{field}")
        for field in ("outOfRange", "compositionCount"):
            self.assertEqual(h.integer(measurement.get(field), context), metrics[field], context)
        for field in ("memoryQueries", "memoryHits", "optimizerSteps", "sampleUpdates"):
            self.assertEqual(h.integer(measurement.get(field), context), 0, context)

    def test_report_layout_and_budget(self):
        h.schema(self.report, "active results")
        self.assertEqual(self.report.get("experiment"), "bounded-active-sampling-v1")
        self.assertEqual(self.report.get("featureLibraryVersion"), 1)
        self.assertIs(self.report.get("trainingResumeSupported"), False)
        self.assertEqual(self.report.get("checkpointScope"), "inference-only")
        self.assertEqual(self.report.get("modes"), list(MODES))
        for field, value in (("trainingGridSize", self.size), ("fitLabelsPerOperation", self.fit_budget),
                             ("selectionLabelsPerOperation", self.selection_budget)):
            self.assertEqual(h.integer(self.report.get(field), field), value)
        self.assertLessEqual(self.size, 1024)
        self.assertLessEqual(self.selection_budget, self.size // 4)
        self.assertLessEqual(self.fit_budget, self.size - self.selection_budget)
        self.assertEqual(self.fit_budget + self.selection_budget, 24)
        self.assertEqual(len(self.config["seeds"]), 5)
        expected = [(seed, order, mode) for seed in self.config["seeds"]
                    for order in ("forward", "reverse") for mode in MODES]
        self.assertEqual(Counter((run["seed"], run["order"], run["mode"]) for run in self.runs), Counter(expected))
        self.assertEqual(len(self.runs), 30)
        for run in self.runs:
            self.assertEqual(run["id"], f"s{run['seed']}-{run['order']}-{run['mode']}")
            self.assertEqual(h.integer(run["oracleQueries"], run["id"]), 96)
            self.assertEqual(len(run["stages"]), 4)
            self.assertEqual(len(run["decisions"]), 4)
        self.assertFalse(list(ARTIFACTS.glob("*-predictions.json")), "active experiments must not persist full predictions")
        self.assertEqual(h.load_json(ARTIFACTS / "config.json"), self.config)
        runner = h.load_json(ARTIFACTS / "runner.json")
        logs = ["selftest-development", "selftest-release", "experiment-release"]
        if runner.get("skipBuild") is True:
            self.assertIsInstance(runner.get("buildIdentity"), dict)
            self.assertEqual(runner["scopes"]["build"]["status"], "reused")
        else:
            logs.extend(("format", "check-format", "build-development", "build-release"))
        for name in logs:
            path = ARTIFACTS / "logs" / f"{name}.log"
            self.assertTrue(path.is_file(), str(path))
            self.assertGreater(path.stat().st_size, 0, str(path))

    def test_independent_selection_and_coefficients(self):
        for run in self.runs:
            with self.subTest(run=run["id"]):
                self.stages(run)

    def test_stage_and_final_metrics(self):
        for run in self.runs:
            order = list(range(4)) if run["order"] == "forward" else list(reversed(range(4)))
            for number, (operation, stage, checkpoint) in enumerate(zip(order, run["stages"], self.stages(run)), 1):
                with self.subTest(run=run["id"], stage=number):
                    self.assertEqual(h.integer(stage["stage"], "stage"), number)
                    self.assertEqual(h.integer(stage["operation"], "operation"), operation)
                    self.assertEqual(len(stage["models"]), 1)
                    records = h.basis_prediction_records(self.config, checkpoint)
                    metrics = h.derive_metrics(records, self.config["successTolerance"])
                    self.assert_metrics(stage["models"][0], metrics, run["mode"], f"{run['id']}/stage{number}")
            self.assertEqual(run["finalModel"], run["stages"][-1]["models"][0])

    def test_final_checkpoints(self):
        self.assertEqual({path.name for path in ARTIFACTS.glob("s*-*-*.json")},
                         {f"{run['id']}.json" for run in self.runs})
        for run in self.runs:
            with self.subTest(run=run["id"]):
                checkpoint, expected = self.checkpoint(run), self.stages(run)[-1]
                self.assertEqual(checkpoint["featureKinds"], expected["featureKinds"])
                for index, coefficient in enumerate(expected["coefficients"]):
                    self.assert_close(checkpoint["coefficients"][index], coefficient, f"{run['id']}/weight[{index}]")
                # The serialized inference weights must match the exact published decision, including signed zero.
                published = [0.0] * 12
                for decision in run["decisions"]:
                    operation = decision["operation"]
                    published[3 * operation:3 * operation + 3] = decision["coefficients"]
                self.assertEqual(h.parameter_bits(checkpoint["coefficients"]), h.parameter_bits(published))

    def test_cross_process_evaluation(self):
        with tempfile.TemporaryDirectory(prefix="active restore with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            config = directory / "raw config.json"
            shutil.copyfile(CONFIG, config)
            config_bytes = config.read_bytes()
            for run in self.runs:
                with self.subTest(run=run["id"]):
                    original = ARTIFACTS / f"{run['id']}.json"
                    checkpoint_path = directory / f"{run['id']} checkpoint.json"
                    output = directory / f"{run['id']} evaluated.json"
                    shutil.copyfile(original, checkpoint_path)
                    before = hashlib.sha256(checkpoint_path.read_bytes()).digest()
                    checkpoint = self.checkpoint(run)
                    expected = h.basis_prediction_records(self.config, checkpoint)
                    self.agent_command("evaluate", config, checkpoint_path, output)
                    restored = h.load_json(output)
                    h.schema(restored, "restored active predictions")
                    records = restored.get("records")
                    self.assertIsInstance(records, list)
                    self.assertEqual(len(records), len(expected))
                    for index, (actual, reference) in enumerate(zip(records, expected)):
                        self.assert_close(actual.get("input"), reference["input"], f"{run['id']}/input[{index}]")
                        self.assertEqual(actual.get("operations"), reference["operations"])
                        for field in ("expected", "predicted"):
                            self.assertEqual(len(actual.get(field, [])), len(reference[field]))
                            for step, (value, target) in enumerate(zip(actual[field], reference[field])):
                                self.assert_close(value, target, f"{run['id']}/{index}/{field}[{step}]",
                                                  self.config["predictionRestoreTolerance"])
                    metrics = h.derive_metrics(records, self.config["successTolerance"])
                    self.assert_metrics(run["finalModel"], metrics, run["mode"], run["id"])
                    self.assertEqual(hashlib.sha256(checkpoint_path.read_bytes()).digest(), before)
                    self.assertEqual(checkpoint_path.read_bytes(), original.read_bytes())
            self.assertEqual(config.read_bytes(), config_bytes)

    def test_predict_dsl_equivalence(self):
        with tempfile.TemporaryDirectory(prefix="active DSL with spaces ", dir=ARTIFACTS) as temporary:
            for mode in MODES:
                run = next(run for run in self.runs if run["mode"] == mode)
                checkpoint = self.checkpoint(run)
                for case, (initial, operations) in enumerate(((0.375, (0, 2, 1)), (-0.625, (0, 2, 1)),
                                                            (0.375, (1, 2, 0)))):
                    forms = (f"start {initial} | " + " | ".join(map(str, operations)),
                             "ops " + ",".join(map(str, operations)) + f" @ {initial}")
                    previous = None
                    for syntax, expression in enumerate(forms):
                        output = Path(temporary) / f"{mode} case{case} form{syntax}.json"
                        self.agent_command("predict", CONFIG, ARTIFACTS / f"{run['id']}.json", output, expression)
                        document = h.load_json(output)
                        self.assert_close(document.get("input"), initial, "DSL input", 0)
                        predicted = document.get("predicted")
                        self.assertIsInstance(predicted, list)
                        self.assertEqual(len(predicted), len(operations))
                        state = initial
                        for step, operation in enumerate(operations):
                            state = h.basis_step(checkpoint, state, operation)
                            self.assert_close(predicted[step], state, f"{mode}/DSL/{case}/{step}")
                        if previous is not None:
                            self.assertEqual(h.parameter_bits(predicted), h.parameter_bits(previous))
                        previous = predicted

    def test_malformed_checkpoints_rejected(self):
        valid = self.checkpoint(self.runs[0])
        malformed = {"truncated": "{", "not-object": "[]"}
        changes = [("schemaVersion", 2), ("schemaVersion", True), ("architecture", "unsupported"),
                   ("featureLibraryVersion", 2), ("operationCount", 3), ("trainingResumeSupported", True),
                   ("trainingResumeSupported", "false"), ("featureKinds", [0, 0, 0]),
                   ("featureKinds", [0, 0, 0, 3]), ("featureKinds", [0, 0, 0, -1]),
                   ("featureKinds", [0, 0, 0, 0.5]), ("featureKinds", [0, 0, 0, True]),
                   ("coefficients", [0.0] * 11), ("coefficients", [0.0] * 11 + [1000.01]),
                   ("coefficients", [0.0] * 11 + [-1000.01]), ("coefficients", [0.0] * 11 + ["NaN"]),
                   ("coefficients", [0.0] * 11 + [None]), ("coefficients", [0.0] * 11 + [True])]
        for index, (field, value) in enumerate(changes):
            document = copy.deepcopy(valid)
            document[field] = value
            malformed[f"field-{index}"] = json.dumps(document, allow_nan=False)
        for field in h.BASIS_CHECKPOINT_FIELDS:
            document = copy.deepcopy(valid)
            del document[field]
            malformed[f"missing-{field}"] = json.dumps(document, allow_nan=False)
        overflow = copy.deepcopy(valid)
        overflow["coefficients"][-1] = "NUMBER_OVERFLOW"
        malformed["nonfinite-number"] = json.dumps(overflow).replace('"NUMBER_OVERFLOW"', "1e999")
        # Unknown extra fields have no rejection contract in the existing BasisCheckpointFile loader.
        with tempfile.TemporaryDirectory(prefix="active malformed checkpoints ", dir=ARTIFACTS) as temporary:
            for name, text in malformed.items():
                checkpoint = Path(temporary) / f"{name}.json"
                checkpoint.write_text(text, encoding="utf-8")
                before = checkpoint.read_bytes()
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(case=name, action=action):
                        output = Path(temporary) / f"{name} {action} output.json"
                        self.agent_command(action, CONFIG, checkpoint, output, *arguments, rejected=True)
                        self.assertEqual(checkpoint.read_bytes(), before)

    def test_native_selftests_and_trace(self):
        traces = []
        for variant in ("development", "release"):
            document = h.load_json(ARTIFACTS / f"selftest-{variant}.json")
            h.schema(document, "selftest")
            self.assertIs(document.get("passed"), True)
            self.assertLessEqual(h.number(document.get("maximumNormalizedGradientError"), "gradient"),
                                 self.config["gradientTolerance"])
            replay = document.get("replay")
            self.assertIsInstance(replay, dict)
            self.assertEqual(replay.get("capacity"), 8)
            self.assertEqual(replay.get("count"), 8)
            self.assertGreater(replay.get("evictions", 0), 0)
            self.assertEqual(replay.get("conflictsRejected"), 1)
            trace = document.get("activeSampling")
            self.assertIsInstance(trace, dict)
            h.schema(trace, "active selftest")
            self.assertIs(trace.get("passed"), True)
            self.assertEqual(trace.get("fixture"), "offset-slope-square-sine-absolute-cubic-v1")
            for field in ("lifecycleChecked", "pendingRetryAndFailureAtomicityChecked", "selectionIsolationChecked",
                          "fixedBudgetAndPoolSeparationChecked", "sameSeedDeterminismChecked",
                          "publicationAndDecisionCopiesChecked", "smallGridAndRepeatedUseChecked"):
                self.assertIs(trace.get(field), True, field)
            runs = trace.get("runs")
            self.assertEqual(Counter(run["mode"] for run in runs), Counter(MODES))
            for run in runs:
                def label(value, operation):
                    phi = h.basis_value(value, operation) if operation < 3 else value * value * value
                    return 0.05 * (operation - 1) + (0.10 + 0.025 * operation) * value + (0.20 + 0.025 * operation) * phi

                reconstructed = self.reconstruct(run, run["trainingGridSize"], run["fitLabelsPerOperation"],
                                                 run["selectionLabelsPerOperation"], label, run["operationOrder"])[-1]
                self.assertEqual(run["featureKinds"], reconstructed["featureKinds"])
                for index, value in enumerate(reconstructed["coefficients"]):
                    self.assert_close(run["coefficients"][index], value, f"selftest/{variant}/{run['mode']}/{index}")
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release active selftests diverged")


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
    legacy.ARTIFACTS, legacy.CONFIG, legacy.EXE = ARTIFACTS, CONFIG, EXE
    unittest.main(argv=[sys.argv[0], *remaining], verbosity=2)


if __name__ == "__main__":
    main()
