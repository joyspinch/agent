"""Verify the generated Python from a staged, digest-pinned method index."""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]


def read_acceptance(oracle, path, digest):
    def object_pairs(pairs):
        result = dict(pairs)
        oracle.require(len(result) == len(pairs), f"{path}: duplicate JSON field")
        return result

    with Path(path).open("rb") as stream:
        raw = stream.read(32769)
    oracle.require(0 < len(raw) <= 32768 and hashlib.sha256(raw).hexdigest() == digest,
                   f"{path}: requirement acceptance SHA-256 or size mismatch")
    document = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=object_pairs)
    oracle.fields(document, {"schemaVersion", "cases"}, "acceptance")
    oracle.schema(document, "acceptance")
    rows = document["cases"]
    oracle.require(type(rows) is list and len(rows) <= 128, "invalid acceptance case count")
    return rows


def acceptance_tasks(oracle, extension, frozen_tasks):
    parent, prior_path, prior_digest, path, digest = extension
    oracle.require(len(parent) == 64 and all(char in "0123456789abcdef" for char in parent), "invalid parent SHA-256")
    prior = read_acceptance(oracle, prior_path, prior_digest)
    rows = read_acceptance(oracle, path, digest)
    oracle.require(len(rows) > len(prior) and rows[:len(prior)] == prior,
                   "requirement extension must preserve and append to prior acceptance")
    texts = {oracle.normalize(text) for _, text, _, _ in frozen_tasks}
    for identifier, row in enumerate(rows):
        label = f"extension-{identifier}"
        oracle.fields(row, {"text", "status", "body"}, label)
        text = oracle.normalize(row["text"])
        oracle.require(text not in texts, f"{label}: duplicate requirement acceptance text")
        texts.add(text)
        status = oracle.integer(row["status"], label, 0, 2)
        body = row["body"]
        oracle.require(type(body) is list and len(body) <= 64 and bool(body) == (status == 0),
                       f"{label}: invalid acceptance body")
        stack = []
        for item in body:
            action = oracle.integer(item, label, -3, 14)
            if action < 0:
                stack.append(oracle.expression(action))
                continue
            kinds, _ = oracle.action_types(action)
            arity = len(kinds)
            oracle.require(len(stack) >= arity, f"{label}: missing acceptance operands")
            operands = stack[-arity:]
            del stack[-arity:]
            stack.append(oracle.expression(action, *operands))
        oracle.require(len(stack) == (1 if status == 0 else 0), f"{label}: invalid acceptance expression")
        yield label, text, status, stack[0] if stack else None


def verify(executable, index, digest, extension=None):
    spec = importlib.util.spec_from_file_location(
        "requirement_method_oracle", ROOT / "tests/test_requirement_methods.py"
    )
    methods = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(methods)
    oracle = methods.legacy
    frozen = (*methods.TASKS, *oracle.TASKS)
    tasks = [(identifier, text, 1 if tree is None else 0, tree) for identifier, text, _, tree in frozen]
    if extension is not None:
        tasks.extend(acceptance_tasks(oracle, extension, frozen))
    raw = index.read_bytes()
    oracle.require(hashlib.sha256(raw).hexdigest() == digest, "staged index digest mismatch")
    if raw.startswith(b"ZANRIDX1\x03\x00\x00\x00"):
        oracle.require(extension is not None, "incremental index requires --extension parent SHA-256")
        parent_digest = extension[0]
        oracle.require(raw[32:96] == parent_digest.encode("ascii"), "staged index parent SHA-256 mismatch")
        parent = index.with_name(f"requirement-{parent_digest}.rgi")
        oracle.require(hashlib.sha256(parent.read_bytes()).hexdigest() == parent_digest,
                       "staged index parent file SHA-256 mismatch")
    children = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    deadline = time.monotonic() + (90 if extension is None else 210)
    cases = 0
    with tempfile.TemporaryDirectory(prefix="requirement export ") as work:
        request = Path(work) / "request.json"
        output = Path(work) / "generated.json"
        for identifier, text, expected_status, tree in tasks:
            request.write_text(json.dumps({"schemaVersion": 1, "text": text}), encoding="utf-8")
            remaining = deadline - time.monotonic()
            oracle.require(remaining > 0, "export verification deadline exceeded")
            argv = [str(executable), "requirement-generate", str(index), str(request), str(output),
                    "--published-sha256", digest]
            child = subprocess.run(argv, cwd=work, capture_output=True, encoding="utf-8", errors="replace",
                                   timeout=min(remaining, 10), creationflags=children, check=False)
            diagnostics = child.stdout + child.stderr
            oracle.require(child.returncode == 0 and "memory leak detected" not in diagnostics.casefold(),
                           f"{identifier}: generation failed ({child.returncode}): {diagnostics.strip()}")
            response = oracle.load_json(output)
            output.unlink()
            oracle.fields(response, oracle.GENERATED_FIELDS, identifier)
            oracle.schema(response, identifier)
            oracle.require(response["architecture"] == "typed-compositional-program-v1", f"{identifier}: wrong architecture")
            work_count = oracle.integer(response["work"], identifier, 0, oracle.WORK_LIMIT)
            oracle.integer(response["ruleCount"], identifier, 0, work_count + 1)
            status = oracle.integer(response["status"], identifier, 0, 3)
            oracle.require(status == expected_status and response["key"] == oracle.key(tree),
                           f"{identifier}: unexpected prediction status or key")
            if tree is None:
                oracle.require(response["source"] == "", f"{identifier}: rejected prediction emitted source")
                continue
            try:
                function = oracle.restricted_function(response["source"], tree)
                for x, y, values in oracle.INPUTS:
                    operands = list(values)
                    actual = oracle.checked_value(function(x, y, operands))
                    expected = oracle.execute(tree, x, y, values)
                    oracle.require(type(actual) is type(expected) and actual == expected and operands == values,
                                   "incorrect result or modified input")
                    cases += 1
            except (ValueError, SyntaxError) as error:
                raise ValueError(f"{identifier}: {error}") from error
    oracle.require(hashlib.sha256(index.read_bytes()).hexdigest() == digest, "staged index changed during verification")
    if extension is None:
        print(f"REQUIREMENT-EXPORT-V1 {digest} tasks={len(tasks)} cases={cases}")
    else:
        parent, _, prior_digest, _, acceptance_digest = extension
        print(f"REQUIREMENT-EXTENSION-EXPORT-V1 {digest} parent={parent} prior={prior_digest} "
              f"acceptance={acceptance_digest} tasks={len(tasks)} cases={cases}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("index", type=Path)
    parser.add_argument("digest")
    parser.add_argument("--extension", nargs=5, metavar=("PARENT_SHA", "PRIOR", "PRIOR_SHA", "ACCEPTANCE", "ACCEPTANCE_SHA"))
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        parser.error("Run with Python -I -B")
    try:
        verify(args.executable.resolve(strict=True), args.index.resolve(strict=True), args.digest, args.extension)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Export verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
