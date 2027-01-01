"""What the owner's trace viewer shows comes from the record. Written by the reviewer: do not edit.

`docs/cli-and-tools.md`, `telemetry`: with the export on, each finished Build, review and check run is one span with its real beginning
and end, its phase and Unit, its commit and its result. Each fact is sent once, whatever is restarted in between.
"""

from __future__ import annotations

import http.server
import json
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from factonio import ledger
from tests._promise_world import Work, World, world
from tests.test_promises import _harness

OLD = json.dumps({"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"scope": {"name": "factonio", "version": "0.5.2"}, "spans": [
    {"traceId": "7c1ba9da7c0d63db0a8291546edcdeb8", "spanId": "fde0712dc54a8025", "name": "factonio.decision.change_gate", "kind": 1,
     "startTimeUnixNano": "1796904553597997000", "endTimeUnixNano": "1796904553597997000", "attributes": []}]}]}]}) + "\n"


def nanos(at: str) -> int:
    from factonio.metrics.otlp import unix_nanos
    value = unix_nanos(at)
    assert value is not None
    return value


def spans(lines: list[str]) -> list[dict[str, Any]]:
    found = []
    for line in lines:
        for resource in json.loads(line)["resourceSpans"]:
            for scope in resource["scopeSpans"]:
                for span in scope["spans"]:
                    said = {a["key"]: next(iter(a["value"].values())) for a in span.get("attributes", [])}
                    found.append({**span, "said": said, "start": int(span["startTimeUnixNano"]), "end": int(span["endTimeUnixNano"])})
    return found


class TraceCase(unittest.TestCase):
    def traced(self, *settings: str) -> tuple[World, Work]:
        """A project with one check of its own. Its Build is finished and the export is on."""
        w: World = self.enterContext(world(hosted=True, publish_policy="auto", merge_policy="auto"))
        self.since = time.time_ns()
        self.assertEqual(w.owner("telemetry", *settings)["exit"], 0)
        _harness(w, "python3 -c 'import app'")
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(2, opens_pr=True)["ok"])
        return w, j

    def finish(self, w: World, j: Work) -> None:
        j.review(unit="value", behavior="reject")
        j.review(unit="value")
        w.tick()
        self.assertTrue(j.agent("land")["merged"])
        w.tick()

    def file(self) -> Path:
        return ledger.ledger_path().parent / "traces" / "factory-traces.jsonl"


class TestTheTrace(TraceCase):
    def test_it_says_what_ran_from_when_to_when_and_how_it_ended(self) -> None:
        w, j = self.traced("--export", "file")
        self.finish(w, j)
        seen = spans(self.file().read_text().splitlines())
        events = ledger.read(j.id)
        by_id = {e.id: e for e in events}
        self.assertEqual(len({s["traceId"] for s in seen if s["said"].get("factonio.workstream") == j.id}), 1)

        def named(name: str) -> list[dict[str, Any]]:
            return sorted((s for s in seen if s["name"] == name), key=lambda s: s["end"])

        [build] = named("build/value")
        [reported] = [e for e in events if e.type == "attempt.reported"]
        self.assertEqual((build["start"], build["end"]), (nanos(by_id[str(reported.cause)].at), nanos(reported.at)))
        self.assertEqual({k: build["said"].get(k) for k in ("factonio.phase", "factonio.unit", "factonio.card_id", "vcs.change.id",
                                                            "vcs.ref.head.revision", "cicd.pipeline.task.run.result")},
                         {"factonio.phase": "build", "factonio.unit": "value", "factonio.card_id": by_id[str(reported.cause)].data.get(
                             "card_id", build["said"].get("factonio.card_id")), "vcs.change.id": str(j.change),
                          "vcs.ref.head.revision": j.head, "cicd.pipeline.task.run.result": "success"})
        self.assertRegex(build["said"]["factonio.card_id"], "^t_")
        for lane, results in (("code", ["success", "success"]), ("behavior", ["failure", "success"])):
            checks = named(f"verify-{lane}/value")
            reports = [e for e in events if e.type == "check.reported" and e.data["lane"] == lane]
            self.assertEqual([(s["start"], s["end"]) for s in checks], [(nanos(by_id[str(e.cause)].at), nanos(e.at)) for e in reports])
            self.assertEqual([s["said"]["cicd.pipeline.task.run.result"] for s in checks], results)
            self.assertEqual([s["said"]["factonio.card_id"] for s in checks], [e.data["card_id"] for e in reports])
            self.assertEqual([s.get("status", {}).get("code") == 2 for s in checks], [r == "failure" for r in results])
        [run] = named("mechanical_verify")
        children = [s for s in seen if s.get("parentSpanId") == run["spanId"]]
        self.assertTrue(children, "each check of the project is a span of its own")
        for child in children:
            self.assertEqual(child["said"]["cicd.pipeline.task.run.result"], "success")
            self.assertTrue(run["start"] <= child["start"] < child["end"] <= run["end"], "it took some time")

    def test_each_fact_is_sent_once(self) -> None:
        from factonio.runtime import otlp_sinks
        w, j = self.traced("--export", "file")
        w.tick()
        before = self.file().read_text()
        self.finish(w, j)
        text = self.file().read_text()
        self.assertTrue(text.startswith(before))
        otlp_sinks._caught_up = None  # the process starts again
        w.tick()
        self.assertEqual(self.file().read_text(), text)
        ids = [(s["traceId"], s["spanId"]) for s in spans(text.splitlines())]
        self.assertEqual(len(ids), len(set(ids)))

    def test_a_trace_file_from_before_goes_on(self) -> None:
        w, j = self.traced("--export", "file")
        self.file().unlink(missing_ok=True)
        self.file().parent.mkdir(mode=0o700, exist_ok=True)
        self.file().write_text(OLD * 3)
        from factonio.runtime import otlp_sinks
        otlp_sinks._caught_up = None
        self.finish(w, j)
        text = self.file().read_text()
        self.assertTrue(text.startswith(OLD * 3))
        self.assertIn("verify-code/value", [s["name"] for s in spans(text.splitlines())])

    def test_a_viewer_that_was_away_gets_everything_once(self) -> None:
        got: list[str] = []
        up = threading.Event()

        class Viewer(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if up.is_set():
                    got.append(body)
                self.send_response(200 if up.is_set() else 503)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args: Any) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Viewer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        w, j = self.traced("--export", "both", "--endpoint", f"http://127.0.0.1:{server.server_port}")
        self.finish(w, j)
        self.assertEqual(got, [])
        up.set()
        for _ in range(3):
            w.tick()
        kept, sent = spans(self.file().read_text().splitlines()), spans(got)
        # A viewer gets what happened since the export was turned on. The file also has the history before it.
        self.assertEqual(sorted(s["spanId"] for s in sent), sorted(s["spanId"] for s in kept if s["start"] >= self.since))
        self.assertIn("build/value", [s["name"] for s in sent])

    def test_nothing_hidden_leaves(self) -> None:
        w, j = self.traced("--export", "file")
        self.finish(w, j)
        text = self.file().read_text()
        for private in (str(w.home), "app.VALUE is", "python3 -c"):
            self.assertNotIn(private, text)


if __name__ == "__main__":
    unittest.main()
