"""Verify requirement scale artifacts and checkpoint conversion through the public CLI."""

import argparse
import hashlib
import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from collections import Counter
from pathlib import Path
from string import ascii_lowercase

sys.dont_write_bytecode = True
# Resolve the sibling explicitly under the runner's isolated Python invocation.
_spec = importlib.util.spec_from_file_location(
    "requirement_methods_oracle", Path(__file__).with_name("test_requirement_methods.py")
)
methods = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(methods)
legacy = methods.legacy
fields, integer, require = legacy.fields, legacy.integer, legacy.require
ROOT = methods.ROOT
ARTIFACTS = CONFIG = EXE = None

ACCEPTED, UNKNOWN, AMBIGUOUS, BUDGET = range(4)
BASE_CAPACITY, DENSE_PAIRS, WARM_SAMPLES = 46, 1 << 14, 25
DENSE_CAPACITY = BASE_CAPACITY + 2 * DENSE_PAIRS + 1
DENSE_PROBES = tuple((f"dense-{word}", " ".join([word] * 15), (BUDGET, None)) for word in ("azalea", "begonia"))
BENCHMARK_TEXT = "energy of values"
HEADER = struct.Struct("<8sIIQII")
ENTRY = struct.Struct("<QIIII")
RECORD = struct.Struct("<III")
SLOTS = 1 << 16
PAYLOAD_START = HEADER.size + SLOTS * ENTRY.size
MAX_BUCKET_BYTES, MAX_QUERY_BYTES, MAX_QUERY_RULES = 2 << 20, 4 << 20, 8192

SCOPE_FIELDS = {"queryTimingScope", "coldTimingScope", "readCounterScope", "rssScope", "flatControlScope"}
RSS_FIELDS = {"processRssBeforeOpenBytes", "processRssAfterQueriesBytes"}
PREDICTION_FIELDS = {"status", "key", "work", "ruleCount"}
SELECTION_FIELDS = {"candidateRules", "bytesRead", "pageReads", "selectionExhausted"}
ROW_FIELDS = PREDICTION_FIELDS | {"id", "text", "expectedStatus", "expectedKey", "matchesExpected", "microseconds"}
INDEXED_ROW_FIELDS = ROW_FIELDS | SELECTION_FIELDS | {"matchesExpectedSelection"}


def fnv32(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xFFFFFFFF
    return value


def slot_for(anchor):
    return fnv32(anchor.encode("ascii")) % SLOTS


def datum_word(ordinal):
    return "datum" + "".join(ascii_lowercase[ordinal // 26**power % 26] for power in (3, 2, 1, 0))


def anchored_rules(rules):
    literals = [[word for word in legacy.tokens(rule["pattern"]) if not word.startswith("{")] for rule in rules]
    occurrences = Counter(word for pattern in literals for word in pattern)
    return [(ordinal, min(pattern, key=occurrences.__getitem__), rule)
            for ordinal, (pattern, rule) in enumerate(zip(literals, rules))]


def outcome(document):
    return document["status"], document["key"]


def accounting(document):
    return document["work"], document["ruleCount"]


def span_count(text):
    words = len(legacy.tokens(text))
    return words * (words + 1) // 2


class IndexLayout:
    """Decode v1 metadata and read only the payload buckets needed by a check."""

    def __init__(self, stream):
        self.stream = stream
        self.file_bytes = Path(stream.name).stat().st_size
        header = stream.read(HEADER.size)
        require(len(header) == HEADER.size, "truncated index header")
        magic, version, self.rule_count, size, slots, crc = HEADER.unpack(header)
        require((magic, version, slots) == (b"ZANRIDX1", 1, SLOTS), "bad index header format")
        require(size == self.file_bytes and crc == zlib.crc32(header[:-4]), "bad index header size or CRC")
        require(self.rule_count <= 250_000, "index rule count exceeds format limit")
        raw = memoryview(stream.read(SLOTS * ENTRY.size))
        require(len(raw) == SLOTS * ENTRY.size, "truncated index directory")
        self.buckets = {}
        next_offset, total = PAYLOAD_START, 0
        for slot, (offset, length, count, checksum, crc) in enumerate(ENTRY.iter_unpack(raw)):
            start = slot * ENTRY.size
            require(crc == (zlib.crc32(raw[start : start + ENTRY.size - 4]) ^ slot), f"directory CRC at slot {slot}")
            if count:
                require(offset == next_offset and 14 * count <= length <= 5132 * count, f"bucket range at slot {slot}")
                self.buckets[slot] = offset, length, count, checksum
                next_offset += length
                total += count
            else:
                require((offset, length, checksum) == (0, 0, 0), f"nonzero empty entry at slot {slot}")
        require((next_offset, total) == (size, self.rule_count), "index directory totals differ from header")

    def records(self, slot):
        offset, length, count, checksum = self.buckets[slot]
        self.stream.seek(offset)
        raw = self.stream.read(length)
        require(len(raw) == length and fnv32(raw) == checksum, f"payload checksum at slot {slot}")
        position, previous = 0, -1
        records = []
        for _ in range(count):
            require(len(raw) - position >= RECORD.size, f"short record header at slot {slot}")
            ordinal, anchor_bytes, json_bytes = RECORD.unpack_from(raw, position)
            start = position + RECORD.size
            end_anchor = start + anchor_bytes
            position = end_anchor + json_bytes
            require(previous < ordinal < self.rule_count and 0 < anchor_bytes <= 1024
                    and 0 < json_bytes <= 4096 and position <= len(raw), f"record bounds at slot {slot}")
            anchor = raw[start:end_anchor].decode("ascii")
            require(anchor.isalpha() and anchor.islower() and slot_for(anchor) == slot, f"bad anchor at slot {slot}")
            records.append((ordinal, anchor, raw[end_anchor:position]))
            previous = ordinal
        require(position == len(raw), f"trailing record data at slot {slot}")
        return records

    def query(self, text):
        anchors = [word for word in legacy.tokens(text) if not word.startswith("{")]
        slots = dict.fromkeys(map(slot_for, anchors))
        records, examined, pages, size = [], 0, 0, 0
        exhausted = False
        for slot in slots:
            if size + ENTRY.size > MAX_QUERY_BYTES:
                exhausted = True
                break
            pages += 1
            size += ENTRY.size
            if slot not in self.buckets:
                continue
            _, length, count, _ = self.buckets[slot]
            if length > min(MAX_BUCKET_BYTES, MAX_QUERY_BYTES - size) or examined + count > MAX_QUERY_RULES:
                exhausted = True
                break
            pages += 1
            size += length
            examined += count
            records.extend((ordinal, anchor, json.loads(raw)) for ordinal, anchor, raw in self.records(slot)
                           if anchor in anchors)
        if exhausted:
            records = []
        return sorted(records), {"candidateRules": len(records), "bytesRead": size,
                                 "pageReads": pages, "selectionExhausted": exhausted}


def collision_words():
    seen = {}
    reserved = {slot_for("alias"), slot_for("grow")}
    for ordinal in range(70_000):
        word = datum_word(ordinal)
        slot = slot_for(word)
        if slot not in reserved:
            if slot in seen:
                return seen[slot], word
            seen[slot] = word
    raise AssertionError("no exact-anchor collision found in the fixed literal domain")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


class RequirementScaleTests(unittest.TestCase):
    assert_accounting = legacy.RequirementLearningTests.assert_accounting
    assert_behavior = legacy.RequirementLearningTests.assert_behavior

    @classmethod
    def setUpClass(cls):
        config = legacy.load_json(CONFIG)
        fields(config, {"schemaVersion", "baseCheckpoint", "capacities"}, "scale config")
        legacy.schema(config, "scale config")
        cls.checkpoint = config["baseCheckpoint"]
        require(type(cls.checkpoint) is str and bool(cls.checkpoint), "missing scale base checkpoint")
        cls.base_path = (ROOT / cls.checkpoint).resolve()
        cls.base_rules = methods.checkpoint(legacy.load_json(cls.base_path), 2)
        require(len(cls.base_rules) == BASE_CAPACITY, "scale expects a 46-rule method checkpoint")
        require(type(config["capacities"]) is list, "scale capacities must be an array")
        cls.capacities = [integer(value, "scale capacity") for value in config["capacities"]]
        require(cls.capacities in ([46, 1024, 16384, 131072], [46, 1024, 16384, 250000]), "bad scale capacities")
        cls.variants = [(str(capacity), capacity) for capacity in cls.capacities] + [("dense", DENSE_CAPACITY)]
        cls.fixtures = [*legacy.TASKS, *methods.TASKS]
        cls.report = legacy.load_json(ARTIFACTS / "results.json")

    def assert_prediction(self, row, prediction, source_field=None):
        self.assert_accounting(row, "prediction")
        status, tree = prediction
        self.assertEqual(outcome(row), (status, legacy.key(tree)))
        if source_field is not None:
            if status == ACCEPTED:
                self.assertEqual(self.assert_behavior(row[source_field], tree, tree, source_field), len(legacy.INPUTS))
            else:
                self.assertEqual(row[source_field], "")

    def assert_warm(self, warm, samples=None):
        fields(warm, {"samples", "p50Microseconds", "p95Microseconds", "stableOutcomeAndWork"}, "warm timing")
        count = integer(warm["samples"], "warm.samples", 1)
        if samples is not None:
            self.assertEqual(count, samples)
        p50 = integer(warm["p50Microseconds"], "warm.p50Microseconds")
        integer(warm["p95Microseconds"], "warm.p95Microseconds", p50)
        self.assertIs(warm["stableOutcomeAndWork"], True)

    def assert_row(self, row, case, measured=None):
        identifier, text, prediction = case
        self.assertEqual((row["id"], row["text"]), (identifier, text))
        self.assertEqual(integer(row["expectedStatus"], "expectedStatus", 0, 3), prediction[0])
        self.assertEqual(row["expectedKey"], legacy.key(prediction[1]))
        integer(row["microseconds"], "microseconds")
        actual = prediction if measured is None else measured
        self.assert_prediction(row, actual)
        self.assertIs(row["matchesExpected"], actual == prediction)

    def assert_selection(self, row, text, metrics, exhausted):
        for name in SELECTION_FIELDS - {"selectionExhausted"}:
            self.assertEqual(integer(row[name], name), metrics[name], name)
        self.assertIs(metrics["selectionExhausted"], exhausted)
        self.assertIs(row["selectionExhausted"], exhausted)
        attempts = 0 if exhausted else metrics["candidateRules"] * span_count(text)
        self.assertEqual(row["ruleCount"], attempts, "chart should visit each selected rule on each span")

    def assert_indexed(self, row, case, layout, anchors, *, cold=False, warm=False):
        optional = {"generatedPythonSource"} if cold else {"warm"} if warm else set()
        fields(row, INDEXED_ROW_FIELDS | optional, case[0])
        self.assert_row(row, case)
        _, text, prediction = case
        selected, metrics = layout.query(text)
        exhausted = prediction[0] == BUDGET
        expected = [] if exhausted else [record for record in anchors if record[1] in legacy.tokens(text)]
        self.assertEqual(selected, expected, "serialized candidates differ from the scale corpus")
        self.assert_selection(row, text, metrics, exhausted)
        self.assertIs(row["matchesExpectedSelection"], True)
        if exhausted:
            self.assertEqual((metrics["pageReads"], metrics["bytesRead"], metrics["candidateRules"]), (1, ENTRY.size, 0))
        if cold:
            self.assert_prediction(row, prediction, "generatedPythonSource")
        if warm:
            self.assert_warm(row["warm"], WARM_SAMPLES)

    def assert_flat_control(self, flat, cases, capacity):
        fields(flat, {"setupMicroseconds", "cases"}, "flat control")
        integer(flat["setupMicroseconds"], "flatControl.setupMicroseconds")
        self.assertIsInstance(flat["cases"], list)
        self.assertEqual(len(flat["cases"]), len(cases))
        for row, case in zip(flat["cases"], cases):
            fields(row, ROW_FIELDS, f"flat control/{case[0]}")
            attempts = capacity * span_count(case[1])
            if attempts > legacy.WORK_LIMIT:
                self.assert_row(row, case, (BUDGET, None))
                self.assertEqual(row["work"], legacy.WORK_LIMIT)
            else:
                self.assert_row(row, case)
                self.assertEqual(row["ruleCount"], attempts)

    def assert_benchmark(self, variant, capacity, cold, success, layout):
        label = f"index-cold-{variant}"
        report = legacy.load_json(ARTIFACTS / f"{label}.json")
        fields(report, {"schemaVersion", "ruleCount", "openMicroseconds", "first", "warm"}, label)
        legacy.schema(report, label)
        self.assertEqual(integer(report["ruleCount"], "benchmark ruleCount"), capacity)
        integer(report["openMicroseconds"], "benchmark openMicroseconds")
        first = report["first"]
        fields(first, PREDICTION_FIELDS | SELECTION_FIELDS | {"source", "microseconds"}, f"{label}/first")
        integer(first["microseconds"], "benchmark first.microseconds")
        self.assert_prediction(first, success[2], "source")
        _, metrics = layout.query(BENCHMARK_TEXT)
        self.assert_selection(first, BENCHMARK_TEXT, metrics, False)
        for name in PREDICTION_FIELDS | SELECTION_FIELDS:
            self.assertEqual(first[name], cold[name], name)
        self.assertEqual(first["source"], cold["generatedPythonSource"])
        self.assert_warm(report["warm"])

    def test_all_fixtures_and_index_benchmarks(self):
        report = self.report
        fields(report, SCOPE_FIELDS | {"schemaVersion", "experiment", "baseCheckpoint", "frozenFixtureCount",
                                      "warmSamplesPerQuery", "indexes", "failedIndexedChecks"}, "scale report")
        legacy.schema(report, "scale report")
        self.assertEqual(report["experiment"], "indexed-requirement-scale-v1")
        self.assertEqual(report["baseCheckpoint"], self.checkpoint)
        self.assertEqual(integer(report["frozenFixtureCount"], "frozenFixtureCount"), len(self.fixtures))
        self.assertEqual(integer(report["warmSamplesPerQuery"], "warmSamplesPerQuery"), WARM_SAMPLES)
        self.assertEqual(integer(report["failedIndexedChecks"], "failedIndexedChecks"), 0)
        for name in SCOPE_FIELDS:
            self.assertIsInstance(report[name], str, name)
            self.assertTrue(report[name].strip(), name)

        fixtures = []
        for identifier, text, _, tree in self.fixtures:
            prediction = (UNKNOWN, None) if tree is None else (ACCEPTED, tree)
            self.assertEqual(methods.parse(self.base_rules, text), prediction, identifier)
            fixtures.append((identifier, text, prediction))
        success = next(case for case in fixtures if case[1] == BENCHMARK_TEXT)
        base_anchors = anchored_rules(self.base_rules)
        self.assertIsInstance(report["indexes"], list)
        self.assertEqual(len(report["indexes"]), len(self.variants))
        baseline = {}
        for index, (variant, capacity) in zip(report["indexes"], self.variants):
            with self.subTest(index=variant):
                dense = variant == "dense"
                has_tail = capacity > BASE_CAPACITY
                expected_fields = {"indexFile", "workload", "capacity", "fileBytes", "flatControl", "cold",
                                   "ruleCount", "cases"} | RSS_FIELDS
                if has_tail:
                    expected_fields.add("tailRuleOrdinal")
                if dense:
                    expected_fields.add("syntheticRulesPerDenseAnchor")
                fields(index, expected_fields, f"index {variant}")
                filename = f"index-{variant}.rgi"
                self.assertEqual(index["indexFile"], filename)
                self.assertEqual(index["workload"], "shared-anchor" if dense else "unrelated" if has_tail else "checkpoint")
                self.assertEqual(integer(index["capacity"], "capacity"), capacity)
                self.assertEqual(integer(index["ruleCount"], "ruleCount"), capacity)
                for name in RSS_FIELDS:
                    if index[name] is not None:
                        integer(index[name], name, 1)
                cases, flat, anchors = list(fixtures), [success], list(base_anchors)
                if has_tail:
                    ordinal = capacity - 1
                    self.assertEqual(integer(index["tailRuleOrdinal"], "tailRuleOrdinal"), ordinal)
                    word = datum_word(ordinal)
                    tail = ("tail-rule", word, (ACCEPTED, legacy.Y))
                    cases.append(tail)
                    flat.append(tail)
                    anchors.append((ordinal, word, legacy.rule(word, -2)))
                if dense:
                    self.assertEqual(integer(index["syntheticRulesPerDenseAnchor"], "dense rules"), DENSE_PAIRS)
                    cases.extend(DENSE_PROBES)
                    flat.append(DENSE_PROBES[0])
                self.assert_flat_control(index["flatControl"], flat, capacity)
                with (ARTIFACTS / filename).open("rb") as stream:
                    layout = IndexLayout(stream)
                    self.assertEqual(layout.rule_count, capacity)
                    self.assertEqual(integer(index["fileBytes"], "fileBytes"), layout.file_bytes)
                    if dense:
                        for word in ("azalea", "begonia"):
                            slot = slot_for(word)
                            base_count = sum(slot_for(anchor) == slot for _, anchor, _ in anchors)
                            self.assertEqual(layout.buckets[slot][2], base_count + DENSE_PAIRS)
                    cold = index["cold"]
                    self.assert_indexed(cold, success, layout, anchors, cold=True)
                    self.assertIsInstance(index["cases"], list)
                    self.assertEqual(len(index["cases"]), len(cases))
                    for row, case in zip(index["cases"], cases):
                        with self.subTest(case=case[0]):
                            warm = case[0] in (success[0], "reject-0", "tail-rule", "dense-azalea", "dense-begonia")
                            self.assert_indexed(row, case, layout, anchors, warm=warm)
                            if case in fixtures:
                                self.assertEqual(accounting(row), baseline.setdefault(case[0], accounting(row)))
                            if case == success:
                                for name in PREDICTION_FIELDS | SELECTION_FIELDS:
                                    self.assertEqual(row[name], cold[name], name)
                    self.assert_benchmark(variant, capacity, cold, success, layout)

    def run_native(self, command, arguments, inputs, error=None):
        before = {path: sha256(path) for path in inputs}
        result = subprocess.run([str(EXE), command, *map(str, arguments)], cwd=ROOT, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
        diagnostics = f"{command}\n{result.stdout}\n{result.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        self.assertEqual(result.returncode, 1 if error else 0, diagnostics)
        if error:
            self.assertIn("error:", diagnostics.casefold(), diagnostics)
            self.assertIn(error.casefold(), diagnostics.casefold(), diagnostics)
        for path, digest in before.items():
            self.assertEqual(sha256(path), digest, f"{command} changed {path}")

    def generate(self, model, directory, label, text, prediction, error=None):
        request, output = directory / "request.json", directory / f"{label}.json"
        request.write_text(json.dumps({"schemaVersion": 1, "text": text}), encoding="utf-8")
        self.assertFalse(output.exists(), output)
        self.run_native("requirement-generate", (model, request, output), (model, request), error)
        if error:
            self.assertFalse(output.exists(), output)
            return None
        result = legacy.load_json(output)
        fields(result, legacy.GENERATED_FIELDS, label)
        legacy.schema(result, label)
        self.assertEqual(result["architecture"], "typed-compositional-program-v1")
        self.assert_prediction(result, prediction, "source")
        return result

    def test_convert_v1_and_v2_then_generate_equivalent_programs(self):
        v1_rules = [rule for rule in self.base_rules if "body" not in rule]
        cases = [("v1", v1_rules, legacy.checkpoint_document(v1_rules)),
                 ("v2", self.base_rules, methods.method_checkpoint(self.base_rules))]
        with tempfile.TemporaryDirectory(prefix="verify-conversion-", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for variant, rules, checkpoint in cases:
                with self.subTest(checkpoint=variant):
                    source, index = directory / f"{variant}.json", directory / f"{variant}.rgi"
                    source.write_text(json.dumps(checkpoint), encoding="utf-8")
                    self.run_native("requirement-index-build", (source, index), (source,))
                    with index.open("rb") as stream:
                        layout = IndexLayout(stream)
                        actual = sorted((ordinal, anchor, json.loads(raw)) for slot in layout.buckets
                                        for ordinal, anchor, raw in layout.records(slot))
                        self.assertEqual(actual, anchored_rules(rules))
                    for number, text in enumerate(("  Subtract Y from X.  ", "sort values", BENCHMARK_TEXT,
                                                   "square adjusted squared total of x with y by energy of values")):
                        prediction = methods.parse(rules, text)
                        flat = self.generate(source, directory, f"{variant}-flat-{number}", text, prediction)
                        indexed = self.generate(index, directory, f"{variant}-indexed-{number}", text, prediction)
                        self.assertEqual(indexed["source"], flat["source"])
                    protected = directory / "keep.json"
                    protected.write_bytes(b"existing output\n")
                    request = directory / "request.json"
                    self.run_native("requirement-index-build", (source, index), (source, index), "refusing to replace")
                    self.run_native("requirement-generate", (index, request, protected), (index, request, protected),
                                    "refusing to replace")
                    if variant == "v2":
                        self.run_native("requirement-index-benchmark", (index, protected), (index, protected),
                                        "refusing to replace")
            self.assertFalse(list(directory.glob(".requirement-index-*")), "index staging directory leaked")

    def test_generate_from_scale_tail_and_dense_indexes(self):
        with tempfile.TemporaryDirectory(prefix="verify-scale-queries-", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            for (variant, capacity), index in zip(self.variants, self.report["indexes"]):
                # Cross-process benchmark reports cover the other fixed benchmark queries.
                if capacity == BASE_CAPACITY:
                    probes = [("method-00", BENCHMARK_TEXT, methods.parse(self.base_rules, BENCHMARK_TEXT))]
                else:
                    probes = [("tail-rule", datum_word(capacity - 1), (ACCEPTED, legacy.Y))]
                if variant == "dense":
                    probes.extend(DENSE_PROBES)
                model = ARTIFACTS / f"index-{variant}.rgi"
                rows = {row["id"]: row for row in index["cases"]}
                for identifier, text, prediction in probes:
                    label = f"{variant}-{identifier}"
                    with self.subTest(query=label):
                        result = self.generate(model, directory, label, text, prediction)
                        self.assertEqual(accounting(result), accounting(rows[identifier]))

    def test_exact_anchor_and_cross_bucket_ordinal_order(self):
        anchor, collider = collision_words()
        rule = legacy.rule
        short = [rule(f"alias {anchor}", -1), rule(f"alias {anchor}", -2), rule(anchor, -1)]
        long = {"pattern": "alias {0}", "type": 0, "slots": [0], "body": [-1, 0, 0]}
        growth = {"pattern": "grow {0}", "type": 0, "slots": [0], "body": [-1, -1, 3, 2]}
        common = [rule("alias alias", -1), growth]
        ordered = [*short, long, *common]
        text = f"grow grow grow grow alias {anchor}"
        # Four expansions of either leaf fit. The two-operation alias overflows if retained in the chart's first two.
        prediction = methods.parse([*short, *common], text)
        self.assertEqual(prediction, (AMBIGUOUS, None))
        self.assertEqual(methods.parse(ordered, text), (BUDGET, None))
        with tempfile.TemporaryDirectory(prefix="verify-collision-", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            source, filtered, index = directory / "colliders.json", directory / "filtered.json", directory / "colliders.rgi"
            source.write_text(json.dumps(methods.method_checkpoint([*ordered, rule(collider, -2)])), encoding="utf-8")
            filtered.write_text(json.dumps(methods.method_checkpoint(ordered)), encoding="utf-8")
            self.run_native("requirement-index-build", (source, index), (source,))
            self.assertEqual(slot_for(anchor), slot_for(collider))
            with index.open("rb") as stream:
                bucket = IndexLayout(stream).records(slot_for(anchor))
                self.assertEqual([(ordinal, literal) for ordinal, literal, _ in bucket],
                                 [(0, anchor), (1, anchor), (2, anchor), (6, collider)])
            flat = self.generate(filtered, directory, "flat", text, prediction)
            indexed = self.generate(index, directory, "indexed", text, prediction)
            self.assertEqual(indexed, flat, "index must filter exact anchors and preserve checkpoint order across buckets")
            self.assertEqual(indexed["ruleCount"], len(ordered) * span_count(text))
            first = self.generate(index, directory, "first-literal", f"  {anchor.upper()}.  ", (ACCEPTED, legacy.X))
            second = self.generate(index, directory, "other-literal", collider, (ACCEPTED, legacy.Y))
            self.assertEqual((first["ruleCount"], second["ruleCount"]), (3, 1))
            filtered.write_text(json.dumps(methods.method_checkpoint([long, *short, *common])), encoding="utf-8")
            self.generate(filtered, directory, "reordered-control", text, (BUDGET, None))

    def test_corrupted_or_truncated_index_fails_without_output(self):
        with tempfile.TemporaryDirectory(prefix="verify-damaged-index-", dir=ARTIFACTS) as temporary:
            directory = Path(temporary)
            source, index = directory / "source.json", directory / "source.rgi"
            source.write_text(json.dumps(legacy.checkpoint_document([legacy.rule("word", -1)])), encoding="utf-8")
            self.run_native("requirement-index-build", (source, index), (source,))
            slot = slot_for("word")
            with index.open("rb") as stream:
                payload, _, _, _ = IndexLayout(stream).buckets[slot]
            original = index.read_bytes()
            damages = (
                ("header-crc", HEADER.size - 1, "header"),
                ("directory-crc", HEADER.size + (slot + 1) * ENTRY.size - 1, "directory checksum"),
                ("payload-checksum", payload + RECORD.size, "bucket checksum"),
                ("truncated", None, "header bounds"),
            )
            damaged = directory / "damaged.rgi"
            for label, offset, error in damages:
                with self.subTest(damage=label):
                    if offset is None:
                        damaged.write_bytes(original[:-1])
                    else:
                        changed = bytearray(original)
                        changed[offset] ^= 1
                        damaged.write_bytes(changed)
                    self.generate(damaged, directory, label, "word", None, f"invalid requirement index {error}")


def main():
    global ARTIFACTS, CONFIG, EXE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--exe", required=True, type=Path)
    args = parser.parse_args()
    ARTIFACTS, CONFIG, EXE = (path.resolve() for path in (args.artifacts, args.config, args.exe))
    if not ARTIFACTS.is_dir() or not CONFIG.is_file() or not EXE.is_file():
        parser.error("--artifacts must be a directory and --config and --exe must be existing files")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RequirementScaleTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
