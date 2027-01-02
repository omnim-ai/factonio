"""The owner's two offline decisions. Show exactly what a second read must still find."""

from __future__ import annotations

import json
import re
import shlex
import signal
import sqlite3
import sys
import threading
from contextlib import ExitStack, contextmanager
from typing import Any, Iterator

from .. import ledger
from ..config import config
from ..config.config import specialists
from ..config.config.settings import private_digest
from ..foundation import store_kanban as board
from ..foundation.private_text import for_record
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..harness import approval
from ..ledger import closures, cutoff, landings, store
from ..ledger.events import check_stream, recorded
from ..verification.plan_review import PlanRefused
from ..repos.plan_policy import plan_policy


def _repository(slug: str, repo: dict[str, Any]) -> dict[str, Any]:
    policy = specialists.stored_policy(repo)
    reviewers = [specialists.validate_reviewer(item, i) for i, item in enumerate(policy)]
    return dict(slug=slug, repo=repo["repo"], **plan_policy(slug),
                merge_policy=config.resolve_merge_policy(repo=repo), publish_policy=config.resolve_publish_policy(repo=repo),
                overlap_rebase_policy=config.resolve_overlap_rebase_policy(repo=repo),
                max_retries=config.resolve_repo_max_retries(repo), gate_verify_on_ci=config.resolve_gate_verify_on_ci(repo=repo),
                reviewers=[{"id": r["id"], "role": r["role"]} for r in reviewers], policy_digest=specialists.policy_digest(policy),
                **{k: repo[k] for k in ("merge_method", "ci_contract", "default_branch", "rigor") if k in repo})


_OLD_RECORDS = "Old records can miss open work. To be sure, cancel, go back to the old version and run `hermes factonio status`."
_UNKNOWN = "The old Trail could not be read well enough to tell what is waiting."
_REASONS = {
    "plan": "A plan needs approval.", "design": "A design needs approval.",
    "revision": "A revision was requested.", "pause": "This Workstream is paused.",
    "worker_question": "A worker needs an answer.", "question": "A decision is waiting.",
    "blocked_card": "A worker reported a blocker.",
    "review_rejected": "A rejected review needs a choice.", "retry_limit": "The repair limit needs a choice.",
    "merge_only": "The repair limit for a merge needs a choice.", "promise_change": "A change to the plan needs approval.",
    "build": "A finished Build has no recorded review.", "checking": "A review has no confirmed result.",
    "commands": "Project commands need approval.", "journey_loosened": "A weaker project check needs approval.",
    "land": "A reviewed change has no recorded landing.", "published": "A published change has no recorded landing.",
    "publish": "A change is waiting for publication.", "publication": "Publication is unconfirmed. Check the forge before retrying.",
    "checks": "Project checks did not pass.", "blocked": "The last landing check was blocked.",
    "fork": "It landed only on an integration fork, which this version cannot deliver from.",
    "between_units": "The record does not show that every planned Unit landed.",
    "maybe_more": "A change landed. It is not recorded whether that was all.",
    "unfinished": "This Workstream is not recorded as finished.",
}  # in the order in which the owner reads them
Row = dict[str, Any]


def _target(data: Row) -> int | str:
    for key in ("change_id", "pr_number", "branch", "branch_name"):
        value = data.get(key)
        if type(value) is int and value > 0 or isinstance(value, str) and value:
            return value
    return ""


def _wait(name: str, reason: str, target: int | str = "") -> Row:
    return dict(workstream=name, pr=target if type(target) is int else None, reason=reason)


def _ledger_waits(histories: dict[str, list[ledger.Event]]) -> list[Row]:
    waits: list[Row] = []
    ends = [*landings.landing_rows(histories.values(), complete=True),
            *(r for r in closures.closure_rows(histories.values()) if r["evidence"].get("change_closed") is True)]
    closed = {(r.get("workstream"), _target(r["evidence"])): r["seq"] for r in reversed(ends)}
    for name, rows in sorted(histories.items(), key=lambda pair: pair[1][-1].seq, reverse=True):
        completed = {r["seq"] for r in closures.closure_rows([rows]) if _ended(r["decision"], r["result"], r["evidence"])}
        start = max((i + 1 for i, e in enumerate(rows) if e.seq in completed or (
            e.type in ("observation.recorded", "decision.made") and e.actor != "worker" and e.data.get("kind") == "done")), default=0)
        rows = rows[start:]
        if not rows:
            continue
        questions = _open_questions(name, rows)
        try:
            changes = _ledger_changes(name, rows)
        except (KeyError, TypeError, ValueError):
            questions.append(_wait(name, "unfinished"))
            changes = {}
        for (stream, key), (seq, reason) in changes.items():
            if not key or closed.get((stream, key), 0) < seq:
                questions.append(_wait(stream, reason, key))
        if not questions and name != "factory" and not name.startswith("repo:") and rows[-1].seq > max(
                (seq for (stream, key), seq in closed.items() if stream == name and key), default=0):
            questions.append(_wait(name, "unfinished"))
        waits.extend(questions)
    return waits


def _open_questions(name: str, rows: list[ledger.Event]) -> list[Row]:
    answered = {e.cause for e in rows if e.type in ("decision.made", "decision.withdrawn")}
    questions = []
    paused = False
    for e in rows:
        data = e.data
        kind = data.get("kind")
        if e.type == "decision.asked" and e.id not in answered:
            terms = data.get("facts") or data.get("landing") or data.get("target") or data
            questions.append(_wait(name, kind if isinstance(kind, str) and kind in _REASONS else "question",
                                   _target(terms) if isinstance(terms, dict) else ""))
        elif e.type in ("decision.made", "observation.recorded") and kind in ("pause", "resume"):
            paused = kind == "pause"
    if paused:
        questions.append(_wait(name, "pause"))
    return questions


def _round_reason(data: Row, results: list[Row]) -> str:
    if any(r.get("verdict") == "reject" for r in results):
        return "review_rejected"
    if results and all(r.get("verdict") == "pass" for r in results) and sorted(r["lane"] for r in results) == sorted(data["lanes"]):
        return "land"
    return "checking"


def _ledger_changes(name: str, rows: list[ledger.Event]) -> dict[tuple[str, int | str], tuple[int, str]]:
    changes: dict[tuple[str, int | str], tuple[int, str]] = {}
    reports = {}
    checks: dict[str, list[Row]] = {}
    for e in rows:
        if e.type == "check.reported" and e.cause and e.actor == "worker":
            checks.setdefault(e.cause, []).append(e.data)
    for e in rows:
        data = e.data
        if e.type == "attempt.reported":
            reports[data["head"]] = _target(data)
            changes[name, _target(data)] = (e.seq, "build")
        elif e.type == "round.opened":
            changes[name, reports.get(data["head"]) or _target(data)] = (e.seq, _round_reason(data, checks.get(e.id, [])))
    for request, end in reversed(ledger.attempts(rows, "publish")):
        target = (end.data.get("result") if end else None) or request.data
        stream = request.data.get("workstream") or name
        if not end or end.data["outcome"] == "unknown":
            changes[stream, _target(request.data)] = (request.seq, "publication")
        elif end.data["outcome"] == "done" and isinstance(target, dict):
            if isinstance(branch := target.get("branch"), str):
                changes.pop((stream, branch), None)
            changes[stream, _target(target)] = (end.seq, "published")
    return changes


def _run(state: store.Cutoff, card: str) -> Row:
    if card:
        for conn in state.boards.values():
            try:
                row = conn.execute("SELECT metadata FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 1", (card,)).fetchone()
                if row and row[0] and isinstance(data := json.loads(row[0]), dict):
                    return data
            except (ValueError, TypeError, RecursionError, sqlite3.Error):
                continue
    return {}


def _review_result(state: store.Cutoff, data: Row) -> str:
    # The Trail names the reviewing Cards; the old versions kept verdicts only on their runs.
    verdicts = [_run(state, card).get("verdict") for key in ("verify_code_task_id", "verify_behavior_task_id", "blackbox_card_id",
                "verify_diff_task_id", "verify_blackbox_task_id") if isinstance(card := data.get(key), str) and card]
    if any(v in ("reject", "fail", "block", "changes_requested") for v in verdicts):
        return "review_rejected"
    return "land" if verdicts and all(v == "pass" for v in verdicts) else "checking"


Pending = dict[tuple[str, int | str], str]
_RELEASE = "*"  # the combined change of an integration fork, which covers every Unit that landed there
Change = tuple[str, int | str]


def _builds(kind: str, data: Row) -> bool:
    return kind in ("spawn_build", "spawn_implement") or kind == "start_workstream" and data.get("skill") == "factonio:build"


def _changes(slug: str, *facts: Row) -> set[Change]:
    """Every PR and branch that these facts name."""
    named = {_target({"change_id": data.get(k)}) for data in facts for k in ("change_id", "pr_number", "branch", "branch_name", "head_branch")}
    links = [re.search(r"[#/](\d+)$", str(data.get(k) or "")) for data in facts for k in ("published_pr", "pr_url")]
    return {(slug, key) for key in {*named, *(int(m[1]) for m in links if m)} if key}


class _TrailWork:
    """What an old Trail leaves open. A name stays until the record shows its end: it was put away or marked done, or nothing
    waits, no Build is open and all its planned Units landed. A landing settles its change and Unit. The last one also settles
    the questions about building and reviewing, which the old versions often left without an answer."""

    def __init__(self, state: store.Cutoff, ask: set[str]) -> None:
        self.state, self.ask = state, ask
        cards = [c for conn in state.boards.values() for c in store.cards(conn)]
        self.on_board = {name for _, _, status, name in cards if name and status != "archived"}
        self.put_away = {card for _, card, status, _ in cards if status == "archived"}  # the old versions counted no such Build
        self.pending: dict[str, Pending] = {}
        self.known: set[str] = set()
        self.settled: set[Change] = set()
        self.owners: dict[Change, set[str]] = {}
        self.units: dict[str, dict[Change, str]] = {}  # the Unit of each change; "" for a Build without a name
        self.builds: dict[str, dict[str, tuple[str, set[Change]]]] = {}  # Builds that no landing covers, with Unit and changes
        self.landed: dict[str, set[str | None]] = {}  # the Units that landed; None where the record does not say which
        self.planned: dict[str, int] = {}
        self.fresh: set[str] = set()  # other work that started after the last landing

    def add(self, name: str, slug: str, kind: str, result: str, card: str, data: Row) -> None:
        change = slug, _target(data)
        starts = kind.startswith(("spawn_", "start_"))
        ended = name in self.known and name not in self.pending
        self.known.add(name)
        items = self.pending.pop(name, {})
        if _ended(kind, result, data):
            self.builds[name] = {}
            return
        if starts or change not in self.settled:  # a check can run again after the merge
            _trail_change(self.state, items, kind, result, card, data)
        _framing(items, kind, result, card, data, slug in self.ask)
        _choice(items, kind, card, data)
        self._link(name, slug, kind, result, card, data)
        self._plan(name, kind, card, data)
        if starts and not _builds(kind, data):
            self.fresh.add(name)
        if items or starts or not ended:
            self.pending[name] = items
        if ("change", change[1]) in items:
            self.owners.setdefault(change, set()).add(name)

    def _link(self, name: str, slug: str, kind: str, result: str, card: str, data: Row) -> None:
        """Remember the Build, and which Unit its changes belong to."""
        units, run = self.units.setdefault(name, {}), _run(self.state, card) if _builds(kind, data) else {}
        changes = _changes(slug, data, run)
        unit = _RELEASE if data.get("target") == "upstream" else str(data.get("unit") or run.get("unit") or "") or None
        if _builds(kind, data):
            for change in changes:
                self.owners.setdefault(change, set()).add(name)
            if card not in self.put_away:
                self.builds.setdefault(name, {})[card] = unit or "", changes
        elif not (kind == "spawn_verify" and result == "spawned" or kind in ("publish_change", "publish_pr")):
            return
        unit = unit or next((units[c] for c in changes if c in units), "" if _builds(kind, data) else None)
        if unit is not None:
            units.update(dict.fromkeys(changes, unit))

    def _plan(self, name: str, kind: str, card: str, data: Row) -> None:
        """How many Units are planned: one for work without Define, else what the newest Define Card said."""
        if kind == "start_workstream" and data.get("skill") == "factonio:build":
            self.planned[name] = 1
        elif kind in ("start_workstream", "spawn_revision", "spawn_amendment"):
            self.planned.pop(name, None)
            if kind == "start_workstream":
                self.landed.pop(name, None)
            units = _run(self.state, card).get("planned_units")
            if type(units) is int and units > 0:
                self.planned[name] = units

    def deliver(self, name: str, slug: str, merged: bool, key: int | str) -> None:
        change = slug, key
        for stream in self.owners.pop(change, set()) or {name}:
            items, units = self.pending.get(stream, {}), self.units.get(stream, {})
            for group in ("change", "limit"):
                items.pop((group, key), None)
            ended = {units.get(change)} if merged else set()  # None: the record does not say which Unit it was
            for fork in [k for k, why in items.items() if why == "fork" and _RELEASE in ended]:
                ended.add(units.get((slug, fork[1])))
                del items[fork]
            self.builds[stream] = {card: (unit, changes) for card, (unit, changes) in self.builds.get(stream, {}).items()
                                   if change not in changes and not (unit and unit in ended)}
            if merged:
                self.landed.setdefault(stream, set()).update(ended)
                self.fresh.discard(stream)
                if stream in self.pending and self._complete(stream):
                    self.pending[stream] = {k: v for k, v in items.items() if type(k[1]) is int or k[0] in ("change", "design", "plan", "pause")
                                            or v == "promise_change"}
        self.settled.add(change)

    def _complete(self, name: str) -> bool:
        units = self.landed.get(name, set()) - {None, _RELEASE}
        return len(units) >= self.planned.get(name, sys.maxsize) and not self.builds.get(name)

    def waits(self) -> list[Row]:
        for name in self.landed.keys() - self.planned.keys() - self.fresh - self.on_board:  # the old versions showed it no longer
            if name in self.pending and not self.builds.get(name):
                self.pending[name] = {k: v for k, v in self.pending[name].items() if type(k[1]) is int}
        rows = [_wait(name, reason, target) for name, items in reversed(self.pending.items())
                for (_, target), reason in (items or {("", ""): self._rest(name)}).items() if reason]
        return [*rows, *(_wait(name, "unfinished") for name in sorted(self.on_board - self.known))]

    def _rest(self, name: str) -> str:
        """Why a name with nothing in particular waiting is still open, or nothing when the record shows that it ended."""
        if name not in self.landed or name in self.fresh or self.builds.get(name):
            return "unfinished"
        if name not in self.planned:  # the old versions listed it as long as it had a Card
            return "maybe_more" if name in self.on_board else ""
        return "" if self._complete(name) else "between_units"


def _delivery(kind: str, result: str, data: Row) -> bool | None:
    """Whether this row says that a change landed (true) or was closed without landing (false)."""
    if kind in ("land_change", "merge_pr") and result == "merged":
        return True if data.get("target") != "integration" else None
    if kind in ("close_change", "close_pr") and (
            result == "closed" or data.get("change_closed") is True or data.get("pr_closed") is True):
        return False
    return None


def _trail_waits(state: store.Cutoff, rows: list[tuple[Any, ...]], ask: set[str]) -> list[Row]:
    work = _TrailWork(state, ask)
    for _, name, slug, kind, result, card, raw in rows:
        data = json.loads(raw)
        if data.get("target") == "integration":  # a fork counts its PRs by itself
            data = {**data, "change_id": f"fork {_target(data)}"}
        merged, key = _delivery(kind, result, data), _target(data)
        others = work.owners.get((slug, key), set()) if merged is not None and key else set()
        if name:
            try:
                check_stream(name)
            except ValueError:
                name = "unreadable"
            if not others or name in others:  # to land the change of another Workstream is no work of one's own
                work.add(name, slug, kind, result, card, data)
        if merged is not None and key:
            # Old merge receipts sometimes have no Workstream, or name the one that did the merge.
            work.deliver(name, slug, merged, key)
    return work.waits()


def _ended(kind: str, result: str, data: Row) -> bool:
    if kind == "close_change" and data.get("archive_workstream") is True:
        gate = data.get("gate")
        return isinstance(gate, dict) and gate.get("check") == "closed"
    return (kind, result) in (("archive_workstream", "archived"), ("close_workstream", "done")) or (
        kind == "workstream_completed" and result in ("done", "completed", "merged", "pass"))


def _trail_change(state: store.Cutoff, items: Pending, kind: str, result: str, card: str, data: Row) -> None:
    key = _target(data)
    if _builds(kind, data):
        run = _run(state, card)
        target = _target(run) or key
        if target or run.get("head_sha"):
            items["change", target or card] = "build" if run.get("head_sha") or _target(run) else "unfinished"
    elif kind == "spawn_verify" and result == "spawned":
        items.pop(("review", ""), None)
        items["change", key] = _review_result(state, data)
    elif kind in ("publish_change", "publish_pr") and result == "published":
        if isinstance(branch := data.get("branch"), str):
            items.pop(("change", branch), None)
        items["change", key] = "published"
    elif kind == "land_change" and data.get("target") == "integration":
        items["change", key] = "fork"
    else:
        _check_result(items, kind, result, key)


def _check_result(items: Pending, kind: str, result: str, key: int | str) -> None:
    if kind in ("specialist_result", "verify_panel_consensus") and result in ("reject", "fail", "changes_requested"):
        items["change" if key else "review", key] = "review_rejected"
    elif kind in ("countersign_rejection", "dismiss_rejection"):
        items.pop(("review", ""), None)
        if items.get(("change", key)) == "review_rejected":
            items["change", key] = "unfinished"
    elif kind in ("mechanical_verify", "deterministic_verify") and result == "fail":
        items["change" if key else "review", key] = "checks"
    elif kind in ("change_gate", "pr_gate") and result in ("blocked", "ready"):
        slot = ("change" if key else "review", key)
        if result == "ready":
            items[slot] = "land"
        elif items.get(slot) != "review_rejected":
            items[slot] = "blocked"


def _framing(items: Pending, kind: str, result: str, card: str, data: Row, ask: bool) -> None:
    if kind in ("start_workstream", "spawn_revision", "spawn_amendment") and ask and (
            kind != "start_workstream" or data.get("skill") == "factonio:define" and not data.get("read_only")):
        items["plan", ""] = "plan"
    elif kind == "plan_decision":
        choice = data.get("choice", result)
        if choice in ("approve", "approved", "approve_plan"):
            items.pop(("plan", ""), None)
        else:
            items["plan", ""] = "plan" if choice in ("hold", "hold_plan") else "revision"
    elif kind == "spawn_design" and data.get("approval") != "auto":
        items["design", card] = "design"
    elif kind in ("approve_design", "design_approved", "request_design_revision", "design_revision_requested", "skip_design"):
        for k in list(items):
            if k[0] == "design" and (not card or k[1] == card):
                del items[k]
        if kind in ("request_design_revision", "design_revision_requested"):
            items["design", card] = "revision"


def _choice(items: Pending, kind: str, card: str, data: Row) -> None:
    key = _target(data)
    if kind in ("spawn_assessment", "merge_only_request"):
        items["limit", key] = "retry_limit" if kind == "spawn_assessment" else "merge_only"
    elif kind in ("retry_limit_decision", "merge_only_choice"):
        items.pop(("limit", key), None)
    elif kind == "intervention_request":
        items["worker", card] = ("promise_change" if data.get("kind") == "promise_change" else
                                 "blocked_card" if data.get("kind") == "blocker" else "worker_question")
    elif kind == "worker_answer":
        items.pop(("worker", card), None)
    elif kind == "pause_workstream":
        items["pause", ""] = "pause"
    elif kind == "resume_workstream":
        items.pop(("pause", ""), None)


def _reclaim(card: str, prefix: str = "") -> str:
    return f"If its worker has stopped, run `{prefix}hermes kanban reclaim {shlex.quote(card)}`."


def _active(state: store.Cutoff) -> list[Row]:
    names = {board.board_id(slug): slug for slug in board.board_slugs()}
    return [dict(workstream=stream, card=card, title=for_record(title), status=status,
                 board="" if key == state.primary else names[key])
            for key, conn in state.boards.items() for title, card, status, stream in store.cards(conn)
            if status not in INACTIVE_CARD_STATUSES]


def _card(row: Row, back: bool) -> str:
    stream, card = row["workstream"], row["card"]
    prefix = f"HERMES_KANBAN_BOARD={shlex.quote(row['board'])} " if row["board"] else ""
    line = (f"{stream}: " if stream else "") + f"{row['title']} (Card {card}) is {row['status']}."
    if row["status"] == "running":
        return line + " " + _reclaim(card, prefix)
    if stream and not back:
        line += f" To put it away, run `{prefix}hermes factonio archive {shlex.quote(stream)}`."
    return line


def _facts(action: str, state: store.Cutoff) -> Row:
    histories, first = state.histories, state.first
    events = [e for rows in histories.values() for e in rows]
    active = _active(state)
    if action == "switch-back":
        assert first
        if landings.landing_rows(histories.values(), complete=True):
            raise ledger.LedgerUnavailable("A change has landed. Keep this ledger and fix forward.")
        if any(end is None or end.data["outcome"] == "unknown" for rows in histories.values()
               for _, end in ledger.attempts(rows, "land")):
            raise ledger.LedgerUnavailable("A change may have landed. Confirm its outcome first.")
        return dict(kind="switch_back", era=first.id, last=max(events, key=lambda e: e.seq).id, count=len(events),
                    cards=active, waiting=_ledger_waits(histories))
    busy = [_card(row, False) for row in active]
    busy.extend(f"{e.stream}: Action {e.id} has no confirmed result." for rows in histories.values() for e in ledger.outstanding(rows))
    if busy:
        raise ledger.LedgerUnavailable("This version cannot finish old work. Stop workers and the dispatcher.\n" + "\n".join(busy) +
                                      "\nTo finish instead, reinstall the previous version, run `hermes factonio status` and finish there. "
                                      "Update again and run `hermes factonio ledger switch`.")
    registry = config.list_repos()
    repositories = [_repository(slug, entry) for slug, entry in sorted(registry.items())]
    status, decisions = cutoff.trail_rows(state.trail)
    waiting = _trail_waits(state, decisions, {r["slug"] for r in repositories if r["plan_approval"] == "ask"})
    waiting += _ledger_waits(histories)
    return dict(kind="new_era", repositories=repositories, commands={}, boards=cutoff.cards_mark(state.boards),
                registry=private_digest(registry), previous=store.regular_file(state.previous), trail=status,
                source=private_digest([cutoff.trail_stamp(state.trail), sorted(e.id for e in events)]), waiting=waiting)


@contextmanager
def _acquiring() -> Iterator[None]:
    """Only the offline CLI, only during acquisition. Never interrupt a write or the owner's prompt."""
    if threading.current_thread() is not threading.main_thread() or signal.getitimer(signal.ITIMER_REAL)[0]:
        raise ledger.LedgerUnavailable("Run this command on its own in the owner's terminal.")

    def timeout(*_: Any) -> None:
        raise ledger.LedgerUnavailable("Another process still holds a lock. Stop other workers and the dispatcher, then try again.")

    def notice(*_: Any) -> None:
        print("Waiting for another process to release its lock.", file=sys.stderr, flush=True)
        signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, 7)

    old = signal.signal(signal.SIGALRM, notice)
    try:
        signal.setitimer(signal.ITIMER_REAL, 3)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@contextmanager
def _locked(action: str) -> Iterator[tuple[store.Cutoff, Row]]:
    ledger.check_location(approval.require_outside_git)
    try:
        with ExitStack() as stack:
            paths = {board.resolve_kanban_db_path(slug).resolve() for slug in (None, *board.board_slugs())}
            with _acquiring():
                for path in sorted(paths):
                    stack.enter_context(config.kanban_spawn_lock(path))
                stack.enter_context(config.repos_store_lock())
            state = stack.enter_context(cutoff.locked(action))
            if not all((file := board.board_file(conn)) and board.holds_spawn_lock(file) for conn in state.boards.values()):
                raise ledger.LedgerUnavailable("A board appeared during the switch. Try again.")
            facts = _facts(action, state)
            yield state, recorded(dict(facts, inputs=private_digest(facts)), "owner")
    except PermissionError:
        raise
    except (ValueError, KeyError, TypeError, OSError, PlanRefused) as exc:
        raise ledger.LedgerUnavailable("Cannot verify the switch inputs. Check the registry, board and backups.") from exc


def preview(action: str) -> Row:
    with _locked(action) as (_, facts):
        if action == "switch":
            facts["destination"] = ledger.new_id()
        return facts


@contextmanager
def checked(action: str, shown: Row) -> Iterator[store.Cutoff]:
    with _locked(action) as (state, facts):
        if action == "switch":
            facts["destination"] = shown["destination"]
        if shown != facts:
            raise ledger.LedgerUnavailable("The facts changed. Review the switch again.")
        yield state


def _waiting(rows: list[Row]) -> list[str]:
    groups: dict[str, list[str]] = {}
    for row in rows:
        label = row["workstream"] + (f" PR #{row['pr']}" if row["pr"] else "")
        group = groups.setdefault(row["reason"], [])
        if label not in group:
            group.append(label)
    lines = [f"This work will not carry over ({len({r['workstream'] for r in rows})} Workstreams):"] if rows else []
    for reason, names in sorted(groups.items(), key=lambda g: list(_REASONS).index(g[0])):
        if len(rows) > 12:
            lines.append(f"{_REASONS[reason]} ({len(names)})")
            lines.extend("  " + name for name in names)
        else:
            lines.extend(f"{name}: {_REASONS[reason]}" for name in names)
    return lines


def _settings(repo: Row) -> str:
    facts = [f"{k.replace('_', ' ')} {v}" for k, v in sorted(repo.items()) if k not in ("repo", "slug", "policy_digest", "reviewers")]
    reviewers = ", ".join(f"{r['id']} ({r['role']})" for r in repo["reviewers"])
    return f"  {repo['repo']}: {', '.join(facts)}, reviewers: {reviewers or 'none'}"


def describe(data: Row) -> str:
    if data["kind"] == "switch_back":
        lines = [f"Restore the writable Trail and keep this version's record ({data['count']} events) separately? This stops this version. "
                 "Stop workers first. Cards and Git are not rewound. Cancel to stay on the ledger.",
                 *(_card(row, True) for row in data["cards"]), *_waiting(data["waiting"])]
    else:
        archive = cutoff.archive_path(data["destination"])
        lines = ["History starts empty. Factonio cannot read work from before the switch.",
                 f"The old history stays at {archive}." if data["trail"] != "missing" else f"Board backups go to {archive.parent / 'backup'}.",
                 "You must approve every project's commands again.", "Stop workers and the dispatcher first. Cancel to keep the old history in use."]
        if data["trail"] != "read":
            lines.append({"missing": "The Trail is missing. Nothing can be returned.", "empty": "The Trail is empty.",
                          "damaged": "The old history is damaged. Its files are kept as they are."}[data["trail"]] + " " + _UNKNOWN)
        lines.extend([*_waiting(data["waiting"]), _OLD_RECORDS])
        if data["repositories"]:
            lines.append("These projects and their settings stay:")
        lines.extend(map(_settings, data["repositories"]))
    return re.sub(r"\b[0-9a-f]{40,64}\b", lambda m: m[0][:12], "\n".join(lines))


def archive_before_switch(workstream: str, actor: str) -> Row | None:
    """Only the owner's offline command can put old Cards away. No Git cleanup or decision recording."""
    try:
        store.require_ready()
        return None
    except store.NotReady:
        if actor != "owner":
            raise ledger.LedgerUnavailable("Run archive in the owner's own terminal before switching.") from None
    path = board.resolve_kanban_db_path()
    with ExitStack() as stack:
        with _acquiring():
            stack.enter_context(config.kanban_spawn_lock(path))
        live, first = stack.enter_context(store.switch_files())
        cutoff.previous_ledger(live, first)
        with board.open_board(whole_board=True) as conn:
            rows = [r for r in store.cards(conn) if workstream and r["workstream"] == workstream]
            if not rows:
                raise ledger.LedgerUnavailable("No old Cards for this Workstream on this board. Check its board and name.")
            for row in rows:
                if row["status"] == "running":
                    raise ledger.LedgerUnavailable(f"Card {row['id']} is running. " + _reclaim(row["id"]))
            count = 0
            archive = board.archive_task_lookup()()
            for row in rows:
                if row["status"] != "archived":
                    if not archive(conn, row["id"]):
                        raise ledger.LedgerUnavailable("Hermes did not confirm the archive. Check the Cards and retry.")
                    count += 1
        return dict(ok=True, workstream=workstream, archived_count=count, already_archived=not count)
