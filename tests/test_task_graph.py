"""Verify prefix ranges, typed task graphs and task functions with Python -I -B and an existing --exe."""

import argparse
import ast
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


_spec = importlib.util.spec_from_file_location("task_routing_fixtures", Path(__file__).with_name("test_task_routing.py"))
routing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(routing)

ROOT = routing.ROOT
MODULES = routing.EVIDENCE / "runs/requirement-export-gate/modules.json"
LISTS = routing.lists
LOW, HIGH = LISTS.MIN_VALUE, LISTS.MAX_VALUE
PREFIX = routing.prefix.requirement
ARCHITECTURE = "typed-task-graph-v1"

SAFE_BUILTINS = (
    "ValueError", "abs", "all", "any", "bytearray", "enumerate", "int", "isinstance", "len",
    "list", "max", "min", "range", "reversed", "sum", "type", "zip",
)
SAFE_NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return,
    ast.For, ast.While, ast.If, ast.Break, ast.Continue, ast.Pass, ast.Raise,
    ast.Assign, ast.AugAssign, ast.Expr, ast.Name, ast.Load, ast.Store, ast.Constant,
    ast.Call, ast.Attribute, ast.Subscript, ast.Slice, ast.List, ast.Tuple,
    ast.ListComp, ast.GeneratorExp, ast.comprehension, ast.IfExp, ast.Compare,
    ast.Eq, ast.NotEq, ast.Is, ast.IsNot, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.UAdd, ast.USub, ast.BinOp,
    ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift,
)

PYTHON_DRIVER = """\
import builtins
import json
import sys

assert sys.flags.isolated and sys.flags.dont_write_bytecode
job = json.load(sys.stdin)
namespace = {"__builtins__": {name: getattr(builtins, name) for name in job["builtins"]}}
exec(compile(job["source"], "<validated-task-export>", "exec"), namespace)
solve = namespace["solve"]
results = []
for sample in job["samples"]:
    args = sample if job["unpack"] else (sample,)
    try:
        result = {"value": solve(*args)}
    except ValueError:
        result = {"error": "ValueError"}
    results.append({**result, "input": sample})
print(json.dumps(results))
"""


def ranged(spec, low, high):
    return {**spec, "valueRange": {"minimum": low, "maximum": high}}


def prefix_result(spec, values):
    if "valueRange" in spec:
        interval = spec["valueRange"]
        values = [value for value in values if interval["minimum"] <= value <= interval["maximum"]]
    # The existing oracle groups original positions by value and slices exact occurrence ranks.
    items = routing.occurrence.prefix_items(spec, values)
    return len(items) if spec["output"] else items


def validate_zan_range(source, plan):
    interval = plan["valueRange"]
    sign = LISTS.FILTER_REJECTIONS[plan["filter"]]
    bounds = f"value < {interval['minimum']} || value > {interval['maximum']}"
    rejection = f"{sign} || {bounds}" if sign else bounds
    actual = f"            if ({rejection}) {{\n                continue;\n            }}\n"
    expected = f"            if ({sign}) {{\n                continue;\n            }}\n" if sign else ""
    LISTS.require(source.count(actual) == 1, "expected one Zan value-range condition")
    imports, body = routing.prefix.zan_source(source.replace(actual, expected), plan)
    return imports, body.replace(expected, actual, 1) if expected else source[len(imports) + 1:]


def list_stage(requirement, input_ref=-1):
    return {"kind": "list", "input": input_ref, "requirement": requirement}


def expr_stage(text, **bindings):
    return {"kind": "expression", "text": text, **bindings}


def graph(values, stages):
    return {"schemaVersion": 2, "values": values, "stages": stages}


def function_body(parameters, steps, output, result_type="integer"):
    return {"parameters": [{"name": name, "type": kind} for name, kind in parameters],
            "steps": steps, "output": output, "resultType": result_type}


def function_request(functions, entry, sample, acceptance):
    return {"schemaVersion": 5, "functions": functions, "entry": entry, "input": sample,
            "acceptance": [{"input": args, "value": value} for args, value in acceptance]}


def step(name, value):
    return {"name": name, "value": value}


def ref(name):
    return {"kind": "reference", "value": name}


def call(function, *arguments):
    return {"kind": "call", "function": function, "arguments": arguments}


def block(*steps):
    return {"kind": "block", "steps": steps}


def conditional(condition, when_true, when_false):
    return {"kind": "conditional", "test": "positive", "condition": condition,
            "whenTrue": when_true, "whenFalse": when_false}


def repeat(count, seed, body):
    return {"kind": "repeat", "count": count, "seed": seed, "body": body}


class TaskGraphTests(unittest.TestCase):
    assert_exact = routing.TaskRoutingTests.assert_exact
    write = routing.TaskRoutingTests.write
    run_native = routing.TaskRoutingTests.run_native
    run_child = LISTS.ListLearningTests.run_child
    verify_zan_exports = routing.occurrence.ListOccurrenceTests.verify_zan_exports

    @classmethod
    def setUpClass(cls):
        cls.documents = cls.directory / "documents"
        cls.documents.mkdir()
        modules = routing.expression.load_json(MODULES)
        cls.checkpoint = ROOT / modules["listCheckpoint"]
        cls.method = ROOT / modules["listMethod"]
        cls.index = ROOT / modules["expressionCheckpoint"]
        for path in (cls.checkpoint, cls.method, cls.index):
            if not path.is_file():
                raise FileNotFoundError(path)

    def solve_graph(self, label, request, *, reject=False, with_modules=True, error=None):
        # The published modules document uses project-root-relative paths.
        request_path = self.write(f"{label}-request", request)
        output = self.documents / f"{label}-response.json"
        modules = MODULES if with_modules else "-"
        inputs = (MODULES, self.checkpoint, self.method, self.index) if with_modules else ()
        stdout = self.run_native(label, "task-solve", modules, request_path, output=output, cwd=ROOT,
                                 inputs=(request_path, *inputs), reject=reject)
        if error is not None:
            self.assertIn(f"ERROR: {error}", stdout, label)
        if not reject:
            return routing.expression.load_json(output)

    def solve_list(self, label, request, *, reject=False):
        request_path = self.write(f"{label}-request", request)
        output = self.documents / f"{label}-response.json"
        self.run_native(label, "list-solve", self.checkpoint, request_path, output=output,
                        trailing=(self.method,), inputs=(self.checkpoint, request_path, self.method), reject=reject)
        if not reject:
            return routing.expression.load_json(output)

    def validate_source(self, source, *, function_arity=None):
        self.assertIs(type(source), str)
        self.assertTrue(0 < len(source) <= 200_000, "invalid Python export size")
        tree = ast.parse(source, filename="<task-export>")
        for function in tree.body:
            self.assertIs(type(function), ast.FunctionDef, "only functions may be defined at module scope")
            self.assertFalse(function.decorator_list or function.returns or getattr(function, "type_params", ()))
            args = function.args
            self.assertFalse(args.defaults or args.kw_defaults or args.vararg or args.kwarg or args.kwonlyargs)
            for arg in (*args.posonlyargs, *args.args):
                self.assertIsNone(arg.annotation)
        functions = {function.name: function for function in tree.body}
        self.assertEqual(len(functions), len(tree.body), "duplicate function definition")
        self.assertIn("solve", functions)
        args = functions["solve"].args
        parameters = ["values"] if function_arity is None else function_arity
        if type(function_arity) is int:
            parameters = [f"p{i}" for i in range(function_arity)]
        self.assertEqual([arg.arg for arg in (*args.posonlyargs, *args.args)], parameters)
        if function_arity is not None:
            for name in functions:
                self.assertRegex(name, r"\A(?:solve|_stage[0-9]+|_function[0-7])\Z")
        callable_names = set(SAFE_BUILTINS) | functions.keys()
        nodes = list(ast.walk(tree))
        method_calls = {node.func for node in nodes if isinstance(node, ast.Call)}
        for node in nodes:
            self.assertIn(type(node), SAFE_NODES, f"forbidden Python syntax: {type(node).__name__}")
            if isinstance(node, ast.FunctionDef):
                self.assertIn(node, tree.body, "nested function definition")
                self.assertFalse(node.name.startswith("__") or node.name in SAFE_BUILTINS)
            elif isinstance(node, (ast.Name, ast.arg)):
                name = node.id if isinstance(node, ast.Name) else node.arg
                self.assertFalse(name.startswith("__"), f"forbidden Python name: {name}")
            elif isinstance(node, ast.Constant):
                self.assertIn(type(node.value), (int, bool, str, type(None)))
            elif isinstance(node, ast.Call):
                callee = node.func
                if isinstance(callee, ast.Name):
                    self.assertIn(callee.id, callable_names, f"forbidden Python call: {callee.id}")
                else:
                    self.assertIs(type(callee), ast.Attribute, "indirect Python call")
            elif isinstance(node, ast.Attribute):
                self.assertIn(node, method_calls, "forbidden Python attribute access")
                self.assertIs(type(node.value), ast.Name)
                self.assertEqual(node.attr, "append")

    def assert_export(self, label, source, examples, *, rejected=(), builtins=SAFE_BUILTINS, function_arity=None):
        if function_arity is None:
            self.validate_source(source)
        else:
            self.validate_source(source, function_arity=function_arity)
        inputs = [sample for sample, _ in examples] + list(rejected)
        expected = [{"value": value, "input": sample} for sample, value in examples]
        expected.extend({"error": "ValueError", "input": sample} for sample in rejected)
        job = {"source": source, "samples": inputs, "builtins": builtins, "unpack": function_arity is not None}
        child = subprocess.run([sys.executable, "-I", "-B", "-c", PYTHON_DRIVER], cwd=self.directory,
                               input=json.dumps(job),
                               capture_output=True, encoding="utf-8", timeout=15, check=False,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        (self.directory / f"{label}-python.log").write_text(
            f"returncode={child.returncode}\nstdout:\n{child.stdout}\nstderr:\n{child.stderr}\n", encoding="utf-8")
        self.assertEqual(child.returncode, 0, f"{label}\n{child.stdout}\n{child.stderr}")
        self.assert_exact(json.loads(child.stdout), expected, f"{label}: Python output and input preservation")

    def assert_graph_result(self, label, reply, *, status=0, stage=-1, value=None,
                            module="graph", architecture=ARCHITECTURE):
        result = reply["result"]
        expected = {"schemaVersion": 1, "architecture": architecture, "status": status,
                    "stage": stage, "detail": "", "source": ""}
        if status == 0:
            source = result["source"]
            self.assertIs(type(source), str, label)
            self.assertTrue(source.strip(), label)
            expected["source"] = source
            expected["value"] = {"type": 0, "scalar": value} if type(value) is int else {"type": 1, "items": value}
        else:
            self.assertIs(type(result["detail"]), str, label)
            expected["detail"] = result["detail"]
        self.assert_exact(reply, {"schemaVersion": 1, "module": module, "result": expected}, label)
        return result["source"]

    def check_graph(self, label, stages, samples, oracle, *, rejected=()):
        examples = [(sample, oracle(sample)) for sample in samples]
        exports = {}
        for index, (sample, value) in enumerate(examples):
            case = f"{label}-{index}"
            reply = self.solve_graph(case, graph(sample, stages))
            source = self.assert_graph_result(case, reply, value=value)
            exports.setdefault(source, case)
        for index, sample in enumerate(rejected):
            self.solve_graph(f"{label}-invalid-{index}", graph(sample, stages), reject=True)
        for source, case in exports.items():
            self.assert_export(case, source, examples, rejected=rejected)

    def check_function_graph(self, label, request, oracle, held_out, *, rejected=()):
        reply = self.solve_graph(label, request)
        source = self.assert_graph_result(label, reply, value=oracle(*request["input"]),
                                          module="functions", architecture="typed-task-functions-v1")
        seen = [request["input"], *(case["input"] for case in request["acceptance"])]
        for args in held_out:
            self.assertNotIn(args, seen, f"{label}: Python oracle input was supplied to task-solve")
        self.assert_export(label, source, [(args, oracle(*args)) for args in held_out],
                           rejected=rejected, function_arity=len(request["entry"]["parameters"]))

    def test_interval_overlap_transfers_learned_method_to_both_backends(self):
        def score(first, second, penalty):
            overlap = max(0, min(first[1], second[1]) - max(first[0], second[0]))
            return overlap * overlap - penalty

        interval_parameters = [("first", "interval"), ("second", "interval"), ("penalty", "integer")]
        clamp = {"name": "clamp", **function_body([("gap", "integer")], [
            step("length", conditional(ref("gap"), ref("gap"), expr_stage("subtract $gap from $gap"))),
        ], "length")}
        steps = [
            step("length", block(
                step("end", expr_stage("minimum of $first.end and $second.end")),
                step("start", expr_stage("maximum of $first.start and $second.start")),
                step("gap", expr_stage("subtract $start from $end")),
                step("clamped", call("clamp", "gap")))),
            step("result", repeat(1, ref("length"), expr_stage("square adjusted $carry by $penalty"))),
        ]
        entry = function_body(interval_parameters, steps, "result")
        accepted = [([[1, 6], [4, 9], 1], 3), ([[1, 4], [4, 9], 1], -1)]
        request = function_request([clamp], entry, [[0, 4], [2, 4], 2], accepted)
        held_out = [
            [[-12, -3], [-8, 6], 4], [[5, 5], [-2, 6], 7], [[9, 12], [1, 2], -2],
            [[-500000, -499000], [-500000, -499000], 1],
            [[499998, 500000], [499999, 500000], 9],
        ]
        rejected = [
            [[5, 3], [0, 8], 0], [[0, 2, 4], [0, 8], 0], [[-500001, 1], [0, 8], 0],
            [[0, 1001], [0, 1001], 2001], [[0, 1], [0, 1], 1000001],
        ]
        self.assertTrue(all(args != request["input"] and args not in [item[0] for item in accepted] for args in held_out))
        examples = [(args, score(*args)) for args in held_out]
        exports = {}
        for target in ("python", "zan"):
            label = f"intervals-{target}"
            reply = self.solve_graph(label, {**request, "target": target})
            if target == "python":
                exports[target] = self.assert_graph_result(label, reply, value=score(*request["input"]),
                                                           module="functions", architecture="typed-task-functions-v1")
            else:
                self.assertEqual(reply["module"], "functions")
                result = reply["result"]
                self.assertEqual(result["status"], 0)
                self.assertEqual(result["value"], {"type": 0, "scalar": score(*request["input"])})
                exports[target] = result["source"]
                self.assertIn("public static int Solve(int[] interval0, int[] interval1, int p4)", exports[target])
            for index, args in enumerate(rejected):
                self.solve_graph(f"{label}-invalid-{index}", {**request, "target": target, "input": args}, reject=True)
        self.assert_export("intervals", exports["python"], examples,
                           rejected=[*rejected, [[True, 2], [0, 8], 0]],
                           function_arity=["interval0", "interval1", "p4"])

        # Replay the exact program through a checkpoint with only the learned signature removed.
        course = routing.expression.load_json(routing.METHOD_CHECKPOINT)
        without_method = [rule for rule in course["rules"] if rule["pattern"] != "square adjusted {0} by {1}"]
        self.assertEqual(len(course["rules"]) - len(without_method), 1)
        request_path = self.write("interval-ablation", request)
        for label, rules, reject in (("control", course["rules"], False), ("removed", without_method, True)):
            checkpoint = self.write(f"interval-{label}-checkpoint", {**course, "rules": rules})
            modules = self.write(f"interval-{label}-modules", {"schemaVersion": 1, "listCheckpoint": str(self.checkpoint),
                                                               "expressionCheckpoint": str(checkpoint)})
            output = self.documents / f"interval-{label}-response.json"
            diagnostic = self.run_native(f"interval-{label}", "task-solve", modules, request_path, output=output,
                                         inputs=(modules, checkpoint, request_path), reject=reject)
            if reject:
                self.assertIn("No typed task expression matches: square adjusted $carry by $penalty", diagnostic)
            else:
                self.assertEqual(routing.expression.load_json(output)["result"]["source"], exports["python"])
        if self.compile_zan:
            self.check_zan_intervals(exports["zan"], examples, rejected)

    def check_zan_intervals(self, source, examples, rejected):
        def arguments(sample):
            return ", ".join(f"new int[]{{ {', '.join(map(str, interval))} }}" for interval in sample[:2]) + f", {sample[2]}"

        self.assertLess(len(source), 200000)
        self.assertTrue(source.startswith("using System;\n\npublic class TaskFunctionSolution {"))
        self.assertEqual(source.count("public static int Solve(int[] interval0, int[] interval1, int p4)"), 1)
        directory = self.directory / "zan-interval-exports"
        directory.mkdir()
        (directory / "solution-0.zan").write_text(source, encoding="utf-8")
        harness = ["using System;", "public class AssertIntervalExports {", "    public static int Main() {"]
        for sample, expected in examples:
            harness.append(f'        if (TaskFunctionSolution.Solve({arguments(sample)}) != {expected}) {{ throw new ArgumentException("Unexpected interval score"); }}')
        for index, sample in enumerate(rejected):
            harness.extend([f"        bool rejected{index} = false;",
                            f"        try {{ TaskFunctionSolution.Solve({arguments(sample)}); }}",
                            f"        catch (ArgumentException error) {{ rejected{index} = true; }}",
                            f'        if (!rejected{index}) {{ throw new ArgumentException("Expected invalid interval rejection"); }}'])
        harness.extend(['        Console.WriteLine("PASS interval export");', "        return 0;", "    }", "}"])
        (directory / "assert-list.zan").write_text("\n".join(harness) + "\n", encoding="utf-8")
        helper = ROOT / "tests/verify_list_zan.ps1"
        built = self.run_child("compile-intervals", [self.pwsh, "-NoProfile", "-NonInteractive", "-File", helper,
                                                    "-Sdk", self.sdk, "-Directory", directory, "-SolutionCount", 1],
                               directory, timeout=2800)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        run = self.run_child("execute-intervals", [directory / "assert-list.exe"], directory)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("memory leak detected", (run.stdout + run.stderr).casefold())
        self.assertEqual(run.stdout.strip(), "PASS interval export")

    def test_function_forward_calls_preserve_frames_and_lazy_branch_locals(self):
        choose = {"name": "choose", **function_body(
            [("flag", "integer"), ("amount", "integer"), ("offset", "integer")],
            [step("saved", ref("offset")),
             step("selected", conditional(
                 ref("flag"),
                 block(step("term", expr_stage("square of $amount", type="integer")),
                       step("delta", call("difference", "term", "saved")),
                       step("result", expr_stage("add $delta and $term", type="integer"))),
                 block(step("term", ref("amount")),
                       step("result", call("difference", "saved", "term"))))),
             step("answer", expr_stage("add $selected and $saved", type="integer")),
             step("tail", ref("flag"))], "answer")}
        # The callee uses the same local slot as the caller's still-live branch binding.
        difference = {"name": "difference", **function_body(
            [("lhs", "integer"), ("rhs", "integer")],
            [step("answer", block(step("term", ref("rhs")),
                                  step("result", expr_stage("subtract $term from $lhs", type="integer")))),
             step("tail", ref("lhs"))], "answer")}
        entry = function_body(
            [("amount", "integer"), ("offset", "integer"), ("flag", "integer")],
            [step("saved", ref("amount")), step("chosen", call("choose", "flag", "amount", "offset")),
             step("answer", expr_stage("subtract $saved from $chosen", type="integer")),
             step("tail", ref("flag"))], "answer")

        def oracle(amount, offset, flag):
            return 2 * amount ** 2 - amount if flag > 0 else 2 * (offset - amount)

        acceptance = ([5, -4, 2], [1500, 9, 0])
        request = function_request([choose, difference], entry, [3, 8, 1],
                                   [(args, oracle(*args)) for args in acceptance])
        overflow = [1500, 9, 1]
        self.check_function_graph("functions-forward-branch", request, oracle,
                                  ([17, 23, 9], [2001, -17, -1], [11, -3, 0]),
                                  rejected=(overflow, [[1], 0, 1], [1, True, 0],
                                            [1, 0, routing.expression.LIMIT + 1]))
        self.solve_graph("functions-selected-overflow", {**request, "input": overflow}, reject=True,
                         error="Program operation result out of range")

    def test_function_repeat_passes_list_carry_and_skips_zero_iterations(self):
        square = {"name": "square", **function_body(
            [("items", "integer-list")], [step("squared", expr_stage("square of $items", type="integer-list"))],
            "squared", "integer-list")}
        for count, sample, acceptance, held_out in (
            (2, [[3, -2, 2, 0, 3]], ([[-31, 0]], [[]]), ([[-3, 4, 4, -31]], [[29, -5]], [[0, 0]])),
            (0, [[LOW, HIGH, 0, LOW]], ([[HIGH, LOW]], [[]]), ([[LOW, 3, 3]], [[-1004, 8, 7]], [[0]])),
        ):
            with self.subTest(count=count):
                label = f"functions-list-repeat-{count}"
                entry = function_body(
                    [("items", "integer-list")],
                    [step("powered", repeat(count, ref("items"), call("square", "carry"))),
                     step("tail", ref("items"))], "powered", "integer-list")

                def oracle(items):
                    return [item ** (2 ** count) for item in items]

                request = function_request([square], entry, sample, [(args, oracle(*args)) for args in acceptance])
                rejected = ([None], [[True]], [[HIGH + 1]])
                if count:
                    # 32 fits after the first square and exceeds the result bound after the second.
                    rejected += ([[32]],)
                    self.solve_graph(f"{label}-overflow", {**request, "input": [[32]]}, reject=True,
                                     error="Program operation result out of range")
                self.check_function_graph(label, request, oracle, held_out, rejected=rejected)

    def test_function_rejects_direct_and_mutual_recursion(self):
        parameters = [("number", "integer")]
        entry = function_body(parameters, [step("answer", call("first", "number"))], "answer")
        for label, target in (("direct", "first"), ("mutual", "second")):
            with self.subTest(case=label):
                declarations = [{"name": "first", **function_body(
                    parameters, [step("answer", call(target, "number"))], "answer")}]
                if label == "mutual":
                    declarations.append({"name": "second", **function_body(
                        parameters, [step("answer", call("first", "number"))], "answer")})
                request = function_request(declarations, entry, [7], [([8], 8)])
                self.solve_graph(f"functions-recursion-{label}", request, reject=True, with_modules=False,
                                 error="Recursive task function: first")

    def test_function_rejects_invalid_types_and_out_of_scope_bindings(self):
        parameters = [("number", "integer"), ("items", "integer-list")]
        identity = {"name": "identity", **function_body(
            [("argument", "integer")], [step("private", ref("argument"))], "private")}
        arm = block(step("local", ref("number")), step("picked", ref("local")))
        valid = step("answer", conditional(ref("number"), arm, ref("number")))
        unknown = "Unknown or out-of-scope task binding"
        for label, steps, output, error in (
            ("call-type", [step("answer", call("identity", "items"))], "answer", "Task call argument type mismatch"),
            ("call-arity", [step("answer", call("identity"))], "answer", "Invalid array length: arguments"),
            ("result-type", [], "items", "Task function result differs from declared type"),
            ("condition-type", [step("answer", conditional(ref("items"), arm, ref("number")))],
             "answer", "Task graph condition must be an integer"),
            ("arm-type", [step("answer", conditional(ref("number"), arm, ref("items")))],
             "answer", "Task graph conditional arms must have the same result type"),
            ("arm-sibling", [step("answer", conditional(ref("number"), arm, ref("local")))],
             "answer", f"{unknown}: local"),
            ("arm-escape", [valid], "local", f"{unknown}: local"),
            ("forward-step", [step("answer", ref("later")), step("later", ref("number"))],
             "answer", f"{unknown}: later"),
            ("callee-local", [step("answer", call("identity", "number"))], "private", f"{unknown}: private"),
            ("carry-outside", [step("answer", repeat(0, ref("number"), ref("carry")))],
             "carry", f"{unknown}: carry"),
            ("carry-seed", [step("answer", repeat(0, ref("carry"), ref("number")))],
             "answer", f"{unknown}: carry"),
            ("zero-body-type", [step("answer", repeat(0, ref("number"), ref("items")))],
             "answer", "Task graph repeat requires a seed and body of the same type"),
            ("zero-body-scope", [step("answer", repeat(0, ref("number"), ref("missing")))],
             "answer", f"{unknown}: missing"),
        ):
            with self.subTest(case=label):
                entry = function_body(parameters, steps, output)
                request = function_request([identity], entry, [7, [2]], [([8, []], 8)])
                self.solve_graph(f"functions-{label}", request, reject=True, with_modules=False, error=error)

        capture = {**identity, "steps": [step("private", ref("number"))]}
        entry = function_body(parameters, [step("answer", call("identity", "number"))], "answer")
        request = function_request([capture], entry, [7, [2]], [([8, []], 8)])
        self.solve_graph("functions-caller-capture", request, reject=True, with_modules=False,
                         error=f"{unknown}: number")

    def test_function_text_maps_named_goals_to_same_program(self):
        combine = {"name": "combine", **function_body(
            [("prior", "integer"), ("extra", "integer")],
            [step("next", expr_stage("add $prior and $extra", type="integer"))], "next")}
        entry = function_body(
            [("start", "integer"), ("increment", "integer")],
            [step("adjusted", conditional(ref("increment"),
                                         block(step("seed", call("combine", "start", "increment")),
                                               step("rolled", repeat(2, ref("seed"), call("combine", "carry", "increment")))),
                                         ref("start"))),
             step("later", ref("increment"))], "adjusted")
        text = ("ENTRY (start: integer, increment: integer) -> integer\r\n"
                "\tLet adjusted be if (use increment) is positive then "
                "(block (let seed be call combine(start, increment); "
                "let rolled be repeat 2 from (use seed) do (call combine(carry, increment)))) "
                "otherwise (use start)\r\n"
                "Let later be use increment\r\nReturn adjusted\r\n\r\n"
                "Define combine(prior: integer, extra: integer) -> integer\r\n"
                "Let next be add $prior and $extra yielding integer\r\nReturn next")

        def oracle(start, increment):
            return start + 3 * max(0, increment)

        cases = ([1, 2], [7, -8])
        structured = function_request([combine], entry, [7, 5], [(args, oracle(*args)) for args in cases])
        written = {key: structured[key] for key in ("schemaVersion", "input", "acceptance")}
        written["text"] = text
        reply = self.solve_graph("functions-text", written)
        self.assert_exact(reply, self.solve_graph("functions-text-control", structured), "text and structured function graph")
        source = self.assert_graph_result("functions-text", reply, value=oracle(*written["input"]),
                                          module="functions", architecture="typed-task-functions-v1")
        held_out = ([4, 6], [500, -9])
        self.assert_export("functions-text-held-out", source, [(args, oracle(*args)) for args in held_out], function_arity=2)
        broken = {**written, "text": text.replace("call combine(carry, increment)", "call combine(later, increment)")}
        self.solve_graph("functions-text-forward-local", broken, reject=True,
                         error="Unknown or out-of-scope task binding: later")

    def test_function_request_accepts_full_list_sample_and_acceptance(self):
        entry = function_body([("items", "integer-list")], [], "items", "integer-list")
        sample = [LOW] * 2048
        request = function_request([], entry, [sample], [([sample], sample)])
        self.assertGreater(len(json.dumps(request, separators=(",", ":"))), 32768)
        reply = self.solve_graph("functions-max-list-request", request, with_modules=False)
        source = self.assert_graph_result("functions-max-list-request", reply, value=sample,
                                          module="functions", architecture="typed-task-functions-v1")
        other = [HIGH, LOW] * 1024
        self.assert_export("functions-max-list-request", source, [([other], other)], function_arity=1)

    def test_function_failed_acceptance_leaves_no_output(self):
        entry = function_body([("left", "integer"), ("right", "integer")], [], "left")
        request = function_request([], entry, [7, 9], [([3, 4], 3), ([5, 6], 6)])
        self.solve_graph("functions-acceptance-mismatch", request, reject=True, with_modules=False,
                         error="Task function acceptance mismatch at case 1")

    def test_list_solve_value_range_filters_inclusive_prefix_ranks(self):
        values = [LOW, LOW + 1, -3, -2, -1, 0, 1, 2, 3, HIGH - 1, HIGH]
        first = values * 4
        alternate = [2, -2, 0, HIGH, LOW, 2, 0, -2, HIGH, LOW, 2, -2, 0, 3, 3]
        for label, budget, output, filter_code, bounds, expected in (
            ("scan-window", 0, 0, 2, (-2, 2), [0, 1, 2] * 2),
            ("packed-window", 768, 0, 2, (-2, 2), [0, 1, 2] * 2),
            ("packed-count", 768, 1, 2, (-2, 2), 6),
            ("scan-full-domain", 0, 0, 0, (LOW, HIGH), values * 2),
            ("scan-low-singleton", 0, 0, 0, (LOW, LOW), [LOW, LOW]),
            ("scan-high-singleton", 0, 0, 0, (HIGH, HIGH), [HIGH, HIGH]),
        ):
            with self.subTest(case=label):
                spec = ranged(PREFIX(2, 3, 66, budget, filter_code=filter_code, output=output), *bounds)
                self.assert_exact(prefix_result(spec, first), expected, f"{label}: oracle control")
                examples = [(sample, prefix_result(spec, sample)) for sample in (first, alternate, [])]
                exports = {}
                for index, (sample, result) in enumerate(examples):
                    case = f"{label}-{index}"
                    reply = self.solve_list(case, {"requirement": spec, "values": sample})
                    self.assert_exact(reply["status"], 0, case)
                    self.assertEqual(reply["plan"]["frequency"]["counter"], "packed-table" if budget else "scan", case)
                    execution = reply["execution"]
                    self.assert_exact(execution["workspaceBytes"], budget, case)
                    self.assert_exact(execution["count"], result if output else len(result), case)
                    self.assert_exact(execution["items"], [] if output else result, case)
                    source = reply["source"]
                    self.assertIs(type(source), str, case)
                    exports.setdefault(source, case)
                for source, case in exports.items():
                    self.assert_export(case, source, examples)

    def test_zan_range_export_matches_independent_oracle(self):
        if not self.compile_zan:
            self.skipTest("enable --compile-zan to compile range exports through the shared SDK gate")
        samples = [[], [LOW, -2, -1, 0, 1, 2, 3, HIGH] * 4, [2, 0, HIGH, 2, 3, 0, LOW, 2, 0]]
        exports = []
        for budget in (0, 768):
            label = f"zan-range-{budget}"
            spec = ranged(PREFIX(2, 3, 66, budget, filter_code=2, target=1), -2, 2)
            response = self.solve_list(label, {"requirement": spec, "values": samples[1]})
            plan = response["plan"]
            self.assertEqual(plan["frequency"]["counter"], "packed-table" if budget else "scan")
            self.assert_exact(plan["valueRange"], spec["valueRange"], label)
            self.assert_exact(response["execution"]["items"], prefix_result(spec, samples[1]), label)
            exports.append({"label": label, "plan": plan, "source": response["source"], "values": samples})
        self.report = {"zanExports": 0, "zanVerification": {}}
        with patch.multiple(routing.occurrence.frequency, zan_source=validate_zan_range,
                            export_examples=lambda plan, samples: ((values, prefix_result(plan, values)) for values in samples)):
            self.verify_zan_exports(exports)

    def test_list_and_graph_reject_malformed_value_ranges(self):
        spec = PREFIX(2, 3, 66, 768)
        interval = {"minimum": -2, "maximum": 2}
        for label, invalid in (
            ("null", None), ("array", [-2, 2]), ("missing-minimum", {"maximum": 2}),
            ("missing-maximum", {"minimum": -2}), ("extra-endpoint", {**interval, "scope": "prefix"}),
            ("too-low", {**interval, "minimum": LOW - 1}), ("too-high", {**interval, "maximum": HIGH + 1}),
            ("reversed", {"minimum": 2, "maximum": -2}), ("fraction", {**interval, "minimum": -1.5}),
            ("boolean", {**interval, "maximum": True}), ("string", {**interval, "minimum": "-2"}),
            ("duplicate-minimum", interval),
        ):
            requirement = {**spec, "valueRange": invalid}
            requests = {"list": {"requirement": requirement, "values": [0]},
                        "graph": graph([0], [list_stage(requirement)])}
            for command, solve in (("list", self.solve_list), ("graph", self.solve_graph)):
                with self.subTest(case=label, command=command):
                    request = requests[command]
                    if label == "duplicate-minimum":
                        request = json.dumps(request).replace('"minimum": -2', '"minimum": -2, "minimum": -2')
                    solve(f"{command}-range-{label}", request, reject=True)

    def test_fork_and_join_bind_two_scalar_ports_in_order(self):
        selected = ranged(PREFIX(1, 3, 66, 768), -9, 9)
        third = PREFIX(3, 3, 66, 768, output=1)
        text = routing.LIST_TEXT.replace("Return the ordered list", "Return the count")
        stages = [list_stage(selected), {"kind": "list", "input": 0, "text": text},
                  expr_stage("sum of values", values=0), expr_stage("subtract x from y", x=1, y=2)]

        def oracle(values):
            items = prefix_result(selected, values)
            return sum(items) - prefix_result(third, items)

        samples = ([*routing.VALUES, 10, -10, 10, 10], [-4, 2, 2, -4, 11, 2, 2, -4], [], [2, 2, 2])
        self.check_graph("scalar-join", stages, samples, oracle)
        mixed = expr_stage("compute subtract subtract x from y from sum of values", values=-1, x=1, y=2)
        self.check_graph("mixed-join", [*stages[:-1], mixed], samples, lambda values: sum(values) - oracle(values))

    def test_single_stage_returns_a_structured_count(self):
        spec = ranged(PREFIX(2, 3, LISTS.MAX_ITEMS, 768, output=1), LOW, 0)
        samples = ([1, LOW, 0, LOW, 0, 1, 0, 1, 0], [HIGH, HIGH], [], [0] * LISTS.MAX_ITEMS)
        rejected = ([LOW - 1], [HIGH + 1], [0] * (LISTS.MAX_ITEMS + 1))
        self.check_graph("single-count", [list_stage(spec)], samples,
                         lambda values: prefix_result(spec, values), rejected=rejected)
        selected = PREFIX(1, LISTS.MAX_ITEMS, LISTS.MAX_ITEMS, 4096)
        self.check_graph("full-list-chain", [list_stage(selected), list_stage(selected, 0)],
                         ([0] * LISTS.MAX_ITEMS, list(range(LOW, HIGH + 1)), []), lambda values: values)
        count_stages = [list_stage({**selected, "output": 1}), expr_stage("x", x=0)]
        self.check_graph("original-values-domain", count_stages, ([1], []), len,
                         rejected=(None, {}, [True], [1.5], ["1"]))

    def test_list_to_list_chain_preserves_order_and_restarts_prefix_ranks(self):
        selected = ranged(PREFIX(2, 4, 66, 0), LOW, HIGH - 1)
        third = PREFIX(3, 3, 66, 768)
        stages = [list_stage(selected), {"kind": "list", "input": 0, "text": routing.LIST_TEXT}]
        first = [LOW, 2, 3, HIGH] * 3 + [HIGH, 3, LOW, 2, 2, LOW]

        def oracle(values):
            return prefix_result(third, prefix_result(selected, values))

        self.assert_exact(oracle(first), [3, LOW, 2], "list-chain oracle control")
        self.check_graph("list-chain", stages, (first, [2, LOW, 2, LOW, 2, LOW, 2, LOW], [], [2, 2, 2]), oracle)

    def test_maximum_stage_count_and_expression_list_result(self):
        stages = [expr_stage("negate values", values=index - 1) for index in range(7)]
        stages.append(expr_stage("positive items of values", values=6))
        self.check_graph("eight-stages", stages, ([LOW, 2, HIGH], [], [7, -5, 0]),
                         lambda values: [-value for value in values if value < 0])
        self.solve_graph("nine-stages", graph([], [*stages, expr_stage("negate values", values=7)]), reject=True)

    def test_expression_bounds_apply_before_final_count(self):
        spec = ranged(PREFIX(1, 66, 66, 0), LOW, HIGH - 1)
        stages = [list_stage(spec), expr_stage("count of square of values", values=0)]
        samples = ([-1000, 1000], [0] * 64 + [HIGH, HIGH], [])
        self.check_graph("expression-bounds", stages, samples, lambda values: len(prefix_result(spec, values)),
                         rejected=([-1001], [1001], [0] * 65, [0] * 67))

        spec = PREFIX(1, 2, 66, 0)
        stages = [expr_stage("negate values", values=-1), list_stage(spec, 0)]
        self.check_graph("list-stage-domain", stages, ([-HIGH, HIGH], []),
                         lambda values: prefix_result(spec, [-value for value in values]), rejected=([LOW],))

    def test_stage_failures_report_status_and_zero_based_index(self):
        good = list_stage(PREFIX(1, 3, 66, 768))
        tail = expr_stage("count of values", values=-1)
        for label, failure, status in (
            ("list-unknown", {"kind": "list", "input": 0, "text": f"{routing.LIST_TEXT}. Teleport the result"}, 1),
            ("list-ambiguous", {"kind": "list", "input": 0, "text": f"{routing.LIST_TEXT}. Return the count"}, 2),
            ("expression-unknown", expr_stage("teleport values", values=0), 1),
            ("expression-budget", expr_stage("negate " * routing.expression.NODE_LIMIT + "values", values=0), 3),
        ):
            with self.subTest(case=label):
                reply = self.solve_graph(label, graph(routing.VALUES, [good, failure, tail]))
                self.assert_graph_result(label, reply, status=status, stage=1)

    def test_invalid_references_ports_and_stage_shapes_fail_without_output(self):
        spec = PREFIX(1, 3, 66, 768)
        items = list_stage(spec)
        count = list_stage({**spec, "output": 1})
        for label, stages in (
            ("forward-reference", [list_stage(spec, 1), items]),
            ("self-reference", [items, expr_stage("count of values", values=1)]),
            ("bad-negative-reference", [list_stage(spec, -2)]),
            ("noninteger-reference", [items, expr_stage("count of values", values=0.5)]),
            ("boolean-reference", [count, expr_stage("x", x=False)]),
            ("scalar-from-original", [expr_stage("x", x=-1)]),
            ("list-stage-input-is-scalar", [count, list_stage(spec, 0)]),
            ("values-port-is-scalar", [count, expr_stage("sum of values", values=0)]),
            ("scalar-port-is-list", [items, expr_stage("x", x=0)]),
            ("missing-values-port", [expr_stage("sum of values")]),
            ("missing-y-port", [count, expr_stage("subtract x from y", x=0)]),
            ("unused-x-port", [count, expr_stage("sum of values", values=-1, x=0)]),
            ("unused-values-port", [count, expr_stage("x", x=0, values=-1)]),
            ("null-unused-port", [expr_stage("count of values", values=-1, y=None)]),
            ("both-list-forms", [{**items, "text": routing.LIST_TEXT}]),
            ("neither-list-form", [{"kind": "list", "input": -1}]),
            ("missing-list-input", [{"kind": "list", "requirement": spec}]),
            ("missing-frequency", [list_stage({key: value for key, value in spec.items() if key != "frequency"})]),
            ("wrong-prefix-scope", [list_stage({**spec, "frequency": {**spec["frequency"], "scope": "whole"}})]),
            ("non-python-structured", [list_stage({**spec, "target": 1})]),
            ("non-python-text", [{"kind": "list", "input": -1, "text": routing.LIST_TEXT.replace("Python", "Zan")}]),
            ("extra-expression-field", [{**expr_stage("values", values=-1), "input": -1}]),
            ("unknown-kind", [{**items, "kind": "filter"}]),
            ("missing-expression-text", [{"kind": "expression", "values": -1}]),
            ("stage-not-object", [None]),
        ):
            with self.subTest(case=label):
                self.solve_graph(label, graph([1, 1, -1], stages), reject=True)

    def test_malformed_graph_envelopes_and_raw_values_fail_without_output(self):
        valid = graph([1], [expr_stage("count of values", values=-1)])
        for label, request in (
            ("malformed-json", "{"), ("wrong-schema", {**valid, "schemaVersion": 3}),
            ("missing-schema", {key: value for key, value in valid.items() if key != "schemaVersion"}),
            ("missing-raw-values", {"schemaVersion": 2, "stages": valid["stages"]}),
            ("missing-stages", {"schemaVersion": 2, "values": valid["values"]}),
            ("extra-root-field", {**valid, "text": "count of values"}),
            ("duplicate-root-field", json.dumps(valid)[:-1] + ', "values": [1]}'),
            ("no-stages", {**valid, "stages": []}), ("stages-not-array", {**valid, "stages": {}}),
            *((f"invalid-values-{index}", {**valid, "values": values}) for index, values in enumerate(
                (None, {}, [True], [1.5], ["1"], [LOW - 1], [HIGH + 1], [0] * (LISTS.MAX_ITEMS + 1)))),
        ):
            with self.subTest(case=label):
                self.solve_graph(label, request, reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--compile-zan", action="store_true", help="compile generated Zan through the shared SDK gate")
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    TaskGraphTests.exe = arguments.exe.resolve()
    if not TaskGraphTests.exe.is_file():
        parser.error(f"executable does not exist: {TaskGraphTests.exe}")
    TaskGraphTests.compile_zan = arguments.compile_zan
    if arguments.compile_zan:
        TaskGraphTests.sdk = ROOT.parent / "zan-lang"
        TaskGraphTests.pwsh = shutil.which("pwsh")
        if TaskGraphTests.pwsh is None or not (TaskGraphTests.sdk / "scripts/build_gate.ps1").is_file():
            parser.error("--compile-zan requires PowerShell 7 and the current Zan SDK")
    scratch = ROOT / "_scratch"
    scratch.mkdir(exist_ok=True)
    TaskGraphTests.directory = Path(tempfile.mkdtemp(prefix="task-graph-", dir=scratch))
    result = unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2, exit=False).result
    if result.wasSuccessful():
        shutil.rmtree(TaskGraphTests.directory)
        return 0
    failures = "\n".join(f"{test}\n{traceback}" for test, traceback in (*result.failures, *result.errors))
    (TaskGraphTests.directory / "failures.log").write_text(failures, encoding="utf-8")
    print(f"Retained verifier inputs, outputs and logs in {TaskGraphTests.directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
