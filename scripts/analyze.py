"""Read-only protocol 3/4/5 analysis after independent verification."""

import argparse
import importlib.util
import json
import math
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SELECTIVE_MODES = ("basis-guarded", "basis-expanded")
EXPANSION_WORK_FIELDS = (
    "observedSamples", "fitSamples", "selectionSamples", "confirmationSamples",
    "candidateFitObservations", "candidateFitPointInsertions", "solveCount", "selectionPredictions",
    "confirmationPredictions", "refitPointInsertions", "expansionOperations",
)


def verification_module():
    spec = importlib.util.spec_from_file_location("independent_checks", ROOT / "tests/test_results.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def distribution(values):
    return {"mean": statistics.mean(values), "minimum": min(values), "maximum": max(values)}


def grid_errors(checks, config, checkpoint, operation, inputs):
    if checkpoint["architecture"] == "selected-basis-transition-v1":
        predicted = [checks.basis_step(checkpoint, value, operation) for value in inputs]
    else:
        predicted = [checks.neural_step(checkpoint["weights"], checkpoint["hiddenSize"], value,
                                        operation, checkpoint["architecture"]) for value in inputs]
    errors = [value - checks.oracle_step(config, source, operation)
              for value, source in zip(predicted, inputs)]
    if not all(math.isfinite(error) for error in errors):
        raise ValueError("non-finite grid prediction error")
    return {"mse": math.fsum(error * error for error in errors) / len(errors),
            "mae": math.fsum(abs(error) for error in errors) / len(errors)}


def nullable_distribution(values):
    defined = [value for value in values if value is not None]
    summary = distribution(defined) if defined else {"mean": None, "minimum": None, "maximum": None}
    return {"definedCount": len(defined), "nullCount": len(values) - len(defined), **summary}


def selective_checkpoints(checks, artifacts, run_id, stage=None):
    snapshots = {}
    fields = {
        "schemaVersion", "architecture", "featureLibraryVersion", "operationCount", "featureLimit",
        "statuses", "featureKinds", "coefficients", "trainingResumeSupported",
    }
    for mode, limit in zip(SELECTIVE_MODES, (3, 6)):
        suffix = mode if stage is None else f"stage{stage}-{mode}"
        checkpoint = checks.load_json(artifacts / f"{run_id}-{suffix}.json")
        checks.schema(checkpoint, "selective checkpoint")
        if set(checkpoint) != fields or checkpoint["architecture"] != "guarded-expansion-transition-v1":
            raise ValueError("selective checkpoint fields or architecture disagree with the frozen schema")
        for field, expected in (("featureLibraryVersion", 2), ("operationCount", 4), ("featureLimit", limit)):
            if checks.integer(checkpoint[field], f"checkpoint.{field}") != expected:
                raise ValueError(f"selective checkpoint {field} disagrees with mode {mode}")
        if checkpoint["trainingResumeSupported"] is not False:
            raise ValueError("selective checkpoint must explicitly disable training resume")
        for field, length in (("statuses", 4), ("featureKinds", 4), ("coefficients", 12)):
            if not isinstance(checkpoint[field], list) or len(checkpoint[field]) != length:
                raise ValueError(f"selective checkpoint {field} has an invalid shape")
        for operation, status in enumerate(checkpoint["statuses"]):
            if checks.integer(status, "checkpoint.statuses[]") > 2:
                raise ValueError("selective checkpoint status must be in 0..2")
            kind = checks.integer(checkpoint["featureKinds"][operation], "checkpoint.featureKinds[]", -1)
            if (status == 1 and not 0 <= kind < limit) or (status != 1 and kind != -1):
                raise ValueError("selective checkpoint feature disagrees with status or feature limit")
            for coefficient in checkpoint["coefficients"][operation * 3:operation * 3 + 3]:
                if abs(checks.number(coefficient, "checkpoint.coefficients[]")) > 1000:
                    raise ValueError("selective checkpoint coefficient exceeds the frozen bound")
                if status != 1 and coefficient != 0:
                    raise ValueError("inactive selective checkpoint coefficients must be zero")
        snapshots[mode] = checkpoint
    return snapshots


def feature_expansion(checks, artifacts, results):
    runs = []
    for run in results["runs"]:
        stages = [{
            "stage": stage["stage"], "operation": stage["operation"],
            "expansion": stage["expansion"], "selectiveModels": stage["selectiveModels"],
            "checkpoints": selective_checkpoints(checks, artifacts, run["id"], stage["stage"]),
        } for stage in run["stages"]]
        runs.append({
            "id": run["id"], "seed": run["seed"], "order": run["order"],
            "expansion": run["expansion"], "finalSelectiveModels": run["finalSelectiveModels"],
            "resources": run["resources"]["featureExpansion"],
            "checkpoints": selective_checkpoints(checks, artifacts, run["id"]), "stages": stages,
        })
    summaries = []
    nullable_fields = ("compositionMae", "compositionMaxError", "conditionalSuccessRate", "trajectoryMae")
    for mode in SELECTIVE_MODES:
        models = [model for run in runs for model in run["finalSelectiveModels"] if model["mode"] == mode]
        if len(models) != len(runs):
            raise ValueError("unexpected final selective mode set")
        final = {field: distribution([model[field] for model in models]) for field in (
            "compositionCount", "compositionAccepted", "compositionCoverage", "overallSuccessRate",
            "trajectorySteps", "totalTrajectorySteps", "pendingRefusals", "modelRefusals",
            "domainRefusals", "outOfRange",
        )}
        final.update({field: nullable_distribution([model[field] for model in models])
                      for field in nullable_fields})
        for field in ("singleAccepted", "singleCount", "singleCoverage", "singleMae"):
            summarize = nullable_distribution if field == "singleMae" else distribution
            final[field] = [summarize([model[field][operation] for model in models]) for operation in range(4)]
        summaries.append({"mode": mode, "final": final})
    by_operation = []
    for operation in range(4):
        evidence = [item for run in runs for item in run["expansion"]["operations"]
                    if item["operation"] == operation]
        if len(evidence) != len(runs):
            raise ValueError("missing operation expansion evidence")
        modes = []
        for index, mode in enumerate(SELECTIVE_MODES):
            snapshots = [run["checkpoints"][mode] for run in runs]
            limit = snapshots[0]["featureLimit"]
            modes.append({
                "mode": mode,
                "statusCounts": {name: sum(snapshot["statuses"][operation] == status for snapshot in snapshots)
                                 for status, name in enumerate(("unknown", "accepted", "rejected"))},
                "rejectionReasonCounts": {
                    name: sum(item["statuses"][index] == 2 and item["reasons"][index] == reason
                              for item in evidence)
                    for reason, name in ((1, "selection"), (2, "confirmation"))},
                # Evidence records the selected winner even when its model is rejected.
                "selectedFeatureCounts": [sum(item["selectedFeatures"][index] == kind for item in evidence)
                                          for kind in range(limit)],
                "acceptedFeatureCounts": [sum(snapshot["statuses"][operation] == 1
                                              and snapshot["featureKinds"][operation] == kind
                                              for snapshot in snapshots) for kind in range(limit)],
            })
        by_operation.append({
            "operation": operation,
            "candidateCount": distribution([item["candidateCount"] for item in evidence]),
            "expandedOperationCount": sum(item["expanded"] == 1 for item in evidence), "modes": modes,
        })
    resource_fields = (
        "inferenceNumericPayloadPerModel", "inferenceModelCount", "sharedTrainingStateNumericPayloadBound",
        "solveTemporaryNumericPayloadBound",
    )
    resource_scope = runs[0]["resources"]["scope"]
    if any(run["resources"]["scope"] != resource_scope for run in runs):
        raise ValueError("inconsistent expansion resource scope")
    return {
        "scope": "Selective metrics copied from independently verified results; no fallback predictions; "
                 "nullable distributions exclude nulls and report both defined and null counts",
        "thresholds": {field: runs[0]["expansion"][field] for field in ("maximumMse", "maximumAbsoluteError")},
        "summaryByOperation": by_operation, "summaries": summaries,
        "work": {field: distribution([run["expansion"][field] for run in runs])
                 for field in EXPANSION_WORK_FIELDS},
        "resources": {"scope": resource_scope, **{
            field: distribution([run["resources"][field] for run in runs]) for field in resource_fields}},
        "runs": runs,
    }


def analyze(checks, artifacts, config):
    checks.validate_config(config)
    protocol = checks.protocol_version(config)
    if protocol not in (3, 4, 5):
        raise ValueError("diagnostics require protocol 3, 4 or 5")
    results = checks.load_json(artifacts / "results.json")
    if results.get("experiment") != checks.EXPERIMENTS[protocol]:
        raise ValueError("unexpected experiment report")
    training, evaluation = checks.grids(config)
    per_run = []
    persisted_modes = checks.persisted_modes_for(config) if protocol >= 4 else checks.neural_modes_for(config)
    for run in results["runs"]:
        models = []
        for mode in persisted_modes:
            final = checks.load_json(artifacts / f"{run['id']}-{mode}.json")
            if mode in checks.neural_modes_for(config):
                checks.checkpoint_weights(final, config, mode)
            else:
                checks.basis_checkpoint(final)
            operations = []
            for stage in run["stages"]:
                operation = stage["operation"]
                snapshot = checks.load_json(artifacts / f"{run['id']}-stage{stage['stage']}-{mode}.json")
                if mode in checks.neural_modes_for(config):
                    checks.checkpoint_weights(snapshot, config, mode)
                else:
                    checks.basis_checkpoint(snapshot)
                operations.append({
                    "stage": stage["stage"], "operation": operation,
                    "trainingAtLearn": grid_errors(checks, config, snapshot, operation, training),
                    "evaluationAtLearn": grid_errors(checks, config, snapshot, operation, evaluation),
                    "trainingFinal": grid_errors(checks, config, final, operation, training),
                    "evaluationFinal": grid_errors(checks, config, final, operation, evaluation),
                })
            models.append({"mode": mode, "operations": operations})
        entry = {"id": run["id"], "seed": run["seed"], "order": run["order"],
                 "neuralModels": [model for model in models if model["mode"] in checks.neural_modes_for(config)],
                 "finalModels": run["finalModels"]}
        if protocol >= 4:
            entry["basisModels"] = [model for model in models if model["mode"] not in checks.neural_modes_for(config)]
            entry["featureSelection"] = run["featureSelection"]
        per_run.append(entry)
    expected_ids = {f"s{seed}-{order}" for seed in config["seeds"] for order in ("forward", "reverse")}
    if len(per_run) != len(expected_ids) or {run["id"] for run in per_run} != expected_ids:
        raise ValueError("unexpected run set")
    summaries = []
    for mode in checks.modes_for(config):
        final_models = [model for run in per_run for model in run["finalModels"] if model["mode"] == mode]
        if len(final_models) != len(per_run):
            raise ValueError("unexpected mode set")
        summary = {"mode": mode, "final": {
            field: distribution([model[field] for model in final_models])
            for field in ("compositionMae", "compositionMaxError", "trajectoryMae", "successRate")}}
        summary["final"]["singleMae"] = distribution([
            math.fsum(model["singleMae"]) / 4 for model in final_models])
        if mode in persisted_modes:
            operations = [item for run in per_run
                          for model in run["neuralModels"] + run.get("basisModels", [])
                          if model["mode"] == mode for item in model["operations"]]
            summary["fit"] = {field: {
                metric: distribution([item[field][metric] for item in operations])
                for metric in ("mse", "mae")}
                for field in ("trainingAtLearn", "evaluationAtLearn", "trainingFinal", "evaluationFinal")}
            old = [item for item in operations if item["stage"] < 4]
            summary["oldOperationMaeChange"] = distribution([
                item["evaluationFinal"]["mae"] - item["evaluationAtLearn"]["mae"] for item in old])
        summaries.append(summary)
    report = {
        "schemaVersion": 1, "experiment": checks.EXPERIMENTS[protocol],
        "scope": "Offline diagnostics from verified inference weights; no updates, extra labels or model selection",
        "runCount": len(per_run), "trainingGridSize": len(training), "evaluationGridSize": len(evaluation),
        "summaryScope": "Means include all seeds and both orders; paired orders are not independent seeds",
        "summaries": summaries, "runs": per_run,
    }
    if protocol >= 4:
        selections = []
        for operation in range(4):
            evidence = [item for run in per_run for item in run["featureSelection"]["operations"]
                        if item["operation"] == operation]
            if len(evidence) != len(per_run):
                raise ValueError("missing operation selection evidence")
            modes = []
            for mode in persisted_modes:
                items = [item for run in per_run for model in run["neuralModels"] + run["basisModels"]
                         if model["mode"] == mode for item in model["operations"]
                         if item["operation"] == operation]
                modes.append({"mode": mode, "evaluationFinal": {
                    metric: distribution([item["evaluationFinal"][metric] for item in items])
                    for metric in ("mse", "mae")}})
            selections.append({
                "operation": operation,
                "selectedBasisCounts": [sum(item["selectedBasis"] == kind for item in evidence) for kind in range(3)],
                "selectionMse": [distribution([item["selectionMse"][kind] for item in evidence]) for kind in range(3)],
                "runnerUpGap": distribution([item["runnerUpGap"] for item in evidence]),
                "models": modes,
            })
        report["selectionByOperation"] = selections
    if protocol == 5:
        report["featureExpansion"] = feature_expansion(checks, artifacts, results)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    arguments = parser.parse_args()
    artifacts = arguments.artifacts.expanduser().resolve()
    checks = verification_module()
    report = analyze(checks, artifacts, checks.load_json(arguments.config))
    output = artifacts / "diagnostics.json"
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(f"ANALYSIS {report['runCount']} runs; output={output}", flush=True)
    for summary in report["summaries"]:
        fit = summary.get("fit", {})
        print(summary["mode"], "successRate=", summary["final"]["successRate"]["mean"],
              "trainingMseAtLearn=", fit.get("trainingAtLearn", {}).get("mse", {}).get("mean"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
