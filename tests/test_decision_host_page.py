"""Unit 1 host-trust: the shipped Dashboard decision page (`dashboard/review.js`) in headless Chromium against the
isolated `/api/plugins/factonio` router (``-k authority``). A stand-in host serves the page under the public Dashboard
plugin SDK contract (`window.__HERMES_PLUGIN_SDK__.authedFetch`, `window.__HERMES_PLUGINS__.register`) and refuses any
API request that did not come through `authedFetch`; it forwards the rest to the router and injects transport faults.
A lost or ambiguous answer stays explicitly unknown, with every choice locked, until a read-only recheck shows the
receipt; an accepted answer whose body was lost reads recorded; definite refusals keep their meaning. The real Hermes
Dashboard journey is `tests/test_decision_host_dashboard.py`."""

from __future__ import annotations

import concurrent.futures
import contextlib
import functools
import http.client
import http.server
import json
import secrets
import sqlite3
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT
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

REVIEW_JS = PLUGIN_ROOT / "dashboard" / "review.js"
SDK_HEADER = "X-Hermes-Session-Token"
# The host page: the public SDK globals, the shipped bundle, then the registered page rendered as the host would.
HOST_PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body><script>
window.__registered = {{}}; window.__effects = []; window.__errors = [];
addEventListener("error", (e) => window.__errors.push(String(e.message)));
addEventListener("unhandledrejection", (e) => window.__errors.push(String(e.reason)));
window.__HERMES_PLUGIN_SDK__ = {{
  React: {{ createElement: (type, props) => ({{ type, props }}) }},
  hooks: {{ useRef: (value) => ({{ current: value }}), useEffect: (fn) => {{ window.__effects.push(fn); }} }},
  authedFetch: (url, init) => fetch(url, {{ ...init, credentials: "same-origin",
    headers: {{ ...((init && init.headers) || {{}}), {header}: {token} }} }}),
}};
window.__HERMES_PLUGINS__ = {{ register: (name, component) => {{ window.__registered[name] = component; }} }};
</script><script src="/review.js"></script><script>
const page = window.__registered.factonio();
const root = document.createElement(page.type);
page.props.ref.current = root;
document.body.append(root);
for (const effect of window.__effects) effect();
</script></body></html>"""
STATE_JS = """(() => {
  const root = document.querySelector('main');
  const buttons = (box) => [...box.querySelectorAll('button')].map(b => ({label: b.textContent, disabled: b.disabled}));
  return {status: root.querySelector('[role=status]').textContent, choices: buttons(root.children[4]),
          recheck: buttons(root.children[5])};
})()"""
BUSY = ("", "Recording…", "Checking…")


class _Host(http.server.BaseHTTPRequestHandler):
    """Same-origin stand-in for the Dashboard host: serves the page and the bundle, and forwards each API request the
    page made through `authedFetch` to the router as the owner's browser (the headless User-Agent would be refused as
    automation, which `test_decision_host` covers). Any other API request is a 401, as the real host answers a request
    without the tab's sign-in. The browser's own ``GET /favicon.ico`` gets an empty 204 and is neither logged nor
    forwarded: it is not an API request. A POST that ``lose`` takes gets no answer at all: the connection closes while the
    router may still commit it."""

    server: Any

    def do_GET(self) -> None:
        if self.path.startswith("/factonio"):
            self._reply(200, "text/html", HOST_PAGE.format(header=json.dumps(SDK_HEADER),
                                                           token=json.dumps(self.server.token)).encode())
        elif self.path == "/review.js":
            self._reply(200, "application/javascript", REVIEW_JS.read_bytes())
        elif self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self._forward(None)

    def do_POST(self) -> None:
        self._forward(json.loads(self.rfile.read(int(self.headers["content-length"]))))

    def _reply(self, status: int, kind: str, content: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _forward(self, body: Any) -> None:
        if self.headers.get(SDK_HEADER) != self.server.token:
            self.server.unsigned.append(self.path)
            self._reply(401, "application/json", b'{"detail":"Unauthorized"}')
            return
        self.server.log.append((self.command, self.path))
        if self.command == "POST" and self.server.lose is not None:
            self.server.lose(self.path, body)
            self.close_connection = True
            return
        res = self.server.forward(self.command, self.path, body)
        content = res.content if self.server.mangle is None else self.server.mangle(self.command, res.content)
        self._reply(res.status_code, res.headers.get("content-type", "application/json"), content)

    def log_message(self, *args: Any) -> None:
        pass


class Page:
    def __init__(self, page: Any, server: Any, probe_id: str) -> None:
        self.page, self.server, self.probe_id = page, server, probe_id

    def state(self) -> dict[str, Any]:
        return dict(self.page.evaluate(STATE_JS))

    def settled(self, requests: int) -> dict[str, Any]:
        """The rendered state once the page has made ``requests`` API requests in all and finished handling them."""
        deadline = time.monotonic() + 15
        while True:
            state = self.state() if self.page.evaluate("Boolean(document.querySelector('main'))") else None
            if state and len(self.server.log) >= requests and state["status"] not in BUSY:
                return state
            if time.monotonic() > deadline:
                raise AssertionError(f"the page never settled: {state} after {self.server.log}")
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
def host(api: _Http) -> Iterator[Any]:
    """`_Host` serving on a loopback port, forwarding signed API requests to ``api``'s router."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Host)
    server.log, server.unsigned, server.lose, server.mangle = [], [], None, None
    server.token = secrets.token_hex(8)  # a stand-in for the host's sign-in, never a real credential
    server.forward = lambda method, path, body: api.client.request(method, path, json=body, headers=headers())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextlib.contextmanager
def review(api: _Http, probe_id: str) -> Iterator[Page]:
    """The Dashboard page ``/factonio?probe=<probe_id>`` loaded in headless Chromium through `_Host` (skips without
    Chromium). On exit, every API request the page made went through `authedFetch`."""
    mod = _focus_module()
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    with host(api) as server:
        page = mod.CdpPipe(chrome, 480, 800)
        try:
            page.open_page()
            page.send("Page.navigate", {"url": f"http://127.0.0.1:{server.server_port}/factonio?probe={probe_id}"})
            yield Page(page, server, probe_id)
            errors = page.evaluate("window.__errors")
        finally:
            page.close()
    assert server.unsigned == [], f"requests outside the host SDK: {server.unsigned}"
    assert errors == [], f"uncaught page errors: {errors}"


class TestHostFavicon(unittest.TestCase):
    """The stand-in host itself, over plain HTTP (no browser): the favicon is not API traffic, and an unsigned probe
    read or choice is still detected and refused without reaching the router."""

    def test_favicon_is_served_locally_while_unsigned_probe_reads_and_choices_are_refused(self):
        forwarded: list[tuple[str, str]] = []
        probe = "/api/plugins/factonio/v2/decision-host/probes/d_000000000001"
        with host(_Http()) as server:
            server.forward = lambda method, path, body: forwarded.append((method, path))

            def call(method: str, path: str, body: Any = None) -> tuple[int, bytes]:
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    conn.request(method, path, body=None if body is None else json.dumps(body),
                                 headers={"content-type": "application/json"})
                    res = conn.getresponse()
                    return res.status, res.read()
                finally:
                    conn.close()
            icon = call("GET", "/favicon.ico")
            self.assertEqual((icon, server.log, server.unsigned), ((204, b""), [], []))
            read = call("GET", f"{probe}?surface=dashboard")
            choice = call("POST", f"{probe}/choices?surface=dashboard", {"choice": "confirm"})
        self.assertEqual([read, choice], [(401, b'{"detail":"Unauthorized"}')] * 2)
        self.assertEqual(server.unsigned, [f"{probe}?surface=dashboard", f"{probe}/choices?surface=dashboard"])
        self.assertEqual((server.log, forwarded), ([], []))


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


class TestAuthorityPage(unittest.TestCase):
    def assert_unknown_and_locked(self, state: dict[str, Any], choice: str = "confirm") -> None:
        self.assertTrue(state["status"].startswith("Outcome unknown:"), state["status"])
        self.assertIn(f"Your {choice} choice may still be recorded", state["status"])
        self.assertNotIn("Not recorded", state["status"])
        self.assertEqual([b["label"] for b in state["choices"]], ["Confirm", "Decline"])
        self.assertTrue(all(b["disabled"] for b in state["choices"]), state["choices"])
        self.assertEqual(state["recheck"], [{"label": "Check again", "disabled": False}])

    def test_authority_page_lost_answer_stays_unknown_past_open_reads_and_converges_to_the_original_receipt(self):
        api, host = _Http(), FakeHost()
        with owner_home(host) as home, concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            probe = api.open()
            with review(api, probe["id"]) as page, paused_commit() as (entered, release):
                ready = page.settled(1)  # its first read
                self.assertEqual((ready["status"], [b["disabled"] for b in ready["choices"]]),
                                 ("Choose once.", [False, False]))
                original: list[concurrent.futures.Future[Any]] = []

                def lose(path: str, body: Any) -> None:
                    original.append(pool.submit(api.client.post, path, json=body, headers=headers()))
                    assert entered.wait(15), "the original submission reached the commit"
                page.server.lose = lose
                lost = page.click("Confirm", 3)  # the read after the lost answer finds the probe still open
                self.assert_unknown_and_locked(lost)
                rechecked = page.click("Check again", 4)
                self.assert_unknown_and_locked(rechecked)
                release.set()
                committed = original[0].result(timeout=15)
                settled = page.click("Check again", 5)
            rows = trail_rows(home)
        self.assertIn("Last check: open, no receipt yet.", rechecked["status"])
        self.assertEqual(committed.status_code, 201)
        receipt = committed.json()["receipt"]
        self.assertTrue(settled["status"].startswith(f"Recorded: confirm (receipt {receipt['id']}) via dashboard."),
                        settled["status"])
        self.assertEqual((settled["choices"], settled["recheck"]), ([], []))
        self.assertEqual(page.posts(), 1, "a recheck only reads; nothing is resent")
        self.assertEqual((rows.count(("decision_host_choice", "human")), len(host.calls)), (1, 1))

    def test_authority_page_sends_a_desktop_test_to_desktop_without_a_control(self):
        api = _Http()
        with owner_home() as home:
            probe_id = dh.open_probe(owner_cli(), driver_session=None, desktop_test=True)["id"]
            with review(api, probe_id) as page:
                state = page.settled(1)
            self.assertEqual(trail_rows(home), [("decision_host_probe", "cli")])
        self.assertIn("Only Hermes Desktop can answer this test", state["status"])
        self.assertEqual((state["choices"], state["recheck"]), ([], []))

    def test_authority_page_only_reads_a_reserved_desktop_test(self):
        api = _Http()
        with owner_home() as home:
            view = dh.open_probe(owner_cli(), driver_session=None, desktop_test=True)
            res = api.client.post(f"{API}/v2/decision-host/probes/{view['id']}/reservations?surface=desktop", headers=headers(),
                                  json={"version": "1", "terms_digest": view["terms_digest"], "attempt_id": "key-0001"})
            self.assertEqual(res.status_code, 201, res.text)
            rows = trail_rows(home)
            with review(api, view["id"]) as page:
                state = page.settled(1)
            self.assertEqual(trail_rows(home), rows)
        self.assertEqual(state["status"], "This Desktop test's only attempt is reserved; no choice is recorded. This page only "
                                          "reads it.")
        self.assertEqual((state["choices"], state["recheck"]), ([], []))

    def test_authority_page_says_nothing_can_be_recorded_for_an_expired_desktop_test(self):
        api = _Http()
        with owner_home() as home:
            opened = datetime.now(timezone.utc) - timedelta(hours=1)
            probe_id = dh.open_probe(owner_cli(), driver_session=None, desktop_test=True, now=lambda: opened)["id"]
            with review(api, probe_id) as page:
                state = page.settled(1)
            self.assertEqual(trail_rows(home), [("decision_host_probe", "cli")])
        self.assertEqual(state["status"], "This probe is expired; nothing can be recorded.")
        self.assertEqual((state["choices"], state["recheck"]), ([], []))

    def test_authority_page_an_unreadable_check_after_a_lost_answer_stays_unknown_and_never_unlocks(self):
        api = _Http()
        with owner_home():
            probe = api.open(session=None)
            with review(api, probe["id"]) as page:
                page.settled(1)
                page.server.lose = lambda path, body: None  # the answer is lost; whether it committed is unknown
                with mock.patch.object(dh.store, "read_probe", side_effect=sqlite3.OperationalError("locked")):
                    unread = page.click("Decline", 3)
                self.assert_unknown_and_locked(unread, "decline")
                later = page.click("Check again", 4)  # an open read with no receipt still proves nothing
        self.assertIn("The check failed: The Decision Trail could not be read", unread["status"])
        self.assert_unknown_and_locked(later, "decline")
        self.assertIn("Last check: open, no receipt yet.", later["status"])

    def test_authority_page_an_unavailable_store_is_unknown_never_unrecorded(self):
        api, original = _Http(), dh.store.record_choice

        def committed_then_failed(*args: Any, **kwargs: Any) -> Any:
            original(*args, **kwargs)
            raise sqlite3.OperationalError("disk I/O error")
        with owner_home() as home:
            committed, untouched = api.open(session=None), api.open(session=None)
            with review(api, committed["id"]) as page:
                page.settled(1)
                with mock.patch.object(dh.store, "record_choice", side_effect=committed_then_failed):
                    converged = page.click("Confirm", 3)  # the read after the 503 already shows the commit
            with review(api, untouched["id"]) as page:
                page.settled(1)
                with write_lock(home):
                    locked = page.click("Confirm", 3)
                self.assert_unknown_and_locked(locked)
        self.assertTrue(converged["status"].startswith("Recorded: confirm (receipt d_"), converged["status"])
        self.assertIn("an earlier submission of it may already be recorded", locked["status"])
        self.assertIn("Last check: open, no receipt yet.", locked["status"])

    def test_authority_page_a_commit_whose_receipt_cannot_be_read_back_reads_recorded_never_unknown(self):
        api, real = _Http(), dh.store.read_probe
        with owner_home() as home:
            probes = {choice: api.open(session=None) for choice in ("confirm", "decline")}
            shown = {}
            for choice, probe in probes.items():
                with review(api, probe["id"]) as page:
                    page.settled(1)
                    reads = iter([real])  # decide's own first read works; every later read fails

                    def flaky(*args: Any, reads: Iterator[Any] = reads, **kwargs: Any) -> Any:
                        return next(reads, mock.Mock(side_effect=sqlite3.OperationalError("locked")))(*args, **kwargs)
                    with mock.patch.object(dh.store, "read_probe", side_effect=flaky):
                        shown[choice] = page.click(choice.capitalize(), 2)
            rows = trail_rows(home)
        for choice, state in shown.items():
            self.assertTrue(state["status"].startswith(f"Recorded: {choice} (receipt d_"), state["status"])
            self.assertNotIn("unknown", state["status"].lower())
            self.assertEqual((state["choices"], state["recheck"]), ([], []))
        self.assertEqual(rows.count(("decision_host_choice", "human")), 2)

    def test_authority_page_an_accepted_answer_whose_body_is_lost_reads_recorded_until_the_receipt_shows(self):
        api = _Http()
        with owner_home():
            probe = api.open(session=None)
            with review(api, probe["id"]) as page:
                page.settled(1)
                page.server.mangle = lambda method, content: b""  # 2xx statuses arrive, their bodies do not
                accepted = page.click("Confirm", 3)
                page.server.mangle = None
                settled = page.click("Check again", 4)
        self.assertTrue(accepted["status"].startswith(
            "Recorded: the server accepted your confirm choice, but its receipt could not be read yet."),
            accepted["status"])
        self.assertNotIn("Outcome unknown", accepted["status"])
        self.assertTrue(all(b["disabled"] for b in accepted["choices"]), accepted["choices"])
        self.assertEqual(accepted["recheck"], [{"label": "Check again", "disabled": False}])
        self.assertTrue(settled["status"].startswith("Recorded: confirm (receipt d_"), settled["status"])
        self.assertEqual(page.posts(), 1)

    def test_authority_page_a_malformed_successful_answer_settles_only_on_a_valid_read_of_the_original_receipt(self):
        def other_probe(content: bytes) -> bytes:
            body = json.loads(content)
            return json.dumps({**body, "request": {**body["request"], "id": "d_ffffffffffff"}}).encode()
        answers = {"201 {}": lambda content: b"{}", "request null": lambda content: b'{"request":null,"replayed":true}',
                   "another probe": other_probe}
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            for choice, (name, answer) in ((c, a) for c in ("confirm", "decline") for a in answers.items()):
                with self.subTest(choice=choice, answer=name):
                    probe, notices = api.open(), len(host.calls)
                    with review(api, probe["id"]) as page:
                        page.settled(1)
                        page.server.mangle = lambda method, content, answer=answer: (
                            answer(content) if method == "POST" else content)
                        shown = page.click(choice.capitalize(), 3)  # the read after it shows the commit
                    receipt = api.get(probe["id"]).json()["request"]["receipt"]
                    self.assertTrue(shown["status"].startswith(f"Recorded: {choice} (receipt {receipt['id']}) via "
                                                               "dashboard."), shown["status"])
                    self.assertEqual((shown["choices"], shown["recheck"], page.posts()), ([], [], 1))
                    self.assertEqual(len(host.calls), notices + 1)
            rows = trail_rows(home)
        self.assertEqual(rows.count(("decision_host_choice", "human")), 2 * len(answers))

    def test_authority_page_an_incomplete_or_inconsistent_read_after_an_accepted_answer_keeps_check_again(self):
        def answer(content: bytes) -> bytes:
            return b""  # 2xx statuses arrive, their bodies do not

        def partial(content: bytes) -> bytes:
            return json.dumps({"request": {"receipt": json.loads(content)["request"]["receipt"]}}).encode()

        def other_probe(content: bytes) -> bytes:
            body = json.loads(content)
            return json.dumps({"request": {**body["request"], "id": "d_ffffffffffff"}}).encode()
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            for choice in ("confirm", "decline"):
                probe = api.open()
                with review(api, probe["id"]) as page:
                    page.settled(1)
                    page.server.mangle = lambda method, content: (partial if method == "GET" else answer)(content)
                    accepted = page.click(choice.capitalize(), 3)
                    page.server.mangle = lambda method, content: other_probe(content)
                    inconsistent = page.click("Check again", 4)
                    page.server.mangle = None
                    settled = page.click("Check again", 5)
                    posts = page.posts()
                receipt = api.get(probe["id"]).json()["request"]["receipt"]
                for state in (accepted, inconsistent):
                    self.assertTrue(state["status"].startswith(f"Recorded: the server accepted your {choice} choice, "
                                                               "but its receipt could not be read yet."), state)
                    self.assertTrue(all(b["disabled"] for b in state["choices"]), state["choices"])
                    self.assertEqual(state["recheck"], [{"label": "Check again", "disabled": False}])
                self.assertTrue(settled["status"].startswith(f"Recorded: {choice} (receipt {receipt['id']})"), settled)
                self.assertEqual((settled["choices"], settled["recheck"], posts), ([], [], 1))
            rows = trail_rows(home)
        self.assertEqual((rows.count(("decision_host_choice", "human")), len(host.calls)), (2, 2))

    def test_authority_page_a_choice_the_browser_cannot_prepare_is_not_sent_and_can_be_chosen_again(self):
        generators = {"missing": "undefined", "throwing": "() => { throw new Error('insecure context'); }",
                      "weak": "() => 'not-a-uuid'"}
        api, host = _Http(), FakeHost()
        with owner_home(host) as home:
            for choice, (name, generator) in ((c, g) for c in ("confirm", "decline") for g in generators.items()):
                with self.subTest(choice=choice, generator=name):
                    probe, notices, rows = api.open(), len(host.calls), len(trail_rows(home))
                    with review(api, probe["id"]) as page:
                        page.settled(1)
                        page.page.evaluate("Object.defineProperty(crypto, 'randomUUID', "
                                           f"{{value: {generator}, configurable: true}})")
                        unsent = page.click(choice.capitalize(), 1)
                        stored, unsent_rows = api.get(probe["id"]).json()["request"], len(trail_rows(home))
                        unsent_posts, unsent_notices = page.posts(), len(host.calls)
                        page.page.evaluate("delete crypto.randomUUID")  # the control: a capable browser
                        sent = page.click(choice.capitalize(), 2)
                        posts = page.posts()
                    status = unsent["status"]
                    self.assertTrue(status.startswith("Not sent: this browser could not prepare your "
                                                      f"{choice} choice"), status)
                    self.assertIn("Nothing was sent or recorded.", status)
                    self.assertIn("https or localhost", status)
                    for claim in ("Outcome unknown", "may still be recorded", "accepted", "Recording"):
                        self.assertNotIn(claim, status)
                    self.assertEqual(([b["disabled"] for b in unsent["choices"]], unsent["recheck"]),
                                     ([False, False], []))
                    self.assertEqual((unsent_posts, unsent_rows - rows, unsent_notices - notices), (0, 0, 0))
                    self.assertEqual((stored["state"], stored["receipt"]), ("open", None))
                    receipt = api.get(probe["id"]).json()["request"]["receipt"]
                    self.assertTrue(sent["status"].startswith(f"Recorded: {choice} (receipt {receipt['id']})"),
                                    sent["status"])
                    self.assertEqual((sent["choices"], sent["recheck"], posts), ([], [], 1))
                    self.assertEqual(len(host.calls), notices + 1)

    def test_authority_page_without_a_probe_id_reads_nothing(self):
        with owner_home(), review(_Http(), "../v2/status") as page:
            deadline = time.monotonic() + 15
            while not page.page.evaluate("Boolean(document.querySelector('[role=status]')?.textContent)"):
                self.assertLess(time.monotonic(), deadline, "the page never rendered")
                time.sleep(0.05)
            state = page.state()
        self.assertTrue(state["status"].startswith("This is not a probe link."), state["status"])
        self.assertEqual((state["choices"], page.server.log), ([], []))

    def test_authority_page_definite_refusals_keep_their_meaning(self):
        api = _Http()

        def late() -> datetime:
            return datetime.now(timezone.utc) + timedelta(hours=1)
        with owner_home():
            expiring, won, refused = (api.open(session=None) for _ in range(3))
            with review(api, expiring["id"]) as page:
                page.settled(1)
                with mock.patch.object(dh, "decide", functools.partial(dh.decide, now=late)), \
                        mock.patch.object(dh, "probe_view", functools.partial(dh.probe_view, now=late)):
                    expired = page.click("Confirm", 3)
            with review(api, won["id"]) as page:
                page.settled(1)
                cli_view = dh.probe_view(won["id"], "cli")
                cli = dh.decide(won["id"], owner_cli(), choice="decline", version=won["version"],
                                idempotency_key="cli-key-1",
                                confirm=lambda terms: core.intent_verdict(intent_of(cli_view, "decline"), terms))
                lost_race = page.click("Confirm", 3)
            with review(api, refused["id"]) as page:
                page.settled(1)
                forward = page.server.forward
                page.server.forward = lambda method, path, body: forward(
                    method, path, body if body is None else {**body, "intent": "0" * 64})
                stale = page.click("Confirm", 3)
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
