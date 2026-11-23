"""Protocol 5 verification with independent covariance fits and selective trajectories."""

import copy
import hashlib
import importlib.util
import json
import math
import shutil
import tempfile
from collections import Counter
from pathlib import Path


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


h = _load_module("agent_expansion_helpers", "result_helpers.py")
f = _load_module("agent_expansion_fit", "result_feature_selection.py")
COUNTER_FIELDS = (
    "observedSamples", "fitSamples", "selectionSamples", "confirmationSamples",
    "candidateFitObservations", "candidateFitPointInsertions", "solveCount", "selectionPredictions",
    "confirmationPredictions", "refitPointInsertions", "expansionOperations",
)
REPORT_FIELDS = {
    "operations", *COUNTER_FIELDS, "trainerStateNumericPayloadBound",
    "solveTemporaryNumericPayloadBound", "maximumMse", "maximumAbsoluteError",
}
EVIDENCE_FIELDS = {
    "operation", "fitSamples", "selectionSamples", "confirmationSamples", "candidateCount", "expanded",
    "gridCounts", "selectedFeatures", "statuses", "reasons", "candidateCoefficients", "selectionMse",
    "selectionMaxError", "refitCoefficients", "confirmationMse", "confirmationMaxError",
}
FLOAT_EVIDENCE_FIELDS = (
    "candidateCoefficients", "selectionMse", "selectionMaxError", "refitCoefficients",
    "confirmationMse", "confirmationMaxError",
)
RULE_FIELDS = ("quadratic", "slope", "offset", "sine", "absolute", "cubic", "inputSine", "inputAbsolute")
FROZEN_RULES = (
    ((0.22, 0.20, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0),
     (0.0, -0.15, 0.10, 0.0, 0.0, 0.24, 0.0, 0.0),
     (0.0, 0.10, -0.05, 0.16, 0.0, 0.0, 0.0, 0.0),
     (0.20, 0.10, 0.05, 0.15, 0.0, 0.0, 0.0, 0.0)),
    ((0.0, -0.10, -0.05, 0.0, 0.0, 0.0, 0.18, 0.0),
     (0.0, 0.20, 0.05, 0.0, -0.20, 0.0, 0.0, 0.0),
     (0.0, 0.10, -0.05, 0.0, 0.0, 0.0, 0.0, -0.22),
     (0.0, -0.10, 0.05, 0.12, 0.18, 0.0, 0.0, 0.0)),
)


def numeric_payload_bounds(grid_size):
    return 64 * grid_size + 1816, 4 * grid_size + 1352


def coefficient_step(coefficients, state, kind):
    offset, slope, amplitude = coefficients
    return h.number(offset + slope * state + amplitude * h.expansion_value(state, kind),
                    "independent expansion prediction")


def score(coefficients, kind, grid, targets, indices):
    errors = [abs(coefficient_step(coefficients, grid[index], kind) - targets[index]) for index in indices]
    if not errors:
        raise ValueError("independent expansion scoring requires reserved points")
    return math.fsum(error * error for error in errors) / len(errors), max(errors)


def reconstruct_evidence(grid, targets, counts, maximum_mse, maximum_absolute_error, operation=0):
    """Use only fit labels for candidates, selection for choice, and confirmation for acceptance."""
    size = len(grid)
    if not 8 <= size <= 1024 or size % 4 or size != len(targets) or size != len(counts):
        raise ValueError("independent expansion fit requires aligned bounded grids divisible by four")
    for value in grid:
        h.number(value, "independent expansion grid")
    for target in targets:
        h.number(target, "independent expansion target")
    for count in counts:
        h.integer(count, "independent expansion gridCounts[]", 1)
    for threshold in (maximum_mse, maximum_absolute_error):
        if not 0 < h.number(threshold, "independent expansion threshold") < 1:
            raise ValueError("independent expansion thresholds must be in (0,1)")
    if h.integer(operation, "independent expansion operation") >= 4:
        raise ValueError("independent expansion operation must be in 0..3")
    fit = [index for index in range(size) if index % 4 in (2, 3)]
    selection = list(range(1, size, 4))
    confirmation = list(range(0, size, 4))
    refit_indices = [index for index in range(size) if index % 4 != 0]
    coefficients, mse, maximum = [0.0] * 18, [0.0] * 6, [0.0] * 6

    def fit_candidate(kind):
        result = f.weighted_fit(grid, targets, counts, kind, fit, feature_value=h.expansion_value)
        coefficients[kind * 3:kind * 3 + 3] = result
        mse[kind], maximum[kind] = score(result, kind, grid, targets, selection)

    def passes(selection_mse, selection_maximum):
        return selection_mse <= maximum_mse and selection_maximum <= maximum_absolute_error

    for kind in range(3):
        fit_candidate(kind)
    base = 0
    for kind in (1, 2):
        if mse[kind] < mse[base] - 1e-12:
            base = kind
    expanded = int(not passes(mse[base], maximum[base]))
    candidate_count, winner = (6 if expanded else 3), base
    if expanded:
        for kind in (3, 4, 5):
            fit_candidate(kind)
            if mse[kind] < mse[winner] - 1e-12:
                winner = kind
    selected = [base, winner]
    refits = {
        kind: f.weighted_fit(grid, targets, counts, kind, refit_indices, feature_value=h.expansion_value)
        for kind in sorted(set(selected))
    }
    confirmation_mse, confirmation_maximum, statuses, reasons = [], [], [], []
    for kind in selected:
        confirm_mse, confirm_max = score(refits[kind], kind, grid, targets, confirmation)
        confirmation_mse.append(confirm_mse)
        confirmation_maximum.append(confirm_max)
        reason = (1 if not passes(mse[kind], maximum[kind])
                  else (2 if not passes(confirm_mse, confirm_max) else 0))
        reasons.append(reason)
        statuses.append(1 if reason == 0 else 2)
    return {
        "operation": operation, "fitSamples": sum(counts[index] for index in fit),
        "selectionSamples": sum(counts[index] for index in selection),
        "confirmationSamples": sum(counts[index] for index in confirmation),
        "candidateCount": candidate_count, "expanded": expanded, "gridCounts": list(counts),
        "selectedFeatures": selected, "statuses": statuses, "reasons": reasons,
        "candidateCoefficients": coefficients, "selectionMse": mse, "selectionMaxError": maximum,
        "refitCoefficients": [value for kind in selected for value in refits[kind]],
        "confirmationMse": confirmation_mse, "confirmationMaxError": confirmation_maximum,
    }


def evidence_counters(evidence, grid_size):
    counters = dict.fromkeys(COUNTER_FIELDS, 0)
    for item in evidence:
        candidates, distinct = item["candidateCount"], len(set(item["selectedFeatures"]))
        for field in ("fitSamples", "selectionSamples", "confirmationSamples"):
            counters[field] += item[field]
        counters["candidateFitObservations"] += candidates * item["fitSamples"]
        counters["candidateFitPointInsertions"] += candidates * (grid_size // 2)
        counters["solveCount"] += candidates + distinct
        counters["selectionPredictions"] += candidates * (grid_size // 4)
        counters["confirmationPredictions"] += 2 * (grid_size // 4)
        counters["refitPointInsertions"] += distinct * (grid_size // 4)
        counters["expansionOperations"] += int(item["expanded"])
    counters["observedSamples"] = sum(counters[field] for field in (
        "fitSamples", "selectionSamples", "confirmationSamples"
    ))
    return counters


class ExpansionChecks:
    """Add selective verification without putting refusal into any numeric model set."""

    def require_expansion_protocol(self):
        if h.protocol_version(self.config) != 5:
            self.skipTest("feature expansion requires protocol 5")

    def assert_protocol_five_fixed_contract(self):
        if h.protocol_version(self.config) != 5:
            return
        fixed = {
            "hiddenSize": 21, "localHiddenSize": 12, "squareHiddenSize": 9,
            "updatesPerStage": 256, "batchSize": 16, "learningRate": 0.025,
            "replayCapacity": 128, "trainingGridSize": 64, "evaluationGridSize": 60,
            "maximumCompositionLength": 8, "compositionsPerLength": 320,
            "successTolerance": 0.05, "adagradEpsilon": 1e-8, "gradientTolerance": 1e-6,
            "predictionRestoreTolerance": 1e-12, "benchmarkIterations": 10000,
            "expansionMaximumMse": 1e-6, "expansionMaximumAbsoluteError": 0.003,
            "seeds": [101, 202, 303, 404, 505],
        }
        for field, expected in fixed.items():
            self.assertEqual(self.config[field], expected, f"protocol 5 fixed config: {field}")
        rules = tuple(tuple(rule.get(field, 0) for field in RULE_FIELDS) for rule in self.config["rules"])
        self.assertIn(rules, FROZEN_RULES, "protocol 5 task coefficients changed")
        self.assertEqual([rule["name"] for rule in self.config["rules"]], ["alpha", "beta", "gamma", "delta"])
        config_directory = Path(__file__).resolve().parents[1] / "config"
        canonical = [h.load_json(config_directory / f"feature-expansion-{suffix}.json") for suffix in ("a", "b")]
        self.assertIn(self.config, canonical, "protocol 5 requires a frozen configuration")
        original_modes = (*h.MODES, *h.LOCAL_MODES, "quadratic", *h.DIAGNOSTIC_MODES, *h.BASIS_MODES)
        self.assertEqual(self.modes, original_modes)
        self.assertEqual(self.persisted_modes, (*self.neural_modes, *h.BASIS_MODES))
        self.assertEqual(self.selective_modes, ("basis-guarded", "basis-expanded"))
        self.assertEqual((len(self.modes), len(self.persisted_modes), len(self.neural_modes),
                          len(self.training_modes), len(self.runs)), (15, 12, 8, 7, 10))
        cases = tuple(h.evaluation_cases(self.config))
        self.assertEqual(sum(len(operations) == 1 for _, operations in cases), 240)
        self.assertEqual(sum(len(operations) > 1 for _, operations in cases), 1616)
        self.assertEqual(sum(len(operations) for _, operations in cases if len(operations) > 1), 9568)
        for size in (32, 40, 48):
            previous = [-0.97 + 1.94 * (index + 0.5) / size for index in range(size)]
            for value in self.evaluation_grid:
                self.assertFalse(any(abs(value - old) <= 1e-12 for old in previous),
                                 "protocol 5 evaluation starts must avoid all historical grids")

    def assert_expansion_evidence(self, actual, grid, targets, context, counts=None, total=None):
        self.assertIsInstance(actual, dict, context)
        self.assertEqual(set(actual), EVIDENCE_FIELDS, context)
        operation = h.integer(actual["operation"], f"{context}/operation")
        self.assertLess(operation, 4, context)
        observed_counts = actual["gridCounts"]
        self.assertIsInstance(observed_counts, list, context)
        self.assertEqual(len(observed_counts), len(grid), context)
        for count in observed_counts:
            h.integer(count, f"{context}/gridCounts[]", 1)
        if counts is not None:
            self.assertEqual(observed_counts, counts, context)
        if total is not None:
            self.assertEqual(sum(observed_counts), total, context)
        expected = reconstruct_evidence(grid, targets, observed_counts, self.config["expansionMaximumMse"],
                                        self.config["expansionMaximumAbsoluteError"], operation)
        for field in ("fitSamples", "selectionSamples", "confirmationSamples", "candidateCount"):
            self.assertEqual(h.integer(actual[field], f"{context}/{field}"), expected[field], context)
        expanded = h.integer(actual["expanded"], f"{context}/expanded")
        self.assertIn(expanded, (0, 1), context)
        self.assertEqual(expanded, expected["expanded"], context)
        for field in ("selectedFeatures", "statuses", "reasons"):
            self.assertIsInstance(actual[field], list, context)
            self.assertEqual(len(actual[field]), 2, context)
            for value in actual[field]:
                h.integer(value, f"{context}/{field}[]")
            self.assertEqual(actual[field], expected[field], context)
        for field in FLOAT_EVIDENCE_FIELDS:
            coefficients = field in ("candidateCoefficients", "refitCoefficients")
            self.assert_feature_vector(actual[field], expected[field], f"{context}/{field}",
                                       1e-10 if coefficients else 1e-12, coefficients=coefficients)
            if not coefficients:
                self.assertTrue(all(value >= 0 for value in actual[field]), context)
        attempted = actual["candidateCount"]
        self.assertIn(attempted, (3, 6), context)
        self.assertEqual(expanded, int(attempted == 6), context)
        self.assertEqual(h.parameter_bits(actual["candidateCoefficients"][attempted * 3:]),
                         h.parameter_bits([0.0] * ((6 - attempted) * 3)), context)
        for field in ("selectionMse", "selectionMaxError"):
            self.assertEqual(h.parameter_bits(actual[field][attempted:]),
                             h.parameter_bits([0.0] * (6 - attempted)), context)
        selected = 0
        for kind in (1, 2):
            if actual["selectionMse"][kind] < actual["selectionMse"][selected] - 1e-12:
                selected = kind
        self.assertEqual(actual["selectedFeatures"][0], selected, context)
        for kind in range(3, attempted):
            if actual["selectionMse"][kind] < actual["selectionMse"][selected] - 1e-12:
                selected = kind
        self.assertEqual(actual["selectedFeatures"][1], selected, context)
        if len(set(actual["selectedFeatures"])) == 1:
            self.assertEqual(h.parameter_bits(actual["refitCoefficients"][:3]),
                             h.parameter_bits(actual["refitCoefficients"][3:]), context)
        return expected

    def assert_expansion_bits(self, actual, expected, context):
        self.assertEqual(actual, expected, context)
        for field in FLOAT_EVIDENCE_FIELDS:
            self.assertEqual(h.parameter_bits(actual[field]), h.parameter_bits(expected[field]), context)

    def assert_expansion_counters(self, report, evidence, grid_size, context, trace=False):
        for field, expected in evidence_counters(evidence, grid_size).items():
            self.assertEqual(h.integer(report.get(field), f"{context}/{field}"), expected, context)
        state, scratch = numeric_payload_bounds(grid_size)
        fields = (("stateBytes", state), ("solveScratchBytes", scratch)) if trace else (
            ("trainerStateNumericPayloadBound", state), ("solveTemporaryNumericPayloadBound", scratch)
        )
        for field, expected in fields:
            self.assertEqual(h.integer(report.get(field), f"{context}/{field}", 1), expected, context)

    def selective_document(self, path, with_expected=True):
        document = h.load_json(path)
        h.schema(document, str(path))
        self.assertEqual(set(document), {"schemaVersion", "predictionKind", "records"}, str(path))
        self.assertEqual(document["predictionKind"], h.SELECTIVE_PREDICTION_KIND, str(path))
        self.assertIsInstance(document["records"], list, str(path))
        self.assertTrue(document["records"], str(path))
        for record in document["records"]:
            h.validate_selective_record(record, with_expected)
        return document

    def assert_selective_records(self, actual, expected, context, tolerance=1e-10, with_expected=True):
        self.assertEqual(len(actual), len(expected), context)
        for index, (observed, predicted) in enumerate(zip(actual, expected)):
            label = f"{context}/record{index}"
            h.validate_selective_record(observed, with_expected)
            h.validate_selective_record(predicted, with_expected)
            self.assertEqual(observed["operations"], predicted["operations"], label)
            self.assertEqual(observed["input"], predicted["input"], label)
            for field in ("acceptedSteps", "refusalReason"):
                self.assertEqual(observed[field], predicted[field], label)
            for field in (("expected", "predicted") if with_expected else ("predicted",)):
                self.assertEqual(len(observed[field]), len(predicted[field]), label)
                for step, (value, reference) in enumerate(zip(observed[field], predicted[field])):
                    if reference is None:
                        self.assertIsNone(value, f"{label}/{field}/{step}")
                    else:
                        self.assert_close(value, reference, f"{label}/{field}/{step}", tolerance)

    def assert_selective_metrics(self, actual, expected, mode, context):
        self.assertIsInstance(actual, dict, context)
        self.assertEqual(set(actual), set(h.SELECTIVE_METRIC_FIELDS), context)
        self.assertEqual(actual["mode"], mode, context)
        integer_fields = {"compositionCount", "compositionAccepted", "trajectorySteps", "totalTrajectorySteps",
                          "pendingRefusals", "modelRefusals", "domainRefusals", "outOfRange"}
        for field, reference in expected.items():
            value = actual[field]
            if isinstance(reference, list):
                self.assertIsInstance(value, list, context)
                self.assertEqual(len(value), 4, context)
                for index, (number, target) in enumerate(zip(value, reference)):
                    label = f"{context}/{field}/{index}"
                    if target is None:
                        self.assertIsNone(number, label)
                    elif field in ("singleAccepted", "singleCount"):
                        self.assertEqual(h.integer(number, label), target, label)
                    else:
                        self.assert_close(number, target, label)
            elif reference is None:
                self.assertIsNone(value, f"{context}/{field}")
            elif field in integer_fields:
                self.assertEqual(h.integer(value, f"{context}/{field}"), reference, context)
            else:
                self.assert_close(value, reference, f"{context}/{field}")
        self.assertEqual(actual["singleCount"], [60] * 4, context)
        self.assertEqual(actual["compositionCount"], 1616, context)
        self.assertEqual(actual["totalTrajectorySteps"], 9568, context)
        self.assertLessEqual(actual["compositionAccepted"], 1616, context)
        self.assertLessEqual(actual["trajectorySteps"], 9568, context)
        self.assertLessEqual(actual["overallSuccessRate"], 1, context)

    def selective_model_map(self, models, context):
        self.assertIsInstance(models, list, context)
        self.assertTrue(all(isinstance(model, dict) for model in models), context)
        self.assertEqual(Counter(model.get("mode") for model in models), Counter(self.selective_modes), context)
        return {model["mode"]: model for model in models}

    def selective_stdout(self, result):
        documents = []
        for line in result.stdout.splitlines():
            if line.strip().startswith("{"):
                documents.append(json.loads(line))
        self.assertEqual(len(documents), 1, "selective CLI must print one JSON response")
        return documents[0]

    def expansion_input_snapshot(self):
        paths = [self.artifacts / "results.json", self.config_path]
        for run in self.runs:
            for mode in self.selective_modes:
                paths.append(self.artifacts / f"{run['id']}-{mode}.json")
                paths.extend(self.artifacts / f"{run['id']}-stage{stage}-{mode}.json" for stage in range(1, 5))
        return {str(path): hashlib.sha256(path.read_bytes()).digest() for path in paths}

    def test_expansion_artifact_sets(self):
        self.require_expansion_protocol()
        self.assert_protocol_five_fixed_contract()
        run_ids = {f"s{seed}-{order}" for seed in self.config["seeds"] for order in ("forward", "reverse")}
        self.assertEqual(Counter(run["id"] for run in self.runs), Counter(run_ids))
        predictions = {f"{run_id}-{mode}-predictions.json" for run_id in run_ids
                       for mode in (*self.modes, *self.selective_modes)}
        checkpoints = {f"{run_id}-{mode}.json" for run_id in run_ids
                       for mode in (*self.persisted_modes, *self.selective_modes)}
        stages = {f"{run_id}-stage{stage}-{mode}.json" for run_id in run_ids for stage in range(1, 5)
                  for mode in (*self.persisted_modes, *self.selective_modes)}
        self.assertEqual((len(stages), len(checkpoints), len(predictions)), (560, 140, 170))
        self.assertEqual({path.name for path in self.artifacts.glob("*-predictions.json")}, predictions)
        self.assertEqual({path.name for path in self.artifacts.glob("*-stage*.json")}, stages)
        self.assertEqual({path.name for path in self.artifacts.glob("s[0-9]*-*.json")},
                         predictions | checkpoints | stages)
        for run in self.runs:
            self.assertIn("expansion", run)
            self.assertNotIn("selectiveModels", run)
            self.assertIn("finalSelectiveModels", run)
            for stage in run["stages"]:
                self.assertEqual(set(stage), {"stage", "operation", "models", "featureSelection",
                                              "expansion", "selectiveModels"})

    def test_expansion_evidence_and_counters(self):
        self.require_expansion_protocol()
        for run in self.runs:
            previous = {}
            for index, stage in enumerate(run["stages"], 1):
                context = f"{run['id']}/stage{index}/expansion"
                report = stage.get("expansion")
                self.assertIsInstance(report, dict, context)
                self.assertEqual(set(report), REPORT_FIELDS, context)
                self.assertEqual(report["maximumMse"], self.config["expansionMaximumMse"], context)
                self.assertEqual(report["maximumAbsoluteError"], self.config["expansionMaximumAbsoluteError"], context)
                evidence = report["operations"]
                self.assertIsInstance(evidence, list, context)
                self.assertTrue(all(isinstance(item, dict) for item in evidence), context)
                self.assertEqual([item.get("operation") for item in evidence], sorted(run["stageOrder"][:index]), context)
                current = {}
                for item in evidence:
                    operation = item["operation"]
                    targets = [h.oracle_step(self.config, state, operation) for state in self.training_grid]
                    self.assert_expansion_evidence(item, self.training_grid, targets,
                                                   f"{context}/op{operation}", total=4096)
                    if operation in previous:
                        self.assert_expansion_bits(item, previous[operation], context)
                    old = next(item for item in stage["featureSelection"]["operations"] if item["operation"] == operation)
                    self.assertEqual(item["gridCounts"], old["gridCounts"], "selectors must observe the same current labels")
                    current[operation] = item
                self.assert_expansion_counters(report, evidence, 64, context)
                self.assertEqual(report["observedSamples"], index * 4096, context)
                previous = current
            self.assertEqual(run["expansion"], run["stages"][-1]["expansion"])
            for actual, expected in zip(run["expansion"]["operations"], run["stages"][-1]["expansion"]["operations"]):
                self.assert_expansion_bits(actual, expected, run["id"])
            self.assertEqual(run["expansion"]["observedSamples"], run["oracleQueries"])
            self.assertEqual(run["oracleQueries"], 16384)
            resource = run["resources"].get("featureExpansion")
            self.assertIsInstance(resource, dict)
            self.assertEqual(set(resource), {"inferenceNumericPayloadPerModel", "inferenceModelCount",
                                            "sharedTrainingStateNumericPayloadBound",
                                            "solveTemporaryNumericPayloadBound", "scope"})
            state, scratch = numeric_payload_bounds(64)
            for field, expected in (("inferenceNumericPayloadPerModel", 132), ("inferenceModelCount", 2),
                                    ("sharedTrainingStateNumericPayloadBound", state),
                                    ("solveTemporaryNumericPayloadBound", scratch)):
                self.assertEqual(h.integer(resource[field], f"resource.{field}", 1), expected)
            self.assertEqual(resource["scope"], h.EXPANSION_RESOURCE_SCOPE)
            self.assertEqual(resource["sharedTrainingStateNumericPayloadBound"],
                             run["expansion"]["trainerStateNumericPayloadBound"])
            self.assertEqual(resource["solveTemporaryNumericPayloadBound"],
                             run["expansion"]["solveTemporaryNumericPayloadBound"])
        print("VERIFY expansion evidence: 40 stage reports; weighted candidate/refit fits, separate selection/confirmation, "
              "trigger, reasons, work counters and bounded payload checked", flush=True)

    def test_selective_stage_predictions_and_metrics(self):
        self.require_expansion_protocol()
        checked = 0
        for run in self.runs:
            final_models = self.selective_model_map(run.get("finalSelectiveModels"), f"{run['id']}/finalSelectiveModels")
            for mode in self.selective_modes:
                final = self.checkpoint(run, mode)
                reconstructed = h.selective_prediction_records(self.config, final)
                document = self.selective_document(self.artifacts / f"{run['id']}-{mode}-predictions.json")
                self.assert_selective_records(document["records"], reconstructed, f"{run['id']}/{mode}/final")
                metrics = h.derive_selective_metrics(reconstructed, self.config["successTolerance"])
                self.assert_selective_metrics(final_models[mode], metrics, mode, f"{run['id']}/{mode}/final")
                for index, stage in enumerate(run["stages"], 1):
                    with self.subTest(run=run["id"], mode=mode, stage=index):
                        snapshot = self.checkpoint(run, mode, stage=index)
                        stage_records = h.selective_prediction_records(self.config, snapshot)
                        metrics = h.derive_selective_metrics(stage_records, self.config["successTolerance"])
                        models = self.selective_model_map(stage["selectiveModels"], f"{run['id']}/stage{index}")
                        self.assert_selective_metrics(models[mode], metrics, mode, f"{run['id']}/stage{index}/{mode}")
                        if index == 4:
                            self.assertEqual(models[mode], final_models[mode])
                            self.assertEqual(snapshot, final)
                            self.assertEqual(h.parameter_bits(snapshot["coefficients"]), h.parameter_bits(final["coefficients"]))
                        checked += 1
        self.assertEqual(checked, 80)
        print("VERIFY independent selective trajectories: 20 final prediction documents and 80 stage measurements; "
              "coverage, nulls, prefix errors and refusal counts checked", flush=True)

    def test_selective_stage_parameter_and_status_isolation(self):
        self.require_expansion_protocol()
        for run in self.runs:
            for mode_index, mode in enumerate(self.selective_modes):
                previous = {"statuses": [0] * 4, "featureKinds": [-1] * 4, "coefficients": [0.0] * 12}
                learned = set()
                for index, stage in enumerate(run["stages"], 1):
                    snapshot = self.checkpoint(run, mode, stage=index)
                    evidence = {item["operation"]: item for item in stage["expansion"]["operations"]}
                    for operation in range(4):
                        context = f"{run['id']}/stage{index}/{mode}/op{operation}"
                        block = slice(operation * 3, operation * 3 + 3)
                        coefficients = snapshot["coefficients"][block]
                        if operation != stage["operation"]:
                            self.assertEqual(snapshot["statuses"][operation], previous["statuses"][operation], context)
                            self.assertEqual(snapshot["featureKinds"][operation], previous["featureKinds"][operation], context)
                            self.assertEqual(h.parameter_bits(coefficients), h.parameter_bits(previous["coefficients"][block]), context)
                        if operation not in learned and operation != stage["operation"]:
                            self.assertEqual(snapshot["statuses"][operation], 0, context)
                            self.assertEqual(snapshot["featureKinds"][operation], -1, context)
                            self.assertEqual(h.parameter_bits(coefficients), h.parameter_bits([0.0] * 3), context)
                        if operation in evidence:
                            item = evidence[operation]
                            status, kind = item["statuses"][mode_index], item["selectedFeatures"][mode_index]
                            self.assertEqual(snapshot["statuses"][operation], status, context)
                            self.assertEqual(snapshot["featureKinds"][operation], kind if status == 1 else -1, context)
                            refit = item["refitCoefficients"][mode_index * 3:mode_index * 3 + 3] if status == 1 else [0.0] * 3
                            self.assertEqual(h.parameter_bits(coefficients), h.parameter_bits(refit), context)
                        if snapshot["statuses"][operation] != 1:
                            for state in (-1.0, 0.0, 1.0):
                                self.assertIn(h.selective_refusal(snapshot, state, operation), (1, 2), context)
                                with self.assertRaises(ValueError):
                                    h.selective_step(snapshot, state, operation)
                    learned.add(stage["operation"])
                    previous = snapshot
                final = self.checkpoint(run, mode)
                self.assertEqual(previous, final)
                self.assertNotIn(0, final["statuses"], "all four acquired operations must be finished")
                self.assertEqual(h.parameter_bits(previous["coefficients"]), h.parameter_bits(final["coefficients"]))

    def test_selective_restore_in_new_process_with_spaced_paths(self):
        self.require_expansion_protocol()
        before = self.expansion_input_snapshot()
        checked = 0
        with tempfile.TemporaryDirectory(prefix="selective restore with spaces ", dir=self.artifacts) as temporary:
            directory = Path(temporary)
            config = directory / "experiment config.json"
            shutil.copyfile(self.config_path, config)
            config_bytes = config.read_bytes()
            for run in self.runs:
                for mode in self.selective_modes:
                    with self.subTest(run=run["id"], mode=mode):
                        model = self.checkpoint(run, mode)
                        original = self.artifacts / f"{run['id']}-{mode}.json"
                        checkpoint = directory / f"{run['id']} {mode} checkpoint.json"
                        shutil.copyfile(original, checkpoint)
                        checkpoint_bytes = checkpoint.read_bytes()
                        output = directory / f"{run['id']} {mode} restored predictions.json"
                        result = self.agent_command("evaluate", config, checkpoint, output)
                        restored = self.selective_document(output)
                        archived = self.selective_document(self.artifacts / f"{run['id']}-{mode}-predictions.json")
                        self.assert_selective_records(restored["records"], archived["records"],
                                                      f"{run['id']}/{mode}/restore", self.config["predictionRestoreTolerance"])
                        metrics = h.derive_selective_metrics(h.selective_prediction_records(self.config, model),
                                                            self.config["successTolerance"])
                        self.assert_selective_metrics(self.selective_stdout(result), metrics, "selective-restored",
                                                      f"{run['id']}/{mode}/restore/measurement")
                        self.assertEqual(checkpoint.read_bytes(), checkpoint_bytes)
                        self.assertEqual(checkpoint_bytes, original.read_bytes())
                        checked += 1
            self.assertEqual(config.read_bytes(), config_bytes)
        self.assertEqual(checked, 20)
        self.assertEqual(self.expansion_input_snapshot(), before, "inference changed checkpoints or training reports")
        print("VERIFY selective restore: all 20 final checkpoints restored in new processes with spaced paths", flush=True)

    def test_selective_corrupt_checkpoints_and_legacy_protocols_are_rejected(self):
        self.require_expansion_protocol()
        base = {"schemaVersion": 1, "architecture": h.EXPANSION_ARCHITECTURE, "featureLibraryVersion": 2,
                "operationCount": 4, "featureLimit": 6, "statuses": [1] * 4,
                "featureKinds": [0, 3, 4, 5], "coefficients": [0.0, 0.2, 0.1] * 4,
                "trainingResumeSupported": False}
        h.expansion_checkpoint(base)
        cases = []
        for field in h.EXPANSION_CHECKPOINT_FIELDS:
            malformed = copy.deepcopy(base)
            malformed.pop(field)
            cases.append((f"missing {field}", malformed))
        replacements = {
            "schemaVersion": (0, 2, True, 1.5),
            "architecture": ("unknown-transition-v999", h.BASIS_ARCHITECTURE),
            "featureLibraryVersion": (1, 3, True, 2.5, "2"),
            "operationCount": (3, 5, True, 4.5),
            "featureLimit": (0, 4, 5, 7, True, 3.5, "6"),
            "statuses": ([], [1] * 3, [1] * 5, None, {"0": 1}, [-1, 1, 1, 1], [3, 1, 1, 1],
                         [True, 1, 1, 1], [1.5, 1, 1, 1], ["1", 1, 1, 1]),
            "featureKinds": ([], [0] * 3, [0] * 5, None, {"0": 0}, [-1, 3, 4, 5], [6, 3, 4, 5],
                             [True, 3, 4, 5], [0.5, 3, 4, 5], ["0", 3, 4, 5]),
            "coefficients": ([], [0.0] * 11, [0.0] * 13, None, {"0": 0.0}),
            "trainingResumeSupported": (True, None, "false", 0),
        }
        for field, values in replacements.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(base)
                malformed[field] = value
                cases.append((f"invalid {field} {index}", malformed))
        malformed = copy.deepcopy(base)
        malformed["unexpectedTrainingState"] = []
        cases.append(("extra checkpoint field", malformed))
        malformed = copy.deepcopy(base)
        malformed["featureLimit"] = 3
        cases.append(("derived feature outside base limit", malformed))
        for status in (0, 2):
            canonical = copy.deepcopy(base)
            canonical["statuses"][0] = status
            canonical["featureKinds"][0] = -1
            canonical["coefficients"][:3] = [0.0] * 3
            h.expansion_checkpoint(canonical)
            for field in ("featureKinds", "coefficients"):
                malformed = copy.deepcopy(canonical)
                malformed[field][0] = 0 if field == "featureKinds" else 0.01
                cases.append((f"inactive status {status} invalid {field}", malformed))
        for index, value in enumerate(("NaN", "Infinity", "0.0", True, 1000.0001, -1000.0001,
                                       math.nan, math.inf, -math.inf)):
            malformed = copy.deepcopy(base)
            malformed["coefficients"][0] = value
            cases.append((f"invalid coefficient {index}", malformed))
        before = self.expansion_input_snapshot()
        with tempfile.TemporaryDirectory(prefix="invalid selective with spaces ", dir=self.artifacts) as temporary:
            directory = Path(temporary)
            for name, malformed in cases:
                with self.assertRaises(ValueError, msg=name):
                    h.expansion_checkpoint(malformed)
                checkpoint = directory / f"{name}.json"
                checkpoint.write_text(json.dumps(malformed, allow_nan=True), encoding="utf-8")
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(corruption=name, command=action):
                        self.agent_command(action, self.config_path, checkpoint, directory / f"{name} {action}.json",
                                           *arguments, rejected=True)
            checkpoint = directory / "overflow coefficient.json"
            overflow = copy.deepcopy(base)
            overflow["coefficients"][0] = "OVERFLOW_NUMBER"
            checkpoint.write_text(json.dumps(overflow).replace('"OVERFLOW_NUMBER"', '1e999'), encoding="utf-8")
            for action, arguments in (("evaluate", ()), ("predict", ("ops 0 @ 0.375",))):
                self.agent_command(action, self.config_path, checkpoint, directory / f"overflow {action}.json",
                                   *arguments, rejected=True)
            config_directory = Path(__file__).resolve().parents[1] / "config"
            for version, filename in ((1, "experiment.json"), (2, "local-affine.json"),
                                      (3, "nonlinear-diagnostics.json"), (4, "feature-selection-a.json")):
                legacy = h.load_json(config_directory / filename)
                h.validate_config(legacy)
                self.assertEqual(h.protocol_version(legacy), version)
                config = directory / f"legacy protocol {version}.json"
                config.write_text(json.dumps(legacy, allow_nan=False), encoding="utf-8")
                for mode in self.selective_modes:
                    checkpoint = self.artifacts / f"{self.runs[0]['id']}-{mode}.json"
                    for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                        with self.subTest(protocol=version, mode=mode, command=action):
                            self.agent_command(action, config, checkpoint, directory / f"legacy {version} {mode} {action}.json",
                                               *arguments, rejected=True)
        self.assertEqual(self.expansion_input_snapshot(), before)

    def test_selective_prediction_refusal_prefix_and_pure_inference(self):
        self.require_expansion_protocol()
        base = {"schemaVersion": 1, "architecture": h.EXPANSION_ARCHITECTURE, "featureLibraryVersion": 2,
                "operationCount": 4, "featureLimit": 6, "statuses": [1, 0, 2, 1],
                "featureKinds": [0, -1, -1, 5],
                "coefficients": [1.25, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.25, 0.10],
                "trainingResumeSupported": False}
        h.expansion_checkpoint(base)
        # CLI starts are in [-1,1]; operation 0 supplies the out-of-domain model prefix.
        conditions = ((0.375, (3, 3)), (0.375, (3, 1, 2)), (0.375, (3, 2, 1)),
                      (0.375, (1, 2, 3)), (0.375, (2, 1, 3)),
                      (0.375, (0, 1, 3)), (0.375, (0, 2, 3)), (-1.0, (3,)), (1.0, (3,)))
        expected_reasons = (0, 1, 2, 1, 2, 3, 3, 0, 0)
        before = self.expansion_input_snapshot()
        with tempfile.TemporaryDirectory(prefix="selective inference with spaces ", dir=self.artifacts) as temporary:
            directory = Path(temporary)
            checkpoint = directory / "selective checkpoint.json"
            checkpoint.write_text(json.dumps(base, allow_nan=False), encoding="utf-8")
            checkpoint_bytes = checkpoint.read_bytes()
            config = directory / "experiment config.json"
            shutil.copyfile(self.config_path, config)
            config_bytes = config.read_bytes()
            for index, ((initial, operations), refusal) in enumerate(zip(conditions, expected_reasons)):
                self.assertLessEqual(abs(initial), 1.0, "CLI fixture starts must satisfy CommandSequence.Number")
                expected = h.selective_prediction_record(base, initial, operations)
                self.assertEqual(expected["refusalReason"], refusal)
                if refusal == 3:
                    self.assertEqual(expected["acceptedSteps"], 1)
                    self.assertEqual(expected["predicted"], [1.25, None, None])
                for form, expression in enumerate((f"start {initial} | " + " | ".join(map(str, operations)),
                                                   "ops " + ",".join(map(str, operations)) + f" @ {initial}")):
                    output = directory / f"predict {index} form {form}.json"
                    result = self.agent_command("predict", config, checkpoint, output, expression)
                    document = self.selective_document(output, with_expected=False)
                    self.assert_selective_records(document["records"], [expected], f"selective DSL/{index}/{form}",
                                                  with_expected=False)
                    self.assertEqual(self.selective_stdout(result), document)
            # Finite out-of-range starts fail parsing before selective model refusal is considered.
            for index, (initial, operations) in enumerate(((1.25, (1, 3)), (-1.25, (2, 3)))):
                for form, expression in enumerate((f"start {initial} | " + " | ".join(map(str, operations)),
                                                   "ops " + ",".join(map(str, operations)) + f" @ {initial}")):
                    output = directory / f"out of range start {index} form {form}.json"
                    result = self.agent_command("predict", config, checkpoint, output, expression, rejected=True)
                    self.assertIn("Command state out of range", result.stdout + result.stderr)
            for kind in range(6):
                model = copy.deepcopy(base)
                model["featureKinds"][3] = kind
                model_path = directory / f"feature {kind} checkpoint.json"
                model_path.write_text(json.dumps(model, allow_nan=False), encoding="utf-8")
                output = directory / f"feature {kind} prediction.json"
                self.agent_command("predict", config, model_path, output, "ops 3,3 @ -0.625")
                self.assert_selective_records(self.selective_document(output, with_expected=False)["records"],
                                              [h.selective_prediction_record(model, -0.625, (3, 3))],
                                              f"selective feature {kind}", with_expected=False)
            for index, expression in enumerate(("ops 0 @ NaN", "ops 0 @ Infinity", "ops 0 @ -Infinity",
                                                 "ops 0 @ 1e999", "ops 0 @ -1e999")):
                self.agent_command("predict", config, checkpoint, directory / f"nonfinite {index}.json",
                                   expression, rejected=True)
            fixtures = [base, {**copy.deepcopy(base), "statuses": [0] * 4,
                               "featureKinds": [-1] * 4, "coefficients": [0.0] * 12},
                        {**copy.deepcopy(base), "statuses": [1, 0, 0, 0], "featureKinds": [0, -1, -1, -1],
                         "coefficients": [1.25, 0.0, 0.0] + [0.0] * 9}]
            for index, fixture in enumerate(fixtures):
                h.expansion_checkpoint(fixture)
                model_path = directory / f"coverage fixture {index}.json"
                model_path.write_text(json.dumps(fixture, allow_nan=False), encoding="utf-8")
                model_bytes = model_path.read_bytes()
                output = directory / f"coverage fixture {index} evaluated.json"
                result = self.agent_command("evaluate", config, model_path, output)
                reconstructed = h.selective_prediction_records(self.config, fixture)
                self.assert_selective_records(self.selective_document(output)["records"], reconstructed,
                                              f"coverage fixture {index}")
                metrics = h.derive_selective_metrics(reconstructed, self.config["successTolerance"])
                self.assert_selective_metrics(self.selective_stdout(result), metrics, "selective-restored",
                                              f"coverage fixture {index}")
                if index == 0:
                    for field in ("pendingRefusals", "modelRefusals", "domainRefusals", "outOfRange"):
                        self.assertGreater(metrics[field], 0)
                if index in (1, 2):
                    for field in ("compositionMae", "compositionMaxError", "conditionalSuccessRate"):
                        self.assertIsNone(metrics[field])
                    self.assertEqual(metrics["overallSuccessRate"], 0.0)
                    self.assertEqual(metrics["compositionCoverage"], 0.0)
                    if index == 1:
                        self.assertEqual(metrics["trajectorySteps"], 0)
                        self.assertIsNone(metrics["trajectoryMae"])
                        self.assertEqual(metrics["singleMae"], [None] * 4)
                    else:
                        self.assertGreater(metrics["trajectorySteps"], 0)
                        self.assertIsNotNone(metrics["trajectoryMae"])
                self.assertEqual(model_path.read_bytes(), model_bytes)
            changed = copy.deepcopy(self.config)
            for rule in changed["rules"]:
                for field in ("quadratic", "sine", "absolute", "cubic", "inputSine", "inputAbsolute"):
                    rule[field] = 0.0
                rule["slope"], rule["offset"] = -0.2, 0.025
            h.validate_config(changed)
            changed_path = directory / "different oracle config.json"
            changed_path.write_text(json.dumps(changed, allow_nan=False), encoding="utf-8")
            documents = []
            for index, config_path in enumerate((config, changed_path)):
                output = directory / f"pure inference {index}.json"
                self.agent_command("predict", config_path, checkpoint, output, "ops 3,3 @ 0.375")
                documents.append(self.selective_document(output, with_expected=False))
            self.assertEqual(documents[0], documents[1], "predict read task labels or coefficients")
            self.assertEqual(h.parameter_bits(documents[0]["records"][0]["predicted"]),
                             h.parameter_bits(documents[1]["records"][0]["predicted"]))
            self.assertEqual(checkpoint.read_bytes(), checkpoint_bytes)
            self.assertEqual(config.read_bytes(), config_bytes)
        self.assertEqual(self.expansion_input_snapshot(), before)

    def test_feature_expansion_selftest_trace(self):
        self.require_expansion_protocol()
        grid = [-1.0 + 2.0 * index / 7 for index in range(8)]
        counts = [[1 + ((index + operation) % 3) for index in range(8)] for operation in range(4)]
        targets = []
        for operation in range(4):
            offset, slope = 0.05 * (operation - 1), 0.10 + 0.025 * operation
            amplitude = 0.20 + 0.025 * operation
            values = []
            for state in grid:
                # Hand formulas deliberately do not call oracle_step, basis_value or expansion_value.
                if operation == 0:
                    nonlinear = amplitude * state * state
                elif operation == 1:
                    nonlinear = amplitude * state * state * state
                elif operation == 2:
                    nonlinear = amplitude * state * abs(state)
                else:
                    nonlinear = amplitude * state * state + 0.15 * math.sin(math.pi * state)
                values.append(offset + slope * state + nonlinear)
            targets.append(values)
        previous = None
        for variant in ("development", "release"):
            document = h.load_json(self.artifacts / f"selftest-{variant}.json")
            self.assertIs(document.get("featureExpansionChecked"), True)
            trace = document.get("featureExpansionTrace")
            self.assertIsInstance(trace, dict)
            self.assertEqual(set(trace), {"schemaVersion", "trainingGridSize", "maximumMse", "maximumAbsoluteError",
                                         "finishOrder", "samples", "evidence", "models", "counters"})
            h.schema(trace, f"{variant}/featureExpansionTrace")
            self.assertEqual(h.integer(trace["trainingGridSize"], "trace.trainingGridSize"), 8)
            self.assertEqual(trace["maximumMse"], 1e-6)
            self.assertEqual(trace["maximumAbsoluteError"], 0.003)
            self.assertEqual(trace["finishOrder"], [2, 0, 3, 1])
            self.assertIsInstance(trace["samples"], list)
            self.assertEqual(len(trace["samples"]), 32)
            seen = Counter()
            for sample in trace["samples"]:
                self.assertEqual(set(sample), {"operation", "gridIndex", "input", "target", "count"})
                operation = h.integer(sample["operation"], "trace sample.operation")
                index = h.integer(sample["gridIndex"], "trace sample.gridIndex")
                self.assertLess(operation, 4)
                self.assertLess(index, 8)
                seen[operation, index] += 1
                self.assert_close(sample["input"], grid[index], "trace sample input", 1e-12)
                self.assert_close(sample["target"], targets[operation][index], "trace sample target", 1e-12)
                self.assertEqual(h.integer(sample["count"], "trace sample.count", 1), counts[operation][index])
            self.assertEqual(seen, Counter({(operation, index): 1 for operation in range(4) for index in range(8)}))
            evidence = trace["evidence"]
            self.assertIsInstance(evidence, list)
            self.assertEqual(len(evidence), 4)
            reconstructed = []
            for operation, item in enumerate(evidence):
                self.assertEqual(item["operation"], operation)
                reconstructed.append(self.assert_expansion_evidence(
                    item, grid, targets[operation], f"{variant}/expansionTrace/op{operation}",
                    counts=counts[operation], total=sum(counts[operation])
                ))
            self.assertTrue(any(not item["expanded"] and item["statuses"] == [1, 1] for item in reconstructed),
                            "trace must exercise base acceptance without expansion")
            self.assertTrue(any(item["expanded"] for item in reconstructed), "trace must exercise bounded expansion")
            self.assertTrue(any(2 in item["statuses"] for item in reconstructed), "trace must exercise explicit refusal")
            self.assertTrue(any(2 in item["reasons"] and not item["expanded"] for item in reconstructed),
                            "confirmation failure must not trigger expansion")
            counters = trace["counters"]
            self.assertIsInstance(counters, dict)
            self.assertEqual(set(counters), {*COUNTER_FIELDS, "stateBytes", "solveScratchBytes"})
            self.assert_expansion_counters(counters, evidence, 8, f"{variant}/expansionTrace/counters", trace=True)
            models = trace["models"]
            self.assertIsInstance(models, list)
            self.assertEqual(len(models), 2)
            self.assertEqual(Counter(model.get("mode") for model in models), Counter((0, 1)))
            for model in models:
                self.assertEqual(set(model), {"mode", "featureLimit", "statuses", "features", "coefficients"})
                mode = h.integer(model["mode"], "trace model.mode")
                self.assertLess(mode, 2)
                checkpoint = {"schemaVersion": 1, "architecture": h.EXPANSION_ARCHITECTURE,
                              "featureLibraryVersion": 2, "operationCount": 4, "featureLimit": model["featureLimit"],
                              "statuses": model["statuses"], "featureKinds": model["features"],
                              "coefficients": model["coefficients"], "trainingResumeSupported": False}
                h.expansion_checkpoint(checkpoint, self.selective_modes[mode])
                for operation, item in enumerate(reconstructed):
                    status, kind = item["statuses"][mode], item["selectedFeatures"][mode]
                    self.assertEqual(model["statuses"][operation], status)
                    self.assertEqual(model["features"][operation], kind if status == 1 else -1)
                    block = slice(operation * 3, operation * 3 + 3)
                    expected = item["refitCoefficients"][mode * 3:mode * 3 + 3] if status == 1 else [0.0] * 3
                    self.assert_feature_vector(model["coefficients"][block], expected,
                                               f"{variant}/expansionTrace/model{mode}/op{operation}", coefficients=True)
                    published = evidence[operation]["refitCoefficients"][mode * 3:mode * 3 + 3] if status == 1 else [0.0] * 3
                    self.assertEqual(h.parameter_bits(model["coefficients"][block]), h.parameter_bits(published))
            if previous is not None:
                self.assertEqual(trace, previous, "development/release expansion traces differ")
                for actual, expected in zip(evidence, previous["evidence"]):
                    self.assert_expansion_bits(actual, expected, "development/release expansion evidence")
                for actual, expected in zip(models, previous["models"]):
                    self.assertEqual(h.parameter_bits(actual["coefficients"]), h.parameter_bits(expected["coefficients"]))
                for field in ("input", "target"):
                    self.assertEqual(h.parameter_bits([sample[field] for sample in trace["samples"]]),
                                     h.parameter_bits([sample[field] for sample in previous["samples"]]))
            previous = trace
        print("VERIFY expansion selftest trace: both variants, 32 hand-derived counted points, all candidates, "
              "selection/refit/confirmation, two model snapshots and exact work/payload counters checked", flush=True)
