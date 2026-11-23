"""Protocol 4 checks with an independent centered-covariance least-squares oracle."""

import copy
import importlib.util
import json
import math
import tempfile
from collections import Counter
from pathlib import Path

_HELPER_SPEC = importlib.util.spec_from_file_location(
    "agent_feature_helpers", Path(__file__).with_name("result_helpers.py")
)
h = importlib.util.module_from_spec(_HELPER_SPEC)
_HELPER_SPEC.loader.exec_module(h)

REPORT_FIELDS = {
    "operations", "observedSamples", "fitSamples", "selectionSamples", "candidateFitObservations",
    "solveCount", "selectionPredictions", "refitPointInsertions", "trainerStateNumericPayloadBound",
    "solveTemporaryNumericPayloadBound",
}
EVIDENCE_FIELDS = {
    "operation", "fitSamples", "selectionSamples", "selectedBasis", "gridCounts",
    "candidateCoefficients", "selectionMse", "refitCoefficients", "runnerUpGap",
}
COUNTER_FIELDS = (
    "observedSamples", "fitSamples", "selectionSamples", "candidateFitObservations",
    "solveCount", "selectionPredictions", "refitPointInsertions",
)
RULE_FIELDS = ("quadratic", "slope", "offset", "sine", "absolute", "cubic")
FROZEN_RULES = (
    ((0.25, 0.20, 0.10, 0.0, 0.0, 0.0), (0.0, -0.15, -0.10, 0.18, 0.0, 0.0),
     (0.0, 0.25, 0.05, 0.0, -0.25, 0.0), (0.0, -0.15, 0.10, 0.0, 0.0, 0.25)),
    ((0.0, -0.20, -0.05, 0.0, 0.20, 0.0), (0.0, 0.15, 0.10, 0.0, 0.0, -0.22),
     (0.20, -0.10, 0.05, 0.0, 0.0, 0.0), (0.0, 0.10, -0.10, -0.16, 0.0, 0.0)),
)


def numeric_payload_bounds(grid_size):
    """Full shared trainer state and conservative peak solver scratch, including four models."""
    return 64 * grid_size + 2112, 4 * grid_size + 828


def weighted_fit(grid, targets, counts, kind, indices, feature_value=h.basis_value):
    """Solve centered two-variable regression algebraically, without Gaussian elimination."""
    rows = [(grid[index], feature_value(grid[index], kind), targets[index], counts[index])
            for index in indices if counts[index] > 0]
    total = sum(row[3] for row in rows)
    if total <= 0:
        raise ValueError("independent fit has no observations")
    mean_x, mean_phi, mean_y = [
        math.fsum(row[column] * row[3] for row in rows) / total for column in range(3)
    ]
    xx = math.fsum(count * (x - mean_x) ** 2 for x, _, _, count in rows)
    pp = math.fsum(count * (phi - mean_phi) ** 2 for _, phi, _, count in rows)
    xp = math.fsum(count * (x - mean_x) * (phi - mean_phi) for x, phi, _, count in rows)
    xy = math.fsum(count * (x - mean_x) * (target - mean_y) for x, _, target, count in rows)
    py = math.fsum(count * (phi - mean_phi) * (target - mean_y) for _, phi, target, count in rows)
    determinant = xx * pp - xp * xp
    if not math.isfinite(determinant) or determinant <= 1e-20:
        raise ValueError("independent centered fit is singular")
    slope = (xy * pp - py * xp) / determinant
    amplitude = (py * xx - xy * xp) / determinant
    offset = mean_y - slope * mean_x - amplitude * mean_phi
    coefficients = [offset, slope, amplitude]
    for coefficient in coefficients:
        if abs(h.number(coefficient, "independent coefficient")) > 1000:
            raise ValueError("independent coefficient exceeds the frozen bound")
    return coefficients


def coefficient_step(coefficients, state, kind):
    offset, slope, amplitude = coefficients
    return offset + slope * state + amplitude * h.basis_value(state, kind)


def reconstruct_evidence(grid, targets, counts):
    """Use counts only for fitting/refitting; score each acquired holdout point once."""
    if len(grid) != len(targets) or len(grid) != len(counts) or len(grid) % 4:
        raise ValueError("independent evidence requires aligned grids divisible by four")
    for count in counts:
        h.integer(count, "gridCounts[]")
    for target in targets:
        h.number(target, "independent oracle target")
    fit = [index for index in range(len(grid)) if index % 4 != 0]
    selection = [index for index in range(len(grid)) if index % 4 == 0]
    if any(counts[index] == 0 for index in selection):
        raise ValueError("a reserved selection point was never acquired")
    candidates, scores, refits = [], [], []
    for kind in range(3):
        coefficients = weighted_fit(grid, targets, counts, kind, fit)
        candidates.extend(coefficients)
        scores.append(math.fsum((coefficient_step(coefficients, grid[index], kind) - targets[index]) ** 2
                                for index in selection) / len(selection))
        refits.extend(weighted_fit(grid, targets, counts, kind, range(len(grid))))
    selected = 0
    for kind in (1, 2):
        if scores[kind] < scores[selected] - 1e-12:
            selected = kind
    return {
        "fitSamples": sum(counts[index] for index in fit),
        "selectionSamples": sum(counts[index] for index in selection),
        "candidateCoefficients": candidates, "selectionMse": scores,
        "refitCoefficients": refits, "selectedBasis": selected,
        "runnerUpGap": min(scores[kind] for kind in range(3) if kind != selected) - scores[selected],
    }


def evidence_counters(evidence, grid_size):
    fit = sum(item["fitSamples"] for item in evidence)
    selection = sum(item["selectionSamples"] for item in evidence)
    return {
        "observedSamples": fit + selection, "fitSamples": fit, "selectionSamples": selection,
        "candidateFitObservations": 3 * fit, "solveCount": 6 * len(evidence),
        "selectionPredictions": 3 * (grid_size // 4) * len(evidence),
        "refitPointInsertions": 3 * (grid_size // 4) * len(evidence),
    }


class FeatureSelectionChecks:
    """Mixin on the original ArtifactTests entry; no second test harness or dependencies."""

    def require_selection_protocol(self):
        if h.protocol_version(self.config) < 4:
            self.skipTest("feature selection requires protocol 4 or later")

    def assert_protocol_four_fixed_contract(self):
        if h.protocol_version(self.config) != 4:
            return
        fixed = {
            "hiddenSize": 21, "localHiddenSize": 12, "squareHiddenSize": 9,
            "updatesPerStage": 256, "batchSize": 16, "learningRate": 0.025,
            "replayCapacity": 128, "trainingGridSize": 64, "evaluationGridSize": 48,
            "maximumCompositionLength": 7, "compositionsPerLength": 256,
            "successTolerance": 0.05, "adagradEpsilon": 1e-8,
            "gradientTolerance": 1e-6, "predictionRestoreTolerance": 1e-12,
            "benchmarkIterations": 10000, "seeds": [101, 202, 303, 404, 505],
        }
        for field, expected in fixed.items():
            self.assertEqual(self.config[field], expected, f"protocol 4 fixed config: {field}")
        rules = tuple(tuple(rule.get(field, 0) for field in RULE_FIELDS) for rule in self.config["rules"])
        self.assertIn(rules, FROZEN_RULES, "protocol 4 task coefficients changed")
        self.assertEqual([rule["name"] for rule in self.config["rules"]], ["alpha", "beta", "gamma", "delta"])
        config_directory = Path(__file__).resolve().parents[1] / "config"
        canonical = [h.load_json(config_directory / f"feature-selection-{suffix}.json") for suffix in ("a", "b")]
        self.assertIn(self.config, canonical, "protocol 4 must use one of its two frozen configurations")
        original_modes = (*h.MODES, *h.LOCAL_MODES, "quadratic", *h.DIAGNOSTIC_MODES)
        self.assertEqual(self.modes, (*original_modes, *h.BASIS_MODES))
        self.assertEqual(len(self.modes), 15)
        self.assertEqual(len(self.neural_modes), 8)
        self.assertEqual(len(self.training_modes), 7)
        self.assertEqual(self.persisted_modes, (*self.neural_modes, *h.BASIS_MODES))
        self.assertEqual(len(self.runs), 10)
        self.assertEqual(len(self.runs) * 4 * len(self.persisted_modes), 480)
        self.assertEqual(len(self.runs) * len(self.persisted_modes), 120)
        self.assertEqual(len(self.runs) * len(self.modes), 150)
        cases = tuple(h.evaluation_cases(self.config))
        self.assertEqual(sum(len(operations) == 1 for _, operations in cases), 192)
        self.assertEqual(sum(len(operations) > 1 for _, operations in cases), 1104)
        for size in (32, 40):
            previous_grid = [-0.97 + 1.94 * (index + 0.5) / size for index in range(size)]
            for value in self.evaluation_grid:
                self.assertFalse(any(abs(value - other) <= 1e-12 for other in previous_grid),
                                 "protocol 4 starts must avoid both historical evaluation grids")

    def assert_feature_vector(self, actual, expected, context, tolerance=1e-10, coefficients=False):
        self.assertIsInstance(actual, list, context)
        self.assertEqual(len(actual), len(expected), context)
        for index, (observed, value) in enumerate(zip(actual, expected)):
            self.assert_close(observed, value, f"{context}[{index}]", tolerance)
            if coefficients:
                self.assertLessEqual(abs(observed), 1000, context)

    def assert_feature_evidence(self, evidence, grid, targets, context, counts=None, total=None):
        self.assertIsInstance(evidence, dict, context)
        self.assertEqual(set(evidence), EVIDENCE_FIELDS, context)
        self.assertLess(h.integer(evidence["operation"], f"{context}/operation"), 4)
        actual_counts = evidence["gridCounts"]
        self.assertIsInstance(actual_counts, list, context)
        self.assertEqual(len(actual_counts), len(grid), context)
        for count in actual_counts:
            h.integer(count, f"{context}/gridCounts[]")
        if counts is not None:
            self.assertEqual(actual_counts, counts, context)
        if total is not None:
            self.assertEqual(sum(actual_counts), total, f"{context}: acquired label count changed")
        expected = reconstruct_evidence(grid, targets, actual_counts)
        for field in ("fitSamples", "selectionSamples", "selectedBasis"):
            self.assertEqual(h.integer(evidence[field], f"{context}/{field}"), expected[field], context)
        for field in ("candidateCoefficients", "refitCoefficients"):
            self.assert_feature_vector(evidence[field], expected[field], f"{context}/{field}", coefficients=True)
        self.assert_feature_vector(evidence["selectionMse"], expected["selectionMse"], f"{context}/selectionMse", 1e-12)
        for score in evidence["selectionMse"]:
            self.assertGreaterEqual(score, 0, context)
        self.assert_close(evidence["runnerUpGap"], expected["runnerUpGap"], f"{context}/runnerUpGap", 1e-12)
        # Check the fixed scan against the published scores too, before inspecting any refit/model.
        selected = 0
        for kind in (1, 2):
            if evidence["selectionMse"][kind] < evidence["selectionMse"][selected] - 1e-12:
                selected = kind
        self.assertEqual(evidence["selectedBasis"], selected, context)
        return expected

    def assert_feature_counters(self, report, evidence, grid_size, context, trace=False):
        expected = evidence_counters(evidence, grid_size)
        for field, value in expected.items():
            self.assertEqual(h.integer(report.get(field), f"{context}/{field}"), value, context)
        state, scratch = numeric_payload_bounds(grid_size)
        payloads = (("stateBytes", state), ("solveScratchBytes", scratch)) if trace else (
            ("trainerStateNumericPayloadBound", state), ("solveTemporaryNumericPayloadBound", scratch)
        )
        for field, value in payloads:
            self.assertEqual(h.integer(report.get(field), f"{context}/{field}", 1), value, context)

    def assert_feature_selection_resources(self, run):
        resources = run["resources"]
        if h.protocol_version(self.config) < 4:
            self.assertNotIn("featureSelection", resources, "legacy resource fields must stay unchanged")
            self.assertNotIn("featureSelection", run, "legacy run fields must stay unchanged")
            for stage in run["stages"]:
                self.assertNotIn("featureSelection", stage, "legacy stage fields must stay unchanged")
            return
        feature = resources.get("featureSelection")
        self.assertIsInstance(feature, dict)
        self.assertEqual(set(feature), {
            "inferenceNumericPayloadPerModel", "inferenceModelCount", "sharedTrainingStateNumericPayloadBound",
            "solveTemporaryNumericPayloadBound", "scope",
        })
        state, scratch = numeric_payload_bounds(self.config["trainingGridSize"])
        for field, value in (("inferenceNumericPayloadPerModel", 112), ("inferenceModelCount", 4),
                             ("sharedTrainingStateNumericPayloadBound", state),
                             ("solveTemporaryNumericPayloadBound", scratch)):
            self.assertEqual(h.integer(feature.get(field), f"resources.featureSelection.{field}", 1), value)
        self.assertEqual(feature["sharedTrainingStateNumericPayloadBound"],
                         run["featureSelection"]["trainerStateNumericPayloadBound"])
        self.assertEqual(feature["solveTemporaryNumericPayloadBound"],
                         run["featureSelection"]["solveTemporaryNumericPayloadBound"])
        self.assertEqual(feature.get("scope"), h.FEATURE_RESOURCE_SCOPE)

    def test_feature_selection_artifact_sets(self):
        self.require_selection_protocol()
        run_ids = {f"s{seed}-{order}" for seed in self.config["seeds"] for order in ("forward", "reverse")}
        self.assertEqual(Counter(run["id"] for run in self.runs), Counter(run_ids))
        predictions = {f"{run_id}-{mode}-predictions.json" for run_id in run_ids for mode in self.modes}
        checkpoints = {f"{run_id}-{mode}.json" for run_id in run_ids for mode in self.persisted_modes}
        stages = {f"{run_id}-stage{stage}-{mode}.json" for run_id in run_ids
                  for stage in range(1, 5) for mode in self.persisted_modes}
        self.assertEqual(len(predictions), 150)
        self.assertEqual(len(checkpoints), 120)
        self.assertEqual(len(stages), 480)
        selective = h.selective_modes_for(self.config)
        predictions |= {f"{run_id}-{mode}-predictions.json" for run_id in run_ids for mode in selective}
        checkpoints |= {f"{run_id}-{mode}.json" for run_id in run_ids for mode in selective}
        stages |= {f"{run_id}-stage{stage}-{mode}.json" for run_id in run_ids
                   for stage in range(1, 5) for mode in selective}
        self.assertEqual({path.name for path in self.artifacts.glob("*-predictions.json")}, predictions)
        self.assertEqual({path.name for path in self.artifacts.glob("*-stage*.json")}, stages)
        self.assertEqual({path.name for path in self.artifacts.glob("s[0-9]*-*.json")},
                         predictions | checkpoints | stages)

    def test_feature_selection_evidence_and_counters(self):
        self.require_selection_protocol()
        for run in self.runs:
            previous = {}
            for index, stage in enumerate(run["stages"], 1):
                with self.subTest(run=run["id"], stage=index):
                    context = f"{run['id']}/stage{index}/featureSelection"
                    report = stage.get("featureSelection")
                    self.assertIsInstance(report, dict, context)
                    self.assertEqual(set(report), REPORT_FIELDS, context)
                    operations = report["operations"]
                    self.assertIsInstance(operations, list, context)
                    completed = sorted(run["stageOrder"][:index])
                    self.assertTrue(all(isinstance(item, dict) for item in operations), context)
                    self.assertEqual([item.get("operation") for item in operations], completed, context)
                    current = {}
                    for evidence in operations:
                        operation = evidence["operation"]
                        targets = [h.oracle_step(self.config, value, operation) for value in self.training_grid]
                        self.assert_feature_evidence(evidence, self.training_grid, targets,
                                                     f"{context}/op{operation}", total=4096)
                        if operation in previous:
                            self.assertEqual(evidence, previous[operation],
                                             f"{context}: later training/evaluation changed completed evidence")
                        current[operation] = evidence
                    self.assert_feature_counters(report, operations, 64, context)
                    self.assertEqual(report["observedSamples"], index * 4096)
                    self.assertEqual(sum(sum(item["gridCounts"]) for item in operations), index * 4096)
                    previous = current
            self.assertEqual(run.get("featureSelection"), run["stages"][-1]["featureSelection"],
                             f"{run['id']}: final evaluation changed the training report")
            self.assertEqual(run["featureSelection"]["observedSamples"], run["oracleQueries"])
            self.assertEqual(run["oracleQueries"], 16384)
            self.assert_feature_selection_resources(run)
        print("VERIFY independent feature evidence: 40 stage reports, 4 operations/run, 4096 labels/op; "
              "weighted fit, unique holdout scoring and weighted refit checked", flush=True)

    def test_basis_stage_predictions_and_metrics(self):
        self.require_selection_protocol()
        checked = 0
        for run in self.runs:
            for mode in h.BASIS_MODES:
                final = self.checkpoint(run, mode)
                reconstructed = h.basis_prediction_records(self.config, final)
                records = self.records(run, mode)
                self.assertEqual(len(records), len(reconstructed))
                for index, (actual, expected) in enumerate(zip(records, reconstructed)):
                    self.assertEqual(actual["input"], expected["input"])
                    self.assertEqual(actual["operations"], expected["operations"])
                    for field in ("expected", "predicted"):
                        self.assert_feature_vector(actual[field], expected[field],
                                                   f"{run['id']}/{mode}/record{index}/{field}")
                metrics = h.derive_metrics(reconstructed, self.config["successTolerance"])
                self.assert_model_metrics(self.final_model_maps(run)[1][mode], metrics,
                                          f"{run['id']}/{mode}/final")
                for index, stage in enumerate(run["stages"], 1):
                    with self.subTest(run=run["id"], mode=mode, stage=index):
                        snapshot = self.checkpoint(run, mode, stage=index)
                        models = self.model_map(stage["models"], f"{run['id']}/stage{index}")
                        metrics = h.derive_metrics(h.basis_prediction_records(self.config, snapshot),
                                                   self.config["successTolerance"])
                        self.assert_model_metrics(models[mode], metrics, f"{run['id']}/stage{index}/{mode}")
                        for field in ("optimizerSteps", "sampleUpdates", "memoryQueries", "memoryHits"):
                            self.assertEqual(models[mode][field], 0, "basis inference has no gradient/replay updates")
                        if index == 4:
                            self.assertEqual(snapshot["featureKinds"], final["featureKinds"])
                            self.assertEqual(h.parameter_bits(snapshot["coefficients"]),
                                             h.parameter_bits(final["coefficients"]))
                        checked += 1
        self.assertEqual(checked, 160)
        print("VERIFY independent basis forward/metrics: 40 final and 160 stage checkpoints checked", flush=True)

    def test_basis_stage_parameter_and_kind_isolation(self):
        self.require_selection_protocol()
        for run in self.runs:
            for mode_index, mode in enumerate(h.BASIS_MODES):
                initial_kind = mode_index if mode_index < 3 else 0
                previous_coefficients = [0.0, 1.0, 0.0] * 4
                previous_kinds = [initial_kind] * 4
                learned = set()
                for index, stage in enumerate(run["stages"], 1):
                    with self.subTest(run=run["id"], mode=mode, stage=index):
                        operation = stage["operation"]
                        snapshot = self.checkpoint(run, mode, stage=index)
                        evidence = {item["operation"]: item for item in stage["featureSelection"]["operations"]}
                        for module in range(4):
                            block = slice(module * 3, module * 3 + 3)
                            actual = snapshot["coefficients"][block]
                            kind = snapshot["featureKinds"][module]
                            context = f"{run['id']}/stage{index}/{mode}/op{module}"
                            if module != operation:
                                self.assertEqual(h.parameter_bits(actual), h.parameter_bits(previous_coefficients[block]),
                                                 f"{context}: another operation changed these coefficient bits")
                                self.assertEqual(kind, previous_kinds[module], context)
                            if module not in learned and module != operation:
                                self.assertEqual(h.parameter_bits(actual), h.parameter_bits([0.0, 1.0, 0.0]), context)
                                self.assertEqual(kind, initial_kind, context)
                                for state in self.evaluation_grid:
                                    self.assertEqual(h.basis_step(snapshot, state, module), state, context)
                            if module in evidence:
                                selected = evidence[module]["selectedBasis"] if mode_index == 3 else mode_index
                                self.assertEqual(kind, selected, context)
                                refit = evidence[module]["refitCoefficients"][selected * 3:selected * 3 + 3]
                                self.assertEqual(h.parameter_bits(actual), h.parameter_bits(refit), context)
                                if mode_index == 3:
                                    fixed = self.checkpoint(run, h.BASIS_MODES[selected], stage=index)
                                    self.assertEqual(h.parameter_bits(actual), h.parameter_bits(fixed["coefficients"][block]),
                                                     f"{context}: fixed and selected refits differ")
                        learned.add(operation)
                        previous_coefficients = snapshot["coefficients"]
                        previous_kinds = snapshot["featureKinds"]
                final = self.checkpoint(run, mode)
                self.assertEqual(h.parameter_bits(previous_coefficients), h.parameter_bits(final["coefficients"]))
                self.assertEqual(previous_kinds, final["featureKinds"])

    def test_basis_restore_in_new_process_with_spaced_paths(self):
        self.require_selection_protocol()
        before = (self.artifacts / "results.json").read_bytes()
        self.assert_restores_in_new_process(h.BASIS_MODES)
        self.assertEqual((self.artifacts / "results.json").read_bytes(), before,
                         "cross-process evaluation changed selection/training reports")
        print("VERIFY basis restore: all 40 final inference checkpoints evaluated in new processes", flush=True)

    def test_basis_corrupt_checkpoints_and_legacy_protocols_are_rejected(self):
        self.require_selection_protocol()
        base = self.checkpoint(self.runs[0], "basis-selected")
        cases = []
        for field in h.BASIS_CHECKPOINT_FIELDS:
            malformed = copy.deepcopy(base)
            malformed.pop(field)
            cases.append((f"missing {field}", malformed, False))
        replacements = {
            "schemaVersion": (0, 2, True, 1.5),
            "architecture": ("unknown-transition-v999", h.SQUARE_ARCHITECTURE),
            "featureLibraryVersion": (0, 2, True, 1.5, "1"),
            "operationCount": (3, 5, True, 4.5),
            "featureKinds": ([], [0, 1, 2], [0] * 5, {"0": 0}, "0,1,2,0", None,
                             [-1, 0, 0, 0], [3, 0, 0, 0], [1.5, 0, 0, 0], [True, 0, 0, 0], ["1", 0, 0, 0]),
            "coefficients": ([], [0.0] * 11, [0.0] * 13, {"0": 0.0}, None),
            "trainingResumeSupported": (True, None, "false"),
        }
        for field, values in replacements.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(base)
                malformed[field] = value
                cases.append((f"invalid {field} {index}", malformed, False))
        for index, value in enumerate(("NaN", "Infinity", "0.0", True, 1000.0001, -1000.0001,
                                       math.nan, math.inf, -math.inf)):
            malformed = copy.deepcopy(base)
            malformed["coefficients"][0] = value
            cases.append((f"invalid coefficient {index}", malformed, not math.isfinite(value)
                          if type(value) in (int, float) else False))
        with tempfile.TemporaryDirectory(prefix="invalid basis with spaces ", dir=self.artifacts) as temporary:
            directory = Path(temporary)
            for name, malformed, allow_nan in cases:
                checkpoint = directory / f"{name}.json"
                checkpoint.write_text(json.dumps(malformed, allow_nan=allow_nan), encoding="utf-8")
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(corruption=name, command=action):
                        output = directory / f"{name} {action} output.json"
                        self.agent_command(action, self.config_path, checkpoint, output, *arguments, rejected=True)
            # Overflow is a syntactically numeric JSON value, distinct from invalid NaN/Infinity tokens.
            checkpoint = directory / "overflow coefficient.json"
            overflow = copy.deepcopy(base)
            overflow["coefficients"][0] = "OVERFLOW_NUMBER"
            checkpoint.write_text(json.dumps(overflow).replace('"OVERFLOW_NUMBER"', '1e999'), encoding="utf-8")
            for action, arguments in (("evaluate", ()), ("predict", ("ops 0 @ 0.375",))):
                with self.subTest(corruption="overflow coefficient", command=action):
                    self.agent_command(action, self.config_path, checkpoint, directory / f"overflow {action}.json",
                                       *arguments, rejected=True)
            checkpoint = self.artifacts / f"{self.runs[0]['id']}-basis-selected.json"
            config_directory = Path(__file__).resolve().parents[1] / "config"
            for version, filename in ((1, "experiment.json"), (2, "local-affine.json"),
                                      (3, "nonlinear-diagnostics.json")):
                legacy = h.load_json(config_directory / filename)
                h.validate_config(legacy)
                self.assertEqual(h.protocol_version(legacy), version)
                config = directory / f"legacy protocol {version}.json"
                config.write_text(json.dumps(legacy, allow_nan=False), encoding="utf-8")
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(protocol=version, command=action):
                        self.agent_command(action, config, checkpoint, directory / f"legacy {version} {action}.json",
                                           *arguments, rejected=True)

    def test_feature_selection_selftest_trace(self):
        self.require_selection_protocol()
        grid = [-1.0 + 2.0 * index / 7 for index in range(8)]
        counts_by_operation = [[1 + ((index + operation) % 3) for index in range(8)] for operation in range(4)]
        targets_by_operation = []
        for operation in range(4):
            offset, slope, amplitude = 0.05 * (operation - 1), 0.10 + 0.025 * operation, 0.20 + 0.025 * operation
            targets_by_operation.append([
                offset + slope * state + amplitude * h.basis_value(state, operation) if operation < 3
                else offset + slope * state + amplitude * state * state * state for state in grid
            ])
        for variant in ("development", "release"):
            with self.subTest(variant=variant):
                document = h.load_json(self.artifacts / f"selftest-{variant}.json")
                self.assertIs(document.get("featureSelectionChecked"), True)
                trace = document.get("featureSelectionTrace")
                self.assertIsInstance(trace, dict)
                self.assertEqual(set(trace), {"schemaVersion", "trainingGridSize", "selectionStride", "finishOrder",
                                             "samples", "evidence", "models", "counters"})
                h.schema(trace, "featureSelectionTrace")
                self.assertEqual(h.integer(trace["trainingGridSize"], "trace.trainingGridSize"), 8)
                self.assertEqual(h.integer(trace["selectionStride"], "trace.selectionStride"), 4)
                self.assertEqual(trace["finishOrder"], [2, 0, 3, 1])
                samples = trace["samples"]
                self.assertIsInstance(samples, list)
                self.assertEqual(len(samples), 32)
                seen = Counter()
                for sample in samples:
                    self.assertIsInstance(sample, dict)
                    self.assertEqual(set(sample), {"operation", "gridIndex", "input", "target", "count"})
                    operation = h.integer(sample["operation"], "trace sample.operation")
                    index = h.integer(sample["gridIndex"], "trace sample.gridIndex")
                    self.assertLess(operation, 4)
                    self.assertLess(index, 8)
                    seen[operation, index] += 1
                    self.assert_close(sample["input"], grid[index], "trace sample input", 1e-12)
                    self.assert_close(sample["target"], targets_by_operation[operation][index], "trace sample target", 1e-12)
                    self.assertEqual(h.integer(sample["count"], "trace sample.count", 1), counts_by_operation[operation][index])
                self.assertEqual(seen, Counter({(operation, index): 1 for operation in range(4) for index in range(8)}))
                evidence = trace["evidence"]
                self.assertIsInstance(evidence, list)
                self.assertEqual(len(evidence), 4)
                reconstructed = []
                for operation, item in enumerate(evidence):
                    self.assertEqual(item["operation"], operation)
                    reconstructed.append(self.assert_feature_evidence(
                        item, grid, targets_by_operation[operation], f"{variant}/featureTrace/op{operation}",
                        counts=counts_by_operation[operation], total=sum(counts_by_operation[operation])
                    ))
                counters = trace["counters"]
                self.assertIsInstance(counters, dict)
                self.assertEqual(set(counters), {*COUNTER_FIELDS, "stateBytes", "solveScratchBytes"})
                self.assert_feature_counters(counters, evidence, 8, f"{variant}/featureTrace/counters", trace=True)
                models = trace["models"]
                self.assertIsInstance(models, list)
                self.assertEqual(len(models), 4)
                self.assertEqual(Counter(model.get("mode") for model in models), Counter(range(4)))
                for model in models:
                    self.assertEqual(set(model), {"mode", "bases", "coefficients"})
                    mode = h.integer(model["mode"], "trace model.mode")
                    self.assertLess(mode, 4)
                    checkpoint = {
                        "schemaVersion": 1, "architecture": h.BASIS_ARCHITECTURE, "featureLibraryVersion": 1,
                        "operationCount": 4, "featureKinds": model["bases"], "coefficients": model["coefficients"],
                        "trainingResumeSupported": False,
                    }
                    h.basis_checkpoint(checkpoint)
                    for operation in range(4):
                        kind = reconstructed[operation]["selectedBasis"] if mode == 3 else mode
                        self.assertEqual(model["bases"][operation], kind)
                        block = slice(operation * 3, operation * 3 + 3)
                        expected = reconstructed[operation]["refitCoefficients"][kind * 3:kind * 3 + 3]
                        self.assert_feature_vector(model["coefficients"][block], expected,
                                                   f"{variant}/featureTrace/model{mode}/op{operation}", coefficients=True)
                        self.assertEqual(h.parameter_bits(model["coefficients"][block]),
                                         h.parameter_bits(evidence[operation]["refitCoefficients"][kind * 3:kind * 3 + 3]))
        print("VERIFY independent feature selftest trace: development/release, 32 counted grid points, "
              "all candidate/selection/refit/model/counter evidence checked", flush=True)
