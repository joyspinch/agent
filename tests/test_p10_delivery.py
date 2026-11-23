"""Offline P10 delivery against both existing builds. Run with python -I -B."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
from threading import Barrier
import time
import unittest


_spec = importlib.util.spec_from_file_location("p10_record_fixtures", Path(__file__).with_name("test_record_program.py"))
record = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(record)
graph = record.graph
routing = graph.routing

ROOT = routing.ROOT
RUN = ROOT / "build/runs/p10-delivery"
EVIDENCE = ROOT / "build/evidence/runs/p10-delivery"
BUILDS = {"development": "agent-debug.exe", "release": "agent.exe"}
SIGNED_MODULES = routing.EVIDENCE / "runs/requirement-signed-publication/modules.json"
PATTERN = "eligible under $ for $ with $"
PHRASE = "eligible under minimum for work with open"
CONSUMER_FIELDS = ("queue", "work", "minimum", "open")
HASH_LIMIT, SCAN_LIMIT, WORKING_SET_LIMIT = 2, 1, 512 * 1024 * 1024
CATALOG_CAPACITY = 16


def write_json(path, document):
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def read_json(path):
    return json.loads(path.read_bytes())


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def identity(path):
    data = path.read_bytes()
    return {"path": str(path), "sha256": sha256(data), "bytes": len(data)}


def file_inventory(directory):
    return {path.relative_to(directory).as_posix(): path.stat().st_size
            for path in sorted(directory.rglob("*")) if path.is_file()}


def record_oracle(rows, include, *, consumer=False):
    partitions = {}
    for key, value, minimum, active in rows:
        if include(key, value, minimum, active):
            group, amount = (key + 1, value - minimum) if consumer else (key, value)
            partitions.setdefault(group, []).append(amount)
    return [[key, len(amounts), sum(amounts)] for key, amounts in partitions.items()]


def consumer_include(key, work, minimum, active):
    return work > 10 and work >= minimum and active


def consumer_oracle(rows):
    return record_oracle(rows, consumer_include, consumer=True)


def verified_request(fields, text, rows, acceptance, workloads, oracle, *, runtime, hashed, scanned):
    return record.request(fields, rows, schemaVersion=2, text=text,
                          acceptance=[{"rows": record.input_rows(fields, case), "groups": oracle(case)}
                                      for case in acceptance],
                          policy={"runtimeId": runtime, "maxHashEntries": hashed, "maxScanComparisons": scanned,
                                  "enforceRuntimeLimits": True,
                                  "workloads": [{"rows": record.input_rows(fields, case), "weight": weight}
                                                for case, weight in workloads]})


def consumer_goal(text, rows, acceptance, workloads):
    request = verified_request(CONSUMER_FIELDS, text, rows, acceptance, workloads, consumer_oracle,
                               runtime="p10-record-cpu", hashed=HASH_LIMIT, scanned=SCAN_LIMIT)
    return {"schemaVersion": 4, "goalLanguage": "intent-v2", "text": request["text"],
            "input": {field: request[field] for field in ("schema", "rows")},
            "acceptance": request["acceptance"], "policy": request["policy"]}


def consumer_work(rows, prefix):
    # Count comparisons by a key's first-seen rank among matching records.
    ranks = {}
    comparisons = 0
    for row in rows:
        if consumer_include(*row):
            key = row[0] + 1
            comparisons += max(0, ranks.get(key, len(ranks)) - prefix + (key in ranks))
            ranks.setdefault(key, len(ranks))
    return min(len(ranks), prefix), comparisons


class DeliveryCase(unittest.TestCase):
    write = graph.TaskGraphTests.write
    assert_exact = graph.TaskGraphTests.assert_exact

    def setUp(self):
        self.directory = self.root / self._testMethodName
        self.documents = self.directory / "documents"
        self.documents.mkdir(parents=True)
        self.commands = {}
        self.observations = {}
        self.started = time.perf_counter_ns()
        self.addCleanup(self.save_evidence)

    def save_evidence(self):
        elapsed = (time.perf_counter_ns() - self.started) // 1000
        files = file_inventory(self.directory)
        write_json(self.evidence / f"{self._testMethodName}.json", {
            "elapsedMicroseconds": elapsed, "expandedLogicalBytes": sum(files.values()), "files": files,
            "commands": self.commands, **self.observations,
        })

    def measure(self, label, function, *args, **kwargs):
        start = time.perf_counter_ns()
        checked = False
        try:
            result = function(*args, **kwargs)
            checked = True
            return result
        finally:
            self.commands[label] = {"startMicroseconds": (start - self.started) // 1000,
                                    "elapsedMicroseconds": (time.perf_counter_ns() - start) // 1000,
                                    "runnerChecksPassed": checked, "expectedCliRejection": kwargs.get("reject", False)}

    def run_native(self, label, *args, **kwargs):
        return self.measure(label, graph.TaskGraphTests.run_native, self, label, *args, **kwargs)


class RecordDeliveryTests(DeliveryCase):
    validate_source = record.RecordProgramTests.validate_source
    assert_export = record.RecordProgramTests.assert_export
    solve_goal = record.RecordProgramTests.solve_goal

    def export(self, label, result, cases, reject_rows):
        self.measure(f"{label}-python", self.assert_export, label, result["source"],
                     [(record.input_rows(CONSUMER_FIELDS, case), consumer_oracle(case)) for case in cases],
                     rejected=(record.input_rows(CONSUMER_FIELDS, reject_rows),))

    def check_measurement(self, result, cases, workloads):
        performance = result["performance"]
        self.assertEqual(performance["protocol"], "windows-record-working-set-v1")
        self.assertEqual(performance["hashPrefix"], HASH_LIMIT)
        self.assertEqual(performance["maxObservedWorkingSetBytes"], WORKING_SET_LIMIT)
        self.assertEqual(performance["roundsPerBatch"], 8)
        self.assertGreater(performance["measurementMicroseconds"], 0)
        profiles, candidates = performance["profiles"], performance["candidates"]
        self.assertEqual(len(profiles), len(workloads))
        prefixes = {"hash": 2048, "scan": 0, "hybrid": HASH_LIMIT}
        self.assertEqual(set(candidates), set(prefixes))
        eligible = {}
        for name, prefix in prefixes.items():
            totals, work, peaks = [], [], []
            for profile, (rows, weight) in zip(profiles, workloads, strict=True):
                sample = profile[name]
                batches = sample["batchesMicroseconds"]
                self.assertEqual(len(batches), 5)
                self.assertTrue(all(type(value) is int and value >= 0 for value in batches))
                self.assertGreater(sample["peakWorkingSetBytes"], 0)
                counts = consumer_work(rows, prefix)
                self.assertEqual((sample["hashEntries"], sample["scanComparisons"]), counts)
                totals.append(weight * statistics.median(batches))
                work.append(counts)
                peaks.append(sample["peakWorkingSetBytes"])
            candidate = candidates[name]
            peak_hash, peak_scan = map(max, zip(*work, strict=True))
            sample_hash, sample_scan = map(max, zip(*(consumer_work(case, prefix) for case in cases), strict=True))
            self.assertEqual((candidate["peakHashEntries"], candidate["peakScanComparisons"],
                              candidate["sampleHashEntries"], candidate["sampleScanComparisons"],
                              candidate["peakWorkingSetBytes"]), (peak_hash, peak_scan, sample_hash, sample_scan, max(peaks)))
            weighted = sum(totals) / (8 * sum(weight for _, weight in workloads))
            self.assertAlmostEqual(candidate["weightedMicroseconds"], weighted)
            if max(peak_hash, sample_hash) <= HASH_LIMIT and max(peak_scan, sample_scan) <= SCAN_LIMIT and max(peaks) <= WORKING_SET_LIMIT:
                eligible[name] = weighted
        self.assertEqual(list(eligible), ["hybrid"])
        self.assertEqual(result["strategy"], min(eligible, key=eligible.get))

    def test_record_delivery(self):
        library = self.directory / "catalog"
        library.mkdir()
        catalog = library / ".record-policy.json"
        pending = library / ".record-policy.pending"
        growth = self.observations["catalogGrowth"] = []
        dispatch = [(4, 8, 5, True), (4, 3, 0, True), (55, 0, 2, False), (5, 3, 4, True)]
        review = [(8, 8, 2, True), (31, 9, 4, True), (3, 2, 4, True), (8, 7, 1, False)]
        rows = [(8, 15, 2, True), (2, 16, 10, True), (5, 19, 18, True), (3, 20, 17, True),
                (8, 11, -3, True), (6, 10, 3, True), (1, 22, 2, False)]
        acceptance = ([(9, 13, 11, True), (9, 17, 20, True), (1, 12, 3, True)], [])
        workloads = ((rows, 3), ([(7, 13, 9, True), (7, 14, 2, True), (2, 19, 2, False)], 1),
                     ([(i % 2, 13 + i % 5, 16, i % 3 == 0) for i in range(31)], 2))
        held_out = [(5, 18, 18, True), (2, 16, 17, True), (7, 12, -2, True), (5, 11, 0, True),
                    (4, 27, 1, False), (9, 10, 3, True)]
        overflow = [(i, 11 + i, 0, True) for i in range(5)]
        text = (f"Given the records, select records where work > 10 and {PHRASE}. "
                "Group by queue + 1. Return count and sum work - minimum.")
        goal = consumer_goal(text, rows, acceptance, workloads)
        explicit = {**goal, "text": text.replace(PHRASE, "(work >= minimum and open)")}
        measured = {**goal, "policy": {**goal["policy"], "maxObservedWorkingSetBytes": WORKING_SET_LIMIT}}
        measured_explicit = {**measured, "text": explicit["text"]}
        too_little_memory = {**measured_explicit, "policy": {**measured["policy"], "maxObservedWorkingSetBytes": 1}}
        wrong_acceptance = {**explicit, "acceptance": [{**explicit["acceptance"][0], "groups": []}]}
        held_out_goal = {**goal, "input": {**goal["input"], "rows": record.input_rows(CONSUMER_FIELDS, held_out)}}
        admissions = [consumer_goal(explicit["text"], rows[:1], (rows[:1],), ((rows[:1], 1),))
                      for _ in range(CATALOG_CAPACITY - 1)]
        for index, request in enumerate(admissions):
            request["policy"]["runtimeId"] = f"p10-growth-{index:02}"

        witness_ids = ("dispatch", "review")
        first = verified_request(record.FIELDS, "Keep records where (actual >= target and active) or desk > 50. "
                                 "Group by desk. Return count and sum actual.", dispatch, (dispatch,), ((dispatch, 1),),
                                 lambda case: record_oracle(case, lambda key, value, minimum, active:
                                                            (value >= minimum and active) or key > 50),
                                 runtime="p10-course-cpu", hashed=0, scanned=20)
        second = verified_request(record.RENAMED, "Group by region. Return count and sum units. "
                                  "Select records where region < 30 and (units >= quota and ready).",
                                  review, (review,), ((review, 1),),
                                  lambda case: record_oracle(case, lambda key, value, minimum, active:
                                                             key < 30 and value >= minimum and active),
                                  runtime="p10-course-cpu", hashed=0, scanned=20)
        roles = (["target", "actual", "active"], ["quota", "units", "ready"])
        proposal = self.write("course-proposal", {"schemaVersion": 1, "pattern": PATTERN,
                              "witnesses": [dict(id=name, fields=fields) for name, fields in zip(witness_ids, roles, strict=True)]})

        def witnesses(label, requests):
            return self.write(label, {"schemaVersion": 1, "witnesses": [dict(id=name, request=request)
                              for name, request in zip(witness_ids, requests, strict=True)]})

        good = witnesses("course-witnesses", (first, second))
        bad = witnesses("invalid-witnesses", (first, {**second, "acceptance": [{"rows": second["rows"], "groups": []}]}))
        frozen = write_json(self.documents / "frozen-record.json", {
            "consumer": goal, "explicitMeasuredControl": measured_explicit, "measuredConsumer": measured,
            "workingSetRejection": too_little_memory, "wrongAcceptance": wrong_acceptance, "growth": admissions,
            "heldOutOnly": held_out, "runtimeBudgetOverflow": overflow, "courseProposalSha256": sha256(proposal.read_bytes()),
            "courseWitnessesSha256": sha256(good.read_bytes()), "invalidWitnessesSha256": sha256(bad.read_bytes()),
        })
        self.observations["frozen"] = identity(frozen)

        def observe(stage):
            data = catalog.read_bytes() if catalog.exists() else b""
            keys = [entry["key"] for entry in json.loads(data)["entries"]] if data else []
            growth.append({"stage": stage, "bytes": len(data), "count": len(keys), "keys": keys,
                           "sha256": sha256(data) if data else None})
            self.assertLessEqual(len(keys), CATALOG_CAPACITY)
            self.assertLessEqual(len(data), 512 * 1024)
            self.assertEqual(len(set(keys)), len(keys))
            return keys

        def solve(label, request=goal, **options):
            return self.solve_goal(label, request, library, **options)

        def publish(label, local=good, *, diagnostic=None):
            receipt = self.documents / f"{label}-receipt.json"
            stdout = self.run_native(label, "record-course-publish", proposal, local, library, output=receipt,
                                     inputs=(proposal, local), reject=diagnostic is not None)
            if diagnostic is not None:
                self.assertIn(diagnostic, stdout)
                return None
            return read_json(receipt)

        def reject_phrase(label):
            solve(label, reject=True, diagnostic="Unknown record field or literal: eligible")

        self.assertEqual(observe("empty"), [])
        reject_phrase("cold-phrase")
        invalid_request = self.write("wrong-expected-groups-request", wrong_acceptance)
        invalid_output = self.documents / "wrong-expected-groups-response.json"
        self.run_native("wrong-expected-groups", "task-solve", "-", invalid_request, output=invalid_output,
                        inputs=(invalid_request,), trailing=("--library", library))
        clarification = read_json(invalid_output)
        self.assertEqual(clarification["module"], "goal")
        rejection = clarification["result"]
        self.assertEqual((rejection["status"], rejection["source"]), (1, ""))
        self.assertEqual((rejection["clarification"]["kind"], rejection["clarification"]["clause"]), ("unmet", "acceptance"))
        self.assertEqual(rejection["clarification"]["sources"], [{"path": "/acceptance/0"}])
        control = solve("explicit-measured", measured_explicit)
        self.observations["explicitMeasurement"] = control["performance"]
        self.assert_exact(control["groups"], consumer_oracle(rows), "control sample groups")
        self.check_measurement(control, (rows, *acceptance), workloads)
        self.export("explicit-measured", control, (rows, *acceptance, *(case for case, _ in workloads), held_out), overflow)
        solve("one-byte-working-set", too_little_memory, reject=True, diagnostic="observed working-set and work limits")
        publish("wrong-course-witness", bad, diagnostic="Record course witness review: Record acceptance group count mismatch")
        self.assertFalse(catalog.exists() or pending.exists())

        barrier = Barrier(2, timeout=10)

        def writer(label):
            barrier.wait()
            return publish(label)

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(writer, ("course-concurrent-a", "course-concurrent-b")))
        self.assertEqual(sorted(item["addedEntries"] for item in receipts), [0, 2])
        witness_keys = observe("concurrent-course")
        for receipt in receipts:
            self.assertEqual((receipt["witnessIds"], receipt["pattern"], receipt["entryKeys"]),
                             (list(witness_ids), PATTERN, witness_keys))
        published = catalog.read_bytes()
        self.assertEqual(publish("course-replay")["addedEntries"], 0)
        self.assertEqual(catalog.read_bytes(), published)
        self.assertFalse(pending.exists())
        self.assertTrue(all(item["filterWitness"] and item["filterLesson"]["pattern"] == PATTERN
                            for item in read_json(catalog)["entries"]))

        learned_measured = solve("learned-measured", measured)
        self.observations["learnedMeasurement"] = learned_measured["performance"]
        self.check_measurement(learned_measured, (rows, *acceptance), workloads)
        self.assertEqual(catalog.read_bytes(), published)
        learned = solve("learned-consumer")
        self.assertEqual(learned["knowledge"]["reusedFilters"], [PATTERN])
        self.assertFalse(learned["knowledge"]["reused"])
        for reply in (learned_measured, learned):
            for field in ("method", "binding", "groups", "strategy", "source"):
                self.assert_exact(reply[field], control[field], field)
        contract = learned["contract"]
        self.assertEqual(contract["domain"], "records")
        self.assertEqual(contract["output"]["type"], "groups")
        self.assertEqual(contract["acceptance"], [{"path": "/acceptance/0"}, {"path": "/acceptance/1"}])
        for name in ("maxHashEntries", "maxScanComparisons", "enforceRuntimeLimits"):
            self.assertEqual(contract["limits"][name], {"value": goal["policy"][name], "sources": [{"path": f"/policy/{name}"}]})
        consumer_key = learned["knowledge"]["entry"]["key"]
        self.assertEqual(observe("learned-consumer"), [*witness_keys, consumer_key])
        consumer_catalog = catalog.read_bytes()
        held = solve("held-out-hit", held_out_goal)
        self.assertTrue(held["knowledge"]["reused"])
        self.assertEqual(held["knowledge"]["reusedFilters"], [PATTERN])
        self.assertEqual(held["knowledge"]["entry"]["key"], consumer_key)
        self.assert_exact(held["groups"], consumer_oracle(held_out), "fresh process held-out groups")
        self.assertEqual(catalog.read_bytes(), consumer_catalog)
        self.export("held-out-hit", held, (held_out, []), overflow)

        ordered = [*witness_keys, consumer_key]
        for index, request in enumerate(admissions):
            label = f"growth-{index:02}"
            result = solve(label, request)
            self.assertFalse(result["knowledge"]["reused"])
            ordered = [*ordered, result["knowledge"]["entry"]["key"]][-CATALOG_CAPACITY:]
            self.assertEqual(observe(label), ordered)
            if index == CATALOG_CAPACITY - 3:
                before_reject = catalog.read_bytes()
                self.assertEqual(ordered[0], witness_keys[1])
                reject_phrase("one-witness-after-eviction")
                self.assertEqual(catalog.read_bytes(), before_reject)
        self.assertEqual(ordered[0], consumer_key)
        self.assertFalse(set(witness_keys) & set(ordered))
        reject_phrase("no-witness-after-eviction")

        intact = catalog.read_bytes()
        backup = self.documents / "evicted-catalog-backup.json"
        backup.write_bytes(intact)
        digest = read_json(catalog)["sha256"].encode("ascii")
        incorrect = (b"0" if digest[:1] != b"0" else b"1") + digest[1:]
        corrupt = intact.replace(digest, incorrect, 1)
        (self.documents / "corrupt-catalog.json").write_bytes(corrupt)
        catalog.write_bytes(corrupt)
        solve("corrupt-catalog-rejected", held_out_goal, reject=True, diagnostic="Invalid record method catalog")
        self.assertEqual(catalog.read_bytes(), corrupt)
        self.assertFalse(pending.exists())
        # Restore the operator's known-good bytes with an atomic same-directory replacement.
        pending.write_bytes(backup.read_bytes())
        pending.replace(catalog)
        self.assertEqual(observe("manual-byte-restore"), ordered)
        pending.write_bytes(b'{"partial":')
        receipt = publish("course-recovery")
        self.assertEqual((receipt["addedEntries"], receipt["entryKeys"]), (2, witness_keys))
        self.assertFalse(pending.exists())
        self.assertEqual(observe("course-recovered"), [*ordered[2:], *witness_keys])
        recovered = solve("held-out-recovered", held_out_goal)
        self.assertEqual(recovered["knowledge"]["reusedFilters"], [PATTERN])
        self.assert_exact(recovered["groups"], held["groups"], "recovered held-out groups")
        self.assertEqual(recovered["source"], held["source"])
        self.export("held-out-recovered", recovered, (held_out, []), overflow)
        observe("held-out-readmitted")


class SnapshotDeliveryTests(DeliveryCase):
    validate_source = graph.TaskGraphTests.validate_source
    assert_export = graph.TaskGraphTests.assert_export

    def run_snapshot(self, label, command, *args, reject=False):
        argv = [str(self.exe), f"task-snapshot-{command}", str(self.store), *map(str, args)]
        log = self.directory / f"{label}.log"
        log.write_text(f"cwd={self.reader}\nargv={json.dumps(argv)}\n", encoding="utf-8")
        child = subprocess.run(argv, cwd=self.reader, capture_output=True, timeout=60, encoding="utf-8",
                               errors="replace", check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with log.open("a", encoding="utf-8") as stream:
            stream.write(f"returncode={child.returncode}\nstdout:\n{child.stdout}\nstderr:\n{child.stderr}\n")
        diagnostics = child.stdout + child.stderr
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(child.returncode, 1 if reject else 0, diagnostics)
        if reject:
            self.assertIn("ERROR:", diagnostics)
        return diagnostics

    def test_signed_snapshot_delivery(self):
        self.store = self.directory / "store"
        self.reader = self.directory / "reader"
        imported = self.directory / "import"
        for directory in (self.store, self.reader, imported):
            directory.mkdir()
        active = self.store / "active.json"
        retained = self.store / "release-baseline"
        upgraded = self.store / "release-upgrade"
        saved_pointer = self.store / "upgrade-pointer.json"
        snapshot_sizes = self.observations["snapshotDisk"] = {}
        modules = read_json(SIGNED_MODULES)
        for field in ("listCheckpoint", "listMethod", "expressionCheckpoint"):
            source = ROOT / modules[field]
            modules[field] = str(shutil.copyfile(source, imported / source.name))
        proof = modules["expressionSignature"]
        trust = ROOT / proof["trustedKeys"]
        proof["trustedKeys"] = str(shutil.copyfile(trust, self.documents / trust.name))
        original_list = read_json(Path(modules["listCheckpoint"]))
        baseline = {field: value for field, value in modules.items() if field != "listMethod"}
        baseline["listCheckpoint"] = str(write_json(imported / "baseline-list.json", {
            **original_list, "version": original_list["version"] + 1,
        }))
        base_modules = self.write("signed-baseline-modules", baseline)
        new_modules = self.write("signed-upgrade-modules", modules)
        signature = proof["signature"]
        invalid = ("0" if signature[0] != "0" else "1") + signature[1:]
        bad_modules = self.write("bad-signature-modules", {**modules, "expressionSignature": {**proof, "signature": invalid}})
        request = self.write("list-request", {"schemaVersion": 1, "text": routing.LIST_TEXT, "values": routing.VALUES})
        graph_request = self.write("graph-request", graph.graph(routing.VALUES, [
            {"kind": "list", "input": -1, "text": routing.LIST_TEXT},
            graph.expr_stage(routing.PUBLISHED_TASK[0], values=0),
        ]))
        self.observations["frozenFixtures"] = [identity(path) for path in (
            SIGNED_MODULES, base_modules, new_modules, bad_modules, request, graph_request, Path(proof["trustedKeys"]),
            *(Path(modules[field]) for field in ("listCheckpoint", "listMethod", "expressionCheckpoint")),
        )]

        def snapshot(label, command, *args, reject=False, diagnostic=None):
            stdout = self.measure(label, self.run_snapshot, label, command, *args, reject=reject)
            if diagnostic is not None:
                self.assertIn(diagnostic, stdout)
            return stdout

        def solve(label, job=request, pointer=active, *, reject=False):
            output = self.documents / f"{label}-response.json"
            self.run_native(label, "task-solve", pointer, job, output=output, inputs=(pointer, job), cwd=self.reader, reject=reject)
            return output if not reject else None

        def check_active(version, release):
            self.assert_exact(read_json(active), {"schemaVersion": 2, "version": version,
                              "manifestSha256": sha256((release / "release.json").read_bytes())}, "active pointer")

        def disk(label):
            files = file_inventory(self.store)
            snapshot_sizes[label] = {"bytes": sum(files.values()), "files": files}

        snapshot("publish-bad-signature", "publish", "upgrade", bad_modules, reject=True, diagnostic="signature")
        self.assertFalse((upgraded / "release.json").exists() or active.exists())
        snapshot("publish-baseline", "publish", "baseline", base_modules)
        snapshot("publish-upgrade", "publish", "upgrade", new_modules)
        self.assertFalse(active.exists())
        solve("before-activation", reject=True)
        for release, expected in ((retained, baseline), (upgraded, modules)):
            manifest = read_json(release / "release.json")
            self.assert_exact(manifest["expressionSignature"], proof, "published signature and trust source")
            components = {"list.json": "listCheckpoint", "expression.rgi": "expressionCheckpoint"}
            if "listMethod" in expected:
                components["method.json"] = "listMethod"
            for name, field in components.items():
                data = (release / name).read_bytes()
                self.assertEqual(data, Path(expected[field]).read_bytes())
                self.assertEqual(manifest[f"{Path(name).stem}Sha256"], sha256(data))
        disk("published")
        imported.rename(self.directory / "offline-import")
        snapshot("activate-baseline", "activate", "baseline")
        check_active("baseline", retained)
        original_pointer = active.read_bytes()
        original = solve("baseline-active")
        original_graph = solve("baseline-graph", graph_request)
        prefix_plan = routing.prefix.requirement(3, 3, 66, 768, target=3)
        expected_items = routing.occurrence.prefix_items(prefix_plan, routing.VALUES)
        list_result = read_json(original)["result"]
        self.assertEqual(list_result["execution"]["items"], expected_items)
        self.assertEqual(list_result["version"], original_list["version"] + 1)
        self.assertNotIn("methodVersion", list_result)

        index = upgraded / "expression.rgi"
        good_index = index.read_bytes()
        damaged_index = good_index[:-1] + bytes([good_index[-1] ^ 1])
        index.write_bytes(damaged_index)
        self.observations["corruptIndexSha256"] = sha256(damaged_index)
        snapshot("activate-corrupt-upgrade", "activate", "upgrade", reject=True)
        self.assertEqual(active.read_bytes(), original_pointer)
        self.assertEqual(solve("active-after-rejection").read_bytes(), original.read_bytes())
        self.assertEqual(index.read_bytes(), damaged_index)
        index.write_bytes(good_index)
        snapshot("activate-upgrade", "activate", "upgrade")
        check_active("upgrade", upgraded)
        saved_pointer.write_bytes(active.read_bytes())
        upgraded_list = read_json(solve("upgrade-active"))["result"]
        self.assertEqual(upgraded_list["execution"]["items"], expected_items)
        self.assertEqual((upgraded_list["version"], upgraded_list["methodVersion"]), (original_list["version"], 3))
        upgraded_graph = read_json(solve("upgrade-graph", graph_request))
        expected_value = {"type": 0, "scalar": sum(value ** 4 for value in expected_items)}
        for reply in (read_json(original_graph), upgraded_graph):
            self.assertEqual((reply["module"], reply["result"]["status"], reply["result"]["value"]), ("graph", 0, expected_value))
        alternate = [2, 3, 2, 3, 3, 2, -1]
        self.measure("signed-upgrade-python", self.assert_export, "signed-upgrade", upgraded_graph["result"]["source"], [
            (sample, sum(value ** 4 for value in routing.occurrence.prefix_items(prefix_plan, sample)))
            for sample in (routing.VALUES, alternate, [])
        ])
        snapshot("retire-active", "retire", "upgrade", "baseline", "--apply-quiescent", reject=True,
                 diagnostic="Cannot retire the active or rollback task snapshot")
        self.assertEqual(active.read_bytes(), saved_pointer.read_bytes())
        snapshot("rollback", "activate", "baseline")
        self.assertEqual(active.read_bytes(), original_pointer)
        self.assertEqual(solve("rolled-back").read_bytes(), original.read_bytes())
        self.assertEqual(solve("rolled-back-graph", graph_request).read_bytes(), original_graph.read_bytes())

        preview = json.loads(snapshot("retire-preview", "retire", "upgrade", "baseline"))
        self.assert_exact(preview, {"schemaVersion": 1, "version": "upgrade", "active": "baseline",
                                  "rollback": "baseline", "ancestorDigests": [], "resumed": False, "applied": False},
                          "retirement preview")
        disk("before-retire")
        # The Windows file handle denies delete sharing and forces a partially applied retirement.
        with index.open("rb"):
            snapshot("retire-blocked", "retire", "upgrade", "baseline", "--apply-quiescent", reject=True,
                     diagnostic="Could not remove retired task snapshot file")
            journal = self.store / ".retire.json"
            self.assertTrue(journal.is_file())
            self.assertFalse((upgraded / "release.json").exists())
            shutil.copyfile(journal, self.documents / "interrupted-retirement.json")
            disk("interrupted-retire")
            snapshot("activate-during-retire", "activate", "baseline", reject=True, diagnostic="pending task snapshot retirement")
        final = json.loads(snapshot("retire-resume", "retire", "upgrade", "baseline", "--apply-quiescent"))
        self.assert_exact(final, {**preview, "applied": True, "resumed": True}, "retirement receipt")
        self.assertFalse(upgraded.exists() or journal.exists())
        self.assertEqual(active.read_bytes(), original_pointer)
        disk("after-retire")
        self.assertLess(snapshot_sizes["after-retire"]["bytes"], snapshot_sizes["before-retire"]["bytes"])
        snapshot("activate-retired", "activate", "upgrade", reject=True)
        solve("retired-pointer", pointer=saved_pointer, reject=True)
        self.assertEqual(solve("retained-baseline", graph_request).read_bytes(), original_graph.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attempt", default="acceptance", help="new named subdirectory under both p10-delivery roots")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", args.attempt):
        parser.error("attempt must contain lowercase ASCII letters, digits or hyphens")
    if sys.platform != "win32" or not (sys.flags.isolated and sys.flags.dont_write_bytecode):
        parser.error("P10 working-set and retirement tests require Windows and Python -I -B")
    root, evidence = RUN / args.attempt, EVIDENCE / args.attempt
    if root.exists() or evidence.exists():
        parser.error("attempt already exists, choose a new name to retain all evidence")
    images = {name: identity(ROOT / "build/current" / binary) for name, binary in BUILDS.items()}
    root.mkdir(parents=True)
    evidence.mkdir(parents=True)
    summary = {
        "attempt": args.attempt, "entry": identity(Path(__file__)), "host": platform.platform(),
        "python": sys.version, "executablesBefore": images, "variants": {},
        "protocol": {
            "hypothesis": "Two distinct verified witnesses enable the held-out phrase and its bounded hybrid export; one or zero witnesses refuse it.",
            "controls": "Empty catalog, invalid acceptance, one-byte working-set gate, explicit predicate, one/zero retained witnesses, signed baseline and tampered signature/component.",
            "inputs": "Deterministic literal and ordinal fixtures, no RNG or external coach. Held-out records never appear in either witness or selection workload.",
            "stop": "One record chain and one signed v2 snapshot chain per existing executable. Preserve unexpected failures and continue with the independent test/variant.",
            "elapsed": "Monotonic wall clock in microseconds, including process start/wait and runner file checks per command, and all checks per test/variant. Candidate times are weighted medians of five eight-call batches and exclude process launch.",
            "workingSet": "Windows PeakWorkingSetSize per fresh Zan strategy/profile worker, read after warm-up and five timing batches and before reference comparison. Includes startup and parsing. Candidate peak is the maximum across profiles.",
            "disk": "Logical file lengths, including logs and JSON, excluding filesystem allocation/metadata, source binaries, and evidence siblings unless explicitly listed.",
            "recovery": "Manual catalog restoration from saved exact bytes, course replay with stale staging, and quiescent snapshot retirement retry after a real Windows delete-sharing failure. Scope is process recovery.",
        },
    }
    write_json(evidence / "protocol.json", summary)
    start = time.perf_counter_ns()
    successful = True
    for name, image in images.items():
        variant_root, variant_evidence = root / name, evidence / name
        variant_evidence.mkdir()
        cases = (RecordDeliveryTests("test_record_delivery"), SnapshotDeliveryTests("test_signed_snapshot_delivery"))
        for case in cases:
            case.root, case.evidence, case.exe = variant_root, variant_evidence, Path(image["path"])
        variant_start = time.perf_counter_ns()
        with (variant_evidence / "unittest.log").open("w", encoding="utf-8") as stream:
            result = unittest.TextTestRunner(stream=stream, verbosity=2).run(unittest.TestSuite(cases))
        summary["variants"][name] = {
            "elapsedMicroseconds": (time.perf_counter_ns() - variant_start) // 1000,
            "expandedLogicalBytes": sum(file_inventory(variant_root).values()),
            "tests": result.testsRun, "success": result.wasSuccessful(),
            "failures": [{"test": test.id(), "traceback": trace} for test, trace in result.failures + result.errors],
        }
        print(f"{name} {'PASS' if result.wasSuccessful() else 'FAIL'} {variant_evidence / 'unittest.log'}", flush=True)
        successful &= result.wasSuccessful()
    summary["executablesAfter"] = {name: identity(Path(image["path"])) for name, image in images.items()}
    summary["buildIdentityStable"] = summary["executablesBefore"] == summary["executablesAfter"]
    summary["success"] = successful and summary["buildIdentityStable"]
    summary["elapsedMicroseconds"] = (time.perf_counter_ns() - start) // 1000
    write_json(evidence / "summary.json", summary)
    return 0 if summary["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
