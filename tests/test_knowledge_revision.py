"""Independent knowledge-revision verification; invoke with Python -I -B and path arguments."""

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
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Reuse active sampling's command contract and its expected-rejection evidence policy.
active = _load_module("agent_revision_active", "test_active_sampling.py")
legacy, h = active.legacy, active.h
expansion = legacy._expansion
ARTIFACTS = CONFIG = EXE = None
OUTCOMES = ("kept", "learned", "revised", "rejected")
REPORT_FIELDS = {"schemaVersion", "experiment", "trainingGridSize", "maxEvidenceCount", "checkpointScope",
                 "trainingResumeSupported", "outcomes", "runs"}
RUN_FIELDS = {"id", "seed", "order", "oracleQueries", "rounds"}
ROUND_FIELDS = {"round", "name", "oracleQueries", "evidenceCount", "maximumEvidenceCount", "decisions", "measurement"}
DECISION_FIELDS = {"operation", "attempt", "previousVersion", "version", "outcome", "hadIncumbent",
                   "incumbentSelectionMse", "incumbentSelectionMaxError", "incumbentConfirmationMse",
                   "incumbentConfirmationMaxError", "candidate", "servingStatus"}
INCUMBENT_FIELDS = ("incumbentSelectionMse", "incumbentSelectionMaxError", "incumbentConfirmationMse",
                    "incumbentConfirmationMaxError")
NATIVE_CHECKS = ("lifecycleChecked", "duplicateAndNonFiniteChecked", "failureAtomicityChecked",
                 "incumbentDualGatesChecked", "publicationIsolationChecked", "versionAndAttemptChecked",
                 "evidenceCopiesChecked", "boundedEvidenceChecked", "storedKnowledgeAndReactivationChecked")


def empty_checkpoint():
    return {"schemaVersion": 1, "architecture": h.EXPANSION_ARCHITECTURE, "featureLibraryVersion": 2,
            "operationCount": 4, "featureLimit": 6, "statuses": [0] * 4, "featureKinds": [-1] * 4,
            "coefficients": [0.0] * 12, "trainingResumeSupported": False}


def set_block(checkpoint, operation, status, kind=-1, coefficients=(0.0, 0.0, 0.0)):
    checkpoint["statuses"][operation] = status
    checkpoint["featureKinds"][operation] = kind
    checkpoint["coefficients"][3 * operation:3 * operation + 3] = coefficients


def copy_block(destination, source, operation):
    set_block(destination, operation, source["statuses"][operation], source["featureKinds"][operation],
              source["coefficients"][3 * operation:3 * operation + 3])


class KnowledgeRevisionTests(unittest.TestCase):
    agent_command = active.ActiveSamplingTests.agent_command
    preserve_command_evidence = active.ActiveSamplingTests.preserve_command_evidence
    selective_document = expansion.ExpansionChecks.selective_document
    assert_selective_records = expansion.ExpansionChecks.assert_selective_records
    assert_selective_metrics = expansion.ExpansionChecks.assert_selective_metrics
    selective_stdout = expansion.ExpansionChecks.selective_stdout

    @classmethod
    def setUpClass(cls):
        cls.artifacts, cls.config_path = ARTIFACTS, CONFIG
        cls.config = h.load_json(CONFIG)
        h.validate_config(cls.config)
        if h.protocol_version(cls.config) != 5:
            raise ValueError("knowledge revision requires protocol 5")
        if "activeSampling" in cls.config:
            raise ValueError("knowledge revision and active sampling must be separate experiments")
        plan = cls.config.get("knowledgeRevision")
        if not isinstance(plan, dict) or set(plan) != {"rounds"}:
            raise ValueError("config.knowledgeRevision must contain a rounds array")
        rounds = plan["rounds"]
        if (not isinstance(rounds, list) or len(rounds) != 3
                or any(not isinstance(item, dict) or set(item) != {"name", "rules"} for item in rounds)
                or [item["name"] for item in rounds] != ["stable", "drift", "recovery"]):
            raise ValueError("knowledge-revision configuration requires stable, drift and recovery rounds")
        cls.round_names = ["initial", *(item["name"] for item in rounds)]
        cls.round_configs = []
        for rules in [cls.config["rules"], *(item["rules"] for item in rounds)]:
            config = copy.deepcopy(cls.config)
            config.pop("knowledgeRevision")
            config["rules"] = copy.deepcopy(rules)
            h.validate_config(config)
            cls.round_configs.append(config)
        cls.grid, cls.evaluation_grid = h.grids(cls.config)
        cls.report = h.load_json(ARTIFACTS / "results.json")
        cls.runs = cls.report.get("runs")
        if not isinstance(cls.runs, list) or not cls.runs:
            raise ValueError("knowledge-revision results.runs must be a nonempty array")
        cls.reconstructed = {}

    def assert_close(self, actual, expected, context, tolerance=h.PREDICTION_TOLERANCE):
        h.number(actual, context)
        h.number(expected, context)
        self.assertLessEqual(abs(actual - expected), tolerance, f"{context}: {actual!r} != {expected!r}")

    def checkpoint(self, run, scope):
        document = h.load_json(ARTIFACTS / f"{run['id']}-{scope}.json")
        h.expansion_checkpoint(document, "basis-expanded")
        return document

    def references(self, run):
        """Derive decisions and both models from raw round rules; never use reported scores or outcomes."""
        if run["id"] in self.reconstructed:
            return self.reconstructed[run["id"]]
        if run["order"] not in ("forward", "reverse"):
            raise ValueError("knowledge-revision order must be forward or reverse")
        order = list(range(4)) if run["order"] == "forward" else list(reversed(range(4)))
        serving, stored = empty_checkpoint(), empty_checkpoint()
        versions, attempts = [0] * 4, [0] * 4
        maximum_mse = self.config["expansionMaximumMse"]
        maximum_error = self.config["expansionMaximumAbsoluteError"]
        references = []
        for config in self.round_configs:
            decisions = []
            for operation in order:
                targets = [h.oracle_step(config, value, operation) for value in self.grid]
                candidate = expansion.reconstruct_evidence(self.grid, targets, [1] * len(self.grid),
                                                           maximum_mse, maximum_error, operation)
                had_incumbent = stored["statuses"][operation] == 1
                scores = [0.0] * 4
                if had_incumbent:
                    coefficients = stored["coefficients"][3 * operation:3 * operation + 3]
                    kind = stored["featureKinds"][operation]
                    scores[:2] = expansion.score(coefficients, kind, self.grid, targets, range(1, len(self.grid), 4))
                    scores[2:] = expansion.score(coefficients, kind, self.grid, targets, range(0, len(self.grid), 4))
                keep = (had_incumbent and scores[0] <= maximum_mse and scores[1] <= maximum_error
                        and scores[2] <= maximum_mse and scores[3] <= maximum_error)
                previous_version = versions[operation]
                outcome = (0 if keep else ((1 if previous_version == 0 else 2)
                                           if candidate["statuses"][1] == 1 else 3))
                if outcome in (1, 2):
                    versions[operation] += 1
                    set_block(stored, operation, 1, candidate["selectedFeatures"][1], candidate["refitCoefficients"][3:6])
                if outcome == 3:
                    set_block(serving, operation, 2)
                else:
                    copy_block(serving, stored, operation)
                attempts[operation] += 1
                decision = {"operation": operation, "attempt": attempts[operation], "previousVersion": previous_version,
                            "version": versions[operation], "outcome": outcome, "hadIncumbent": had_incumbent,
                            "candidate": candidate, "servingStatus": serving["statuses"][operation]}
                decision.update(zip(INCUMBENT_FIELDS, scores))
                decisions.append(decision)
            for model in (serving, stored):
                h.expansion_checkpoint(model, "basis-expanded")
            references.append({"decisions": decisions, "serving": copy.deepcopy(serving), "stored": copy.deepcopy(stored)})
        self.reconstructed[run["id"]] = references
        return references

    def published_models(self, run):
        """Replay the serialized publication coefficients to keep signed zero and all coefficient bits visible."""
        serving, stored, rounds = empty_checkpoint(), empty_checkpoint(), []
        self.assertEqual(len(run["rounds"]), len(self.round_configs))
        for row in run["rounds"]:
            self.assertEqual(len(row["decisions"]), 4)
            for decision in row["decisions"]:
                operation = h.integer(decision["operation"], "published operation")
                outcome = h.integer(decision["outcome"], "published outcome")
                self.assertLess(operation, 4)
                self.assertLess(outcome, 4)
                if outcome in (1, 2):
                    candidate = decision["candidate"]
                    set_block(stored, operation, 1, candidate["selectedFeatures"][1], candidate["refitCoefficients"][3:6])
                if outcome == 3:
                    set_block(serving, operation, 2)
                else:
                    copy_block(serving, stored, operation)
            for model in (serving, stored):
                h.expansion_checkpoint(model, "basis-expanded")
            rounds.append({"serving": copy.deepcopy(serving), "stored": copy.deepcopy(stored)})
        return rounds

    def assert_candidate(self, actual, expected, context):
        self.assertIsInstance(actual, dict, context)
        self.assertEqual(set(actual), expansion.EVIDENCE_FIELDS, context)
        for field in ("operation", "fitSamples", "selectionSamples", "confirmationSamples", "candidateCount", "expanded"):
            self.assertEqual(h.integer(actual[field], f"{context}/{field}"), expected[field], context)
        for field in ("gridCounts", "selectedFeatures", "statuses", "reasons"):
            self.assertIsInstance(actual[field], list, context)
            self.assertEqual(len(actual[field]), len(expected[field]), context)
            for value in actual[field]:
                h.integer(value, f"{context}/{field}[]")
            self.assertEqual(actual[field], expected[field], context)
        for field in expansion.FLOAT_EVIDENCE_FIELDS:
            self.assertIsInstance(actual[field], list, context)
            self.assertEqual(len(actual[field]), len(expected[field]), context)
            tolerance = 1e-10 if field in ("candidateCoefficients", "refitCoefficients") else 1e-12
            for index, value in enumerate(actual[field]):
                self.assert_close(value, expected[field][index], f"{context}/{field}[{index}]", tolerance)
                if field not in ("candidateCoefficients", "refitCoefficients"):
                    self.assertGreaterEqual(value, 0.0, context)
        count = expected["candidateCount"]
        for field, multiplier in (("candidateCoefficients", 3), ("selectionMse", 1), ("selectionMaxError", 1)):
            unused = actual[field][count * multiplier:]
            self.assertEqual(h.parameter_bits(unused), h.parameter_bits([0.0] * len(unused)), context)

    @contextmanager
    def verified_command(self, action, config, checkpoint, output, *arguments, rejected=False):
        result = self.agent_command(action, config, checkpoint, output, *arguments, rejected=rejected)
        try:
            yield result
        except Exception:
            # Preserve successful process output too when the subsequent independent comparison fails.
            self.preserve_command_evidence(result.args, config, checkpoint, output, result.returncode,
                                           result.stdout, result.stderr, "failed-verification")
            raise

    def test_report_layout_and_label_budget(self):
        h.schema(self.report, "knowledge-revision results")
        self.assertEqual(set(self.report), REPORT_FIELDS)
        self.assertEqual(self.report["experiment"], "bounded-knowledge-revision-v1")
        self.assertEqual(h.integer(self.report["trainingGridSize"], "trainingGridSize"), 64)
        self.assertEqual(self.config["trainingGridSize"], 64)
        self.assertEqual(h.integer(self.report["maxEvidenceCount"], "maxEvidenceCount"), 4)
        self.assertEqual(self.report["checkpointScope"], "inference-only")
        self.assertIs(self.report["trainingResumeSupported"], False)
        self.assertEqual(self.report["outcomes"], list(OUTCOMES))
        self.assertEqual(len(self.config["seeds"]), 5)
        expected = [(seed, order) for seed in self.config["seeds"] for order in ("forward", "reverse")]
        self.assertEqual(Counter((run["seed"], run["order"]) for run in self.runs), Counter(expected))
        self.assertEqual(len(self.runs), 10)
        self.assertFalse(any(abs(value - training) <= 1e-12
                             for value in self.evaluation_grid for training in self.grid))
        for run in self.runs:
            context = run["id"]
            self.assertEqual(set(run), RUN_FIELDS, context)
            h.integer(run["seed"], f"{context}/seed", 1)
            self.assertEqual(context, f"s{run['seed']}-{run['order']}")
            self.assertEqual(h.integer(run["oracleQueries"], f"{context}/oracleQueries"), 1024)
            self.assertEqual(len(run["rounds"]), 4, context)
            order = list(range(4)) if run["order"] == "forward" else list(reversed(range(4)))
            for number, row in enumerate(run["rounds"]):
                self.assertEqual(set(row), ROUND_FIELDS, context)
                self.assertEqual(h.integer(row["round"], "round"), number, context)
                self.assertEqual(row["name"], self.round_names[number], context)
                self.assertEqual(h.integer(row["oracleQueries"], "round.oracleQueries"), 256, context)
                self.assertEqual(h.integer(row["evidenceCount"], "evidenceCount"), 4, context)
                self.assertEqual(h.integer(row["maximumEvidenceCount"], "maximumEvidenceCount"), 4, context)
                self.assertEqual(len(row["decisions"]), 4, context)
                self.assertEqual([h.integer(item["operation"], "operation") for item in row["decisions"]], order, context)
            self.assertEqual(sum(row["oracleQueries"] for row in run["rounds"]), run["oracleQueries"])
        snapshots = {f"{run['id']}-{scope}.json" for run in self.runs for scope in ("serving", "stored")}
        self.assertEqual({path.name for path in ARTIFACTS.glob("s[0-9]*-*.json")}, snapshots)
        self.assertFalse(list(ARTIFACTS.glob("*-predictions.json")))
        self.assertFalse(list(ARTIFACTS.glob("*-stage*.json")))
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

    def test_independent_round_candidate_reconstruction(self):
        for run in self.runs:
            references = self.references(run)
            self.assertEqual(len(run["rounds"]), len(references))
            for number, (row, reference) in enumerate(zip(run["rounds"], references)):
                self.assertEqual(len(row["decisions"]), 4)
                for actual, expected in zip(row["decisions"], reference["decisions"]):
                    context = f"{run['id']}/round{number}/op{expected['operation']}"
                    with self.subTest(context=context):
                        self.assert_candidate(actual["candidate"], expected["candidate"], context)
                        self.assertEqual(actual["candidate"]["gridCounts"], [1] * 64, context)
                        self.assertEqual((actual["candidate"]["fitSamples"], actual["candidate"]["selectionSamples"],
                                          actual["candidate"]["confirmationSamples"]), (32, 16, 16), context)

    def test_independent_incumbent_gates_versions_and_serving_status(self):
        for run in self.runs:
            for number, (row, reference) in enumerate(zip(run["rounds"], self.references(run))):
                for actual, expected in zip(row["decisions"], reference["decisions"]):
                    context = f"{run['id']}/round{number}/op{expected['operation']}"
                    with self.subTest(context=context):
                        self.assertEqual(set(actual), DECISION_FIELDS, context)
                        for field in ("operation", "attempt", "previousVersion", "version", "outcome", "servingStatus"):
                            self.assertEqual(h.integer(actual[field], f"{context}/{field}"), expected[field], context)
                        self.assertIs(actual["hadIncumbent"], expected["hadIncumbent"], context)
                        for field in INCUMBENT_FIELDS:
                            self.assert_close(actual[field], expected[field], f"{context}/{field}", 1e-12)
                            self.assertGreaterEqual(actual[field], 0.0, context)
                        if not expected["hadIncumbent"]:
                            self.assertEqual(h.parameter_bits([actual[field] for field in INCUMBENT_FIELDS]),
                                             h.parameter_bits([0.0] * 4), context)

    def test_round_measurements_from_reconstructed_serving_models(self):
        for run in self.runs:
            for number, (row, reference) in enumerate(zip(run["rounds"], self.references(run))):
                context = f"{run['id']}/round{number}/measurement"
                records = h.selective_prediction_records(self.round_configs[number], reference["serving"])
                metrics = h.derive_selective_metrics(records, self.config["successTolerance"])
                with self.subTest(context=context):
                    self.assert_selective_metrics(row["measurement"], metrics, "knowledge-revision", context)

    def test_final_snapshot_schema_and_exact_publication_bits(self):
        for run in self.runs:
            independent, published = self.references(run)[-1], self.published_models(run)[-1]
            for scope in ("serving", "stored"):
                with self.subTest(run=run["id"], scope=scope):
                    actual = self.checkpoint(run, scope)
                    self.assertEqual(set(actual), set(h.EXPANSION_CHECKPOINT_FIELDS))
                    self.assertEqual({key: value for key, value in actual.items() if key != "coefficients"},
                                     {key: value for key, value in independent[scope].items() if key != "coefficients"})
                    self.assertEqual(actual["statuses"], published[scope]["statuses"])
                    self.assertEqual(actual["featureKinds"], published[scope]["featureKinds"])
                    self.assertEqual(h.parameter_bits(actual["coefficients"]), h.parameter_bits(published[scope]["coefficients"]))
                    for index, value in enumerate(independent[scope]["coefficients"]):
                        self.assert_close(actual["coefficients"][index], value, f"{run['id']}/{scope}/coefficient{index}")
                    if scope == "stored":
                        self.assertNotIn(2, actual["statuses"], "stored knowledge must retain its last accepted block")

    def test_all_snapshots_cross_process_evaluate_and_predict(self):
        checked = 0
        with tempfile.TemporaryDirectory(prefix="revision restore with spaces ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            config_path = directory / "final round raw config.json"
            config_path.write_text(json.dumps(self.round_configs[-1], allow_nan=False), encoding="utf-8")
            config_bytes = config_path.read_bytes()
            initial_config_path = directory / "initial raw config.json"
            shutil.copyfile(CONFIG, initial_config_path)
            initial_config_bytes = initial_config_path.read_bytes()
            for run in self.runs:
                for scope in ("serving", "stored"):
                    context = f"{run['id']}/{scope}"
                    with self.subTest(context=context):
                        original = ARTIFACTS / f"{run['id']}-{scope}.json"
                        checkpoint_path = directory / f"{run['id']} {scope} checkpoint.json"
                        shutil.copyfile(original, checkpoint_path)
                        checkpoint_bytes = checkpoint_path.read_bytes()
                        digest = hashlib.sha256(checkpoint_bytes).digest()
                        model = self.checkpoint(run, scope)
                        output = directory / f"{run['id']} {scope} evaluated.json"
                        with self.verified_command("evaluate", config_path, checkpoint_path, output) as result:
                            records = self.selective_document(output)["records"]
                            expected = h.selective_prediction_records(self.round_configs[-1], model)
                            self.assert_selective_records(records, expected, context, self.config["predictionRestoreTolerance"])
                            metrics = h.derive_selective_metrics(expected, self.config["successTolerance"])
                            self.assert_selective_metrics(self.selective_stdout(result), metrics, "selective-restored", context)
                            self.assertEqual(checkpoint_path.read_bytes(), checkpoint_bytes)
                            self.assertEqual(original.read_bytes(), checkpoint_bytes)
                            self.assertEqual(config_path.read_bytes(), config_bytes)
                        initial, operations = 0.375, (0, 2, 1, 3)
                        expected = h.selective_prediction_record(model, initial, operations)
                        previous = None
                        forms = ("start 0.375 | 0 | 2 | 1 | 3", "ops 0,2,1,3 @ 0.375")
                        for syntax, expression in enumerate(forms):
                            output = directory / f"{run['id']} {scope} predict form{syntax}.json"
                            # Switching the oracle rules must not change checkpoint-only prediction.
                            predict_config = config_path if syntax == 0 else initial_config_path
                            with self.verified_command("predict", predict_config, checkpoint_path, output, expression) as result:
                                document = self.selective_document(output, with_expected=False)
                                self.assert_selective_records(document["records"], [expected], context,
                                                              self.config["predictionRestoreTolerance"], with_expected=False)
                                self.assertEqual(self.selective_stdout(result), document)
                                if previous is not None:
                                    self.assertEqual(document, previous)
                                    actual_prefix = document["records"][0]["predicted"][:expected["acceptedSteps"]]
                                    previous_prefix = previous["records"][0]["predicted"][:expected["acceptedSteps"]]
                                    self.assertEqual(h.parameter_bits(actual_prefix), h.parameter_bits(previous_prefix))
                                previous = document
                                self.assertEqual(hashlib.sha256(checkpoint_path.read_bytes()).digest(), digest)
                                self.assertEqual(checkpoint_path.read_bytes(), checkpoint_bytes)
                                self.assertEqual(original.read_bytes(), checkpoint_bytes)
                                self.assertEqual(config_path.read_bytes(), config_bytes)
                                self.assertEqual(initial_config_path.read_bytes(), initial_config_bytes)
                        checked += 1
        self.assertEqual(checked, 20)

    def test_malformed_inference_checkpoints_rejected(self):
        valid = self.checkpoint(self.runs[0], "serving")
        cases = {"truncated": "{", "not object": "[]"}
        replacements = {"schemaVersion": (2, True), "architecture": ("unsupported",),
                        "featureLibraryVersion": (1, True), "operationCount": (3, True),
                        "featureLimit": (4, True, 6.5), "trainingResumeSupported": (True, "false"),
                        "statuses": ([1] * 3, [3, 1, 1, 1], [True, 1, 1, 1]),
                        "featureKinds": ([0] * 3, [6, 0, 0, 0], [True, 0, 0, 0]),
                        "coefficients": ([0.0] * 11, [1000.01] + [0.0] * 11,
                                         ["NaN"] + [0.0] * 11, [True] + [0.0] * 11)}
        for field, values in replacements.items():
            for index, value in enumerate(values):
                malformed = copy.deepcopy(valid)
                malformed[field] = value
                with self.assertRaises(ValueError, msg=f"{field}/{index}"):
                    h.expansion_checkpoint(malformed)
                cases[f"invalid {field} {index}"] = json.dumps(malformed, allow_nan=False)
        for field in h.EXPANSION_CHECKPOINT_FIELDS:
            malformed = copy.deepcopy(valid)
            del malformed[field]
            cases[f"missing {field}"] = json.dumps(malformed, allow_nan=False)
        malformed = copy.deepcopy(valid)
        malformed["trainingHistory"] = []
        cases["extra training history"] = json.dumps(malformed, allow_nan=False)
        active_block = copy.deepcopy(valid)
        set_block(active_block, 0, 1, 0, [0.1, 0.2, 0.3])
        for field, value in (("featureKinds", -1), ("statuses", 1.5)):
            malformed = copy.deepcopy(active_block)
            malformed[field][0] = value
            cases[f"active invalid {field}"] = json.dumps(malformed, allow_nan=False)
        for status in (0, 2):
            for field, value in (("featureKinds", 0), ("coefficients", 0.01)):
                malformed = copy.deepcopy(active_block)
                set_block(malformed, 0, status)
                malformed[field][0] = value
                cases[f"inactive {status} invalid {field}"] = json.dumps(malformed, allow_nan=False)
        overflow = copy.deepcopy(active_block)
        overflow["coefficients"][0] = "NUMBER_OVERFLOW"
        cases["nonfinite number"] = json.dumps(overflow).replace('"NUMBER_OVERFLOW"', "1e999")
        with tempfile.TemporaryDirectory(prefix="revision malformed checkpoints ", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for name, text in cases.items():
                checkpoint_path = directory / f"{name}.json"
                checkpoint_path.write_text(text, encoding="utf-8")
                before = checkpoint_path.read_bytes()
                for action, arguments in (("evaluate", ()), ("predict", ("ops 0,2,1 @ 0.375",))):
                    with self.subTest(case=name, action=action):
                        output = directory / f"{name} {action} output.json"
                        with self.verified_command(action, CONFIG, checkpoint_path, output, *arguments, rejected=True):
                            self.assertEqual(checkpoint_path.read_bytes(), before)

    def test_native_revision_trace_gradient_and_replay(self):
        traces = []
        fixture_grid = [-1.0 + 2.0 * index / 15 for index in range(16)]
        fixture = empty_checkpoint()
        for operation in range(4):
            def target(value):
                nonlinear = (abs(value), math.sin(math.pi * value), value * value, value * value * value)[operation]
                return (0.05 * (operation - 1) + 0.025 + (0.10 + 0.025 * operation) * value
                        + (0.20 + 0.025 * operation) * nonlinear)

            candidate = expansion.reconstruct_evidence(fixture_grid, [target(value) for value in fixture_grid],
                                                       [1] * 16, 1e-6, 0.003, operation)
            self.assertEqual(candidate["statuses"][1], 1)
            set_block(fixture, operation, 1, candidate["selectedFeatures"][1], candidate["refitCoefficients"][3:6])
        for variant in ("development", "release"):
            document = h.load_json(ARTIFACTS / f"selftest-{variant}.json")
            h.schema(document, "selftest")
            self.assertIs(document.get("passed"), True)
            self.assertIs(document.get("gridDisjoint"), True)
            for field in ("maximumNormalizedGradientError", "maximumLocalNormalizedGradientError",
                          "maximumSquareNormalizedGradientError"):
                self.assertLessEqual(h.number(document.get(field), field), self.config["gradientTolerance"])
            replay = document.get("replay")
            self.assertIsInstance(replay, dict)
            self.assertEqual(h.integer(replay.get("capacity"), "replay.capacity"), 8)
            self.assertEqual(h.integer(replay.get("count"), "replay.count"), 8)
            self.assertGreaterEqual(h.integer(replay.get("duplicates"), "replay.duplicates"), 400)
            self.assertGreater(h.integer(replay.get("evictions"), "replay.evictions"), 0)
            self.assertEqual(h.integer(replay.get("conflictsRejected"), "replay.conflictsRejected"), 1)
            self.assertIs(document.get("activeSampling", {}).get("passed"), True)
            self.assertIs(document.get("featureExpansionChecked"), True)
            trace = document.get("knowledgeRevision")
            self.assertIsInstance(trace, dict)
            h.schema(trace, "native knowledge revision")
            self.assertIs(trace.get("passed"), True)
            self.assertIs(trace.get("fixtureIndependent"), True)
            self.assertEqual(h.integer(trace.get("trainingGridSize"), "trace.trainingGridSize"), 16)
            self.assertEqual(trace.get("operationOrder"), [2, 0, 3, 1])
            self.assertEqual(trace.get("maximumMse"), 1e-6)
            self.assertEqual(trace.get("maximumAbsoluteError"), 0.003)
            for field in NATIVE_CHECKS:
                self.assertIs(trace.get(field), True, field)
            self.assertEqual(h.integer(trace.get("maximumEvidenceCount"), "trace.maximumEvidenceCount"), 4)
            self.assertEqual(h.integer(trace.get("evidenceCount"), "trace.evidenceCount"), 4)
            self.assertEqual(h.integer(trace.get("repeatFinishes"), "trace.repeatFinishes"), 16)
            self.assertEqual(trace.get("versions"), [2] * 4)
            self.assertEqual(trace.get("attempts"), [9] * 4)
            rounds = trace.get("rounds")
            self.assertIsInstance(rounds, list)
            self.assertEqual(len(rounds), 5)
            for number, row in enumerate(rounds):
                self.assertEqual(h.integer(row.get("round"), "trace.round"), number)
                self.assertEqual(row.get("outcomes"), [[1] * 4, [0] * 4, [2] * 4, [3] * 4, [0] * 4][number])
                self.assertEqual(row.get("versions"), [1 if number < 2 else 2] * 4)
                self.assertEqual(row.get("attempts"), [number + 1] * 4)
                self.assertEqual(row.get("servingStatuses"), [2 if number == 3 else 1] * 4)
                self.assertEqual(row.get("storedStatuses"), [1] * 4)
                self.assertEqual(h.integer(row.get("evidenceCount"), "trace.round.evidenceCount"), 4)
            for scope in ("serving", "stored"):
                model = trace.get(scope)
                self.assertIsInstance(model, dict)
                self.assertEqual(set(model), {"featureLimit", "statuses", "featureKinds", "coefficients"})
                checkpoint = {**empty_checkpoint(), **model}
                h.expansion_checkpoint(checkpoint, "basis-expanded")
                self.assertEqual(model["statuses"], fixture["statuses"])
                self.assertEqual(model["featureKinds"], fixture["featureKinds"])
                for index, value in enumerate(fixture["coefficients"]):
                    self.assert_close(model["coefficients"][index], value, f"{variant}/native/{scope}/coefficient{index}")
            self.assertEqual(trace["serving"], trace["stored"])
            self.assertEqual(h.parameter_bits(trace["serving"]["coefficients"]), h.parameter_bits(trace["stored"]["coefficients"]))
            traces.append(trace)
        self.assertEqual(traces[0], traces[1], "development and release revision selftests diverged")
        for scope in ("serving", "stored"):
            self.assertEqual(h.parameter_bits(traces[0][scope]["coefficients"]),
                             h.parameter_bits(traces[1][scope]["coefficients"]))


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
