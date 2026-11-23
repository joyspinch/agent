"""Verify schema 3 task-solve text graphs with Python -I -B and an existing --exe."""

import argparse
import ast
import importlib.util
import json
from math import isqrt
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


_spec = importlib.util.spec_from_file_location("task_graph_fixtures", Path(__file__).with_name("test_task_graph.py"))
graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(graph)

ROOT = graph.ROOT

EXPR = graph.routing.expression
expr = EXPR.expression
X, Y, VALUES = EXPR.X, EXPR.Y, EXPR.VALUES
LOW, HIGH, MAX_ITEMS = graph.LOW, graph.HIGH, graph.LISTS.MAX_ITEMS
COUNT = expr(14, VALUES)
ENERGY = expr(13, expr(10, VALUES))
ARCHITECTURE = "inferred-task-graph-v1"
LOOP_CARRY = -16
FIRST_LOCAL = -17


def request(text, values):
    return {"schemaVersion": 3, "text": text, "values": values}


def list_metadata(input_ref=-1, *, name="", result_type=1):
    return {"kind": "list", "type": result_type, "input": input_ref, "name": name}


def expression_metadata(tree, *, name="", **ports):
    return {"kind": "expression", "type": EXPR.expression_type(tree), "key": EXPR.key(tree), "name": name, **ports}


def conditional_metadata(test, condition, when_true, when_false, *, name=""):
    return {"kind": "conditional", "type": when_true["type"], "name": name, "test": test,
            "condition": condition, "whenTrue": when_true, "whenFalse": when_false}


def repeat_metadata(count, seed, body, *, name=""):
    return {"kind": "repeat", "type": seed["type"], "name": name, "count": count, "seed": seed, "body": body}


def block_metadata(*steps):
    return {"kind": "block", "type": steps[-1]["type"], "name": "", "stages": list(steps)}


class TaskTextTests(unittest.TestCase):
    setUpClass = classmethod(graph.TaskGraphTests.setUpClass.__func__)
    assert_exact = graph.TaskGraphTests.assert_exact
    solve = graph.TaskGraphTests.solve_graph
    write = graph.TaskGraphTests.write
    run_native = graph.TaskGraphTests.run_native
    validate_source = graph.TaskGraphTests.validate_source
    assert_export = graph.TaskGraphTests.assert_export

    def assert_result(self, label, reply, *, status=0, stage=-1, value=None, stages=()):
        result = reply["result"]
        self.assertIs(type(result["detail"]), str, label)
        expected = {"schemaVersion": 1, "architecture": ARCHITECTURE, "status": status,
                    "stage": stage, "detail": result["detail"], "source": ""}
        if status == 0:
            source = result["source"]
            self.assertIs(type(source), str, label)
            self.assertTrue(source.strip(), label)
            expected["source"] = source
            expected["value"] = {"type": 0, "scalar": value} if type(value) is int else {"type": 1, "items": value}
            self.assertIs(type(result["stages"]), list, label)
            self.assertEqual(len(result["stages"]), len(stages), label)
            for index, (actual, reference) in enumerate(zip(result["stages"], stages)):
                self.assert_stage_metadata(f"{label}.stages[{index}]", actual, reference)
            expected["stages"] = result["stages"]
        self.assert_exact(reply, {"schemaVersion": 1, "module": "text-graph", "result": expected}, label)
        return result

    def assert_stage_metadata(self, label, actual, reference, *, nested=False):
        self.assertIs(type(actual), dict, label)
        expected = dict(reference)
        expected_name = expected.pop("name")
        if nested and not expected_name:
            self.assertNotIn("name", actual, label)
        else:
            name = actual.get("name", "")
            self.assertIs(type(name), str, label)
            self.assertEqual(name.lower(), expected_name, label)
        if expected["kind"] == "expression":
            x, y = expected.pop("x", -2), expected.pop("y", -2)
            # The key and port metadata must agree even if the scalar ports are allocated in reverse order.
            if x != y and actual.get("y", -2) == x and actual.get("x", -2) == y:
                x, y = y, x
                expected["key"] = expected["key"].translate(str.maketrans("xy", "yx"))
            ports = (("x", x), ("y", y), ("values", expected.pop("values", -2)))
            if nested:
                expected.update({port: binding for port, binding in ports if binding != -2})
                self.assert_exact({key: value for key, value in actual.items() if key != "name"}, expected, label)
                return
            for port, binding in ports:
                self.assert_exact(actual.get(port, -2), binding, f"{label}.{port}")
        elif expected["kind"] in ("conditional", "repeat"):
            self.assertEqual(actual.keys() - {"name"}, expected.keys(), label)
            children = ("condition", "whenTrue", "whenFalse") if expected["kind"] == "conditional" else ("seed", "body")
            for part in children:
                self.assert_stage_metadata(f"{label}.{part}", actual[part], expected.pop(part), nested=True)
        elif expected["kind"] == "block":
            self.assertEqual(actual.keys(), expected.keys(), label)
            steps = expected.pop("stages")
            self.assertIs(type(actual["stages"]), list, label)
            self.assertEqual(len(actual["stages"]), len(steps), label)
            for index, (child, reference_child) in enumerate(zip(actual["stages"], steps)):
                self.assert_stage_metadata(f"{label}.stages[{index}]", child, reference_child, nested=True)
        self.assert_exact({key: actual[key] for key in expected}, expected, label)

    def check_text(self, label, text, stages, samples, oracle, *, rejected=()):
        examples = [(sample, oracle(sample)) for sample in samples]
        sample, value = examples[0]
        reply = self.solve(label, request(text, sample))
        result = self.assert_result(label, reply, value=value, stages=stages)
        for index, invalid in enumerate(rejected):
            self.solve(f"{label}-invalid-{index}", request(text, invalid), reject=True)
        self.assert_export(label, result["source"], examples, rejected=rejected)
        return result["stages"]

    def test_prefix_fan_out_and_ordered_scalar_join_with_original_list(self):
        selection = graph.ranged(graph.PREFIX(3, 3, MAX_ITEMS, 0), -5, 7)
        join = expr(4, expr(4, Y, X), COUNT)
        samples = ([8, -5, 7, 0, -5, 8, 7, 0, -5, 7, 0, 8, -6, -6, -6, 2],
                   [7, 7, 7, 7, -5, -5, -5, -5, 0, 5], [], [0, 0, 0])

        def oracle(values):
            picked = graph.prefix_result(selection, values)
            energy = EXPR.execute(ENERGY, None, None, picked)
            return EXPR.execute(join, len(picked), energy, values)

        self.assertEqual(oracle(samples[0]), 55)
        tally = expression_metadata(COUNT, name="tally", values=0)
        score = expression_metadata(ENERGY, name="score", values=0)
        for label, text, branches, x, y, inputs in (
            ("ordered", "Input is an integer list; rEtAiN each value at its third occurrence\r"
             "Then KEEP values between -5 and 7\nReturn the ordered list as PiCkEd. "
             "tHeN Compute count of result picked as Tally; Compute energy of result PICKED as score. "
             "Return subtract count of the supplied list from subtract result TALLY from result score.",
             (tally, score), 1, 2, samples),
            ("rearranged", "Keep values between -5 and 7; Return the ordered list as picked. "
             "Retain each value at its third occurrence. Compute energy of result picked as score. "
             "Compute count of result picked as tally. "
             "Return subtract count of values from subtract result tally from result score.",
             (score, tally), 2, 1, samples[1:] + samples[:1]),
        ):
            with self.subTest(case=label):
                stages = [list_metadata(name="picked"), *branches, expression_metadata(join, values=-1, x=x, y=y)]
                self.check_text(label, text, stages, inputs, oracle)

    def test_list_inputs_use_previous_named_and_original_results(self):
        negate = expr(8, VALUES)
        join = expr(4, expr(3, Y, COUNT), X)
        frequency = graph.routing.occurrence.frequency
        pairs = frequency.expected_plan({"minimum": 2, "maximum": 2, "maxItems": MAX_ITEMS,
                                         "budget": 0, "counter": "scan", "output": "count"})
        text = ("Compute negate values as flipped; "
                "From the previous result, Keep values between -8 and 5. Return the ordered list as window. "
                "Compute count of the previous result as clipped. "
                "Keep only negative values. Return the ordered list as negatives. "
                "From result WINDOW, Keep values that occur exactly twice. Return the count as pairs. "
                "Then Return subtract the previous result from add result clipped and count of result negatives.")
        stages = [expression_metadata(negate, name="flipped", values=-1), list_metadata(0, name="window"),
                  expression_metadata(COUNT, name="clipped", values=1), list_metadata(name="negatives"),
                  list_metadata(1, name="pairs", result_type=0), expression_metadata(join, x=4, y=2, values=3)]
        samples = ([8, -5, -5, 0, 0, 0, 3, 8, 8, -6, -6, 11, -4], [5, -8, 0, -5, 8, 8], [], [0, 0])

        def oracle(values):
            window = [item for item in EXPR.execute(negate, None, None, values) if -8 <= item <= 5]
            pair_count = frequency.execution(pairs, window)["count"]
            negatives = [value for value in values if value < 0]
            return EXPR.execute(join, pair_count, len(window), negatives)

        self.assertEqual(oracle(samples[0]), 14)
        self.check_text("list-bindings", text, stages, samples, oracle)

    def test_implicit_reference_uses_required_type_instead_of_stage_order(self):
        total = expr(13, VALUES)
        join = expr(4, COUNT, X)
        text = ("Keep only positive values. Return the ordered list as picked. "
                "Compute sum of the result as total. "
                "From the result, Keep values between 4 and 7. Return the ordered list as window. "
                "Return subtract the result from count of result window.")
        stages = [list_metadata(name="picked"), expression_metadata(total, name="total", values=0),
                  list_metadata(0, name="window"), expression_metadata(join, x=1, values=2)]
        samples = ([4, 0, -5, 6, 8, 4, 3], [], [0, 1, 1], [-7, -4, 7])

        def oracle(values):
            return sum(4 <= item <= 7 for item in values) - sum(item for item in values if item > 0)

        for index, sample in enumerate(samples):
            with self.subTest(values=sample):
                reply = self.solve(f"inferred-types-{index}", request(text, sample))
                result = self.assert_result(f"inferred-types-{index}", reply, value=oracle(sample), stages=stages)
                if index == 0:
                    self.assert_export("inferred-types", result["source"], [(items, oracle(items)) for items in samples])

    def test_implicit_reference_shares_source_and_respects_explicit_ports(self):
        text = ("Keep only positive values. Return the ordered list as picked. "
                "From the supplied list, Keep only negative values. Return the ordered list as negatives. "
                "Return add count of result picked and add count of the result and count of the result.")
        tree = expr(3, COUNT, expr(3, COUNT, COUNT))
        self.check_text("implicit-shared-list", text, [list_metadata(name="picked"), list_metadata(name="negatives"),
                        expression_metadata(tree, values=0)], ([6, 0, 5, 5, -4], [-4, -6], [1], []),
                        lambda values: 3 * sum(item > 0 for item in values))

        text = ("Compute count of values as tally. Compute sum of values as total. "
                "Return subtract result tally from add result total and the result.")
        reply = self.solve("implicit-two-scalar-bindings", request(text, [1, 1]))
        self.assert_result("implicit-two-scalar-bindings", reply, status=2, stage=2)

        text = ("Compute count of values. Return add the result and the result.")
        self.check_text("implicit-shared-scalar", text, [expression_metadata(COUNT, values=-1),
                        expression_metadata(expr(3, X, X), x=0)], ([6, -4], [0], []), lambda values: 2 * len(values))

    def test_implicit_reference_refuses_unknown_ambiguous_and_exhausted_bindings(self):
        scalar = "Compute count of values as tally. "
        listing = "Return the ordered list as picked. "
        two_lists = listing + "From the supplied list, Keep every value. Return the ordered list as copied. "
        for label, text, status, stage in (
            ("initial-expression", "Return count of the result", 1, 0),
            ("initial-list", "From the result, Keep every value", 1, 0),
            ("no-list-for-expression", scalar + "Return count of the result", 1, 1),
            ("no-list-for-selection", scalar + "From the result, Keep every value", 1, 1),
            ("no-scalar", listing + "Return add the result and the result", 1, 1),
            ("unknown-form", listing + "Return teleport the result", 1, 1),
            ("unresolved-explicit-reference", scalar + "Return add the result and result future", 1, 1),
            ("overloaded-expression", listing + scalar + "Return negate the result", 2, 2),
            ("different-list-sources", two_lists + "Return count of the result", 2, 2),
            ("different-list-inputs", two_lists + "From the result, Keep only negative values", 2, 2),
            ("different-scalar-sources", scalar + "Compute count of values. Return negate the result", 2, 2),
            ("exhausted", scalar + "Return " + "negate " * EXPR.NODE_LIMIT + "the result", 3, 1),
        ):
            with self.subTest(case=label):
                reply = self.solve(f"implicit-{label}", request(text, [-3, 0, 2, 2]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_continuation_infers_omitted_operands_from_typed_results(self):
        stem = ("Keep only positive values; Return the ordered list as picked. "
                "Compute count of values as tally. ")
        prefix = [list_metadata(name="picked"), expression_metadata(COUNT, name="tally", values=-1)]
        samples = ([-3, 0, 2, 2, 7], [4, -7, 6], [], [-1])
        cases = (
            ("sum", "Then compute sum", [expression_metadata(expr(13, VALUES), values=0)],
             lambda values: sum(item for item in values if item > 0)),
            ("method", "tHeN compute energy", [expression_metadata(ENERGY, values=0)],
             lambda values: sum(item * item for item in values if item > 0)),
            ("binary", "Then return subtract count of result picked from", [expression_metadata(expr(4, X, COUNT), x=1, values=0)],
             lambda values: sum(item <= 0 for item in values)),
            ("later-constraint", "Then compute negate as flipped. From result flipped, Keep every value",
             [expression_metadata(expr(8, VALUES), name="flipped", values=0), list_metadata(2)],
             lambda values: [-item for item in values if item > 0]),
            ("explicit", "Then compute sum of values", [expression_metadata(expr(13, VALUES), values=-1)], sum),
        )
        for label, suffix, stages, oracle in cases:
            with self.subTest(case=label):
                self.check_text(f"omitted-{label}", stem + suffix, [*prefix, *stages], samples, oracle)

    def test_continuation_refuses_missing_ambiguous_and_unfinished_bindings(self):
        scalar = "Compute count of values. "
        listing = "Return the ordered list. "
        two_lists = listing + "From values, Keep every value. "
        for label, text, status, stage in (
            ("initial", "Then compute sum", 1, 0),
            ("wrong-type", scalar + "Then compute sum", 1, 1),
            ("no-continuation", listing + "Compute sum", 1, 1),
            ("unknown-operation", listing + "Then compute teleport", 1, 1),
            ("missing-operation", listing + "Then compute", 1, 1),
            ("missing-explicit-reference", listing + "Then compute sum of result future", 1, 1),
            ("multiple-lists", two_lists + "Then compute sum", 2, 2),
            ("multiple-types", listing + scalar + "Then compute negate", 2, 2),
            ("exhausted", scalar + "Then return " + "negate " * EXPR.NODE_LIMIT, 3, 1),
        ):
            with self.subTest(case=label):
                reply = self.solve(f"omitted-{label}", request(text, [-3, 0, 2, 2]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_continuation_binds_two_omitted_operands_through_shared_grammar(self):
        listing = "Keep only positive values. Return the ordered list as picked. "
        scalar = "Compute count of values as tally. "
        list_stage = list_metadata(name="picked")
        count_stage = expression_metadata(COUNT, name="tally", values=-1)
        samples = ([-3, 0, 2, 2, 7], [4, -7, 6], [], [-1])
        doubled = expr(3, X, X)
        cases = (
            ("and", scalar + "Then compute add", [count_stage, expression_metadata(doubled, x=0)],
             lambda values: 2 * len(values)),
            ("of-and", scalar + "Then compute minimum", [count_stage, expression_metadata(expr(6, X, X), x=0)], len),
            ("from", listing + scalar + "Then compute subtract sum of",
             [list_stage, count_stage, expression_metadata(expr(4, X, expr(13, VALUES)), values=0, x=1)],
             lambda values: len(values) - sum(item for item in values if item > 0)),
            ("written-source", listing + scalar + "Then compute add count of the result and add",
             [list_stage, count_stage, expression_metadata(expr(3, COUNT, doubled), values=0, x=1)],
             lambda values: sum(item > 0 for item in values) + 2 * len(values)),
        )
        for label, text, stages, oracle in cases:
            with self.subTest(case=label):
                self.check_text(f"pair-{label}", text, stages, samples, oracle)

    def test_continuation_pair_refuses_ambiguous_bindings_and_observes_term_budget(self):
        scalar = "Compute count of values. "
        for label, text, status, stage in (
            ("tied-sources", scalar * 2 + "Then compute add", 2, 2),
            ("without-then", scalar + "Compute add", 1, 1),
            ("list-only", "Keep every value. Then compute add", 1, 1),
            ("within-term-budget", scalar + "Then " + "teleport " * 92, 1, 1),
            ("beyond-term-budget", scalar + "Then " + "teleport " * 93, 3, 1),
        ):
            with self.subTest(case=label):
                reply = self.solve(f"pair-{label}", request(text.strip(), [1, 1]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_single_operand_completion_takes_precedence_over_two(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("combine {0}", 0, 0, (0,), 0), EXPR.rule("combine {0} and {1}", 3, 0, (0, 0), 0, 1)))
        checkpoint = self.write("completion-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("completion-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                    "expressionCheckpoint": checkpoint.as_posix()})
        stem = "Compute count of values. Then compute combine"
        for label, suffix, tree, oracle in (
            ("single", "", expr(0, X), lambda values: -len(values)),
            ("pair", " the result and the result", expr(3, X, X), lambda values: 2 * len(values)),
        ):
            with self.subTest(case=label):
                sample = [7, -1, 3]
                document = self.write(f"completion-{label}-request", request(stem + suffix, sample))
                output = self.documents / f"completion-{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                stages = [expression_metadata(COUNT, values=-1), expression_metadata(tree, x=0)]
                result = self.assert_result(label, EXPR.load_json(output), value=oracle(sample), stages=stages)
                self.assert_export(label, result["source"], [(values, oracle(values)) for values in (sample, [4], [])])

    def test_later_stages_can_require_a_different_completion_tier(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("combine {0}", 8, 1, (1,), 0),
                      EXPR.rule("combine {0} and {1}", 3, 0, (0, 0), 0, 1)))
        checkpoint = self.write("retry-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("retry-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                "expressionCheckpoint": checkpoint.as_posix()})
        prefix = "Keep only positive values. Return the ordered list as picked. Compute count of values as tally. "
        preferred = "Then compute combine as chosen. "
        sample = [3, -5, 2]

        def solve(label, text):
            document = self.write(f"retry-{label}-request", request(text, sample))
            output = self.documents / f"retry-{label}-response.json"
            self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                            inputs=(modules, document, checkpoint, self.checkpoint))
            return EXPR.load_json(output)

        early = [list_metadata(name="picked"), expression_metadata(COUNT, name="tally", values=-1)]
        suffix = "Compute negate result chosen as inverted. Return add result inverted and result inverted."
        expected = [*early, expression_metadata(expr(3, X, X), name="chosen", x=1),
                    expression_metadata(expr(0, X), name="inverted", x=2), expression_metadata(expr(3, X, X), x=3)]
        explicit = "Then compute combine result tally and result tally as chosen. "
        control = solve("written-pair", prefix + explicit + suffix)
        self.assertEqual(control["result"]["status"], 0, control["result"])
        self.assert_result("written-pair", control, value=-12, stages=expected)
        recovered = solve("recovered-pair", prefix + preferred + suffix)
        self.assertEqual(recovered["result"]["status"], 0, recovered["result"])
        result = self.assert_result("recovered-pair", recovered, value=-12, stages=expected)
        self.assert_exact(recovered, control, "omitted and explicit pairs")
        self.assert_export("recovered-pair", result["source"], [(v, -4 * len(v)) for v in ([], [7], [-4, 1, 8, 2])])

        retained = solve("preferred-list", prefix + preferred + "Return negate result chosen.")
        self.assert_result("preferred-list", retained, value=[3, 2], stages=[*early,
                           expression_metadata(expr(8, VALUES), name="chosen", values=0),
                           expression_metadata(expr(8, VALUES), values=2)])

        ambiguous = solve("retried-scalar-tie", prefix + "Compute count of values as other. " + preferred + suffix)
        self.assert_result("retried-scalar-tie", ambiguous, status=2, stage=3)
        written = "Then compute combine result picked as chosen. "
        self.assert_result("written-list-mismatch", solve("written-list-mismatch", prefix + written + suffix), status=1, stage=4)

        two_omissions = "Compute square of result chosen as squared. Then compute subtract count of from result squared."
        recovered = solve("replay-later-omission", prefix + preferred + two_omissions)
        self.assertEqual(recovered["result"]["status"], 0, recovered["result"])
        self.assert_result("replay-later-omission", recovered, value=34, stages=[*expected[:3],
                           expression_metadata(expr(2, X), name="squared", x=2),
                           expression_metadata(expr(4, X, COUNT), x=3, values=0)])

        budget = solve("shared-budget", prefix + preferred + "Then compute sum as total. Return add result total and result chosen.")
        self.assert_result("shared-budget", budget, status=3, stage=2)

    def test_continuation_recovers_typed_interior_operands(self):
        listing = "Keep only positive values. Return the ordered list as picked. "
        scalar = "Compute count of values as tally. "
        prefix = [list_metadata(name="picked"), expression_metadata(COUNT, name="tally", values=-1)]
        total = expr(13, VALUES)
        samples = ([-3, 0, 2, 2, 7], [4, -7, 6], [], [-1])
        cases = (
            ("scalar", scalar, "Then return subtract from sum of values", prefix[1:],
             expression_metadata(expr(4, total, X), values=-1, x=0), lambda values: sum(values) - len(values)),
            ("nested-list", listing + scalar, "Then return subtract energy of from result tally", prefix,
             expression_metadata(expr(4, X, ENERGY), values=0, x=1),
             lambda values: len(values) - sum(item * item for item in values if item > 0)),
            ("insert-of", scalar, "Then return minimum and sum of values", prefix[1:],
             expression_metadata(expr(6, X, total), values=-1, x=0), lambda values: min(len(values), sum(values))),
            ("two-interior", scalar, "Then return subtract from add and sum of values", prefix[1:],
             expression_metadata(expr(4, expr(3, X, total), X), values=-1, x=0), sum),
            ("interior-and-tail", listing + scalar, "Then return subtract sum of from", prefix,
             expression_metadata(expr(4, X, total), values=0, x=1),
             lambda values: len(values) - sum(item for item in values if item > 0)),
        )
        for label, stem, suffix, stages, expected, oracle in cases:
            with self.subTest(case=label):
                self.check_text(f"interior-{label}", stem + suffix, [*stages, expected], samples, oracle)

    def test_interior_omission_respects_written_sources_and_refuses_same_type_ties(self):
        listing = "Keep only positive values. Return the ordered list as picked. "
        two_lists = listing + "From values, Keep only negative values. Return the ordered list as negatives. "
        text = two_lists + "Then return add count of and count of result picked."
        self.check_text("interior-written-list-port", text,
                        [list_metadata(name="picked"), list_metadata(name="negatives"),
                         expression_metadata(expr(3, COUNT, COUNT), values=0)],
                        ([1, -1], [3, 3, -4], [], [-1]), lambda values: 2 * sum(item > 0 for item in values))

        scalar = "Compute count of values as tally. "
        for label, text, status, stage in (
            ("two-lists", two_lists + scalar + "Then return subtract count of from result tally", 2, 3),
            ("two-scalars", scalar + "Compute sum of values as total. Then return subtract from result tally", 2, 2),
            ("wrong-type", listing + "Then return subtract from sum of values", 1, 1),
            ("without-then", scalar + "Return subtract from sum of values", 1, 1),
            ("unknown-written-reference", scalar + "Then return subtract from result future", 1, 1),
            ("unsupported-separator", scalar + "Then return add or result tally", 1, 1),
            ("chart-budget", scalar + "Then return " + "subtract from " * 32 + "result tally", 3, 1),
        ):
            samples = ([1, 1, -1, -1], [-3, 0, 2, 2]) if status == 2 else ([1],)
            for index, sample in enumerate(samples):
                with self.subTest(case=label, values=sample):
                    reply = self.solve(f"interior-{label}-{index}", request(text, sample))
                    self.assert_result(label, reply, status=status, stage=stage)

    def test_interior_recovery_checks_grammar_and_keeps_written_parse_precedence(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("choose and {0}", 0, 0, (0,), 0),
                      EXPR.rule("choose {0} and {1}", 3, 0, (0, 0), 0, 1),
                      EXPR.rule("blend {0} from {1} and checked", 3, 0, (0, 0), 0, 1),
                      EXPR.rule("blend from {0} {1} and checked", 4, 0, (0, 0), 0, 1)))
        checkpoint = self.write("interior-grammar-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("interior-grammar-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                         "expressionCheckpoint": checkpoint.as_posix()})
        sample = [7, -1, 3]
        for label, suffix, status in (
            ("written-first", "choose and result tally", 0),
            ("two-placements", "blend from result tally and checked", 2),
        ):
            with self.subTest(case=label):
                text = "Compute count of values as tally. Then compute " + suffix
                document = self.write(f"interior-{label}-request", request(text, sample))
                output = self.documents / f"interior-{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                reply = EXPR.load_json(output)
                if status == 0:
                    stages = [expression_metadata(COUNT, name="tally", values=-1), expression_metadata(expr(0, X), x=0)]
                    result = self.assert_result(label, reply, value=-len(sample), stages=stages)
                    self.assert_export(label, result["source"], [(values, -len(values)) for values in (sample, [4], [])])
                else:
                    self.assert_result(label, reply, status=status, stage=1)

    def test_later_stages_resolve_implicit_output_types(self):
        stem = ("Keep only positive values. Return the ordered list as picked. "
                "Compute count of values as tally. Compute negate the result as flipped. ")
        prefix = [list_metadata(name="picked"), expression_metadata(COUNT, name="tally", values=-1)]
        samples = ([-3, 0, 2, 2], [4, -7, 6], [], [-1])
        for label, suffix, stages, oracle in (
            ("force-list-two-hops", "Compute absolute value of the previous result as magnitude. "
             "From result magnitude, Keep every value.",
             [expression_metadata(expr(8, VALUES), name="flipped", values=0),
              expression_metadata(expr(9, VALUES), name="magnitude", values=2), list_metadata(3)],
             lambda values: [item for item in values if item > 0]),
            ("force-scalar", "Return subtract result tally from result flipped.",
             [expression_metadata(expr(0, X), name="flipped", x=1), expression_metadata(expr(4, Y, X), x=1, y=2)],
             lambda values: -2 * len(values)),
        ):
            with self.subTest(case=label):
                self.check_text(label, stem + suffix, [*prefix, *stages], samples, oracle)

    def test_conditional_signs_select_named_results_on_sample_and_held_out_inputs(self):
        samples = ([6, -2, 0], [-7, 2], [4, -4], [])
        total = expression_metadata(expr(13, VALUES), name="net", values=-1)
        condition = expression_metadata(X, x=0)
        when_true = expression_metadata(expr(3, X, COUNT), x=0, values=-1)
        when_false = expression_metadata(expr(0, X), x=0)
        tail = expression_metadata(expr(4, X, COUNT), x=1, values=-1)
        for test, matches in (("positive", lambda value: value > 0),
                              ("negative", lambda value: value < 0),
                              ("zero", lambda value: value == 0)):
            with self.subTest(test=test):
                text = (f"Compute sum of values as net. tHeN If compute the result is {test}, "
                        "then return add result NET and count of values, otherwise compute negate result net as Chosen. "
                        "Return subtract count of values from result CHOSEN.")

                def oracle(values):
                    net = sum(values)
                    chosen = net + len(values) if matches(net) else -net
                    return chosen - len(values)

                stage = conditional_metadata(test, condition, when_true, when_false, name="chosen")
                self.check_text(f"conditional-{test}", text, [total, stage, tail], samples, oracle)

    def test_conditional_skips_out_of_range_square_in_either_arm(self):
        boundary = isqrt(EXPR.LIMIT)
        large = [0] * (boundary + 1)
        at_limit = [1] + [0] * (boundary - 1)
        overflow = [1] + [0] * boundary
        stem = ("Keep every value. Return the count as tally. "
                "From values, Keep only positive values. Return the count as positives. ")
        plain = expression_metadata(X, x=0)
        square = expression_metadata(expr(2, X), x=0)
        condition = expression_metadata(X, x=1)
        prefix = [list_metadata(name="tally", result_type=0), list_metadata(name="positives", result_type=0)]

        def oracle(values):
            count = len(values)
            return count * count if any(value > 0 for value in values) else count

        for test, then_text, otherwise_text, when_true, when_false in (
            ("positive", "square of result tally", "result tally", square, plain),
            ("zero", "result tally", "square of result tally", plain, square),
        ):
            with self.subTest(test=test):
                label = f"conditional-lazy-{test}"
                text = stem + f"If result positives is {test}, then {then_text}, otherwise {otherwise_text}"
                stages = [*prefix, conditional_metadata(test, condition, when_true, when_false)]
                self.check_text(label, text, stages, (large, at_limit), oracle, rejected=(overflow,))
                reply = self.solve(f"{label}-at-limit", request(text, at_limit))
                self.assert_result(label, reply, value=oracle(at_limit), stages=stages)

    def test_later_stages_resolve_both_conditional_arm_types(self):
        stem = ("Keep only positive values. Return the ordered list as picked. "
                "Compute sum of values as total. If result total is positive, "
                "then compute negate the result, otherwise return square of the result as chosen.")
        samples = ([4, -1, 2], [-7, 2], [5, -5], [])
        prefix = [list_metadata(name="picked"), expression_metadata(expr(13, VALUES), name="total", values=-1)]
        condition = expression_metadata(X, x=1)
        label = "conditional-unconstrained"
        self.assert_result(label, self.solve(label, request(stem, samples[0])), status=2, stage=2)

        def list_oracle(values):
            positive = [value for value in values if value > 0]
            return [-item for item in positive] if sum(values) > 0 else [item * item for item in positive]

        def scalar_oracle(values):
            total = sum(values)
            chosen = -total if total > 0 else total * total
            return chosen - total

        for label, suffix, when_true, when_false, tail, oracle in (
            ("force-list", "From result chosen, Keep every value.", expression_metadata(expr(8, VALUES), values=0),
             expression_metadata(expr(10, VALUES), values=0), list_metadata(2), list_oracle),
            ("force-scalar", "Return subtract result total from result chosen.", expression_metadata(expr(0, X), x=1),
             expression_metadata(expr(2, X), x=1), expression_metadata(expr(4, Y, X), x=1, y=2), scalar_oracle),
        ):
            with self.subTest(case=label):
                stage = conditional_metadata("positive", condition, when_true, when_false, name="chosen")
                self.check_text(f"conditional-{label}", stem + " " + suffix, [*prefix, stage, tail], samples, oracle)

    def test_nested_conditionals_export_all_paths_and_evaluate_only_the_selected_path(self):
        text = ("Keep every value. Return the count as tally. "
                "From values, Keep only positive values. Return the count as positives. "
                "If result positives is zero, "
                "then ( If result tally is positive, then result tally, otherwise square of result tally ), "
                "otherwise (If square of result tally is positive, "
                "then (If result positives is positive, then negate result tally, otherwise square of result tally), "
                "otherwise result tally) as chosen. "
                "If result chosen is zero, then result tally, otherwise result chosen.")
        tally = expression_metadata(X, x=0)
        positives = expression_metadata(X, x=1)
        chosen = expression_metadata(X, x=2)
        square = expression_metadata(expr(2, X), x=0)
        negate = expression_metadata(expr(0, X), x=0)
        first_arm = conditional_metadata("positive", tally, tally, square)
        deepest = conditional_metadata("positive", positives, negate, square)
        second_arm = conditional_metadata("positive", square, deepest, tally)
        stages = [list_metadata(name="tally", result_type=0), list_metadata(name="positives", result_type=0),
                  conditional_metadata("zero", positives, first_arm, second_arm, name="chosen"),
                  conditional_metadata("zero", chosen, tally, chosen)]
        boundary = isqrt(EXPR.LIMIT)
        large = [0] * (boundary + 1)
        at_limit = [1] + [0] * (boundary - 1)
        overflow = [1] + [0] * boundary
        label = "conditional-nested-lazy"
        safe = self.assert_result(label, self.solve(label, request(text, large)), value=len(large), stages=stages)
        selected = self.assert_result(label, self.solve(f"{label}-at-limit", request(text, at_limit)),
                                      value=-len(at_limit), stages=stages)
        self.assert_exact(selected["stages"], safe["stages"], label)
        self.assertEqual(selected["source"], safe["source"], label)
        self.assert_export(label, safe["source"], [(large, len(large)), (at_limit, -len(at_limit)), ([], 0)],
                           rejected=(overflow,))
        self.solve(f"{label}-overflow", request(text, overflow), reject=True)

    def test_later_stages_resolve_nested_conditional_output_types(self):
        stem = ("Keep only positive values. Return the ordered list as picked. "
                "Compute sum of values as total. If result total is negative, then negate the result, "
                "otherwise (If result total is zero, then square of the result, "
                "otherwise negate the result) as chosen.")
        samples = ([4, -1, 2], [-7, 2], [5, -5], [])
        prefix = [list_metadata(name="picked"), expression_metadata(expr(13, VALUES), name="total", values=-1)]
        condition = expression_metadata(X, x=1)
        label = "conditional-nested-unconstrained"
        self.assert_result(label, self.solve(label, request(stem, samples[0])), status=2, stage=2)

        def list_oracle(values):
            picked = [value for value in values if value > 0]
            return [item * item if sum(values) == 0 else -item for item in picked]

        def scalar_oracle(values):
            return len(values) - sum(values)

        for label, suffix, negate, square, tail, oracle in (
            ("list", "From result chosen, Keep every value.", expression_metadata(expr(8, VALUES), values=0),
             expression_metadata(expr(10, VALUES), values=0), list_metadata(2), list_oracle),
            ("scalar", "Return add result chosen and count of values.", expression_metadata(expr(0, X), x=1),
             expression_metadata(expr(2, X), x=1), expression_metadata(expr(3, X, COUNT), x=2, values=-1), scalar_oracle),
        ):
            with self.subTest(result_type=label):
                nested = conditional_metadata("zero", condition, square, negate)
                stage = conditional_metadata("negative", condition, negate, nested, name="chosen")
                self.check_text(f"conditional-nested-{label}", stem + " " + suffix, [*prefix, stage, tail], samples, oracle)

    def test_nested_inactive_arm_can_make_the_graph_ambiguous(self):
        text = ("Compute count of values as tally. Compute sum of values as total. "
                "If result tally is positive, then result tally, "
                "otherwise (If result tally is zero, then the result, otherwise result tally).")
        label = "conditional-nested-ambiguous-binding"
        self.assert_result(label, self.solve(label, request(text, [7])), status=2, stage=2)

    def test_nested_conditionals_share_depth_chart_and_top_level_stage_limits(self):
        tally = expression_metadata(X, x=0)

        def tree(depth, leaf="result tally", leaf_binding=tally, *, first_leaf=None):
            if depth == 0:
                return first_leaf if first_leaf is not None else (leaf, leaf_binding)
            yes, yes_binding = tree(depth - 1, leaf, leaf_binding, first_leaf=first_leaf)
            no, no_binding = tree(depth - 1, leaf, leaf_binding)
            if depth > 1:
                yes, no = f"({yes})", f"({no})"
            return (f"If result tally is positive, then {yes}, otherwise {no}",
                    conditional_metadata("positive", tally, yes_binding, no_binding))

        over_depth, _ = tree(4)
        stem = "Compute count of values as tally. "
        label = "conditional-depth-limit"
        reply = self.assert_result(label, self.solve(label, request(stem + over_depth, [1])), status=3, stage=1)
        self.assertIn("three levels", reply["detail"])

        clause, binding = tree(3)
        # One chart for tally, fifteen per full depth-three tree, and one for each tail.
        chart_text = stem + f"{clause}. {clause}. Return result tally."
        chart_stages = [expression_metadata(COUNT, name="tally", values=-1), binding, binding, tally]
        label = "conditional-chart-limit"
        self.assert_result(label, self.solve(label, request(chart_text, [1])), value=1, stages=chart_stages)
        label = "conditional-chart-over-limit"
        self.assert_result(label, self.solve(label, request(chart_text + " Return result tally.", [1])),
                           status=3, stage=4)

        list_clause, list_binding = tree(3, "values", expression_metadata(VALUES, values=-1))
        # The original list occupies the list port, so only the earlier integer can fill the omitted operand.
        completed_leaf = expression_metadata(expr(3, COUNT, expr(2, X)), values=-1, x=0)
        completed_clause, completed_binding = tree(3, first_leaf=("add count of values and square of", completed_leaf))
        completion_text = stem + f"{list_clause}. {completed_clause}."
        label = "conditional-completion-at-chart-limit"
        self.assert_result(label, self.solve(label, request(completion_text, [1, 2, 3])), value=12,
                           stages=[chart_stages[0], list_binding, completed_binding])
        label = "conditional-completion-over-chart-limit"
        self.assert_result(label, self.solve(label, request(completion_text + " Return result tally.", [1, 2, 3])),
                           status=3, stage=3)

        repeat_stem = f"Keep every value. Return the count as tally. {clause}. {clause}. "
        seed = expression_metadata(X, x=0)
        repeat = repeat_metadata(1, seed, expression_metadata(expr(0, X), x=LOOP_CARRY))
        label = "repeat-written-at-chart-limit"
        self.assert_result(label, self.solve(label, request(repeat_stem +
                           "Repeat 1 times from (result tally), do (negate the loop result)", [1])),
                           value=-1, stages=[list_metadata(name="tally", result_type=0), binding, binding, repeat])
        label = "repeat-completion-over-chart-limit"
        self.assert_result(label, self.solve(label, request(repeat_stem +
                           "Repeat 1 times from (result tally), do (negate)", [1])), status=3, stage=3)

        stage_text = "Keep every value. Return the count as tally. " + "From values, Keep every value. " * 6 + clause
        stages = [list_metadata(name="tally", result_type=0), *[list_metadata() for _ in range(6)], binding]
        label = "conditional-stage-limit"
        self.assert_result(label, self.solve(label, request(stage_text, [1])), value=1, stages=stages)
        label = "conditional-stage-over-limit"
        self.assert_result(label, self.solve(label, request(stage_text + ". Return result tally.", [1])),
                           status=3, stage=8)

    def test_conditional_rejects_invalid_parts_before_execution(self):
        stem = "Compute count of values as tally. "
        for label, clause, status in (
            ("list-condition", "If values is positive, then result tally, otherwise result tally", 1),
            ("list-otherwise", "If result tally is positive, then result tally, otherwise negate values", 1),
            ("list-then", "If result tally is zero, then negate values, otherwise result tally", 1),
            ("unknown-inactive-then", "If result tally is zero, then teleport values, otherwise result tally", 1),
            ("unknown-inactive-otherwise", "If result tally is positive, then result tally, otherwise result future", 1),
            ("invalid-arm-before-overflow", "If square of sum of values is positive, "
             "then result tally, otherwise teleport values", 1),
            ("omitted-condition-operand", "Then If compute add is positive, then result tally, otherwise result tally", 1),
            ("unsupported-test", "If result tally is nonnegative, then result tally, otherwise result tally", 1),
            ("missing-otherwise", "If result tally is positive, then result tally", 1),
            ("missing-comma", "If result tally is positive, then result tally otherwise result tally", 1),
            ("unparenthesized", "If result tally is positive, then If result tally is zero, "
             "then result tally, otherwise result tally, otherwise result tally", 1),
            ("missing-close", "If result tally is zero, then (If result tally is positive, "
             "then result tally, otherwise result tally, otherwise result tally", 1),
            ("nested-list-condition", "If result tally is positive, then result tally, "
             "otherwise (If values is positive, then result tally, otherwise result tally)", 1),
            ("nested-inner-type-mismatch", "If result tally is positive, then result tally, "
             "otherwise (If result tally is zero, then negate values, otherwise result tally)", 1),
            ("nested-outer-type-mismatch", "If result tally is positive, then result tally, "
             "otherwise (If result tally is zero, then negate values, otherwise square of values)", 1),
            ("nested-inactive-forward-reference", "If result tally is positive, then result tally, "
             "otherwise (If result tally is zero, then result future, otherwise result tally)", 1),
            ("duplicate-name", "If result tally is positive, then result tally, otherwise result tally as TALLY", 2),
        ):
            with self.subTest(case=label):
                label = f"conditional-{label}"
                reply = self.solve(label, request(stem + clause, [HIGH]))
                self.assert_result(label, reply, status=status, stage=1)

    def test_repeat_scalar_uses_one_carry_and_exports_a_bounded_range(self):
        samples = ([3, -1, 0], [], [-7], [5, 5])
        prefix = expression_metadata(COUNT, name="tally", values=-1)
        seed = expression_metadata(expr(13, VALUES), values=-1)
        body = expression_metadata(expr(3, expr(3, X, X), Y), x=LOOP_CARRY, y=0)
        tail = expression_metadata(expr(4, Y, X), x=0, y=1)
        for count in (0, 1, 16):
            text = (f"Compute count of values as tally; tHeN RePeAt {count} times from (sum of values), "
                    "do (add add the loop result and the loop result and result TALLY) as accumulated; "
                    "Return subtract result tally from result accumulated")
            stages = [prefix, repeat_metadata(count, seed, body, name="accumulated"), tail]

            def oracle(values):
                return (2 ** count) * sum(values) + (2 ** count - 2) * len(values)

            label = f"repeat-scalar-{count}"
            source = None
            for i, sample in enumerate(samples):
                result = self.assert_result(label, self.solve(f"{label}-{i}", request(text, sample)),
                                            value=oracle(sample), stages=stages)
                if source is None:
                    source = result["source"]
                self.assertEqual(result["source"], source, label)
            solve = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "solve")
            loops = [node for node in ast.walk(solve) if isinstance(node, ast.For) and isinstance(node.iter, ast.Call)
                     and isinstance(node.iter.func, ast.Name) and node.iter.func.id == "range"]
            self.assertEqual(len(loops), 1, label)
            self.assertEqual(ast.dump(loops[0].iter), ast.dump(ast.parse(f"range({count})", mode="eval").body), label)
            self.assert_export(label, source, [(sample, oracle(sample)) for sample in samples])

    def test_repeat_list_flows_to_a_selection_and_checks_every_iteration(self):
        text = ("Repeat 3 times from (values), do (negate the loop result) as flipped; "
                "From result flipped, Keep only positive values")
        seed = expression_metadata(VALUES, values=-1)
        body = expression_metadata(expr(8, VALUES), values=LOOP_CARRY)
        self.check_text("repeat-list", text, [repeat_metadata(3, seed, body, name="flipped"), list_metadata(0)],
                        ([-8, 3, -8, 0], [3, 3], [], [-2]), lambda values: [-item for item in values if item < 0])

        square = expression_metadata(expr(10, VALUES), values=LOOP_CARRY)
        for count in (0, 2):
            with self.subTest(count=count):
                text = f"Repeat {count} times from (the supplied list), do (square of the loop result)"
                label = f"repeat-list-square-{count}"
                samples = ([100, -100, 0], [], [3, -2]) if count == 0 else ([31, -31, 0], [], [3, -2])
                self.check_text(label, text, [repeat_metadata(count, seed, square)], samples,
                                lambda values: [item ** (2 ** count) for item in values],
                                rejected=([32],) if count else ())

    def test_repeat_completes_one_trailing_operand_from_the_carry(self):
        samples = ([3, -1, 0], [], [-7], [5, 5])
        scalar_seed = expression_metadata(expr(13, VALUES), values=-1)
        tally = expression_metadata(COUNT, name="tally", values=-1)
        list_seed = expression_metadata(VALUES, values=-1)
        for label, prefix, seed, count, body, written, stages, oracle in (
            ("scalar", "Compute count of values as tally. ", "sum of values", 2,
             "subtract result tally from", "subtract result tally from the loop result",
             [tally, repeat_metadata(2, scalar_seed, expression_metadata(expr(4, Y, X), x=0, y=LOOP_CARRY))],
             lambda values: sum(values) - 2 * len(values)),
            ("list", "", "values", 3, "negate", "negate the loop result",
             [repeat_metadata(3, list_seed, expression_metadata(expr(8, VALUES), values=LOOP_CARRY))],
             lambda values: [-item for item in values]),
            ("insert-of", "", "values", 0, "square", "square of the loop result",
             [repeat_metadata(0, list_seed, expression_metadata(expr(10, VALUES), values=LOOP_CARRY))],
             lambda values: values),
        ):
            with self.subTest(case=label):
                stem = f"{prefix}Repeat {count} times from ({seed}), do "
                sample = samples[0]
                control = self.solve(f"repeat-{label}-written", request(stem + f"({written})", sample))
                self.assert_result(label, control, value=oracle(sample), stages=stages)
                inferred = self.solve(f"repeat-{label}-omitted", request(stem + f"({body})", sample))
                result = self.assert_result(label, inferred, value=oracle(sample), stages=stages)
                self.assert_exact(inferred, control, label)
                self.assert_export(label, result["source"], [(values, oracle(values)) for values in samples])

    def test_repeat_completion_keeps_written_precedence_and_reports_ambiguity(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("choose {0} checked", 0, 0, (0,), 0),
                      EXPR.rule("choose {0} checked {1}", 3, 0, (0, 0), 0, 1),
                      EXPR.rule("adjust {0} checked {1}", 3, 0, (0, 0), 0, 1),
                      EXPR.rule("adjust {0} checked of {1}", 4, 0, (0, 0), 0, 1),
                      EXPR.rule("shape {0}", -4, 1, (1,), 0),
                      EXPR.rule("shape {0}", 14, 0, (1,), 0),
                      EXPR.rule("halt {0} checked", 8, 1, (1,), 0),
                      EXPR.rule("halt {0} checked {1}", 3, 0, (0, 0), 0, 1)))
        checkpoint = self.write("repeat-completion-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("repeat-completion-modules", {"schemaVersion": 1,
                             "listCheckpoint": self.checkpoint.as_posix(), "expressionCheckpoint": checkpoint.as_posix()})
        sample = [7, -1, 3]
        stem = "Compute count of values as tally. Repeat 2 times from (result tally), do "
        for label, body, status, binding, oracle in (
            ("written-first", "choose result tally checked", 0,
             expression_metadata(expr(0, X), x=0), lambda values: -len(values)),
            ("two-completions", "adjust result tally checked", 2, None, None),
            ("written-type-mismatch", "halt shape values checked", 1, None, None),
            ("explicit-compatible", "halt shape values checked the loop result", 0,
             expression_metadata(expr(3, COUNT, X), values=-1, x=LOOP_CARRY), lambda values: 3 * len(values)),
        ):
            with self.subTest(case=label):
                document = self.write(f"repeat-{label}-request", request(stem + f"({body})", sample))
                output = self.documents / f"repeat-{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                reply = EXPR.load_json(output)
                if status != 0:
                    self.assert_result(label, reply, status=status, stage=1)
                    continue
                stages = [expression_metadata(COUNT, name="tally", values=-1),
                          repeat_metadata(2, expression_metadata(X, x=0), binding)]
                result = self.assert_result(label, reply, value=oracle(sample), stages=stages)
                self.assert_export(label, result["source"], [(values, oracle(values)) for values in (sample, [4], [])])

    def test_repeat_zero_still_requires_a_complete_unique_typed_plan(self):
        scalar = "Compute count of values as tally. "
        ambiguous = scalar + "Compute sum of values as total. "
        listing = scalar + "Return the ordered list as picked. "
        for label, text, status, stage in (
            ("over-limit", "Repeat 17 times from (values), do (negate the loop result)", 3, 0),
            ("large-count", "Repeat 9999999999999999 times from (values), do (the loop result)", 3, 0),
            ("negative", "Repeat -1 times from (values), do (the loop result)", 1, 0),
            ("missing-parentheses", "Repeat 1 times from values, do (the loop result)", 1, 0),
            ("empty-body", "Repeat 0 times from (values), do ()", 1, 0),
            ("unknown-body", "Repeat 0 times from (values), do (teleport the loop result)", 1, 0),
            ("wrong-type", "Repeat 0 times from (values), do (count of the loop result)", 1, 0),
            ("two-list-ports", "Repeat 0 times from (values), do (add count of values and count of the loop result)", 1, 0),
            ("carry-in-seed", "Repeat 0 times from (the loop result), do (values)", 1, 0),
            ("carry-after-loop", "Repeat 0 times from (values), do (the loop result). Count of the loop result", 1, 1),
            ("body-budget", "Repeat 0 times from (values), do (" + "negate " * EXPR.NODE_LIMIT + "the loop result)", 3, 0),
            ("ambiguous-body", ambiguous + "Repeat 0 times from (result tally), do (add the loop result and the result)", 2, 2),
            ("ambiguous-type", listing + "Repeat 0 times from (the result), do (negate the loop result)", 2, 2),
        ):
            with self.subTest(case=label):
                self.assert_result(label, self.solve(f"repeat-{label}", request(text, [1])), status=status, stage=stage)

        text = (listing + "Repeat 3 times from (the result), do (negate the loop result) as carried; "
                "From result carried, Keep every value")
        stages = [expression_metadata(COUNT, name="tally", values=-1), list_metadata(name="picked"),
                  repeat_metadata(3, expression_metadata(VALUES, values=1),
                                  expression_metadata(expr(8, VALUES), values=LOOP_CARRY), name="carried"), list_metadata(2)]
        self.check_text("repeat-later-type", text, stages, ([4, -1], [], [1]), lambda values: [-item for item in values])

    def test_nested_arm_blocks_are_lazy_and_resolve_parent_and_child_locals(self):
        text = ("Keep every value; Return the count as tally. "
                "From values, Keep only positive values; Return the count as positives. "
                "If result positives is positive, then (result tally as basecount; "
                "then (If result basecount is positive, then (square of result basecount as magnitude; "
                "then add result magnitude and result basecount), otherwise result basecount) as adjusted; "
                "then negate result adjusted), otherwise (negate result tally as basecount; "
                "then add result basecount and result tally) as chosen; Return result chosen")
        basecount = expression_metadata(X, x=FIRST_LOCAL)
        nested = conditional_metadata("positive", basecount, block_metadata(
            expression_metadata(expr(2, X), name="magnitude", x=FIRST_LOCAL),
            expression_metadata(expr(3, X, Y), x=FIRST_LOCAL - 1, y=FIRST_LOCAL)), basecount, name="adjusted")
        yes = block_metadata(expression_metadata(X, name="basecount", x=0), nested,
                             expression_metadata(expr(0, X), x=FIRST_LOCAL - 1))
        no = block_metadata(expression_metadata(expr(0, X), name="basecount", x=0),
                            expression_metadata(expr(3, X, Y), x=FIRST_LOCAL, y=0))
        chosen = conditional_metadata("positive", expression_metadata(X, x=1), yes, no, name="chosen")
        stages = [list_metadata(name="tally", result_type=0), list_metadata(name="positives", result_type=0),
                  chosen, expression_metadata(X, x=2)]
        boundary = isqrt(EXPR.LIMIT)
        samples = ([0] * (boundary + 1), [1, -2], [], [3, 1], [1] + [0] * (boundary - 2))
        overflow = [1] + [0] * boundary

        def oracle(values):
            return -(len(values) ** 2 + len(values)) if any(item > 0 for item in values) else 0

        label = "conditional-nested-block"
        self.check_text(label, text, stages, samples, oracle, rejected=(overflow,))
        selected = samples[-1]
        self.assert_result(label, self.solve(f"{label}-selected", request(text, selected)),
                           value=oracle(selected), stages=stages)

    def test_arm_blocks_prune_local_types_and_keep_complete_ambiguity(self):
        stem = ("Keep only positive values; Return the ordered list as picked. "
                "Compute count of values as tally. If result tally is positive, then ")
        stage = conditional_metadata("positive", expression_metadata(X, x=1), block_metadata(
            expression_metadata(expr(8, VALUES), name="flipped", values=0),
            expression_metadata(COUNT, values=FIRST_LOCAL)), expression_metadata(X, x=1))
        text = stem + "(negate the result as flipped; then count of result flipped), otherwise result tally"
        self.check_text("conditional-block-type", text, [list_metadata(name="picked"),
                        expression_metadata(COUNT, name="tally", values=-1), stage],
                        ([3, -1, 0, 5], [-1], []), lambda values: sum(item > 0 for item in values))

        second_scalar = "Compute sum of values as total. "
        for label, text, status, stage_index in (
            ("sibling-local", stem + "(result tally as hidden; then result hidden), otherwise result hidden", 1, 2),
            ("escaped-local", stem + "(result tally as hidden; then result hidden), otherwise result tally. Return result hidden", 1, 3),
            ("self-reference", stem + "(result hidden as hidden; then result hidden), otherwise result tally", 1, 2),
            ("forward-reference", stem + "(result future as hidden; then result tally as future; then result hidden), otherwise result tally", 1, 2),
            ("duplicate-local", stem + "(result tally as twin; then result twin as twin; then result twin), otherwise result tally", 2, 2),
            ("inactive-bad-stage", stem + "result tally, otherwise (teleport values as hidden; then result tally)", 1, 2),
            ("inactive-ambiguous-stage", second_scalar + stem + "result tally, otherwise "
             "(add the result and result tally as hidden; then result hidden)", 2, 3),
            ("missing-then", stem + "(result tally as hidden; result hidden), otherwise result tally", 1, 2),
        ):
            with self.subTest(case=label):
                self.assert_result(label, self.solve(f"conditional-block-{label}", request(text, [1])),
                                   status=status, stage=stage_index)

        aliases = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta")
        steps = [f"result tally as {name}" for name in aliases]
        for count in (8, 9):
            text = stem + "(" + "; then ".join([*steps[:count - 1], f"result {aliases[count - 2]}"]) + "), otherwise result tally"
            label = f"conditional-block-{count}-steps"
            reply = self.solve(label, request(text, [1]))
            if count == 9:
                self.assert_result(label, reply, status=3, stage=2)
            else:
                block = block_metadata(*(expression_metadata(X, name=name, x=1) for name in aliases[:count - 1]),
                                       expression_metadata(X, x=FIRST_LOCAL - (count - 2)))
                bound = conditional_metadata("positive", expression_metadata(X, x=1), block, expression_metadata(X, x=1))
                self.assert_result(label, reply, value=1, stages=[list_metadata(name="picked"),
                                   expression_metadata(COUNT, name="tally", values=-1), bound])

    def test_conditional_completes_operands_from_typed_outer_and_local_results(self):
        samples = ([4, -1, 2], [], [-7, 2], [5, -5])
        tally = expression_metadata(COUNT, name="tally", values=-1)
        count_ref = expression_metadata(X, x=0)
        flipped = expression_metadata(expr(8, VALUES), name="flipped", values=-1)
        arm_count = expression_metadata(COUNT, values=FIRST_LOCAL)
        nested = conditional_metadata("positive", arm_count,
                                      expression_metadata(expr(13, VALUES), values=FIRST_LOCAL), arm_count)
        local = conditional_metadata("positive", expression_metadata(COUNT, values=-1),
                                     block_metadata(flipped, nested), expression_metadata(COUNT, values=-1))
        for label, template, written, completions, stages, oracle in (
            ("outer", "Compute count of values as tally. If result tally is zero, then {}, otherwise {}.",
             ("negate result tally", "square of result tally"), ("negate", "square of"),
             [tally, conditional_metadata("zero", count_ref, expression_metadata(expr(0, X), x=0),
                                          expression_metadata(expr(2, X), x=0))], lambda values: len(values) ** 2),
            ("nested-local", "If count of values is positive, then (negate values as flipped; then "
             "(If count of result flipped is positive, then {}, otherwise {})), otherwise count of values.",
             ("sum of result flipped", "count of result flipped"), ("sum", "count of"),
             [local], lambda values: -sum(values)),
            ("separate-written-source", "Compute count of values as tally. If result tally is positive, "
             "then (negate values as flipped; then {}), otherwise result tally.",
             ("add the result and count of result flipped",), ("add the result and count of",),
             [tally, conditional_metadata("positive", count_ref, block_metadata(flipped,
              expression_metadata(expr(3, X, COUNT), x=0, values=FIRST_LOCAL)), count_ref)], lambda values: 2 * len(values)),
        ):
            with self.subTest(case=label):
                control = self.solve(f"arm-completion-{label}-written", request(template.format(*written), samples[0]))
                inferred = self.solve(f"arm-completion-{label}-inferred", request(template.format(*completions), samples[0]))
                self.assert_exact(inferred, control, label)
                result = self.assert_result(label, inferred, value=oracle(samples[0]), stages=stages)
                self.assert_export(label, result["source"], [(values, oracle(values)) for values in samples])

    def test_arm_completion_rejects_hidden_sources_and_preserves_structural_ambiguity(self):
        positive = "If count of values is positive, then "
        for label, text, status, stage in (
            ("original-is-not-implicit", positive + "sum, otherwise count of values", 1, 0),
            ("sibling-is-not-visible", positive + "(negate values as flipped; then sum), otherwise sum", 1, 0),
            ("no-forward-binding", positive + "(sum as total; then negate values as flipped; then result total), "
             "otherwise count of values", 1, 0),
            ("written-result-stays-outer", positive + "(negate values as flipped; then sum of the result), "
             "otherwise count of values", 1, 0),
            ("inactive-same-type", "Keep every value. Return the ordered list as kept. " + positive +
             "count of values, otherwise (result kept as localcopy; then count)", 2, 1),
        ):
            with self.subTest(case=label):
                reply = self.solve(f"arm-completion-{label}", request(text, [7]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_arm_completion_preserves_written_precedence_and_prunes_result_types(self):
        stem = ("Keep only positive values. Return the ordered list as picked. "
                "Compute sum of values as total. If result total is positive, then negate, otherwise square of as chosen.")
        samples = ([4, -1, 2], [-7, 2], [5, -5], [])
        label = "arm-completion-unconstrained"
        self.assert_result(label, self.solve(label, request(stem, samples[0])), status=2, stage=2)
        prefix = [list_metadata(name="picked"), expression_metadata(expr(13, VALUES), name="total", values=-1)]
        chosen = conditional_metadata("positive", expression_metadata(X, x=1),
                                      expression_metadata(expr(8, VALUES), values=0),
                                      expression_metadata(expr(10, VALUES), values=0), name="chosen")
        self.check_text("arm-completion-force-list", stem + " From result chosen, Keep every value.",
                        [*prefix, chosen, list_metadata(2)], samples,
                        lambda values: [-item if sum(values) > 0 else item * item for item in values if item > 0])

        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("choose {0} checked", 0, 0, (0,), 0),
                      EXPR.rule("choose {0} checked {1}", 3, 0, (0, 0), 0, 1),
                      EXPR.rule("shape {0}", -4, 1, (1,), 0),
                      EXPR.rule("shape {0}", 14, 0, (1,), 0),
                      EXPR.rule("halt {0} checked", 8, 1, (1,), 0),
                      EXPR.rule("halt {0} checked {1}", 3, 0, (0, 0), 0, 1)))
        checkpoint = self.write("arm-precedence-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("arm-precedence-modules", {"schemaVersion": 1,
                             "listCheckpoint": self.checkpoint.as_posix(), "expressionCheckpoint": checkpoint.as_posix()})
        stem = "Compute count of values as tally. If result tally is positive, then {}, otherwise result tally."
        tally = expression_metadata(COUNT, name="tally", values=-1)
        for label, arm, status, binding in (
            ("written-first", "choose result tally checked", 0, expression_metadata(expr(0, X), x=0)),
            ("written-type-mismatch", "halt shape values checked", 1, None),
            ("explicit-compatible", "halt shape values checked result tally", 0,
             expression_metadata(expr(3, COUNT, X), values=-1, x=0)),
        ):
            with self.subTest(case=label):
                document = self.write(f"arm-{label}-request", request(stem.format(arm), samples[0]))
                output = self.documents / f"arm-{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                reply = EXPR.load_json(output)
                if status != 0:
                    self.assert_result(label, reply, status=status, stage=1)
                    continue
                count_ref = expression_metadata(X, x=0)
                stages = [tally, conditional_metadata("positive", count_ref, binding, count_ref)]
                multiplier = -1 if label == "written-first" else 2
                result = self.assert_result(label, reply, value=multiplier * len(samples[0]), stages=stages)
                self.assert_export(label, result["source"], [(values, multiplier * len(values)) for values in samples])

    def test_schema_two_rejects_conditional_stage_kind(self):
        condition = graph.expr_stage("sum of values", values=-1)
        count = graph.expr_stage("count of values", values=-1)
        stage = {"kind": "conditional", "test": "positive", "condition": condition,
                 "whenTrue": count, "whenFalse": condition}
        self.solve("conditional-schema-two", graph.graph([3], [stage]), reject=True)

    def test_joint_search_reports_divergence_of_complete_graphs(self):
        stem = ("Keep only positive values. Return the ordered list as picked. "
                "Compute count of values as tally. Compute negate the result as flipped. ")
        for label, text, status, stage in (
            ("no-graph", stem + "Return add result flipped and count of result flipped", 1, 3),
            ("later-divergence", stem + "From result flipped, Keep every value. Return count of the result", 2, 4),
            ("same-type-different-edges", "Keep only positive values. Return the ordered list as picked. "
             "From the supplied list, Keep only negative values. Return the ordered list as negatives. "
             "Compute negate the result as flipped. Return count of result flipped", 2, 2),
        ):
            with self.subTest(case=label):
                reply = self.solve(label, request(text, [-3, -4, 2, 2]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_grammar_alternatives_keep_both_types_and_deduplicate_identical_graphs(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend([EXPR.rule("negate {0}", action, 0, (1,), 0) for action in (13, 14)])
        rules.append(EXPR.rule("compute negate {0}", 8, 1, (1,), 0))
        checkpoint = self.write("overloaded-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("overloaded-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                    "expressionCheckpoint": checkpoint.as_posix()})
        for label, suffix in (
            ("prune-two-scalar-roots", "From result flipped, Keep every value"),
            ("keep-two-scalar-roots", "Return add result flipped and result flipped"),
        ):
            with self.subTest(case=label):
                text = "Compute negate values as flipped. " + suffix
                document = self.write(f"{label}-request", request(text, [1, 1]))
                output = self.documents / f"{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                reply = EXPR.load_json(output)
                if label == "prune-two-scalar-roots":
                    stages = [expression_metadata(expr(8, VALUES), name="flipped", values=-1), list_metadata(0)]
                    result = self.assert_result(label, reply, value=[-1, -1], stages=stages)
                    self.assert_export(label, result["source"], [([1, 1], [-1, -1]), ([9, -2], [-9, 2]), ([], [])])
                else:
                    self.assert_result(label, reply, status=2, stage=0)

    def test_joint_search_budget_refuses_an_unfinished_graph(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.extend((EXPR.rule("negate {0}", 13, 0, (1,), 0), EXPR.rule("adapt {0}", -4, 0, (0,), 0),
                      EXPR.rule("adapt {0}", 14, 0, (1,), 0)))
        checkpoint = self.write("budget-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("budget-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                "expressionCheckpoint": checkpoint.as_posix()})
        # The three overloaded producers make nine distinct port layouts reachable at each following stage.
        producers = [f"Compute negate values as {name}" for name in ("alpha", "beta", "gamma")]
        consume = "Compute add adapt result alpha and add adapt result beta and adapt the result"
        for label, count, status, stage in (("complete-ambiguity", 4, 2, 2), ("incomplete-budget", 5, 3, 6)):
            with self.subTest(case=label):
                document = self.write(f"{label}-request", request(". ".join([*producers, *([consume] * count)]), [1, 2]))
                output = self.documents / f"{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                self.assert_result(label, EXPR.load_json(output), status=status, stage=stage)

    def test_list_defaults_preserve_all_values_in_input_order(self):
        full = [HIGH, LOW, 0, 0] * (MAX_ITEMS // 4)
        stages = [list_metadata()]
        text = "Keep every value"
        small = [3, 3, -2, 0, -2, 3]
        inferred = self.check_text("list-defaults", text, stages, (full, small, []), list,
                                   rejected=([0] * (MAX_ITEMS + 1),))
        self.check_text("list-empty", text, stages, ([], small), list)
        self.assert_exact(inferred[0]["requirement"], {
            "filter": 0, "output": 0, "target": 0, "occurrence": -3,
            "maxItems": MAX_ITEMS, "workspaceBytes": 0,
        }, "list defaults")

    def test_repeated_scalar_reference_at_eight_stage_limit(self):
        negate = expr(0, X)
        double = expr(3, X, X)
        clauses = ["Count of values", "Compute absolute value of the previous result",
                   *(["Compute negate the previous result"] * 5),
                   "Return add the previous result and the previous result"]
        stages = [expression_metadata(COUNT, values=-1), expression_metadata(expr(1, X), x=0),
                  *(expression_metadata(negate, x=index) for index in range(1, 6)), expression_metadata(double, x=6)]
        self.check_text("eight-stages", "; ".join(clauses), stages, ([0, -4, 0, 9], [], [0]),
                        lambda values: -2 * len(values))
        text = "; ".join([*clauses, "Compute negate the previous result"])
        reply = self.solve("ninth-stage", request(text, [0]))
        self.assert_result("ninth-stage", reply, status=3, stage=8)

    def test_bare_expression_enforces_runtime_list_and_intermediate_bounds(self):
        tree = expr(14, expr(10, VALUES))
        samples = ([-1000, 1000] + [0] * 62, [1, -1, 0], [])
        self.check_text("runtime-bounds", "count of square of values", [expression_metadata(tree, values=-1)],
                        samples, lambda values: EXPR.execute(tree, None, None, values),
                        rejected=([0] * 65, [-1001]))

    def test_inference_failures_report_status_without_partial_results(self):
        base_list = "Return the ordered list as kept. "
        base_scalar = "Compute count of values as tally. "
        for label, text, status, stage in (
            ("unknown-reference", base_list + "Compute count of result missing. Return count of values", 1, 1),
            ("forward-reference", "Compute count of result later. Return the ordered list as later", 1, 0),
            ("no-previous-result", "Compute count of the previous result", 1, 0),
            ("unsupported-expression", base_list + "Compute teleport values. Return count of values", 1, 1),
            ("scalar-for-list-stage", base_scalar + "From result tally, Keep every value", 1, 1),
            ("list-for-scalar-port", base_list + base_scalar + "Return subtract result kept from result tally", 1, 2),
            ("two-list-ports", base_list + "Return subtract count of result kept from count of values", 1, 1),
            ("three-scalar-ports", base_scalar + "Compute sum of values as total. Compute energy of values as energy. "
             "Return add result tally and subtract result total from result energy", 1, 3),
            ("invalid-label", "Compute count of values as two words", 1, 0),
            ("duplicate-alias", base_list + "Compute count of values as KEPT", 2, 1),
            ("list-conflict", "Keep only positive values; Keep only negative values. Return the ordered list", 2, 0),
            ("expression-budget", base_list + "Compute " + "negate " * EXPR.NODE_LIMIT + "values", 3, 1),
        ):
            with self.subTest(case=label):
                reply = self.solve(label, request(text, [-3, 0, 2, 2]))
                self.assert_result(label, reply, status=status, stage=stage)

    def test_ambiguous_expression_reports_status_without_choosing_a_rule(self):
        methods = graph.routing.methods
        base, _ = methods.read_config(EXPR.load_json(graph.routing.COURSE))
        rules = methods.checkpoint(EXPR.load_json(base), 1)
        rules.append(EXPR.rule("sum of {0}", 14, 0, (1,), 0))
        self.assertEqual(methods.parse(rules, "sum of values"), (2, None))
        checkpoint = self.write("ambiguous-checkpoint", EXPR.checkpoint_document(rules))
        modules = self.write("ambiguous-modules", {"schemaVersion": 1, "listCheckpoint": self.checkpoint.as_posix(),
                                                   "expressionCheckpoint": checkpoint.as_posix()})
        for label, text in (
            ("ambiguous-expression", "Compute count of values as tally. Return sum of values"),
            ("ambiguous-with-unique-source", "Return the ordered list. Return sum of the result"),
            ("ambiguous-inactive-then", "Compute count of values as tally. "
             "If result tally is zero, then sum of values, otherwise result tally"),
            ("ambiguous-inactive-otherwise", "Compute count of values as tally. "
             "If result tally is positive, then result tally, otherwise sum of values"),
        ):
            with self.subTest(case=label):
                document = self.write(f"{label}-request", request(text, [9, -2]))
                output = self.documents / f"{label}-response.json"
                self.run_native(label, "task-solve", modules, document, output=output, cwd=ROOT,
                                inputs=(modules, document, checkpoint, self.checkpoint))
                self.assert_result(label, EXPR.load_json(output), status=2, stage=1)

    def test_malformed_envelopes_and_raw_values_exit_without_output(self):
        valid = request("count of values", [0])
        for label, document in (
            ("malformed-json", "{"), ("root-array", [valid]), ("wrong-version", {**valid, "schemaVersion": 2}),
            *((f"missing-{field}", {key: value for key, value in valid.items() if key != field}) for field in valid),
            ("extra-field", {**valid, "stages": []}), ("text-not-string", {**valid, "text": ["count of values"]}),
            ("duplicate-field", json.dumps(valid)[:-1] + ', "text": "count of values"}'),
            *((f"invalid-values-{index}", {**valid, "values": values}) for index, values in enumerate(
                ({}, [True], [1.5], ["1"], [LOW - 1], [HIGH + 1]))),
        ):
            with self.subTest(case=label):
                self.solve(label, document, reject=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    arguments, unittest_args = parser.parse_known_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    TaskTextTests.exe = arguments.exe.resolve()
    if not TaskTextTests.exe.is_file():
        parser.error(f"executable does not exist: {TaskTextTests.exe}")
    scratch = ROOT / "_scratch"
    scratch.mkdir(exist_ok=True)
    TaskTextTests.directory = Path(tempfile.mkdtemp(prefix="task-text-", dir=scratch))
    result = unittest.main(argv=[sys.argv[0], *unittest_args], verbosity=2, exit=False).result
    if result.wasSuccessful():
        shutil.rmtree(TaskTextTests.directory)
        return 0
    failures = "\n".join(f"{test}\n{traceback}" for test, traceback in (*result.failures, *result.errors))
    (TaskTextTests.directory / "failures.log").write_text(failures, encoding="utf-8")
    print(f"Retained verifier inputs, outputs and logs in {TaskTextTests.directory}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
