"""The owner's two offline decisions. Show exactly what a second read must still find."""

from __future__ import annotations

import json
import re
import shlex
from contextlib import ExitStack, contextmanager
from typing import Any, Iterator

from .. import ledger
from ..config import config
from ..config.config import specialists
from ..config.config.settings import private_digest
from ..foundation import store_kanban as board
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, scrub_public
from ..harness import approval
from ..ledger import cutoff, landings, store
from ..ledger.events import check_stream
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


_PLAN = "A plan needs approval."
_REJECT = "A rejected review needs a choice."
_LIMIT = "The repair limit needs a choice."
_WORKER = "A worker needs an answer."
_REVIEW = "A reviewed change has no recorded landing."
_PUBLISH = "A published change has no recorded landing."
_UNKNOWN = "The old Trail could not be read well enough to tell what is waiting."
_QUESTIONS = {"plan": _PLAN, "review_rejected": _REJECT, "retry_limit": _LIMIT, "merge_only": _LIMIT,
              "worker_question": _WORKER, "land": _REVIEW, "publish": "A change is waiting for publication.",
              "design": "A design needs approval."}


def _number(data: dict[str, Any]) -> str:
    number = data.get("change_id") or data.get("pr_number")
    return f" PR #{number}" if type(number) is int and number > 0 else ""


def _ledger_waits(histories: dict[str, list[ledger.Event]]) -> list[str]:
    waits = []
    landed = {(r["workstream"], r["evidence"].get("change_id")) for r in landings.landing_rows(histories.values(), complete=True)}
    for name, rows in histories.items():
        answered = {e.cause for e in rows if e.type in ("decision.made", "decision.withdrawn")}
        reports = {e.data.get("head"): e.data for e in rows if e.type == "attempt.reported"}
        for e in rows:
            if e.type == "decision.asked" and e.id not in answered:
                target = e.data.get("facts") or e.data.get("landing") or e.data.get("target") or e.data
                waits.append(f"{name}{_number(target)}: {_QUESTIONS.get(e.data['kind'], 'A decision is waiting.')}")
            if e.type == "round.opened":
                report = reports.get(e.data["head"], e.data)
                if (name, report.get("change_id") or report.get("branch")) not in landed:
                    waits.append(f"{name}{_number(report)}: {_REVIEW}")
        for request, end in ledger.attempts(rows, "publish"):
            target = (end.data.get("result") if end else None) or request.data
            stream = request.data.get("workstream") or name
            if not end or end.data["outcome"] == "unknown":
                waits.append(f"{stream}{_number(target)}: Publication is unconfirmed. Check the forge before retrying.")
            elif end.data["outcome"] == "done" and (stream, target.get("change_id")) not in landed:
                waits.append(f"{stream}{_number(target)}: {_PUBLISH}")
    return waits


def _review_result(state: store.Cutoff, data: dict[str, Any]) -> str:
    # The Trail names the reviewing Cards; the old versions kept verdicts only on their runs.
    verdicts = []
    for key in ("verify_code_task_id", "verify_behavior_task_id", "blackbox_card_id"):
        if card := data.get(key):
            verdict = None
            for conn in state.boards.values():
                row = conn.execute("SELECT metadata FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 1", (card,)).fetchone()
                if row and row[0]:
                    verdict = json.loads(row[0]).get("verdict")
                    break
            verdicts.append(verdict)
    if any(v in ("reject", "fail", "block", "changes_requested") for v in verdicts):
        return _REJECT
    return _REVIEW if verdicts and all(v == "pass" for v in verdicts) else _UNKNOWN


def _trail_choice(pending: dict[tuple[str, str, str], str], name: str, kind: str, result: str, card: str, pr: str) -> None:
    if kind in ("spawn_assessment", "merge_only_request"):
        pending[name, "limit", pr] = _LIMIT
    elif kind in ("retry_limit_decision", "merge_only_choice"):
        pending.pop((name, "limit", pr), None)
    elif kind == "intervention_request":
        pending[name, "worker", card] = _WORKER
    elif kind == "worker_answer":
        pending.pop((name, "worker", card), None)
    elif kind in ("archive_workstream", "workstream_completed") and result in ("archived", "done", "completed"):
        for key in list(pending):
            if key[0] == name:
                del pending[key]


def _trail_waits(state: store.Cutoff, rows: list[tuple[Any, ...]], ask: set[str]) -> list[str]:
    pending: dict[tuple[str, str, str], str] = {}
    unknown = []
    for _, name, slug, kind, result, card, raw in rows:
        if not name:
            continue
        try:
            check_stream(name)
            data = json.loads(raw or "{}")
            pr = _number(data)
            target = pr or str(data.get("branch") or data.get("change_id") or "")
            change = (name, "change", target)
            plan = (name, "plan", "")
            if kind in ("start_workstream", "spawn_revision") and slug in ask and (
                    kind == "spawn_revision" or data.get("skill") == "factonio:define" and not data.get("read_only")):
                pending[plan] = _PLAN
            elif kind == "plan_decision" and (result in ("approve", "approved") or data.get("choice") == "approve"):
                pending.pop(plan, None)
            elif kind == "spawn_verify" and result == "spawned":
                pending[change] = _review_result(state, data)
            elif kind == "publish_change" and result == "published":
                pending.pop((name, "change", str(data.get("branch"))), None)
                pending[change] = _PUBLISH
            elif kind in ("land_change", "close_change") and result in ("merged", "closed"):
                pending.pop(change, None)
            else:
                _trail_choice(pending, name, kind, result, card, pr)
        except (ValueError, TypeError, RecursionError, AttributeError):
            unknown.append(_UNKNOWN)
    return unknown + [f"{name}{target if target.startswith(' PR #') else ''}: {what}" for (name, _, target), what in pending.items()]


def _active(state: store.Cutoff, *, back: bool) -> list[str]:
    busy = []
    names = {board.board_id(slug): slug for slug in board.board_slugs()}
    for key, conn in state.boards.items():
        for title, card, status, stream in store.cards(conn):
            if status in INACTIVE_CARD_STATUSES:
                continue
            line = f"{scrub_public(title)} (Card {card}) is {status}."
            if stream:
                line = f"{stream}: {line}"
                if not back and status != "running":
                    prefix = "" if key == state.primary else f"HERMES_KANBAN_BOARD={shlex.quote(names[key])} "
                    line += f" To put it away, run `{prefix}hermes factonio archive {shlex.quote(stream)}`."
            busy.append(line)
    return busy


def _facts(action: str, state: store.Cutoff) -> dict[str, Any]:
    histories, first = state.histories, state.first
    events = [e for rows in histories.values() for e in rows]
    busy = _active(state, back=action == "switch-back")
    if action == "switch-back":
        assert first
        if landings.landing_rows(histories.values(), complete=True):
            raise ledger.LedgerUnavailable("A change has landed. Keep this ledger and fix forward.")
        if any(end is None or end.data["outcome"] == "unknown" for rows in histories.values()
               for _, end in ledger.attempts(rows, "land")):
            raise ledger.LedgerUnavailable("A change may have landed. Confirm its outcome first.")
        return {"kind": "switch_back", "era": first.id, "last": max(events, key=lambda e: e.seq).id, "count": len(events),
                "waiting": sorted(busy + _ledger_waits(histories))}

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
                source=private_digest([repr(decisions), sorted(e.id for e in events)]), waiting=sorted(set(waiting)))


@contextmanager
def _locked(action: str) -> Iterator[tuple[store.Cutoff, dict[str, Any]]]:
    ledger.check_location(approval.require_outside_git)
    try:
        with ExitStack() as stack:
            paths = {board.resolve_kanban_db_path(slug).resolve() for slug in (None, *board.board_slugs())}
            for path in sorted(paths):
                stack.enter_context(config.kanban_spawn_lock(path))
            stack.enter_context(config.repos_store_lock())
            state = stack.enter_context(cutoff.locked(action))
            if not all((file := board.board_file(conn)) and board.holds_spawn_lock(file) for conn in state.boards.values()):
                raise ledger.LedgerUnavailable("A board appeared during the switch. Try again.")
            facts = _facts(action, state)
            proposed = dict(facts, option=action, note="", digest="")
            if json.loads(ledger.events.encode("decision.made", "owner", proposed, None)) != proposed:
                raise ledger.LedgerUnavailable("The terms cannot be shown safely. Check the repository settings and approvals.")
            yield state, facts
    except PermissionError:
        raise
    except (ValueError, KeyError, TypeError, OSError, PlanRefused) as exc:
        raise ledger.LedgerUnavailable("Cannot verify the switch inputs. Check the registry, board and backups.") from exc


def preview(action: str) -> dict[str, Any]:
    with _locked(action) as (_, facts):
        if action == "switch":
            facts["destination"] = ledger.new_id()
        return facts


@contextmanager
def checked(action: str, shown: dict[str, Any]) -> Iterator[store.Cutoff]:
    with _locked(action) as (state, facts):
        if action == "switch":
            facts["destination"] = shown["destination"]
        if shown != facts:
            raise ledger.LedgerUnavailable("The facts changed. Review the switch again.")
        yield state


def describe(data: dict[str, Any]) -> str:
    if data["kind"] == "switch_back":
        return (f"Restore the writable Trail and keep the {data['count']} events separately? This stops this version. "
                "Stop workers first. Cards and Git are not rewound. Cancel to stay on the ledger.\n" + "\n".join(data["waiting"]))
    archive = cutoff.archive_path(data["destination"])
    lines = ["History starts empty. Factonio cannot read work from before the switch.",
             f"The old history stays at {archive}." if data["trail"] != "missing" else f"Board backups go to {archive.parent / 'backup'}.",
             "You must approve every project's commands again.", "Stop workers and the dispatcher first. Cancel to keep the old history in use."]
    if data["trail"] != "read":
        lines.append({"missing": "The Trail is missing. Nothing can be returned.", "empty": "The Trail is empty.",
                      "damaged": "The old history is damaged. Its file is kept as it is."}.get(data["trail"], "") + " " + _UNKNOWN)
    if data["waiting"]:
        lines.extend(["This work will not carry over:", *data["waiting"]])
    lines.append("Repositories and policies:")
    for repo in data["repositories"]:
        lines.append(json.dumps({k: v for k, v in repo.items() if k != "policy_digest"}, sort_keys=True))
    return re.sub(r"\b[0-9a-f]{40,64}\b", lambda m: m[0][:12], "\n".join(lines))


def archive_before_switch(workstream: str, actor: str) -> dict[str, Any] | None:
    """Only the owner's offline command can put old Cards away. No Git cleanup or decision recording."""
    try:
        store.require_ready()
        return None
    except store.NotReady:
        if actor != "owner":
            raise ledger.LedgerUnavailable("Run archive in the owner's own terminal before switching.") from None
    path = board.resolve_kanban_db_path()
    with config.kanban_spawn_lock(path), store.switch_files() as (live, first):
        cutoff.previous_ledger(live, first)
        with board.open_board(whole_board=True) as conn:
            rows = [r for r in store.cards(conn) if workstream and r["workstream"] == workstream]
            if not rows:
                raise ledger.LedgerUnavailable("No old Cards for this Workstream on this board. Check its board and name.")
            if any(r["status"] == "running" for r in rows):
                raise ledger.LedgerUnavailable("A Card is running. Stop the worker before archiving it.")
            count = 0
            archive = board.archive_task_lookup()()
            for row in rows:
                if row["status"] != "archived":
                    if not archive(conn, row["id"]):
                        raise ledger.LedgerUnavailable("Hermes did not confirm the archive. Check the Cards and retry.")
                    count += 1
        return dict(ok=True, workstream=workstream, archived_count=count, already_archived=not count)
