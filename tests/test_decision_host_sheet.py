"""Unit 1 host-trust: the shipped decision-host review sheet in headless Chromium against the isolated
`/api/plugins/factonio` router (``-k authority``). A same-origin proxy forwards the page's requests to the router and
injects transport faults: a lost or ambiguous answer stays explicitly unknown, with every choice locked, until a
read-only recheck shows the receipt; definite refusals keep their meaning."""

from __future__ import annotations

import concurrent.futures
import contextlib
import functools
import http.server
import json
import sqlite3
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests.test_decision_host import (
    API,
    FakeHost,
    _Http,
    choice_body,
    core,
    dh,
    headers,
    intent_of,
    owner_cli,
    owner_home,
    trail_rows,
)
from tests.test_desktop_rail_chromium import _focus_module

STATE_JS = """(() => {
  const buttons = (sel) => [...document.querySelectorAll(sel + ' button')].map(b => ({label: b.textContent,
                                                                                   disabled: b.disabled}));
  return {status: document.getElementById('status').textContent, choices: buttons('#choices'),
          recheck: buttons('#recheck')};
})()"""
BUSY = ("", "Recording…", "Checking…")


class _Proxy(http.server.BaseHTTPRequestHandler):
    """Same-origin stand-in for the host: forwards each request to the router as the owner's browser (the headless
    User-Agent would be refused as automation, which `test_decision_host` covers). A POST that ``lose`` takes gets
    no answer at all: the connection closes while the router may still commit it."""

    server: Any

    def do_GET(self) -> None:
        self._forward(None)

    def do_POST(self) -> None:
        self._forward(json.loads(self.rfile.read(int(self.headers["content-length"]))))

    def _forward(self, body: Any) -> None:
        self.server.log.append((self.command, self.path))
        if self.command == "POST" and self.server.lose is not None:
            self.server.lose(self.path, body)
            self.close_connection = True
            return
        res = self.server.forward(self.command, self.path, body)
        self.send_response(res.status_code)
        for name in ("content-type", "content-security-policy"):
            if name in res.headers:
                self.send_header(name, res.headers[name])
        self.send_header("content-length", str(len(res.content)))
        self.end_headers()
        self.wfile.write(res.content)

    def log_message(self, *args: Any) -> None:
        pass


class Sheet:
    def __init__(self, page: Any, server: Any, probe_id: str) -> None:
        self.page, self.server, self.probe_id = page, server, probe_id

    def state(self) -> dict[str, Any]:
        return dict(self.page.evaluate(STATE_JS))

    def settled(self, requests: int) -> dict[str, Any]:
        """The rendered state once the page has made ``requests`` requests in all and finished handling them."""
        deadline = time.monotonic() + 15
        while True:
            state = self.state()
            if len(self.server.log) >= requests and state["status"] not in BUSY:
                return state
            if time.monotonic() > deadline:
                raise AssertionError(f"the sheet never settled: {state} after {self.server.log}")
            time.sleep(0.05)

    def click(self, label: str, requests: int) -> dict[str, Any]:
        clicked = self.page.evaluate(f"""(() => {{
          const b = [...document.querySelectorAll('button')].find(x => x.textContent === {json.dumps(label)});
          if (!b || b.disabled) return false;
          b.click();
          return true;
        }})()""")
        if not clicked:
            raise AssertionError(f"no enabled {label!r} button: {self.state()}")
        return self.settled(requests)

    def posts(self) -> int:
        return sum(1 for method, _ in self.server.log if method == "POST")


@contextlib.contextmanager
def sheet(api: _Http, probe_id: str) -> Iterator[Sheet]:
    """The real sheet page of ``probe_id`` loaded in headless Chromium through `_Proxy` (skips without Chromium)."""
    mod = _focus_module()
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    server.log, server.lose = [], None
    server.forward = lambda method, path, body: api.client.request(method, path, json=body, headers=headers())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        page = mod.CdpPipe(chrome, 480, 800)
        try:
            page.open_page()
            path = f"{API}/v2/decision-host/probes/{probe_id}"
            page.send("Page.navigate", {"url": f"http://127.0.0.1:{server.server_port}{path}?format=sheet"})
            yield Sheet(page, server, probe_id)
        finally:
            page.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextlib.contextmanager
def paused_commit() -> Iterator[tuple[threading.Event, threading.Event]]:
    """Every choice commit sets ``entered``, then waits for ``release``: the original submission is still running."""
    entered, release, original = threading.Event(), threading.Event(), dh.store.record_choice

    def pending(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        if not release.wait(15):
            raise RuntimeError("the paused commit was never released")
        return original(*args, **kwargs)

    try:
        with mock.patch.object(dh.store, "record_choice", side_effect=pending):
            yield entered, release
    finally:
        release.set()


@contextlib.contextmanager
def write_lock(home: Path) -> Iterator[None]:
    """Another Trail writer holds the write lock past the retry budget (WAL readers still read)."""
    from factonio import trail

    conn = sqlite3.connect(str(home / "plugin-data" / "factonio" / "trail.db"), isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        with mock.patch.object(trail, "_BUSY_TIMEOUT_MS", 5), mock.patch.object(trail, "_DURABLE_DEADLINE_S", 0.2):
            yield
    finally:
        conn.rollback()
        conn.close()


class TestAuthoritySheet(unittest.TestCase):
    def assert_unknown_and_locked(self, state: dict[str, Any], choice: str = "confirm") -> None:
        self.assertTrue(state["status"].startswith("Outcome unknown:"), state["status"])
        self.assertIn(f"Your {choice} choice may still be recorded", state["status"])
        self.assertNotIn("Not recorded", state["status"])
        self.assertEqual([b["label"] for b in state["choices"]], ["Confirm", "Decline"])
        self.assertTrue(all(b["disabled"] for b in state["choices"]), state["choices"])
        self.assertEqual(state["recheck"], [{"label": "Check again", "disabled": False}])

    def test_authority_sheet_lost_answer_stays_unknown_past_open_reads_and_converges_to_the_original_receipt(self):
        api, host = _Http(), FakeHost()
        with owner_home(host) as home, concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            probe = api.open()
            with sheet(api, probe["id"]) as page, paused_commit() as (entered, release):
                ready = page.settled(2)  # the page itself, then its read
                self.assertEqual((ready["status"], [b["disabled"] for b in ready["choices"]]),
                                 ("Choose once.", [False, False]))
                original: list[concurrent.futures.Future[Any]] = []

                def lose(path: str, body: Any) -> None:
                    original.append(pool.submit(api.client.post, path, json=body, headers=headers()))
                    assert entered.wait(15), "the original submission reached the commit"
                page.server.lose = lose
                lost = page.click("Confirm", 4)  # the read after the lost answer finds the probe still open
                self.assert_unknown_and_locked(lost)
                rechecked = page.click("Check again", 5)
                self.assert_unknown_and_locked(rechecked)
                release.set()
                committed = original[0].result(timeout=15)
                settled = page.click("Check again", 6)
            rows = trail_rows(home)
        self.assertIn("Last check: open, no receipt yet.", rechecked["status"])
        self.assertEqual(committed.status_code, 201)
        receipt = committed.json()["receipt"]
        self.assertTrue(settled["status"].startswith(f"Recorded: confirm (receipt {receipt['id']}) via dashboard."),
                        settled["status"])
        self.assertEqual((settled["choices"], settled["recheck"]), ([], []))
        self.assertEqual(page.posts(), 1, "a recheck only reads; nothing is resent")
        self.assertEqual((rows.count(("decision_host_choice", "human")), len(host.calls)), (1, 1))

    def test_authority_sheet_an_unreadable_check_after_a_lost_answer_stays_unknown_and_never_unlocks(self):
        api = _Http()
        with owner_home():
            probe = api.open(session=None)
            with sheet(api, probe["id"]) as page:
                page.settled(2)
                page.server.lose = lambda path, body: None  # the answer is lost; whether it committed is unknown
                with mock.patch.object(dh.store, "read_probe", side_effect=sqlite3.OperationalError("locked")):
                    unread = page.click("Decline", 4)
                self.assert_unknown_and_locked(unread, "decline")
                later = page.click("Check again", 5)  # an open read with no receipt still proves nothing
        self.assertIn("The check failed: The Decision Trail could not be read", unread["status"])
        self.assert_unknown_and_locked(later, "decline")
        self.assertIn("Last check: open, no receipt yet.", later["status"])

    def test_authority_sheet_an_unavailable_store_is_unknown_never_unrecorded(self):
        api, original = _Http(), dh.store.record_choice

        def committed_then_failed(*args: Any, **kwargs: Any) -> Any:
            original(*args, **kwargs)
            raise sqlite3.OperationalError("disk I/O error")
        with owner_home() as home:
            committed, untouched = api.open(session=None), api.open(session=None)
            with sheet(api, committed["id"]) as page:
                page.settled(2)
                with mock.patch.object(dh.store, "record_choice", side_effect=committed_then_failed):
                    converged = page.click("Confirm", 4)  # the read after the 503 already shows the commit
            with sheet(api, untouched["id"]) as page:
                page.settled(2)
                with write_lock(home):
                    locked = page.click("Confirm", 4)
                self.assert_unknown_and_locked(locked)
        self.assertTrue(converged["status"].startswith("Recorded: confirm (receipt d_"), converged["status"])
        self.assertIn("an earlier submission of it may already be recorded", locked["status"])
        self.assertIn("Last check: open, no receipt yet.", locked["status"])

    def test_authority_sheet_definite_refusals_keep_their_meaning(self):
        api = _Http()

        def late() -> datetime:
            return datetime.now(timezone.utc) + timedelta(hours=1)
        with owner_home():
            expiring, won, refused = (api.open(session=None) for _ in range(3))
            with sheet(api, expiring["id"]) as page:
                page.settled(2)
                with mock.patch.object(dh, "decide", functools.partial(dh.decide, now=late)), \
                        mock.patch.object(dh, "probe_view", functools.partial(dh.probe_view, now=late)):
                    expired = page.click("Confirm", 4)
            with sheet(api, won["id"]) as page:
                page.settled(2)
                cli_view = dh.probe_view(won["id"], "cli")
                cli = dh.decide(won["id"], owner_cli(), choice="decline", version=won["version"],
                                idempotency_key="cli-key-1",
                                confirm=lambda terms: core.intent_verdict(intent_of(cli_view, "decline"), terms))
                lost_race = page.click("Confirm", 4)
            with sheet(api, refused["id"]) as page:
                page.settled(2)
                forward = page.server.forward
                page.server.forward = lambda method, path, body: forward(
                    method, path, body if body is None else {**body, "intent": "0" * 64})
                stale = page.click("Confirm", 4)
        self.assertEqual(expired["status"], "Not recorded: This request expired; nothing was recorded. "
                                            "This probe is expired; nothing can be recorded.")
        self.assertEqual((expired["choices"], expired["recheck"]), ([], []))
        self.assertTrue(lost_race["status"].startswith(f"Recorded: decline (receipt {cli['receipt']['id']})"),
                        lost_race["status"])
        self.assertEqual((lost_race["choices"], lost_race["recheck"]), ([], []))
        self.assertTrue(stale["status"].startswith("Not recorded: "), stale["status"])
        self.assertTrue(stale["status"].endswith("Review the probe and choose again."), stale["status"])
        self.assertEqual(([b["disabled"] for b in stale["choices"]], stale["recheck"]), ([False, False], []))


class TestAuthorityReplayUnavailable(unittest.TestCase):
    def test_authority_an_early_open_read_never_means_the_running_choice_failed(self):
        api, host = _Http(), FakeHost()
        with owner_home(host), concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool, \
                paused_commit() as (entered, release):
            probe = api.open()
            body = choice_body(probe)
            running = pool.submit(api.post, probe["id"], body)
            self.assertTrue(entered.wait(15))
            early = api.get(probe["id"]).json()["request"]
            release.set()
            first = running.result(timeout=15)
            final = api.get(probe["id"]).json()["request"]
            replay = api.post(probe["id"], body)
            other = api.post(probe["id"], choice_body(probe, "decline", key="key-0002"))
        self.assertEqual((early["state"], early["receipt"]), ("open", None))
        self.assertEqual((first.status_code, final["state"], final["receipt"]), (201, "decided", first.json()["receipt"]))
        self.assertEqual((replay.status_code, replay.json()["receipt"], other.status_code),
                         (200, first.json()["receipt"], 409))
        self.assertEqual(len(host.calls), 1)

    def test_authority_a_replay_the_store_cannot_check_never_denies_the_earlier_commit(self):
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            probe = api.open()
            body = choice_body(probe)
            first = api.post(probe["id"], body)  # its answer is lost: the owner retries the identical request
            with write_lock(home):
                locked = api.post(probe["id"], body)
                seen = api.get(probe["id"]).json()["request"]
            with mock.patch.object(dh.store, "read_probe", side_effect=sqlite3.OperationalError("locked")):
                unread = api.post(probe["id"], body)
            again = api.post(probe["id"], body)
        self.assertEqual(first.status_code, 201)
        for res in (locked, unread):
            detail = res.json()["detail"]
            self.assertEqual((res.status_code, detail["code"]), (503, "store_unavailable"))
            self.assertNotIn("nothing was recorded", detail["message"])
            self.assertIn("may already be recorded. Check the probe's status", detail["message"])
        self.assertEqual(seen["receipt"], first.json()["receipt"], "the committed choice is readable meanwhile")
        self.assertEqual((again.status_code, again.json()["receipt"]), (200, first.json()["receipt"]))
        self.assertEqual(len(host.calls), 1, "one notice, never resent")


if __name__ == "__main__":
    unittest.main()
