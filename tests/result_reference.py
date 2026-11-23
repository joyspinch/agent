"""Exact, read-only regression against an archive with the same protocol and config."""

import hashlib
import importlib.util
import unittest
from collections import Counter
from pathlib import Path

_HELPER_SPEC = importlib.util.spec_from_file_location(
    "agent_reference_helpers", Path(__file__).with_name("result_helpers.py")
)
h = importlib.util.module_from_spec(_HELPER_SPEC)
_HELPER_SPEC.loader.exec_module(h)
ARTIFACTS = CONFIG = REFERENCE = None
TIMING_FIELDS = {"trainingMillisecondsAllLearners", "benchmarkMicroseconds"}


class ReferenceTests(unittest.TestCase):
    """Keep the historical test names and exclude only the two observed timings."""

    @classmethod
    def setUpClass(cls):
        if REFERENCE is None:
            raise unittest.SkipTest("--reference was not supplied")
        cls.config = h.load_json(CONFIG)
        h.validate_config(cls.config)
        cls.version = h.protocol_version(cls.config)
        cls.modes = h.modes_for(cls.config)
        cls.neural_modes = h.neural_modes_for(cls.config)
        cls.persisted_modes = h.persisted_modes_for(cls.config)
        cls.selective_modes = h.selective_modes_for(cls.config)
        snapshot = REFERENCE / "config.json"
        if snapshot.is_file():
            reference_config = h.load_json(snapshot)
            h.validate_config(reference_config)
            if h.protocol_version(reference_config) != cls.version:
                raise ValueError("--reference config protocolVersion disagrees with --config")
            if reference_config != cls.config:
                raise ValueError("--reference config snapshot must exactly match --config")
        elif cls.version == 1:
            # The original protocol 1 archive predates config snapshots; authenticate its input bytes.
            manifest = h.load_json(REFERENCE / "runner.json")
            provenance = manifest.get("config")
            digest = hashlib.sha256(CONFIG.read_bytes()).hexdigest()
            if not isinstance(provenance, dict) or provenance.get("sha256") != digest:
                raise ValueError("--reference has no config snapshot or matching historical config SHA-256")
        else:
            raise ValueError("--reference requires a config.json snapshot matching --config")
        cls.current = h.load_json(ARTIFACTS / "results.json")
        cls.reference = h.load_json(REFERENCE / "results.json")
        cls.run_maps = []
        for label, report in (("current", cls.current), ("reference", cls.reference)):
            h.schema(report, label)
            if report.get("experiment") != h.EXPERIMENTS[cls.version]:
                raise ValueError(f"{label}: reference comparison requires protocol {cls.version} in both reports")
            runs = report.get("runs")
            if not isinstance(runs, list) or not runs:
                raise ValueError(f"{label}: results.runs must be nonempty")
            by_id = {}
            for run in runs:
                if not isinstance(run, dict) or not isinstance(run.get("id"), str):
                    raise ValueError(f"{label}: invalid run record")
                if run["id"] in by_id:
                    raise ValueError(f"{label}: duplicate run id {run['id']}")
                by_id[run["id"]] = run
            cls.run_maps.append(by_id)

    def assert_reference_bits(self, actual, expected, context):
        """Preserve every JSON number's signed zero in protocol 5 nested evidence and traces."""
        self.assertEqual(actual, expected, context)
        if isinstance(expected, dict):
            self.assertEqual(set(actual), set(expected), context)
            for field, value in expected.items():
                self.assert_reference_bits(actual[field], value, f"{context}/{field}")
        elif isinstance(expected, list):
            self.assertEqual(len(actual), len(expected), context)
            for index, (value, reference) in enumerate(zip(actual, expected)):
                self.assert_reference_bits(value, reference, f"{context}/{index}")
        elif type(expected) in (int, float):
            h.number(actual, context)
            self.assertEqual(h.parameter_bits([actual]), h.parameter_bits([expected]), context)

    def test_complete_run_mode_and_artifact_sets(self):
        current, reference = self.run_maps
        expected_ids = {f"s{seed}-{order}" for seed in self.config["seeds"]
                        for order in ("forward", "reverse")}
        self.assertEqual(set(reference), expected_ids, "config does not describe the reference run set")
        self.assertEqual(set(current), set(reference), "historical run set changed")
        prediction_names = {f"{run_id}-{mode}-predictions.json" for run_id in reference for mode in self.modes}
        checkpoint_names = {f"{run_id}-{mode}.json" for run_id in reference for mode in self.persisted_modes}
        stage_names = ({f"{run_id}-stage{stage}-{mode}.json" for run_id in reference
                        for stage in range(1, 5) for mode in self.persisted_modes} if self.version >= 2 else set())
        prediction_names |= {f"{run_id}-{mode}-predictions.json" for run_id in reference for mode in self.selective_modes}
        checkpoint_names |= {f"{run_id}-{mode}.json" for run_id in reference for mode in self.selective_modes}
        stage_names |= {f"{run_id}-stage{stage}-{mode}.json" for run_id in reference
                        for stage in range(1, 5) for mode in self.selective_modes}
        for directory, runs in ((ARTIFACTS, current), (REFERENCE, reference)):
            with self.subTest(directory=str(directory)):
                self.assertEqual({path.name for path in directory.glob("*-predictions.json")}, prediction_names)
                self.assertEqual({path.name for path in directory.glob("*-stage*.json")}, stage_names)
                self.assertEqual({path.name for path in directory.glob("s[0-9]*-*.json")},
                                 prediction_names | checkpoint_names | stage_names)
                for run in runs.values():
                    stages = run.get("stages")
                    self.assertIsInstance(stages, list)
                    self.assertEqual(len(stages), 4)
                    locations = [*(stage.get("models") for stage in stages), run.get("finalModels")]
                    for models in locations:
                        self.assertIsInstance(models, list)
                        self.assertTrue(all(isinstance(model, dict) for model in models))
                        self.assertEqual(Counter(model.get("mode") for model in models), Counter(self.modes))
                    if self.version == 5:
                        self.assertIn("expansion", run)
                        self.assertIn("finalSelectiveModels", run)
                        for stage in stages:
                            self.assertIn("expansion", stage)
                            self.assertIn("selectiveModels", stage)
                        selective_locations = [*(stage["selectiveModels"] for stage in stages),
                                               run["finalSelectiveModels"]]
                        for models in selective_locations:
                            self.assertIsInstance(models, list)
                            self.assertTrue(all(isinstance(model, dict) for model in models))
                            self.assertEqual(Counter(model.get("mode") for model in models), Counter(self.selective_modes))
                            for model in models:
                                self.assertEqual(set(model), set(h.SELECTIVE_METRIC_FIELDS))

    def test_exact_stages_final_budgets_and_legacy_resources(self):
        current, reference = self.run_maps
        self.assertEqual(set(current), set(reference))
        self.assertEqual(set(self.current), set(self.reference), "results field set changed")
        for field in set(self.reference) - {"runs"}:
            self.assertEqual(self.current[field], self.reference[field], f"results.{field} changed")
        for field in ("naturalLanguageGeneralizationTested", "powerMeasured"):
            self.assertIs(self.reference.get(field), False)
            self.assertIs(self.current.get(field), False)
        for run_id, expected in reference.items():
            with self.subTest(run=run_id):
                actual = current[run_id]
                self.assertEqual(set(actual), set(expected), f"{run_id}: run field set changed")
                for field in ("id", "seed", "order", "stageOrder", "oracleQueries", "stages",
                              "finalModels", "replay", "resources", "benchmarkTransitions", "benchmarkChecksum"):
                    self.assertIn(field, expected)
                    self.assertIn(field, actual)
                if self.version == 5:
                    for field in ("expansion", "finalSelectiveModels"):
                        self.assertIn(field, expected)
                        self.assertIn(field, actual)
                    for observed, archived in zip(actual["stages"], expected["stages"]):
                        self.assertEqual(set(observed), set(archived), f"{run_id}: stage field set changed")
                        for field in ("expansion", "selectiveModels"):
                            self.assertIn(field, observed)
                            self.assertIn(field, archived)
                # Full nested equality preserves stage/model field sets and all training evidence.
                for field in set(expected) - TIMING_FIELDS - {"resources"}:
                    self.assertEqual(actual[field], expected[field], f"{run_id}: {field} changed")
                    if self.version == 5:
                        self.assert_reference_bits(actual[field], expected[field], f"{run_id}/{field}")
                if self.version == 1 and "perNeuralModel" not in expected["resources"]:
                    # The first p1 archive predates this table; preserve its documented --reference behavior.
                    self.assertEqual(set(expected["resources"]), set(h.LEGACY_RESOURCE_FIELDS))
                    self.assertEqual(set(actual["resources"]) - {"perNeuralModel"}, set(expected["resources"]))
                    for field in h.LEGACY_RESOURCE_FIELDS:
                        self.assertEqual(actual["resources"][field], expected["resources"][field],
                                         f"{run_id}: legacy resource {field} changed")
                    print(f"REFERENCE {run_id}: early protocol 1 resource compatibility: "
                          "exact legacy fields; archived perNeuralModel table unavailable", flush=True)
                else:
                    self.assertEqual(actual["resources"], expected["resources"],
                                     f"{run_id}: protocol {self.version} resources changed")

    def test_exact_prediction_documents_and_checkpoint_weights(self):
        current, reference = self.run_maps
        self.assertEqual(set(current), set(reference))
        for run_id in reference:
            for mode in (*self.modes, *self.selective_modes):
                with self.subTest(run=run_id, mode=mode, artifact="predictions"):
                    name = f"{run_id}-{mode}-predictions.json"
                    actual = h.load_json(ARTIFACTS / name)
                    expected = h.load_json(REFERENCE / name)
                    h.schema(actual, name)
                    h.schema(expected, name)
                    self.assertIsInstance(expected.get("records"), list)
                    self.assertTrue(expected["records"])
                    self.assertEqual(actual, expected, f"{name}: predictions changed")
                    if mode in self.selective_modes:
                        for document in (actual, expected):
                            self.assertEqual(set(document), {"schemaVersion", "predictionKind", "records"}, name)
                            self.assertEqual(document["predictionKind"], h.SELECTIVE_PREDICTION_KIND, name)
                            for record in document["records"]:
                                h.validate_selective_record(record)
                        self.assert_reference_bits(actual, expected, name)
            for mode in (*self.persisted_modes, *self.selective_modes):
                stages = (None, 1, 2, 3, 4) if self.version >= 2 else (None,)
                for stage in stages:
                    with self.subTest(run=run_id, mode=mode, artifact="checkpoint", stage=stage):
                        suffix = mode if stage is None else f"stage{stage}-{mode}"
                        name = f"{run_id}-{suffix}.json"
                        actual = h.load_json(ARTIFACTS / name)
                        expected = h.load_json(REFERENCE / name)
                        fields = (h.EXPANSION_CHECKPOINT_FIELDS if mode in self.selective_modes else
                                  (h.BASIS_CHECKPOINT_FIELDS if mode in h.BASIS_MODES else h.CHECKPOINT_FIELDS))
                        for document in (actual, expected):
                            self.assertEqual(set(document), set(fields), name)
                            if mode in self.selective_modes:
                                h.expansion_checkpoint(document, mode)
                            elif mode in h.BASIS_MODES:
                                h.basis_checkpoint(document)
                            else:
                                h.checkpoint_weights(document, self.config, mode)
                                h.checkpoint_weights({**document, "weights": document["initialWeights"]},
                                                     self.config, mode)
                        for field in fields:
                            self.assertEqual(actual[field], expected[field], f"{name}: {field} changed")
                        numeric_fields = (("coefficients",) if mode in (*h.BASIS_MODES, *self.selective_modes)
                                          else ("weights", "initialWeights"))
                        for field in numeric_fields:
                            self.assertEqual(h.parameter_bits(actual[field]), h.parameter_bits(expected[field]),
                                             f"{name}: {field} bits changed")
        legacy_resources = self.version == 1 and any("perNeuralModel" not in run["resources"]
                                                     for run in reference.values())
        resource_scope = "legacy resources (early archive exception logged)" if legacy_resources else "all resources"
        print(f"REFERENCE protocol {self.version}: {len(reference)} runs, "
              f"{len(self.modes)} numeric and {len(self.selective_modes)} selective modes; "
              f"exact field sets, stages, final metrics, budgets, {resource_scope}, predictions and weights checked; "
              "timing excluded", flush=True)
