"""Unit 1 host-trust: the owner's decision-probe journey in a real, isolated Hermes Dashboard on loopback
(``-k authority``), signed in the normal way: headless Chromium opens the one-use link `hermes dashboard` prints to its
terminal. In that signed-in tab a browser navigation to the probe's API route carries no host sign-in (the host answers
401), while the Dashboard's Factonio page (``/factonio?probe=<id>``) renders the review and reaches the plugin through
the host SDK. Its choice then meets Factonio's own owner check: this test's host and browser are automation, so the
choice is refused (403) with nothing written, and the owner's real choice stays a human checkpoint.

Opt-in: ``FACTONIO_DASHBOARD_HERMES`` names a `hermes` launcher whose install has a built Dashboard (a source
checkout without `hermes_cli/web_dist` cannot serve one). The disposable home is the test's own; the launcher's
installed Hermes is only read."""

from __future__ import annotations

import contextlib
import json
import os
import pty
import re
import select
import signal
import subprocess
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Iterator

from tests._env import PLUGIN_ROOT
from tests.test_decision_host import dh, owner_cli, owner_home, trail_rows
from tests.test_desktop_rail_chromium import _focus_module

LAUNCHER = os.environ.get("FACTONIO_DASHBOARD_HERMES", "").strip()
READY = re.compile(rb"HERMES_DASHBOARD_READY port=(\d+)")
LAUNCH_LINK = re.compile(rb"(http://127\.0\.0\.1:\d+/webapp/launch#ticket=[A-Za-z0-9_-]{43})")
STATE_JS = """(() => {
  const status = document.querySelector('main [role=status]');
  return status && {status: status.textContent, question: document.querySelector('main p').textContent,
                    buttons: [...document.querySelectorAll('main button')].map(b => [b.textContent, b.disabled])};
})()"""


def _own_processes(home: Path) -> list[int]:
    """Live processes whose environment names this test's disposable home (the dashboard and anything it started)."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError):
                if f"HERMES_HOME={home}".encode() in (entry / "environ").read_bytes().split(b"\0"):
                    found.append(int(entry.name))
    return found


def _drain(fd: int) -> None:
    with contextlib.suppress(OSError):
        while os.read(fd, 1 << 14):
            pass


@contextlib.contextmanager
def dashboard(home: Path) -> Iterator[tuple[int, str]]:
    """``(port, one-use launch link)`` of `hermes dashboard` serving ``home`` on a free loopback port, read from the
    terminal it prints to (the link is printed only to a terminal). Every process of ``home`` is stopped on exit."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")} | {"HERMES_HOME": str(home)}
    argv = [LAUNCHER, "dashboard", "--isolated", "--host", "127.0.0.1", "--port", "0", "--no-open", "--skip-build"]
    fd, tty = pty.openpty()
    proc = subprocess.Popen(argv, stdin=tty, stdout=tty, stderr=tty, env=env, start_new_session=True)
    os.close(tty)
    out, deadline = b"", time.monotonic() + 240
    try:
        while not (READY.search(out) and LAUNCH_LINK.search(out)):
            if time.monotonic() > deadline:
                raise AssertionError("hermes dashboard printed no port and launch link: "
                                     + LAUNCH_LINK.sub(b"<link>", out)[-2000:].decode(errors="replace"))
            if select.select([fd], [], [], 1)[0]:
                try:
                    chunk = os.read(fd, 1 << 14)
                except OSError:
                    chunk = b""
                if not chunk:
                    raise AssertionError("hermes dashboard exited: " + out[-2000:].decode(errors="replace"))
                out += chunk
        ready, link = READY.search(out), LAUNCH_LINK.search(out)
        assert ready is not None and link is not None
        drain = threading.Thread(target=_drain, args=(fd,), daemon=True)  # a full terminal would stall the server
        drain.start()
        yield int(ready[1]), link[1].decode()
    finally:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for p in [proc.pid, *_own_processes(home)]:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(p, sig)
            time.sleep(2)
        proc.wait(10)
        os.close(fd)


def _wait(page: Any, expr: str, what: str, timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        with contextlib.suppress(RuntimeError):  # a navigation in flight replaces the page's context
            value = page.evaluate(expr)
            if value:
                return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.2)


class TestAuthorityRealDashboard(unittest.TestCase):
    def test_authority_signed_in_dashboard_reviews_on_the_factonio_page_never_the_raw_api_route(self):
        if not LAUNCHER:
            raise unittest.SkipTest("set FACTONIO_DASHBOARD_HERMES to a hermes launcher with a built Dashboard")
        mod = _focus_module()
        try:
            chrome = mod.media.find_chrome()
        except FileNotFoundError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        with owner_home() as home:
            (home / "plugins").mkdir(exist_ok=True)
            (home / "plugins" / "factonio").symlink_to(PLUGIN_ROOT)
            # The disposable home's own config: Factonio enabled, chats served in-process (no gateway relay).
            (home / "config.yaml").write_text("plugins:\n  enabled:\n    - factonio\ndashboard:\n  sessions: legacy\n")
            probe = dh.open_probe(owner_cli(), driver_session=None)
            before = trail_rows(home)
            with dashboard(home) as (port, link):
                base = f"http://127.0.0.1:{port}"
                page = mod.CdpPipe(chrome, 1280, 900)
                try:
                    page.open_page()
                    page.send("Page.navigate", {"url": link})  # the normal one-use sign-in of this tab
                    _wait(page, "location.pathname === '/' && !location.hash && document.readyState === 'complete'",
                          "the signed-in Dashboard")
                    raw = f"{base}/api/plugins/factonio/v2/decision-host/probes/{probe['id']}?format=sheet"
                    page.send("Page.navigate", {"url": raw})  # the old route: a navigation in the signed-in tab
                    raw_status = _wait(page, f"location.href === {json.dumps(raw)} && document.readyState === "
                                             "'complete' && performance.getEntriesByType('navigation')[0]"
                                             ".responseStatus", "the raw API navigation")
                    raw_body = page.evaluate("document.body.innerText")
                    page.send("Page.navigate", {"url": f"{base}/factonio?probe={probe['id']}"})
                    review = _wait(page, f"(() => {{ const s = {STATE_JS}; "
                                         "return s && s.status === 'Choose once.' && s; })()", "the review")
                    page.evaluate("[...document.querySelectorAll('main button')]"
                                  ".find(b => b.textContent === 'Confirm').click()")
                    refused = _wait(page, f"(() => {{ const s = {STATE_JS}; "
                                          "return s && s.status.startsWith('Not recorded') && s; })()", "the refusal")
                finally:
                    page.close()
            after, final = trail_rows(home), dh.probe_view(probe["id"], "dashboard")
        self.assertEqual(raw_status, 401, "a browser navigation carries no host sign-in")
        self.assertIn("Unauthorized", raw_body)
        self.assertEqual(review["question"], dh.PROBE_QUESTION)
        self.assertEqual(review["buttons"], [["Confirm", False], ["Decline", False]])
        # Through the host's sign-in the choice reached Factonio, whose owner check refused this caller (a worker or
        # agent running the test, and always the headless browser) with its own 403, not the host's 401.
        self.assertRegex(refused["status"], r"\ANot recorded: Owner decisions cannot be recorded (from a Factonio "
                                            r"worker|by an agent, agent terminal or automated client)\. Review the "
                                            r"probe and choose again\.\Z")
        self.assertEqual(refused["buttons"], [["Confirm", False], ["Decline", False]], "the human checkpoint stays open")
        self.assertEqual(after, before, "nothing was written")
        self.assertEqual((final["state"], final["receipt"]), ("open", None))


if __name__ == "__main__":
    unittest.main()
