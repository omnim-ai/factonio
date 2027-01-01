"""The driver of the promise tests (`docs/PROMISES.md`): one installed Factonio on one Git Repository, used only through
what people and agents use: the CLI, the HTTP API, the agent tools, a worker's own hand-off, the forge and Git.

The promise tests never name a table, a stored row or a Card stamp. When a public surface moves, this file adapts and the
promises do not.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence
from unittest import mock
from urllib.parse import urlencode

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._promise_gh import STATE, VICTIM, Forge, commit_on
from tests._repo_fixtures import _cli, _commit, _git, _git_env

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

API = "/api/plugins/factonio"
SESSION = "owner-session"
REVIEWERS = ("verify:code", "verify:behavior")
REQUEST = "Set VALUE to 2.\n\nDone when app.VALUE is 2."
CHECKS_PASS = "At least one check succeeds at the exact head and none fail or remain pending."


def plan(goal: str = "app.VALUE is 2.", value: int = 2, units: tuple[str, ...] = ("value",), *, has_ui: bool = False) -> dict[str, Any]:
    """The plan a Define worker writes: what each Unit promises, and one check the forge decides."""
    def promises(unit: str) -> dict[str, Any]:
        name, module, outcome = ("VALUE", "app", goal) if unit == "value" else (unit.upper(), unit, f"{unit}.{unit.upper()} is 2.")
        return {"id": f"{unit}-set", "kind": "local", "outcome": outcome, "scope": {"units": [unit]},
                "cases": [{"start": f"{name} has its old value.", "action": f"Read {module}.{name}.", "expected": f"It is {value}."}],
                "checks": [f'python3 -c "import {module}"']}

    return {
        "schema_version": 1, "title": "Set value", "has_ui": has_ui,
        "units": [{"id": unit, "title": f"Set {unit.upper()}", "depends_on": []} for unit in units],
        "criteria": [*map(promises, units), {
            "id": "checks-pass", "kind": "forge_checks", "outcome": CHECKS_PASS, "scope": {"workstream": True},
            "cases": [{"start": "The Change is published.", "action": "Read its checks.", "expected": "One succeeded and none failed."}],
            "checks": ["The checks of the exact head on the forge."]}],
        "non_goals": ["No other constant changes."], "approach": "Edit the constant."}


# What Desktop offers the owner: the action's kind and its choice there, as (what it is about, the answer) here.
OFFERS = {
    ("plan_decision", "approve"): ("plan", "approve"), ("plan_decision", "hold"): ("plan", "hold"),
    ("plan_decision", "request-changes"): ("plan", "send back"), ("approve_design", None): ("design", "approve"),
    ("request_design_revision", None): ("design", "send back"), ("countersign", None): ("rejection", "accept"),
    ("revoke_countersign", None): ("rejection", "take back"),
    ("decide", "accept_review"): ("rejection", "accept"), ("decide", "leave_review"): ("rejection", "leave"),
    ("decide", "take_back"): ("rejection", "take back"),
    ("record_retry_decision", "complete_fix"): ("limit", "one more Build"),
    ("record_retry_decision", "different_approach"): ("limit", "another approach"),
    ("record_retry_decision", "spec_conflict"): ("limit", "change the request"),
    ("record_retry_decision", "verification_problem"): ("limit", "fix the check"),
    ("decide", "complete_fix"): ("limit", "one more Build"), ("decide", "different_approach"): ("limit", "another approach"),
    ("decide", "spec_conflict"): ("limit", "change the request"), ("decide", "verification_problem"): ("limit", "fix the check"),
    ("decide", "approve_plan"): ("plan", "approve"), ("decide", "hold_plan"): ("plan", "hold"),
    ("decide", "change_plan"): ("plan", "send back"), ("change_plan", None): ("plan in force", "change"),
    ("decide", "approve_design"): ("design", "approve"),
    ("decide", "change_design"): ("design", "send back"),
    ("promise_approval", None): ("promise", "approve"),
    ("decide", "approve_promise"): ("promise", "approve"), ("decide", "keep_promise"): ("promise", "keep"),
}


# Why Factonio refuses, as the tests name it, and the words it uses for that today. Exactly one of these must fit a refusal, so
# that a call which failed for another reason, or was never understood, is not taken for the refusal a test asks for.
REASONS = {
    "not reviewed": r"No local verification cards found for",
    "review unfinished": r"verification incomplete: missing a done explicit pass for",
    "rejected": r"rejected or were inconclusive at this SHA|is done with verdict reject",
    "head moved": r"HEAD mismatch: expected [0-9a-f]{40}, live|HEAD drift: \S+ is at [0-9a-f]{40}, expected",
    "another head was reviewed": r"verdict was recorded for head [0-9a-f]{12,40} but the live PR head is",
    "forge checks failed": r"merge gate: Failed checks:", "forge checks running": r"merge gate: Pending checks:",
    "forge review asks for changes": r"Review decision is CHANGES_REQUESTED",
    "forge review missing": r"Review decision is REVIEW_REQUIRED", "forge thread open": r"Unresolved review threads",
    "not seen on the forge": r"readback failed: no pull requests found|does not match the verified publish",
    "paused": r"is paused \(decision", "owner only": r"[Oo]wner-only", "needs approval": r"needs human approval \(",
    "not registered": r"is not registered", "another worker's Card": r"worker is scoped to task",
    "plan unfinished": r"newest Define Card \S+ has not completed", "plan waits": r"waits for the owner's approval",
    "plan on hold": r"The owner holds this plan", "plan being revised": r"revises this plan as the owner requested",
    "design missing": r"needs a Design before Build and has none", "design waits": r"waits for the owner's Design decision",
    "design being revised": r"asked for a revision of Design Card",
    "assessment first": r"the assessment Card \S+ decides the outcome first",
    "limit waits": r"the owner records a Retry-limit decision", "finding not answered": r"corrections miss",
    "work open": r"workstream Done: live card", "change open": r"workstream Done: unit\(s\)",
    "own check failed": r"Required hook '\w+' failed", "own checks weakened": r"Gate loosening: required hook",
    "commands not approved": r"no owner approval is recorded", "commands changed": r"commands changed since the owner approved",
    "pass with a finding": r"1 check\(s\) failed.\s+- pass allows no blocking finding",
    "unknown verdict": r"1 check\(s\) failed.\s+- verdict must be",
    "terms moved": r"changed since it was shown|This question was withdrawn", "needs a note": r"why is required", "already answered": r"Already answered",
}


def reason(text: str) -> str:
    """The one entry of `REASONS` that ``text`` gives."""
    found = [name for name, words in REASONS.items() if re.search(words, text)]
    assert len(found) == 1, (found, text)
    return found[0]


def refusal(answer: dict[str, Any]) -> str:
    """Why Factonio refused (`REASONS`). A success fails here, and so does a call that failed in any other way."""
    assert not any(answer.get(done) for done in ("ok", "merged", "published", "queued", "unreadable")), answer
    assert answer.get("exit") != 0, answer
    return reason(str(answer.get("error") or " ".join(answer.get("public_errors") or answer.get("reasons") or ())))


@dataclass(frozen=True)
class Answer:
    """What came of a press: ``taken``, or else the one reason (`REASONS`) it was not."""

    taken: bool
    why: str = ""


@dataclass(frozen=True)
class Offer:
    """One answer Desktop offers the owner now."""

    w: "World"
    about: str
    choice: str
    action: dict[str, Any]

    def press(self, note: str = "") -> Answer:
        """The owner confirms it."""
        code, body = self.w.press(self.action, **({"note" if self.action["kind"] in ("decide", "change_plan") else "why": note} if note else {}))
        return Answer(True) if code < 300 else Answer(False, reason(json.dumps(body)))

    def with_other_terms(self) -> "Offer":
        """The same press, for terms that were not the ones shown."""
        pins = {k: "0" * len(v) if isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) else v for k, v in self.action["pins"].items()}
        assert pins != self.action["pins"], self.action
        return replace(self, action={**self.action, "pins": pins})


@contextlib.contextmanager
def nothing_is_asked() -> Iterator[None]:
    """The process is gone each time it is about to ask the owner something. Everything before that is recorded."""
    from factonio import ledger

    real = ledger.append

    def append(stream: str, write: Callable[[list[Any]], list[Any]]) -> Any:
        def cut(events: list[Any]) -> list[Any]:
            new = write(events)
            if any(e.type == "decision.asked" for e in new):
                raise ledger.LedgerUnavailable("The process is gone.")
            return new
        return real(stream, cut)

    with mock.patch.object(ledger, "append", append):
        yield


def _host(call: Callable[[Any, Any], Any]) -> Any:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return call(kanban_db, conn)


LANDING = "PROMISE_LANDING_DIES"  # Factonio runs Git without hooks, so a local landing is ended from inside (`World.landing_dies`)


def _dying_git(real: Callable[..., Any], when: str) -> Callable[..., Any]:
    def git(argv: Sequence[str], *args: Any, **kw: Any) -> Any:
        moves = argv[0] == "update-ref" and "-d" not in argv and "refs/heads/main" in argv
        if moves and when == "after":
            real(argv, *args, **kw)
        if moves and when:
            os.kill(os.getpid(), signal.SIGKILL)
        return real(argv, *args, **kw)
    return git


def _separate() -> None:
    """The other side of `World.separately`: the test package gave this process a home of its own, so it takes back the one
    it was sent, with the same stand-ins as `isolated_hermes_home`."""
    from tests._env import _adapter_gh

    sent = json.loads(sys.stdin.readline())
    os.environ.clear()
    os.environ.update({**sent, VICTIM: str(os.getpid())})
    from factonio.adapters.forges import local

    with mock.patch("factonio.config.config._ancestor_environs", return_value=[]), \
            mock.patch.object(local, "run_git", _dying_git(local.run_git, sent.get(LANDING, ""))), \
            mock.patch("factonio.adapters.forges.github.run_gh", _adapter_gh):
        code, out, err = _in_terminal(sys.argv[1:])
    print(out, end="")
    print(err, end="", file=sys.stderr)
    sys.exit(code)


class _Terminal(io.StringIO):
    """The owner's own terminal: what it shows is kept, and a confirmation it asks for is typed back."""

    def isatty(self) -> bool:
        return True


@contextlib.contextmanager
def _owners_terminal(**above: str) -> Iterator[None]:
    """Factonio tells the owner's terminal from an agent's by the environment of this process and of those above it. A test runs
    in an agent's terminal or a CI job, so only those are replaced: by a plain shell, with ``above`` in its environment."""
    from factonio.runtime import decision_host as dh

    shell = {"SHELL": "/bin/sh", **above}
    with mock.patch.object(dh, "ancestor_environs", return_value=[shell]), \
            mock.patch.object(dh, "_process_environs", return_value=[{}, shell]):
        yield


def _in_terminal(argv: Sequence[str], typed: Optional[str] = None, meanwhile: Callable[[], Any] = lambda: None,
                 **above: str) -> tuple[int, str, str]:
    """Run a command in an interactive terminal: its exit code, its output and what it showed."""
    from tests._repo_fixtures import _cli_entry

    entry, parser = _cli_entry()
    out, screen, code = io.StringIO(), _Terminal(), 0

    def types() -> str:
        meanwhile()
        return re.findall(r"Type (\S+) to confirm", screen.getvalue())[-1] if typed is None else typed
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(screen), mock.patch.object(sys, "stdin", _Terminal()), \
            mock.patch("builtins.input", side_effect=lambda *_: types()), _owners_terminal(**above):
        try:
            entry["handler_fn"](parser.parse_args([*argv, "--json"]))
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), screen.getvalue()


def actions(stream: str) -> list[Any]:
    """Every action of ``stream`` that was asked for and how it ended, without the Cards of each Build and review: that one starts is
    no answer to anything."""
    from factonio import ledger

    events = ledger.read(stream)
    cards = {e.id for e in events if e.type == "action.requested" and e.data["kind"] in ("build_card", "review_cards")}
    return [e for e in events if e.type.startswith("action.") and e.id not in cards and e.cause not in cards]


def finding(role: str, issue: str = "VALUE is wrong", location: str = "app.py:1") -> dict[str, Any]:
    return {"rule": "r1", "kind": "code" if role.endswith("code") else "scenario", "severity": "blocking",
            "location": location, "issue": issue, "input": "app.VALUE", "observed": "1", "expected": "2",
            "repro": "python3 -c 'import app; print(app.VALUE)'", "attribution": "introduced", "cause": "wrong constant",
            "fix": "set the constant", "regression": "assert app.VALUE == 2",
            "repro_detail": {"mode": "checkout", "inputs": "none", "observed": "1"}}


class World:
    def __init__(self, home: Path, name: str, forge: Optional[Forge]) -> None:
        self.home, self.name, self.forge = home, name, forge
        self.slug = name.replace("/", "-")
        self.repo = home / "work" / "app"
        self.cli = _cli()
        self._client: Any = None
        self._runs: dict[str, int] = {}  # the last run of each Card a worker had

    # --- the owner and the orchestrator ---

    def owner(self, *argv: str) -> dict[str, Any]:
        """The owner's command with ``--json``; its answer plus ``exit``."""
        code, out, err = self.cli(*argv, "--json")
        try:
            body = json.loads(out)
        except ValueError:
            body = {"ok": False, "error": (out + err).strip(), "unreadable": True}
        return {**(body if isinstance(body, dict) else {"rows": body}), "exit": code}

    def separately(self, *argv: str) -> subprocess.Popen[str]:
        """The owner's command, started in a process of its own on this same installation."""
        code = "from tests._promise_world import _separate; _separate()"
        started = subprocess.Popen([sys.executable, "-B", "-c", code, *argv], cwd=PLUGIN_ROOT, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert started.stdin is not None
        started.stdin.write(json.dumps(dict(os.environ)) + "\n")
        started.stdin.flush()
        return started

    def owner_dies(self, *argv: str) -> None:
        """The owner's command in a process of its own, which `Forge.dies` ends at the step it names."""
        started = self.separately(*argv)
        os.environ.pop(LANDING, None)
        out, err = started.communicate(timeout=90)
        assert started.returncode == -signal.SIGKILL, (started.returncode, out[-900:], err[-900:])

    def landing_dies(self, when: str) -> None:
        """The next command that moves the target branch is ended ``before`` or ``after`` it moved (`owner_dies`)."""
        if self.forge is not None:
            return self.forge.dies("merge", when)
        os.environ[LANDING] = when

    def owner_types(self, *argv: str, typed: Optional[str] = None, meanwhile: Callable[[], Any] = lambda: None) -> dict[str, Any]:
        """A command in the owner's own terminal. A confirmation it asks for is typed back exactly as shown, or ``typed``
        instead; ``meanwhile`` happens before that. ``screen`` in the answer is what the owner saw."""
        code, text, screen = _in_terminal(argv, typed, meanwhile)
        return {**(json.loads(text) if text.startswith("{") else {"ok": False, "error": text + screen}), "exit": code, "screen": screen}

    def agent_types(self, *argv: str) -> dict[str, Any]:
        """The same in an interactive terminal that an agent opened."""
        code, text, screen = _in_terminal(argv, HERMES_EXEC_ASK="1")
        return {**(json.loads(text) if text.startswith("{") else {"ok": False, "error": text + screen}), "exit": code, "screen": screen}

    def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        if self._client is None:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient

            from dashboard import plugin_api

            app = FastAPI()
            app.include_router(plugin_api.router, prefix=API)
            self._client = TestClient(app)
        res = self._client.request(method, API + path, **({} if body is None else {"json": body}))
        return res.status_code, res.json()

    def tool(self, name: str, **args: Any) -> dict[str, Any]:
        """The orchestrator's tool call, through Hermes's own dispatch and every Factonio hook."""
        from tools.calls import handle_function_call

        return dict(json.loads(handle_function_call(name, args, session_id=SESSION)))

    def tool_from(self, session: str, name: str, **args: Any) -> dict[str, Any]:
        """The same from another session."""
        from tools.calls import handle_function_call

        return dict(json.loads(handle_function_call(name, args, session_id=session)))

    def agent_tools(self) -> list[str]:
        """The names of every tool Factonio gives an agent."""
        from tests._repo_fixtures import _tools

        return sorted(_tools())

    def asks(self, workstream: str = "") -> list[dict[str, Any]]:
        """Every question or action Desktop offers the owner now, in the inbox or on the Workstream."""
        code, inbox = self.api("GET", "/v2/inbox")
        assert code == 200, inbox
        found = [a for item in inbox["items"] if workstream in ("", item["workstream"]) for a in item["actions"]]
        if workstream:
            code, shown = self.api("GET", f"/v2/workstreams/{workstream}")
            if code == 200:  # its page is made from its Cards; a question must reach the inbox without them
                found += [*shown["actions"], *(a for unit in shown["units"] for a in unit["actions"])]
        return [a for i, a in enumerate(found) if a not in found[:i]]

    def ask(self, kind: str, workstream: str = "", **pins: Any) -> dict[str, Any]:
        """The one offered action of ``kind`` with these ``pins``."""
        found = [a for a in self.asks(workstream) if a["kind"] == kind and pins.items() <= a["pins"].items()]
        assert len(found) == 1, [(a["kind"], a["pins"]) for a in self.asks(workstream)]
        return found[0]

    def press(self, action: dict[str, Any], **inputs: Any) -> tuple[int, Any]:
        """The owner confirms ``action`` in Desktop."""
        return self.api("POST", action["endpoint"], {**action["pins"], **inputs, "confirmed": True})

    def offers(self, workstream: str, about: str) -> dict[str, Offer]:
        """The answers offered now to the open question ``about`` a plan, a design, a worker's question, a rejection or the
        repair limit; empty when nothing is open."""
        found: dict[str, Offer] = {}
        for action in self.asks(workstream):
            kind, choice = action["kind"], action["pins"].get("choice") or action["pins"].get("option")
            topic, word = OFFERS.get((kind, choice), ("", ""))
            if kind == "answer_worker" or kind == "decide" and not topic:
                topic, word = "question", action["pins"].get("option_id") or choice
            if topic == about and action["enabled"] and action["pins"].get("op", "answer") == "answer":
                assert word not in found, action
                found[str(word)] = Offer(self, about, str(word), action)
        return found

    def waiting(self) -> list[tuple[str, str]]:
        """What waits for the owner, as (Workstream, what the question is about)."""
        code, inbox = self.api("GET", "/v2/inbox")
        assert code == 200, inbox
        about = {"reply_blocked": "question", "plan_decision": "plan", "approve_design": "design",
                 "retry_limit_decision": "limit", "review_rejection": "rejection"}
        def topic(item: dict[str, Any]) -> str:
            offered = {OFFERS[key][0] for a in item["actions"] if (key := (a["kind"], a["pins"].get("option"))) in OFFERS and a["kind"] == "decide"}
            return offered.pop() if len(offered) == 1 else about.get(item["kind"], item["kind"])
        return [(item["workstream"], topic(item)) for item in inbox["items"] if item["needs_you"]]

    def screens(self, workstream: str) -> str:
        """Everything the owner's screens and history show, as one text."""
        shown = [self.api("GET", path) for path in ("/v2/inbox", "/v2/workstreams", f"/v2/workstreams/{workstream}")]
        assert all(code == 200 for code, _ in shown), shown
        return json.dumps([*(body for _, body in shown), self._entries()])

    def _entries(self, workstream: str = "") -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        page: dict[str, Any] = {"has_more": True, "next_cursor": None}
        while page["has_more"]:
            asked = {"limit": "200", "workstream": workstream, "before": page["next_cursor"]}
            code, page = self.api("GET", f"/v2/trail?{urlencode({k: v for k, v in asked.items() if v})}")
            assert code == 200, page
            rows += page["items"]
        return rows

    def history(self, workstream: str) -> list[tuple[str, str]]:
        """Every recorded entry of a Workstream, as (``owner`` or ``other``, everything the entry says)."""
        rows = self._entries(workstream)
        assert rows and {row["workstream"] for row in rows} == {workstream}, "a started Workstream has a history of its own"
        return [("owner" if row["actor_kind"] == "human" else "other", json.dumps(row)) for row in rows]

    def note(self, workstream: str, text: str, *, corrects: str = "") -> str:
        """The orchestrator leaves a note, perhaps to correct an earlier one; its id."""
        made = self.tool("factonio_log_decision", decision="note_a", why=text, workstream=workstream,
                         **({"supersedes_id": corrects} if corrects else {}))
        assert made.get("ok"), made
        return str(made["decision"]["id"])

    @contextlib.contextmanager
    def messages(self, *, accepted: bool = True) -> Iterator[list[dict[str, Any]]]:
        """What Factonio asks the host to say in a session meanwhile; the host takes it only when ``accepted``."""
        from hermes_cli.plugins_context import PluginContext

        said: list[dict[str, Any]] = []

        def inject(_: Any, content: str, role: str = "user", **to: Any) -> bool:
            said.append({"content": content, "role": role, **to})
            return accepted
        with mock.patch.object(PluginContext, "inject_message", inject):
            yield said

    def tick(self) -> None:
        """One round of the host's dispatcher, as far as a plugin sees it."""
        from hermes_cli.plugins import invoke_hook

        before = set(threading.enumerate())
        invoke_hook("on_kanban_dispatch_tick", board=None, dry_run=False)
        for thread in set(threading.enumerate()) - before:  # what a tick starts may outlive it
            thread.join(30)
            assert not thread.is_alive(), thread.name

    @contextlib.contextmanager
    def later(self, *, hours: int) -> Iterator[None]:
        """The clock of this process is ``hours`` ahead."""
        from datetime import datetime, timezone

        from factonio.foundation.vocabulary import iso

        shift, now, now_ns, running = hours * 3600, time.time, time.time_ns, time.monotonic
        with mock.patch("time.time", lambda: now() + shift), mock.patch("time.time_ns", lambda: now_ns() + shift * 10**9), \
                mock.patch("time.monotonic", lambda: running() + shift), \
                mock.patch("factonio.ledger.store.now_iso", lambda: iso(datetime.fromtimestamp(now() + shift, timezone.utc))):
            yield

    def start(self, request: str = REQUEST, *, mode: str = "quick", title: str = "Set value", **args: Any) -> "Work":
        made = self.tool("factonio_start", repo=self.name, request=request, mode=mode, title=title, **args)
        assert made.get("ok"), made
        return Work(self, made["workstream"], made)

    # --- Cards, as the Hermes board shows them ---

    def cards(self, workstream: str, role: Optional[str] = None, status: Optional[str] = None) -> list[Any]:
        """In the order in which they were made; several can be made in one second."""
        found = _host(lambda kb, conn: kb.list_tasks(conn, tenant=workstream, include_archived=True))
        order = _host(lambda kb, conn: {row[0]: n for n, row in enumerate(conn.execute("SELECT id FROM tasks ORDER BY rowid"))})
        return [t for t in sorted(found, key=lambda t: order[t.id])
                if (role is None or t.title.startswith(f"[{role}]")) and (status is None or t.status == status)]

    def card(self, card_id: str) -> Any:
        return _host(lambda kb, conn: kb.get_task(conn, card_id))

    # --- workers ---

    def claim(self, card_id: str) -> int:
        """The Card's current run, started as the dispatcher does unless it already runs."""
        from hermes_cli.kanban_db_workspace import resolve_workspace, set_workspace_path

        def start(kb: Any, conn: Any) -> int:
            if kb.get_task(conn, card_id).status != "running":
                assert kb.claim_task(conn, card_id) is not None, f"{card_id} is {kb.get_task(conn, card_id).status}"
                set_workspace_path(conn, card_id, resolve_workspace(kb.get_task(conn, card_id)))
            return int(kb.get_task(conn, card_id).current_run_id)
        self._runs[card_id] = int(_host(start))
        return self._runs[card_id]

    @contextlib.contextmanager
    def as_worker(self, card_id: str) -> Iterator[Callable[..., dict[str, Any]]]:
        """Everything inside comes from the worker of ``card_id``, also after it handed off or stopped; its own way to call a tool."""
        from tools.calls import handle_function_call

        now = self.card(card_id)
        run = self._runs[card_id] if now is None or now.status in ("done", "blocked", "archived") else self.claim(card_id)
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id, "HERMES_KANBAN_RUN_ID": str(run),
                                          "HERMES_PROFILE": "factonio"}):
            yield lambda tool, **args: dict(json.loads(handle_function_call(tool, args, session_id=f"worker-{card_id}")))

    def work(self, card_id: str, tool: str = "kanban_complete", **args: Any) -> dict[str, Any]:
        """A tool call by the worker of ``card_id``, its hand-off unless ``tool`` names another."""
        with self.as_worker(card_id) as call:
            return call(tool, **({"summary": "done", **args} if tool == "kanban_complete" else args))

    def hears(self, card_id: str) -> list[str]:
        """The sessions the host wakes when this Card ends."""
        from hermes_cli.kanban_db_notify import list_notify_subs

        return sorted(str(s["chat_id"]) for s in _host(lambda kb, conn: list_notify_subs(conn, card_id)))

    def said(self, card_id: str) -> str:
        """The comments on a Card, which its next worker reads."""
        return str(_host(lambda kb, conn: [c.body for c in kb.list_comments(conn, card_id)]))

    def question(self, card_id: str, headline: str = "Which constant?") -> None:
        """The worker of ``card_id`` stops with a question that has two answers, ``a`` and ``b``."""
        options = [{"id": i, "label": f"Option {i}", "consequence": f"Takes option {i}."} for i in "ab"]
        asked = self.work(card_id, "factonio_request_intervention", kind="decision", headline=headline, why="Two exist.",
                          options=options, recommendation={"option_id": "a", "why": "It is named."})
        assert asked.get("ok"), asked
        stopped = self.work(card_id, "kanban_block", reason=headline, kind="needs_input")
        assert stopped.get("ok"), stopped

    # --- Git ---

    def git(self, *args: str) -> str:
        with _git_env():
            return _git(self.repo, *args).strip()

    def tip(self) -> str:
        """The commit the target branch has now, where changes land."""
        return self.git("rev-parse", "refs/heads/main") if self.forge is None else self.forge.branch("main")


class Work:
    """One Workstream and, unless named, its only Unit."""

    def __init__(self, w: World, workstream: str, started: dict[str, Any]) -> None:
        self.w, self.id, self.started = w, workstream, started
        self.branch, self.head = "", ""
        self.unit = ""  # the planned Unit its Builds are for, once one was asked for
        self.change: Optional[int] = None  # its pull request, once there is one
        self.verdicts: dict[str, str] = {}  # what each reviewer's Card last reported

    def cards(self, role: Optional[str] = None, status: Optional[str] = None) -> list[Any]:
        return self.w.cards(self.id, role, status)

    def ready(self, role: str) -> Any:
        """The one Card of ``role`` a worker could start now."""
        found = self.cards(role, "ready")
        assert len(found) == 1, [(c.title, c.status) for c in self.cards()]
        return found[0]

    def last(self, role: str) -> Any:
        """The newest Card of ``role``, whatever became of it."""
        return self.cards(role)[-1]

    def roles(self) -> list[str]:
        """What kind of work this Workstream has had so far, in order."""
        return [c.title.split("]")[0].lstrip("[") for c in self.cards()]

    def reviewers(self) -> list[str]:
        return [role for role in self.roles() if role.startswith("verify")]

    def assess(self, outcome: str = "different_approach", *, listed: bool = True, fix: str = "Set it to 2.") -> dict[str, Any]:
        """The assessor of a Unit at its repair limit hands off, with everything that is still wrong ``listed`` or not."""
        card = self.ready("assess")
        left = [{"finding_ids": [i], "location": "app.py:1", "violation": "VALUE is wrong", "fix": fix}
                for i in dict.fromkeys(re.findall(r"\bt_[0-9a-f]+#\d+", card.body))]
        return self.w.work(card.id, metadata={"outcome": outcome, "why": "It is computed.", "recommendation": "Compute it.",
                                              **({"inventory": left} if listed else {})})

    def amend(self, goal: str) -> str:
        """The Define worker of an amendment promises ``goal`` instead, is refused, and stops to ask the owner; its Card."""
        card = self.ready("define")
        self.w.claim(card.id)
        self.edit_plan("app.VALUE is 2.", goal)
        refused = self.hand_off(card.id)
        assert not refused.get("ok"), refused
        headline = f"May the promise become: {goal}"
        asked = self.w.work(card.id, "factonio_request_intervention", kind="blocker", headline=headline, why="It is computed.")
        assert asked.get("ok"), asked
        stopped = self.w.work(card.id, "kanban_block", reason=headline, kind="needs_input")
        assert stopped.get("ok"), stopped
        return str(card.id)

    def archive(self) -> None:
        """The owner archives the whole Workstream on the board."""
        for card in self.cards():
            assert _host(lambda kb, conn, i=card.id: kb.archive_task(conn, i)), card.id

    def hand_off(self, card_id: str) -> dict[str, Any]:
        """The Define worker of an amendment hands off what it wrote."""
        return self.w.work(card_id, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})

    def reads(self, role: str) -> str:
        """What the newest worker of ``role`` is given now: its instructions and every file they name, less the hidden
        scenarios (`given_hidden`)."""
        body = self.last(role).body
        hidden = self.folder() / "holdout"
        named = {Path(p.rstrip(".,;:")) for p in re.findall(r"(?<![\w.])/[^\s`'\")]+", body)}
        files = [p for p in sorted(named) if hidden not in (p, *p.parents) and p.is_file()]
        assert not (self.folder() / "spec.md").is_file() or any(self.folder() in p.parents for p in files), body
        return "\n".join([body, *(p.read_text(encoding="utf-8", errors="replace") for p in files)])

    def given_hidden(self, role: str) -> bool:
        """Whether the newest worker of ``role`` is told where the hidden scenarios are."""
        return str(self.folder() / "holdout") in self.last(role).body

    def folder(self) -> Path:
        """Where this Workstream's plan, hidden scenarios and report are written."""
        return self.w.home / "plugin-data" / "factonio" / "runs" / self.id

    def edit_plan(self, old: str, new: str) -> None:
        """Someone changes the plan in the folder: the file Define writes, and what was made from it when it is there."""
        for name in ("definition.json", "spec.md", "acceptance.md"):
            file = self.folder() / name
            if name == "definition.json" or file.is_file():
                text = file.read_text(encoding="utf-8")
                assert old in text or name != "definition.json", text
                file.write_text(text.replace(old, new), encoding="utf-8")

    def replan(self, value: int, goal: str) -> None:
        """Another plan is asked for in this Workstream, and Define finishes it."""
        title = self.cards("define")[0].title.partition("] ")[2]  # the same title is the same Workstream
        asked = self.w.tool("factonio_start", repo=self.w.name, request=goal, mode="feature", title=title)
        assert asked.get("ok") and asked["workstream"] == self.id, asked
        done = self.define(value, goal=goal)
        assert done.get("ok"), done

    def define(self, value: int = 2, *, goal: str = "app.VALUE is 2.", hidden: str = "Given VALUE is 1. Then it is 2.\n",
               units: tuple[str, ...] = ("value",), has_ui: bool = False, **report: Any) -> dict[str, Any]:
        """The Define worker writes the plan and the hidden scenario of each Unit and hands off; the hand-off's answer."""
        card = self.ready("define")
        folder = self.folder()
        with self.w.as_worker(card.id):
            time.sleep(1.01 - time.time() % 1)  # Hermes records a run's start in whole seconds; this is written after it
            (folder / "definition.json").write_text(json.dumps(plan(goal, value, units, has_ui=has_ui), indent=2), encoding="utf-8")
            for unit in units:
                scenario = folder / "holdout" / (f"{unit}.md" if len(units) == 1 else f"{unit}/first.md")
                scenario.parent.mkdir(parents=True, exist_ok=True)
                scenario.write_text(hidden, encoding="utf-8")
        return self.w.work(card.id, metadata={"phase": "define", "has_ui": has_ui, "holdout_count": len(units),
                                              **({"planned_units": len(units)} if len(units) > 1 else {}), **report})

    def spawn_build(self, title: str = "Set VALUE", body: str = "Set VALUE as the plan says.", **args: Any) -> dict[str, Any]:
        """The orchestrator asks for a Build of this Workstream."""
        self.unit = args.get("unit", self.unit)
        return self.w.tool("factonio_spawn_build", repo=self.w.name, workstream=self.id, title=title, body=body, **args)

    def build(self, value: int = 2, *, files: Optional[dict[str, str]] = None, opens_pr: bool = False, same_as: str = "",
              onto: str = "main", **report: Any) -> dict[str, Any]:
        """The Build worker commits in its own worktree, or takes the commit ``same_as``, ``opens_pr`` where the owner lets it or
        adds the commit to the one there is, and hands off; the hand-off's answer. ``onto``: the branch a stacked Build starts from."""
        card, files = self.ready("build"), files or {"app.py": f"VALUE = {value}\n"}
        self.w.claim(card.id)
        tree = Path(self.w.card(card.id).workspace_path)
        if same_as:
            _git(tree, "reset", "-q", "--hard", same_as)
        if self.change is not None:
            _git(tree, "fetch", "-q", "origin", self.branch)
            _git(tree, "reset", "-q", "--hard", "FETCH_HEAD")
        self.head = same_as or _commit(tree, files, f"feat: value {value}")
        if self.change is not None:
            _git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{self.branch}")
        else:
            self.branch = _git(tree, "branch", "--show-current").strip()
        if opens_pr and self.change is None:
            _git(tree, "push", "-q", "origin", self.branch)
            made = subprocess.run(["gh", "pr", "create", "--head", self.branch, "--base", onto, "--title", "feat: value",
                                   "--body", "Sets VALUE."], capture_output=True, text=True, check=True).stdout
            self.change = int(made.strip().rsplit("/", 1)[1])
        # Exactly what `skills/build` asks for: a published Build names its pull request and no branch.
        target = {"publish_policy": "ask", "branch": self.branch, "base_branch": onto, "pr_title": f"feat: value {value}",
                  "pr_body": "Sets VALUE."} if self.change is None else {
                      "pr_number": self.change, "published_pr": f"https://github.com/{self.w.name}/pull/{self.change}"}
        return self.w.work(card.id, metadata={"phase": "build", "repo": self.w.name, "head_sha": self.head,
                                              "changed_files": sorted(files), "checks_run": [], **target, **report})

    def advance(self, value: int) -> str:
        """The built branch gains one more commit after its hand-off; its id."""
        with _git_env():
            return commit_on(str(self.w.repo / ".git"), self.branch, "app.py", f"VALUE = {value}\n")

    def repair(self, value: int = 2, *, answers: Optional[int] = None) -> dict[str, Any]:
        """The next Build of the rejected branch: asked for, then built with a correction for each finding it was given, or for
        the first ``answers`` of them; the hand-off's answer, or the refusal to start it."""
        onto = {"seed_branch": self.branch, "base_branch": "main"} if self.change is None else {"change_id": self.change}
        made = self.spawn_build("Set VALUE again", "Fix what the review found.", **onto, **({"unit": self.unit} if self.unit else {}))
        if not made.get("ok"):
            return made
        return self.build(value, corrections=self.corrections(made["task_id"])[:answers])

    def corrections(self, card_id: str) -> list[dict[str, Any]]:
        """What the worker of this Build hands off for each finding it was given."""
        given = re.search(r"^- Mandatory findings:(.*)$", self.w.card(card_id).body, re.MULTILINE)
        ids = re.findall(r"\b[a-z]_[0-9a-f]+#\d+", given[1]) if given else []
        assert ids, "a repair is given what the review found"
        proof = "python3 -c 'import app; assert app.VALUE == 2'"
        return [{"finding_ids": [i], "scope": "app.py", "proof": proof} for i in ids]

    def design(self) -> str:
        """A finished Design of this Workstream; its Card."""
        card, folder = self.start_design()
        done = self.hand_over_design(card, folder)
        assert done.get("ok"), done
        return card

    def start_design(self) -> tuple[str, Path]:
        """A Design that is drawn and not handed over yet; its Card and its files."""
        made = self.w.tool("factonio_spawn_design", repo=self.w.name, workstream=self.id, title="Screen", brief="Show VALUE.")
        assert made.get("ok"), made
        self.w.claim(made["task_id"])
        folder = Path(made["design_dir"])
        (folder / "DESIGN.md").write_text("# Screen\n", encoding="utf-8")
        (folder / "mockups").mkdir()
        (folder / "mockups" / "desktop.png").write_bytes(b"\x89PNG" + b"\0" * 3_000_000)  # as large as real ones
        return str(made["task_id"]), folder

    def hand_over_design(self, card: str, folder: Path) -> dict[str, Any]:
        return self.w.work(card, metadata={
            "phase": "design", "provider_used": "hermes", "design_dir": str(folder), "artifact_url": None,
            "preview_files": [], "screenshots": [], "approval_policy": "ask",
            "self_audit": {"states_checked": ["default"], "states_not_checked": []}})

    def verify(self, **args: Any) -> dict[str, Any]:
        """Ask for a review of the current head."""
        target = {"branch": self.branch, "base_branch": "main"} if self.change is None else {"change_id": self.change}
        return self.w.tool("factonio_spawn_verify", **{"repo": self.w.name, "workstream": self.id, "head_sha": self.head,
                                                       **({"unit": self.unit} if self.unit else {}), **target, **args})

    def report(self, role: str, verdict: str = "pass", findings: Any = (), *, earlier_fixed: Optional[bool] = None,
               **extra: Any) -> dict[str, Any]:
        """The reviewer of ``role`` hands off its result. What earlier rounds found is ``earlier_fixed``: on a pass, unless
        said otherwise."""
        [card] = [c for c in self.cards(role) if c.status in ("ready", "running")]
        return self.w.work(card.id, metadata=self.result(card, role, verdict, findings, earlier_fixed=earlier_fixed, **extra))

    def result(self, card: Any, role: str, verdict: str = "pass", findings: Any = (), *, earlier_fixed: Optional[bool] = None,
               **extra: Any) -> dict[str, Any]:
        """What the reviewer of ``role`` on ``card`` would hand off."""
        earlier = re.search(r"\n## Prior Findings\n.*?(?=\n## |\Z)", card.body, re.DOTALL)
        ids = sorted(set(re.findall(r"\bt_[0-9a-f]+#\d+", earlier[0]))) if earlier else []
        status = "fixed" if (verdict == "pass" if earlier_fixed is None else earlier_fixed) else "open"
        self.verdicts[card.id] = verdict
        return {
            "phase": role.replace(":", "-"), "verdict": verdict, "findings": list(findings), "head_sha": self.head,
            "prior_findings": [{"id": i, "status": status, "evidence": "ran it"} for i in ids],
            **({} if self.change is None else {"pr_number": self.change}),
            "repo": self.w.name, "branch": self.branch, "coverage": {"checked": ["all of it"], "unchecked": []}, **extra}

    def review(self, code: str = "pass", behavior: str = "pass", *, issue: str = "VALUE is wrong", **args: Any) -> dict[str, Any]:
        """A whole round on the current head: requested, then reported by both reviewers. A rejection finds ``issue``, a new
        problem when an earlier round found another."""
        made = self.verify(**args)
        assert made.get("ok"), made
        for role, verdict in zip(REVIEWERS, (code, behavior), strict=True):
            new = {**finding(role, issue), "rule": issue, **({"kind": "code"} if verdict == "reject" else {})}  # only that rejects
            done = self.report(role, verdict, [] if verdict == "pass" else [new],
                               earlier_fixed=issue != "VALUE is wrong" or None)
            assert done.get("ok"), done
        return made

    def accept(self) -> dict[str, Any]:
        """The owner accepts the rejected review of the current head in their own terminal. Somebody else may type the same
        command although Desktop does not let them press it."""
        [pins] = [a["pins"] for a in self.w.asks(self.id) if a["pins"].get("option") == "accept_review"]
        return self.w.owner_types("decide", pins["question"], "--option", pins["option"], "--note", "Known and harmless.")

    def publishing(self, head: Optional[str] = None, *flags: str) -> tuple[str, ...]:
        """The owner's command to publish the branch at ``head``."""
        return ("publish-change", self.w.name, self.branch, "--expected-head-sha", head or self.head, "--title", "feat: value",
                "--workstream", self.id, *flags)

    def publish(self, head: Optional[str] = None, *flags: str) -> dict[str, Any]:
        """The owner publishes the branch at ``head``."""
        made = self.w.owner_types(*self.publishing(head, *flags))
        self.change = made.get("change_id") if made.get("published") else self.change
        return made

    def landing(self, head: Optional[str] = None, *flags: str) -> tuple[str, ...]:
        """The command that lands the pull request, or without one the local branch, at ``head``."""
        return ("land-change", self.w.name, str(self.change or self.branch), "--expected-head-sha", head or self.head,
                "--workstream", self.id, *flags)

    def land(self, head: Optional[str] = None, *flags: str) -> dict[str, Any]:
        """The owner lands it in their own terminal."""
        return self.w.owner_types(*self.landing(head, *flags))

    def agent(self, verb: str, **args: Any) -> dict[str, Any]:
        """The orchestrator tries to ``publish`` or ``land`` this change by itself."""
        target = {"branch": self.branch, "title": "feat: value"} if verb == "publish" else {"change_id": self.change}
        return self.w.tool(f"factonio_{verb}_change", **{"repo": self.w.name, "expected_head_sha": self.head,
                                                         "workstream": self.id, **target, **args})

    def verdict_shown(self, role: str) -> str:
        """The original result of ``role`` in the newest round Desktop shows."""
        return str(self.shown()["units"][0]["rounds"][0]["verdicts"][role.replace(":", "-")])

    def shown(self) -> dict[str, Any]:
        """What Desktop shows of this Workstream."""
        code, body = self.w.api("GET", f"/v2/workstreams/{self.id}")
        assert code == 200, body
        return dict(body)


def _repository(home: Path, name: str, hosted: bool) -> Optional[Forge]:
    repo, origin = home / "work" / "app", home / "origin.git"
    repo.parent.mkdir(parents=True)
    with _git_env():
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        _commit(repo, {"README.md": "hello\n", "app.py": "VALUE = 1\n"}, "init")
        if not hosted:
            return None
        url = f"https://github.com/{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        _git(repo, "config", f"url.{origin}.insteadOf", url)
        _git(repo, "remote", "add", "origin", url)
        _git(repo, "push", "-q", "-u", "origin", "main")
    return Forge(home, name, origin)


@contextlib.contextmanager
def world(*, hosted: bool = False, **settings: str) -> Iterator[World]:
    """A fresh install with one registered Repository: local Git, or ``hosted`` on GitHub. ``settings`` are owner settings,
    such as ``merge_policy="auto"``; both policies are ``ask`` without them."""
    from factonio import register
    from hermes_cli import plugins
    from hermes_cli.kanban_db_connect import connect_closing

    name = "acme/app" if hosted else "local/app"
    with isolated_hermes_home(fresh=True) as home, mock.patch.object(plugins, "get_plugin_manager",
                                                                     side_effect=lambda: manager):
        manager = plugins.PluginManager()  # inside the home: Hermes scopes a plugin's tools to it
        manager._discovered = True
        with connect_closing():
            pass
        register(plugins.PluginContext(plugins.PluginManifest(name="factonio"), manager))
        forge = _repository(home, name, hosted)
        env = {} if forge is None else {STATE: str(forge.path), "PATH": f"{forge.bin}{os.pathsep}{os.environ['PATH']}"}
        with _git_env(), mock.patch.dict(os.environ, env):  # the owner's own Git identity
            w = World(home, name, forge)
            flags = [x for k, v in settings.items() for x in (f"--{k.replace('_', '-')}", v)]
            added = w.owner_types("add", name, "--path", str(w.repo), "--no-clone" if hosted else "--local", *flags)
            assert added["exit"] == 0, added
            if forge is not None:
                from factonio import ledger

                forge.set(ledger=str(ledger.ledger_path()))
            yield w
            if forge is not None:
                left = forge.load()
                assert not left["unexpected"], left["unexpected"]
                assert not left["held"], ("the forge was asked while the ledger could not be written", left["held"])
