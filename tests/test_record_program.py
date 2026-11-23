"""Independent record construction and transfer checks. Run with Python -I -B and --exe."""

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import unittest


_spec = importlib.util.spec_from_file_location("record_graph_fixtures", Path(__file__).with_name("test_task_graph.py"))
graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(graph)

TEXT = ("Keep records where actual >= target and (active is true or actual is above 15). "
        "Group by desk. Return count and sum actual per group.")
TRANSFER = ("Return sum units and count per group; Group by region; "
            "Select records where units is at least quota and (ready equals true or units > 15)")
FIELDS = ("desk", "actual", "target", "active")
RENAMED = ("region", "units", "quota", "ready")
TYPES = ("integer", "integer", "integer", "boolean")


def input_rows(fields, rows):
    return [dict(zip(fields, row, strict=True)) for row in rows]


def request(fields, rows, **goal):
    types = dict(zip(fields, TYPES, strict=True))
    return {"schemaVersion": 1, "schema": [{"name": name, "type": types[name]} for name in reversed(fields)],
            "rows": input_rows(fields, rows), **goal}


def oracle(rows):
    # Build partitions after independently selecting rows. Production accumulates in one pass.
    picked = [(group, actual) for group, actual, target, active in rows if actual >= target and (active or actual > 15)]
    keys = dict.fromkeys(group for group, _ in picked)
    totals = [[amount for group, amount in picked if group == key] for key in keys]
    return [[key, len(values), sum(values)] for key, values in zip(keys, totals, strict=True)]


class RecordProgramTests(unittest.TestCase):
    assert_exact = graph.TaskGraphTests.assert_exact
    run_native = graph.TaskGraphTests.run_native
    write = graph.TaskGraphTests.write

    def setUp(self):
        self.directory = self.root / self._testMethodName
        self.documents = self.directory / "documents"
        self.documents.mkdir(parents=True)

    def solve(self, label, document, *, reject=False, library=None, diagnostic=None):
        source = self.write(f"{label}-request", document)
        output = self.documents / f"{label}-response.json"
        options = () if library is None else ("--library", library)
        self.run_native(label, "record-solve", source, output=output, inputs=(source,), reject=reject, trailing=options)
        if diagnostic is not None:
            self.assertIn(diagnostic, (self.directory / f"{label}.log").read_text(encoding="utf-8"))
        if not reject:
            return graph.routing.expression.load_json(output)

    def solve_goal(self, label, document, library, *, reject=False, diagnostic=None):
        source = self.write(f"{label}-request", document)
        output = self.documents / f"{label}-response.json"
        self.run_native(label, "task-solve", "unused-for-records", source, output=output, inputs=(source,),
                        reject=reject, trailing=("--library", library))
        if diagnostic is not None:
            self.assertIn(diagnostic, (self.directory / f"{label}.log").read_text(encoding="utf-8"))
        if not reject:
            reply = graph.routing.expression.load_json(output)
            self.assertEqual(reply["module"], "record")
            return reply["result"]

    def validate_source(self, source):
        tree = ast.parse(source, filename="<record-export>")
        self.assertTrue(0 < len(source) <= 16384)
        self.assertEqual(len(tree.body), 1)
        function = tree.body[0]
        self.assertIs(type(function), ast.FunctionDef)
        self.assertEqual(function.name, "solve")
        self.assertEqual(ast.dump(function.args), ast.dump(ast.parse("def solve(rows): pass").body[0].args))
        self.assertFalse(function.decorator_list or function.returns or getattr(function, "type_params", ()))
        calls = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
        allowed = (*graph.SAFE_NODES, ast.Dict)
        for node in ast.walk(tree):
            self.assertIn(type(node), allowed, f"forbidden Python syntax: {type(node).__name__}")
            if isinstance(node, ast.FunctionDef):
                self.assertIs(node, function)
            elif isinstance(node, (ast.Name, ast.arg)):
                name = node.id if isinstance(node, ast.Name) else node.arg
                self.assertFalse(name.startswith("__"))
            elif isinstance(node, ast.Constant):
                self.assertIn(type(node.value), (int, bool, str))
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    self.assertIn(node.func.id, ("type", "len", "ValueError"))
                else:
                    self.assertIs(type(node.func), ast.Attribute)
            elif isinstance(node, ast.Attribute):
                self.assertIn(node, calls)
                self.assertEqual(node.attr, "append")
                self.assertIs(type(node.value), ast.Name)
                self.assertEqual(node.value.id, "result")

    def assert_export(self, label, source, examples, *, rejected=()):
        graph.TaskGraphTests.assert_export(self, label, source, examples, rejected=rejected,
                                          builtins=("type", "len", "list", "dict", "int", "bool", "ValueError"))

    def assert_plan(self, result, rows, fields=FIELDS):
        self.assert_exact(result, {"schemaVersion": 1, "architecture": "typed-record-group-v1", "method": result["method"],
                                   "binding": list(fields), "groups": oracle(rows), "source": result["source"]}, "record response")
        method = result["method"]
        self.assert_exact(method, {"schemaVersion": 1, "types": [0, 0, 0, 1], "group": 0, "sum": 1, "count": True,
                                   "predicate": [5, 1000004, 1000005, 0, 1000006, 1000002, 4, 1000004, 15, 7, 6]}, "slot contract")

    def verified_request(self, fields, rows, workload, **goal):
        acceptance = [(2, 11, 4, True), (2, -3, -5, True), (3, 16, 16, False), (9, 0, 1, True)]
        return {**request(fields, rows, **goal), "schemaVersion": 2,
                "acceptance": [{"rows": input_rows(fields, acceptance), "groups": oracle(acceptance)},
                               {"rows": [], "groups": []}],
                "policy": {"runtimeId": "acceptance-cpu", "maxHashEntries": 0, "maxScanComparisons": 20,
                           "workloads": [{"rows": input_rows(fields, workload), "weight": 2},
                                         {"rows": input_rows(fields, workload[:1]), "weight": 1}]}}

    def test_verified_goal_extracts_normalizes_and_reuses_across_processes(self):
        library = self.directory / "verified"
        library.mkdir()
        workload = [(3, 20, 10, False), (1, 2, 0, True), (3, 2, 0, True)]
        rows = [(4, 1, 0, True), (4, 3, 1, True), (5, 0, 1, False)]
        text = ("Include only records where actual + 0 >= target and (active is true or actual is above 15). "
                "For each desk - (2 - 2), report total actual * (4 - 3) and number of records.")
        first = self.solve("verified-first", self.verified_request(FIELDS, rows, workload, text=text), library=library)
        self.assertEqual(first["schemaVersion"], 2)
        self.assertFalse(first["knowledge"]["reused"])
        self.assertEqual(first["method"]["schemaVersion"], 1)
        self.assertEqual(first["groups"], oracle(rows))
        entry = first["knowledge"]["entry"]
        self.assertEqual(entry["method"], first["method"])
        evidence = entry["evidence"]
        self.assertEqual((evidence["strategy"], evidence["peakHashEntries"], evidence["peakScanComparisons"]), ("scan", 2, 2))
        self.assertGreaterEqual(evidence["weightedHashMicroseconds"], 0)
        self.assertGreaterEqual(evidence["weightedScanMicroseconds"], 0)
        held_out = [(5, 18, 17, False), (1, 19, 20, True), (4, 15, 15, True), (5, 2, 1, True)]
        self.assert_export("verified-scan", first["source"], [(input_rows(FIELDS, values), oracle(values))
                                                            for values in (rows, held_out, [])])
        catalog = library / ".record-policy.json"
        published = catalog.read_bytes()
        for label, goal in (("renamed", {"text": TRANSFER}),
                            ("method", {"method": first["method"], "binding": list(RENAMED)})):
            with self.subTest(label=label):
                transferred = self.solve(label, self.verified_request(RENAMED, held_out, workload, **goal), library=library)
                self.assertEqual(transferred["groups"], oracle(held_out))
                self.assertEqual(transferred["knowledge"], {"reused": True, "entry": entry})
                self.assertEqual(catalog.read_bytes(), published)
                self.assert_export(label, transferred["source"], [(input_rows(RENAMED, held_out), oracle(held_out))])

    def test_verified_filter_moves_to_a_new_program_and_reselects_strategy(self):
        library, cold = self.directory / "learned", self.directory / "cold"
        library.mkdir()
        cold.mkdir()
        catalog = library / ".record-policy.json"
        first_text = ("Include only records where actual + 0 >= target and (active is true or actual is above 15). "
                      "For each desk, report number of records and total actual.")
        second_text = ("Return sum units - quota and count per group. Group by region + 1. "
                       "Select records where matches eligible(units, quota, ready) and units > 10.")
        expanded_text = second_text.replace("matches eligible(units, quota, ready)",
                                            "(units >= quota and (ready is true or units > 15))")
        first_rows = [(9, 2, 0, True), (9, 20, 10, False), (3, 8, 9, True)]
        second_workload = [(7, 15, 2, True), (2, 16, 10, False), (5, 19, 18, True), (8, 20, 17, False)]
        second_rows = [*second_workload, (7, 13, 12, True), (4, 10, 7, True), (6, 14, 11, False)]
        held_out = [(5, 17, 17, False), (2, 16, 17, True), (5, 11, -3, True), (6, 10, 3, True)]

        def transferred_oracle(records):
            selected = [(region + 1, units - quota) for region, units, quota, ready in records
                        if units > 10 and units >= quota and (ready or units > 15)]
            keys = dict.fromkeys(key for key, _ in selected)
            return [[key, sum(key == group for group, _ in selected),
                     sum(amount for group, amount in selected if key == group)] for key in keys]

        def goal(fields, rows, text, workloads, samples, oracle_fn, scan, hashed, **options):
            source = request(fields, rows)
            return {"schemaVersion": 4, "goalLanguage": "intent-v1", "text": text,
                    "input": {key: source[key] for key in ("schema", "rows")},
                    "acceptance": [{"rows": input_rows(fields, case), "groups": oracle_fn(case)} for case in samples],
                    "policy": {"runtimeId": "filter-transfer-cpu", "maxHashEntries": hashed, "maxScanComparisons": scan,
                               "workloads": [{"rows": input_rows(fields, rows), "weight": weight}
                                             for rows, weight in workloads]}, **options}

        def solve(label, document, directory=library, **options):
            return self.solve_goal(label, document, directory, **options)

        first = goal(FIELDS, first_rows, first_text, [(first_rows, 2)], (first_rows, []), oracle, 10, 0,
                     publishFilter="eligible")
        second = goal(RENAMED, second_rows, second_text, [(second_workload, 3), (second_workload[:1], 1)],
                      (held_out, []), transferred_oracle, 1, 2)
        second["input"]["schema"].reverse()
        solve("cold-transfer", second, cold, reject=True, diagnostic="Unknown verified record filter: eligible")
        self.assertFalse((cold / catalog.name).exists())
        wrong = {**first, "acceptance": [{"rows": first["input"]["rows"], "groups": [[9, 2, 21]]}]}
        solve("bad-publisher", wrong, reject=True, diagnostic="Record acceptance value mismatch")
        self.assertFalse(catalog.exists())
        learned = solve("learn-filter", first)
        self.assertEqual((learned["strategy"], learned["groups"]), ("scan", oracle(first_rows)))
        self.assertEqual(learned["knowledge"]["entry"]["filterName"], "eligible")
        self.assertFalse(learned["knowledge"]["reused"])
        self.assert_export("publisher-export", learned["source"], [(input_rows(FIELDS, first_rows), oracle(first_rows))])
        published = catalog.read_bytes()

        wrong_type = {**second, "text": second_text.replace("units, quota, ready", "ready, quota, units")}
        solve("wrong-filter-type", wrong_type, reject=True, diagnostic="Invalid record filter argument type")
        wrong_arity = {**second, "text": second_text.replace("units, quota, ready", "units, quota")}
        solve("wrong-filter-arity", wrong_arity, reject=True)
        conflict = {**first, "text": first_text.replace("above 15", "above 16")}
        solve("filter-name-conflict", conflict, reject=True, diagnostic="Conflicting verified record filter: eligible")
        no_fit = {**second, "policy": {**second["policy"], "maxScanComparisons": 0}}
        solve("no-current-strategy", no_fit, reject=True, diagnostic="No verified record grouping strategy meets the workload")
        self.assertEqual(catalog.read_bytes(), published)

        reused = solve("compose-filter", second)
        explicit = solve("expanded-control", {**second, "text": expanded_text}, cold)
        self.assertEqual((reused["strategy"], reused["groups"]), ("hybrid", transferred_oracle(second_rows)))
        for key in ("method", "binding", "groups", "strategy", "source"):
            self.assert_exact(reused[key], explicit[key], key)
        self.assertNotEqual(reused["method"], learned["method"])
        self.assertFalse(reused["knowledge"]["reused"])
        self.assertNotIn("reusedProfiles", reused["knowledge"])
        self.assertEqual(reused["knowledge"]["reusedFilters"], ["eligible"])
        evidence = reused["knowledge"]["entry"]["evidence"]
        self.assertEqual((evidence["peakHashEntries"], evidence["peakScanComparisons"],
                          evidence["peakHybridHashEntries"], evidence["peakHybridScanComparisons"]), (4, 6, 2, 1))
        self.assert_export("composed-export", reused["source"], [(input_rows(RENAMED, rows), transferred_oracle(rows))
                                                                for rows in (second_rows, held_out, [], second_workload)])
        entries = json.loads(catalog.read_bytes())["entries"]
        self.assertEqual(entries, [learned["knowledge"]["entry"], reused["knowledge"]["entry"]])

    def test_phrase_lessons_extend_construction_with_two_verified_witnesses(self):
        library, cold, ablated = (self.directory / name for name in ("taught", "cold", "ablated"))
        for directory in (library, cold, ablated):
            directory.mkdir()
        catalog = library / ".record-policy.json"
        pattern = "eligible under $ for $ with $"
        source_rows = [(9, 20, 10, True), (9, 17, 2, False), (3, 8, 9, True),
                       (55, 51, 52, False), (4, 40, 40, True)]
        workload = [(7, 15, 2, True), (2, 16, 10, True), (5, 19, 18, True), (8, 20, 17, True)]
        acceptance = [(7, 11, -3, True), (5, 17, 17, True), (6, 10, 3, True), (5, 16, 17, True)]
        held_out = [(2, 16, 17, True), (5, 18, 18, True), (1, 36, 2, False),
                    (5, 11, -3, True), (7, 11, 10, True), (6, 10, 3, True)]
        consumer_fields = ("eligible", "units", "quota", "ready")

        def expected(records, predicate, changed=False):
            selected = [(key + int(changed), actual - target if changed else actual)
                        for key, actual, target, active in records if predicate(key, actual, target, active)]
            keys = dict.fromkeys(key for key, _ in selected)
            totals = [[amount for group, amount in selected if group == key] for key in keys]
            return [[key, len(values), sum(values)] for key, values in zip(keys, totals, strict=True)]

        def goal(fields, rows, text, predicate, *, changed=False, **options):
            source = request(fields, rows)
            return {"schemaVersion": 4, "goalLanguage": "intent-v1", "text": text,
                    "input": {key: source[key] for key in ("schema", "rows")},
                    "acceptance": [{"rows": input_rows(fields, case), "groups": expected(case, predicate, changed)}
                                   for case in (acceptance if changed else source_rows, [])],
                    "policy": {"runtimeId": "record-phrase-cpu", "maxHashEntries": 2 if changed else 0,
                               "maxScanComparisons": 1 if changed else 20,
                               "workloads": [{"rows": input_rows(fields, workload if changed else source_rows), "weight": 1}]},
                    **options}

        first_text = ("Keep records where (actual >= target and active) or desk > 50. "
                      "Group by desk. Return count and sum actual.")
        first = goal(FIELDS, source_rows, first_text,
                     lambda key, actual, target, active: (actual >= target and active) or key > 50,
                     filterLesson={"pattern": pattern, "fields": ["target", "actual", "active"]})
        second_text = ("Return sum units and count. Group by region. "
                       "Select records where region < 30 and (units >= quota and ready).")
        second = goal(RENAMED, source_rows, second_text,
                      lambda key, actual, target, active: key < 30 and actual >= target and active,
                      filterLesson={"pattern": pattern, "fields": ["quota", "units", "ready"]})
        call = "eligible under quota for units with ready"
        consumer_text = (f"Select records where units > 10 and {call}. "
                         "Group by eligible + 1. Return count and sum units - quota.")
        consumer_rows = [*workload, (7, 11, -3, True), (6, 10, 3, True)]
        predicate = lambda key, actual, target, active: actual > 10 and actual >= target and active
        consumer = goal(consumer_fields, consumer_rows, consumer_text, predicate, changed=True)
        consumer["input"]["schema"].reverse()

        def reject_consumer(label, directory):
            self.solve_goal(label, consumer, directory, reject=True, diagnostic="Expected ';' in record requirement")

        reject_consumer("empty-catalog", library)
        self.assertFalse(catalog.exists())
        # A lexically compatible field expression with a parenthesized operand is still a base expression.
        field_text = first_text.replace("desk > 50", "matches > (50)").replace("by desk", "by matches")
        field_demo = goal(("matches", *FIELDS[1:]), source_rows, field_text,
                          lambda key, actual, target, active: (actual >= target and active) or key > 50)
        comparison = {**field_demo, "text": field_text.replace("matches > (50)", "matches is (55)")}
        self.assertEqual(self.solve_goal("field-named-matches", comparison, cold)["groups"],
                         first["acceptance"][0]["groups"])
        self.solve_goal("publish-filter-named-is", {**field_demo, "publishFilter": "is"}, cold)
        named = {**field_demo, "text": "Keep records where matches is(actual, target, active, matches). "
                                    "Group by matches. Return count and sum actual."}
        self.assertEqual(self.solve_goal("filter-named-is", named, cold)["knowledge"]["reusedFilters"], ["is"])
        legacy = self.solve_goal("legacy-entry", {key: value for key, value in first.items() if key != "filterLesson"}, library)
        first_entry = self.solve_goal("first-lesson", first, library)["knowledge"]["entry"]
        self.assertEqual(first_entry["filterLesson"], {"pattern": pattern, "slots": [2, 1, 3]})
        self.assertTrue(first_entry["filterWitness"])
        self.assertNotEqual(first_entry["key"], legacy["knowledge"]["entry"]["key"])
        reject_consumer("one-context", library)

        # Comparison reversal and a vacuous outer conjunct cannot create independent support.
        alias_text = first_text.replace("(actual >= target and active) or desk > 50",
                                        "((actual >= target and active) or 50 < desk) and true")
        self.solve_goal("equivalent-context", {**first, "text": alias_text}, library)
        reject_consumer("equivalent-context-only", library)
        before = catalog.read_bytes()
        bad = {**second, "acceptance": [{"rows": second["input"]["rows"], "groups": []}]}
        self.solve_goal("bad-lesson-acceptance", bad, library, reject=True, diagnostic="Record acceptance group count mismatch")
        no_role_fragment = {**second, "filterLesson": {"pattern": pattern, "fields": ["region", "units", "ready"]}}
        self.solve_goal("incorrect-roles", no_role_fragment, library, reject=True, diagnostic="No record phrase fragment")
        ambiguous = {**first, "text": first_text.replace("(actual >= target and active)", "((actual >= target and active) and true)")}
        self.solve_goal("ambiguous-lesson", ambiguous, library, reject=True, diagnostic="Ambiguous record phrase fragment")
        conflict = {**second, "filterLesson": {"pattern": pattern, "fields": ["units", "quota", "ready"]}}
        self.solve_goal("conflicting-roles", conflict, library, reject=True, diagnostic="Conflicting record phrase lesson")
        self.assertEqual(catalog.read_bytes(), before)
        second_entry = self.solve_goal("second-lesson", second, library)["knowledge"]["entry"]
        self.assertTrue(second_entry["filterWitness"])
        supported = catalog.read_bytes()
        wrong_type = {**consumer, "text": consumer_text.replace(call, "eligible under ready for units with quota")}
        self.solve_goal("wrong-phrase-role-type", wrong_type, library, reject=True, diagnostic="Invalid record filter argument type")
        circular = {**consumer, "filterLesson": {"pattern": pattern, "fields": ["quota", "units", "ready"]}}
        self.solve_goal("circular-lesson", circular, library, reject=True,
                        diagnostic="Record phrase lesson requires an independently constructed predicate")
        self.assertEqual(catalog.read_bytes(), supported)

        result = self.solve_goal("learned-phrase", consumer, library)
        control = self.solve_goal("explicit-control", {**consumer, "text": consumer_text.replace(call, "(units >= quota and ready)")}, cold)
        self.assertEqual((result["strategy"], result["groups"]), ("hybrid", expected(consumer_rows, predicate, True)))
        for key in ("method", "binding", "groups", "strategy", "source"):
            self.assert_exact(result[key], control[key], key)
        knowledge = result["knowledge"]
        self.assertFalse(knowledge["reused"])
        self.assertEqual(knowledge["reusedFilters"], [pattern])
        self.assertNotIn("filterWitness", knowledge["entry"])
        self.assertNotIn("filterLesson", knowledge["entry"])
        evidence = knowledge["entry"]["evidence"]
        self.assertEqual((evidence["peakHashEntries"], evidence["peakScanComparisons"],
                          evidence["peakHybridHashEntries"], evidence["peakHybridScanComparisons"]), (4, 6, 2, 1))
        self.assert_export("phrase-export", result["source"], [(input_rows(consumer_fields, case), expected(case, predicate, True))
                           for case in (held_out, workload, [])])

        original = catalog.read_text(encoding="utf-8")
        document = json.loads(original)
        start = original.index('"entries":[') + len('"entries":[')
        decoder = json.JSONDecoder()
        entries = {}
        for _ in document["entries"]:
            entry, end = decoder.raw_decode(original, start)
            entries[entry["key"]] = original[start:end]
            start = end + 1

        def write_catalog(raw_entries):
            # Preserve the original numeric spelling of the timing measurements.
            serialized = "[" + ",".join(raw_entries) + "]"
            updated = {"architecture": document["architecture"], "sha256": hashlib.sha256(serialized.encode()).hexdigest()}
            (ablated / catalog.name).write_text(json.dumps(updated)[:-1] + ',"entries":' + serialized + "}", encoding="utf-8")

        write_catalog([raw for key, raw in entries.items() if key != second_entry["key"]])
        remaining = (ablated / catalog.name).read_bytes()
        reject_consumer("witness-removed", ablated)
        self.assertEqual((ablated / catalog.name).read_bytes(), remaining)
        malformed_lesson = {"pattern": pattern, "slots": [2, 2, 3]}
        identity = json.dumps([first_entry["methodKey"], first_entry["policy"], first_entry["width"], malformed_lesson],
                              separators=(",", ":"))
        malformed_key = hashlib.sha256(f"{document['architecture']}\n{identity}".encode()).hexdigest()
        malformed = entries[first_entry["key"]].replace(first_entry["key"], malformed_key, 1).replace('"slots":[2,1,3]', '"slots":[2,2,3]', 1)
        write_catalog([malformed, entries[second_entry["key"]]])
        self.solve_goal("malformed-stored-lesson", consumer, ablated, reject=True, diagnostic="Invalid or repeated record phrase role")

    def test_record_coach_fetch_sends_one_brief_and_validates_proposed_roles(self):
        ids = ("dispatch", "review")
        fields = (FIELDS, RENAMED)
        brief = {"schemaVersion": 1, "topic": "Fictional dispatch eligibility",
                 "witnesses": [dict(id=name, description="Actual meets target and the record is active.", fields=list(schema))
                               for name, schema in zip(ids, fields, strict=True)]}
        proposal = {"schemaVersion": 1, "pattern": "eligible under $ for $ with $",
                    "witnesses": [dict(id=name, fields=[schema[2], schema[1], schema[3]])
                                  for name, schema in zip(ids, fields, strict=True)]}
        brief_path = self.write("coach-brief", brief)
        received = []

        def fetch(label, coach_reply, *, reject=False):
            class Coach(BaseHTTPRequestHandler):
                def do_POST(self):
                    request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    received.append((self.path, request))
                    body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(coach_reply)}}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, fmt, *args):
                    pass

            directory = self.directory / label
            directory.mkdir()
            with HTTPServer(("127.0.0.1", 0), Coach) as server, ThreadPoolExecutor(max_workers=1) as pool:
                config = self.write(f"{label}-config", {"schemaVersion": 1, "host": "127.0.0.1", "port": server.server_port,
                                    "path": "/v1/chat/completions", "model": "fixture", "timeoutMs": 5000,
                                    "apiKeyEnvironment": "", "curriculumPath": ""})
                server.timeout = 10
                response = pool.submit(server.handle_request)
                child = subprocess.run([self.exe, "record-course-fetch", config, brief_path, directory], cwd=self.directory,
                                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
                response.result(timeout=12)
            diagnostics = child.stdout + child.stderr
            self.assertNotIn("memory leak detected", diagnostics.casefold())
            self.assertEqual(child.returncode, int(reject), diagnostics)
            self.assertTrue((directory / "response.json").is_file())
            output = directory / "proposal.json"
            self.assertEqual(output.exists(), not reject)
            if reject:
                self.assertIn("proposed an undeclared field: unknown", diagnostics)
            return output

        invalid = {**proposal, "witnesses": [proposal["witnesses"][0], {"id": ids[1], "fields": ["quota", "unknown", "ready"]}]}
        accepted = fetch("coach-valid", proposal)
        self.assertEqual(json.loads(accepted.read_bytes()), proposal)
        fetch("coach-invalid-field", invalid, reject=True)
        self.assertEqual(len(received), 2)
        for endpoint, body in received:
            self.assertEqual((endpoint, body["model"], body["max_tokens"]), ("/v1/chat/completions", "fixture", 1200))
            prompt = body["messages"][1]["content"]
            self.assertEqual(json.loads(prompt.split("Brief:\n", 1)[1]), brief)
            self.assertNotIn('"acceptance"', prompt)
            self.assertNotIn('"rows"', prompt)

    def test_record_course_publishes_independent_witnesses_atomically(self):
        library = self.directory / "catalog"
        library.mkdir()
        catalog = library / ".record-policy.json"
        pattern = "eligible under $ for $ with $"
        roles = [["target", "actual", "active"], ["quota", "units", "ready"]]
        sample = [(2, 3, 1, True), (2, 9, 2, False), (5, 4, 4, True), (55, 1, 7, False)]
        held_out = [(5, 4, 4, True), (8, 8, 7, False), (5, 10, 3, True), (8, 4, 9, True)]

        def expected(rows, include, transform=lambda key, actual, target: (key, actual)):
            parts = {}
            for key, actual, target, active in rows:
                if include(key, actual, target, active):
                    group, value = transform(key, actual, target)
                    parts.setdefault(group, []).append(value)
            return [[key, len(values), sum(values)] for key, values in parts.items()]

        def verified(fields, text, include, transform=lambda key, actual, target: (key, actual)):
            rows = input_rows(fields, sample)
            return request(fields, sample, schemaVersion=2, text=text,
                           acceptance=[{"rows": rows, "groups": expected(sample, include, transform)}],
                           policy={"runtimeId": "record-course-cpu", "maxHashEntries": 0, "maxScanComparisons": 20,
                                   "workloads": [{"rows": rows, "weight": 1}]})

        first = verified(FIELDS, "Keep records where (actual >= target and active) or desk > 50. "
                         "Group by desk. Return count and sum actual.",
                         lambda key, actual, target, active: (actual >= target and active) or key > 50)
        second = verified(RENAMED, "Group by region. Return count and sum units. "
                          "Select records where region < 30 and (units >= quota and ready).",
                          lambda key, actual, target, active: key < 30 and actual >= target and active)
        ids = ("dispatch", "review")

        def publish(label, witnesses, bindings=roles, *, diagnostic=None):
            proposal = self.write(f"{label}-proposal", {"schemaVersion": 1, "pattern": pattern,
                                  "witnesses": [dict(id=name, fields=fields) for name, fields in zip(ids, bindings, strict=True)]})
            local = self.write(f"{label}-witnesses", {"schemaVersion": 1,
                               "witnesses": [dict(id=name, request=case) for name, case in zip(ids, witnesses, strict=True)]})
            output = self.documents / f"{label}-receipt.json"
            self.run_native(label, "record-course-publish", proposal, local, library, output=output,
                            inputs=(proposal, local), reject=diagnostic is not None)
            if diagnostic is not None:
                self.assertIn(diagnostic, (self.directory / f"{label}.log").read_text(encoding="utf-8"))
                self.assertFalse((library / ".record-policy.pending").exists())
                return
            return graph.routing.expression.load_json(output)

        include = lambda key, actual, target, active: actual > 2 and actual >= target and active
        transform = lambda key, actual, target: (key + 1, actual - target)
        consumer_fields = ("queue", "work", "minimum", "open")
        phrase = "eligible under minimum for work with open"
        text = f"Keep records where work > 2 and {phrase}. Group by queue + 1. Return count and sum work - minimum."
        consumer = verified(consumer_fields, text, include, transform)
        goal = {**{key: consumer[key] for key in ("text", "policy", "acceptance")}, "schemaVersion": 4,
                "input": {key: consumer[key] for key in ("schema", "rows")}}
        self.solve_goal("course-cold", goal, library, reject=True)
        self.solve("unrelated-verified-entry", first, library=library)
        before = catalog.read_bytes()
        invalid = {**second, "acceptance": [{"rows": second["rows"], "groups": []}]}
        publish("bad-second", [first, invalid], diagnostic="Record course witness review: Record acceptance group count mismatch")
        publish("role-conflict", [first, second], [roles[0], ["units", "quota", "ready"]],
                diagnostic="Conflicting record phrase lesson")
        publish("same-context", [first, first], [roles[0], roles[0]], diagnostic="distinct witness predicate contexts")
        self.assertEqual(catalog.read_bytes(), before)
        self.solve_goal("course-after-failures", goal, library, reject=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(publish, f"full-course-{index}", [first, second]) for index in range(2)]
            receipts = [job.result() for job in jobs]
        self.assertEqual(sorted(item["addedEntries"] for item in receipts), [0, 2])
        receipt = receipts[0]
        for item in receipts:
            self.assertEqual((item["witnessIds"], item["pattern"], item["entryKeys"]), (list(ids), pattern, receipt["entryKeys"]))
        after = catalog.read_bytes()
        entries = json.loads(after)["entries"]
        self.assertEqual([entry["key"] for entry in entries[1:]], receipt["entryKeys"])
        self.assertTrue(all(entry["filterWitness"] for entry in entries[1:]))
        publish("existing-conflict", [first, second], [roles[0][::-1], roles[1][::-1]],
                diagnostic="Conflicting record phrase lesson")
        replay = publish("replayed-course", [first, second])
        self.assertEqual((replay["addedEntries"], replay["entryKeys"]), (0, receipt["entryKeys"]))
        self.assertEqual(catalog.read_bytes(), after)
        result = self.solve_goal("course-held-out", goal, library)
        explicit = self.solve("course-explicit-control", {**consumer, "text": text.replace(phrase, "(work >= minimum and open)")},
                              library=library)
        self.assertEqual(result["knowledge"]["reusedFilters"], [pattern])
        for key in ("method", "binding", "groups", "strategy", "source"):
            self.assert_exact(result[key], explicit[key], key)
        self.assert_export("course-export", result["source"],
                           [(input_rows(consumer_fields, held_out), expected(held_out, include, transform))])
        catalog.write_bytes(before)
        self.solve_goal("course-ablated", goal, library, reject=True)

    def test_automatic_subfilter_requires_distinct_verified_contexts_and_transfers(self):
        library, cold = self.directory / "learned", self.directory / "cold"
        library.mkdir()
        cold.mkdir()
        catalog = library / ".record-policy.json"
        rows = [(9, 20, 10, True), (9, 17, 2, True), (3, 8, 9, True),
                (5, 51, 52, False), (4, 45, 40, True)]
        workload = [(7, 15, 2, True), (2, 16, 10, True), (5, 19, 18, True), (8, 20, 17, True)]
        held_out = [(5, 17, 17, True), (2, 16, 17, True), (5, 11, -3, True),
                    (6, 10, 3, True), (3, 36, 2, False)]

        def expected(records, predicate, *, changed=False):
            partitions = {}
            for key, actual, target, active in records:
                if predicate(actual, target, active):
                    partitions.setdefault(key + int(changed), []).append(actual - target if changed else actual)
            return [[key, len(values), sum(values)] for key, values in partitions.items()]

        def goal(fields, data, text, profile, sample, predicate, *, changed=False, **representation):
            document = request(fields, data, **({"text": text} if text else representation))
            return {**document, "schemaVersion": 2,
                    "acceptance": [{"rows": input_rows(fields, case), "groups": expected(case, predicate, changed=changed)}
                                   for case in (sample, [])],
                    "policy": {"runtimeId": "subfilter-discovery-cpu", "maxHashEntries": 2 if changed else 0,
                               "maxScanComparisons": 1 if changed else 20,
                               "workloads": [{"rows": input_rows(fields, profile), "weight": 1}]}}

        first = goal(FIELDS, rows, "Keep records where (actual + 0 >= target and active) or actual > 50. "
                     "Group by desk. Return count and sum actual.", rows, rows,
                     lambda actual, target, active: (actual >= target and active) or actual > 50)
        second_text = ("Return sum units and count. Group by region. "
                       "Select records where quota < 30 and (units is at least quota and ready).")
        second_predicate = lambda actual, target, active: target < 30 and actual >= target and active
        second = goal(RENAMED, rows, second_text, rows, rows, second_predicate)
        second["schema"].reverse()
        fragment = [[0, 0, 1], [1000003, 1000004, 1000024, 1000005, 1000025]]
        encoded = json.dumps(fragment, separators=(",", ":")).encode()
        name = "learned_" + hashlib.sha256(b"typed-record-subfilter-v1\n" + encoded).hexdigest()
        call = f"matches {name}(units, quota, ready)"
        consumer_text = f"Keep records where {call} and units > 10. Group by region + 1. Return count and sum units - quota."
        consumer_predicate = lambda actual, target, active: actual >= target and active and actual > 10
        consumer_rows = [*workload, (7, 11, -3, True), (6, 10, 3, True)]
        consumer = goal(RENAMED, consumer_rows, consumer_text, workload, held_out, consumer_predicate, changed=True)

        first_result = self.solve("first-context", first, library=library)
        self.assertEqual(first_result["strategy"], "scan")
        self.assertTrue(first_result["knowledge"]["entry"]["filterWitness"])
        self.assertNotIn("learnedFilters", first_result["knowledge"])
        renamed = goal(RENAMED, rows, first["text"].replace("actual", "units").replace("target", "quota")
                       .replace("active", "ready").replace("desk", "region"), rows[:2], rows,
                       lambda actual, target, active: (actual >= target and active) or actual > 50)
        alias = self.solve("same-context", renamed, library=library)
        self.assertNotIn("learnedFilters", alias["knowledge"])
        self.assertNotEqual(alias["knowledge"]["entry"]["key"], first_result["knowledge"]["entry"]["key"])
        before = catalog.read_bytes()
        failed = {**second, "acceptance": [{"rows": second["rows"], "groups": []}]}
        self.solve("failed-witness", failed, library=library, reject=True, diagnostic="Record acceptance group count mismatch")
        self.assertEqual(catalog.read_bytes(), before)
        self.solve("missing-second-context", consumer, library=library, reject=True, diagnostic="Unknown verified record filter")

        # An imported program and its valid evidence cannot stand in for independent construction.
        second_cold = self.solve("prepare-explicit-method", second, library=cold)
        imported = goal(RENAMED, rows, "", rows, rows, second_predicate,
                        method=second_cold["method"], binding=second_cold["binding"])
        imported_result = self.solve("imported-context", imported, library=library)
        self.assertNotIn("filterWitness", imported_result["knowledge"]["entry"])
        self.solve("import-is-not-a-witness", consumer, library=library, reject=True, diagnostic="Unknown verified record filter")
        discovered = self.solve("construct-second-context", second, library=library)["knowledge"]
        self.assertTrue(discovered["reused"])
        self.assertTrue(discovered["entry"]["filterWitness"])
        self.assertIn({"name": name, "types": fragment[0], "postfix": fragment[1]}, discovered["learnedFilters"])
        self.assertEqual(len(discovered["learnedFilters"]), 2)
        learned_catalog = catalog.read_bytes()
        self.assertEqual(len(json.loads(learned_catalog)["entries"]), 3)

        self.solve("cold-consumer", consumer, library=cold, reject=True, diagnostic="Unknown verified record filter")
        unified = {"schemaVersion": 4, "goalLanguage": "intent-v1", "text": consumer_text,
                   "input": {key: consumer[key] for key in ("schema", "rows")},
                   "acceptance": consumer["acceptance"], "policy": consumer["policy"]}
        source = self.write("new-composition-request", unified)
        output = self.documents / "new-composition-response.json"
        self.run_native("new-composition", "task-solve", "unused-for-records", source, output=output, inputs=(source,),
                        trailing=("--library", library))
        reply = graph.routing.expression.load_json(output)
        self.assertEqual(reply["module"], "record")
        reused = reply["result"]
        expanded = {**consumer, "text": consumer_text.replace(call, "(units >= quota and ready)")}
        control = self.solve("expanded-control", expanded, library=cold)
        self.assertEqual(reused["strategy"], "hybrid")
        self.assertEqual(reused["groups"], expected(consumer_rows, consumer_predicate, changed=True))
        self.assertEqual(reused["knowledge"]["reusedFilters"], [name])
        self.assertFalse(reused["knowledge"]["reused"])
        self.assertNotIn("filterWitness", reused["knowledge"]["entry"])
        self.assertNotIn("reusedProfiles", reused["knowledge"])
        for key in ("method", "binding", "groups", "strategy", "source"):
            self.assert_exact(reused[key], control[key], key)
        evidence = reused["knowledge"]["entry"]["evidence"]
        self.assertEqual((evidence["peakHashEntries"], evidence["peakScanComparisons"],
                          evidence["peakHybridHashEntries"], evidence["peakHybridScanComparisons"]), (4, 6, 2, 1))
        self.assert_export("learned-export", reused["source"], [(input_rows(RENAMED, case),
                           expected(case, consumer_predicate, changed=True)) for case in (held_out, workload, [])])

        # Removing the second source removes support, even with the consuming program still retained.
        ablated = self.directory / "ablated"
        ablated.mkdir()
        original = catalog.read_text(encoding="utf-8")
        document = json.loads(original)
        start = original.index('"entries":[') + len('"entries":[')
        decoder = json.JSONDecoder()
        raw_entries = []
        for _ in document["entries"]:
            _, end = decoder.raw_decode(original, start)
            raw_entries.append(original[start:end])
            start = end + 1

        def write_catalog(entries):
            serialized = "[" + ",".join(entries) + "]"
            digest = hashlib.sha256(serialized.encode()).hexdigest()
            (ablated / catalog.name).write_text(
                original.replace("[" + ",".join(raw_entries) + "]", serialized, 1).replace(document["sha256"], digest, 1),
                encoding="utf-8",
            )

        write_catalog([raw_entries[0], raw_entries[1], raw_entries[3]])
        self.solve("source-removed", consumer, library=ablated, reject=True, diagnostic="Unknown verified record filter")
        write_catalog([raw_entries[0].replace('"filterWitness":true', '"filterWitness":false', 1), *raw_entries[1:]])
        self.solve("malformed-witness", consumer, library=ablated, reject=True, diagnostic="Invalid record filter witness")

        # No identifier is present. The reversed comparison changes the first-use slot order.
        auto_text = consumer_text.replace(call, "(quota <= units and ready is true)")
        automatic = {**unified, "text": auto_text,
                     "policy": {**consumer["policy"], "runtimeId": "auto-subfilter-cpu"}}
        automatic_record = {**consumer, "text": auto_text, "policy": automatic["policy"]}
        cold_automatic = self.directory / "cold-automatic"
        cold_automatic.mkdir()
        cold_auto = self.solve("cold-automatic", automatic_record, library=cold_automatic)
        self.assertNotIn("reusedFilters", cold_auto["knowledge"])
        self.assertNotEqual(cold_auto["method"], control["method"])
        auto_source = self.write("automatic-request", automatic)
        auto_output = self.documents / "automatic-response.json"
        self.run_native("automatic", "task-solve", "unused-for-records", auto_source, output=auto_output, inputs=(auto_source,),
                        trailing=("--library", library))
        auto_result = graph.routing.expression.load_json(auto_output)["result"]
        for key in ("method", "binding", "groups", "strategy", "source"):
            self.assert_exact(auto_result[key], control[key], key)
        self.assertNotEqual(auto_result["source"], cold_auto["source"])
        self.assertEqual(auto_result["knowledge"]["reusedFilters"], [name])
        self.assertFalse(auto_result["knowledge"]["reused"])
        self.assertNotIn("reusedProfiles", auto_result["knowledge"])
        self.assertNotIn("filterWitness", auto_result["knowledge"]["entry"])
        self.assert_export("automatic-export", auto_result["source"], [(input_rows(RENAMED, case),
                           expected(case, consumer_predicate, changed=True)) for case in (held_out, workload, [])])

        write_catalog([raw_entries[0], raw_entries[1], raw_entries[3]])
        reduced = self.solve("automatic-source-removed", automatic_record, library=ablated)
        self.assertNotIn("reusedFilters", reduced["knowledge"])
        self.assert_exact(reduced["method"], cold_auto["method"], "source removal restores original construction")

        near_miss = goal(RENAMED, consumer_rows, auto_text.replace("quota <= units", "quota < units"),
                         workload, held_out, lambda actual, target, active: actual > target and active and actual > 10,
                         changed=True)
        guarded = self.solve("different-comparison", near_miss, library=library)
        self.assertNotIn("reusedFilters", guarded["knowledge"])
        self.assertNotEqual(guarded["method"], control["method"])
        self.assert_export("different-comparison-export", guarded["source"], [(input_rows(RENAMED, held_out),
                           expected(held_out, lambda actual, target, active: actual > target and active and actual > 10,
                                    changed=True))])

    def test_verified_policy_rejects_failed_acceptance_and_resource_caps(self):
        library = self.directory / "verified"
        library.mkdir()
        workload = [(1, 9, 0, True), (2, 8, 0, True)]
        good = self.verified_request(FIELDS, workload, workload, text=TEXT)
        wrong = {**good, "acceptance": [{"rows": input_rows(FIELDS, workload), "groups": [[1, 1, 8], [2, 1, 8]]}]}
        no_fit = {**good, "policy": {**good["policy"], "maxScanComparisons": 0}}
        self.solve("wrong-oracle", wrong, library=library, reject=True)
        self.solve("no-fit", no_fit, library=library, reject=True)
        self.solve("no-library", good, reject=True)
        self.assertFalse((library / ".record-policy.json").exists())
        self.solve("admit", good, library=library)
        self.solve("wrong-oracle-with-cache", wrong, library=library, reject=True)
        source = self.write("unified-request", {"schemaVersion": 4, "text": good["text"],
                                                "input": {key: good[key] for key in ("schema", "rows")},
                                                "acceptance": good["acceptance"], "policy": good["policy"]})
        output = self.documents / "unified-response.json"
        self.run_native("unified", "task-solve", "unused-for-records", source, output=output,
                        trailing=("--library", library), inputs=(source,))
        reply = graph.routing.expression.load_json(output)
        self.assertEqual((reply["schemaVersion"], reply["module"], reply["result"]["groups"]), (1, "record", oracle(workload)))
        self.assertTrue(reply["result"]["knowledge"]["reused"])
        catalog = library / ".record-policy.json"
        catalog.write_text('{"architecture":"corrupted"}', encoding="utf-8")
        self.solve("corrupt-catalog", good, library=library, reject=True)

    def test_verified_policy_discovers_bounded_hybrid_and_reuses_across_schema_order(self):
        library = self.directory / "verified"
        library.mkdir()
        workload = [(4, 7, 0, True), (2, 5, 0, True), (3, 2, 0, True), (1, 9, 0, True)]
        rows = [*workload, (4, 8, 0, True), (5, 0, 1, False), (2, -2, -3, True)]
        document = self.verified_request(FIELDS, rows, workload, text=TEXT)
        document["policy"].update(maxHashEntries=2, maxScanComparisons=1)
        document["schema"].append({"name": "unused", "type": "integer"})
        all_rows = [document["rows"], *(case["rows"] for case in document["acceptance"]),
                    *(profile["rows"] for profile in document["policy"]["workloads"])]
        for records in all_rows:
            for row in records:
                row["unused"] = 0
        first = self.solve("hybrid", document, library=library)
        self.assertEqual((first["strategy"], first["groups"]), ("hybrid", oracle(rows)))
        self.assertFalse(first["knowledge"]["reused"])
        entry = first["knowledge"]["entry"]
        self.assertGreaterEqual(entry["policy"]["benchmarkVersion"], 2)
        self.assertEqual(entry["policy"]["booleanFieldCount"], 1)
        evidence = entry["evidence"]
        self.assertEqual((evidence["strategy"], evidence["hashPrefix"], evidence["peakHashEntries"],
                          evidence["peakScanComparisons"], evidence["peakHybridHashEntries"],
                          evidence["peakHybridScanComparisons"]), ("hybrid", 2, 4, 6, 2, 1))
        self.assertGreaterEqual(evidence["weightedHybridMicroseconds"], 0)

        # Repeated overflow keys exercise both successful and unsuccessful scans in the export.
        held_out = [*workload, (1, -3, -4, True), (3, 16, 0, False), (4, 20, 0, False), (9, 40, 0, True)]
        self.assert_export("hybrid-export", first["source"],
                           [([{**row, "unused": 0} for row in input_rows(FIELDS, values)], oracle(values))
                            for values in (rows, held_out, [], workload[:1])])
        self.solve("hybrid-sample-over-cap", {**document, "rows": [*document["rows"], {**document["rows"][2]}]},
                   library=library, reject=True)

        document["schema"].reverse()
        reordered = self.solve("hybrid-reordered", document, library=library)
        self.assertEqual(reordered["knowledge"], {"reused": True, "entry": entry})
        self.assertEqual((reordered["strategy"], reordered["groups"]), ("hybrid", oracle(rows)))
        next(field for field in document["schema"] if field["name"] == "unused")["type"] = "boolean"
        for records in all_rows:
            for row in records:
                row["unused"] = False
        changed = self.solve("hybrid-new-validation-types", document, library=library)
        self.assertFalse(changed["knowledge"]["reused"])
        self.assertNotIn("reusedProfiles", changed["knowledge"])
        self.assertNotEqual(changed["knowledge"]["entry"]["key"], entry["key"])
        self.assertEqual(changed["knowledge"]["entry"]["policy"]["booleanFieldCount"], 2)
        self.assertEqual((changed["strategy"], changed["groups"]), ("hybrid", oracle(rows)))

    def test_runtime_limits_qualify_acceptance_and_guard_exported_grouping(self):
        library = self.directory / "verified"
        library.mkdir()
        catalog = library / ".record-policy.json"
        workload = [(4, 7, 0, True), (2, 5, 0, True), (3, 2, 0, True), (1, 9, 0, True)]
        over_budget = [*workload, (3, 4, 0, True)]
        document = self.verified_request(FIELDS, workload, workload, text=TEXT)
        document["policy"].update(maxHashEntries=2, maxScanComparisons=1)
        legacy = self.solve("unbounded-export", document, library=library)
        self.assertEqual(legacy["strategy"], "hybrid")
        self.assert_export("unbounded-export", legacy["source"], [(input_rows(FIELDS, over_budget), oracle(over_budget))])
        before = catalog.read_bytes()

        bounded = {**document, "policy": {**document["policy"], "enforceRuntimeLimits": True}}
        result = self.solve("bounded-export", bounded, library=library)
        self.assertTrue(result["knowledge"]["reused"])
        self.assertEqual(result["strategy"], "hybrid")
        self.assertEqual(result["groups"], oracle(workload))
        # One comparison can either find an existing overflow key or insert a new key.
        hit_at_limit = [*workload[:3], (3, 4, 0, True)]
        free_after_limit = [*workload, (4, 1, 0, True), (5, 0, 1, False)]
        self.assert_export("bounded-hybrid", result["source"],
                           [(input_rows(FIELDS, case), oracle(case)) for case in ([], workload, hit_at_limit, free_after_limit)],
                           rejected=[input_rows(FIELDS, case) for case in (over_budget, [*workload, (8, 2, 0, True)])])
        revised = {**bounded, "acceptance": [*bounded["acceptance"],
                   {"rows": input_rows(FIELDS, over_budget), "groups": oracle(over_budget)}]}
        self.solve("cached-acceptance-over-budget", revised, library=library, reject=True,
                   diagnostic="meets the sample and acceptance resource limits")
        invalid = {**bounded, "policy": {**bounded["policy"], "enforceRuntimeLimits": None}}
        self.solve("invalid-runtime-policy", invalid, library=library, reject=True, diagnostic="Expected Boolean enforceRuntimeLimits")
        self.assertEqual(catalog.read_bytes(), before)

        unified = {"schemaVersion": 4, "goalLanguage": "intent-v1",
                   "text": TEXT + " Use at most 0 hash entries. Use at most 0 key comparisons.",
                   "input": {"schema": document["schema"], "rows": input_rows(FIELDS, workload[:1])},
                   "acceptance": [{"rows": [], "groups": []}],
                   "policy": {"runtimeId": "hard-budget-cpu", "enforceRuntimeLimits": True,
                              "workloads": [{"rows": input_rows(FIELDS, workload[:1]), "weight": 1}]}}
        scan = self.solve_goal("bounded-scan", unified, library)
        self.assertEqual(scan["strategy"], "scan")
        self.assert_export("bounded-scan", scan["source"],
                           [(input_rows(FIELDS, workload[:1]), oracle(workload[:1]))],
                           rejected=[input_rows(FIELDS, case) for case in (workload[:2], [workload[0]] * 2)])

        # Acceptance can disqualify a faster candidate even when sample and profiles fit.
        small = self.verified_request(FIELDS, workload[:1], workload[:1], text=TEXT)
        small["policy"].update(maxHashEntries=2, maxScanComparisons=1, enforceRuntimeLimits=True)
        small["acceptance"] = [{"rows": input_rows(FIELDS, workload), "groups": oracle(workload)}]
        only_hybrid = self.solve("acceptance-selects-hybrid", small, library=library)
        self.assertEqual(only_hybrid["strategy"], "hybrid")

        hashed = {**bounded, "policy": {**bounded["policy"], "maxHashEntries": 2048, "maxScanComparisons": 0}}
        hash_result = self.solve("bounded-hash", hashed, library=library)
        self.assertEqual(hash_result["strategy"], "hash")
        full = [(key, 2, 0, True) for key in range(2048)]
        self.assert_export("bounded-hash", hash_result["source"], [(input_rows(FIELDS, full), oracle(full))])

    @unittest.skipUnless(sys.platform == "win32", "Windows peak working set")
    def test_observed_working_set_qualifies_verified_record_strategies(self):
        library = self.directory / "measured-library"
        library.mkdir()
        skewed = [(i // 97, i % 19, 0, True) for i in range(192)]
        distinct = [(i, i % 19, 0, True) for i in range(192)]
        filtered = [(i % 9, i % 19, 8, i % 7 == 0) for i in range(192)]
        sample = [(2, 3, 0, True), (2, 8, 2, True), (4, 12, 1, False)]
        held_out = [(5, 17, 2, False), (6, 2, 3, True), (5, 4, 0, True), (2, 6, 5, True)]
        cases = (skewed, distinct, filtered)
        weights = (3, 1, 2)
        prefixes = {"hash": 2048, "scan": 0, "hybrid": 4}

        def work(rows, prefix):
            keys = []
            comparisons = 0
            for key, value, minimum, active in rows:
                if value < minimum or (not active and value <= 15):
                    continue
                if key in keys:
                    comparisons += max(0, keys.index(key) + 1 - prefix)
                else:
                    comparisons += max(0, len(keys) - prefix)
                    keys.append(key)
            return min(len(keys), prefix), comparisons

        base = self.verified_request(FIELDS, sample, skewed, text=TEXT)
        base["policy"].update(maxHashEntries=4, maxScanComparisons=20000, enforceRuntimeLimits=True,
                              workloads=[{"rows": input_rows(FIELDS, rows), "weight": weight}
                                         for rows, weight in zip(cases, weights)])
        start = time.perf_counter_ns()
        ordinary = self.solve("measured-control-cold", base, library=library)
        cold_us = (time.perf_counter_ns() - start) // 1000
        start = time.perf_counter_ns()
        cached = self.solve("measured-control-hit", base, library=library)
        hit_us = (time.perf_counter_ns() - start) // 1000
        self.assertEqual(cached["strategy"], ordinary["strategy"])
        self.assertTrue(cached["knowledge"]["reused"])
        catalog = (library / ".record-policy.json").read_bytes()
        measured = {**base, "policy": {**base["policy"], "maxObservedWorkingSetBytes": 536870912}}
        start = time.perf_counter_ns()
        result = self.solve("measured-diverse", measured, library=library)
        measured_us = (time.perf_counter_ns() - start) // 1000
        self.assertEqual(result["groups"], oracle(sample))
        perf = result["performance"]
        self.assertEqual(perf["protocol"], "windows-record-working-set-v1")
        self.assertEqual(perf["hashPrefix"], 4)
        self.assertEqual(perf["roundsPerBatch"], 8)
        self.assertGreater(perf["measurementMicroseconds"], 0)
        self.assertEqual(len(perf["profiles"]), 3)
        candidates = perf["candidates"]
        eligible = {}
        for strategy, prefix in prefixes.items():
            samples = [profile[strategy] for profile in perf["profiles"]]
            for rows, profile in zip(cases, samples):
                self.assertEqual((profile["hashEntries"], profile["scanComparisons"]), work(rows, prefix))
                self.assertGreater(profile["peakWorkingSetBytes"], 0)
                self.assertEqual(len(profile["batchesMicroseconds"]), 5)
                self.assertTrue(all(type(value) is int and value >= 0 for value in profile["batchesMicroseconds"]))
            metrics = candidates[strategy]
            self.assertEqual(metrics["peakWorkingSetBytes"], max(p["peakWorkingSetBytes"] for p in samples))
            self.assertEqual(metrics["peakHashEntries"], max(p["hashEntries"] for p in samples))
            self.assertEqual(metrics["peakScanComparisons"], max(p["scanComparisons"] for p in samples))
            weighted = sum(w * statistics.median(p["batchesMicroseconds"]) for w, p in zip(weights, samples)) / (8 * sum(weights))
            self.assertAlmostEqual(metrics["weightedMicroseconds"], weighted)
            if max(metrics["peakHashEntries"], metrics["sampleHashEntries"]) <= 4 and \
                    max(metrics["peakScanComparisons"], metrics["sampleScanComparisons"]) <= 20000 and \
                    metrics["peakWorkingSetBytes"] <= 536870912:
                eligible[strategy] = weighted
        self.assertEqual(result["strategy"], min(eligible, key=eligible.get))
        self.assert_export("measured-diverse", result["source"], [(input_rows(FIELDS, held_out), oracle(held_out))])

        goal = {"schemaVersion": 4, "goalLanguage": "intent-v2", "text": "Given the records, " + TEXT,
                "input": {name: base[name] for name in ("schema", "rows")}, "acceptance": base["acceptance"],
                "policy": {**measured["policy"], "maxHashEntries": 2048, "maxScanComparisons": 0}}
        hashed = self.solve_goal("measured-hash", goal, library)
        self.assertEqual(hashed["strategy"], "hash")
        self.assertEqual(hashed["contract"]["limits"]["maxObservedWorkingSetBytes"],
                         {"value": 536870912, "sources": [{"path": "/policy/maxObservedWorkingSetBytes"}]})
        self.assert_export("measured-hash", hashed["source"], [(input_rows(FIELDS, held_out), oracle(held_out))])
        scan = {**measured, "policy": {**measured["policy"], "maxHashEntries": 0,
                "workloads": [{"rows": input_rows(FIELDS, skewed), "weight": 1}]}}
        scanned = self.solve("measured-skew-scan", scan, library=library)
        self.assertEqual(scanned["strategy"], "scan")
        self.assert_export("measured-scan", scanned["source"], [(input_rows(FIELDS, held_out), oracle(held_out))])
        hybrid_rows = [(i, i + 1, 0, True) for i in range(5)]
        hybrid = self.verified_request(FIELDS, hybrid_rows, hybrid_rows, text=TEXT)
        hybrid["policy"].update(maxHashEntries=4, maxScanComparisons=1, enforceRuntimeLimits=True,
                                maxObservedWorkingSetBytes=536870912)
        combined = self.solve("measured-hybrid-only", hybrid, library=library)
        self.assertEqual(combined["strategy"], "hybrid")
        self.assert_export("measured-hybrid", combined["source"], [(input_rows(FIELDS, held_out), oracle(held_out))])
        nofit = {**measured, "policy": {**measured["policy"], "maxObservedWorkingSetBytes": 1}}
        self.solve("measured-no-fit", nofit, library=library, reject=True, diagnostic="observed working-set and work limits")
        self.assertEqual((library / ".record-policy.json").read_bytes(), catalog)
        print("P06 observed " + json.dumps({"ordinaryColdMicroseconds": cold_us, "ordinaryHitMicroseconds": hit_us,
              "measuredSolveMicroseconds": measured_us, "strategy": result["strategy"], "performance": perf}, sort_keys=True))

    def test_verified_policy_combines_overlapping_profiles_with_current_weights_and_budgets(self):
        library = self.directory / "verified"
        library.mkdir()
        shared = [(1, 11, 4, True), (2, 4, 3, True), (3, 10, 0, True)]
        first_only = [(4, 18, 4, False)]
        second_only = [(5, 10, 4, True), (6, 9, 4, True)]

        def verified(fields, rows, goal, profiles, max_hash=0, max_scan=20):
            document = self.verified_request(fields, rows, shared, text=goal)
            document["policy"].update(maxHashEntries=max_hash, maxScanComparisons=max_scan,
                                      workloads=[{"rows": input_rows(fields, data), "weight": weight}
                                                 for data, weight in profiles])
            return document

        first = self.solve("first", verified(FIELDS, shared, TEXT, [(shared, 2), (first_only, 1)]), library=library)
        first_entry = first["knowledge"]["entry"]
        self.assertEqual(first["strategy"], "scan")
        self.assertNotIn("reusedProfiles", first["knowledge"])
        second = self.solve("partial", verified(RENAMED, second_only, TRANSFER, [(second_only, 3), (shared, 7)]), library=library)
        second_entry = second["knowledge"]["entry"]
        self.assertFalse(second["knowledge"]["reused"])
        self.assertEqual(second["knowledge"]["reusedProfiles"], 1)
        self.assertEqual(second_entry["profiles"][1], first_entry["profiles"][0])
        self.assertEqual(second_entry["policy"]["workloads"][1]["sha256"], first_entry["policy"]["workloads"][0]["sha256"])

        catalog = library / ".record-policy.json"
        prior = catalog.read_bytes()
        profiles = [(first_only, 9), (second_only, 2)]
        full = verified(RENAMED, second_only, TRANSFER, profiles, max_hash=2048, max_scan=0)
        wrong = {**full, "acceptance": [{"rows": input_rows(RENAMED, second_only), "groups": []}]}
        self.solve("cross-policy-rejects-acceptance", wrong, library=library, reject=True,
                   diagnostic="Record acceptance group count mismatch")
        self.solve("cross-policy-rejects-workload-budget", verified(RENAMED, second_only, TRANSFER, profiles, max_scan=0),
                   library=library, reject=True, diagnostic="meets the workload resource limits")
        self.solve("cross-policy-rejects-sample-budget", verified(RENAMED, shared, TRANSFER, profiles, max_scan=1),
                   library=library, reject=True, diagnostic="meets the sample resource limits")
        self.assertEqual(catalog.read_bytes(), prior)

        third = self.solve("full", full, library=library)
        self.assertFalse(third["knowledge"]["reused"])
        self.assertEqual(third["knowledge"]["reusedProfiles"], 2)
        self.assertEqual((third["strategy"], third["groups"]), ("hash", oracle(second_only)))
        third_entry = third["knowledge"]["entry"]
        measurements = third_entry["profiles"]
        self.assertEqual(measurements, [first_entry["profiles"][1], second_entry["profiles"][0]])
        evidence = third_entry["evidence"]
        self.assertEqual((evidence["peakHashEntries"], evidence["peakScanComparisons"]), (2, 1))
        for strategy in ("hash", "scan"):
            median = sum(profile[strategy]["medianBatchMicroseconds"] * weight
                         for profile, (_, weight) in zip(measurements, profiles, strict=True))
            self.assertAlmostEqual(evidence[f"weighted{strategy.title()}Microseconds"], median / (11 * 8))
        for summary, (data, weight) in zip(third_entry["policy"]["workloads"], profiles, strict=True):
            self.assertEqual(set(summary), {"rows", "weight", "sha256"})
            self.assertEqual((summary["rows"], summary["weight"]), (len(data), weight))
        published = catalog.read_bytes()
        repeated = self.solve("full-exact", full, library=library)
        self.assertEqual(repeated["knowledge"], {"reused": True, "entry": third_entry})
        self.assertEqual(catalog.read_bytes(), published)
        self.assert_export("cross-policy-hash", third["source"], [(input_rows(RENAMED, shared), oracle(shared))])

    def test_verified_policy_keeps_incompatible_profile_timings_separate(self):
        library = self.directory / "verified"
        library.mkdir()
        rows = [(4, 7, 0, True), (2, 5, 0, True), (3, 2, 0, True), (1, 9, 0, True)]
        document = self.verified_request(FIELDS, rows, rows, text=TEXT)
        policy = document["policy"]
        policy.update(maxHashEntries=2, workloads=policy["workloads"][:1])
        first = self.solve("base", document, library=library)
        for label, changed_policy in (
            ("runtime", {**policy, "runtimeId": "other-cpu"}),
            ("prefix", {**policy, "maxHashEntries": 1}),
            ("row-order", {**policy, "workloads": [{"rows": input_rows(FIELDS, rows[::-1]), "weight": 2}]}),
        ):
            with self.subTest(label=label):
                result = self.solve(label, {**document, "policy": changed_policy}, library=library)
                self.assertFalse(result["knowledge"]["reused"])
                self.assertNotIn("reusedProfiles", result["knowledge"])
                self.assertNotEqual(result["knowledge"]["entry"]["key"], first["knowledge"]["entry"]["key"])
                self.assertEqual(result["groups"], oracle(rows))

    def test_verified_policy_reads_legacy_entries_and_revalidates_profile_evidence(self):
        library = self.directory / "verified"
        library.mkdir()
        rows = [(2, 11, 4, True), (2, 5, 2, True)]
        document = self.verified_request(FIELDS, rows, rows, text=TEXT)
        policy = document["policy"]
        policy["workloads"] = policy["workloads"][:1]
        first = self.solve("base", document, library=library)
        entry = first["knowledge"]["entry"]
        catalog = library / ".record-policy.json"
        original = catalog.read_text(encoding="utf-8")
        start = original.index('"entries":') + len('"entries":')
        _, length = json.JSONDecoder().raw_decode(original[start:])
        entries = original[start:start + length]
        checksum = json.loads(original)["sha256"]

        def publish(replacement):
            self.assertNotEqual(replacement, entries)
            digest = hashlib.sha256(replacement.encode("utf-8")).hexdigest()
            catalog.write_text(original.replace(entries, replacement, 1).replace(checksum, digest, 1), encoding="utf-8")

        # Simulate a legacy entry without profiles or witness provenance, preserving numeric JSON tokens.
        publish(entries[:entries.index(',"profiles":')] + "}]")
        legacy_bytes = catalog.read_bytes()
        legacy = self.solve("legacy-exact", document, library=library)
        self.assertEqual(legacy["knowledge"], {"reused": True, "entry": {k: v for k, v in entry.items()
                                                                     if k not in ("profiles", "filterWitness")}})
        self.assertEqual(catalog.read_bytes(), legacy_bytes)
        changed = {**document, "policy": {**policy, "workloads": [{**policy["workloads"][0], "weight": 3}]}}
        refreshed = self.solve("legacy-cross-policy", changed, library=library)
        self.assertFalse(refreshed["knowledge"]["reused"])
        self.assertNotIn("reusedProfiles", refreshed["knowledge"])
        self.assertEqual(len(json.loads(catalog.read_bytes())["entries"]), 2)

        publish(entries.replace('"hashEntries":1', '"hashEntries":3', 1))
        self.solve("impossible-work-proof", changed, library=library, reject=True, diagnostic="JSON integer out of range")
        publish(entries.replace('"peakScanComparisons":1', '"peakScanComparisons":0', 1))
        self.solve("inconsistent-aggregate", changed, library=library, reject=True,
                   diagnostic="Record catalog aggregate disagrees with profile evidence")
        # The altered count is arithmetically possible and agrees with the aggregate, but current rows require one comparison.
        publish(entries.replace('"peakScanComparisons":1', '"peakScanComparisons":0', 1)
                .replace('"scanComparisons":1', '"scanComparisons":0', 1))
        self.solve("false-profile-count", changed, library=library, reject=True,
                   diagnostic="Record workload work counts disagree with saved profile evidence")

    def test_verified_explicit_method_preserves_v5_proof_and_canonical_binding(self):
        library = self.directory / "verified"
        library.mkdir()
        rows = [{"desk": 3, "actual": 0}, {"desk": 9, "actual": 1}, {"desk": 3, "actual": 0},
                {"desk": 4, "actual": -1000000}, {"desk": 2, "actual": 0}]
        groups = [[3, 2, 0], [2, 1, 0]]
        method = {"schemaVersion": 5, "types": [0, 0], "group": [1000003],
                  "sum": [1000004, 1000000, 1000030, 1000000, 1000030], "count": True,
                  "predicate": [1000004, 0, 1000019]}
        document = {"schemaVersion": 2, "schema": [{"name": name, "type": "integer"} for name in ("actual", "desk")],
                    "rows": rows, "method": method, "binding": ["desk", "actual"],
                    "acceptance": [{"rows": rows, "groups": groups}],
                    "policy": {"runtimeId": "v5-proof", "maxHashEntries": 0, "maxScanComparisons": 2,
                               "workloads": [{"rows": rows, "weight": 1}]}}
        first = self.solve("v5-proof", document, library=library)
        self.assertEqual((first["method"], first["groups"]), (method, groups))
        self.assert_export("v5-proof-export", first["source"], [(rows, groups), ([], [])])
        permuted = {**method, "group": [1000004], "sum": [1000003, *method["sum"][1:]],
                    "predicate": [1000003, 0, 1000019]}
        reused = self.solve("v5-permuted", {**document, "method": permuted, "binding": ["actual", "desk"]}, library=library)
        self.assertEqual(reused["knowledge"], {"reused": True, "entry": first["knowledge"]["entry"]})
        self.assertEqual((reused["method"], reused["binding"], reused["groups"]), (method, ["desk", "actual"], groups))

    def test_verified_catalog_merges_concurrent_admissions_and_evicts_oldest(self):
        library = self.directory / "verified"
        library.mkdir()
        rows = [(2, 11, 4, True)]
        base = self.verified_request(FIELDS, rows, rows, text=TEXT)
        with ThreadPoolExecutor(max_workers=2) as executor:
            pair = list(executor.map(lambda label: self.solve(label, base, library=library), ("first", "concurrent")))
        self.assertEqual(sorted(item["knowledge"]["reused"] for item in pair), [False, True])
        first = pair[0]["knowledge"]["entry"]["key"]
        self.assertEqual(first, pair[1]["knowledge"]["entry"]["key"])

        def admit_compatible(limit):
            policy = {**base["policy"], "maxScanComparisons": limit}
            return self.solve(f"cap-{limit}", {**base, "policy": policy}, library=library)["knowledge"]

        with ThreadPoolExecutor(max_workers=2) as executor:
            distinct = list(executor.map(admit_compatible, (0, 1)))
        self.assertEqual([(item["reused"], item["reusedProfiles"]) for item in distinct], [(False, 2), (False, 2)])
        entries = graph.routing.expression.load_json(library / ".record-policy.json")["entries"]
        self.assertEqual({entry["key"] for entry in entries}, {first, *(item["entry"]["key"] for item in distinct)})

        for index in range(16):
            self.solve(f"admit-{index}", {**base, "policy": {**base["policy"], "runtimeId": f"cpu-{index}"}}, library=library)
        catalog = graph.routing.expression.load_json(library / ".record-policy.json")
        self.assertEqual(len(catalog["entries"]), 16)
        self.assertNotIn(first, [entry["key"] for entry in catalog["entries"]])
        self.assertFalse(self.solve("readmit", base, library=library)["knowledge"]["reused"])

    def test_construct_run_and_reuse_across_renamed_fields(self):
        source_rows = [(2, 11, 4, True), (1, 15, 2, False), (3, 16, 16, False), (2, -3, -5, True), (3, 16, 17, True)]
        transfer_rows = [(5, 18, 17, False), (1, 19, 20, True), (4, 15, 15, True), (5, 2, 1, True)]
        source = self.solve("construct", request(FIELDS, source_rows, text=TEXT))
        self.assert_plan(source, source_rows)
        held_out = [(), ((2, 16, 17, True),), ((7, 1, 1, True), (9, -5, -5, True), (7, 99, 2, False))]
        for label, fields, rows, reply in (
            ("original", FIELDS, source_rows, source),
            ("renamed", RENAMED, transfer_rows,
             self.solve("reuse", request(RENAMED, transfer_rows, method=source["method"], binding=list(RENAMED)))),
        ):
            with self.subTest(case=label):
                self.assert_plan(reply, rows, fields)
                self.assert_export(label, reply["source"], [(input_rows(fields, sample), oracle(sample)) for sample in [rows, *held_out]])
        regenerated = self.solve("reworded", request(RENAMED, transfer_rows, text=TRANSFER))
        self.assert_plan(regenerated, transfer_rows, RENAMED)
        self.assertEqual(source["method"], regenerated["method"])
        self.assertNotIn("actual", json.dumps(source["method"]))

    def test_library_learns_then_reuses_method_from_text_in_fresh_process(self):
        library = self.directory / "library"
        library.mkdir()
        original_rows = [(2, 11, 4, True), (3, 16, 16, False), (2, -3, -5, True)]
        transfer_rows = [(5, 18, 17, False), (4, 15, 15, True), (5, 2, 1, True)]
        original = self.solve("learn", request(FIELDS, original_rows, text=TEXT), library=library)
        knowledge = original.pop("knowledge")
        self.assertIs(knowledge["reused"], False)
        self.assert_plan(original, original_rows)
        entry = knowledge["entry"]
        self.assertEqual(entry["key"], "9d6742c51c3f28f1b6c366d65dccacca1466416c331fd1fcb4d6c22beb8253ef")
        self.assertEqual((entry["verificationCases"], entry["timingBatches"], entry["timingRounds"]), (6, 5, 8))
        self.assertEqual(entry["strategy"], "scan" if entry["scanMicroseconds"] < entry["hashMicroseconds"] else "hash")
        keys = list(library.glob("*.json"))
        self.assertEqual([path.name for path in keys], [f"{entry['key']}.json"])
        stored = keys[0].read_bytes()
        self.assertEqual(json.loads(stored)["entry"], entry)
        self.assertNotIn(b"actual", stored)
        self.assertNotIn(b"rows", stored)
        transfer = self.solve("auto-bind", request(RENAMED, transfer_rows, text=TRANSFER), library=library)
        self.assert_exact(transfer.pop("knowledge"), {"reused": True, "entry": entry}, "automatic reuse")
        self.assert_plan(transfer, transfer_rows, RENAMED)
        self.assertEqual(keys[0].read_bytes(), stored)
        self.assert_export("library-transfer", transfer["source"], [(input_rows(RENAMED, sample), oracle(sample))
                           for sample in (transfer_rows, original_rows, [])])

        changed = self.solve("changed-goal", request(RENAMED, transfer_rows, text=TRANSFER.replace("15", "16")), library=library)
        self.assertIs(changed["knowledge"]["reused"], False)
        self.assertNotEqual(changed["knowledge"]["entry"]["key"], entry["key"])
        self.assertEqual(len(list(library.glob("*.json"))), 2)
        broken = json.loads(stored)
        broken["entry"]["hashMicroseconds"] = -1
        keys[0].write_text(json.dumps(broken), encoding="utf-8")
        malformed = keys[0].read_bytes()
        self.solve("corrupt-entry", request(RENAMED, transfer_rows, text=TRANSFER), library=library, reject=True)
        self.assertEqual(keys[0].read_bytes(), malformed)
        self.assert_plan(self.solve("bypass-library", request(RENAMED, transfer_rows, text=TRANSFER)), transfer_rows, RENAMED)

    def test_library_concurrent_publish_recovers_stale_staging(self):
        library = self.directory / "library"
        library.mkdir()
        pending = library / ".record-method.pending"
        pending.write_bytes(b'{"partial":')
        rows = [(5, 18, 17, False), (4, 15, 15, True)]
        job = request(FIELDS, rows, text=TEXT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.solve, f"writer-{index}", job, library=library) for index in range(2)]
            results = [job.result() for job in jobs]
        first, second = [result.pop("knowledge") for result in results]
        self.assertEqual(sorted([first["reused"], second["reused"]]), [False, True])
        self.assertEqual(first["entry"], second["entry"])
        self.assertTrue(all(result["groups"] == oracle(rows) for result in results))
        self.assertFalse(pending.exists())
        self.assertEqual(len(list(library.glob("*.json"))), 1)

        source = self.write("reserved-path-request", job)
        self.run_native("reserved-output", "record-solve", source, output=library / ".record-method.pending",
                        inputs=(source,), reject=True, trailing=("--library", library.as_posix() + "/"))
        self.assertFalse(pending.exists())

    def test_precedence_group_order_and_aggregate_modes(self):
        data = [(5, 2, 1, False), (3, 7, 8, True), (5, 4, 4, True), (1, -2, -3, False)]
        for label, clauses, groups in (
            ("precedence", "Group by desk; Return count; Keep records where active is true or actual < 0 and not actual < target",
             [[3, 1], [5, 1], [1, 1]]),
            ("sum-only", "Return sum actual; Group by desk", [[5, 6], [3, 7], [1, -2]]),
            ("same-slot", "Group by desk; Return sum desk and count", [[5, 2, 10], [3, 1, 3], [1, 1, 1]]),
        ):
            with self.subTest(case=label):
                reply = self.solve(label, request(FIELDS, data, text=clauses))
                self.assert_exact(reply["groups"], groups, label)
                self.assert_export(label, reply["source"], [(input_rows(FIELDS, data), groups), ([], [])])

    def test_arithmetic_construct_verify_and_transfer(self):
        text = ("Keep records where actual-target*2+5 >= 10 and "
                "not (active is false and (actual-target)*(actual-target) < 100). "
                "Group by desk. Return count and sum actual per group.")
        reworded = ("Return sum units and count; Group by region; Select records where "
                    "units - (quota * 2) + 5 is at least 10 and "
                    "not (ready equals false and ((units - quota) * (units - quota)) is below 100)")
        rows = [(2, 9, 2, True), (3, 8, 2, True), (3, 9, 2, False), (1, 13, 2, False), (2, 5, 0, True)]
        held_out = [(8, -3, -4, True), (4, -4, -5, False), (6, 0, -5, True), (8, 6, 0, True)]

        def expected(data):
            picked = [(group, actual) for group, actual, target, active in data
                      if actual - target * 2 + 5 >= 10 and (active or (actual - target) ** 2 >= 100)]
            keys = dict.fromkeys(group for group, _ in picked)
            totals = [[amount for group, amount in picked if group == key] for key in keys]
            return [[key, len(values), sum(values)] for key, values in zip(keys, totals, strict=True)]

        library = self.directory / "library"
        library.mkdir()
        first = self.solve("arithmetic", request(FIELDS, rows, text=text), library=library)
        self.assertEqual(first["groups"], expected(rows))
        self.assertEqual(first["binding"], list(FIELDS))
        self.assertEqual(first["method"]["schemaVersion"], 2)
        self.assertIs(first["knowledge"]["reused"], False)
        second = self.solve("arithmetic-transfer", request(RENAMED, held_out, text=reworded), library=library)
        self.assert_exact(second["knowledge"], {"reused": True, "entry": first["knowledge"]["entry"]}, "arithmetic reuse")
        self.assertEqual(second["method"], first["method"])
        self.assertEqual(second["binding"], list(RENAMED))
        self.assertEqual(second["groups"], expected(held_out))
        self.assertEqual("groups = {}" in second["source"], second["knowledge"]["entry"]["strategy"] == "hash")
        self.assert_export("arithmetic-export", second["source"],
                           [(input_rows(RENAMED, sample), expected(sample)) for sample in (rows, held_out, [])])
        explicit = self.solve("arithmetic-explicit", request(RENAMED, held_out, method=first["method"], binding=list(RENAMED)))
        self.assertEqual(explicit["groups"], expected(held_out))

    def test_computed_group_and_sum_transfer(self):
        text = ("Group by desk * 10 + target. Return count and sum (actual - target) per group. "
                "Keep records where active is true.")
        reworded = ("Select records where ready equals true; Return sum units-quota and count; "
                    "Group by (region*10)+quota")
        rows = [(1, 25, 10, True), (2, -3, 0, True), (-1, 1, 2, True), (3, 1, 0, False)]
        transfer_rows = [(3, 8, 0, False), (-1, -2, 2, True), (0, 10, 0, True), (-2, 15, 12, True)]

        def expected(data):
            picked = [(desk * 10 + target, actual - target) for desk, actual, target, active in data if active]
            keys = dict.fromkeys(key for key, _ in picked)
            partitions = [[value for key, value in picked if key == group] for group in keys]
            return [[key, len(values), sum(values)] for key, values in zip(keys, partitions, strict=True)]

        library = self.directory / "library"
        library.mkdir()
        first = self.solve("computed", request(FIELDS, rows, text=text), library=library)
        self.assert_exact(first["groups"], expected(rows), "computed aggregates")
        method = first["method"]
        self.assertEqual(method["schemaVersion"], 3)
        self.assertEqual(first["binding"], ["desk", "target", "actual", "active"])
        self.assertIs(first["knowledge"]["reused"], False)
        second = self.solve("computed-transfer", request(RENAMED, transfer_rows, text=reworded), library=library)
        self.assertEqual(second["method"], method)
        self.assert_exact(second["knowledge"], {"reused": True, "entry": first["knowledge"]["entry"]}, "computed reuse")
        self.assert_exact(second["groups"], expected(transfer_rows), "computed transfer")
        self.assertEqual(second["binding"], ["region", "quota", "units", "ready"])
        self.assert_export("computed-export", second["source"],
                           [(input_rows(RENAMED, sample), expected(sample)) for sample in (rows, transfer_rows, [])])
        explicit = self.solve("computed-explicit", request(RENAMED, transfer_rows, method=method, binding=second["binding"]))
        self.assert_exact(explicit["groups"], expected(transfer_rows), "computed method document")
        for name, overrides in (
            ("empty-key", {"group": []}), ("old-key-shape", {"group": 0}),
            ("boolean-key", {"group": [1000006]}), ("bad-slot", {"sum": [1000018]}),
            ("incomplete-sum", {"sum": [1000005, 1000028]}),
            ("overflowing-total", {"sum": [1000005, 1000000, 1000028 + 2, 1000000, 1000028 + 2, 10, 1000028 + 2]}),
        ):
            self.solve(name, request(RENAMED, [], method={**method, **overrides}, binding=second["binding"]), reject=True)

    def test_computed_aggregate_capacity_and_integer_precision(self):
        rows = [(1, 1000000, 1, True)] * 2047 + [(2, -999999, 1, False)]
        text = ("Group by actual*1000000*10000 + desk. "
                "Return sum actual*1000000*1000 + target per group.")
        expected = [[10000000000000001, 2047000000000002047], [-9999989999999998, -999998999999999]]
        result = self.solve("wide-aggregates", request(FIELDS, rows, text=text))
        self.assert_exact(result["groups"], expected, "wide group totals")
        self.assert_export("wide-aggregates-export", result["source"], [(input_rows(FIELDS, rows), expected), ([], [])])
        count = self.solve("computed-count", request(FIELDS, rows[:1], text="Group by desk + 1; Return count"))
        self.assertEqual(count["method"]["sum"], [])
        self.assert_exact(count["groups"], [[2, 1]], "computed count without sum")
        for name, bad in (
            ("boolean-group", "Group by active; Return sum actual - target"),
            ("boolean-sum", "Group by desk; Return sum (actual > target)"),
            ("overflowing-key", "Group by actual*1000000*1000000*10; Return count"),
            ("overflowing-total", "Group by desk; Return sum actual*1000000*1000000"),
        ):
            self.solve(name, request(FIELDS, [], text=bad), reject=True)

    def test_division_and_modulo_transfer(self):
        text = ("Group by actual / 3 * 2 + target % -3. Return count and sum (actual % 3 - target / -4). "
                "Keep records where actual % -5 != 0.")
        rewritten = ("Select records where units%-5 is not 0; Return sum (units % 3 - quota / -4) and count; "
                     "Group by ((units / 3) * 2) + (quota % -3)")
        rows = [(1, value, target, True) for value in (-11, -7, -6, -5, -1, 0, 1, 6, 7, 11)
                for target in (-8, -7, 0, 7, 8)]
        held_out = [(2, value, target, False) for value, target in ((-13, 17), (13, -17), (-12, -12), (12, 12))]

        def expected(data):
            partitions = {}
            for _, actual, target, _ in data:
                if actual % -5:
                    key = actual // 3 * 2 + target % -3
                    partitions.setdefault(key, []).append(actual % 3 - target // -4)
            return [[key, len(values), sum(values)] for key, values in partitions.items()]

        library = self.directory / "library"
        library.mkdir()
        first = self.solve("division", request(FIELDS, rows, text=text), library=library)
        self.assert_exact(first["groups"], expected(rows), "signed division and modulo")
        self.assertEqual(first["method"]["schemaVersion"], 4)
        self.assertIs(first["knowledge"]["reused"], False)
        second = self.solve("division-transfer", request(RENAMED, held_out, text=rewritten), library=library)
        self.assertEqual(second["method"], first["method"])
        self.assert_exact(second["knowledge"], {"reused": True, "entry": first["knowledge"]["entry"]}, "division reuse")
        self.assert_exact(second["groups"], expected(held_out), "division transfer")
        self.assert_export("division-export", second["source"],
                           [(input_rows(RENAMED, sample), expected(sample)) for sample in (rows, held_out, [])])
        explicit_request = request(RENAMED, held_out, method=second["method"], binding=second["binding"])
        explicit = self.solve("division-explicit", explicit_request)
        self.assert_exact(explicit["groups"], expected(held_out), "explicit v4 method")
        self.solve("division-old-version", {**explicit_request, "method": {**second["method"], "schemaVersion": 3}}, reject=True)
        for opcode in (1000031, 1000032):
            method = {**second["method"], "group": [1000003, 2, 2, 1000029, opcode]}
            self.solve(f"division-zero-method-{opcode}", {**explicit_request, "method": method}, reject=True)

    def test_divisor_bounds_and_exact_wide_arithmetic(self):
        text = ("Group by (actual * 1000000 * 1000000 + desk) / (target + 1000000 + 1). "
                "Return sum actual % (target - 1000000 - 1)")
        rows = [(1, 1000000, -1000000, True), (-1, -1000000, -1000000, True),
                (1, 1000000, 1000000, False), (-1, -1000000, 1000000, False)]
        expected = [[(actual * 10**12 + desk) // (target + 1000001), actual % (target - 1000001)]
                    for desk, actual, target, _ in rows]
        result = self.solve("division-wide", request(FIELDS, rows, text=text))
        self.assert_exact(result["groups"], expected, "wide quotient and remainder")
        self.assert_export("division-wide-export", result["source"], [(input_rows(FIELDS, rows), expected)])
        reduced = self.solve("division-reduces-bound", request(FIELDS, rows[:1], text=
                             "Group by desk; Return sum actual*1000000*1000000 / 1000000"))
        self.assert_exact(reduced["groups"], [[1, 10**12]], "division reduces total bound")
        positive = "(target + 1000000 + 2)"
        nested = self.solve("division-nested", request(FIELDS, rows, text=
                            f"Group by actual / (-1 / {positive}); Return count"))
        self.assert_exact(nested["groups"], [[-1000000, 2], [1000000, 2]], "negative floor proves nonzero")
        max_long = "((((922 * 10000 + 3372) * 10000 + 368) * 10000 + 5477) * 10000 + 5807)"
        limit_rows = rows[:1] * 2048
        limit = self.solve("division-total-limit", request(FIELDS, limit_rows, text=
                           f"Group by {max_long}; Return sum {max_long} / 2048"))
        maximum = 2**63 - 1
        expected_limit = [[maximum, (maximum // 2048) * 2048]]
        self.assert_exact(limit["groups"], expected_limit, "exact 64-bit endpoints")
        self.assert_export("division-total-limit-export", limit["source"], [(input_rows(FIELDS, limit_rows), expected_limit)])
        for index, requirement in enumerate((
            "Group by actual / 0; Return count",
            "Group by desk; Return sum actual % (target + 1000000)",
            "Group by desk; Return count; Keep records where active is false and actual / target > 0",
            "Group by desk; Return sum actual / active",
            "Group by desk; Return sum actual * 1000000 * 1000000 / -1",
            "Group by actual * 1000000 * 1000000 * 10 / 10; Return count",
            f"Group by actual / ((-1 / {positive}) + 1); Return count",
            f"Group by actual / ({positive} % 3); Return count",
            f"Group by desk; Return sum (0 - {max_long}) / 2048",
        )):
            self.solve(f"divisor-rejected-{index}", request(FIELDS, [], text=requirement), reject=True)

    def test_guarded_aggregates_and_method_reuse(self):
        text = ("Group by actual / target; Return count and sum actual % target; "
                "Keep records where not (target == 0) and (active or actual / target > 0)")
        rewritten = ("Select records where not (quota equals 0) and (ready or units / quota > 0). "
                     "Return sum units % quota and count. Group by units / quota")
        rows = [(1, value, target, active) for value in (-7, 0, 7) for target in (-3, 0, 3)
                for active in (False, True)]
        held_out = [(5, 1000000, 1, True), (2, -1000000, -1, False), (3, 10, 0, True), (1, -8, 3, False)]

        def expected(data):
            partitions = {}
            for _, actual, target, active in data:
                if target and (active or actual // target > 0):
                    partitions.setdefault(actual // target, []).append(actual % target)
            return [[key, len(values), sum(values)] for key, values in partitions.items()]

        library = self.directory / "library"
        library.mkdir()
        first = self.solve("guarded-learn", request(FIELDS, rows, text=text), library=library)
        self.assertEqual(first["method"]["schemaVersion"], 5)
        self.assertIs(first["knowledge"]["reused"], False)
        self.assert_exact(first["groups"], expected(rows), "guarded division and modulo")
        entry = first["knowledge"]["entry"]
        path = library / f"{entry['key']}.json"
        saved = path.read_bytes()
        second = self.solve("guarded-transfer", request(RENAMED, held_out, text=rewritten), library=library)
        self.assert_exact(second["method"], first["method"], "guarded transferred structure")
        self.assert_exact(second["knowledge"], {"reused": True, "entry": entry}, "guarded library reuse")
        self.assertEqual(path.read_bytes(), saved)
        self.assert_exact(second["groups"], expected(held_out), "guarded transferred output")
        explicit = request(RENAMED, held_out, method=second["method"], binding=second["binding"])
        self.assert_exact(self.solve("guarded-explicit", explicit)["groups"], expected(held_out), "explicit v5 method")
        self.solve("guarded-v4-rejects", {**explicit, "rows": [], "method": {**second["method"], "schemaVersion": 4}}, reject=True)
        self.assert_export("guarded-export", second["source"],
                           [(input_rows(RENAMED, sample), expected(sample)) for sample in (rows, held_out, [])])

    def test_guarded_branch_paths_and_bounds(self):
        rows = [(1, 7, 0, True), (2, 7, 3, False), (3, -7, 3, True), (4, -7, -3, False), (5, 7, -3, False)]
        prefix = "Group by desk; Return count; Keep records where "
        library = self.directory / "library"
        library.mkdir()
        cases = (
            ("target != 0 and actual / target > 0", [[2, 1], [4, 1]]),
            ("0 == target or actual / target > 0", [[1, 1], [2, 1], [4, 1]]),
            ("(target == 0 or actual / target > 0) and (active or target != 0)", [[1, 1], [2, 1], [4, 1]]),
            ("(target < 0 or 0 < target) and actual % (target * target) != 0", [[2, 1], [3, 1], [4, 1], [5, 1]]),
            ("not (target != 0 and actual / target > 0)", [[1, 1], [3, 1], [5, 1]]),
            ("(target != 0 and actual / target > 0) == false", [[1, 1], [3, 1], [5, 1]]),
            ("false and actual / 0 > 0", []),
        )
        for index, (predicate, expected) in enumerate(cases):
            with self.subTest(predicate=predicate):
                result = self.solve(f"guarded-branch-{index}", request(FIELDS, rows, text=prefix + predicate), library=library)
                self.assertEqual(result["method"]["schemaVersion"], 5)
                self.assert_exact(result["groups"], expected, "short circuit output")
                self.assert_export(f"guarded-branch-export-{index}", result["source"], [(input_rows(FIELDS, rows), expected)])
        eliminated = self.solve("guarded-unreachable-aggregates", request(FIELDS, rows, text=
                                "Group by actual / 0; Return sum actual % 0; Keep records where false"), library=library)
        self.assertEqual(eliminated["method"]["schemaVersion"], 5)
        self.assert_exact(eliminated["groups"], [], "unreachable aggregate arithmetic")
        self.assert_export("guarded-unreachable-export", eliminated["source"], [(input_rows(FIELDS, rows), [])])
        narrowed = self.solve("guarded-shifted", request(FIELDS, rows, text=
                              "Group by actual / (target - 1); Return sum actual % (target - 1); Keep records where 1 < target"))
        self.assert_exact(narrowed["groups"], [[3, 1], [-4, 1]], "shifted divisor from field bound")
        limit_rows = [(0, 4503, 1, True)] * 2048
        bounded = self.solve("guarded-full-capacity", request(FIELDS, limit_rows, text=
                             "Group by desk; Return sum actual * 1000000 * 1000000 / target; "
                             "Keep records where actual >= -4503 and actual <= 4503 and target >= 1"))
        self.assert_exact(bounded["groups"], [[0, 4503 * 10**12 * 2048]], "filter narrows the full-capacity total bound")

    def test_guarded_unsafe_paths_reject_before_rows(self):
        prefix = "Group by desk; Return count; Keep records where "
        predicates = (
            "actual / target > 0 and target != 0",
            "target != 0 or actual / target > 0",
            "target == 0 and actual / target > 0",
            "(target != 0 or active) and actual / target > 0",
            "(target != 0 and actual / target > 0) or actual % target == 0",
            "target != 0 and actual / (target % 3) > 0",
            "target != 0 and actual / (target - target) > 0",
            "false and actual / active > 0",
        )
        aggregates = (
            "Group by actual / target; Return count; Keep records where target != 0 or active",
            "Group by desk; Return sum actual % target; Keep records where target != 0 or actual != 0",
            "Group by desk; Return sum actual * 1000000 * 1000000 / target; Keep records where target != 0",
            "Group by actual * 1000000 * 1000000 * 10 / target; Return count; Keep records where target != 0",
            "Group by actual / active; Return sum actual % 0; Keep records where false",
        )
        for index, text in enumerate([*(prefix + predicate for predicate in predicates), *aggregates]):
            with self.subTest(text=text):
                self.solve(f"guarded-unsafe-{index}", request(FIELDS, [], text=text), reject=True)

    def test_legacy_signed_literals_at_token_limit(self):
        conditions = ["(" * depth + "actual > -1" + ")" * depth for depth in [15] * 7 + [2]]
        prefix = "Group by desk; Return count; Keep records where "
        predicate = " and ".join(conditions) + "."
        rows = [(3, 0, 0, True), (1, -1, 0, True)]
        valid = self.solve("signed-limit", request(FIELDS, rows, text=prefix + predicate))
        self.assertEqual(valid["method"]["schemaVersion"], 1)
        self.assertEqual(valid["groups"], [[3, 1]])
        self.solve("signed-over-limit", request(FIELDS, rows, text=prefix + "not " + predicate), reject=True)

    def test_arithmetic_bounds_and_invalid_methods(self):
        rows = [(8, 1000000, 1000000, True), (9, -1000000, 1000000, False), (2, 0, 1000000, True)]
        text = "Group by desk; Return sum actual; Keep records where actual * target * 1000000 > -1"
        valid = self.solve("wide-arithmetic", request(FIELDS, rows, text=text))
        self.assertEqual(valid["groups"], [[8, 1000000], [2, 0]])
        self.assert_export("wide-export", valid["source"], [(input_rows(FIELDS, rows), [[8, 1000000], [2, 0]])])
        for index, predicate in enumerate(("active + 2 >= 1", "actual * target * 1000000 * 10 > 0",
                                           "actual + target", "actual - 1 < 0 < target", "(actual - target) and active")):
            self.solve(f"invalid-arithmetic-{index}", request(FIELDS, [], text=
                       f"Group by desk; Return count; Keep records where {predicate}"), reject=True)
        method = valid["method"]
        code = method["predicate"]
        for index, invalid in enumerate(({**method, "schemaVersion": 1}, {**method, "predicate": code[:-1]},
                                        {**method, "predicate": code + [0]}, {**method, "predicate": [1000019]},
                                        {**method, "predicate": code[:-1] + [1000031]})):
            self.solve(f"invalid-arithmetic-method-{index}",
                       request(FIELDS, [], method=invalid, binding=valid["binding"]), reject=True)

    def test_bounds_validate_even_eliminated_rows(self):
        full = [(7, 1000000, 0, True)] * 2048
        reply = self.solve("max-sum", request(FIELDS, full, text=TEXT))
        self.assert_exact(reply["groups"], [[7, 2048, 2048000000]], "full capacity")
        bad = [
            input_rows(FIELDS, [(1, 0, 2, 0)]),
            input_rows(FIELDS, [(1, True, 2, True)]),
            input_rows(FIELDS, [(1, -1000001, 2, True)]),
            [dict(desk=1, actual=0, target=0, bogus=True)],
            input_rows(FIELDS, full + [full[0]]),
        ]
        for index, rows in enumerate(bad):
            self.solve(f"invalid-rows-{index}", {**request(FIELDS, [], text=TEXT), "rows": rows}, reject=True)
        self.assert_export("bad-export-input", reply["source"], [(input_rows(FIELDS, full), [[7, 2048, 2048000000]])], rejected=bad)

    def test_rejects_invalid_requirements_and_corrupt_methods(self):
        template = request(FIELDS, [], text=TEXT)
        result = self.solve("valid", template)
        reused = request(FIELDS, [], method=result["method"], binding=result["binding"])
        for index, text in enumerate(("Group by active; Return count", "Group by desk; Return sum active",
                                      "Group by desk; Return count; Keep records where active > false",
                                      "Group by desk; Return count; Keep records where actual == true",
                                      "Group by desk; Return count; Keep records where actual > missing",
                                      "Group by desk; Return count; Keep records where actual > -1000001",
                                      "Group by desk; Return count; Keep records where not (actual > 0")):
            self.solve(f"invalid-text-{index}", {**template, "text": text}, reject=True)
        for index, overrides in enumerate(({"predicate": [6]}, {"predicate": [0, 1000004, 1000019]},
                                           {"predicate": [0, 1000004, 1000006]}, {"sum": 3},
                                           {"count": 1}, {"types": [0, 0, 0, 1, 0]})):
            self.solve(f"invalid-method-{index}", {**reused, "method": {**result["method"], **overrides}}, reject=True)
        for index, binding in enumerate((["desk", "active", "target", "actual"], ["desk", "desk", "target", "active"],
                                         ["desk", "actual", "unknown", "active"])):
            self.solve(f"invalid-binding-{index}", {**reused, "binding": binding}, reject=True)
        invalid_schema = [{"name": "unsafe\"", "type": "integer"}]
        self.solve("invalid-schema", {**template, "schema": invalid_schema, "text": "Group by desk; Return count"}, reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run with Python -I -B")
    RecordProgramTests.exe = args.exe.resolve(strict=True)
    print(f"Verified executable identity: {hashlib.sha256(RecordProgramTests.exe.read_bytes()).hexdigest()}", flush=True)
    scratch = graph.ROOT / "_scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="record-program-", dir=scratch) as directory:
        RecordProgramTests.root = Path(directory)
        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(RecordProgramTests))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
