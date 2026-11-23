"""Compare v4 and v5 list-prefix methods with an existing agent executable."""

import argparse
from collections import defaultdict
import importlib.util
from itertools import cycle, islice
import os
from pathlib import Path
import platform
import re
import sys
import traceback


if __name__ == "__main__" and (not sys.flags.isolated or not sys.dont_write_bytecode):
    sys.exit("Run this benchmark with Python -I -B")

actual_path = Path(__file__).resolve().with_name("benchmark_list_prefix_actual.py")
actual_spec = importlib.util.spec_from_file_location("list_prefix_actual_benchmark", actual_path)
actual = importlib.util.module_from_spec(actual_spec)
sys.modules[actual_spec.name] = actual
actual_spec.loader.exec_module(actual)
bench = actual.bench

METHOD_SNAPSHOTS = {
    "v4": (3, 4, "--actual-length"),
    "v5": (4, 5, "--reuse-adjacent"),
}
METHODS = tuple(METHOD_SNAPSHOTS)
TIMING_ORDERS = (METHODS, METHODS[::-1])
PAIR_COUNT = 12
RATIO = "v5/v4"


def fixtures():
    case = actual.Case
    requirement = bench.requirement
    low_budget = requirement(896, 2047, minimum=37, maximum=137)
    scan = (0, 0)
    runs = [-1024] * 79 + [1023] * 31 + [-1024] * 83 + [0] * 23 + [1023] * 24 + [-1024] * 49
    filtered = (8, 8, -1024, -1024, 0, 0, -1024, -1019, -1019, 1023, -1019, -1024, -1024)
    packed = (-1019, -1019, -1018, -1018, 1023, -1019, -1024, 0)
    return (
        case("low-budget-repeat", low_budget, [-1024] * 289, 8, scan),
        case("narrow-snapshot-repeat", requirement(896, 2048, minimum=7, maximum=87),
             [1023] * 301, 4, scan),
        case("low-budget-interleaved", low_budget, list(islice(cycle((-1024, 1023)), 289)), 8, scan),
        case("low-budget-distinct", low_budget, list(range(-1024, -735)), 8, scan),
        case("low-budget-segmented", low_budget, runs, 8, scan),
        case("minimum-unreachable", requirement(576, 2048, minimum=92, maximum=117), [-7] * 91, 8, scan),
        case("unit-cap", requirement(300, 1023, minimum=1, maximum=300),
             [-3, -3, 1023, 0, 0, -3] * 9 + [7, 7, 7], 4, scan),
        case("filtered-count", requirement(640, 2047, minimum=5, maximum=23, filter_code=3, output=1),
             list(islice(cycle(filtered), 211)), 8, scan),
        case("packed-table", requirement(320, 1024, minimum=2, maximum=9, filter_code=3),
             list(islice(cycle(packed), 121)), 4, (4, 4)),
        case("byte-table", requirement(576, 2048, minimum=11, maximum=111),
             [-1024] * 94 + [1023] * 19 + [-1024] * 60, 8, (8, 8)),
        case("short-repeat", requirement(384, 512, minimum=2, maximum=2), [6] * 32, 2, scan),
    )


def adjacent_scan_oracle(case, baseline):
    """Use original occurrence positions to measure visits saved by adjacency."""
    spec = case.requirement
    if len(case.values) < spec["frequency"]["minimum"]:
        return {"items": [], "count": 0}, 0, 0
    selection, admitted, _ = baseline
    cap = actual.saturation(spec)
    if cap == 1:
        return selection, admitted, 0

    positions = defaultdict(list)
    for index, value in enumerate(case.values):
        if spec["filter"] == 0 or (spec["filter"] == 3 and value < 0):
            positions[value].append(index)
    work = 0
    for indices in positions.values():
        for rank, index in enumerate(indices, start=1):
            if rank > 1 and index - indices[rank - 2] == 1:
                work += 1
            else:
                # A saturated scan ends at the cap-th occurrence, including this index.
                work += index - indices[rank - cap] if rank >= cap else index
    return selection, admitted, work


def expected_reports(case):
    if case.requirement["filter"] not in (0, 3):
        raise ValueError(f"{case.name}: positional oracle requires all values or negative values")
    bits = actual.selected_bits(case.requirement, case.snapshot_bits, len(case.values))
    bench.require_equal((bits, bits), case.expected_bits, f"{case.name} frozen v4/v5 counter widths")
    baseline = bench.position_oracle(case)
    oracles = {"v4": baseline, "v5": baseline if bits else adjacent_scan_oracle(case, baseline)}
    return {method: bench.expected_report(case, version, bits, case.rounds, oracles[method])
            for method, (_, version, _) in METHOD_SNAPSHOTS.items()}


def publish_snapshots(exe, raw):
    seeds = {
        2: bench.requirement(96, 512, minimum=2, maximum=2),
        4: bench.requirement(144, 1024, minimum=2, maximum=9),
        8: bench.requirement(192, 2048, minimum=3, maximum=130),
    }
    snapshots = {}
    for bits, seed in seeds.items():
        bench.require_equal(actual.saturation(seed).bit_length(), bits, f"{bits}-bit seed width")
        bench.require_equal(actual.selected_bits(seed, bits, seed["maxItems"]), bits, f"{bits}-bit seed feasibility")
        seed_path = raw / f"width-{bits}.seed.json"
        bench.write_json(seed_path, seed)
        seed_digest = bench.sha256(seed_path)
        for method, (schema, version, flag) in METHOD_SNAPSHOTS.items():
            name = f"{method}-{bits}"
            path = raw / f"{name}.snapshot.json"
            bench.run_native(exe, raw, f"publish-{name}", "list-method-induce", seed_path, path, flag)
            manifest = {"schemaVersion": schema, "architecture": bench.ARCHITECTURE,
                        "version": version, "counterBits": bits}
            bench.require_equal(bench.read_json(path), manifest, name)
            bench.require_equal(bench.sha256(seed_path), seed_digest, f"{name} seed changed")
            snapshots[name] = {"sha256": bench.sha256(path), "snapshot": manifest, "seed": seed,
                               "seedSha256": seed_digest}
    return snapshots


def benchmark_case(exe, raw, case):
    request = {"requirement": case.requirement, "values": case.values}
    request_path = raw / f"{case.name}.request.json"
    bench.write_json(request_path, request)
    request_digest = bench.sha256(request_path)
    expected = expected_reports(case)
    names = {method: f"{method}-{case.snapshot_bits}" for method in METHODS}
    samples = []
    for index, order in enumerate(islice(cycle(TIMING_ORDERS), PAIR_COUNT), start=1):
        elapsed = {}
        for method in order:
            label = f"{case.name}-timing-{index:02d}-{method}"
            elapsed[method], _ = bench.benchmark_call(exe, raw, case.name, names[method], label, expected[method])
        ratio = elapsed["v5"] / elapsed["v4"] if elapsed["v4"] and elapsed["v5"] else None
        samples.append({"order": order, "elapsedMs": elapsed, "pairedRatios": {RATIO: ratio}})
    bench.require_equal(bench.sha256(request_path), request_digest, f"{case.name} request changed")
    return {
        "id": case.name, "request": {"sha256": request_digest, **request},
        "actualItems": len(case.values), "rounds": case.rounds, "warmup": min(bench.WARMUP_LIMIT, case.rounds),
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
        "workSavedPerExecution": expected["v4"]["execution"]["work"] - expected["v5"]["execution"]["work"],
    }


def benchmark(exe, raw, run):
    provenance = {"path": str(exe), "sha256": bench.sha256(exe)}
    snapshots = publish_snapshots(exe, raw)
    reports = [benchmark_case(exe, raw, case) for case in fixtures()]
    for name, snapshot in snapshots.items():
        bench.require_equal(bench.sha256(raw / f"{name}.snapshot.json"), snapshot["sha256"], f"{name} snapshot changed")
    bench.require_equal(bench.sha256(exe), provenance["sha256"], "agent executable changed during the benchmark")
    return {
        "schemaVersion": 1, "run": run, "executable": provenance, "methods": snapshots,
        "rawDirectory": raw.relative_to(bench.PROJECT).as_posix(),
        "protocol": {
            "platform": platform.platform(), "python": platform.python_version(),
            "cpu": {"model": bench.cpu_model(), "architecture": platform.machine(), "logicalCount": os.cpu_count()},
            "timing": "native Stopwatch elapsedMs per ListProgram.Run batch excluding warmup and process startup",
            "processes": "sequential on one host and executable, one subprocess per method per pair",
            "timingOrders": TIMING_ORDERS, "orderRepetitions": PAIR_COUNT // len(TIMING_ORDERS),
            "pairCountPerCase": PAIR_COUNT,
            "roundsByActualLength": [{"maxLength": upper, "rounds": rounds} for upper, rounds in bench.ROUND_BUDGET],
            "warmupMax": bench.WARMUP_LIMIT, "perCallTimeoutSeconds": bench.TIMEOUT_SECONDS,
            "pairedRatios": "v5 elapsedMs / v4 elapsedMs within one pair, with null for either zero duration",
            "nativeWorkspaceBytes": "execution.workspaceBytes measures the native counter payload",
            "correctness": "Every report must match the positional oracle and the shared frozen v4/v5 counter layout",
            "timingScope": "Descriptive comparisons for these independent fixtures on this host",
        },
        "cases": reports,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path, help="existing agent executable with v4 and v5 support")
    parser.add_argument("--run", required=True, help="unused run slug under build/runs and build/evidence/runs")
    args = parser.parse_args()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run) is None:
        parser.error("--run must start with a letter or digit and contain at most 64 letters, digits, hyphens or underscores")
    exe = args.exe.resolve()
    if not exe.is_file():
        parser.error(f"executable does not exist: {exe}")
    raw = bench.PROJECT / "build" / "runs" / args.run
    evidence = bench.PROJECT / "build" / "evidence" / "runs" / args.run
    if evidence.exists() or evidence.is_symlink():
        parser.error(f"run evidence already exists: {evidence}")
    try:
        raw.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))

    output = evidence / "results.json"
    pending = raw / "summary.pending.json"
    try:
        bench.write_json(pending, benchmark(exe, raw, args.run))
        evidence.mkdir(parents=True, exist_ok=False)
        # Publish without replacing evidence and leave the raw run available for archiving.
        output.hardlink_to(pending)
        pending.unlink()
    except (Exception, KeyboardInterrupt):
        (raw / "failure.log").write_text(traceback.format_exc(), encoding="utf-8")
        print(f"Benchmark failed. Retained inputs, reports and logs in {raw}", file=sys.stderr)
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
