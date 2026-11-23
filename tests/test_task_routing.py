"""Verify task routing and offline publication with Python -I -B and an existing --exe."""

import argparse
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest


def load_sibling(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


methods = load_sibling("test_requirement_methods")
prefix = load_sibling("test_list_prefix_induction")
scale = load_sibling("test_requirement_scale")
expression = methods.legacy
occurrence = prefix.occurrence
lists = occurrence.legacy
ROOT = methods.ROOT
EVIDENCE = ROOT / "build/evidence"
COURSE = methods.FROZEN_CONFIG
PYTHON = Path(sys.executable).resolve()
EXPORT_VERIFIER = ROOT / "scripts/verify_requirement_export.py"
VERIFY_EXPORT = ("--verify-export", PYTHON, EXPORT_VERIFIER)
LIST_CHECKPOINT = EVIDENCE / "runs/list-learning-active/student.json"
LIST_METHOD = EVIDENCE / "runs/list-prefix-induction/induced.json"
METHOD_CHECKPOINT = EVIDENCE / "requirement-method-learning-v2/student.json"
VALUES = [7, -3, 4, 7, 0, -3, 4, 9, 7, 0, 4, 9]
PREFIX_CLAUSES = ["Retain each value at its third occurrence", "Return the ordered list",
                  "At most 66 input items", "Allow 768 workspace bytes", "Use Python"]
LIST_TEXT = ". ".join(["Input integer list", *PREFIX_CLAUSES])
EXPR_TEXT = "sum of the supplied list"
PUBLISHED_TASK = ("energy of square every item in values",
                  expression.expression(13, expression.expression(10, expression.expression(10, expression.VALUES))))
OMITTED = object()


class TaskRoutingTests(unittest.TestCase):
    assert_exact = lists.ListLearningTests.assert_exact
    assert_accounting = methods.RequirementMethodsTests.assert_accounting
    assert_behavior = methods.RequirementMethodsTests.assert_behavior

    @classmethod
    def setUpClass(cls):
        cls.documents = cls.directory / "documents"
        cls.snapshots = cls.directory / "snapshots"
        cls.documents.mkdir()
        cls.snapshots.mkdir()
        cls.course = expression.load_json(COURSE)
        cls.base_source, cls.lessons = methods.read_config(cls.course)
        cls.base = cls.copy_snapshot(cls.base_source, "expression-v1.json")
        cls.v2 = cls.copy_snapshot(METHOD_CHECKPOINT, "expression-v2.json")
        cls.list_checkpoint = cls.copy_snapshot(LIST_CHECKPOINT, "list.json")
        cls.list_method = cls.copy_snapshot(LIST_METHOD, "list-method-v3.json")
        cls.list_knowledge = lists.load_json(cls.list_checkpoint)
        cls.missing = cls.snapshots / "missing.json"

    @classmethod
    def copy_snapshot(cls, source, name):
        return Path(shutil.copyfile(source, cls.snapshots / name))

    def write(self, name, document):
        path = self.documents / f"{name}.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
        return path

    def run_native(self, label, command, *arguments, output, inputs=(), cwd=None, reject=False, trailing=()):
        argv = [str(self.exe), command, *map(str, (*arguments, output, *trailing))]
        cwd = self.directory if cwd is None else cwd
        previous = {path: path.read_bytes() for path in inputs if path.is_file()}
        existing = output.read_bytes() if reject and output.is_file() else None
        if existing is None:
            self.assertFalse(output.exists(), str(output))
        log = self.directory / f"{label}.log"
        log.write_text(f"cwd={cwd}\nargv={json.dumps(argv)}\n", encoding="utf-8")
        timeout = {"requirement-method-publish": 150, "requirement-method-extend": 270}.get(command, 60)
        child = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace",
                               timeout=timeout, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with log.open("a", encoding="utf-8") as stream:
            stream.write(f"returncode={child.returncode}\nstdout:\n{child.stdout}\nstderr:\n{child.stderr}\n")
        diagnostics = f"{label}\n{child.stdout}\n{child.stderr}"
        self.assertNotIn("memory leak detected", diagnostics.casefold(), diagnostics)
        for path, data in previous.items():
            self.assertEqual(path.read_bytes(), data, f"{label}: changed input {path}")
        self.assertEqual(child.returncode, 1 if reject else 0, diagnostics)
        if reject:
            self.assertIn("ERROR:", diagnostics)
            if existing is None:
                self.assertFalse(output.exists(), f"{label}: failed command wrote {output}")
            else:
                self.assertEqual(output.read_bytes(), existing, f"{label}: changed existing output")
            if command in {"requirement-method-publish", "requirement-method-extend"}:
                self.assertFalse(list(output.parent.glob(".requirement-index-*")), f"{label}: index staging directory leaked")
                self.assertNotIn("Requirement methods verified and published", child.stdout)
                self.assertFalse(any(line.startswith("SHA-256:") for line in child.stdout.splitlines()), diagnostics)
        else:
            self.assertTrue(output.is_file() and output.stat().st_size > 0, diagnostics)
        return child.stdout

    def modules(self, label, list_checkpoint, expression_checkpoint, method=None, *, expression_sha256=OMITTED):
        def relative(path):
            return path.relative_to(self.directory).as_posix()

        document = {"schemaVersion": 1, "listCheckpoint": relative(list_checkpoint),
                    "expressionCheckpoint": relative(expression_checkpoint)}
        if method is not None:
            document["listMethod"] = relative(method)
        if expression_sha256 is not OMITTED:
            document["expressionSha256"] = expression_sha256
        return self.write(f"{label}-modules", document)

    def solve_task(self, label, request, list_checkpoint, expression_checkpoint, method=None, *,
                   expression_sha256=OMITTED, reject=False):
        modules = self.modules(label, list_checkpoint, expression_checkpoint, method, expression_sha256=expression_sha256)
        output = self.documents / f"{label}-routed.json"
        snapshots = [p for p in (list_checkpoint, expression_checkpoint, method) if p is not None]
        self.run_native(label, "task-solve", modules, request, output=output,
                        inputs=(modules, request, *snapshots), reject=reject)
        if not reject:
            return expression.load_json(output)

    def route(self, label, request, *, module, list_checkpoint=None, expression_checkpoint=None,
              method=None, legacy_method=None):
        list_checkpoint = list_checkpoint or self.missing
        expression_checkpoint = expression_checkpoint or self.missing
        routed = self.write(f"{label}-request", {"schemaVersion": 1, **request})
        reply = self.solve_task(label, routed, list_checkpoint, expression_checkpoint, method)
        old_output = self.documents / f"{label}-legacy.json"
        if module == "list":
            old_request = self.write(f"{label}-legacy-request", request)
            trailing = () if legacy_method is None else (legacy_method,)
            self.run_native(f"{label}-legacy", "list-solve", list_checkpoint, old_request, output=old_output,
                            inputs=(list_checkpoint, old_request, *trailing), trailing=trailing)
        else:
            self.run_native(f"{label}-legacy", "requirement-generate", expression_checkpoint, routed,
                            output=old_output, inputs=(expression_checkpoint, routed))
        old = expression.load_json(old_output)
        self.assert_exact(reply, {"schemaVersion": 1, "module": module, "result": old}, label)
        return old

    def pipeline(self, label, text, values, *, checkpoint=None, method=None):
        request = self.write(f"{label}-request", {"schemaVersion": 1, "text": text, "values": values})
        return self.solve_task(label, request, self.list_checkpoint, checkpoint or self.base, method)

    def assert_pipeline_failure(self, reply, stage, status, *, detail=None):
        actual_detail = reply["result"]["detail"]
        self.assertIs(type(actual_detail), str)
        self.assertTrue(actual_detail.strip())
        expected = {"schemaVersion": 1, "architecture": "list-expression-pipeline-v1", "status": status,
                    "stage": stage, "detail": actual_detail if detail is None else detail, "key": "", "source": ""}
        self.assert_exact(reply, {"schemaVersion": 1, "module": "pipeline", "result": expected}, stage)

    def pipeline_function(self, source, plan, tree):
        def postorder(node):
            for child in node[1:]:
                yield from postorder(child)
            yield node

        self.assertIs(type(source), str)
        self.assertLessEqual(len(source), 28000)
        program = ast.parse(source, filename="<generated-pipeline>")
        self.assertEqual([type(node) for node in program.body], [ast.FunctionDef] * 3)
        select, calculate, solve = program.body
        self.assertEqual([select.name, calculate.name, solve.name], ["_select", "_calculate", "solve"])
        self.assertEqual(ast.dump(solve), ast.dump(ast.parse(
            "def solve(values):\n    return _calculate(_select(values))").body[0]))
        old_selector = prefix.python_ast(ast.unparse(select).replace("def _select(", "def solve(", 1), plan).body[0]
        old_selector.name = "_select"
        self.assertEqual(ast.dump(select), ast.dump(old_selector))

        nodes = list(postorder(tree))
        self.assertEqual(len(calculate.body), 2 + len(nodes) + sum(node[0] >= 0 for node in nodes))
        expected = ast.parse('def _calculate(values):\n'
                             '    if len(values) > 64:\n'
                             '        raise ValueError("Program list exceeds the item limit")').body[0]
        # The legacy validator checks the extracted assignments and return against the typed tree.
        unguarded = ast.parse("def solve(x,y,values):\n    pass")
        unchecked_body = unguarded.body[0].body
        unchecked_body.clear()
        statements = iter(calculate.body[1:-1])
        for index, node in enumerate(nodes):
            assignment = next(statements)
            unchecked_body.append(assignment)
            expected.body.append(assignment)
            if node[0] >= 0:
                name = f"n{index}"
                condition = (f"abs({name}) > {expression.LIMIT}" if expression.expression_type(node) == 0
                             else f"any(abs(v) > {expression.LIMIT} for v in {name})")
                expected.body.append(ast.parse(f'if {condition}:\n'
                                               '    raise ValueError("Program operation result out of range")').body[0])
                next(statements)
        unchecked_body.append(calculate.body[-1])
        expected.body.append(calculate.body[-1])
        self.assertEqual(ast.dump(calculate), ast.dump(expected))
        unguarded_source = ast.unparse(unguarded)
        self.assertEqual(ast.dump(ast.parse(unguarded_source)), ast.dump(unguarded))
        expression.restricted_function(unguarded_source, tree)

        allowed = {"type": type, "int": int, "list": list, "len": len, "ValueError": ValueError,
                   "enumerate": enumerate, "range": range, "bytearray": bytearray,
                   "abs": abs, "min": min, "max": max, "sum": sum, "any": any}
        namespace = {"__builtins__": allowed}
        exec(compile(program, "<validated-pipeline>", "exec"), namespace)
        return namespace["solve"]

    def assert_pipeline(self, reply, plan, tree, sample, *alternate_samples):
        def expected_value(values):
            selected = occurrence.execution(plan, values)["items"]
            return expression.execute(tree, None, None, selected)

        value = expected_value(sample)
        kind = expression.expression_type(tree)
        value_field = "scalar" if kind == 0 else "items"
        source = reply["result"]["source"]
        expected = {"schemaVersion": 1, "architecture": "list-expression-pipeline-v1", "status": 0,
                    "stage": "", "detail": "", "key": expression.key(tree), "source": source,
                    "value": {"type": kind, value_field: value}}
        self.assert_exact(reply, {"schemaVersion": 1, "module": "pipeline", "result": expected}, "pipeline result")
        solve = self.pipeline_function(source, plan, tree)
        for values in (sample, *alternate_samples):
            inputs = list(values)
            self.assert_exact(solve(inputs), expected_value(values), "generated pipeline result")
            self.assert_exact(inputs, values, "generated pipeline input")
        return solve

    def assert_expression(self, reply, status, tree, label):
        expression.fields(reply, expression.GENERATED_FIELDS, label)
        expression.schema(reply, label)
        self.assertEqual(reply["architecture"], "typed-compositional-program-v1", label)
        self.assert_accounting(reply, label)
        self.assert_exact(reply["status"], status, label)
        self.assertEqual(reply["key"], expression.key(tree), label)
        if status == 0:
            self.assertEqual(self.assert_behavior(reply["source"], tree, tree, label), len(expression.INPUTS), label)
        else:
            self.assertEqual(reply["source"], "", label)

    def assert_list(self, reply, plan, expected, validate_source, oracle, *, method_version=None):
        actual = reply["execution"]
        self.assertIs(type(actual["work"]), int)
        self.assertGreaterEqual(actual["work"], 0)
        fields = {"status": 0, "detail": "", "version": self.list_knowledge["version"], "plan": plan,
                  "execution": {"work": actual["work"], **expected}, "source": reply["source"]}
        if method_version is not None:
            fields["methodVersion"] = method_version
        self.assert_exact(reply, fields, "list result")
        tree = validate_source(reply["source"], plan)
        allowed = {"type": type, "int": int, "list": list, "len": len, "ValueError": ValueError,
                   "enumerate": enumerate, "range": range, "bytearray": bytearray}
        namespace = {"__builtins__": allowed}
        exec(compile(tree, "<validated-list-program>", "exec"), namespace)
        for values in (VALUES, [], [1023, -1024, 1023, 1023, -1024, -1024]):
            inputs = list(values)
            reference = oracle(plan, values)
            self.assert_exact(namespace["solve"](inputs), reference["count"] if plan["output"] else reference["items"],
                              "generated Python result")
            self.assert_exact(inputs, values, "generated Python input")

    def test_publish_offline_and_restore_expression_snapshots(self):
        published = self.snapshots / "published.rgi"
        self.publish("publish", COURSE, published, self.base_source)
        self.run_native("publish-existing", "requirement-method-publish", COURSE, output=published,
                        inputs=(COURSE, self.base_source, EXPORT_VERIFIER), cwd=ROOT,
                        trailing=VERIFY_EXPORT, reject=True)

        # An otherwise valid subset of the frozen course cannot pass the native fixed tasks.
        fewer_lessons = [lesson for lesson in self.lessons if lesson["pattern"] != "energy of {0}"]
        self.assertEqual(len(fewer_lessons), len(self.lessons) - 1)
        incomplete = self.write("incomplete-course", {**self.course, "lessons": fewer_lessons})
        self.run_native("publish-incomplete", "requirement-method-publish", incomplete,
                        output=self.snapshots / "incomplete.rgi", inputs=(incomplete, self.base_source, EXPORT_VERIFIER),
                        cwd=ROOT, trailing=VERIFY_EXPORT, reject=True)

        old_index = self.snapshots / "expression-v1.rgi"
        self.run_native("build-previous-index", "requirement-index-build", self.base, output=old_index, inputs=(self.base,))
        base_rules = methods.checkpoint(expression.load_json(self.base), 1)
        _, learned, counts = methods.learn(self.lessons)
        self.assertEqual(counts, methods.FROZEN_COUNTS)
        v2_rules = methods.checkpoint(expression.load_json(self.v2), 2)
        expr, values = expression.expression, expression.VALUES
        new_tasks = (
            PUBLISHED_TASK,
            ("energy of negative magnitudes of negate values", expr(13, expr(10, expr(11, expr(8, expr(8, values)))))),
        )
        previous_texts = {expression.normalize(text) for _, text, _, _ in methods.TASKS}
        previous_texts.update(text for text, _ in methods.demonstrations(learned))
        for index, (text, tree) in enumerate(new_tasks):
            self.assertNotIn(expression.normalize(text), previous_texts)
            self.assertEqual(methods.parse([*base_rules, *learned], text), (0, tree))
            self.assertEqual(methods.parse(v2_rules, text), (0, tree))
            self.assertEqual(methods.parse(base_rules, text), (1, None))
            for name, checkpoint, prediction in (("published", published, (0, tree)), ("v2", self.v2, (0, tree)),
                                                 ("rollback-json", self.base, (1, None)), ("rollback-index", old_index, (1, None)),
                                                 ("republished-read", published, (0, tree))):
                label = f"{name}-new-{index}"
                with self.subTest(case=label):
                    result = self.route(label, {"text": text}, module="expression", expression_checkpoint=checkpoint)
                    self.assert_expression(result, *prediction, label)

        plan = prefix.expected_plan(prefix.requirement(3, 3, 66, 768), 3)
        text, tree = new_tasks[0]
        for name, checkpoint, status in (("published", published, 0), ("v2", self.v2, 0),
                                         ("rollback-json", self.base, 1), ("rollback-index", old_index, 1),
                                         ("republished-read", published, 0)):
            with self.subTest(pipeline=name):
                result = self.pipeline(f"pipeline-{name}", f"{LIST_TEXT}; Then compute {text};", VALUES,
                                       checkpoint=checkpoint, method=self.list_method)
                if status == 0:
                    self.assert_pipeline(result, plan, tree, VALUES, [3, -2, 3, -2, -2, 3], [])
                else:
                    self.assert_pipeline_failure(result, "expression", status)

        old_tree = expr(13, values)
        for index, checkpoint in enumerate((self.base, old_index, published)):
            label = f"expression-list-word-{index}"
            result = self.route(label, {"text": EXPR_TEXT}, module="expression", expression_checkpoint=checkpoint,
                                method=self.missing)
            self.assert_expression(result, 0, old_tree, label)

    def test_publication_export_gate_fails_closed(self):
        trusted = self.directory / "trusted verifiers"
        trusted.mkdir()
        untrusted = self.directory / "untrusted publish cwd"
        untrusted.mkdir()
        config = self.write("publish-gate-course", {**self.course, "baseCheckpoint": self.base_source.as_posix()})

        def write_verifier(name, outcome):
            path = trusted / f"{name}.py"
            path.write_text(dedent(f'''\
                import hashlib
                from pathlib import Path
                import sys

                assert sys.flags.isolated and sys.flags.dont_write_bytecode
                assert Path.cwd() == Path(__file__).parent.parent / "untrusted publish cwd"
                exe, pending, digest = sys.argv[1:]
                exe, pending = Path(exe), Path(pending)
                assert exe.is_absolute() and exe.samefile({str(self.exe)!r})
                assert pending.is_absolute() and pending.suffix == ".rgi"
                assert pending.parent.name.startswith(".requirement-index-")
                assert pending.parent.parent == Path(__file__).parent.parent / "snapshots"
                data = pending.read_bytes()
                assert digest == hashlib.sha256(data).hexdigest()
                receipt = f"REQUIREMENT-EXPORT-V1 {{digest}} tasks=66 cases=424"
                ''') + outcome, encoding="utf-8")
            return path

        nonzero = write_verifier("nonzero", "print(receipt)\nsys.exit(7)\n")
        fake = write_verifier("fake", 'print(receipt.replace("cases=424", "cases=423"))\n')
        # Change the payload while preserving the header and size so the digest check rejects it.
        mutating = write_verifier("mutating", "pending.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))\nprint(receipt)\n")
        for label, verifier, error in (
            ("missing-flag", None, "--verify-export"),
            ("missing-script", trusted / "missing.py", "trusted export verifier"),
            ("nonzero", nonzero, "Independent export verification failed (exit 7)"),
            ("fake-receipt", fake, "Independent export verifier returned an invalid receipt"),
            ("changed-index", mutating, "Published requirement index SHA-256 mismatch"),
        ):
            with self.subTest(case=label):
                output = self.snapshots / f"publish-gate-{label}.rgi"
                trailing = () if verifier is None else ("--verify-export", PYTHON, verifier)
                inputs = (config, self.base_source) if verifier is None else (config, self.base_source, verifier)
                stdout = self.run_native(f"publish-gate-{label}", "requirement-method-publish", config,
                                         output=output, inputs=inputs, cwd=untrusted, trailing=trailing, reject=True)
                self.assertIn(error, stdout)

    def assert_index_version(self, data, version):
        self.assertEqual(data[:12], b"ZANRIDX1" + version.to_bytes(4, "little"))

    def publish(self, label, config, output, baseline):
        stdout = self.run_native(label, "requirement-method-publish", config, output=output,
                                 inputs=(config, baseline, EXPORT_VERIFIER), cwd=ROOT, trailing=VERIFY_EXPORT)
        data = output.read_bytes()
        self.assert_index_version(data, 2)
        digest = hashlib.sha256(data).hexdigest()
        lines = stdout.splitlines()
        self.assertIn("Requirement methods verified and published", lines)
        self.assertEqual([line for line in lines if line.startswith("SHA-256:")], [f"SHA-256: {digest}"])
        return digest

    def corrupt_bucket(self, name, data, anchor):
        entry = scale.HEADER.size + scale.slot_for(anchor) * scale.ENTRY.size
        offset, size, count, _, _ = scale.ENTRY.unpack_from(data, entry)
        self.assertGreater(count, 0, anchor)
        self.assertGreater(size, 0, anchor)
        self.assertGreaterEqual(offset, scale.PAYLOAD_START, anchor)
        self.assertLessEqual(offset + size, len(data), anchor)
        changed = bytearray(data)
        changed[offset + size - 1] ^= 1
        path = self.snapshots / f"{name}.rgi"
        path.write_bytes(changed)
        return path

    def test_strict_publication_requires_matching_v2_bytes(self):
        published = self.snapshots / "strict-published.rgi"
        digest = self.publish("strict-publish", COURSE, published, self.base_source)
        data = published.read_bytes()
        text, tree = PUBLISHED_TASK
        request = self.write("strict-expression-request", {"schemaVersion": 1, "text": text})
        pipeline = self.write("strict-pipeline-request", {"schemaVersion": 1,
                              "text": f"{LIST_TEXT}; Then compute {text}", "values": VALUES})

        def generate(label, checkpoint, expected_sha256, *, reject=False):
            output = self.documents / f"{label}-generated.json"
            self.run_native(label, "requirement-generate", checkpoint, request, output=output,
                            inputs=(checkpoint, request), trailing=("--published-sha256", expected_sha256), reject=reject)
            if not reject:
                return expression.load_json(output)

        def reject_strict(label, checkpoint, expected_sha256):
            with self.subTest(case=label, consumer="requirement-generate"):
                generate(f"strict-{label}-generate", checkpoint, expected_sha256, reject=True)
            with self.subTest(case=label, consumer="task-solve expression"):
                self.solve_task(f"strict-{label}-expression", request, self.missing, checkpoint,
                                expression_sha256=expected_sha256, reject=True)
            with self.subTest(case=label, consumer="task-solve pipeline"):
                self.solve_task(f"strict-{label}-pipeline", pipeline, self.list_checkpoint, checkpoint, self.list_method,
                                expression_sha256=expected_sha256, reject=True)

        generated = generate("strict-generate", published, digest)
        self.assert_expression(generated, 0, tree, "strict requirement-generate")
        reply = self.solve_task("strict-expression", request, self.missing, published, expression_sha256=digest)
        self.assert_exact(reply, {"schemaVersion": 1, "module": "expression", "result": generated}, "strict expression")
        spec = prefix.requirement(3, 3, 66, 768)
        reply = self.solve_task("strict-pipeline", pipeline, self.list_checkpoint, published, self.list_method,
                                expression_sha256=digest)
        self.assert_pipeline(reply, prefix.expected_plan(spec, 3), tree, VALUES, [3, -2, 3, -2, -2, 3], [])

        list_request = self.write("strict-list-request", {"schemaVersion": 1, "text": LIST_TEXT, "values": VALUES})
        reply = self.solve_task("strict-list", list_request, self.list_checkpoint, self.missing, expression_sha256=digest)
        self.assert_exact(reply, {"schemaVersion": 1, "module": "list", "result": reply["result"]}, "strict list")
        plan = prefix.expected_plan(spec, None)
        self.assert_list(reply["result"], plan, occurrence.execution(plan, VALUES), prefix.python_ast, occurrence.execution)
        for label, invalid in (("null", None), ("number", 123), ("empty", ""), ("short", digest[:-1]),
                               ("long", digest + "0"), ("uppercase", "A" + digest[1:]),
                               ("nonhex", "g" + digest[1:]), ("whitespace", digest + " ")):
            with self.subTest(invalid_expression_sha256=label):
                self.solve_task(f"strict-list-{label}", list_request, self.list_checkpoint, published,
                                expression_sha256=invalid, reject=True)

        old_index = self.snapshots / "strict-legacy.rgi"
        self.run_native("strict-build-legacy", "requirement-index-build", self.v2, output=old_index, inputs=(self.v2,))
        old_data = old_index.read_bytes()
        self.assert_index_version(old_data, 1)
        rollback = self.route("strict-legacy-ordinary", {"text": text}, module="expression",
                              expression_checkpoint=old_index)
        self.assert_expression(rollback, 0, tree, "ordinary v1 index")

        renamed = self.copy_snapshot(published, "strict-renamed.json")
        query_slots = {scale.slot_for(word) for word in expression.tokens(text)}
        self.assertIn(scale.slot_for("energy"), query_slots)
        self.assertNotIn(scale.slot_for("x"), query_slots)
        queried = self.corrupt_bucket("strict-queried-corruption", data, "energy")
        unqueried = self.corrupt_bucket("strict-unqueried-corruption", data, "x")

        wrong_digest = ("0" if digest[0] != "0" else "1") + digest[1:]
        for label, checkpoint, expected_sha256 in (
            ("wrong-digest", published, wrong_digest),
            ("legacy-index", old_index, hashlib.sha256(old_data).hexdigest()),
            ("base-json", self.base, hashlib.sha256(self.base.read_bytes()).hexdigest()),
            ("method-json", self.v2, hashlib.sha256(self.v2.read_bytes()).hexdigest()),
            ("wrong-extension", renamed, digest),
            ("queried-corruption", queried, digest),
            ("unqueried-corruption", unqueried, digest),
        ):
            reject_strict(label, checkpoint, expected_sha256)

        base_rules = methods.checkpoint(expression.load_json(self.base), 1)
        replacement_rules = [*base_rules, expression.rule("publication marker", -1)]
        replacement_base = self.write("strict-replacement-base", expression.checkpoint_document(replacement_rules))
        config = self.write("strict-replacement-course", {**self.course, "baseCheckpoint": replacement_base.as_posix()})
        replacement = self.snapshots / "strict-replacement.rgi"
        replacement_digest = self.publish("strict-publish-replacement", config, replacement, replacement_base)
        self.assertNotEqual(replacement_digest, digest)
        shutil.copyfile(replacement, published)
        reject_strict("replacement", published, digest)
        self.assert_expression(generate("strict-replacement-generate", published, replacement_digest), 0, tree,
                               "replacement with matching digest")

    def test_list_declarations_and_prefix_method_selection(self):
        spec = prefix.requirement(3, 3, 66, 768)
        self.assert_exact(lists.load_json(self.list_method), prefix.manifest(3), "v3 fixture")
        for index, declaration in ((0, "  InPuT\t INTEGER  list "), (2, "\tINPUT is AN  INTEGER LIST "),
                                   (5, " GIVEN  a LIST\tOf Integers ")):
            clauses = list(PREFIX_CLAUSES)
            clauses.insert(index, declaration)
            label = f"declaration-{index}"
            with self.subTest(case=label):
                result = self.route(label, {"text": ";\r\n".join(clauses), "values": VALUES}, module="list",
                                    list_checkpoint=self.list_checkpoint, method=self.list_method,
                                    legacy_method=self.list_method)
                plan = prefix.expected_plan(spec, 3)
                self.assert_list(result, plan, prefix.expected_execution(plan, VALUES, 3), prefix.python_ast,
                                 occurrence.execution, method_version=3)

        result = self.route("prefix-default", {"text": LIST_TEXT, "values": VALUES}, module="list",
                            list_checkpoint=self.list_checkpoint)
        plan = prefix.expected_plan(spec, None)
        self.assert_list(result, plan, occurrence.execution(plan, VALUES), prefix.python_ast, occurrence.execution)

        # A whole-list count uses its default solver even if listMethod names an unusable file.
        whole = {"text": "Keep values that occur exactly twice", "minimum": 2, "maximum": 2,
                 "maxItems": 66, "budget": 768, "counter": "scan", "output": "count"}
        result = self.route("whole-default", {"text": occurrence.frequency.request_text(whole), "values": VALUES},
                            module="list", list_checkpoint=self.list_checkpoint, method=self.missing)
        plan = occurrence.expected_plan(whole)
        self.assert_list(result, plan, occurrence.execution(plan, VALUES), prefix.python_ast, occurrence.execution)

    def test_goal_routes_typed_input_and_verifies_held_out_cases(self):
        modules = self.modules("goal", self.list_checkpoint, self.base)
        goal = {"schemaVersion": 4, "text": "sum of values", "input": {"values": [2, -3, 9]},
                "acceptance": [{"values": sample, "value": {"type": 0, "scalar": sum(sample)}}
                               for sample in ([], [-9, 1, 1], [4, 7])]}
        source = self.write("goal-request", goal)
        output = self.documents / "goal-response.json"
        self.run_native("goal", "task-solve", modules, source, output=output, inputs=(modules, source, self.base))
        reply = expression.load_json(output)
        self.assertEqual(reply["module"], "text-graph")
        self.assertEqual(reply["result"]["value"], {"type": 0, "scalar": 8})

        failing = self.write("goal-wrong", {**goal, "acceptance": [{"values": [-4], "value": {"type": 0, "scalar": 4}}]})
        mixed = self.write("goal-mixed", {**goal, "input": {**goal["input"], "rows": []}})
        for label, invalid in (("acceptance", failing), ("mixed-input", mixed)):
            self.run_native(f"goal-{label}", "task-solve", modules, invalid, reject=True,
                            output=self.documents / f"goal-{label}-rejected.json", inputs=(modules, invalid, self.base))

        raced = self.documents / "goal-raced-response.json"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        argv = [str(self.exe), "task-solve", str(modules), str(source), str(raced)]
        with subprocess.Popen(argv, cwd=self.directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags) as first, \
                subprocess.Popen(argv, cwd=self.directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags) as second:
            outcomes = [child.communicate(timeout=30) for child in (first, second)]
            self.assertEqual(sorted([first.returncode, second.returncode]), [0, 1], outcomes)
        self.assertEqual(expression.load_json(raced), reply)
        self.assertEqual(list(self.documents.glob(".task-response-*.pending")), [])

    def test_goal_language_routes_paraphrases_and_constrains_result_type(self):
        modules = self.modules("intent", self.list_checkpoint, self.base)
        samples = ([], [-9, 1, 1], [4, 7])
        for label, text, oracle in (
            ("sum", "Please, given a list of integers, find the sum of values", sum),
            ("question", "What is the sum of values?", sum),
            ("count", "How many integers are in values?", len),
        ):
            with self.subTest(label=label):
                request = {"schemaVersion": 4, "goalLanguage": "intent-v1",
                           "text": text + (" " if text.endswith("?") else ". ") + "Return an integer.",
                           "input": {"values": [2, -3, 9]},
                           "acceptance": [{"values": sample, "value": {"type": 0, "scalar": oracle(sample)}}
                                          for sample in samples]}
                source = self.write(f"intent-{label}", request)
                output = self.documents / f"intent-{label}-response.json"
                self.run_native(f"intent-{label}", "task-solve", modules, source, output=output, inputs=(source,))
                reply = expression.load_json(output)
                self.assertEqual(reply["module"], "text-graph")
                self.assertEqual(reply["result"]["value"], {"type": 0, "scalar": oracle([2, -3, 9])})

        def graph_result(label, text, expected):
            source = self.write(f"intent-{label}", {"schemaVersion": 4, "goalLanguage": "intent-v1", "text": text,
                                                    "input": {"values": [1, 1]}, "acceptance": expected})
            output = self.documents / f"intent-{label}-response.json"
            self.run_native(f"intent-{label}", "task-solve", modules, source, output=output, inputs=(source,))
            return expression.load_json(output)["result"]

        text = ("Given a list of integers, compute negate values as negatives; "
                "compute count of values as tally; Return the result")
        expected = [{"values": [3, -5], "value": {"type": 1, "items": [-3, 5]}}]
        self.assertEqual(graph_result("ambiguous", text, expected)["status"], 2)
        typed = graph_result("constrained", text + "; return a list of integers", expected)
        self.assertEqual(typed["value"], {"type": 1, "items": [-1, -1]})
        self.assertEqual(typed["stages"][-1]["values"], 0)
        self.assertEqual(graph_result("impossible-type", "sum of values; return a list of integers", expected)["status"], 1)

    def test_intent_v2_preserves_clause_sources_and_requests_clarification(self):
        modules = self.modules("goal-contract", self.list_checkpoint, self.base)
        goal = {"schemaVersion": 4, "goalLanguage": "intent-v2", "input": {"values": [2, -3, 9]}}
        acceptance = [{"values": [7, 4], "value": {"type": 0, "scalar": 11}}]

        def solve(label, text, **fields):
            source = self.write(f"contract-{label}", {**goal, "text": text, **fields})
            output = self.documents / f"contract-{label}-response.json"
            self.run_native(label, "task-solve", modules, source, output=output, inputs=(source,))
            return expression.load_json(output)["result"]

        def locations(text, sources):
            data = text.encode("utf-8")
            return [data[item["startByte"]:item["endByte"]].decode("utf-8") if "startByte" in item else item["path"]
                    for item in sources]

        variants = ("Return an integer.\r\n  Please, given a list of integers, calculate the sum of values?",
                    "What is the sum of values? Return an integer.")
        results = [solve(f"paraphrase-{i}", text, acceptance=acceptance) for i, text in enumerate(variants)]
        for text, result in zip(variants, results, strict=True):
            self.assertEqual(result["status"], 0)
            self.assertEqual(result["value"], {"type": 0, "scalar": sum(goal["input"]["values"])})
            contract = result["contract"]
            self.assertEqual(contract["domain"], "integer-list")
            self.assertEqual(contract["goal"]["text"], "sum of values")
            self.assertEqual(contract["input"], [{"path": "/input/values"}])
            self.assertEqual(contract["acceptance"], [{"path": "/acceptance/0"}])
            self.assertEqual(locations(text, contract["output"]["sources"]), ["Return an integer"])
            self.assertEqual(result["stages"][0]["sources"], contract["goal"]["sources"])
        self.assertEqual(results[0]["stages"][0]["key"], results[1]["stages"][0]["key"])
        merged_text = ("Keep every value. Return an integer. Return the count. "
                       "return an integer. For input [7, 4], expect 2.")
        merged = solve("merged-stage", merged_text)
        self.assertEqual(merged["value"], {"type": 0, "scalar": 3})
        self.assertEqual(locations(merged_text, merged["stages"][0]["sources"]), ["Keep every value", "Return the count"])
        self.assertEqual(locations(merged_text, merged["contract"]["output"]["sources"]),
                         ["Return an integer", "return an integer"])
        self.assertEqual(locations(merged_text, merged["contract"]["acceptance"]), ["For input [7, 4], expect 2"])

        def issue(label, text, kind, clause, origins, **fields):
            result = solve(label, text, **fields)
            self.assertEqual(result["source"], "")
            self.assertNotIn("stages", result)
            actual = result["clarification"]
            self.assertEqual((actual["kind"], actual["clause"]), (kind, clause))
            self.assertEqual(locations(text, actual["sources"]), origins)
            return result

        issue("missing-acceptance", "Sum of values", "missing", "acceptance", ["/acceptance"])
        empty = issue("empty-acceptance", "Sum of values", "missing", "acceptance", ["/acceptance"], acceptance=[])
        self.assertEqual(empty["status"], 1)
        issue("missing-input", "Sum of values", "missing", "input", ["/input/values"], input={}, acceptance=acceptance)
        issue("input-domain", "Sum of values", "conflict", "domain", ["Sum of values", "/input/schema"],
              input={"schema": [], "rows": []}, acceptance=acceptance)
        issue("conflicting-types", "Return an integer. Sum of values. Return a list of integers", "conflict", "output",
              ["Return a list of integers", "Return an integer"], acceptance=acceptance)
        issue("incompatible-type", "Return a list of integers. Sum of values", "conflict", "output",
              ["Sum of values", "Return a list of integers"], acceptance=acceptance)
        issue("duplicate-name", "Count of values as tally; Sum of values as tally", "conflict", "goal",
              ["Count of values as tally", "Sum of values as tally"], acceptance=acceptance)

        stem = "Given a list of integers, count of values as tally; Sum of values as total; "
        cases = [{"values": [7], "value": {"type": 0, "scalar": result}} for result in (1, 7)]
        diagnoses = [issue(f"ambiguous-{i}", stem + "Return the result", "ambiguous", "goal", ["Return the result"],
                           acceptance=[case]) for i, case in enumerate(cases)]
        self.assertEqual(diagnoses[0], diagnoses[1])
        self.assertEqual((diagnoses[0]["status"], diagnoses[0]["stage"]), (2, 2))
        explicit_text = stem + "Return result total"
        explicit = solve("explicit-total", explicit_text, acceptance=[cases[1]])
        self.assertEqual(explicit["value"], {"type": 0, "scalar": 8})
        contract = explicit["contract"]
        self.assertEqual(locations(explicit_text, contract["domainSources"]),
                         ["Given a list of integers, count of values as tally", "Sum of values as total"])
        self.assertEqual(contract["domainSource"], contract["domainSources"][0])
        issue("unmet-structured", stem + "Return result total", "unmet", "acceptance", ["/acceptance/0"], acceptance=[cases[0]])
        issue("unmet-text", stem + "Return result total; For input [7], expect 1", "unmet", "acceptance", ["For input [7], expect 1"])

        ordered_clauses = ["Please, given a list of integers, count of values as tally",
                           "THEN\tcompute sum of values as total", "then subtract result tally from result total"]
        sequence = " ,\t".join(ordered_clauses) + ". Return an integer. For input [7, 4], expect 9."
        explicit = "; ".join(ordered_clauses) + ". Return an integer. For input [7, 4], expect 9."
        sequenced = solve("inline-sequence", sequence)
        separated = solve("separated-sequence", explicit)
        self.assertEqual(sequenced["value"], {"type": 0, "scalar": 5})
        self.assertEqual(sequenced["source"], separated["source"])
        self.assertEqual(sequenced["contract"]["goal"]["text"], separated["contract"]["goal"]["text"])
        self.assertEqual([locations(sequence, row["sources"]) for row in sequenced["stages"]],
                         [[clause] for clause in ordered_clauses])
        second_stage = "then compute unknown quantity of values"
        unknown = issue("inline-unknown", ordered_clauses[0] + ", " + second_stage, "unresolved", "goal", [second_stage],
                        acceptance=acceptance)
        self.assertEqual(unknown["stage"], 1)
        dangling = ordered_clauses[0] + ", then"
        issue("inline-dangling", dangling, "invalid", "goal", [dangling], acceptance=acceptance)
        oversized = ", then ".join([ordered_clauses[0], *["sum of values"] * 7, "count of values"])
        budget = issue("inline-budget", oversized, "budget", "goal", ["then count of values"], acceptance=acceptance)
        self.assertEqual((budget["status"], budget["stage"]), (3, 8))

        conditional = "then if result tally is positive, then sum of values, otherwise count of values as answer"
        choice_text = f"{ordered_clauses[0]}, {conditional}. Return result answer"
        choice = solve("inline-conditional", choice_text, acceptance=acceptance)
        self.assertEqual((choice["status"], choice["value"]), (0, {"type": 0, "scalar": 8}))
        self.assertEqual(choice["stages"][1]["kind"], "conditional")
        self.assertEqual(locations(choice_text, choice["stages"][1]["sources"]), [conditional])
        prefixed_text = ("Given a list of integers, compute the if count of values is positive, "
                         "then sum of values, otherwise count of values")
        prefixed = solve("prefixed-conditional", prefixed_text, acceptance=acceptance)
        self.assertEqual((prefixed["status"], prefixed["value"]), (0, {"type": 0, "scalar": 8}))
        self.assertEqual(locations(prefixed_text, prefixed["stages"][0]["sources"]), [prefixed_text])
        inferred = solve("inferred-list-sequence", "Sum of values, then count of values. For input [7, 4], expect 2.")
        self.assertEqual((inferred["status"], inferred["value"]), (0, {"type": 0, "scalar": 3}))
        self.assertEqual(len(inferred["stages"]), 2)

    def test_goal_text_examples_share_structured_verification_without_selecting_a_graph(self):
        modules = self.modules("text-examples", self.list_checkpoint, self.base)
        goal = {"schemaVersion": 4, "goalLanguage": "intent-v1", "input": {"values": [2, -3, 9]}}

        def solve(label, text, **fields):
            source = self.write(f"text-examples-{label}", {**goal, "text": text, **fields})
            output = self.documents / f"text-examples-{label}-response.json"
            self.run_native(label, "task-solve", modules, source, output=output, inputs=(source, modules, self.base))
            return expression.load_json(output)

        for label, text, oracle, samples in (
            ("sum", "What is the sum of values? Return an integer.", sum, ([], [-1024, 1023], [4, 7])),
            ("list", "Given a list of integers, negate values. Return a list of integers.",
             lambda values: [-value for value in values], ([], [-1024, 1023], [2, 2, -3])),
        ):
            with self.subTest(label=label):
                def value(result):
                    if type(result) is int:
                        return {"type": 0, "scalar": result}
                    return {"type": 1, "items": result}

                structured = solve(label + "-structured", text,
                                   acceptance=[{"values": sample, "value": value(oracle(sample))} for sample in samples])
                examples = "\n".join(f"FOR INPUT {sample},\tExpect {oracle(sample)}." for sample in samples)
                inferred = solve(label + "-text", text + "\r\n" + examples)
                self.assert_exact(inferred, structured, label)
                self.assertEqual(inferred["result"]["value"], value(oracle(goal["input"]["values"])))

        # Only the total matches the sample's expected value. Both scalar bindings remain possible.
        ambiguous = solve("ambiguous", "Given a list of integers, count of values as tally; sum of values as total; "
                          "return the result; for input [7], expect 7")
        self.assertEqual((ambiguous["result"]["status"], ambiguous["result"]["stage"], ambiguous["result"]["source"]),
                         (2, 2, ""))

        full = solve("eight", "How many integers are in values? " + "; ".join(
            f"for input {[0] * size}, expect {size}" for size in range(8)))
        self.assertEqual(full["result"]["value"], {"type": 0, "scalar": 3})
        # Use a list stage to exercise the 2048-item bound with a short scalar expectation.
        large = ",".join(["1"] * 2048)
        text = f"Keep every value. Return the count. For input [{large}], expect 2048."
        reply = solve("max-items", text.ljust(8192))
        self.assertEqual(reply["result"]["value"], {"type": 0, "scalar": 3})

    def test_goal_text_examples_reject_invalid_or_unmet_acceptance(self):
        modules = self.modules("invalid-text-examples", self.list_checkpoint, self.base)
        goal = {"schemaVersion": 4, "goalLanguage": "intent-v1", "input": {"values": [8]}}
        stem = "What is the sum of values? "
        valid = "for input [-1], expect -1"
        cases = (
            ("wrong-result", stem + valid + "; for input [4], expect 8", {}, "acceptance scalar mismatch"),
            ("wrong-type", stem + "for input [4], expect [4]", {}, "acceptance result type mismatch"),
            ("wrong-list", "Keep every value. For input [1, 2], expect [2, 1]", {}, "acceptance list mismatch"),
            ("both", stem + valid, {"acceptance": []}, "either in text or in the acceptance field"),
            ("null-both", stem + valid, {"acceptance": None}, "either in text or in the acceptance field"),
            ("missing", stem, {}, "Missing field: acceptance"),
            ("legacy-missing", stem, {"goalLanguage": OMITTED}, "Missing field: acceptance"),
            ("leading-example", valid + "; " + stem, {}, "must follow the program clauses"),
            ("trailing-program", stem + valid + "; count of values", {}, "must be the last clauses"),
            ("trailing-constraint", stem + valid + "; return an integer", {}, "must be the last clauses"),
            ("record-example", "Summarize the records by region, report count; " + valid,
             {"input": {"schema": [], "rows": []}}, "Text examples require an integer list goal"),
            ("nine", stem + "; ".join([valid] * 9), {}, "at most eight goal examples"),
            ("text-length", (stem + valid).ljust(8193), {}, "Goal text must contain 1..8192 bytes"),
            ("input-count", stem + "for input [" + "0," * 2048 + "0], expect 0", {}, "exceeds 2048 items"),
            ("input-range", stem + "for input [1024], expect 0", {}, "integer out of range"),
            ("negative-range", stem + "for input [-1025], expect 0", {}, "integer out of range"),
            ("expected-range", stem + "for input [], expect -1000001", {}, "integer out of range"),
            ("overflow", stem + "for input [], expect " + "9" * 20, {}, "integer out of range"),
            ("malformed", stem + "for input [1,], expect 1", {}, "Expected a decimal integer"),
            ("missing-list", stem + "for input", {}, "Expected an integer list"),
            ("missing-expect", stem + "for input [1], require 1", {}, "Expected ', expect'"),
        )
        for label, text, changes, diagnostic in cases:
            with self.subTest(label=label):
                request = {key: value for key, value in {**goal, "text": text, **changes}.items() if value is not OMITTED}
                source = self.write(f"invalid-text-examples-{label}", request)
                logs = self.run_native(label, "task-solve", modules, source, reject=True, inputs=(source, modules, self.base),
                                       output=self.documents / f"invalid-text-examples-{label}-response.json")
                self.assertIn(diagnostic, logs)
        self.assertFalse(list(self.documents.glob(".task-response-*.pending")))

    def test_goal_result_type_guides_omitted_operand_recovery(self):
        rules = methods.checkpoint(expression.load_json(self.base), 1)
        rules.extend((expression.rule("combine {0}", 8, 1, (1,), 0),
                      expression.rule("combine {0} and {1}", 3, 0, (0, 0), 0, 1)))
        checkpoint = self.write("typed-recovery-checkpoint", expression.checkpoint_document(rules))
        modules = self.modules("typed-recovery", self.list_checkpoint, checkpoint)
        prefix = "Given a list of integers, compute values as picked. Count of values as tally. "
        omitted = "Then compute combine."
        scalar = " Return an integer."
        listing = " Return a list of integers."
        input_values = [3, -5]

        def solve(label, text, result_type):
            samples = ([], [-9, 1, 1], [4])
            acceptance = [{"values": values, "value": ({"type": 0, "scalar": 2 * len(values)} if result_type == 0
                           else {"type": 1, "items": [-value for value in values]})} for values in samples]
            source = self.write(f"typed-recovery-{label}", {"schemaVersion": 4, "goalLanguage": "intent-v1",
                                "text": prefix + text, "input": {"values": input_values}, "acceptance": acceptance})
            output = self.documents / f"typed-recovery-{label}-response.json"
            self.run_native(f"typed-recovery-{label}", "task-solve", modules, source, output=output,
                            inputs=(source, modules, checkpoint))
            reply = expression.load_json(output)
            self.assertEqual(reply["module"], "text-graph")
            return reply["result"]

        for label, text in (("omitted-scalar", omitted + scalar),
                            ("written-scalar", "Then compute combine result tally and result tally." + scalar)):
            with self.subTest(label=label):
                result = solve(label, text, 0)
                self.assertEqual(result["status"], 0, result)
                self.assertEqual(result["value"], {"type": 0, "scalar": 4})
                self.assertEqual(result["stages"][-1], {"type": 0, "kind": "expression", "x": 1, "key": "3(x,x)"})
        for label, text in (("untyped", omitted), ("declared-list", omitted + listing)):
            with self.subTest(label=label):
                result = solve(label, text, 1)
                self.assertEqual(result["value"], {"type": 1, "items": [-3, 5]})
                self.assertEqual(result["stages"][-1], {"type": 1, "kind": "expression", "values": 0, "key": "8(values)"})

        ambiguous = solve("same-type-tie", "Count of values as other. " + omitted + scalar, 0)
        self.assertEqual((ambiguous["status"], ambiguous["stage"]), (2, 3))
        mismatch = solve("written-type-mismatch", "Then compute combine result picked." + scalar, 0)
        self.assertEqual((mismatch["status"], mismatch["stage"], mismatch["detail"]),
                         (1, 2, "No complete task graph has the required result type"))

    def test_goal_language_extracts_record_policy_and_rejects_conflicts(self):
        rows = [{"region": i, "units": i + 1} for i in range(1, 5)]
        text = ("Summarize the records by region, report number of records and total units; "
                "Return grouped records; use at most 2 hash entries; use at most 1 key comparison")
        request = {"schemaVersion": 4, "goalLanguage": "intent-v1", "text": text,
                   "input": {"schema": [{"name": name, "type": "integer"} for name in ("region", "units")], "rows": rows},
                   "acceptance": [{"rows": [{"region": 9, "units": -3}, {"region": 9, "units": 4}], "groups": [[9, 2, 1]]},
                                  {"rows": [], "groups": []}],
                   "policy": {"runtimeId": "intent-test-cpu", "workloads": [{"rows": rows, "weight": 1}]}}
        library = self.directory / "intent-library"
        library.mkdir()
        source = self.write("intent-record", request)
        output = self.documents / "intent-record-response.json"
        self.run_native("intent-record", "task-solve", "-", source, output=output, inputs=(source,),
                        trailing=("--library", library))
        reply = expression.load_json(output)
        self.assertEqual(reply["module"], "record")
        result = reply["result"]
        self.assertEqual(result["strategy"], "hybrid")
        self.assertEqual(result["groups"], [[row["region"], 1, row["units"]] for row in rows])
        policy = result["knowledge"]["entry"]["policy"]
        self.assertEqual((policy["maxHashEntries"], policy["maxScanComparisons"]), (2, 1))

        for label, changes, diagnostic in (
            ("policy", {"policy": {**request["policy"], "maxHashEntries": 3}}, "conflicts with policy"),
            ("limit", {"text": text + "; use at most 3 hash entries"}, "Conflicting goal hash-entry limits"),
            ("type", {"text": text + "; return an integer"}, "Conflicting goal result types"),
            ("input", {"input": {"values": [1]}}, "Goal domain conflicts"),
            ("domain", {"text": "Given a list of integers, group by region; return count"}, "Conflicting goal domains"),
            ("unknown", {"text": "Forecast next month's revenue"}, "Could not identify the goal domain"),
        ):
            with self.subTest(label=label):
                invalid = self.write(f"intent-invalid-{label}", {**request, **changes})
                diagnostics = self.run_native(f"intent-invalid-{label}", "task-solve", "-", invalid, reject=True,
                                              output=self.documents / f"intent-invalid-{label}-response.json",
                                              inputs=(invalid,), trailing=("--library", library))
                self.assertIn(diagnostic, diagnostics)

    def test_intent_v2_record_contract_resolves_limits_before_admission(self):
        rows = [{"region": 2, "units": 3}, {"region": 2, "units": -1}, {"region": 5, "units": 6}]
        groups = [[2, 2, 2], [5, 1, 6]]
        text = ("Return grouped records. Use at most 0 hash entries. Group by region. "
                "Use at most 3 key comparisons. Return count and sum units.")
        base = {"schemaVersion": 4, "goalLanguage": "intent-v2", "text": text,
                "input": {"schema": [{"name": name, "type": "integer"} for name in ("region", "units")], "rows": rows},
                "acceptance": [{"rows": rows, "groups": groups}],
                "policy": {"runtimeId": "intent-v2-record", "maxHashEntries": 0, "enforceRuntimeLimits": True,
                           "workloads": [{"rows": rows, "weight": 1}]}}
        library = self.directory / "contract-library"
        library.mkdir()
        catalog = library / ".record-policy.json"

        def solve(label, **fields):
            request = self.write(f"record-contract-{label}", {**base, **fields})
            output = self.documents / f"record-contract-{label}-response.json"
            self.run_native(label, "task-solve", "-", request, output=output, inputs=(request,), trailing=("--library", library))
            return expression.load_json(output)["result"]

        def locations(text, sources):
            raw = text.encode("utf-8")
            return [raw[item["startByte"]:item["endByte"]].decode() if "startByte" in item else item["path"] for item in sources]

        repeated_text = text + " use at most 0 hash entries. use at most 3 key comparisons."
        result = solve("valid", text=repeated_text)
        self.assertEqual((result["groups"], result["strategy"]), (groups, "scan"))
        contract = result["contract"]
        self.assertEqual(contract["domain"], "records")
        self.assertEqual(contract["input"], [{"path": "/input/schema"}, {"path": "/input/rows"}])
        self.assertEqual(contract["output"]["type"], "groups")
        self.assertEqual(locations(repeated_text, contract["goal"]["sources"]),
                         ["Group by region", "Return count and sum units"])
        self.assertEqual(locations(repeated_text, contract["limits"]["maxHashEntries"]["sources"]),
                         ["Use at most 0 hash entries", "use at most 0 hash entries", "/policy/maxHashEntries"])
        comparisons = contract["limits"]["maxScanComparisons"]
        self.assertEqual(comparisons["value"], 3)
        self.assertEqual(locations(repeated_text, comparisons["sources"]),
                         ["Use at most 3 key comparisons", "use at most 3 key comparisons"])
        self.assertEqual(contract["limits"]["enforceRuntimeLimits"]["value"], True)
        self.assertEqual(contract["acceptance"], [{"path": "/acceptance/0"}])
        before = catalog.read_bytes()
        cases = (
            ("policy-conflict", text, {"policy": {**base["policy"], "maxHashEntries": 1}}, "conflict", "maxHashEntries",
             ["/policy/maxHashEntries", "Use at most 0 hash entries"]),
            ("policy-missing", text.replace("Use at most 3 key comparisons. ", ""), {}, "missing", "maxScanComparisons",
             ["/policy/maxScanComparisons"]),
            ("duplicate-group", text + " Group by units.", {}, "conflict", "grouping", ["Group by units", "Group by region"]),
            ("no-aggregation", text.removesuffix(" Return count and sum units."), {}, "missing", "aggregation", ["Group by region"]),
            ("record-empty-acceptance", text, {"acceptance": []}, "missing", "acceptance", ["/acceptance"]),
            ("unmet", text, {"acceptance": [{"rows": rows, "groups": []}]}, "unmet", "acceptance", ["/acceptance/0"]),
        )
        for label, edited, fields, kind, clause, origins in cases:
            with self.subTest(label=label):
                result = solve(label, text=edited, **fields)
                self.assertEqual(result["source"], "")
                self.assertNotIn("knowledge", result)
                diagnostic = result["clarification"]
                self.assertEqual((diagnostic["kind"], diagnostic["clause"]), (kind, clause))
                self.assertEqual(locations(edited, diagnostic["sources"]), origins)
                self.assertEqual(catalog.read_bytes(), before)

    def test_record_goal_text_acceptance_matches_structured_cases(self):
        factor = 10**12
        rows = [{"desk": 2, "actual": 1000000, "active": True},
                {"desk": 1, "actual": -1000000, "active": True},
                {"desk": 2, "actual": 1000000, "active": True},
                {"desk": 5, "actual": 0, "active": False}]

        def oracle(sample):
            grouped = {}
            for row in sample:
                if row["active"]:
                    key = row["actual"] * factor + row["desk"]
                    count, total = grouped.get(key, (0, 0))
                    grouped[key] = (count + 1, total + row["actual"])
            return [[key, count, total] for key, (count, total) in grouped.items()]

        text = ("Given the records, group by actual*1000000*1000000 + desk. Return count and sum actual. "
                "Keep records where active is true. Return grouped records. "
                "Use at most 0 hash entries. Use at most 6 key comparisons.")
        samples = (rows[::-1], [], [{"desk": 0, "actual": 1, "active": False}])
        cases = [{"rows": sample, "groups": oracle(sample)} for sample in samples]
        written = "\r\n".join(f"FOR RECORDS {json.dumps(case['rows'], indent=2)},\tExpect {json.dumps(case['groups'])}."
                                for case in cases)
        goal = {"schemaVersion": 4, "goalLanguage": "intent-v1", "input": {
            "schema": [{"name": name, "type": kind} for name, kind in
                       (("desk", "integer"), ("actual", "integer"), ("active", "boolean"))], "rows": rows},
            "policy": {"runtimeId": "record-text-acceptance", "workloads": [{"rows": rows, "weight": 1}]}}
        library = self.directory / "record-text-comparison-library"
        library.mkdir()

        def solve(label, changes):
            source = self.write(f"record-text-{label}", {**goal, **changes})
            output = self.documents / f"record-text-{label}-response.json"
            self.run_native(label, "task-solve", "-", source, output=output, inputs=(source,), trailing=("--library", library))
            return expression.load_json(output)

        control = solve("structured", {"text": text, "acceptance": cases})
        inferred = solve("inferred", {"text": text + "\r\n" + written})
        self.assertEqual(inferred["module"], "record")
        self.assertEqual(inferred["result"]["strategy"], "scan")
        self.assertIs(control["result"]["knowledge"]["reused"], False)
        self.assertIs(inferred["result"]["knowledge"]["reused"], True)
        self.assert_exact(inferred, {**control, "result": {**control["result"], "knowledge": {
            **control["result"]["knowledge"], "reused": True}}}, "same record acceptance and method")
        self.assert_exact(inferred["result"]["groups"], oracle(rows), "exact wide group keys")

        wrong = [group.copy() for group in cases[0]["groups"]]
        wrong[0][0] += 1
        source = self.write("record-text-rounded-key", {**goal, "text": text +
                            f" For records {json.dumps(samples[0])}, expect {json.dumps(wrong)}"})
        stored = {path: path.read_bytes() for path in library.rglob("*") if path.is_file()}
        diagnostics = self.run_native("record-rounded-key", "task-solve", "-", source, reject=True,
                                      output=self.documents / "record-rounded-key-response.json", inputs=(source,),
                                      trailing=("--library", library))
        self.assertIn("Record acceptance value mismatch", diagnostics)
        self.assertEqual({path: path.read_bytes() for path in library.rglob("*") if path.is_file()}, stored)

    def test_record_goal_text_acceptance_rejects_invalid_cases_before_admission(self):
        rows = [{"desk": 1, "active": True}, {"desk": -1, "active": False}]
        goal = {"schemaVersion": 4, "goalLanguage": "intent-v1", "input": {
            "schema": [{"name": "desk", "type": "integer"}, {"name": "active", "type": "boolean"}], "rows": rows},
            "policy": {"runtimeId": "record-invalid-text-acceptance", "workloads": [{"rows": rows, "weight": 1}]}}
        stem = "Group by desk. Return count. Use at most 0 hash entries. Use at most 1 key comparison. "
        valid = "For records [], expect []"
        library = self.directory / "record-text-invalid-library"
        library.mkdir()
        for label, suffix, fields, detail in (
            ("both", valid, {"acceptance": None}, "either in text or in the acceptance field"),
            ("missing", "", {}, "Missing field: acceptance"),
            ("nine", "; ".join([valid] * 9), {}, "at most eight goal examples"),
            ("trailing-clause", valid + "; Return grouped records", {}, "must be the last clauses"),
            ("bad-keyword", "For records [], require []", {}, "followed by a JSON group array"),
            ("unclosed-array", "For records [], expect [[1,1]", {}, "Unclosed goal example list"),
            ("wrong-domain", "For input [], expect 0", {}, "require an integer list goal"),
            ("wrong-case", 'For records [{"Desk":1,"active":true}], expect [[1,1]]', {}, "Missing field: desk"),
            ("quoted-delimiters", 'For records [{"desk":1,"active":"x];(?."}], expect [[1,1]]', {}, "Expected record boolean"),
            ("duplicate-field", 'For records [{"desk":1,"desk":2,"active":true}], expect [[1,1]]', {}, "Invalid record shape"),
            ("fraction", 'For records [{"desk":1.0,"active":true}], expect [[1,1]]', {}, "Expected a canonical JSON integer"),
            ("group-width", f"For records {json.dumps(rows)}, expect [[1],[-1]]", {}, "group width mismatch"),
            ("group-order", f"For records {json.dumps(rows)}, expect [[-1,1],[1,1]]", {}, "value mismatch"),
        ):
            with self.subTest(label=label):
                source = self.write(f"record-text-invalid-{label}", {**goal, **fields, "text": stem + suffix})
                diagnostics = self.run_native(label, "task-solve", "-", source, reject=True,
                                              output=self.documents / f"record-text-invalid-{label}-response.json",
                                              inputs=(source,), trailing=("--library", library))
                self.assertIn(detail, diagnostics)
                self.assertEqual(list(library.iterdir()), [])
        self.assertFalse(list(self.documents.glob(".task-response-*.pending")))

    def test_pipeline_list_result_normalizes_the_final_clause(self):
        text = "negative magnitudes of values"
        tree = expression.expression(11, expression.expression(8, expression.VALUES))
        rules = methods.checkpoint(expression.load_json(self.v2), 2)
        self.assertEqual(methods.parse(rules, text), (0, tree))
        sample = [*VALUES, -5, -3, -5, -5]
        plan = prefix.expected_plan(prefix.requirement(3, 3, 66, 768), None)
        clause = "\tThEn\tCoMpUtE  NeGaTiVe\tMaGnItUdEs Of VaLuEs\t;\r\n;"
        reply = self.pipeline("pipeline-items", f"{LIST_TEXT}\r\n{clause}", sample, checkpoint=self.v2)
        self.assert_pipeline(reply, plan, tree, sample, [-2, -1, -2, -1, -1, -2], [])

    def test_pipeline_bounds_apply_to_the_selected_list_and_each_node(self):
        case = {"text": "Keep values that occur at most twice", "minimum": 1, "maximum": 2,
                "maxItems": 68, "budget": 0, "counter": "scan"}
        plan = occurrence.expected_plan(case)
        calculation = "number of items in square every item in values"
        tree = expression.expression(14, expression.expression(10, expression.VALUES))
        rules = methods.checkpoint(expression.load_json(self.base), 1)
        self.assertEqual(methods.parse(rules, calculation), (0, tree))
        text = f"{occurrence.frequency.request_text(case)}\nThen compute {calculation}"
        raw_67 = [*range(64), -1, -1, -1]
        raw_68 = [*range(65), -1, -1, -1]
        self.assertEqual(occurrence.execution(plan, raw_67)["items"], list(range(64)))
        self.assertEqual(occurrence.execution(plan, raw_68)["items"], list(range(65)))
        overflow = [-1001]
        selected = occurrence.execution(plan, overflow)["items"]
        self.assertEqual(len(selected), 1)  # The final count would fit if the square were unchecked.
        with self.assertRaises(ValueError):
            expression.execute(tree, None, None, selected)
        reply = self.pipeline("pipeline-selected-64", text, raw_67)
        solve = self.assert_pipeline(reply, plan, tree, raw_67, [-1000, 1000], [])
        modules = self.modules("pipeline-bounds", self.list_checkpoint, self.base)
        for label, sample in (("selected-65", raw_68), ("intermediate-overflow", overflow),
                              ("raw-length", [0] * 69), ("raw-low", [lists.MIN_VALUE - 1] * 3),
                              ("raw-high", [lists.MAX_VALUE + 1] * 3)):
            with self.subTest(case=label):
                request = self.write(f"pipeline-{label}-request", {"schemaVersion": 1, "text": text, "values": sample})
                self.run_native(f"pipeline-{label}", "task-solve", modules, request,
                                output=self.documents / f"pipeline-{label}-response.json",
                                inputs=(modules, request, self.list_checkpoint, self.base), reject=True)
                inputs = list(sample)
                with self.assertRaises(ValueError):
                    solve(inputs)
                self.assert_exact(inputs, sample, "rejected generated pipeline input")

    def test_pipeline_reports_list_expression_and_binding_failures(self):
        rules = methods.checkpoint(expression.load_json(self.base), 1)
        conflict_rules = [*rules, expression.rule("sum of {0}", 14, 0, (1,), 0)]
        ambiguous = self.write("pipeline-ambiguous-checkpoint", expression.checkpoint_document(conflict_rules))
        for label, selection, status, detail in (
            ("unknown", f"{LIST_TEXT}. Teleport the result", 1, "Unsupported clause: teleport the result"),
            ("conflict", f"{LIST_TEXT}. Return the count", 2, "Conflicting clauses for output"),
        ):
            with self.subTest(list_failure=label):
                reply = self.pipeline(f"pipeline-list-{label}", f"{selection}; Then compute {EXPR_TEXT}", VALUES)
                self.assert_pipeline_failure(reply, "list", status, detail=detail)

        for label, calculation, grammar, checkpoint, status in (
            ("unknown", "teleport values", rules, self.base, 1),
            ("ambiguous", EXPR_TEXT, conflict_rules, ambiguous, 2),
            ("budget", "negate " * expression.NODE_LIMIT + "values", rules, self.base, 3),
        ):
            with self.subTest(expression_failure=label):
                self.assertEqual(methods.parse(grammar, calculation), (status, None))
                reply = self.pipeline(f"pipeline-expression-{label}", f"{LIST_TEXT}; Then compute {calculation}",
                                      VALUES, checkpoint=checkpoint)
                self.assert_pipeline_failure(reply, "expression", status)

        for label, calculation in (("no-values-x", "x"), ("no-values-y", "y"),
                                   ("mixed-x", "add count of values and x"),
                                   ("mixed-y", "add count of values and y")):
            with self.subTest(binding_failure=label):
                self.assertEqual(methods.parse(rules, calculation)[0], 0)
                reply = self.pipeline(f"pipeline-{label}", f"{LIST_TEXT}; Then compute {calculation}", VALUES)
                self.assert_pipeline_failure(reply, "binding", 1)
        for label, selection in (("count", LIST_TEXT.replace("Return the ordered list", "Return the count")),
                                 ("zan", LIST_TEXT.replace("Use Python", "Use Zan"))):
            with self.subTest(binding_failure=label):
                reply = self.pipeline(f"pipeline-{label}", f"{selection}; Then compute {EXPR_TEXT}", VALUES)
                self.assert_pipeline_failure(reply, "binding", 1)

    def test_invalid_pipeline_documents_and_snapshots_fail_without_output(self):
        text = f"{LIST_TEXT}; Then compute {EXPR_TEXT}"
        request = {"schemaVersion": 1, "text": text, "values": VALUES}
        modules = self.modules("pipeline-invalid", self.list_checkpoint, self.base, self.list_method)
        bad_json = self.write("pipeline-malformed-json", "{")
        bad_index = self.snapshots / "pipeline-malformed.rgi"
        bad_index.write_bytes(b"broken requirement index")
        cases = [
            ("bad-modules", bad_json, request), ("bad-request", modules, "{"),
            ("wrong-schema", modules, {**request, "schemaVersion": 2}),
            ("extra-field", modules, {**request, "x": 0}),
            ("missing-values", modules, {"schemaVersion": 1, "text": text}),
            ("noninteger", modules, {**request, "values": [1.5]}),
            ("nonfinal", modules, {**request, "text": f"{text}; Use Python"}),
            ("duplicate", modules, {**request, "text": f"{text}; Then compute values"}),
            ("empty", modules, {**request, "text": f"{LIST_TEXT}; Then\tcompute\t;\r\n"}),
        ]
        for name, artifact in (("missing", self.missing), ("bad", bad_json)):
            cases.extend((
                (f"{name}-list", self.modules(f"pipeline-{name}-list", artifact, self.base), request),
                (f"{name}-expression", self.modules(f"pipeline-{name}-expression", self.list_checkpoint, artifact), request),
                (f"{name}-method", self.modules(f"pipeline-{name}-method", self.list_checkpoint, self.base, artifact), request),
            ))
        cases.append(("bad-index", self.modules("pipeline-bad-index", self.list_checkpoint, bad_index), request))
        snapshots = (self.list_checkpoint, self.base, self.list_method, bad_json, bad_index)
        for label, module_file, document in cases:
            with self.subTest(case=label):
                request_file = self.write(f"pipeline-{label}-request", document)
                self.run_native(f"pipeline-{label}", "task-solve", module_file, request_file,
                                output=self.documents / f"pipeline-{label}-response.json",
                                inputs=(module_file, request_file, *snapshots), reject=True)

    def test_unknown_and_conflicting_text_keep_module_status(self):
        for label, text, status, detail in (
            ("list-unknown", f"{LIST_TEXT}. Teleport the result", 1, "Unsupported clause: teleport the result"),
            ("list-conflict", f"{LIST_TEXT}. Return the count", 2, "Conflicting clauses for output"),
            ("list-inline-compute", f"{LIST_TEXT} Then compute {EXPR_TEXT}", 1,
             f"Unsupported clause: use python then compute {EXPR_TEXT}"),
        ):
            with self.subTest(case=label):
                result = self.route(label, {"text": text, "values": VALUES}, module="list",
                                    list_checkpoint=self.list_checkpoint)
                self.assert_exact(result, {"status": status, "detail": detail, "version": self.list_knowledge["version"],
                                           "plan": None, "execution": None, "source": ""}, label)

        rules = methods.checkpoint(expression.load_json(self.base), 1)
        rules.append(expression.rule("x", -2))
        conflicting = self.write("conflicting-checkpoint", expression.checkpoint_document(rules))
        for label, checkpoint, text, status in (
            ("expression-unknown", self.base, "teleport the list", 1),
            ("expression-declaration-substring", self.base, "compute input integer list", 1),
            ("expression-conflict", conflicting, "x", 2),
        ):
            with self.subTest(case=label):
                self.assertEqual(methods.parse(rules, text), (status, None))
                result = self.route(label, {"text": text}, module="expression", expression_checkpoint=checkpoint)
                self.assert_expression(result, status, None, label)

    def test_invalid_documents_values_and_selected_artifacts_fail_without_output(self):
        bad_json = self.write("bad-checkpoint", "{")
        bad_index = self.snapshots / "bad.rgi"
        bad_index.write_bytes(b"broken requirement index")
        list_request = {"schemaVersion": 1, "text": LIST_TEXT, "values": VALUES}
        expr_request = {"schemaVersion": 1, "text": EXPR_TEXT}
        modules = self.modules("invalid-control", self.list_checkpoint, self.base)
        bad_modules = self.write("bad-modules", "{")
        cases = [
            ("bad-module-json", bad_modules, expr_request), ("bad-request-json", modules, "{"),
            ("list-values-required", modules, {"schemaVersion": 1, "text": LIST_TEXT}),
            ("list-values-integer", modules, {**list_request, "values": [1.5]}),
            ("expression-values-forbidden", modules, {**expr_request, "values": []}),
        ]
        snapshots = (self.list_checkpoint, self.base, bad_json, bad_index)
        for name, artifact in (("missing", self.missing), ("bad", bad_json)):
            cases.extend((
                (f"{name}-selected-list", self.modules(f"{name}-list", artifact, self.base), list_request),
                (f"{name}-selected-expression", self.modules(f"{name}-expression", self.list_checkpoint, artifact), expr_request),
                (f"{name}-selected-method", self.modules(f"{name}-method", self.list_checkpoint, self.base, artifact), list_request),
            ))
        cases.append(("bad-selected-index", self.modules("bad-index", self.list_checkpoint, bad_index), expr_request))
        for label, module_file, request in cases:
            with self.subTest(case=label):
                request_file = self.write(f"{label}-request", request)
                self.run_native(label, "task-solve", module_file, request_file,
                                output=self.documents / f"{label}-response.json",
                                inputs=(module_file, request_file, *snapshots), reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    arguments = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    TaskRoutingTests.exe = arguments.exe.resolve()
    if not TaskRoutingTests.exe.is_file():
        parser.error(f"executable does not exist: {TaskRoutingTests.exe}")
    scratch = ROOT / "_scratch"
    scratch.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="task routing ", dir=scratch))
    TaskRoutingTests.directory = directory
    print(f"Task routing scratch directory {directory}", file=sys.stderr, flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TaskRoutingTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.wasSuccessful():
        shutil.rmtree(directory)
        return 0
    failures = "\n".join(f"{test}\n{traceback}" for test, traceback in (*result.failures, *result.errors))
    (directory / "failures.log").write_text(f"{result}\n{failures}", encoding="utf-8")
    print(f"Retained verifier inputs, outputs and logs in {directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
