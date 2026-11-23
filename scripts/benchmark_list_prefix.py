"""Benchmark published list-prefix methods with an existing agent executable."""

import argparse
from collections import defaultdict
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
from itertools import combinations, cycle, islice, permutations
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
import sys
import time
import traceback


PROJECT = Path(__file__).resolve().parents[1]
METHODS = ("scan", "adaptive", "induced")
TIMING_ORDERS = tuple(permutations(METHODS))
MEMORY_ORDERS = tuple(METHODS[i:] + METHODS[:i] for i in range(len(METHODS)))
ROUND_BUDGET = ((16, 1024), (128, 512), (2048, 32))
TIMEOUT_SECONDS = 15
MEMORY_TIMEOUT_SECONDS = 8
MEMORY_ROUNDS = 1024
MEMORY_CASE = "cyclic-66-budget-2048"
WARMUP_LIMIT = 16
BYTES_PER_BIT = 256
ARCHITECTURE = "bounded-list-prefix-method-v1"


@dataclass(frozen=True)
class Case:
    name: str
    requirement: dict
    values: list
    expected_bits: tuple
    induced_snapshot: str = "induced-3"

    @property
    def rounds(self):
        return next(rounds for upper, rounds in ROUND_BUDGET if len(self.values) <= upper)


def requirement(max_items, budget, minimum=2, maximum=6, *, filter_code=0, output=0):
    return {
        "filter": filter_code, "output": output, "target": 0,
        "maxItems": max_items, "workspaceBytes": budget,
        "frequency": {"scope": "prefix", "minimum": minimum, "maximum": maximum},
    }


def fixtures():
    distinct = list(range(-1024, -983))
    pattern = (-1024, 1023, -1023, 7, 0, 7, 1022, -4, -1024, 1021, -1022)
    cyclic = list(islice(cycle(pattern), 66))
    standard = requirement(66, 2048)
    mixed = [value for index in range(512) for value in (pattern[index % len(pattern)], index)]
    # Slot 5 starts at bit 7 in the 11-bit layout. Its neighbors update independently.
    wide = ([-1019] * 32 + [-1020, -1018, 0, 1023]) * 32 + [-1019] * 3
    return (
        Case("distinct-40", requirement(40, 768, minimum=1), distinct[:40], (0, 0, 0)),
        Case("distinct-41", requirement(41, 768, minimum=1), distinct, (0, 0, 3)),
        Case("cyclic-65", requirement(65, 2048), cyclic[:65], (0, 0, 3)),
        Case(MEMORY_CASE, standard, cyclic, (0, 8, 3)),
        Case("distinct-66", standard, list(range(-1024, -958)), (0, 8, 3)),
        Case("repeated-66", standard, [-1024] * 66, (0, 8, 3)),
        Case("cyclic-66-budget-768", requirement(66, 768), cyclic, (0, 0, 3)),
        Case("short-declared-2048", requirement(2048, 2048), cyclic[:10], (0, 8, 3)),
        Case("mixed-1024", requirement(1024, 2048), mixed, (0, 8, 3)),
        Case("wide-11-bit", requirement(len(wide), 2816, 1023, 1024, filter_code=3, output=1),
             wide, (0, 0, 11), "induced-11"),
    )


def position_oracle(case):
    """Select exact ranks by original position and derive scan visits from match distances."""
    spec = case.requirement
    minimum = spec["frequency"]["minimum"]
    maximum = spec["frequency"]["maximum"]
    saturation = maximum + 1 if maximum < spec["maxItems"] else minimum
    positions = defaultdict(list)
    for index, value in enumerate(case.values):
        if spec["filter"] == 0 or (spec["filter"] == 3 and value < 0):
            positions[value].append(index)
    selected = sorted((index, value) for value, indices in positions.items()
                      for index in indices[minimum - 1:maximum])
    admitted = sum(map(len, positions.values()))
    scan_work = 0
    for indices in positions.values():
        for rank, index in enumerate(indices, start=1):
            scan_work += index - indices[rank - saturation] if rank >= saturation else index
    return {
        "items": [] if spec["output"] else [value for _, value in selected],
        "count": len(selected),
    }, admitted, scan_work


def write_json(path, value):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write("\n")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require_equal(actual, expected, label):
    # Compare JSON types as well as values. Python considers True and 1 equal.
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError(f"{label}: expected {expected!r}, got {actual!r}")


class WindowsPeakWorkingSet:
    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.open_process = kernel.OpenProcess
        self.open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.open_process.restype = wintypes.HANDLE
        self.close_handle = kernel.CloseHandle
        self.close_handle.argtypes = (wintypes.HANDLE,)
        self.close_handle.restype = wintypes.BOOL
        self.query = kernel.K32GetProcessMemoryInfo
        self.query.argtypes = (wintypes.HANDLE, ctypes.POINTER(self.Counters), wintypes.DWORD)
        self.query.restype = wintypes.BOOL

    def sample(self, process, deadline):
        peak = None
        readings = 0
        reason = "Process exited before a live reading"
        # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
        handle = self.open_process(0x0400 | 0x0010, False, process.pid)
        if handle:
            try:
                counters = self.Counters()
                counters.cb = ctypes.sizeof(counters)
                while time.monotonic() < deadline and process.poll() is None:
                    if not self.query(handle, ctypes.byref(counters), counters.cb):
                        reason = f"K32GetProcessMemoryInfo failed (WinError {ctypes.get_last_error()})"
                        break
                    if process.poll() is not None:
                        break
                    peak = max(peak or 0, counters.PeakWorkingSetSize)
                    readings += 1
                    time.sleep(0.001)
            finally:
                self.close_handle(handle)
        else:
            reason = f"OpenProcess failed (WinError {ctypes.get_last_error()})"
        return {"peakWorkingSetBytes": peak, "liveReadings": readings,
                "unavailableReason": reason if peak is None else None}


def run_native(exe, scratch, label, *args, sampler=None):
    log_path = scratch / f"{label}.log"
    timeout = TIMEOUT_SECONDS if sampler is None else MEMORY_TIMEOUT_SECONDS
    command = [str(exe), *map(str, args)]
    with log_path.open("wb") as log:
        with subprocess.Popen(command, cwd=scratch, stdout=log, stderr=subprocess.STDOUT) as child:
            deadline = time.monotonic() + timeout
            try:
                memory = sampler.sample(child, deadline) if sampler is not None else None
                status = child.wait(timeout=max(0, deadline - time.monotonic()))
            except BaseException:
                if child.poll() is None:
                    child.kill()
                raise
    if status:
        raise RuntimeError(f"{label}: agent exited with code {status} (see {log_path.name})")
    diagnostics = log_path.read_bytes().strip()
    if not diagnostics or b"memory leak detected" in diagnostics.lower():
        raise RuntimeError(f"{label}: missing diagnostics or a reported memory leak (see {log_path.name})")
    return memory


def publish_snapshots(exe, scratch, cases):
    narrow = next(case for case in cases if case.name == "distinct-41")
    wide = next(case for case in cases if case.induced_snapshot == "induced-11")
    snapshots = {}
    for name, version, bits, seed in (
        ("scan", 1, 0, None), ("adaptive", 2, 0, None),
        ("induced-3", 3, 3, narrow.requirement), ("induced-11", 3, 11, wide.requirement),
    ):
        path = scratch / f"{name}.snapshot.json"
        manifest = {"schemaVersion": 2 if bits else 1, "architecture": ARCHITECTURE, "version": version}
        if bits:
            seed_path = scratch / f"{name}.seed.json"
            write_json(seed_path, seed)
            run_native(exe, scratch, f"publish-{name}", "list-method-induce", seed_path, path)
            manifest["counterBits"] = bits
        else:
            run_native(exe, scratch, f"publish-{name}", "list-method-publish", name, path)
        require_equal(read_json(path), manifest, name)
        snapshots[name] = {"sha256": sha256(path), "snapshot": manifest, "seed": seed}
    return snapshots


def expected_report(case, method_version, bits, rounds, oracle):
    selection, admitted, scan_work = oracle
    payload = bits * BYTES_PER_BIT
    counter = "byte-table" if bits == 8 else "packed-table" if bits else "scan"
    return {
        "schemaVersion": 1, "methodVersion": method_version, "counter": counter, "counterBits": bits,
        "warmup": min(WARMUP_LIMIT, rounds), "rounds": rounds, "countChecksum": selection["count"] * rounds,
        "execution": {**selection, "workspaceBytes": payload, "work": payload + admitted if bits else scan_work},
    }


def benchmark_call(exe, scratch, case_name, snapshot, label, expected, sampler=None):
    output = scratch / f"{label}.json"
    memory = run_native(exe, scratch, label, "list-prefix-benchmark", scratch / f"{case_name}.request.json",
                        scratch / f"{snapshot}.snapshot.json", expected["rounds"], output, sampler=sampler)
    report = read_json(output)
    elapsed = report.pop("elapsedMs")
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError(f"{label}: invalid elapsedMs {elapsed!r}")
    require_equal(report, expected, label)
    return elapsed, memory


def summary(samples):
    measured = [sample for sample in samples if sample is not None]
    return {
        "sampleCount": len(measured),
        "median": median(measured) if measured else None,
        "min": min(measured) if measured else None,
        "max": max(measured) if measured else None,
    }


def benchmark_case(exe, scratch, case, snapshots):
    request = {"requirement": case.requirement, "values": case.values}
    request_path = scratch / f"{case.name}.request.json"
    write_json(request_path, request)
    oracle = position_oracle(case)
    snapshot_names = dict(zip(METHODS, ("scan", "adaptive", case.induced_snapshot)))
    expected = {
        method: expected_report(case, snapshots[snapshot_names[method]]["snapshot"]["version"],
                                bits, case.rounds, oracle)
        for method, bits in zip(METHODS, case.expected_bits)
    }
    representatives = {}
    for method in METHODS:
        representatives.setdefault(expected[method]["counter"], method)
    pairs = tuple(combinations(representatives.values(), 2))
    samples = []
    for index, order in enumerate(TIMING_ORDERS + TIMING_ORDERS[::-1], start=1):
        elapsed = {}
        for method in order:
            label = f"{case.name}-timing-{index:02d}-{method}"
            elapsed[method], _ = benchmark_call(exe, scratch, case.name, snapshot_names[method], label, expected[method])
        ratios = {f"{a}/{b}": elapsed[a] / elapsed[b] if elapsed[a] and elapsed[b] else None
                  for a, b in pairs}
        samples.append({"order": order, "elapsedMs": elapsed, "pairedRatios": ratios})
    return {
        "id": case.name, "request": {"sha256": sha256(request_path), **request},
        "rounds": case.rounds, "warmup": min(WARMUP_LIMIT, case.rounds),
        "methods": {
            method: {
                "snapshot": snapshot_names[method],
                **{key: expected[method][key] for key in ("methodVersion", "counter", "counterBits", "countChecksum", "execution")},
                "elapsedMs": summary(sample["elapsedMs"][method] for sample in samples),
            }
            for method in METHODS
        },
        "samples": samples,
        "pairedRatios": {key: summary(sample["pairedRatios"][key] for sample in samples)
                         for key in (f"{a}/{b}" for a, b in pairs)},
    }


def observe_memory(exe, scratch, case, case_report):
    samples = []
    reason = None
    sampler = None
    if sys.platform != "win32":
        reason = "K32GetProcessMemoryInfo requires Windows"
    else:
        try:
            sampler = WindowsPeakWorkingSet()
        except (AttributeError, OSError) as error:
            reason = str(error)
    if sampler is not None:
        oracle = position_oracle(case)
        for index, order in enumerate(MEMORY_ORDERS, start=1):
            readings = {}
            for method in order:
                result = case_report["methods"][method]
                expected = expected_report(case, result["methodVersion"], result["counterBits"], MEMORY_ROUNDS, oracle)
                label = f"{case.name}-memory-{index:02d}-{method}"
                elapsed, reading = benchmark_call(exe, scratch, case.name, result["snapshot"], label, expected, sampler)
                readings[method] = {**reading, "elapsedMs": elapsed}
            samples.append({"order": order, "methods": readings})
        if not any(reading["liveReadings"] for sample in samples for reading in sample["methods"].values()):
            reason = "No live working-set readings were available"
    return {
        "case": case.name, "api": "K32GetProcessMemoryInfo", "field": "PeakWorkingSetSize",
        "scope": "observed whole-process working set from live reads; the final peak can be missed",
        "rounds": MEMORY_ROUNDS, "warmup": min(WARMUP_LIMIT, MEMORY_ROUNDS),
        "perCallTimeoutSeconds": MEMORY_TIMEOUT_SECONDS, "orders": MEMORY_ORDERS,
        "unavailableReason": reason, "samples": samples,
        "peakWorkingSetBytes": {
            method: summary(sample["methods"][method]["peakWorkingSetBytes"] for sample in samples)
            for method in METHODS
        },
    }


def cpu_model():
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    return platform.processor() or None


def benchmark(exe, scratch, run):
    provenance = {"path": str(exe), "sha256": sha256(exe)}
    cases = fixtures()
    snapshots = publish_snapshots(exe, scratch, cases)
    case_reports = [benchmark_case(exe, scratch, case, snapshots) for case in cases]
    memory_case, memory_report = next((case, report) for case, report in zip(cases, case_reports)
                                     if case.name == MEMORY_CASE)
    memory = observe_memory(exe, scratch, memory_case, memory_report)
    require_equal(sha256(exe), provenance["sha256"], "agent executable changed during the benchmark")
    return {
        "schemaVersion": 1, "run": run, "executable": provenance, "methods": snapshots,
        "protocol": {
            "platform": platform.platform(), "python": platform.python_version(),
            "cpu": {"model": cpu_model(), "architecture": platform.machine(), "logicalCount": os.cpu_count()},
            "timing": "native Stopwatch elapsedMs per ListProgram.Run batch excluding warmup and process startup",
            "processes": "sequential, one native subprocess per method per sample",
            "timingOrders": TIMING_ORDERS, "orderRepetitions": 2, "secondPass": "reverse order schedule",
            "roundsByActualLength": [{"maxLength": upper, "rounds": rounds} for upper, rounds in ROUND_BUDGET],
            "warmupMax": WARMUP_LIMIT, "perCallTimeoutSeconds": TIMEOUT_SECONDS,
            "pairedRatios": "elapsedMs numerator / denominator within one sample, first method per distinct counter; zero duration yields null",
            "promotion": "none",
        },
        "cases": case_reports, "processMemory": memory,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True, help="existing agent executable with list-prefix-benchmark")
    parser.add_argument("--run", required=True, help="new evidence slug under build/evidence/runs (letters, digits, - or _)")
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("run this benchmark with Python -I -B")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run) is None:
        parser.error("--run must start with a letter or digit and contain at most 64 letters, digits, hyphens or underscores")
    exe = args.exe.resolve()
    if not exe.is_file():
        parser.error(f"executable does not exist: {exe}")
    output = PROJECT / "build" / "evidence" / "runs" / args.run / "results.json"
    if output.exists() or output.is_symlink():
        parser.error(f"run results already exist: {output}")
    scratch = PROJECT / "_scratch" / f"list-prefix-benchmark-{args.run}"
    try:
        scratch.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))
    pending = scratch / output.name
    try:
        write_json(pending, benchmark(exe, scratch, args.run))
        output.parent.mkdir(parents=True, exist_ok=True)
        # Publish the complete report without replacing existing evidence.
        output.hardlink_to(pending)
    except (Exception, KeyboardInterrupt):
        (scratch / "failure.log").write_text(traceback.format_exc(), encoding="utf-8")
        evidence = PROJECT / "build" / "runs" / args.run / "list-prefix-benchmark-failure"
        try:
            evidence.parent.mkdir(parents=True, exist_ok=True)
            if not evidence.exists():
                scratch = scratch.rename(evidence)
        except OSError:
            pass  # Keep the original scratch directory if it cannot be moved.
        print(f"Benchmark failed. Retained inputs, reports and logs in {scratch}", file=sys.stderr)
        return 1
    shutil.rmtree(scratch)
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
