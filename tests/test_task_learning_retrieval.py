"""Verify signed task learning with loopback retrieval and an existing executable."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
from threading import Event, Thread
from time import sleep
from urllib.parse import parse_qs, unquote_plus, urlsplit


_spec = importlib.util.spec_from_file_location(
    "task_learning_inbox", Path(__file__).with_name("test_task_learning_inbox.py")
)
inbox = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inbox)
queue = inbox.queue
learning = queue.task_learning
p09 = learning.p09
routing = inbox.routing
load_json = inbox.load_json
sha256 = inbox.sha256

QUERY = "absolute value + magnitude & distance"
AUTOMATIC_QUERY = "magnitude total of integer list integer result"
TITLE = "Absolute deviation"
EXTRACT = 'The "L1 norm" adds absolute values.\nFor example, {sum |x|} gives the total magnitude.'
FAILED_TITLE = "Unavailable mirror"
FAILED_EXTRACT = "Excerpt delivered with a failing HTTP status."
UNUSED_TITLE = "Unvisited mirror"
UNUSED_EXTRACT = "Excerpt available only from the skipped source."
EMPTY_RESPONSE = b'{"query":{"pages":[]}}'
HTTP_ERROR = "Learning retrieval returned HTTP 503"
TRANSPORT_ERROR = "Learning retrieval transport failed"
EMPTY_ERROR = "Learning retrieval returned no valid public excerpt"
REDIRECT_TARGET = "/redirect-target"
PRIVATE_BINDING = "retrievalprivatebinding"
ALTERNATE_BINDING = "alternateprivatebinding"


def wiki_response(title, extract, *, page_id=123):
    return json.dumps({"query": {"pages": [
        {"pageid": page_id, "ns": 0, "title": title, "extract": extract},
    ]}}).encode("utf-8") + b"\n"


WIKI_RESPONSE = wiki_response(TITLE, EXTRACT)


@contextmanager
def loopback(service, calls, status, body, *, location=None, respond_after=None):
    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append((service, self.command, self.path, tuple(self.headers.items()), payload))
            if respond_after is not None and not respond_after.wait(4):
                return
            redirected = location is not None and self.path == location
            response = WIKI_RESPONSE if redirected else body
            self.send_response(200 if redirected else status)
            if location is not None and not redirected:
                self.send_header("Location", location)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            try:
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = respond

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def retrieval(port, query=QUERY):
    source = {"host": "127.0.0.1", "port": port, "transport": "loopback-http", "timeoutMs": 4000}
    if query is not None:
        source["query"] = query
    return source


def check_wiki_url(test, url, query):
    parsed = urlsplit(url)
    test.assertEqual(parsed.path, "/w/api.php")
    test.assertEqual(parsed.fragment, "")
    expected = {"action": "query", "generator": "search", "gsrsearch": query, "gsrnamespace": "0",
                "gsrlimit": "1", "prop": "extracts", "exintro": "1", "explaintext": "1", "exchars": "350",
                "exlimit": "1", "format": "json", "formatversion": "2"}
    test.assertEqual(parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True),
                     {name: [value] for name, value in expected.items()})
    return parsed


def check_privacy(test, headers, wire, private_tasks):
    header_names = {name.casefold() for name, _ in headers}
    test.assertFalse(header_names & {"authorization", "proxy-authorization", "cookie", "referer"})
    visible = wire + "\n" + "\n".join(f"{name}: {value}" for name, value in headers)
    for secret in (PRIVATE_BINDING, ALTERNATE_BINDING, "nonnegative tally", "parentSha256", "priorAcceptance",
                   str(test.private_a), str(test.documents)):
        test.assertNotIn(secret.casefold(), visible.casefold())
    compact = re.sub(r"\s+", "", visible)
    for task in private_tasks:
        test.assertNotIn(task["text"], visible)
        test.assertNotIn(task["text"].removeprefix(p09.PREFIX).removesuffix(p09.SUFFIX), visible)
        for row in (task["input"], *task["acceptance"]):
            test.assertNotIn(json.dumps(row["values"], separators=(",", ":")), compact)


def check_source_request(test, call, private_tasks, *, query=QUERY):
    _, method, target, headers, payload = call
    test.assertEqual((method, payload), ("GET", b""))
    parsed = check_wiki_url(test, target, query)
    test.assertEqual((parsed.scheme, parsed.netloc), ("", ""))
    check_privacy(test, headers, unquote_plus(target), private_tasks)


def check_calls(test, calls, sources, private_tasks, *, coach=False, queries=None):
    expected = [(source, "GET") for source in sources]
    if coach:
        expected.append(("coach", "POST"))
    test.assertEqual([(service, method) for service, method, *_ in calls], expected)
    if queries is None:
        queries = [QUERY] * len(sources)
    for call, query in zip(calls[:len(sources)], queries, strict=True):
        check_source_request(test, call, private_tasks, query=query)


def contains_extract(value, extract):
    if isinstance(value, dict):
        return any(contains_extract(item, extract) for item in value.values())
    if isinstance(value, list):
        return any(contains_extract(item, extract) for item in value)
    return value == extract


def check_coach_request(test, call, directory, lesson, private_tasks, *, excluded=(), extract=EXTRACT):
    service, method, path, headers, payload = call
    test.assertEqual((service, method), ("coach", "POST"))
    queue.check_request(test, (path, "authorization" in {name.casefold() for name, _ in headers}, payload),
                        directory, lesson)
    test.assertLessEqual(len(payload), 4096)
    messages = json.loads(payload)["messages"]
    test.assertEqual([message["role"] for message in messages], ["system", "user"])
    for message in messages:
        test.assertEqual(set(message), {"role", "content"})
        test.assertIsInstance(message["content"], str)
        for text in excluded:
            test.assertNotIn(text, message["content"])
    user_prompt = messages[1]["content"]
    constraints = (
        "Return only compact JSON with exactly schemaVersion:2 and lessons:[one lesson].",
        f'pattern:"{lesson["pattern"]}",type:0,slots:[1],examples:[four examples]',
        "inputs:[one list value] and expected:one value",
        'List values are {"type":1,"items":[integers]}; scalar values are {"type":0,"scalar":integer}.',
        "using only existing operations",
        "Lists support elementwise negation, absolute value and square, positive and nonnegative filters, sum and count.",
        "Scalars support negation, absolute value, square, addition, subtraction, multiplication, minimum and maximum.",
        "Use empty and mixed-sign lists, include zero, and use distinct inputs with integers from -9 to 9.",
        "Do not include code, identifiers for operations, extra fields, or reasoning.",
    )
    end = 0
    for constraint in constraints:
        start = user_prompt.find(constraint, end)
        test.assertGreaterEqual(start, end, constraint)
        end = start + len(constraint)
    # The contract leaves the label and JSON container of the appended data unspecified.
    decoder = json.JSONDecoder()
    for match in re.finditer(r'[{\["]', user_prompt[end:]):
        try:
            value, _ = decoder.raw_decode(user_prompt, end + match.start())
        except json.JSONDecodeError:
            continue
        if contains_extract(value, extract):
            break
    else:
        test.fail("The user prompt has no appended JSON data containing the excerpt")
    check_privacy(test, headers, payload.decode("utf-8") + "\n" + "\n".join(
        message["content"] for message in messages), private_tasks)


def origin(port):
    return f"http://127.0.0.1:{port}"


def excerpt_evidence(port):
    return {"schemaVersion": 1, "url": f"{origin(port)}/?curid=123", "title": TITLE, "extract": EXTRACT,
            "responseSha256": hashlib.sha256(WIKI_RESPONSE).hexdigest()}


def comparison_attempt(port, query, body, *, page_id=123, title=TITLE, extract=EXTRACT):
    text = json.dumps({"title": title, "extract": extract}, separators=(",", ":")).encode("utf-8")
    return {"source": origin(port), "query": query, "url": f"{origin(port)}/?curid={page_id}",
            "responseSha256": hashlib.sha256(body).hexdigest(), "excerptSha256": hashlib.sha256(text).hexdigest()}


def check_evidence(test, directory, expected):
    receipt = directory / "retrieval.json"
    test.assertEqual(load_json(receipt), expected)
    digest = sha256(receipt)
    test.assertEqual(load_json(directory / "decision.json")["retrievalSha256"], digest)
    return receipt, digest


def exercise_inbox(test, template, job, lesson, requests, private_tasks, *, fallback=False, generated_query=None):
    label = "retrieval-fallback" if fallback else "retrieval"
    directory = test.directory / ("fallback-inbox" if fallback else "inbox")
    automatic = generated_query is not None
    if automatic:
        label = "retrieval-automatic-mixed-fallback" if fallback else "retrieval-automatic-single"
        # Leave room for the publisher's temporary directory and digest-named ancestor on Windows.
        directory = test.directory / ("auto-mixed" if fallback else "auto-single")
    known, unresolved, _ = requests
    batches = [test.write(f"{label}-{control}-batch", {"schemaVersion": 1, "requests": rows})
               for control, rows in (("known", [known]),
                                     ("duplicates", [known, unresolved, {**unresolved, "input": {"values": [-27]}}]))]
    batch = Path(job["batch"]["path"])
    directory.mkdir()
    calls = []
    with ExitStack() as stack:
        source_port = stack.enter_context(loopback("retrieval", calls, 200, WIKI_RESPONSE))
        coach_port = stack.enter_context(loopback("coach", calls, 200, learning.lesson_response(lesson)))
        source_query = None if automatic else QUERY
        sources = retrieval(source_port, source_query)
        excerpt = excerpt_evidence(source_port)
        source_attempts = [{"source": origin(source_port)}]
        expected_calls = ["retrieval"]
        queries = None
        excluded = ()
        if fallback:
            # Keep the port reserved without listening so the first connection is refused.
            refused = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            refused.bind(("127.0.0.1", 0))
            refused_port = refused.getsockname()[1]
            error_port = stack.enter_context(loopback("unavailable", calls, 503, wiki_response(FAILED_TITLE, FAILED_EXTRACT)))
            unused_port = stack.enter_context(loopback("unused", calls, 200, wiki_response(UNUSED_TITLE, UNUSED_EXTRACT)))
            explicit_query = f"  {QUERY}  " if automatic else QUERY
            sources = {"sources": [{**retrieval(refused_port, source_query), "timeoutMs": 500},
                                   retrieval(error_port, explicit_query), sources, retrieval(unused_port)]}
            source_attempts[:0] = [{"source": origin(refused_port), "error": TRANSPORT_ERROR},
                                   {"source": origin(error_port), "error": HTTP_ERROR}]
            expected_calls = ["unavailable", "retrieval"]
            excluded = (FAILED_TITLE, FAILED_EXTRACT, UNUSED_TITLE, UNUSED_EXTRACT, TRANSPORT_ERROR, HTTP_ERROR,
                        origin(refused_port), origin(error_port), origin(unused_port))
        if automatic:
            queries = [QUERY, generated_query] if fallback else [generated_query]
            attempt_queries = [generated_query, *queries] if fallback else queries
            for row, query in zip(source_attempts, attempt_queries, strict=True):
                row["query"] = query
        evidence = excerpt
        if fallback or automatic:
            evidence = {"schemaVersion": 2, "attempts": source_attempts, "excerpt": excerpt}

        selected, unselected = template["topics"]
        policy = test.write(f"{label}-policy", {
            **template, "coach": {**template["coach"], "port": coach_port},
            "topics": [{**selected, "retrieval": sources},
                       {**unselected, "retrieval": retrieval(source_port, "count nonnegative values")}],
        })
        with inbox.watcher(test, f"{label}-inbox", policy, directory) as (owner, log):
            inbox.wait_for_inbox(test, owner, log, directory)
            controls = []
            for number, control, votes in ((1, "known", 0), (2, "duplicates", 1)):
                control_batch = batches[number - 1]
                submission = inbox.submit(test, f"{label}-submit-{control}", directory, control_batch)
                test.assertEqual(submission["job"], number)
                result = inbox.result_path(directory, number)
                inbox.wait_for(test, owner, log, result.name, result.is_file)
                controls.append(inbox.check_result(test, directory, submission, "no-gap", 1, inbox.seed_head(template)))
                attempt = queue.attempt(directory, number)
                decision = queue.check_attempt(test, attempt, template["parentSha256"],
                                               {"batch": queue.reference(control_batch)}, "no-gap")
                test.assertEqual(decision["topicVotes"], [votes, 0])
                test.assertEqual([row["counted"] for row in decision["baseline"]],
                                 [False] if votes == 0 else [False, True, False])
                for name in ("retrieval.json", "request.json", "course.json", "index.rgi"):
                    test.assertFalse((attempt / name).exists(), name)
                test.assertNotIn("retrievalSha256", decision)
                test.assertEqual(calls, [], control)

            submission = inbox.submit(test, f"{label}-submit-selected", directory, batch)
            test.assertEqual(submission["job"], 3)
            result = inbox.result_path(directory, 3)
            inbox.wait_for(test, owner, log, result.name, result.is_file)
            inbox.check_exit(test, log, owner.wait(timeout=inbox.WATCH_TIMEOUT))

        check_calls(test, calls, expected_calls, private_tasks, coach=True, queries=queries)
        attempt = queue.attempt(directory, 3)
        check_coach_request(test, calls[-1], attempt, lesson, private_tasks, excluded=excluded)
        receipt, digest = check_evidence(test, attempt, evidence)
        head = inbox.check_publication(test, f"{label}-learned", attempt, job, template["parentSha256"], lesson)
        published = inbox.check_result(test, directory, submission, "published", 1, head, retrieval_sha=digest)
        before = inbox.durable_files(directory)
        attempts = {queue.attempt(directory, number) for number in (1, 2, 3)}
        test.assertEqual(set(directory.glob("job-*-attempt-*")), attempts)

        test.assertEqual(inbox.submit(test, f"{label}-resubmit-selected", directory, batch), submission)
        before_reopen = list(calls)
        inbox.invoke(test, f"{label}-reopen", inbox.watch_command(test, policy, directory), timeout=inbox.WATCH_TIMEOUT)
        test.assertEqual(calls, before_reopen, "Reopening the completed inbox issued an HTTP request")
        test.assertEqual(inbox.durable_files(directory), before)
        test.assertEqual(set(directory.glob("job-*-attempt-*")), attempts)
        if automatic:
            changed_attempt = {**source_attempts[-1], "query": generated_query + " changed"}
            changed = {**evidence, "attempts": [*source_attempts[:-1], changed_attempt]}
            tamper_label = f"{label}-damaged-query"
        else:
            changed_excerpt = {**excerpt, "extract": EXTRACT + " Changed."}
            changed = {**evidence, "excerpt": changed_excerpt} if fallback else changed_excerpt
            tamper_label = f"{label}-damaged-retrieval"
        inbox.reject_tampering(test, tamper_label, policy, directory, receipt, changed, calls)
        if automatic:
            diagnostics = (test.directory / f"{tamper_label}.log").read_text(encoding="utf-8", errors="replace")
            test.assertIn("Learning retrieval evidence SHA-256 mismatch", diagnostics)
        test.assertEqual(inbox.durable_files(directory), before)
    return head, {"retrievalCalls": len(expected_calls), "coachCalls": 1, "policySha256": sha256(policy),
                  "retrievalSha256": digest, "receipts": [*controls, published], "reopenCalls": 0, "tamperedReopenCalls": 0}


def exercise_source_failures(test, template, requests, private_tasks):
    results = {}
    for label, status, body, location in (
        ("empty", 200, EMPTY_RESPONSE, None),
        ("http-error", 503, b'{"error":{"code":"unavailable"}}', None),
        ("redirect", 302, b"", REDIRECT_TARGET),
    ):
        calls = []
        with loopback("retrieval", calls, status, body, location=location) as port:
            selected, unselected = template["topics"]
            config = {key: value for key, value in template.items() if key not in ("intervalMs", "pollMs", "idleTimeoutMs")}
            config["topics"] = [{**selected, "retrieval": retrieval(port)}, unselected]
            directory, decision = learning.learn(test, f"retrieval-{label}", config, requests, "rejected", phase="retrieval")
        test.assertEqual(len(calls), 1, f"{label}: source request retried or redirected")
        check_source_request(test, calls[0], private_tasks)
        for name in ("request.json", "course.json", "index.rgi"):
            test.assertFalse((directory / name).exists(), name)
        results[label] = {**decision, "retrievalCalls": len(calls)}
    return results


def run_source_queue(test, label, template, job, coach_port, sources, *, reject=False):
    topic, = job["topics"]
    document = {key: value for key, value in template.items() if key not in ("topics", "pollMs", "idleTimeoutMs")}
    document["coach"] = {**template["coach"], "port": coach_port}
    document["jobs"] = [{**job, "topics": [{**topic, "retrieval": {"sources": sources}}]}]
    manifest = test.write(f"{label}-manifest", document)
    directory = test.directory / label
    directory.mkdir()
    queue.invoke(test, label, manifest, directory, reject=reject)
    return directory, manifest


def exercise_source_queue(test, template, job, lesson, private_tasks):
    results = {}
    calls = []
    with (
        loopback("primary", calls, 200, WIKI_RESPONSE) as primary_port,
        loopback("unavailable", calls, 503, wiki_response(FAILED_TITLE, FAILED_EXTRACT)) as error_port,
        loopback("empty", calls, 200, EMPTY_RESPONSE) as empty_port,
        loopback("coach", calls, 200, learning.lesson_response(lesson)) as coach_port,
    ):
        primary = {**retrieval(primary_port), "timeoutMs": 15000}
        unavailable = {**retrieval(error_port), "timeoutMs": 15000}
        cases = (
            ("primary", [primary, unavailable], ["primary"],
             {"schemaVersion": 2, "attempts": [{"source": origin(primary_port)}], "excerpt": excerpt_evidence(primary_port)}),
            ("exhausted", [unavailable, retrieval(empty_port)], ["unavailable", "empty"],
             {"schemaVersion": 2, "attempts": [{"source": origin(error_port), "error": HTTP_ERROR},
                                               {"source": origin(empty_port), "error": EMPTY_ERROR}]}),
        )
        for case, sources, expected_calls, evidence in cases:
            label = f"retrieval-queue-{case}"
            directory, manifest = run_source_queue(test, label, template, job, coach_port, sources)
            published = "excerpt" in evidence
            check_calls(test, calls, expected_calls, private_tasks, coach=published)
            attempt = queue.attempt(directory, 1)
            test.assertEqual(set(directory.glob("job-*-attempt-*")), {attempt})
            _, digest = check_evidence(test, attempt, evidence)
            if published:
                status = "published"
                check_coach_request(test, calls[-1], attempt, lesson, private_tasks,
                                    excluded=(FAILED_TITLE, FAILED_EXTRACT, origin(error_port)))
                head = queue.check_publication(test, f"{label}-learned", attempt, job, template["parentSha256"], lesson)
            else:
                status = "rejected"
                decision = queue.check_attempt(test, attempt, template["parentSha256"], job, status)
                test.assertEqual((decision["phase"], decision["detail"]), ("retrieval", "Learning retrieval sources exhausted"))
                for name in ("request.json", "course.json", "index.rgi", "acceptance.json"):
                    test.assertFalse((attempt / name).exists(), name)
                head = inbox.seed_head(template)
            result = load_json(directory / "result.json")
            test.assertEqual(result["manifestSha256"], sha256(manifest))
            test.assertEqual(result["status"], "drained")
            test.assertEqual(result["jobs"], [{"status": status, "attempts": 1, "retrievalSha256": digest}])
            test.assertEqual(result["head"]["sha256"], head["sha256"])
            results[case] = {"receipt": result, "retrievalCalls": len(expected_calls), "coachCalls": int(published)}
            calls.clear()

        duplicate = {**primary, "host": "127.0.0.1.", "transport": "https"}
        over_budget = {**unavailable, "timeoutMs": 15001}
        for case, second, detail in (
            ("duplicate", duplicate, "Duplicate learning retrieval endpoint"),
            ("over-budget", over_budget, "Learning retrieval timeout budget exceeds 30000 ms"),
        ):
            label = f"retrieval-queue-{case}"
            directory, _ = run_source_queue(test, label, template, job, coach_port, [primary, second], reject=True)
            log = (test.directory / f"{label}.log").read_text(encoding="utf-8", errors="replace")
            test.assertIn(detail, log)
            test.assertEqual(calls, [], case)
            test.assertFalse((directory / "queue.json").exists())
            test.assertFalse((directory / "result.json").exists())
            test.assertEqual(list(directory.glob("job-*-attempt-*")), [])
            results[case] = {"error": detail, "retrievalCalls": 0, "coachCalls": 0}
    return results


def exercise_exact_comparison(test, template, job, lesson, private_tasks):
    calls = []
    release_primary, release_mirror, release_contradiction = Event(), Event(), Event()
    mirror_body = wiki_response(f"  {TITLE}  ", f"\n{EXTRACT}\t", page_id=456)
    contradictory_extract = EXTRACT.replace("adds", "Adds")
    contradictory_body = wiki_response(TITLE, contradictory_extract)
    changed_title = TITLE.upper()
    changed_title_body = wiki_response(changed_title, EXTRACT)
    unavailable_query = "reference for integer list magnitude"
    batch = Path(job["batch"]["path"])
    selected, unselected = template["topics"]
    seed = inbox.seed_head(template)
    results = {}
    with (
        loopback("primary", calls, 200, WIKI_RESPONSE, respond_after=release_primary) as primary_port,
        loopback("mirror", calls, 200, mirror_body, respond_after=release_mirror) as mirror_port,
        loopback("unavailable", calls, 503, wiki_response(FAILED_TITLE, FAILED_EXTRACT)) as error_port,
        loopback("contradiction", calls, 200, contradictory_body, respond_after=release_contradiction) as conflict_port,
        loopback("late-match", calls, 200, WIKI_RESPONSE) as late_port,
        loopback("changed-title", calls, 200, changed_title_body) as title_port,
        loopback("coach", calls, 200, learning.lesson_response(lesson)) as coach_port,
    ):
        primary = ("primary", retrieval(primary_port, f"  {QUERY}  "),
                   comparison_attempt(primary_port, QUERY, WIKI_RESPONSE))
        mirror = ("mirror", retrieval(mirror_port, None),
                  comparison_attempt(mirror_port, AUTOMATIC_QUERY, mirror_body, page_id=456))
        unavailable = ("unavailable", retrieval(error_port, unavailable_query),
                       {"source": origin(error_port), "query": unavailable_query, "error": HTTP_ERROR})
        contradiction = ("contradiction", retrieval(conflict_port),
                         comparison_attempt(conflict_port, QUERY, contradictory_body, extract=contradictory_extract))
        late_match = ("late-match", retrieval(late_port), comparison_attempt(late_port, QUERY, WIKI_RESPONSE))
        title_only = ("changed-title", retrieval(title_port),
                      comparison_attempt(title_port, QUERY, changed_title_body, title=changed_title))
        gates = {"primary": release_primary, "mirror": release_mirror, "contradiction": release_contradiction}
        disagreement = "Learning retrieval sources disagree"
        cases = (
            ("agreed", "agreed", (primary, mirror, unavailable), None),
            ("conflict", "conflict", (primary, mirror, contradiction, late_match), disagreement),
            ("title-conflict", "conflict", (primary, title_only), disagreement),
            ("insufficient", "insufficient", (primary, unavailable), "Learning retrieval agreement requires two valid excerpts"),
        )
        document = {**template, "coach": {**template["coach"], "port": coach_port}}
        for case, outcome, configured, detail in cases:
            label = f"retrieval-exact-{case}"
            directory = test.directory / label
            directory.mkdir()
            sources, settings, attempts = zip(*configured)
            comparison = {"comparison": "exact", "sources": list(settings)}
            policy = test.write(f"{label}-policy", {**document, "topics": [{**selected, "retrieval": comparison}, unselected]})
            published = outcome == "agreed"
            evidence = {"schemaVersion": 3, "attempts": list(attempts), "outcome": outcome}
            if published:
                evidence["excerpt"] = excerpt_evidence(primary_port)
            calls.clear()
            for release in gates.values():
                release.clear()
            with inbox.watcher(test, label, policy, directory) as (owner, log):
                inbox.wait_for_inbox(test, owner, log, directory)
                submission = inbox.submit(test, f"{label}-submit", directory, batch)
                test.assertEqual(submission["job"], 1)
                # Hold each usable predecessor's response open while looking for overlapping requests.
                for index, service in enumerate(sources[:-1]):
                    release = gates[service]
                    try:
                        inbox.wait_for(test, owner, log, f"the {service} GET", lambda: len(calls) > index)
                        sleep(0.25)
                        test.assertEqual(tuple(call[0] for call in calls), sources[:index + 1], service)
                    finally:
                        release.set()
                result = inbox.result_path(directory, 1)
                inbox.wait_for(test, owner, log, result.name, result.is_file)
                inbox.check_exit(test, log, owner.wait(timeout=inbox.WATCH_TIMEOUT))

            check_calls(test, calls, sources, private_tasks, coach=published, queries=[row["query"] for row in attempts])
            attempt = queue.attempt(directory, 1)
            test.assertEqual(set(directory.glob("job-*-attempt-*")), {attempt})
            receipt, digest = check_evidence(test, attempt, evidence)
            if published:
                check_coach_request(test, calls[-1], attempt, lesson, private_tasks,
                                    excluded=(origin(mirror_port), origin(error_port), FAILED_TITLE, FAILED_EXTRACT, HTTP_ERROR))
                prompt = json.loads(calls[-1][-1])["messages"][1]["content"]
                for field in ("url", "title"):
                    test.assertIn(json.dumps(evidence["excerpt"][field]), prompt)
                head = inbox.check_publication(test, f"{label}-learned", attempt, job, template["parentSha256"], lesson)
            else:
                decision = queue.check_attempt(test, attempt, template["parentSha256"], job, "rejected")
                test.assertEqual((decision["phase"], decision["detail"]), ("retrieval", detail))
                for name in ("request.json", "course.json", "index.rgi", "acceptance.json"):
                    test.assertFalse((attempt / name).exists(), name)
                head = seed
            result = inbox.check_result(test, directory, submission, "published" if published else "rejected", 1,
                                        head, retrieval_sha=digest)
            results[case] = {"outcome": outcome, "receipt": result, "retrievalCalls": len(sources), "coachCalls": int(published)}

            if case in ("agreed", "conflict"):
                before = inbox.durable_files(directory)
                observed = list(calls)
                test.assertEqual(inbox.submit(test, f"{label}-resubmit", directory, batch), submission)
                inbox.invoke(test, f"{label}-reopen", inbox.watch_command(test, policy, directory), timeout=inbox.WATCH_TIMEOUT)
                test.assertEqual(calls, observed, "Reopening completed comparison issued an HTTP request")
                test.assertEqual(inbox.durable_files(directory), before)
                changed = {**evidence, "attempts": [{**attempts[0], "query": QUERY + " changed"}, *attempts[1:]]}
                tamper_label = f"{label}-damaged-query"
                inbox.reject_tampering(test, tamper_label, policy, directory, receipt, changed, calls)
                diagnostics = (test.directory / f"{tamper_label}.log").read_text(encoding="utf-8", errors="replace")
                test.assertIn("Learning retrieval evidence SHA-256 mismatch", diagnostics)
                test.assertEqual(calls, observed)
                test.assertEqual(inbox.durable_files(directory), before)
                results[case].update(reopenCalls=0, tamperedReopenCalls=0)

        https_sources = [
            {**retrieval(port), "host": host, "transport": "https"}
            for host, port in (("Example.INVALID.", 443), ("example.invalid", 8443))
        ]
        invalid = (
            ("invalid-mode", {"comparison": "majority", "sources": [primary[1], mirror[1]]},
             "Invalid learning retrieval comparison"),
            ("flat-mode", {**primary[1], "comparison": "exact"}, "Invalid requirement object shape"),
            ("duplicate-https", {"comparison": "exact", "sources": https_sources},
             "Duplicate learning retrieval comparison host"),
        )
        results["invalidConfigurations"] = []
        calls.clear()
        for case, settings, detail in invalid:
            label = f"retrieval-exact-{case}"
            directory = test.directory / label
            directory.mkdir()
            policy = test.write(f"{label}-policy", {**document, "topics": [{**selected, "retrieval": settings}, unselected]})
            inbox.invoke(test, label, inbox.watch_command(test, policy, directory), reject=True)
            if detail is not None:
                diagnostics = (test.directory / f"{label}.log").read_text(encoding="utf-8", errors="replace")
                test.assertIn(detail, diagnostics)
            test.assertEqual(calls, [], case)
            test.assertEqual(inbox.durable_files(directory), {})
            test.assertEqual(list(directory.glob("job-*-attempt-*")), [])
            results["invalidConfigurations"].append(case)
    return results["agreed"]["receipt"]["head"], results


def prose_comparison_fixtures(lesson):
    topic = lesson["pattern"].removesuffix(" {0}").removesuffix(" of")
    first = f"The {topic} of a list is the sum of the absolute value of its entries."
    second = f"For an integer list, its {topic} equals the total of absolute values of its elements."
    squares = f"The {topic} of an integer list is the sum of the square of its values."
    background = "This convention describes measurements recorded during repeated observations of a physical process"
    assert len(background.split()) == 12
    overlap = background.rsplit(" ", 1)[0]
    key, square_key = "13(9(values))", "13(10(values))"
    qualifications = {
        "scope-before": (f"This rule is valid for nonempty lists. {first}", "valid for"),
        "exception-after": (f"{first}\nEXCEPT, zero entries use a different rule.", "except"),
        "later-correction": (f"{first} Supplementary examples follow. Correction: use squares.", "correction"),
        "explicit-scope": ("Claim: sum of absolute value of values\nThis applies\tto positive lists", "applies to"),
        "subject-modifier": (first.replace("of a list", "of a nonempty list"), "nonempty"),
        "clause-after-comma": (first[:-1] + ", provided all entries are nonzero.", "provided"),
        "implicit-must": (f"{first} The input list must have positive entries.", "must"),
        "implicit-omitted": (f"{first} Zero entries are omitted.", "omitted"),
        "foreign-then-qualified": (
            f"The signed total of a list is valid for nonempty lists. {first} It requires positive entries.",
            "requires",
        ),
    }
    original = "https://paper.example/only/Guide"
    attributions = {
        "src-a": ("AdAPTED FROM: HTTPS://PAPER.EXAMPLE:443/only/Guide", original),
        "src-b": (f"Reprinted from: {original}", original),
        "src-other": ("Reprinted from: https://paper.example/only/guide", "https://paper.example/only/guide"),
        "src-direct": ("Adapted from: {a[url]}", "{a[url]}"),
        "src-chain": ("Reprinted from: {src-direct[url]}", "{src-direct[url]}"),
        "src-square": (f"Adapted from: {original}", original),
        "src-invalid": ("Reprinted from: http://paper.example/Guide", None),
        "src-repeat": (f"Adapted from: {original}\nReprinted from: {original}", None),
    }
    samples = (
        ("a", "pub-a", f"{first} {background}. The classification was published last year.", "sum of absolute value of values", key),
        ("b", "pub-b", second, "total of absolute values of values", key),
        ("copy", "pub-c", f"{second} {background.upper().replace(' DURING ', ', DURING ')}.",
         "total of absolute values of values", key),
        ("short", "pub-d", f"{second} {overlap}.", "total of absolute values of values", key),
        ("squares", "pub-e", f"{squares} {background}.", "sum of square of values", square_key),
        ("squares-alt", "pub-f", "Claim: Total of squared items of values.", "total of squared items of values", square_key),
        ("conditional", "pub-g", first[:-1] + " if entries are small.", None, None),
        ("negated", "pub-g", first.replace(" is ", " is not "), None, None),
        ("truncated", "pub-g", first[:-1], None, None),
        ("quoted", "pub-g", f'An old source said "{first}"', None, None),
        ("wrong-topic", "pub-g", first.replace(topic, "another measure"), None, None),
        ("duplicate", "pub-g", f"{first} {squares}", None, None),
        ("mixed", "pub-g", f"Claim: sum of absolute value of values.\n{first}", None, None),
        ("wrong-type", "pub-g", first.replace("the sum of", "the positive items of"), None, None),
        *((name, "pub-g", text, None, None) for name, (text, _) in qualifications.items()),
        ("src-a", "pub-a", first, "sum of absolute value of values", key),
        ("src-b", "pub-b", second, "total of absolute values of values", key),
        ("src-other", "pub-h", second, "total of absolute values of values", key),
        ("src-direct", "pub-i", second, "total of absolute values of values", key),
        ("src-chain", "pub-j", "Claim: sum of absolute value of values.", "sum of absolute value of values", key),
        ("src-square", "pub-k", squares, "sum of square of values", square_key),
        ("src-invalid", "pub-g", first, None, None),
        ("src-repeat", "pub-g", first, None, None),
        ("foreign-scope", "pub-l",
         f"The signed total of a list is valid for nonempty lists. It applies only to sorted lists. {second}",
         "total of absolute values of values", key),
    )
    cases = (
        ("agreed", ("error", "a", "short"), 2, "agreed", None),
        ("foreign-scope", ("a", "foreign-scope"), 2, "agreed", None),
        ("copy", ("a", "copy"), 1, "insufficient", None),
        ("conflict", ("a", "b", "squares"), 2, "conflict", "Learning retrieval sources disagree"),
        *((name, ("a", "b", name), 2, "undetermined", None) for name in
          ("conditional", "negated", "truncated", "quoted", "wrong-topic", "duplicate", "mixed", "wrong-type")),
        ("coach-mismatch", ("squares", "squares-alt"), 2, "agreed", "Learned method differs from the agreed source claim"),
        *((name, ("a", "b", name), 2, "undetermined", None) for name in qualifications),
        ("scope-conflict", ("a", "squares", "exception-after"), 1, "conflict", "Learning retrieval sources disagree"),
        ("at-common", ("src-a", "src-b"), 1, "insufficient", None),
        ("at-direct", ("src-direct", "a"), 1, "insufficient", None),
        ("at-chain", ("a", "src-chain", "src-direct"), 1, "insufficient", None),
        ("at-copy", ("b", "src-other"), 1, "insufficient", None),
        ("at-independent", ("src-a", "src-other"), 2, "agreed", None),
        ("at-conflict", ("src-a", "src-square"), 1, "conflict", "Learning retrieval sources disagree"),
        *((name, ("a", "b", name), 2, "undetermined", None) for name in ("src-invalid", "src-repeat")),
    )
    passages = {"copy": [{"first": 0, "second": 1, "words": 12}],
                "conflict": [{"first": 0, "second": 2, "words": 12}],
                "scope-conflict": [{"first": 0, "second": 1, "words": 12}]}
    links = {case: [{"first": 0, "second": 1}] for case in ("at-common", "at-direct", "at-conflict")}
    links["at-chain"] = [{"first": 0, "second": 2}, {"first": 1, "second": 2}]
    return samples, cases, passages, {name: marker for name, (_, marker) in qualifications.items()}, attributions, links


def exercise_semantic_comparison(test, template, job, lesson, private_tasks, *, prose=False):
    primary_extract = "This quantity measures total magnitude.\nClaim: sum of absolute value of values."
    second_extract = "Add each element's magnitude.\nCLAIM:  Total of absolute values of values"
    square_extract = "Use the squares of the entries.\nClaim: sum of square of values"
    key, square_key = "13(9(values))", "13(10(values))"
    cases = (
        ("agreed", ("a", "b", "error"), 2, "agreed", None),
        ("conflict", ("a", "b", "squares"), 3, "conflict", "Learning retrieval sources disagree"),
        ("same-owner", ("a", "same-owner"), 1, "insufficient", None),
        ("mirror", ("b", "mirror"), 1, "insufficient", None),
        ("bridge", ("a", "b", "same-owner"), 1, "insufficient", None),
        ("missing", ("a", "error"), 1, "insufficient", None),
        ("prose", ("a", "b", "prose"), 2, "undetermined", None),
        ("duplicate", ("a", "duplicate"), 1, "undetermined", None),
        ("wrong-type", ("a", "wrong-type"), 1, "undetermined", None),
        ("coach-mismatch", ("squares", "squares-alt"), 2, "agreed",
         "Learned method differs from the agreed source claim"),
    )
    samples = (
        ("a", "pub-a", primary_extract, "sum of absolute value of values", key),
        ("b", "pub-b", second_extract, "total of absolute values of values", key),
        ("same-owner", "pub-a", second_extract, "total of absolute values of values", key),
        ("mirror", "pub-c", " ADD EACH ELEMENT'S MAGNITUDE.\r\nclaim:\tTotal of absolute values of values ",
         "total of absolute values of values", key),
        ("squares", "pub-d", square_extract, "sum of square of values", square_key),
        ("squares-alt", "pub-e", "Claim: Total of squared items of values.", "total of squared items of values", square_key),
        ("prose", "pub-f", EXTRACT, None, None),
        ("duplicate", "pub-f", primary_extract + "\nClaim: sum of square of values", None, None),
        ("wrong-type", "pub-f", "Claim: positive items of nonnegative items of values", None, None),
    )
    mode, prefix, schema = ("semantic-prose", "prose", 6) if prose else ("semantic", "sem", 4)
    passages, qualifications, attributions, links = {}, {}, {}, {}
    if prose:
        samples, cases, passages, qualifications, attributions, links = prose_comparison_fixtures(lesson)
    calls = []
    selected, unselected = template["topics"]
    seed = inbox.seed_head(template)
    batch = Path(job["batch"]["path"])
    settings, expected, excerpts, results = {}, {}, {}, {}
    with ExitStack() as stack:
        for page_id, (name, publisher, extract, claim, claim_key) in enumerate(samples, 1):
            attribution_fields = {}
            if name in attributions:
                note, reference = attributions[name]
                if reference is None:
                    attribution_fields["attributionStatus"] = "invalid"
                else:
                    attribution_fields.update(attributedUrl=reference.format_map(excerpts),
                                              contentSha256=hashlib.sha256(" ".join(extract.lower().split()).encode()).hexdigest())
                line_break = {"src-a": "\r", "src-b": "\r\n"}.get(name, "\n")
                extract += line_break + note.format_map(excerpts)
            body = wiki_response(name, extract, page_id=page_id)
            port = stack.enter_context(loopback(name, calls, 200, body))
            query = AUTOMATIC_QUERY if name == "b" else QUERY
            settings[name] = {**retrieval(port, None if name == "b" else query), "publisher": publisher}
            url = f"{origin(port)}/?curid={page_id}"
            digest = hashlib.sha256(body).hexdigest()
            fingerprint = hashlib.sha256(" ".join(extract.lower().split()).encode()).hexdigest()
            claim_fields = {"claimStatus": "unrecognized"} if claim is None else {"claim": claim, "claimKey": claim_key}
            if name in qualifications:
                claim_fields.update(claimStatus="qualified", qualification=qualifications[name])
            if prose and claim is not None:
                claim_fields["claimOrigin"] = "explicit" if extract.lower().startswith("claim:") else "definition"
            expected[name] = {"source": origin(port), "query": query, "publisher": publisher, "url": url,
                              "responseSha256": digest, "extractSha256": fingerprint, **claim_fields, **attribution_fields}
            excerpts[name] = {"schemaVersion": 1, "url": url, "title": name, "extract": extract.strip(),
                              "responseSha256": digest}
        port = stack.enter_context(loopback("error", calls, 503, EMPTY_RESPONSE))
        settings["error"] = {**retrieval(port), "publisher": "pub-g"}
        expected["error"] = {"source": origin(port), "query": QUERY, "publisher": "pub-g", "error": HTTP_ERROR}
        coach_port = stack.enter_context(loopback("coach", calls, 200, learning.lesson_response(lesson)))
        document = {**template, "coach": {**template["coach"], "port": coach_port}}
        for case, sources, groups, outcome, detail in cases:
            label = f"{prefix}-{case}"
            directory = test.directory / label
            directory.mkdir()
            policy = {"comparison": mode, "sources": [settings[name] for name in sources]}
            config = test.write(label, {**document, "topics": [{**selected, "retrieval": policy}, unselected]})
            attempts = [expected[name] for name in sources]
            evidence = {"schemaVersion": schema, "attempts": attempts, "independentGroups": groups, "outcome": outcome}
            if prose:
                evidence["sharedPassages"] = passages.get(case, [])
                evidence["sharedAttributions"] = links.get(case, [])
            coach = outcome == "agreed"
            published = case in ("agreed", "at-independent", "foreign-scope")
            if coach:
                chosen = next(name for name in sources if name in excerpts)
                evidence.update(claimKey=expected[chosen]["claimKey"], excerpt=excerpts[chosen])
                if prose:
                    evidence["claim"] = expected[chosen]["claim"]
            calls.clear()
            with inbox.watcher(test, label, config, directory) as (owner, log):
                inbox.wait_for_inbox(test, owner, log, directory)
                submission = inbox.submit(test, f"{label}-submit", directory, batch)
                result_path = inbox.result_path(directory, 1)
                inbox.wait_for(test, owner, log, result_path.name, result_path.is_file)
                inbox.check_exit(test, log, owner.wait(timeout=inbox.WATCH_TIMEOUT))
            check_calls(test, calls, sources, private_tasks, coach=coach, queries=[row["query"] for row in attempts])
            attempt = queue.attempt(directory, 1)
            receipt, digest = check_evidence(test, attempt, evidence)
            if coach and prose:
                _, _, path, headers, wire = calls[-1]
                queue.check_request(test, (path, False, wire), attempt, lesson)
                messages = json.loads(wire)["messages"]
                user_prompt, reference = messages[1]["content"].rsplit("\n", 1)
                test.assertIn("Use this validated expression description as reference data.", user_prompt)
                test.assertEqual(json.loads(reference), {"claim": evidence["claim"]})
                visible = "\n".join(message["content"] for message in messages)
                for name in sources:
                    test.assertNotIn(expected[name]["source"], visible)
                    if name in excerpts:
                        test.assertNotIn(excerpts[name]["extract"], visible)
                    if "attributedUrl" in expected[name]:
                        test.assertNotIn(expected[name]["attributedUrl"], visible)
                test.assertLessEqual(len(wire), 4096)
                check_privacy(test, headers, wire.decode("utf-8") + "\n" + visible, private_tasks)
            elif coach:
                check_coach_request(test, calls[-1], attempt, lesson, private_tasks, extract=evidence["excerpt"]["extract"],
                                    excluded=tuple(expected[name]["source"] for name in sources if name != chosen))
            if published:
                head = inbox.check_publication(test, label, attempt, job, template["parentSha256"], lesson)
            else:
                decision = queue.check_attempt(test, attempt, template["parentSha256"], job, "rejected")
                if outcome == "insufficient":
                    detail = "Learning retrieval agreement requires two independent source groups"
                if outcome == "undetermined":
                    detail = "Learning retrieval source claim could not be determined"
                test.assertEqual((decision["phase"], decision["detail"]), ("verification" if coach else "retrieval", detail))
                test.assertFalse((attempt / "index.rgi").exists())
                test.assertNotIn("indexSignature", decision)
                test.assertEqual((attempt / "course.json").is_file(), coach)
                test.assertEqual((attempt / "request.json").is_file(), coach)
                head = seed
            result = inbox.check_result(test, directory, submission, "published" if published else "rejected", 1,
                                        head, retrieval_sha=digest)
            results[case] = {"outcome": outcome, "groups": groups, "receipt": result,
                             "retrievalCalls": len(sources), "coachCalls": int(coach)}
            if case in ("agreed", "conflict", "exception-after", "at-common", "at-independent"):
                before, observed = inbox.durable_files(directory), list(calls)
                test.assertEqual(inbox.submit(test, f"{label}-resubmit", directory, batch), submission)
                inbox.invoke(test, f"{label}-reopen", inbox.watch_command(test, config, directory), timeout=inbox.WATCH_TIMEOUT)
                test.assertEqual(calls, observed)
                if case in qualifications:
                    changed = {**evidence, "attempts": [*attempts[:-1], {**attempts[-1], "qualification": "changed"}]}
                elif case == "at-common":
                    changed = {**evidence, "sharedAttributions": []}
                elif case == "at-independent":
                    changed = {**evidence, "attempts": [{**attempts[0], "attributedUrl": "https://other.example/"}, *attempts[1:]]}
                elif prose:
                    changed = {**evidence, "sharedPassages": [{"first": 0, "second": 1, "words": 99}]}
                else:
                    changed = {**evidence, "attempts": [{**attempts[0], "publisher": "changed"}, *attempts[1:]]}
                tamper = f"{label}-tamper"
                inbox.reject_tampering(test, tamper, config, directory, receipt, changed, calls)
                test.assertIn("Learning retrieval evidence SHA-256 mismatch", (test.directory / f"{tamper}.log").read_text())
                test.assertEqual(inbox.durable_files(directory), before)
                results[case].update(reopenCalls=0, tamperedReopenCalls=0)

        invalid = (
            ("missing-publisher", retrieval(settings["a"]["port"]), "Invalid requirement object shape"),
            ("invalid-publisher", {**settings["a"], "publisher": "Pub A"}, "Invalid learning retrieval publisher"),
        )
        calls.clear()
        for case, source, diagnostic in invalid:
            label = f"{prefix}-{case}"
            directory = test.directory / label
            directory.mkdir()
            policy = {"comparison": mode, "sources": [source, settings["b"]]}
            config = test.write(label, {**document, "topics": [{**selected, "retrieval": policy}, unselected]})
            inbox.invoke(test, label, inbox.watch_command(test, config, directory), reject=True)
            test.assertIn(diagnostic, (test.directory / f"{label}.log").read_text())
            test.assertEqual(calls, [])
            test.assertEqual(inbox.durable_files(directory), {})
        results["invalidConfigurations"] = [case for case, _, _ in invalid]
    return results["agreed"]["receipt"]["head"], results


def query_limit_topic(test, label, prefix, output_type, sources):
    expression = prefix + " values"
    if output_type == 0:
        suffix = p09.SUFFIX
        body = [-3, 9, 13]

        def expected(values):
            return {"type": 0, "scalar": sum(map(abs, values))}
    else:
        suffix = ". Return a list of integers."
        body = [-3, 9]

        def expected(values):
            return {"type": 1, "items": list(map(abs, values))}

    # Two distinct unresolved clauses vote for the topic; the named clause is held out.
    tasks = [
        {"schemaVersion": 4, "goalLanguage": "intent-v2", "text": p09.PREFIX + text + suffix,
         "input": {"values": sample},
         "acceptance": [{"values": values, "value": expected(values)} for values in examples]}
        for text, sample, examples in (
            (f"compute {expression}", [49, -24, 0], ([-42, 5], [0, 39, -26])),
            (f"return {expression}", [-53, 1, 11], ([-43, 1, -9], [2, -34])),
            (f"compute {expression} as boundaryproof; return result boundaryproof", [-65, 7],
             ([29, 0, -41], [-43, 0, 0])),
        )
    ]
    ledger = test.write(f"{label}-acceptance", {
        "schemaVersion": 1, "cases": [{"text": f"return {expression}", "status": 0, "body": body}],
    })
    topic = {"pattern": prefix + " {0}", "type": output_type, "acceptance": queue.reference(ledger),
             "holdout": tasks[2:], "retrieval": sources}
    return topic, tasks[:2]


def exercise_automatic_query_limits(test, template, known):
    scalar_prefix = ("absolute magnitude accumulation with sign independent elementwise transformation "
                     "followed by zero preserving integer summation over finite bounded input sequences of")
    list_prefix = ("absolute magnitudes across each signed observation with zero preserving elementwise "
                   "transformation and stable order over finite bounded admissible integer sequences of")
    scalar_query = scalar_prefix + " integer list integer result"
    list_query = list_prefix + " integer list list result"
    test.assertEqual(len(scalar_query.encode("utf-8")), 193)
    test.assertEqual(len(list_query.encode("utf-8")), 192)
    standalone = {key: value for key, value in template.items() if key not in ("intervalMs", "pollMs", "idleTimeoutMs")}
    calls = []
    with (
        loopback("manual", calls, 200, WIKI_RESPONSE) as manual_port,
        loopback("automatic", calls, 200, EMPTY_RESPONSE) as automatic_port,
    ):
        automatic = retrieval(automatic_port, None)
        # Validate the generated query before sending even a usable manual source's GET.
        scalar_topic, scalar_goals = query_limit_topic(
            test, "retrieval-automatic-over-limit", scalar_prefix, 0,
            {"sources": [retrieval(manual_port), automatic]})
        config = {**standalone, "topics": [scalar_topic]}
        duplicate = {**scalar_goals[0], "input": {"values": [-47, 3]}}
        control_dir, control = learning.learn(test, "retrieval-automatic-over-limit-no-gap", config,
                                              [known, scalar_goals[0], duplicate], "no-gap", phase="discovery")
        test.assertEqual(control["topicVotes"], [1])
        test.assertEqual([row["counted"] for row in control["baseline"]], [False, True, False])
        test.assertEqual(calls, [])
        rejected_dir, rejected = learning.learn(test, "retrieval-automatic-over-limit-selected", config,
                                                [known, *scalar_goals], "rejected", phase="retrieval")
        test.assertEqual(rejected["detail"], "Invalid learning retrieval query length")
        test.assertEqual(calls, [])

        list_topic, list_goals = query_limit_topic(
            test, "retrieval-automatic-list-at-limit", list_prefix, 1, automatic)
        boundary_dir, boundary = learning.learn(test, "retrieval-automatic-list-at-limit-exhausted",
                                                {**standalone, "topics": [list_topic]}, [known, *list_goals],
                                                "rejected", phase="retrieval")
        test.assertEqual(boundary["detail"], "Learning retrieval sources exhausted")
        check_calls(test, calls, ["automatic"], [known, *list_goals, *list_topic["holdout"]], queries=[list_query])
        check_evidence(test, boundary_dir, {"schemaVersion": 2, "attempts": [
            {"source": origin(automatic_port), "query": list_query, "error": EMPTY_ERROR},
        ]})

    for decision, topic in ((rejected, scalar_topic), (boundary, list_topic)):
        test.assertEqual(decision["topic"], topic["pattern"])
        test.assertEqual((decision["support"], decision["topicVotes"]), (2, [2]))
        test.assertEqual((decision["retentionCases"], decision["holdoutCases"]), (1, 1))
        test.assertEqual([(row["status"], row["topicIndex"], row["counted"]) for row in decision["baseline"]],
                         [(0, -1, False), (1, 0, True), (1, 0, True)])
    for directory, decision in ((control_dir, control), (rejected_dir, rejected)):
        test.assertFalse((directory / "retrieval.json").exists())
        test.assertNotIn("retrievalSha256", decision)
    for directory in (control_dir, rejected_dir, boundary_dir):
        for name in ("request.json", "course.json", "index.rgi", "acceptance.json"):
            test.assertFalse((directory / name).exists(), name)
    return {
        "overLimitNoGap": {**control, "queryBytes": 193, "retrievalCalls": 0},
        "overLimitSelected": {**rejected, "queryBytes": 193, "retrievalCalls": 0},
        "listResultAtLimitExhausted": {**boundary, "query": list_query, "queryBytes": 192, "retrievalCalls": len(calls)},
    }


def exercise_automatic_query(test, template, job, lesson, requests, base, signature):
    def magnitude(values):
        return sum(map(abs, values))

    def transfer(values):
        return len(values) - magnitude(values)

    alternate_requests = [
        p09.task("return count of values", len, ([-30, 7, 0], [23, -9])),
        p09.task("return magnitude total of values", magnitude, ([-34, 8, 8], [17, 0, -6])),
        p09.task(f"compute magnitude total of values as {ALTERNATE_BINDING}; return negate result {ALTERNATE_BINDING}",
                 lambda values: -magnitude(values), ([-26, -26], [0, -16, 20])),
    ]
    for task, values in zip(alternate_requests, ([23, -18, 0], [19, -31], [6, -25, 6, 0]), strict=True):
        task["input"]["values"] = values
    alternate_batch = test.write("retrieval-automatic-alternate-batch", {"schemaVersion": 1, "requests": alternate_requests})
    alternate_job = {**job, "batch": queue.reference(alternate_batch)}

    holdout = p09.task("return subtract magnitude total of values from count of values", transfer,
                       ([19, -17, -5], [-37, 0, 4], [28, 28, -11, 2]))
    holdout["input"]["values"] = [33, -28, 0, -3]
    private_tasks = [*requests, *alternate_requests, holdout,
                     *(task for topic in template["topics"] for task in topic["holdout"])]
    baseline = p09.solve(test, "retrieval-automatic-holdout-before", base, signature, holdout, 1)
    results = {"query": AUTOMATIC_QUERY, "holdout": {"before": baseline}}
    for case, batch_job, batch_requests, fallback in (
        ("singleSource", job, requests, False),
        ("mixedFallback", alternate_job, alternate_requests, True),
    ):
        head, results[case] = exercise_inbox(test, template, batch_job, lesson, batch_requests, private_tasks,
                                            fallback=fallback, generated_query=AUTOMATIC_QUERY)
        results["holdout"][case] = p09.solve(test, f"retrieval-automatic-holdout-{case}", Path(head["index"]),
                                             head["signature"], holdout, 0, transfer)
    return {**results, **exercise_automatic_query_limits(test, template, requests[0])}


def exercise_multi_slot_retrieval(test, template):
    standalone = {key: value for key, value in template.items() if key not in ("intervalMs", "pollMs", "idleTimeoutMs")}
    retention_known = p09.task("return count of values", len, ([11, -3, 0], [-4, 8]))

    def run_case(label, topic_spec, goals, sources_spec, lesson, expected_status, *,
                 phase=None, detail=None, reply=None, expected_pattern=None, expected_query=None):
        calls = []
        with ExitStack() as stack:
            resolved_sources = []
            for name, publisher, extract in sources_spec:
                port = stack.enter_context(loopback(name, calls, 200, wiki_response(name, extract)))
                resolved_sources.append({**retrieval(port, None), "publisher": publisher})
            topic = {**topic_spec, "retrieval": {"comparison": topic_spec["mode"], "sources": resolved_sources}}
            topic.pop("mode")
            cfg = {**standalone, "topics": [topic]}
            reply_arg = (200, learning.lesson_response(lesson)) if reply else None
            directory, decision = learning.learn(
                test, label, cfg, [retention_known, *goals], expected_status,
                reply=reply_arg, phase=phase, expected_pattern=expected_pattern or topic["pattern"],
            )
        if detail is not None:
            test.assertEqual(decision["detail"], detail)
        if expected_query is not None:
            for _, method, target, *_ in calls:
                if method == "GET":
                    check_wiki_url(test, target, expected_query)
        return directory, decision, calls

    # Scalar ([0] -> 0) semantic & semantic-prose retrieval
    fourth_lesson = routing.methods.fixture_lesson("fourth power of {0}", (0,), [([-3], 81), ([-1], 1), ([0], 0), ([2], 16)])
    fourth_ledger = test.write("retrieval-scalar-ledger", {
        "schemaVersion": 1, "cases": [{"text": "return fourth power of count of values", "status": 0, "body": [-3, 14, 2, 2]}],
    })
    fourth_goals = [
        p09.task("compute fourth power of count of values", lambda values: len(values) ** 4, ([-3, 1, 2], [4, -5])),
        p09.task("return fourth power of count of values", lambda values: len(values) ** 4, ([0, -7], [9, 1, -2])),
    ]
    fourth_holdout = p09.task("compute sum of values as total; return fourth power of result total",
                              lambda values: sum(values) ** 4, ([1, -2, 3], [-1, 0, 2]))
    fourth_topic_base = {
        "pattern": "fourth power of {0}", "type": 0, "slots": [0],
        "acceptance": queue.reference(fourth_ledger), "holdout": [fourth_holdout],
    }
    scalar_dir, scalar_dec, _ = run_case(
        "retrieval-scalar-prose-agreed", {**fourth_topic_base, "mode": "semantic-prose"}, fourth_goals,
        (("a", "pub-a", "The fourth power of an integer is the square of the square of the integer."),
         ("b", "pub-b", "The signed total of a list is valid for nonempty lists. For an integer, its fourth power equals the square of the square of it.")),
        fourth_lesson, "published", reply=True, expected_query="fourth power of integer integer result",
    )
    coach_messages = json.loads((scalar_dir / "request.json").read_text(encoding="utf-8"))["messages"]
    _, scalar_ref = coach_messages[1]["content"].rsplit("\n", 1)
    test.assertEqual(json.loads(scalar_ref), {"claim": "square of square of x"})
    p09.solve(test, "retrieval-scalar-prose-holdout", scalar_dir / "index.rgi", scalar_dec["indexSignature"],
              fourth_holdout, 0, lambda values: sum(values) ** 4)

    run_case(
        "retrieval-scalar-prose-qualified", {**fourth_topic_base, "mode": "semantic-prose"}, fourth_goals,
        (("a", "pub-a", "The fourth power of an integer is the square of the square of the integer."),
         ("b", "pub-b", "The fourth power of a positive integer is the square of the square of it.")),
        fourth_lesson, "rejected", phase="retrieval", detail="Learning retrieval source claim could not be determined",
    )
    run_case(
        "retrieval-scalar-semantic-mismatch", {**fourth_topic_base, "mode": "semantic"}, fourth_goals,
        (("a", "pub-a", "Claim: multiply square of x and x"),
         ("b", "pub-b", "Claim: multiply square of the integer by the integer")),
        fourth_lesson, "rejected", phase="verification", detail="Learned method differs from the agreed source claim", reply=True,
    )

    # Binary ([0, 0] -> 0) semantic & semantic-prose retrieval
    bin_lesson = routing.methods.fixture_lesson("squared difference of {0} and {1}", (0, 0),
                                              [((-3, 2), 7), ((0, -4), 4), ((2, 5), -1), ((-1, -1), 2)])
    bin_ledger = test.write("retrieval-binary-ledger", {
        "schemaVersion": 1,
        "cases": [{"text": "return squared difference of count of values and sum of values", "status": 0, "body": [-3, 14, 2, -3, 13, 4]}],
    })
    bin_goals = [
        p09.task("compute squared difference of count of values and sum of values",
                 lambda values: len(values) ** 2 - sum(values), ([1, -2, 3], [-4, 5])),
        p09.task("return squared difference of count of values and sum of values",
                 lambda values: len(values) ** 2 - sum(values), ([2, 0], [-1, 3, 1])),
    ]
    bin_holdout = p09.task("return squared difference of sum of values and count of values",
                           lambda values: sum(values) ** 2 - len(values), ([1, -3, 1], [2, 2]))
    bin_topic_base = {
        "pattern": "squared difference of {0} and {1}", "type": 0, "slots": [0, 0],
        "acceptance": queue.reference(bin_ledger), "holdout": [bin_holdout],
    }
    bin_dir, bin_dec, _ = run_case(
        "retrieval-binary-prose-agreed", {**bin_topic_base, "mode": "semantic-prose"}, bin_goals,
        (("a", "pub-a", "The squared difference of two integers x and y is subtract y from the square of x."),
         ("b", "pub-b", "The signed total of two integers x and y is valid for positive integers. For two integers x and y, their squared difference equals the difference between the square of x and y.")),
        bin_lesson, "published", reply=True, expected_query="squared difference of two integers integer result",
    )
    bin_messages = json.loads((bin_dir / "request.json").read_text(encoding="utf-8"))["messages"]
    _, bin_ref = bin_messages[1]["content"].rsplit("\n", 1)
    test.assertEqual(json.loads(bin_ref), {"claim": "subtract y from square of x"})
    p09.solve(test, "retrieval-binary-prose-holdout", bin_dir / "index.rgi", bin_dec["indexSignature"],
              bin_holdout, 0, lambda values: sum(values) ** 2 - len(values))

    run_case(
        "retrieval-binary-prose-qualified", {**bin_topic_base, "mode": "semantic-prose"}, bin_goals,
        (("a", "pub-a", "The squared difference of two integers x and y is subtract y from the square of x."),
         ("b", "pub-b", "The squared difference of two positive integers x and y is subtract y from the square of x.")),
        bin_lesson, "rejected", phase="retrieval", detail="Learning retrieval source claim could not be determined",
    )
    run_case(
        "retrieval-binary-semantic-unbound", {**bin_topic_base, "mode": "semantic"}, bin_goals,
        (("a", "pub-a", "Claim: subtract y from square of x"),
         ("b", "pub-b", "Claim: square of x")),
        bin_lesson, "rejected", phase="retrieval", detail="Learning retrieval source claim could not be determined",
    )
    run_case(
        "retrieval-binary-semantic-conflict", {**bin_topic_base, "mode": "semantic"}, bin_goals,
        (("a", "pub-a", "Claim: subtract y from square of x"),
         ("b", "pub-b", "Claim: sum of x and y")),
        bin_lesson, "rejected", phase="retrieval", detail="Learning retrieval sources disagree",
    )
    return {
        "scalarProseAgreed": scalar_dec["status"],
        "binaryProseAgreed": bin_dec["status"],
        "binaryQuery": "squared difference of two integers integer result",
    }


def run(executable, output, openssl):
    test = queue.signatures.RequirementPublicationSignatureTests()
    test.exe = executable
    test.directory = output
    test.documents = output / "documents"
    test.snapshots = output / "snapshots"
    test.documents.mkdir(parents=True)
    test.snapshots.mkdir()
    test.list_checkpoint = routing.LIST_CHECKPOINT.resolve(strict=True)
    type(test).directory = output
    type(test).openssl = openssl
    exe_digest = sha256(executable)
    with tempfile.TemporaryDirectory(prefix="task-retrieval-signing-") as keys:
        test.private_a = Path(keys).resolve() / "publisher.pem"
        test.trust_a = output / "trust.pem"
        test.run_openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", test.private_a)
        test.run_openssl("pkey", "-in", test.private_a, "-pubout", "-out", test.trust_a)
        base = test.snapshots / "base.rgi"
        stdout = test.run_native("seed", "requirement-method-publish", routing.COURSE, output=base, cwd=routing.ROOT,
                                 trailing=(*routing.VERIFY_EXPORT, "--sign", test.private_a, test.trust_a))
        signature = stdout.splitlines()[-1].split()[-1]
        template, jobs, lessons, _ = inbox.fixtures(test, base, signature)
        requests = load_json(Path(jobs[0]["batch"]["path"]))["requests"]
        requests[2]["text"] = requests[2]["text"].replace("selected", PRIVATE_BINDING)
        batch = test.write("retrieval-selected-batch", {"schemaVersion": 1, "requests": requests})
        job = {**jobs[0], "batch": queue.reference(batch)}
        private_tasks = [*requests, *(task for topic in template["topics"] for task in topic["holdout"])]

        def transfer(values):
            return len(values) + sum(map(abs, values))

        holdout = p09.task("return add count of values and magnitude total of values", transfer,
                           ([-31, 2, 8], [7, 0, -14, 7]))
        holdout["input"]["values"] = [18, -23, 0, 7, 7]
        baseline = p09.solve(test, "retrieval-holdout-before", base, signature, holdout, 1)
        head, success = exercise_inbox(test, template, job, lessons[0], requests, private_tasks)
        learned = p09.solve(test, "retrieval-holdout-after", Path(head["index"]), head["signature"], holdout, 0, transfer)
        failures = exercise_source_failures(test, template, requests, private_tasks)
        fallback_head, fallback = exercise_inbox(test, template, job, lessons[0], requests, private_tasks, fallback=True)
        fallback_learned = p09.solve(test, "retrieval-fallback-holdout-after", Path(fallback_head["index"]),
                                     fallback_head["signature"], holdout, 0, transfer)
        queue_results = exercise_source_queue(test, template, job, lessons[0], private_tasks)
        automatic = exercise_automatic_query(test, template, job, lessons[0], requests, base, signature)
        comparison_head, comparison = exercise_exact_comparison(test, template, job, lessons[0], private_tasks)
        comparison_learned = p09.solve(test, "retrieval-exact-holdout-after", Path(comparison_head["index"]),
                                       comparison_head["signature"], holdout, 0, transfer)
        semantic_head, semantic = exercise_semantic_comparison(test, template, job, lessons[0], private_tasks)
        semantic_learned = p09.solve(test, "retrieval-semantic-holdout-after", Path(semantic_head["index"]),
                                     semantic_head["signature"], holdout, 0, transfer)
        prose_head, prose = exercise_semantic_comparison(test, template, job, lessons[0], private_tasks, prose=True)
        prose_learned = p09.solve(test, "retrieval-prose-holdout-after", Path(prose_head["index"]),
                                  prose_head["signature"], holdout, 0, transfer)
        multi_slot = exercise_multi_slot_retrieval(test, template)
        test.assertEqual(sha256(base), template["parentSha256"])
    test.assertEqual(sha256(executable), exe_digest)
    report = {"schemaVersion": 1, "exeSha256": exe_digest, "verifierSha256": sha256(Path(__file__)),
              "inbox": success, "holdout": {"before": baseline, "learned": learned}, "sourceFailures": failures,
              "multiSource": {"inbox": fallback, "holdout": {"before": baseline, "learned": fallback_learned},
                              "queue": queue_results},
              "automaticQuery": automatic,
              "exactComparison": {**comparison, "holdout": {"before": baseline, "learned": comparison_learned}},
              "semanticComparison": {**semantic, "holdout": {"before": baseline, "learned": semantic_learned}},
              "proseComparison": {**prose, "holdout": {"before": baseline, "learned": prose_learned}},
              "multiSlotRetrieval": multi_slot}
    (output / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Task-learning retrieval verified with loopback fixtures")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        parser.error("run this verifier with Python -I -B")
    output = args.output.resolve()
    root = (routing.ROOT / "build/runs").resolve()
    if output.parent.parent != root or output.exists():
        parser.error("choose a fresh variant directory under build/runs/<name>/")
    openssl = shutil.which("openssl")
    if not openssl:
        parser.error("OpenSSL was not found on PATH")
    run(args.exe.resolve(strict=True), output, Path(openssl).resolve(strict=True))


if __name__ == "__main__":
    main()
