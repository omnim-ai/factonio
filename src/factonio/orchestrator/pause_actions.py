"""Owner actions: pause one Workstream and resume it from its current state (`hermes factonio pause` / `resume`).

Both run only when the owner asks; nothing finishes, retries or repairs either in the background. Pause reads its
evidence, links every queued Card under one hold Card on its board, then records its row on the existing Trail, which
closes the Card creation gate: a Card the dispatcher starts before its link is reported running, and any failure
before the row commits gets the hold undone. Resume recomputes everything from the live board and the Decision Trail
every time it runs and never reads a stored plan. It records its ``resume_workstream`` row first (owner decision
d_a94f36af5537), then archives every unfinished Verify Card created before it, starts one fresh full round per due
Unit (from recorded Build heads, completed rounds and land records) as children of the hold Card, and only when
nothing is left unblocks the Cards the pause stopped and completes the hold last. While the hold is open the
Workstream reads paused, so a resume that cannot finish leaves it paused and the owner's next resume finishes it.
Resume approves nothing and refuses (``state_unknown``) while any fact it needs cannot be read. A ``state_unknown``
refusal before anything changed is raised (`StateUnknown`): the CLI entry point renders it for every command.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, in_worker_context, kanban_spawn_lock
from ..foundation.store_kanban import (
    CardOnOtherBoard,
    CardStateUnknown,
    board_file,
    load_runs_by_task,
    open_board,
    open_board_ro,
    owner_action,
    resolve_kanban_db_path,
)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    PAUSE_WORKSTREAM_DECISION,
    RESUME_WORKSTREAM_DECISION,
    WORKSTREAM_PAUSE_DECISIONS,
    StateUnknown,
    scrub_loosening_hints,
)
from ..projections.workstreams import needs_you_total
from ..trail import log_decision_once, new_decision_id, query_decisions_by_name
from ..trail.decisions import workstream_repos_on_conn
from ..trail.pause import latest_on, read_known, require_writable
from ..trail.store import iso, store_errors
from ..verification.panel import card_targets, classify_phase, parse_json_dict, parse_unit_slug
from ..verification.pause import (
    FORGE_DECISIONS,
    forge_operations,
    needs_live_head,
    newest_builds,
    resume_plan,
    round_card_ids,
)
from .common import facade
from .pause import (
    block_reason,
    board_lock,
    ensure_hold,
    hold_cards,
    held_ids,
    undo_first_hold,
    is_verify_card,
    on_pause_board,
    board_errors,
    read_state,
    release_holds,
    row_board,
    running_cards,
    started_cards,
    unfinished_verify_cards,
    unheld_cards,
    work_cards,
    workstream_tasks,
)

WHY_MAX_CHARS = 4000
OWNER_ONLY = ("`hermes factonio {action}` is owner-only: run it outside the factonio worker profile and outside any "
              "Kanban worker run (HERMES_KANBAN_TASK).")


def _epoch_iso(value: Any) -> Optional[str]:
    from datetime import datetime, timezone

    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return iso(datetime.fromtimestamp(value, timezone.utc))


def _pending_decisions(workstream: str, *, strict: bool = False) -> Optional[int]:
    """The Workstream's needs-you count from the served read model. When it cannot be read: `StateUnknown` if
    ``strict`` (pause evidence), else ``None`` (resume refuses an unknown count in `resume_plan`)."""
    try:
        return needs_you_total(workstream)
    except Exception as exc:
        if not strict:
            return None
        raise CardStateUnknown(f"the pending decisions cannot be read ({exc})", workstream) from None


def _forge_rows(workstream: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Forge writes recorded since the earliest still-running Card started (what the pause cannot recall)."""
    started = [t["started_at"] for t in work_cards(tasks) if t["status"] == "running" and t.get("started_at")]
    since = _epoch_iso(min(started)) if started else None
    if since is None:
        return []
    rows = [r for name in FORGE_DECISIONS for r in query_decisions_by_name(name, workstream=workstream, since=since)]
    return forge_operations(rows, since)


def _refused(workstream: Any, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "workstream": workstream if isinstance(workstream, str) else None, "error": error, **extra}


def _clean_why(why: Any) -> Optional[str]:
    if why is None:
        return None
    if not isinstance(why, str) or "\x00" in why or len(why) > WHY_MAX_CHARS:
        raise ValueError(f"why must be a string of at most {WHY_MAX_CHARS} characters without NUL")
    return why.strip() or None


def _preflight(workstream: Any, why: Any, action: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    if in_worker_context():
        return _refused(workstream, OWNER_ONLY.format(action=action)), None
    try:
        validate_workstream_slug(workstream)
        return None, _clean_why(why)
    except ValueError as exc:
        return _refused(workstream, str(exc)), None


def _why(default: str, why: Optional[str]) -> str:
    return scrub_loosening_hints(f"{default}: {why}" if why else default, default)[:WHY_MAX_CHARS]


def repo_slug(workstream: str) -> str:
    """The Workstream's repository from its start entry (``""`` when none); `TrailUnavailable` when unreadable."""
    return read_known(workstream, lambda conn: workstream_repos_on_conn(conn, [workstream]).get(workstream, ""))


def record_pause_once(decision: str, *, workstream: str, actor: str, why: str, evidence: Mapping[str, Any],
                      result: str, repo: str, row_id: Optional[str] = None) -> tuple[dict[str, Any], bool]:
    """Append one ``decision`` row unless the Workstream's newest pause / resume row already is one, checked inside
    the append's own ``BEGIN IMMEDIATE`` transaction: ``(row, written)``; an existing row is returned unchanged. A
    written row gets ``row_id`` when given. The row goes only to an existing `trail.db` (only Workstream start creates
    it); a missing one, or any other Trail store error, is `TrailUnavailable` (``state_unknown``)."""
    if decision not in WORKSTREAM_PAUSE_DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(WORKSTREAM_PAUSE_DECISIONS)}")

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        latest = latest_on(conn, [workstream]).get(workstream)
        return str(latest["id"]) if latest is not None and latest["decision"] == decision else None

    row, status = log_decision_once(
        decision, existing=existing, workstream=workstream, repo_slug=repo, phase="gate",
        actor=actor, why=why, evidence=dict(evidence), result=result, row_id=row_id)
    return row, status == "written"


# --- pause -----------------------------------------------------------------------------------------------------------

def pause_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Pause one Workstream at its next transition (owner-only, idempotent): hold every queued Card under one hold
    Card, then record ``pause_workstream``. Running Cards finish; Factonio creates no Card for it. On a paused
    Workstream it records nothing and holds every queued Card not yet held. Returns ``{ok, workstream, paused,
    already_paused, decision_id, running, held, pending_decisions, forge_operations}``, ``running`` and ``held`` read
    from the board after the hold; raises `StateUnknown` when the board or the Decision Trail cannot be read or
    written, with the hold undone (or named, when undoing it failed too). A Workstream that lives on another board is
    refused (``blocked_by: other_board``), naming both boards."""
    refusal, clean_why = _preflight(workstream, why, "pause")
    if refusal is not None:
        return refusal
    with board_errors(workstream), board_lock(board), open_board(board) as conn:
        require_writable(workstream)  # every branch, before any read: a Trail that takes no write is unknown
        return _locked_pause(conn, workstream, clean_why, actor)


def _pause_evidence(workstream: str, board: Optional[str], tasks: list[dict[str, Any]]
                    ) -> tuple[dict[str, Any], str]:
    """``(what the pause reports, the Workstream's repository)`` from the Decision Trail, read before the hold so its
    failure changes nothing: any piece that cannot be read is `StateUnknown`."""
    with store_errors(workstream):
        forge = _forge_rows(workstream, tasks)
        repo = repo_slug(workstream)
    return {"workstream": workstream, "board": board, "pending_decisions": _pending_decisions(workstream, strict=True),
            "forge_operations": forge}, repo


def _held_now(conn: sqlite3.Connection, workstream: str, refused: Mapping[str, str]) -> dict[str, Any]:
    """The board after the hold: a Card the dispatcher started before its link is ``running``, every linked one
    ``held``. A Card that is neither (``refused``: the link errors `hold_cards` met), or a board failure, is
    ``state_unknown``."""
    with board_errors(workstream):
        tasks = workstream_tasks(conn, workstream)
        held = held_ids(conn, tasks)
        report = {"running": running_cards(tasks), "held": held}
    gaps = unheld_cards(held, tasks)
    if gaps:
        why = "; ".join(f"{card}: {refused.get(card, 'not linked under the hold Card')}" for card in gaps)
        raise CardStateUnknown(f"after the hold, Card {', '.join(gaps)} of the workstream is neither running, finished "
                               f"nor held ({why}); run `hermes factonio pause {workstream}` again", workstream)
    return report


def _paused_elsewhere(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """A pause another board holds: this board holds nothing for it."""
    tasks = workstream_tasks(conn, workstream)
    evidence, _repo = _pause_evidence(workstream, row_board(row), tasks)
    return {"ok": True, "paused": True, "already_paused": True, "decision_id": row["id"], **evidence,
            "running": running_cards(tasks), "held": []}


def _locked_pause(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str) -> dict[str, Any]:
    """`pause_workstream` under the board lock on the existing board ``conn``, which the pause entry records: its
    hold lives there only. While another board holds the pause, this one holds nothing; a Workstream that lives on
    another board is refused. Every Trail read comes before the hold, and the hold comes before the row, so a
    dispatcher tick never starts a Card that was queued when the row committed."""
    state = read_state(conn, workstream)
    row = state["decision"]
    tasks = workstream_tasks(conn, workstream)
    board = board_file(conn)
    if board is None:
        raise CardStateUnknown("the board file cannot be told", workstream)
    if state["paused"] and not on_pause_board(conn, row):
        return _paused_elsewhere(conn, workstream, row)
    if not state["paused"] and state["board"] not in (None, board):
        other = CardOnOtherBoard(workstream, str(state["board"]), board, "pausing it")
        return _refused(workstream, str(other), blocked_by=other.blocked_by, paused=False, board=board,
                        workstream_board=state["board"])
    if not state["paused"] and not work_cards(tasks):
        return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
    evidence, repo = _pause_evidence(workstream, board, tasks)  # every Trail read before the hold changes anything
    if not state["paused"]:
        return _first_pause(conn, workstream, why, actor, new_decision_id(), evidence, repo)
    try:
        with board_errors(workstream), owner_action(workstream, str(row["id"])):
            refused = hold_cards(conn, workstream, str(row["id"]))
    except StateUnknown:  # a store failed: the recorded pause keeps its hold
        raise
    except Exception as exc:  # Hermes refused or crashed; the row stands, so the creation gate is closed
        return _refused(workstream, f"The pause {row['id']} is recorded, so Factonio creates no Card, but holding "
                        f"the queued Cards failed ({exc}); run `hermes factonio pause {workstream}` again.",
                        paused=True, decision_id=row["id"])
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": True, "decision_id": row["id"],
            **evidence, **_held_now(conn, workstream, refused)}  # a gap refuses and keeps this hold


def _first_pause(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str, decision_id: str,
                 evidence: Mapping[str, Any], repo: str) -> dict[str, Any]:
    """Hold, re-read the board and append the first pause's row, named ``decision_id``, to the existing Trail (never
    created). Every failure after the hold Card exists and before the row commits takes `undo_first_hold`."""
    hold: Optional[str] = None
    stage = "holding the queued Cards on the board kanban.db"
    try:
        with board_errors(workstream), owner_action(workstream, decision_id):
            hold = ensure_hold(conn, workstream, decision_id)
            refused = hold_cards(conn, workstream, decision_id)
        stage = "reading the board kanban.db after the hold"
        report = {**evidence, **_held_now(conn, workstream, refused)}
        stage = "recording the pause in the Decision Trail trail.db"
        row, written = record_pause_once(
            PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor, repo=repo,
            why=_why(f"Paused workstream {workstream}", why), evidence=report, result="paused", row_id=decision_id)
    except Exception as exc:
        undo_first_hold(conn, workstream, decision_id, hold, exc if isinstance(exc, StateUnknown)
                         else CardStateUnknown(f"{stage} failed ({exc})", workstream))
        raise  # unreachable: the undo always raises the cause
    if not written:  # a pause was recorded meanwhile: this board holds nothing for it
        undo_first_hold(conn, workstream, decision_id, hold, None)
        return _paused_elsewhere(conn, workstream, row)
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": False, "decision_id": row["id"],
            **report}


# --- resume facts ----------------------------------------------------------------------------------------------------


def _evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = row.get("evidence")
    return raw if isinstance(raw, Mapping) else {}


def _canonical_repo(value: Any, workstream_repo: str) -> Optional[str]:
    """One spelling per registered Repository (its ``repo``), so a slug and an ``owner/name`` target compare equal."""
    spec = str(value or workstream_repo or "")
    entry = facade().get_repo(spec) if spec else None
    return str(entry.get("repo") or entry.get("slug")) if entry is not None else (spec or None)


def live_head(target: Mapping[str, Any], workstream_repo: str) -> Optional[str]:
    """The head ``target``'s branch or Change points at right now, else ``None``: only the fallback for a Build that
    recorded no head."""
    from ..repos.forge import entry_checkout, inspect_forge_change
    from ..repos.git_ops import verify_commit

    entry = facade().get_repo(str(target.get("repo") or workstream_repo))
    try:
        if target.get("branch") and entry is not None:
            checkout = entry_checkout(entry)
            return verify_commit(checkout, f"refs/heads/{target['branch']}") if checkout else None
        if target.get("pr_number") is not None and entry is not None:
            return inspect_forge_change(entry, target["pr_number"]).head_sha
    except Exception:
        return None
    return None


def _handoff(runs: list[dict[str, Any]]) -> Mapping[str, Any]:
    """The newest run handoff of a Build that names a branch or a head."""
    for run in reversed(runs):
        meta = parse_json_dict(run.get("metadata"))
        if meta.get("branch") or meta.get("head_sha"):
            return meta
    return {}


def _build_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: str) -> dict[str, Any]:
    """One Build's target and the head its handoff recorded (``recorded_head``, ``None`` when it recorded none)."""
    pr, local = card_targets(dict(task), runs)
    meta = _handoff(runs)
    branch = meta.get("branch") if isinstance(meta.get("branch"), str) else None
    target = local or pr or {"branch": branch, "repo": meta.get("repo")}
    return {"card_id": str(task["id"]), "branch": target.get("branch"), "pr_number": target.get("number"),
            "base_branch": target.get("base_branch"), "repo": _canonical_repo(target.get("repo"), repo),
            "unit": parse_unit_slug(task.get("body")), "completed_at": _epoch_iso(task.get("completed_at")) or "",
            "recorded_head": local["head_sha"] if local is not None else meta.get("head_sha")}


def _completed(workstream: str, tasks: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The identity (repository, target, Unit, head) of every Verification round of ``workstream`` whose required
    Cards (`round_card_ids`) are all ``done``; a partial or unfinished round leaves its Unit due."""
    done = {str(t["id"]) for t in tasks if t["status"] == "done"}
    out = []
    for row in query_decisions_by_name("spawn_verify", workstream=workstream):
        ev = _evidence(row)
        ids = round_card_ids(ev)
        if ids is not None and all(i in done for i in ids):
            out.append({"repo": _canonical_repo(row.get("repo_slug"), repo), "branch": ev.get("branch"),
                        "pr_number": ev.get("pr_number"), "unit": ev.get("unit"), "head_sha": ev.get("head_sha")})
    return out


def _change_fact(row: Mapping[str, Any], repo: str, head: Any) -> dict[str, Any]:
    """A ``land_change`` / ``restack_change`` row as a target fact: ``change_id`` is a branch or a Change number."""
    change = _evidence(row).get("change_id")
    target: dict[str, Any] = {"branch": change} if isinstance(change, str) else {"pr_number": change}
    return {**target, "repo": _canonical_repo(_evidence(row).get("repo") or row.get("repo_slug"), repo),
            "head_sha": head, "ts": row.get("ts")}


def _landed(repo: str) -> list[dict[str, Any]]:
    """Every ``land_change`` row with result ``merged``, of any Workstream (a landing may record none)."""
    return [_change_fact(r, repo, None) for r in query_decisions_by_name("land_change") if r.get("result") == "merged"]


def _restacks(workstream: str, repo: str) -> list[dict[str, Any]]:
    rows = [r for r in query_decisions_by_name("restack_change", workstream=workstream)
            if r.get("result") in FORGE_DECISIONS["restack_change"] and not _evidence(r).get("dry_run")]
    return [_change_fact(r, repo, _evidence(r).get("new_head_sha")) for r in rows]


def _mv_failed(workstream: str) -> list[dict[str, Any]]:
    rows = query_decisions_by_name("mechanical_verify", workstream=workstream)
    return [{"head_sha": _evidence(r).get("head_sha"), "unit": _evidence(r).get("unit")}
            for r in rows if r.get("result") == "fail"]


def _builds(conn: sqlite3.Connection, tasks: list[dict[str, Any]], repo: str, facts: Mapping[str, Any]
            ) -> list[dict[str, Any]]:
    """The newest done Build of each Unit; its live branch is read only when `needs_live_head` allows it."""
    builds = newest_builds([{**t, "unit": parse_unit_slug(t.get("body"))} for t in work_cards(tasks)
                            if classify_phase(dict(t)) == "build"])
    runs = load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}
    out = [_build_fact(b, list(runs.get(b["id"]) or []), repo) for b in builds]
    for fact in out:
        if needs_live_head(fact, facts):
            fact["live_head"] = live_head(fact, repo)
    return out


def _resume_facts(conn: sqlite3.Connection, workstream: str, pause_id: str, finishing: bool) -> dict[str, Any]:
    """Every fact `resume_plan` needs, read now from the board and the Decision Trail (git only for the fallback).
    When ``finishing``, the Cards keyed to this pause's resume are this run's own (it archived every earlier one)."""
    tasks = workstream_tasks(conn, workstream)
    repo = repo_slug(workstream)
    verify = [str(t["id"]) for t in unfinished_verify_cards(tasks)]
    facts: dict[str, Any] = {
        "pause_id": pause_id, "verify_cards": verify, "own": [c["card_id"] for c in started_cards(tasks, pause_id)] if finishing else [],
        "held": [i for i in held_ids(conn, tasks) if i not in verify],
        "blocked": [{"card_id": str(t["id"]), "block_reason": block_reason(conn, t["id"])} for t in work_cards(tasks)
                    if t["status"] == "blocked" and not is_verify_card(t)],
        "completed": _completed(workstream, tasks, repo), "landed": _landed(repo),
        "restacks": _restacks(workstream, repo), "mv_failed": _mv_failed(workstream),
        "pending_decisions": _pending_decisions(workstream)}
    facts["builds"] = _builds(conn, tasks, repo, facts)
    return facts


def _plan(conn: sqlite3.Connection, workstream: str, pause_id: str, finishing: bool = False) -> dict[str, Any]:
    """`resume_plan` over facts read now (reads only)."""
    try:
        return resume_plan(_resume_facts(conn, workstream, pause_id, finishing))
    except (sqlite3.Error, OSError, ValueError) as exc:
        return {"state_unknown": True, "unknown": [f"the resume facts cannot be read ({exc})"]}


def _archive(conn: sqlite3.Connection, plan: Mapping[str, Any]) -> None:
    """Archive every Verify Card a known ``plan`` invalidates, its reason recorded on the Card first."""
    from hermes_cli import kanban_db

    for item in plan["invalidated"] if not plan["state_unknown"] else []:
        kanban_db.add_comment(conn, item["card_id"], PLUGIN_ID, item["reason"])
        kanban_db.archive_task(conn, item["card_id"])


# --- resume ----------------------------------------------------------------------------------------------------------


def resume_lock(board: Optional[str], workstream: str) -> Any:
    """Serializes one Workstream's resumes end to end (a second resume waits, then finds the first one's work). Taken
    before the board lock and never inside it."""
    db = resolve_kanban_db_path(board)
    return kanban_spawn_lock(db.with_name(f"{db.name}.resume-{workstream}"))


def _missing_reviewers(res: Mapping[str, Any]) -> list[str]:
    raw = res.get("specialists")
    roster: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return [str(r.get("id")) for r in roster.get("reviewers") or []
            if isinstance(r, Mapping) and r.get("role") == "required" and not r.get("card_id")]


def _start(workstream: str, pause_id: str, item: Mapping[str, Any], board: Optional[str]) -> Optional[str]:
    """Create one fresh full round for a due Unit at its recorded head; returns why it is not complete, else ``None``.
    Every gate stays in `spawn_verification_pair`, which creates the Cards under the hold Card (``resume_of``)."""
    target: dict[str, Any] = ({"pr_number": item["pr_number"]} if item.get("pr_number") is not None else
                              {"branch": item["branch"], "base_branch": item.get("base_branch")})
    try:
        res = facade().spawn_verification_pair(str(item.get("repo") or ""), workstream, impl_card_id=item["card_id"],
                                               unit=item.get("unit"), board=board, resume_of=pause_id,
                                               head_sha=item["head_sha"], **target)
    except Exception as exc:  # nothing is final: the Unit stays due for the owner's next resume
        return f"Verification for build {item['card_id']} was not created: {exc}"
    if res.get("ok") is not True:
        why = res.get("error") or res.get("blocked_by") or "no Verification Card was created"
        return f"Verification for build {item['card_id']} at {item['head_sha']} is waiting: {why}"
    missing = _missing_reviewers(res)
    return (f"Verification for build {item['card_id']} is missing required reviewer(s) {', '.join(missing)}"
            if missing else None)


def resume_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                      ) -> dict[str, Any]:
    """Resume one paused Workstream from the state it is in now (owner-only, exactly once).

    Reads the board and the Decision Trail afresh and raises `StateUnknown` (still paused, nothing changed) when
    any fact cannot be read. Records its one ``resume_workstream`` row first, committed to the existing Trail, before
    it creates, archives or releases anything (a Trail that refuses the row raises `StateUnknown` with nothing
    changed). Then it archives every unfinished Verify Card created before it, starts one fresh full round per due
    Unit at its recorded head under the hold Card and, only when every round is complete, unblocks the Cards the pause
    stopped and completes the hold last. Until the hold is completed the Workstream still reads paused: an unfinished
    run returns ``ok: false``, ``paused: true``, ``resume_incomplete: true`` and ``incomplete`` (with ``blocked_by:
    state_unknown`` when a store failed), and only the owner's next resume continues it, writing no second row.
    Approves nothing. A repeat returns ``already_resumed: true`` with the same decision."""
    refusal, clean_why = _preflight(workstream, why, "resume")
    if refusal is not None:
        return refusal
    with board_errors(workstream), resume_lock(board, workstream):
        require_writable(workstream)  # every branch, before any read: a Trail that takes no write is unknown
        return _resume(workstream, clean_why, actor, board)


def _resume(workstream: str, why: Optional[str], actor: str, board: Optional[str]) -> dict[str, Any]:
    with board_lock(board), open_board(board) as conn:
        done, row, plan = _prepare(conn, workstream, why, actor)
    if done is not None:
        return done
    handled: set[tuple[str, str]] = set()
    notes: dict[str, str] = {}
    with owner_action(workstream, str(row["id"])):  # only this resume's own Cards use the resume exemption
        for item in plan["start"]:  # outside the board lock: Mechanical Verification is slow and takes the lock
            note = _start(workstream, str(row["id"]), item, board)
            if note is None:
                handled.add((str(item["card_id"]), str(item["head_sha"])))
            else:
                notes[str(item["card_id"])] = note
    try:
        with board_errors(workstream), board_lock(board), open_board(board) as conn:
            return _finish(conn, workstream, row, plan, handled, notes)
    except StateUnknown as exc:  # the hold stays open: every Card it parents stays held
        return {**_incomplete_result(_partial(workstream, row, plan, board), [f"The resume could not finish: {exc}"]),
                "blocked_by": "state_unknown"}


def _prepare(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str
             ) -> tuple[Optional[dict[str, Any]], Any, Any]:
    """Under the board lock: ``(final result, None, None)`` when there is nothing to resume here, else ``(None, pause
    row, plan)`` with the resume row committed, then every earlier unfinished Verify Card archived. The hold Card is
    present before the row: it marks this resume unfinished until `_finish` completes it."""
    state = read_state(conn, workstream)
    row = state["decision"]
    if not state["paused"]:
        return _already_resumed(workstream, row), None, None
    if not on_pause_board(conn, row):
        return _refused(workstream, f"Resume refused; the workstream stays paused: its pause {row['id']} holds board "
                        f"{row_board(row)}; run `hermes factonio resume {workstream}` on that board.",
                        paused=True, blocked_by="other_board", board=board_file(conn),
                        workstream_board=row_board(row)), None, None
    plan = _plan(conn, workstream, str(row["id"]))
    if plan["state_unknown"]:
        raise CardStateUnknown("; ".join(plan["unknown"]), workstream)
    repo = repo_slug(workstream)
    with owner_action(workstream, str(row["id"])):
        ensure_hold(conn, workstream, str(row["id"]))
    evidence = {"pause_decision_id": row["id"], "board": row_board(row) or board_file(conn),
                "released": list(plan["released"]), "invalidated": list(plan["invalidated"]),
                "started": [{k: s.get(k) for k in ("card_id", "unit", "head_sha")} for s in plan["start"]],
                "unblocked": list(plan["unblock"]), "pending_decisions": plan["pending_decisions"],
                "next_steps": list(plan["next_steps"])}
    record_pause_once(RESUME_WORKSTREAM_DECISION, workstream=workstream, actor=actor, repo=repo,  # an earlier row stands
                      why=_why(f"Resumed workstream {workstream}", why), evidence=evidence, result="resumed")
    _archive(conn, plan)
    return None, row, plan


def _incomplete(plan: Mapping[str, Any], handled: set[tuple[str, str]], notes: dict[str, str]) -> list[str]:
    """What keeps this resume from finishing: unknown facts and every due Unit this run did not fully start."""
    due = [s for s in plan.get("start") or [] if (str(s["card_id"]), str(s["head_sha"])) not in handled]
    return [*plan["unknown"],
            *(notes.get(str(s["card_id"])) or f"Verification for build {s['card_id']} is still due" for s in due)]


def _finish(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any], first: Mapping[str, Any],
            handled: set[tuple[str, str]], notes: dict[str, str]) -> dict[str, Any]:
    """Under the board lock: recompute the plan, archive every unfinished Verify Card this run did not create, and
    release only when every due Unit got its full fresh round from this run; the hold is completed last."""
    state = read_state(conn, workstream)
    resumed = state.get("resuming")
    if resumed is None or str(state["decision"]["id"]) != str(row["id"]):
        plan: dict[str, Any] = {"start": [], "unknown": ["the pause changed while this resume ran"], "released": [],
                                "invalidated": [], "unblock": [], "next_steps": [],
                                "pending_decisions": first["pending_decisions"]}
    else:
        plan = _plan(conn, workstream, str(row["id"]), finishing=True)
        _archive(conn, plan)
    incomplete = _incomplete(plan, handled, notes)
    invalidated = list({i["card_id"]: i for i in [*first["invalidated"], *plan.get("invalidated", [])]}.values())
    result = {"workstream": workstream, "decision_id": row["id"], "invalidated": invalidated,
              "started": started_cards(workstream_tasks(conn, workstream), str(row["id"])),
              "pending_decisions": plan.get("pending_decisions", first["pending_decisions"]),
              "next_steps": list(plan.get("next_steps") or first["next_steps"])}
    if incomplete or resumed is None:
        return _incomplete_result(result, incomplete)
    try:
        unblocked = release_holds(conn, workstream, plan["unblock"],
                                  summary=f"Workstream {workstream} resumed (pause {row['id']})")
    except StateUnknown:
        raise
    except Exception as exc:
        raise CardStateUnknown(f"the resume {resumed['id']} is recorded, but releasing the hold failed ({exc})",
                               workstream) from exc
    return {"ok": True, "paused": False, "already_resumed": False, "resume_incomplete": False, "incomplete": [],
            "released": list(plan["released"]), "unblocked": unblocked, **result, "decision_id": resumed["id"]}


def _incomplete_result(result: Mapping[str, Any], incomplete: list[str]) -> dict[str, Any]:
    """``resume_incomplete``: still paused (the hold stays open), every Card this run created held."""
    workstream = result["workstream"]
    return {"ok": False, "paused": True, "already_resumed": False, "resume_incomplete": True,
            "incomplete": incomplete, "released": [], "unblocked": [], **result,
            "error": f"Resume incomplete; the workstream stays paused: {'; '.join(incomplete)}. Run "
                     f"`hermes factonio resume {workstream}` again."}


def _partial(workstream: str, row: Mapping[str, Any], plan: Mapping[str, Any], board: Optional[str]
             ) -> dict[str, Any]:
    """What a resume that failed while finishing had done: its archived Cards and, when the board still reads, the
    Cards it created."""
    try:
        with open_board_ro(board) as conn:
            started = started_cards(workstream_tasks(conn, workstream), str(row["id"]))
    except (CardStateUnknown, sqlite3.Error, OSError):
        started = []
    return {"workstream": workstream, "decision_id": row["id"], "invalidated": list(plan["invalidated"]),
            "started": started, "pending_decisions": plan["pending_decisions"], "next_steps": list(plan["next_steps"])}


def _already_resumed(workstream: str, row: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """A Workstream that is not paused: its latest resume decision (``None`` when it was never paused). Nothing is
    read from that decision's evidence and nothing changes."""
    return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": True, "resume_incomplete": False,
            "decision_id": row.get("id") if row is not None else None, "released": [], "invalidated": [],
            "started": [], "unblocked": [], "incomplete": [], "pending_decisions": _pending_decisions(workstream),
            "next_steps": []}
