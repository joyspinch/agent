"""Verify heldout actual-length planning against v3 with an existing agent executable."""

import argparse
from dataclasses import dataclass, replace
import importlib.util
from itertools import cycle, islice
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import traceback


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__" and (not sys.flags.isolated or not sys.dont_write_bytecode):
    sys.exit("Run this benchmark with Python -I -B")

HELPER_PATH = Path(__file__).resolve().with_name("benchmark_list_prefix.py")
bench = load_module("list_prefix_benchmark_helpers", HELPER_PATH)
METHODS = ("v3", "v4")
TIMING_ORDERS = (METHODS, METHODS[::-1])
PAIR_COUNT = 12
RATIO = "v4/v3"


@dataclass(frozen=True)
class Case:
    name: str
    requirement: dict
    values: list
    snapshot_bits: int
    expected_bits: tuple

    @property
    def rounds(self):
        return next(rounds for upper, rounds in bench.ROUND_BUDGET if len(self.values) <= upper)


def fixtures():
    two = bench.requirement(384, 512, minimum=2, maximum=2)
    four = bench.requirement(768, 1024, minimum=2, maximum=9, filter_code=3, output=1)
    eight = bench.requirement(1536, 2048, minimum=3, maximum=130)
    two_values = list(islice(cycle((-1024, 1023, -1024, 0, 1023, -17, 5, 0, -17, 1022, 5, -1023, 7)), 137))
    four_values = list(islice(cycle((-1019, 6, -1019, -1019, -1024, -1019, 1023, -1020)), 193))
    eight_values = list(islice(cycle((-5, -5, 0, 1023, -5, 77, -1024, 0, 77)), 269))
    minimum = bench.requirement(1536, 2048, minimum=77, maximum=78, output=1)
    return (
        Case("short-2-bit", two, two_values[:5], 2, (2, 0)),
        Case("long-2-bit", two, two_values, 2, (2, 2)),
        Case("short-4-bit", four, four_values[:17], 4, (4, 0)),
        Case("long-4-bit", four, four_values, 4, (4, 4)),
        Case("short-8-bit", eight, eight_values[:23], 8, (8, 0)),
        Case("long-8-bit", eight, eight_values, 8, (8, 8)),
        Case("threshold-2-bit-below", two, two_values[:33], 2, (2, 0)),
        Case("threshold-2-bit-above", two, two_values[:34], 2, (2, 2)),
        Case("threshold-4-bit-below", four, four_values[:46], 4, (4, 0)),
        Case("threshold-4-bit-above", four, four_values[:47], 4, (4, 4)),
        # The immediate 8-bit boundary (65/66) was used for calibration.
        Case("threshold-8-bit-below", eight, eight_values[:64], 8, (8, 0)),
        Case("threshold-8-bit-above", eight, eight_values[:67], 8, (8, 8)),
        Case("low-budget", {**four, "workspaceBytes": 1023}, four_values[:97], 4, (0, 0)),
        Case("minimum-unreachable", minimum, [-1024] * 76, 8, (8, 0)),
        Case("minimum-reached", minimum, [-1024] * 77, 8, (8, 8)),
        Case("declared-cap-over-width", bench.requirement(1536, 2048, minimum=3, maximum=255),
             eight_values[:95], 8, (0, 0)),
    )


def saturation(spec):
    interval = spec["frequency"]
    if interval["maximum"] < spec["maxItems"]:
        return interval["maximum"] + 1
    return interval["minimum"]


def selected_bits(spec, bits, n):
    payload = bench.BYTES_PER_BIT * bits
    if (spec["workspaceBytes"] >= payload and saturation(spec) < (1 << bits)
            and spec["frequency"]["minimum"] <= n and n * (n - 1) // 2 > payload + n):
        return bits
    return 0


def publish_snapshots(exe, scratch):
    seeds = {
        2: bench.requirement(96, 512, minimum=2, maximum=2),
        4: bench.requirement(144, 1024, minimum=2, maximum=9),
        8: bench.requirement(192, 2048, minimum=3, maximum=130),
    }
    snapshots = {}
    for bits, seed in seeds.items():
        seed_path = scratch / f"width-{bits}.seed.json"
        bench.write_json(seed_path, seed)
        seed_digest = bench.sha256(seed_path)
        bench.require_equal(saturation(seed).bit_length(), bits, f"{bits}-bit seed width")
        bench.require_equal(selected_bits(seed, bits, seed["maxItems"]), bits, f"{bits}-bit seed feasibility")
        for version, schema, flags in ((3, 2, ()), (4, 3, ("--actual-length",))):
            name = f"v{version}-{bits}"
            path = scratch / f"{name}.snapshot.json"
            bench.run_native(exe, scratch, f"publish-{name}", "list-method-induce", seed_path, path, *flags)
            manifest = {"schemaVersion": schema, "architecture": bench.ARCHITECTURE,
                        "version": version, "counterBits": bits}
            bench.require_equal(bench.read_json(path), manifest, name)
            bench.require_equal(bench.sha256(seed_path), seed_digest, f"{name} seed changed")
            snapshots[name] = {"sha256": bench.sha256(path), "snapshot": manifest, "seed": seed,
                               "seedSha256": seed_digest}
    return snapshots


def benchmark_case(exe, scratch, case, snapshots):
    request = {"requirement": case.requirement, "values": case.values}
    request_path = scratch / f"{case.name}.request.json"
    bench.write_json(request_path, request)
    request_digest = bench.sha256(request_path)
    declared = case.requirement["maxItems"]
    actual = len(case.values)
    widths = tuple(selected_bits(case.requirement, case.snapshot_bits, n) for n in (declared, actual))
    bench.require_equal(widths, case.expected_bits, f"{case.name} frozen counter widths")
    oracle = bench.position_oracle(case)
    rounds = case.rounds
    names = {method: f"{method}-{case.snapshot_bits}" for method in METHODS}
    expected = {
        method: bench.expected_report(case, snapshots[names[method]]["snapshot"]["version"], bits, rounds, oracle)
        for method, bits in zip(METHODS, widths)
    }
    samples = []
    for index, order in enumerate(islice(cycle(TIMING_ORDERS), PAIR_COUNT), start=1):
        elapsed = {}
        for method in order:
            label = f"{case.name}-timing-{index:02d}-{method}"
            elapsed[method], _ = bench.benchmark_call(exe, scratch, case.name, names[method], label, expected[method])
        ratio = elapsed["v4"] / elapsed["v3"] if elapsed["v3"] and elapsed["v4"] else None
        samples.append({"order": order, "elapsedMs": elapsed, "pairedRatios": {RATIO: ratio}})
    bench.require_equal(bench.sha256(request_path), request_digest, f"{case.name} request changed")
    return {
        "id": case.name, "request": {"sha256": request_digest, **request},
        "actualItems": actual, "rounds": rounds, "warmup": min(bench.WARMUP_LIMIT, rounds),
        "methods": {
            method: {
                "snapshot": names[method],
                **{field: expected[method][field]
                   for field in ("methodVersion", "counter", "counterBits", "countChecksum", "execution")},
                "elapsedMs": bench.summary(sample["elapsedMs"][method] for sample in samples),
            }
            for method in METHODS
        },
        "samples": samples,
        "pairedRatios": {RATIO: bench.summary(sample["pairedRatios"][RATIO] for sample in samples)},
        "counterChanged": widths[0] != widths[1],
        "workspaceBytesSaved": expected["v3"]["execution"]["workspaceBytes"]
        - expected["v4"]["execution"]["workspaceBytes"],
    }


def verify_solve_exports(exe, scratch, checkpoint, cases):
    """Check the solve plan and source templates separately from the timed runs."""
    tests = load_module("list_prefix_induction_checks", bench.PROJECT / "tests" / "test_list_prefix_induction.py")
    digest = bench.sha256(checkpoint)
    checkpoint_version = bench.read_json(checkpoint)["version"]
    checks = []
    for case in cases:
        if case.name not in ("short-2-bit", "threshold-8-bit-above"):
            continue
        oracle = bench.position_oracle(case)
        for target, language in ((0, "python"), (1, "zan")):
            spec = {**case.requirement, "target": target}
            request = scratch / f"{case.name}-solve-{language}.request.json"
            bench.write_json(request, {"requirement": spec, "values": case.values})
            for method, version, bits in zip(METHODS, (3, 4), case.expected_bits):
                label = f"{case.name}-solve-{language}-{method}"
                output = scratch / f"{label}.json"
                snapshot = scratch / f"{method}-{case.snapshot_bits}.snapshot.json"
                bench.run_native(exe, scratch, label, "list-solve", checkpoint, request, output, snapshot)
                response = bench.read_json(output)
                source = response.pop("source")
                plan = tests.expected_plan(spec, bits or None)
                execution = bench.expected_report(case, version, bits, 1, oracle)["execution"]
                bench.require_equal(response, {"status": 0, "detail": "", "version": checkpoint_version,
                                              "methodVersion": version, "plan": plan, "execution": execution}, label)
                check = {"case": case.name, "method": method, "target": language, "plan": plan}
                if target == 0:
                    tree = tests.python_ast(source, plan)
                    namespace = {}
                    exec(compile(tree, "<verified-list-prefix-export>", "exec"), namespace)
                    # The export must still handle valid input longer than the planning input.
                    longer = [-1024] * (max(len(case.values), spec["frequency"]["maximum"]) + 2)
                    for values in ([], case.values, longer):
                        selection, _, _ = bench.position_oracle(replace(case, values=values))
                        result = selection["count"] if spec["output"] else selection["items"]
                        bench.require_equal(namespace["solve"](values), result, f"{label} export length {len(values)}")
                    check["verifiedInputLengths"] = [0, len(case.values), len(longer)]
                else:
                    tests.zan_source(source, plan)
                checks.append(check)
    bench.require_equal(bench.sha256(checkpoint), digest, "solve checkpoint changed")
    return {"checkpoint": {"path": str(checkpoint), "sha256": digest}, "checks": checks}


def benchmark(exe, scratch, run, checkpoint):
    provenance = {"path": str(exe), "sha256": bench.sha256(exe)}
    cases = fixtures()
    snapshots = publish_snapshots(exe, scratch)
    reports = [benchmark_case(exe, scratch, case, snapshots) for case in cases]
    solve_exports = verify_solve_exports(exe, scratch, checkpoint, cases) if checkpoint is not None else None
    for name, snapshot in snapshots.items():
        bench.require_equal(bench.sha256(scratch / f"{name}.snapshot.json"), snapshot["sha256"],
                            f"{name} snapshot changed")
    bench.require_equal(bench.sha256(exe), provenance["sha256"], "agent executable changed during the benchmark")
    changed = [report["id"] for report in reports if report["counterChanged"]]
    medians = [report["pairedRatios"][RATIO]["median"] for report in reports]
    return {
        "schemaVersion": 1, "run": run, "executable": provenance, "methods": snapshots,
        "protocol": {
            "platform": platform.platform(), "python": platform.python_version(),
            "cpu": {"model": bench.cpu_model(), "architecture": platform.machine(), "logicalCount": os.cpu_count()},
            "timing": "native Stopwatch elapsedMs per ListProgram.Run batch excluding warmup and process startup",
            "processes": "sequential, one native subprocess per method per sample",
            "timingOrders": TIMING_ORDERS, "orderRepetitions": PAIR_COUNT // len(TIMING_ORDERS),
            "pairCountPerCase": PAIR_COUNT,
            "roundsByActualLength": [{"maxLength": upper, "rounds": rounds} for upper, rounds in bench.ROUND_BUDGET],
            "warmupMax": bench.WARMUP_LIMIT, "perCallTimeoutSeconds": bench.TIMEOUT_SECONDS,
            "pairedRatios": "v4 elapsedMs / v3 elapsedMs within one pair; either zero duration yields null",
            "nativeWorkspaceBytes": "execution.workspaceBytes is the counter payload reported by the native CLI",
            "correctness": "Every report must match the positional oracle and each case's frozen counter widths",
            "improvement": "Descriptive only. A case improves when its median measured paired v4/v3 ratio is below 1",
            "promotion": "none",
        },
        "cases": reports, "solveExports": solve_exports,
        "conclusion": {
            "heldoutVerification": "passed", "counterChangedCases": changed,
            "counterUnchangedCount": len(reports) - len(changed),
            "casesWithMeasuredRatios": sum(value is not None for value in medians),
            "casesImproved": sum(value is not None and value < 1 for value in medians),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path, help="existing agent executable with v4 support")
    parser.add_argument("--run", required=True, help="new evidence slug under build/evidence/runs")
    parser.add_argument("--checkpoint", type=Path, help="also verify list-solve and Python/Zan exports using this checkpoint")
    args = parser.parse_args()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run) is None:
        parser.error("--run must start with a letter or digit and contain at most 64 letters, digits, hyphens or underscores")
    exe = args.exe.resolve()
    checkpoint = args.checkpoint.resolve() if args.checkpoint is not None else None
    for path in (exe, checkpoint):
        if path is not None and not path.is_file():
            parser.error(f"required file does not exist: {path}")
    output = bench.PROJECT / "build" / "evidence" / "runs" / args.run / "results.json"
    if output.exists() or output.is_symlink():
        parser.error(f"run results already exist: {output}")
    scratch = bench.PROJECT / "_scratch" / f"list-prefix-actual-benchmark-{args.run}"
    try:
        scratch.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))
    pending = scratch / output.name
    try:
        bench.write_json(pending, benchmark(exe, scratch, args.run, checkpoint))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.hardlink_to(pending)
    except (Exception, KeyboardInterrupt):
        (scratch / "failure.log").write_text(traceback.format_exc(), encoding="utf-8")
        evidence = bench.PROJECT / "build" / "runs" / args.run / "list-prefix-actual-benchmark-failure"
        try:
            evidence.parent.mkdir(parents=True, exist_ok=True)
            if not evidence.exists():
                scratch = scratch.rename(evidence)
        except OSError:
            pass
        print(f"Benchmark failed. Retained inputs, reports and logs in {scratch}", file=sys.stderr)
        return 1
    shutil.rmtree(scratch)
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
