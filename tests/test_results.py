"""Independent artifact checks; run with Python -I and the three path arguments."""

import argparse
import copy
import hashlib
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


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_helpers = _load_module("agent_result_helpers", "result_helpers.py")
_reference = _load_module("agent_result_reference", "result_reference.py")
_feature = _load_module("agent_result_feature_selection", "result_feature_selection.py")
_expansion = _load_module("agent_result_feature_expansion", "result_feature_expansion.py")
# Keep the public helper surface used by the offline analyzer and the original entry point.
MODES = _helpers.MODES
NEURAL_MODES = _helpers.NEURAL_MODES
LOCAL_MODES = _helpers.LOCAL_MODES
DIAGNOSTIC_MODES = _helpers.DIAGNOSTIC_MODES
SQUARE_MODES = _helpers.SQUARE_MODES
ADAGRAD_MODES = _helpers.ADAGRAD_MODES
BASIS_MODES = _helpers.BASIS_MODES
SHARED_ARCHITECTURE = _helpers.SHARED_ARCHITECTURE
LOCAL_ARCHITECTURE = _helpers.LOCAL_ARCHITECTURE
SQUARE_ARCHITECTURE = _helpers.SQUARE_ARCHITECTURE
BASIS_ARCHITECTURE = _helpers.BASIS_ARCHITECTURE
FEATURE_PI = _helpers.FEATURE_PI
EXPERIMENTS = _helpers.EXPERIMENTS
LEGACY_RESOURCE_FIELDS = _helpers.LEGACY_RESOURCE_FIELDS
RESOURCE_SCOPE = _helpers.RESOURCE_SCOPE
FEATURE_RESOURCE_SCOPE = _helpers.FEATURE_RESOURCE_SCOPE
METRIC_FIELDS = _helpers.METRIC_FIELDS
COUNTER_FIELDS = _helpers.COUNTER_FIELDS
CHECKPOINT_FIELDS = _helpers.CHECKPOINT_FIELDS
BASIS_CHECKPOINT_FIELDS = _helpers.BASIS_CHECKPOINT_FIELDS
PREDICTION_TOLERANCE = _helpers.PREDICTION_TOLERANCE
load_json = _helpers.load_json
integer = _helpers.integer
number = _helpers.number
schema = _helpers.schema
protocol_version = _helpers.protocol_version
modes_for = _helpers.modes_for
neural_modes_for = _helpers.neural_modes_for
basis_modes_for = _helpers.basis_modes_for
persisted_modes_for = _helpers.persisted_modes_for
isolated_modes_for = _helpers.isolated_modes_for
architecture_for_mode = _helpers.architecture_for_mode
neural_shape = _helpers.neural_shape
architecture_modes_for = _helpers.architecture_modes_for
validate_config = _helpers.validate_config
grids = _helpers.grids
evaluation_cases = _helpers.evaluation_cases
checkpoint_weights = _helpers.checkpoint_weights
basis_checkpoint = _helpers.basis_checkpoint
basis_value = _helpers.basis_value
basis_step = _helpers.basis_step
neural_step = _helpers.neural_step
prediction_step = _helpers.prediction_step
square_batch_gradient = _helpers.square_batch_gradient
oracle_step = _helpers.oracle_step
neural_prediction_records = _helpers.neural_prediction_records
basis_prediction_records = _helpers.basis_prediction_records
parameter_bits = _helpers.parameter_bits
derive_metrics = _helpers.derive_metrics
SELECTIVE_MODES = _helpers.SELECTIVE_MODES
EXPANSION_ARCHITECTURE = _helpers.EXPANSION_ARCHITECTURE
EXPANSION_CHECKPOINT_FIELDS = _helpers.EXPANSION_CHECKPOINT_FIELDS
SELECTIVE_METRIC_FIELDS = _helpers.SELECTIVE_METRIC_FIELDS
SELECTIVE_PREDICTION_KIND = _helpers.SELECTIVE_PREDICTION_KIND
EXPANSION_RESOURCE_SCOPE = _helpers.EXPANSION_RESOURCE_SCOPE
selective_modes_for = _helpers.selective_modes_for
expansion_checkpoint = _helpers.expansion_checkpoint
expansion_value = _helpers.expansion_value
selective_refusal = _helpers.selective_refusal
selective_step = _helpers.selective_step
selective_prediction_record = _helpers.selective_prediction_record
selective_prediction_records = _helpers.selective_prediction_records
validate_selective_record = _helpers.validate_selective_record
derive_selective_metrics = _helpers.derive_selective_metrics

ARTIFACTS = CONFIG = EXE = REFERENCE = None


class ArtifactTests(_expansion.ExpansionChecks, _feature.FeatureSelectionChecks, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_json(CONFIG)
        validate_config(cls.config)
        cls.modes = modes_for(cls.config)
        cls.neural_modes = neural_modes_for(cls.config)
        cls.persisted_modes = persisted_modes_for(cls.config)
        cls.selective_modes = selective_modes_for(cls.config)
        cls.training_modes = tuple(mode for mode in cls.neural_modes if mode != "frozen")
        cls.artifacts = ARTIFACTS
        cls.config_path = CONFIG
        cls.report = load_json(ARTIFACTS / "results.json")
        schema(cls.report, "results")
        if cls.report.get("experiment") != EXPERIMENTS[protocol_version(cls.config)]:
            raise ValueError("results.experiment disagrees with config.protocolVersion")
        for field in ("naturalLanguageGeneralizationTested", "powerMeasured"):
            if cls.report.get(field) is not False:
                raise ValueError(f"results.{field} must remain false for this toy experiment")
        cls.runs = cls.report.get("runs")
        if not isinstance(cls.runs, list) or not cls.runs:
            raise ValueError("results.runs must be a nonempty array")
        cls.training_grid, cls.evaluation_grid = grids(cls.config)
        cls.predictions = {}
        cls.checkpoints = {}

    def records(self, run, mode):
        key = (run["id"], mode)
        if key not in self.predictions:
            path = ARTIFACTS / f"{run['id']}-{mode}-predictions.json"
            document = load_json(path)
            schema(document, str(path))
            records = document.get("records")
            self.assertIsInstance(records, list, str(path))
            self.assertTrue(records, f"{path}: no prediction records")
            self.predictions[key] = records
        return self.predictions[key]

    def checkpoint(self, run, mode, stage=None):
        key = (run["id"], mode, stage)
        if key not in self.checkpoints:
            suffix = mode if stage is None else f"stage{stage}-{mode}"
            document = load_json(ARTIFACTS / f"{run['id']}-{suffix}.json")
            if mode in selective_modes_for(self.config):
                expansion_checkpoint(document, mode)
            elif mode in basis_modes_for(self.config):
                basis_checkpoint(document)
            else:
                checkpoint_weights(document, self.config, mode)
                self.assertEqual(set(document), set(CHECKPOINT_FIELDS),
                                 "neural inference checkpoint schema must stay unchanged")
            self.checkpoints[key] = document
        return self.checkpoints[key]

    def assert_close(self, actual, expected, context, tolerance=PREDICTION_TOLERANCE):
        number(actual, context)
        number(expected, context)
        self.assertLessEqual(abs(actual - expected), tolerance, f"{context}: {actual!r} != {expected!r}")

    def model_map(self, models, context):
        self.assertIsInstance(models, list, context)
        for model in models:
            self.assertIsInstance(model, dict, context)
        self.assertEqual(Counter(model.get("mode") for model in models), Counter(self.modes), context)
        for model in models:
            label = f"{context}/{model['mode']}"
            self.assertIsInstance(model.get("singleMae"), list, label)
            self.assertEqual(len(model["singleMae"]), 4, label)
            for value in model["singleMae"]:
                self.assertGreaterEqual(number(value, label), 0, label)
            for field in METRIC_FIELDS:
                self.assertGreaterEqual(number(model.get(field), f"{label}/{field}"), 0, label)
            self.assertLessEqual(model["successRate"], 1, label)
            for field in COUNTER_FIELDS:
                integer(model.get(field), f"{label}/{field}")
        return {model["mode"]: model for model in models}

    def final_model_maps(self, run):
        last = self.model_map(run["stages"][-1]["models"], f"{run['id']}/lastStage")
        final = self.model_map(run.get("finalModels"), f"{run['id']}/finalModels")
        for mode in self.modes:
            self.assertEqual(final[mode], last[mode],
                             f"{run['id']}/{mode}: finalModels differs from last stage")
        return last, final

    def assert_model_metrics(self, model, metrics, context):
        for operation in range(4):
            self.assert_close(model["singleMae"][operation], metrics["singleMae"][operation],
                              f"{context}/singleMae[{operation}]")
        for field in METRIC_FIELDS:
            self.assert_close(model[field], metrics[field], f"{context}/{field}")
        for field in ("compositionCount", "outOfRange"):
            self.assertEqual(model[field], metrics[field], f"{context}/{field}")

    def test_config_runs_and_budgets(self):
        self.assert_protocol_three_fixed_contract()
        self.assert_protocol_four_fixed_contract()
        self.assert_protocol_five_fixed_contract()
        self.assertTrue(set(self.training_grid).isdisjoint(self.evaluation_grid))
        for value in self.evaluation_grid:
            self.assertFalse(any(abs(value - train) <= 1e-12 for train in self.training_grid))
        expected_runs = {
            (seed, order) for seed in self.config["seeds"] for order in ("forward", "reverse")
        }
        observed_runs, identifiers = set(), set()
        updates = self.config["updatesPerStage"]
        batch = self.config["batchSize"]
        for run in self.runs:
            with self.subTest(run=run.get("id")):
                seed = integer(run.get("seed"), "run.seed")
                pair = (seed, run.get("order"))
                self.assertIn(pair, expected_runs)
                self.assertNotIn(pair, observed_runs)
                observed_runs.add(pair)
                self.assertEqual(run.get("id"), f"s{seed}-{pair[1]}")
                self.assertNotIn(run["id"], identifiers)
                identifiers.add(run["id"])
                self.assertEqual(integer(run.get("oracleQueries"), "oracleQueries"), 4 * updates * batch)
                replay = run["replay"]
                capacity = integer(replay.get("capacity"), "replay.capacity", 1)
                self.assertEqual(capacity, self.config["replayCapacity"])
                self.assertLessEqual(integer(replay.get("count"), "replay.count"), capacity)
                for field in ("duplicates", "evictions", "conflicts"):
                    integer(replay.get(field), f"replay.{field}")
                stages = run["stages"]
                self.assertEqual(len(stages), 4)
                operations = list(range(4) if pair[1] == "forward" else range(3, -1, -1))
                self.assertEqual(run.get("stageOrder"), operations)
                per_operation = replay.get("perOperation")
                self.assertIsInstance(per_operation, list)
                self.assertEqual(len(per_operation), 4)
                self.assertEqual(sum(integer(value, "replay.perOperation[]") for value in per_operation),
                                 replay["count"])
                self.assertEqual(replay["conflicts"], 0, "training oracle must not conflict")
                for index, (stage, operation) in enumerate(zip(stages, operations), 1):
                    self.assertEqual(integer(stage.get("stage"), "stage.stage", 1), index)
                    self.assertEqual(integer(stage.get("operation"), "stage.operation"), operation)
                    by_mode = self.model_map(stage["models"], f"{run['id']}/stage{index}")
                    for mode in self.modes:
                        steps = index * updates if mode in self.training_modes else 0
                        samples = steps * batch
                        self.assertEqual(by_mode[mode]["optimizerSteps"], steps)
                        self.assertEqual(by_mode[mode]["sampleUpdates"], samples)
                        self.assertLessEqual(by_mode[mode]["memoryHits"], by_mode[mode]["memoryQueries"])
                        if mode != "memory":
                            self.assertEqual(by_mode[mode]["memoryQueries"], 0)
                            self.assertEqual(by_mode[mode]["memoryHits"], 0)
                self.final_model_maps(run)
        self.assertEqual(observed_runs, expected_runs)

    def assert_protocol_three_fixed_contract(self):
        if protocol_version(self.config) != 3:
            return
        fixed = {
            "hiddenSize": 21, "localHiddenSize": 12, "squareHiddenSize": 9,
            "updatesPerStage": 256, "batchSize": 16, "learningRate": 0.025,
            "replayCapacity": 128, "trainingGridSize": 64, "evaluationGridSize": 40,
            "maximumCompositionLength": 6, "compositionsPerLength": 192,
            "successTolerance": 0.05, "adagradEpsilon": 1e-8,
            "seeds": [101, 202, 303, 404, 505],
        }
        for field, expected in fixed.items():
            self.assertEqual(self.config[field], expected, f"protocol 3 fixed config: {field}")
        self.assertEqual([(rule.get("quadratic", 0), rule["slope"], rule["offset"])
                          for rule in self.config["rules"]],
                         [(0.30, 0.35, 0.15), (-0.25, -0.30, -0.20),
                          (0.35, 0.20, -0.10), (-0.20, 0.45, 0.05)])
        self.assertEqual(len(self.modes), 11)
        self.assertEqual(len(self.neural_modes), 8)
        self.assertEqual(len(self.training_modes), 7)
        self.assertEqual(len(self.runs), 10)
        self.assertEqual(len(self.runs) * 4 * len(self.neural_modes), 320)
        self.assertEqual(sum(len(operations) > 1 for _, operations in evaluation_cases(self.config)), 656)
        old_evaluation = [-0.97 + 1.94 * (i + 0.5) / 32 for i in range(32)]
        for value in self.evaluation_grid:
            for excluded in (self.training_grid, old_evaluation):
                self.assertFalse(any(abs(value - other) <= 1e-12 for other in excluded),
                                 "protocol 3 evaluation starts must avoid training and protocol 2 starts")

    def test_oracle_grids_and_final_metrics(self):
        expected_cases = tuple(evaluation_cases(self.config))
        for run in self.runs:
            last_models, final_models = self.final_model_maps(run)
            reference_cases = None
            for mode in self.modes:
                with self.subTest(run=run["id"], mode=mode):
                    records = self.records(run, mode)
                    self.assertEqual(len(records), len(expected_cases), "deterministic evaluation case count changed")
                    singles, lengths, cases = Counter(), Counter(), []
                    composition_sequences = set()
                    for index, record in enumerate(records):
                        context = f"{run['id']}/{mode}/record {index}"
                        state = number(record["input"], context)
                        matches = [i for i, x in enumerate(self.evaluation_grid) if abs(x - state) <= 1e-12]
                        self.assertEqual(len(matches), 1, f"{context}: input outside evaluation grid")
                        self.assertFalse(any(abs(x - state) <= 1e-12 for x in self.training_grid), context)
                        operations = record["operations"]
                        expected_input, expected_operations = expected_cases[index]
                        self.assert_close(record["input"], expected_input, f"{context}/case input", 1e-12)
                        self.assertEqual(operations, list(expected_operations), f"{context}/case operations")
                        self.assertIsInstance(operations, list, context)
                        self.assertGreaterEqual(len(operations), 1, context)
                        self.assertLessEqual(len(operations), self.config["maximumCompositionLength"], context)
                        self.assertIsInstance(record["expected"], list, context)
                        self.assertIsInstance(record["predicted"], list, context)
                        self.assertEqual(len(record["expected"]), len(operations), context)
                        self.assertEqual(len(record["predicted"]), len(operations), context)
                        for step, operation in enumerate(operations):
                            self.assertLess(integer(operation, context), 4, context)
                            state = oracle_step(self.config, state, operation)
                            self.assert_close(record["expected"][step], state, context, 1e-12)
                            number(record["predicted"][step], context)
                        if len(operations) == 1:
                            singles[(operations[0], matches[0])] += 1
                        else:
                            sequence = tuple(operations)
                            self.assertNotIn(sequence, composition_sequences,
                                             f"{context}: repeated composition operation sequence")
                            composition_sequences.add(sequence)
                            lengths[len(operations)] += 1
                        cases.append((record["input"], operations, record["expected"]))
                    self.assertEqual(singles, Counter({(op, i): 1 for op in range(4)
                                                      for i in range(len(self.evaluation_grid))}))
                    self.assertEqual(lengths, Counter({
                        length: min(self.config["compositionsPerLength"], 4 ** length)
                        for length in range(2, self.config["maximumCompositionLength"] + 1)
                    }))
                    if reference_cases is None:
                        reference_cases = cases
                    else:
                        self.assertEqual(cases, reference_cases, "modes must use identical evaluation cases")
                    metrics = derive_metrics(records, self.config["successTolerance"])
                    for location, models in (("lastStage", last_models), ("finalModels", final_models)):
                        self.assert_model_metrics(models[mode], metrics, f"{run['id']}/{location}/{mode}")
                    print(f"RESULT {run['id']} {mode}: singleMae={metrics['singleMae']} "
                          f"compositionMae={metrics['compositionMae']:.12g} "
                          f"trajectoryMae={metrics['trajectoryMae']:.12g} "
                          f"successRate={metrics['successRate']:.12g}", flush=True)

    def test_python_network_and_frozen_weights(self):
        frozen_by_seed = {}
        for run in self.runs:
            for mode in self.neural_modes:
                with self.subTest(run=run["id"], mode=mode):
                    checkpoint = self.checkpoint(run, mode)
                    weights = checkpoint["weights"]
                    initial = checkpoint.get("initialWeights", run.get("initialWeights"))
                    self.assertIsInstance(initial, list, f"{run['id']}/{mode}: missing initialWeights")
                    self.assertEqual(len(initial), len(weights))
                    for value in initial:
                        number(value, "initialWeights[]")
                    self.assertIs(checkpoint.get("trainingResumeSupported"), False)
                    final = self.final_model_maps(run)[1][mode]
                    for field in ("optimizerSteps", "sampleUpdates"):
                        self.assertEqual(integer(checkpoint.get(field), f"checkpoint.{field}"), final[field])
                    for index, record in enumerate(self.records(run, mode)):
                        state = record["input"]
                        for step, operation in enumerate(record["operations"]):
                            state = neural_step(weights, checkpoint["hiddenSize"], state, operation,
                                                checkpoint["architecture"])
                            self.assert_close(record["predicted"][step], state,
                                              f"{run['id']}/{mode}/network record {index} step {step}")
                    if mode == "frozen":
                        self.assertEqual(weights, initial, "frozen weights changed from initialization")
                        if run["seed"] in frozen_by_seed:
                            self.assertEqual(weights, frozen_by_seed[run["seed"]],
                                             "forward/reverse must share frozen initialization")
                        frozen_by_seed[run["seed"]] = weights

    def test_stage_neural_checkpoints_and_independent_metrics(self):
        if protocol_version(self.config) < 2:
            self.skipTest("stage checkpoints require protocol 2 or later")
        expected_ids = {f"s{seed}-{order}" for seed in self.config["seeds"]
                        for order in ("forward", "reverse")}
        self.assertEqual(Counter(run["id"] for run in self.runs), Counter(expected_ids))
        expected_files = {f"{run_id}-stage{stage}-{mode}.json" for run_id in expected_ids
                          for stage in range(1, 5) for mode in self.neural_modes}
        observed_files = {path.name for path in ARTIFACTS.glob("*-stage*.json")}
        expected_all = {f"{run_id}-stage{stage}-{mode}.json" for run_id in expected_ids
                        for stage in range(1, 5) for mode in self.persisted_modes}
        expected_all |= {f"{run_id}-stage{stage}-{mode}.json" for run_id in expected_ids
                         for stage in range(1, 5) for mode in self.selective_modes}
        self.assertEqual(observed_files, expected_all, "stage checkpoint file set is incomplete or unexpected")
        observed_neural = {name for name in observed_files
                           if any(name.endswith(f"-{mode}.json") for mode in self.neural_modes)}
        self.assertEqual(observed_neural, expected_files, "the complete neural stage set must remain unchanged")
        for run in self.runs:
            self.assertEqual(len(run["stages"]), 4)
            operations = list(range(4) if run["order"] == "forward" else range(3, -1, -1))
            for index, stage in enumerate(run["stages"], 1):
                self.assertEqual(stage["stage"], index)
                self.assertEqual(stage["operation"], operations[index - 1])
                models = self.model_map(stage["models"], f"{run['id']}/stage{index}")
                for mode in self.neural_modes:
                    with self.subTest(run=run["id"], stage=index, mode=mode):
                        context = f"{run['id']}/stage{index}/{mode}"
                        snapshot = self.checkpoint(run, mode, stage=index)
                        final = self.checkpoint(run, mode)
                        initial = snapshot.get("initialWeights")
                        checkpoint_weights({**snapshot, "weights": initial}, self.config, mode)
                        final_initial = final.get("initialWeights")
                        checkpoint_weights({**final, "weights": final_initial}, self.config, mode)
                        self.assertEqual(parameter_bits(initial), parameter_bits(final_initial),
                                         f"{context}: initial snapshot identity changed")
                        self.assertIs(snapshot.get("trainingResumeSupported"), False)
                        steps = index * self.config["updatesPerStage"] if mode in self.training_modes else 0
                        samples = steps * self.config["batchSize"]
                        for field, expected in (("optimizerSteps", steps), ("sampleUpdates", samples)):
                            self.assertEqual(integer(snapshot.get(field), f"{context}/{field}"), expected)
                            self.assertEqual(models[mode][field], expected, context)
                        for field in ("memoryQueries", "memoryHits"):
                            self.assertEqual(models[mode][field], 0, context)
                        metrics = derive_metrics(neural_prediction_records(self.config, snapshot),
                                                 self.config["successTolerance"])
                        self.assert_model_metrics(models[mode], metrics, context)
                        if mode == "frozen":
                            self.assertEqual(parameter_bits(snapshot["weights"]), parameter_bits(initial),
                                             f"{context}: frozen stage weights changed")
                        if index == 4:
                            self.assertEqual(parameter_bits(snapshot["weights"]), parameter_bits(final["weights"]),
                                             f"{context}: final stage and final checkpoint weights differ")
        print(f"VERIFY independent stage metrics: {len(expected_files)} neural checkpoints checked", flush=True)

    def test_local_sgd_stage_parameter_isolation(self):
        modes = isolated_modes_for(self.config)
        if not modes:
            self.skipTest("local module isolation requires protocol 2 or later stage checkpoints")
        for run in self.runs:
            operations = list(range(4) if run["order"] == "forward" else range(3, -1, -1))
            self.assertEqual(len(run["stages"]), 4)
            for mode in modes:
                final = self.checkpoint(run, mode)
                stride = neural_shape(self.config, final["architecture"])[2]
                initial = final.get("initialWeights")
                checkpoint_weights({**final, "weights": initial}, self.config, mode)
                previous = initial
                learned = set()
                for index, (stage, operation) in enumerate(zip(run["stages"], operations), 1):
                    with self.subTest(run=run["id"], mode=mode, stage=index, operation=operation):
                        self.assertEqual(stage["operation"], operation)
                        snapshot = self.checkpoint(run, mode, stage=index)
                        self.assertEqual(parameter_bits(snapshot["initialWeights"]), parameter_bits(initial))
                        current = snapshot["weights"]
                        for module in range(4):
                            block = slice(module * stride, (module + 1) * stride)
                            actual = parameter_bits(current[block])
                            before = parameter_bits(previous[block])
                            context = f"{run['id']}/stage{index}/{mode}/module{module}"
                            if module == operation:
                                self.assertNotEqual(actual, before, f"{context}: current module did not learn")
                            else:
                                self.assertEqual(actual, before,
                                                 f"{context}: another operation's update changed this block")
                            if module not in learned and module != operation:
                                self.assertEqual(actual, parameter_bits(initial[block]),
                                                 f"{context}: future module differs from initialization")
                        learned.add(operation)
                        previous = current
                self.assertEqual(parameter_bits(previous), parameter_bits(final["weights"]),
                                 f"{run['id']}/{mode}: isolated last-stage parameters differ from final")

    def test_resources_and_parameter_counts(self):
        shared_hidden = self.config["hiddenSize"]
        shared_count = 7 * shared_hidden + 1
        for run in self.runs:
            with self.subTest(run=run["id"]):
                resources = run.get("resources")
                self.assertIsInstance(resources, dict)
                expected = {
                    "parameterBytesPerNeuralModel": shared_count * 8,
                    "gradientBytesPerNeuralModel": shared_count * 8,
                    "activationBytesPerNeuralModel": shared_hidden * 8,
                    "replayRecordNumericPayloadBound": self.config["replayCapacity"] * 28,
                    "currentBatchNumericPayloadBound": self.config["batchSize"] * 24,
                    "affineStatisticsNumericPayload": 4 * 36,
                }
                for field, value in expected.items():
                    self.assertEqual(integer(resources.get(field), f"resources.{field}"), value)
                self.assertEqual(resources.get("scope"), RESOURCE_SCOPE)
                quadratic_payloads = {"quadraticStatisticsNumericPayload": 4 * (4 + 7 * 8),
                                      "quadraticPredictionTemporaryNumericPayload": 12 * 8}
                for field, value in quadratic_payloads.items():
                    if protocol_version(self.config) >= 2:
                        self.assertEqual(integer(resources.get(field), f"resources.{field}"), value)
                    else:
                        self.assertNotIn(field, resources)
                models = resources.get("perNeuralModel")
                self.assertIsInstance(models, list)
                self.assertTrue(all(isinstance(model, dict) for model in models))
                self.assertEqual(Counter(model.get("mode") for model in models), Counter(self.neural_modes))
                for model in models:
                    mode = model["mode"]
                    architecture = architecture_for_mode(mode)
                    hidden, count, active = neural_shape(self.config, architecture)
                    self.assertEqual(model.get("architecture"), architecture)
                    for field, value in (("parameterCount", count), ("activeParameterCount", active),
                                         ("hiddenSize", hidden)):
                        self.assertEqual(integer(model.get(field), f"resources.{mode}.{field}", 1), value)
                    checkpoint = self.checkpoint(run, mode)
                    self.assertEqual(len(checkpoint["weights"]), count)
                    self.assertEqual(checkpoint["architecture"], architecture)
                    self.assertEqual(checkpoint["hiddenSize"], hidden)
                    self.assertEqual(count, shared_count, "neural models must have equal fixed capacity")
                    if protocol_version(self.config) >= 3:
                        optimizer = "adagrad" if mode in ADAGRAD_MODES else ("none" if mode == "frozen" else "sgd")
                        self.assertIsInstance(model.get("optimizer"), str)
                        self.assertEqual(model["optimizer"], optimizer)
                        payload = count * 8 if mode in ADAGRAD_MODES else 0
                        self.assertEqual(integer(model.get("optimizerStateNumericPayload"),
                                                 f"resources.{mode}.optimizerStateNumericPayload"), payload)
                        self.assertEqual(integer(model.get("activationNumericPayload"),
                                                 f"resources.{mode}.activationNumericPayload"), hidden * 8)
                    else:
                        for field in ("optimizer", "optimizerStateNumericPayload", "activationNumericPayload"):
                            self.assertNotIn(field, model, "protocol 1/2 resources must stay unchanged")
                self.assert_feature_selection_resources(run)
                self.assertGreaterEqual(number(run.get("trainingMillisecondsAllLearners"),
                                               "trainingMillisecondsAllLearners"), 0)
                integer(run.get("benchmarkMicroseconds"), "benchmarkMicroseconds")
                self.assertEqual(integer(run.get("benchmarkTransitions"), "benchmarkTransitions", 1),
                                 self.config["benchmarkIterations"])
                number(run.get("benchmarkChecksum"), "benchmarkChecksum")

    def test_paired_initialization_and_local_retention(self):
        initial_by_seed = {}
        version = protocol_version(self.config)
        for run in self.runs:
            with self.subTest(run=run["id"]):
                groups = [("frozen", "sgd", "replay")]
                if version >= 2:
                    groups.append((*LOCAL_MODES, "local-adagrad") if version >= 3 else LOCAL_MODES)
                if version >= 3:
                    groups.append(SQUARE_MODES)
                for group in groups:
                    checkpoint = self.checkpoint(run, group[0])
                    initial = checkpoint["initialWeights"]
                    checkpoint_weights({**checkpoint, "weights": initial}, self.config, group[0])
                    for mode in group:
                        paired = self.checkpoint(run, mode)["initialWeights"]
                        self.assertEqual(parameter_bits(paired), parameter_bits(initial),
                                         f"{run['id']}/{mode}: paired initialization changed")
                        key = (run["seed"], mode)
                        if key in initial_by_seed:
                            self.assertEqual(parameter_bits(paired), initial_by_seed[key],
                                             f"{run['id']}/{mode}: phase order changed initialization")
                        initial_by_seed[key] = parameter_bits(paired)
                    architecture = checkpoint["architecture"]
                    hidden, _, active = neural_shape(self.config, architecture)
                    if architecture != SHARED_ARCHITECTURE:
                        random_count = (3 if architecture == SQUARE_ARCHITECTURE else 2) * hidden
                        for operation in range(4):
                            start = operation * active
                            for value in initial[start:start + random_count]:
                                self.assertGreaterEqual(number(value, f"{architecture} initial a/b/d"), -0.35)
                                self.assertLess(value, 0.35)
                            self.assertEqual(initial[start + random_count:start + active], [0.0] * (hidden + 1))
                    for operation in range(4):
                        for state in self.evaluation_grid:
                            self.assertEqual(neural_step(initial, hidden, state, operation, architecture), state,
                                             f"{run['id']}/{group[0]}: initial prediction must be identity")
                for mode in isolated_modes_for(self.config):
                    learned = {}
                    for stage in run["stages"]:
                        model = self.model_map(stage["models"], f"{run['id']}/stage{stage['stage']}")[mode]
                        for operation, value in learned.items():
                            self.assertEqual(model["singleMae"][operation], value,
                                             f"{run['id']}/{mode}/op{operation}: later stage changed MAE")
                        learned[stage["operation"]] = model["singleMae"][stage["operation"]]
                    final = self.final_model_maps(run)[1][mode]
                    for operation, value in learned.items():
                        self.assertEqual(final["singleMae"][operation], value,
                                         f"{run['id']}/{mode}/op{operation}: final MAE changed")

    def test_selftest_reports(self):
        for variant in ("development", "release"):
            with self.subTest(variant=variant):
                document = load_json(ARTIFACTS / f"selftest-{variant}.json")
                schema(document, f"selftest-{variant}")
                for field in ("passed", "gridDisjoint", "localLossReduced"):
                    self.assertIs(document.get(field), True)
                error = number(document.get("maximumNormalizedGradientError"), "gradient error")
                self.assertGreaterEqual(error, 0)
                self.assertLessEqual(error, self.config["gradientTolerance"])
                replay = document.get("replay")
                self.assertIsInstance(replay, dict)
                self.assertEqual(integer(replay.get("capacity"), "selftest.replay.capacity"), 8)
                self.assertEqual(integer(replay.get("count"), "selftest.replay.count"), 8)
                self.assertGreaterEqual(integer(replay.get("duplicates"), "selftest.replay.duplicates"), 400)
                self.assertGreater(integer(replay.get("evictions"), "selftest.replay.evictions"), 0)
                self.assertEqual(integer(replay.get("conflictsRejected"), "selftest.replay.conflictsRejected"), 1)
                local_fields = ("maximumLocalNormalizedGradientError", "localModulesIsolated",
                                "quadraticBaselineChecked")
                if protocol_version(self.config) >= 2:
                    error = number(document.get(local_fields[0]), local_fields[0])
                    self.assertGreaterEqual(error, 0)
                    self.assertLessEqual(error, self.config["gradientTolerance"])
                    for field in local_fields[1:]:
                        self.assertIs(document.get(field), True)
                else:
                    for field in local_fields:
                        self.assertNotIn(field, document, "protocol 1 selftest fields must stay unchanged")
                square_fields = ("maximumSquareNormalizedGradientError", "squareModulesIsolated", "adagradChecked")
                if protocol_version(self.config) >= 3:
                    error = number(document.get(square_fields[0]), square_fields[0])
                    self.assertGreaterEqual(error, 0)
                    self.assertLessEqual(error, self.config["gradientTolerance"])
                    for field in square_fields[1:]:
                        self.assertIs(document.get(field), True)
                    self.assertIsInstance(document.get("optimizerTrace"), dict)
                else:
                    for field in (*square_fields, "optimizerTrace"):
                        self.assertNotIn(field, document, "protocol 1/2 selftest fields must stay unchanged")
                if protocol_version(self.config) >= 4:
                    self.assertIs(document.get("featureSelectionChecked"), True)
                else:
                    for field in ("featureSelectionChecked", "featureSelectionTrace"):
                        self.assertNotIn(field, document, "protocol 1/2/3 selftest fields must stay unchanged")
                if protocol_version(self.config) == 5:
                    self.assertIs(document.get("featureExpansionChecked"), True)
                else:
                    for field in ("featureExpansionChecked", "featureExpansionTrace"):
                        self.assertNotIn(field, document, "protocol 1/2/3/4 selftest fields must stay unchanged")

    def test_optimizer_trace_independent_update(self):
        if protocol_version(self.config) < 3:
            self.skipTest("independent AdaGrad trace verification requires protocol 3")
        batches = (
            ([-0.6, 0.4], [0, 0], [0.15, -0.2]),
            ([0.2, -0.3], [0, 2], [-0.1, 0.25]),
            ([0.2, -0.3], [0, 2], None),
        )
        for variant in ("development", "release"):
            with self.subTest(variant=variant):
                document = load_json(ARTIFACTS / f"selftest-{variant}.json")
                trace = document.get("optimizerTrace")
                self.assertIsInstance(trace, dict)
                self.assertEqual(set(trace), {"architecture", "hiddenSize", "learningRate", "epsilon",
                                              "initialWeights", "steps"})
                self.assertEqual(trace["architecture"], SQUARE_ARCHITECTURE)
                hidden = integer(trace["hiddenSize"], "optimizerTrace.hiddenSize", 1)
                self.assertEqual(hidden, 2, "trace uses its own width, independent of experiment config")
                stride = 4 * hidden + 1
                count = 4 * stride
                learning_rate = number(trace["learningRate"], "optimizerTrace.learningRate")
                epsilon = number(trace["epsilon"], "optimizerTrace.epsilon")
                self.assertGreater(learning_rate, 0)
                self.assertEqual(epsilon, 1e-8)
                initial = trace["initialWeights"]
                self.assertIsInstance(initial, list)
                self.assertEqual(len(initial), count)
                for index, value in enumerate(initial):
                    self.assert_close(value, 0.025 * ((index % 7) - 3),
                                      f"{variant}/optimizerTrace/initialWeights[{index}]", 1e-12)
                steps = trace["steps"]
                self.assertIsInstance(steps, list)
                self.assertEqual(len(steps), 3)
                weights, sum_squares = initial[:], [0.0] * count
                previous_weights, previous_squares = initial, [0.0] * count
                for index, (step, (inputs, operations, targets)) in enumerate(zip(steps, batches), 1):
                    context = f"{variant}/optimizerTrace/step{index}"
                    self.assertIsInstance(step, dict, context)
                    self.assertEqual(set(step), {"inputs", "operations", "targets", "weights", "sumSquares"}, context)
                    for field in ("inputs", "operations", "targets"):
                        self.assertIsInstance(step[field], list, f"{context}/{field}")
                        self.assertEqual(len(step[field]), 2, f"{context}/{field}")
                    for value in step["inputs"]:
                        number(value, f"{context}/inputs[]")
                    for value in step["operations"]:
                        self.assertLess(integer(value, f"{context}/operations[]"), 4)
                    for value in step["targets"]:
                        number(value, f"{context}/targets[]")
                    self.assertEqual(step["inputs"], inputs, context)
                    self.assertEqual(step["operations"], operations, context)
                    if targets is not None:
                        self.assertEqual(step["targets"], targets, context)
                    else:
                        targets = []
                        for sample, (state, operation, target) in enumerate(zip(inputs, operations, step["targets"])):
                            prediction = neural_step(weights, hidden, state, operation, SQUARE_ARCHITECTURE)
                            self.assert_close(target, prediction, f"{context}/zero-gradient target[{sample}]", 1e-12)
                            targets.append(prediction)
                        # Recreate exact-zero targets locally so libm roundoff is not amplified by epsilon.
                    gradient = square_batch_gradient(weights, hidden, inputs, operations, targets)
                    if index < 3:
                        self.assertTrue(any(value != 0.0 for value in gradient), f"{context}: degenerate gradient")
                    else:
                        for parameter, value in enumerate(gradient):
                            self.assert_close(value, 0.0, f"{context}/zero gradient[{parameter}]", 1e-12)
                    for parameter, value in enumerate(gradient):
                        sum_squares[parameter] += value * value
                        weights[parameter] -= learning_rate * value / (math.sqrt(sum_squares[parameter]) + epsilon)
                    for field, expected in (("weights", weights), ("sumSquares", sum_squares)):
                        actual = step[field]
                        self.assertIsInstance(actual, list, f"{context}/{field}")
                        self.assertEqual(len(actual), count, f"{context}/{field}")
                        for parameter, (observed, value) in enumerate(zip(actual, expected)):
                            self.assert_close(observed, value, f"{context}/{field}[{parameter}]", 1e-12)
                            if field == "sumSquares":
                                self.assertGreaterEqual(observed, 0, context)
                    for module in set(range(4)) - set(operations):
                        block = slice(module * stride, (module + 1) * stride)
                        self.assertEqual(parameter_bits(step["weights"][block]), parameter_bits(previous_weights[block]),
                                         f"{context}: inactive module weights changed")
                        self.assertEqual(parameter_bits(step["sumSquares"][block]), parameter_bits(previous_squares[block]),
                                         f"{context}: inactive optimizer state changed")
                    if index == 3:
                        self.assertEqual(parameter_bits(step["weights"]), parameter_bits(previous_weights),
                                         f"{context}: exact-zero gradient changed weights")
                        self.assertEqual(parameter_bits(step["sumSquares"]), parameter_bits(previous_squares),
                                         f"{context}: exact-zero gradient changed optimizer state")
                    previous_weights, previous_squares = step["weights"], step["sumSquares"]
        print("VERIFY independent AdaGrad trace: development/release, 3 averaged-gradient updates each", flush=True)

    def agent_command(self, action, config, checkpoint, output, *arguments, rejected=False):
        command = [str(EXE), action, str(config)]
        if checkpoint is not None:
            command.append(str(checkpoint))
        command.extend([str(output), *arguments])
        print("VERIFY subprocess " + json.dumps(command, ensure_ascii=False), flush=True)
        try:
            result = subprocess.run(command, cwd=ARTIFACTS, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=120,
                                    shell=False, check=False)
        except subprocess.TimeoutExpired as error:
            self.preserve_command_evidence(command, config, checkpoint, output, None,
                                           error.stdout, error.stderr, "timeout")
            raise
        print(f"VERIFY exit={result.returncode}", flush=True)
        if result.stdout:
            print("VERIFY stdout: " + result.stdout, flush=True)
        if result.stderr:
            print("VERIFY stderr: " + result.stderr, flush=True)
        diagnostics = result.stdout + "\n" + result.stderr
        failed = (result.returncode != (1 if rejected else 0) or "memory leak detected" in diagnostics.casefold()
                  or (rejected and ("ERROR:" not in diagnostics or output.exists())))
        if rejected or failed:
            self.preserve_command_evidence(command, config, checkpoint, output, result.returncode,
                                           result.stdout, result.stderr, "rejected" if rejected else "failed")
        self.assertEqual(result.returncode, 1 if rejected else 0, diagnostics)
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        if rejected:
            self.assertIn("ERROR:", diagnostics, "rejection must report an explicit ERROR")
            self.assertFalse(output.exists(), f"rejected command created output: {output}")
        return result

    def preserve_command_evidence(self, command, config, checkpoint, output, returncode, stdout, stderr, reason):
        root = ARTIFACTS / "verification-evidence"
        root.mkdir(exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix=f"{reason}-", dir=root))
        for source, name in ((config, "input-config.json"), (checkpoint, "input-checkpoint.json")):
            if source is not None and Path(source).is_file():
                shutil.copyfile(source, directory / name)
        if output.is_file():
            shutil.copyfile(output, directory / "unexpected-output.json")
        elif output.is_dir():
            shutil.copytree(output, directory / "unexpected-output")
        streams = []
        for value in (stdout, stderr):
            streams.append(value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or ""))
        (directory / "command.json").write_text(json.dumps({
            "command": command, "returncode": returncode, "reason": reason, "outputExists": output.exists(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        (directory / "process.log").write_text(
            f"reason={reason} exit={returncode}\nstdout:\n{streams[0]}\nstderr:\n{streams[1]}\n", encoding="utf-8"
        )
        print(f"VERIFY retained command evidence: {directory}", flush=True)

    def test_neural_restore_in_new_process_with_spaced_paths(self):
        self.assert_restores_in_new_process(self.neural_modes)
        print(f"VERIFY neural restore: {len(self.runs) * len(self.neural_modes)} final checkpoints checked", flush=True)

    def assert_restores_in_new_process(self, modes):
        tolerance = self.config["predictionRestoreTolerance"]
        with tempfile.TemporaryDirectory(prefix="restore with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            config = directory / "experiment config.json"
            shutil.copyfile(CONFIG, config)
            config_bytes = config.read_bytes()
            for run in self.runs:
                for mode in modes:
                    with self.subTest(run=run["id"], mode=mode):
                        self.checkpoint(run, mode)
                        original_path = ARTIFACTS / f"{run['id']}-{mode}.json"
                        checkpoint = directory / f"{run['id']} {mode} checkpoint.json"
                        output = directory / f"{run['id']} {mode} restored predictions.json"
                        shutil.copyfile(original_path, checkpoint)
                        before = hashlib.sha256(checkpoint.read_bytes()).digest()
                        self.agent_command("evaluate", config, checkpoint, output)
                        restored = load_json(output)
                        schema(restored, str(output))
                        original = self.records(run, mode)
                        self.assertIsInstance(restored.get("records"), list)
                        self.assertEqual(len(restored["records"]), len(original))
                        for index, (actual, expected) in enumerate(zip(restored["records"], original)):
                            self.assertEqual(actual["input"], expected["input"])
                            self.assertEqual(actual["operations"], expected["operations"])
                            for field in ("expected", "predicted"):
                                self.assertEqual(len(actual[field]), len(expected[field]))
                                for step, (a, b) in enumerate(zip(actual[field], expected[field])):
                                    self.assert_close(a, b, f"{run['id']}/{mode}/restore/{field}/{index}/{step}",
                                                      tolerance)
                        self.assertEqual(hashlib.sha256(checkpoint.read_bytes()).digest(), before,
                                         "evaluate modified its checkpoint")
                        self.assertEqual(checkpoint.read_bytes(), original_path.read_bytes())
            self.assertEqual(config.read_bytes(), config_bytes, "evaluate modified its config")

    def test_predict_dsl_protocol_equivalence_and_changed_conditions(self):
        """Check parser protocol only; this is not a natural-language test."""
        run = self.runs[0]
        modes = (*architecture_modes_for(self.config), *basis_modes_for(self.config))
        conditions = ((0.375, (0, 2, 1)), (-0.625, (0, 2, 1)), (0.375, (1, 2, 0)))
        print("VERIFY DSL parser protocol equivalence and changed conditions; no NLP claim", flush=True)
        with tempfile.TemporaryDirectory(prefix="predict protocol with spaces ", dir=ARTIFACTS) as temporary:
            for mode in modes:
                checkpoint_path = ARTIFACTS / f"{run['id']}-{mode}.json"
                checkpoint = self.checkpoint(run, mode)
                for case, (initial, operations) in enumerate(conditions):
                    forms = (
                        f"start {initial} | " + " | ".join(map(str, operations)),
                        "ops " + ",".join(map(str, operations)) + f" @ {initial}",
                    )
                    reference = None
                    for form, expression in enumerate(forms):
                        with self.subTest(mode=mode, input=initial, operations=operations, syntax=form):
                            output = Path(temporary) / f"{mode} case {case} form {form}.json"
                            self.agent_command("predict", CONFIG, checkpoint_path, output, expression)
                            document = load_json(output)
                            self.assert_close(document["input"], initial, "DSL input", 1e-12)
                            predicted = document["predicted"]
                            self.assertIsInstance(predicted, list)
                            self.assertEqual(len(predicted), len(operations))
                            state = initial
                            for step, operation in enumerate(operations):
                                state = prediction_step(checkpoint, state, operation)
                                self.assert_close(predicted[step], state, f"DSL {mode} case {case} step {step}")
                                if reference is not None:
                                    self.assert_close(predicted[step], reference[step],
                                                      f"DSL syntax equivalence {mode} case {case} step {step}",
                                                      self.config["predictionRestoreTolerance"])
                            reference = predicted

    def test_cli_rejects_overlapping_grids_and_model_size_mismatch(self):
        run = self.runs[0]
        modes = architecture_modes_for(self.config)
        with tempfile.TemporaryDirectory(prefix="invalid config with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            overlapping = copy.deepcopy(self.config)
            if protocol_version(self.config) >= 4:
                overlapping["trainingGridSize"] = 100
                overlapping["evaluationGridSize"] = 291
            else:
                overlapping["trainingGridSize"] = 101
                overlapping["evaluationGridSize"] = 97
            validate_config(overlapping)
            training, evaluation = grids(overlapping)
            self.assertTrue(any(abs(a - b) <= 1e-10 for a in training for b in evaluation))
            config = directory / "overlapping grids.json"
            config.write_text(json.dumps(overlapping, allow_nan=False), encoding="utf-8")
            output = directory / "rejected experiment"
            result = self.agent_command("experiment", config, None, output, rejected=True)
            self.assertIn("Training and evaluation grids overlap", result.stdout + result.stderr)

            mismatched = copy.deepcopy(self.config)
            if protocol_version(self.config) >= 3:
                shape = (69, 40, 30) if self.config["hiddenSize"] != 69 else (21, 12, 9)
                mismatched["hiddenSize"], mismatched["localHiddenSize"], mismatched["squareHiddenSize"] = shape
            elif protocol_version(self.config) == 2:
                hidden, local = (9, 5) if self.config["hiddenSize"] != 9 else (21, 12)
                mismatched["hiddenSize"], mismatched["localHiddenSize"] = hidden, local
            else:
                mismatched["hiddenSize"] = 2 if self.config["hiddenSize"] != 2 else 3
            validate_config(mismatched)
            config = directory / "mismatched model size.json"
            config.write_text(json.dumps(mismatched, allow_nan=False), encoding="utf-8")
            for mode in modes:
                checkpoint = ARTIFACTS / f"{run['id']}-{mode}.json"
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(mode=mode, command=action):
                        output = directory / f"rejected {mode} {action}.json"
                        result = self.agent_command(action, config, checkpoint, output, *arguments, rejected=True)
                        self.assertIn("Configuration/model size mismatch", result.stdout + result.stderr)

            if protocol_version(self.config) >= 3:
                self.checkpoint(run, "square-sgd")
                checkpoint = ARTIFACTS / f"{run['id']}-square-sgd.json"
                for version in (1, 2):
                    legacy = copy.deepcopy(self.config)
                    legacy["protocolVersion"] = version
                    for rule in legacy["rules"]:
                        for field in ("sine", "absolute", "cubic", "inputSine", "inputAbsolute"):
                            rule.pop(field, None)
                        if version == 1:
                            rule["quadratic"] = 0.0
                    validate_config(legacy)
                    config = directory / f"protocol {version}.json"
                    config.write_text(json.dumps(legacy, allow_nan=False), encoding="utf-8")
                    for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                        with self.subTest(protocol=version, mode="square-sgd", command=action):
                            output = directory / f"rejected protocol {version} square {action}.json"
                            result = self.agent_command(action, config, checkpoint, output, *arguments, rejected=True)
                            self.assertIn("Configuration/model size mismatch", result.stdout + result.stderr)

    def test_corrupt_checkpoints_are_rejected(self):
        modes = architecture_modes_for(self.config)
        mutations = {
            "missing weights": lambda item: item.pop("weights"),
            "wrong weights length": lambda item: item["weights"].pop(),
            "NaN string weight": lambda item: item["weights"].__setitem__(0, "NaN"),
            "wrong schema version": lambda item: item.__setitem__("schemaVersion", 999),
            "unknown architecture": lambda item: item.__setitem__("architecture", "unknown-transition-v999"),
            "wrong hidden size": lambda item: item.__setitem__("hiddenSize", item["hiddenSize"] + 1),
            "wrong operations": lambda item: item.__setitem__("operationCount", 3),
            "wrong weights type": lambda item: item.__setitem__("weights", {"0": 0.0}),
        }
        with tempfile.TemporaryDirectory(prefix="bad checkpoints with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            config = directory / "experiment config.json"
            shutil.copyfile(CONFIG, config)
            for mode in modes:
                base = self.checkpoint(self.runs[0], mode)
                for name, mutate in mutations.items():
                    with self.subTest(mode=mode, corruption=name):
                        malformed = copy.deepcopy(base)
                        mutate(malformed)
                        checkpoint = directory / f"{mode} {name}.json"
                        checkpoint.write_text(json.dumps(malformed, allow_nan=False), encoding="utf-8")
                        output = directory / f"{mode} {name} output.json"
                        self.agent_command("evaluate", config, checkpoint, output, rejected=True)


ReferenceTests = _reference.ReferenceTests
ReferenceTests.__module__ = __name__


def main():
    global ARTIFACTS, CONFIG, EXE, REFERENCE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--reference", type=Path,
                        help="read-only archive with the same protocol (1/2/3/4/5) and config for exact regression")
    arguments, remaining = parser.parse_known_args()
    ARTIFACTS = arguments.artifacts.expanduser().resolve()
    CONFIG = arguments.config.expanduser().resolve()
    EXE = arguments.exe.expanduser().resolve()
    REFERENCE = arguments.reference.expanduser().resolve() if arguments.reference else None
    if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not EXE.is_file():
        parser.error("--artifacts must be a directory; --config and --exe must be existing files")
    if REFERENCE is not None and not REFERENCE.is_dir():
        parser.error("--reference must be an existing artifact directory")
    if REFERENCE is not None and (ARTIFACTS == REFERENCE or ARTIFACTS.is_relative_to(REFERENCE)):
        parser.error("--artifacts must be outside the read-only reference archive")
    _reference.ARTIFACTS, _reference.CONFIG, _reference.REFERENCE = ARTIFACTS, CONFIG, REFERENCE
    sys.argv[:] = [sys.argv[0], *remaining]
    print(f"VERIFY artifacts={ARTIFACTS}\nVERIFY config={CONFIG}\nVERIFY exe={EXE}", flush=True)
    if REFERENCE is not None:
        print(f"VERIFY reference={REFERENCE} (read-only, same protocol and config required)", flush=True)
    unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
