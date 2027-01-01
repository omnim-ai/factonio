"""High-rigor panel consensus evaluation and Workstream status."""

from __future__ import annotations

import sqlite3
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config.config import (
    load_settings,
    resolve_default_gate_verify_on_ci,
    resolve_default_merge_method,
    resolve_default_publish_policy,
)
from ..metrics import thread_cards
from ..metrics.build_progress_evidence import build_progress_for_cards
from ..metrics.card_activity import default_runs_root
from ..foundation.shared_reads import StoreChangedError
from ..foundation.store_kanban import resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown
from ..runtime.watchdog import status_findings
from ..summaries import enqueue_best_effort
from .common import facade


def enqueue_panel_attention(summary: Mapping[str, Any], *, enabled: bool) -> None:
    """Opt-in `panel_disagreement` (keyed by ``panel_id``) for a reject / inconclusive or split panel.

    ``enabled`` is the caller's ``record_trail``: read-only evaluations never write `summaries.db`.
    """
    attention = summary.get("consensus") in ("reject", "inconclusive") or bool(summary.get("has_disagreement"))
    if not (enabled and attention):
        return
    pr = summary.get("pr") or {}
    local = summary.get("local_target") or {}
    enqueue_best_effort(
        "panel_disagreement", summary.get("panel_id"),
        {"consensus": summary.get("consensus"), "reason": summary.get("reason"),
         "disagreement": summary.get("disagreement_summary"), "vendors": list(summary.get("vendors") or []),
         "pr_number": pr.get("number"), "branch": local.get("branch")},
        repo_slug=str(pr.get("repo") or local.get("repo") or ""),
    )


def _panel_selector(
    panel_id: Optional[str], workstream: Optional[str], pr_number: Optional[int], branch: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Validated ``(panel_id, branch)`` selector; ``ValueError`` when it is malformed or selects nothing."""
    pid = str(panel_id or "").strip() or None
    if branch is not None and (not isinstance(branch, str) or not branch.strip()):
        raise ValueError(f"branch must be a non-empty branch name; got {branch!r}")
    branch_filter = branch.strip() if isinstance(branch, str) else None
    if branch_filter is not None and pr_number is not None:
        raise ValueError("Pass either pr_number or branch to select a verification panel, not both.")
    if pid is None and not workstream and pr_number is None and branch_filter is None:
        raise ValueError("Pass panel_id, or workstream, pr_number and/or branch, to select a verification panel.")
    return pid, branch_filter


def _panel_target(workstream: Optional[str], pr_number: Optional[int], branch_filter: Optional[str]) -> str:
    return ", ".join(
        x
        for x in (
            f"workstream={workstream}" if workstream else "",
            f"pr={pr_number}" if pr_number is not None else "",
            f"branch={branch_filter}" if branch_filter is not None else "",
        )
        if x
    )


def _panel_candidates(
    board: Optional[str], pid: Optional[str], workstream: Optional[str], pr_number: Optional[int],
    branch_filter: Optional[str],
) -> list[dict[str, Any]]:
    """Every matching panel's recorded consensus, oldest first."""
    from ..ledger import histories, read
    from ..verification.review_record import reviews
    from ..foundation.store_kanban import board_id

    from ..foundation.validators import validate_workstream_slug
    if workstream:
        try:
            validate_workstream_slug(workstream, "workstream")
        except ValueError:
            return []
    candidates = []
    streams = {workstream: read(workstream)} if workstream else histories("round.opened")
    target = board_id(board)
    for events in streams.values():
        mine = {e.cause for e in events if e.type == "action.requested" and e.data["kind"] == "review_cards"
                and e.data["board"] == target}
        for history in reviews(events, whole=bool(workstream)).values():
            for review in history:
                ev = review.opened.data
                if review.panel and review.opened.id in mine and (not pid or ev["panel_id"] == pid) and (
                        pr_number is None or ev["pr_number"] == pr_number) and (not branch_filter or ev["branch"] == branch_filter):
                    candidates.append(review.panel)
    return sorted(candidates, key=lambda p: p["seq"])


def evaluate_verification_panel(
    *,
    panel_id: Optional[str] = None,
    workstream: Optional[str] = None,
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    board: Optional[str] = None,
    record_trail: bool = True,
) -> dict[str, Any]:
    """Compute consensus from the admitted panel and its reported votes. Only attention summaries are optional."""
    pid, branch_filter = _panel_selector(panel_id, workstream, pr_number, branch)
    candidates = _panel_candidates(board, pid, workstream, pr_number, branch_filter)
    if not candidates:
        target = pid or _panel_target(workstream, pr_number, branch_filter)
        return {"ok": False, "error": f"No verification panel found for {target}.", "panel_id": pid}
    summary = next((p for p in candidates if p["panel_id"] == pid), None) if pid else candidates[-1]
    if summary is None:
        return {"ok": False, "error": f"No verification panel found for {pid}.", "panel_id": pid}

    enqueue_panel_attention(summary, enabled=record_trail)
    return {"ok": True, **summary,
            "other_panel_ids": [p["panel_id"] for p in candidates if p["panel_id"] != summary["panel_id"]]}


def settings_value(key: str, resolve_default: Callable[[], str]) -> dict[str, Any]:
    """``{settings_<key>: value}`` for status; an invalid global value surfaces as ``settings_<key>_error``, never a default."""
    try:
        return {f"settings_{key}": resolve_default()}
    except ValueError as exc:
        return {f"settings_{key}": None, f"settings_{key}_error": str(exc)}


def pause_fields(workstream: Optional[str], board: Optional[str]) -> dict[str, Any]:
    """``paused`` and ``pause`` (`orchestrator.pause.governed_pause_snapshot` plus ``pending_decisions``, counted on
    the governing board its Cards are read on) of one named Workstream; ``paused: None`` and ``pause_error`` when its
    state is unknown (never reported as not paused)."""
    if not workstream:
        return {}
    from .pause import governed_pause_snapshot
    from .pause_owner import pending_on_board

    from .pause_history import require_writable
    try:
        require_writable(workstream)
        summary, governing = governed_pause_snapshot(workstream, board=board)
    except (StateUnknown, ValueError, sqlite3.Error, OSError) as exc:
        return {"paused": None, "pause": None, "pause_error": str(exc)}
    if summary is not None:  # an unreadable store is an unknown count, never zero
        summary["pending_decisions"] = pending_on_board(workstream, governing)
    return {"paused": summary is not None, "pause": summary}


def listed_paused(workstreams: Sequence[str], board: Optional[str] = None) -> dict[str, Optional[bool]]:
    """``{workstream: paused}`` of a `/v2` list page as `pause_fields` reads each (``None`` for every one while a store
    fails its checks), from one health-checked batch read (`pause.listed_states`) whatever the number of paused
    Workstreams: no per-Workstream read and no pause summary. Reads only; never raises."""
    names = list(dict.fromkeys(workstreams))
    listed = _listed_states(names, board)
    return {ws: None if listed is None else listed.get(ws) for ws in names}


def detail_pause_fields(workstream: str, board: Optional[str] = None) -> dict[str, Any]:
    """`pause_fields` of the `/v2` detail's Workstream: the list's read first (`listed_paused`: like every `/v2` read it
    leaves no sidecar file), and the full read with its ``pause`` summary only when that reads paused, so list, detail
    and status agree. Reads only; never raises."""
    paused = facade().listed_paused([workstream], board)[workstream]
    return pause_fields(workstream, board) if paused else {"paused": paused, "pause": None}


def _listed_states(names: list[str], board: Optional[str]) -> Optional[dict[str, Optional[bool]]]:
    from .pause import listed_states

    for _ in range(2):  # a write landing under an idle store's immutable read is read again once
        try:
            return listed_states(names, board=board) if names else {}
        except StoreChangedError:
            continue
        except (StateUnknown, ValueError, sqlite3.Error, OSError):
            return None
    return None


def workstream_status(
    *,
    workstream: Optional[str] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
) -> dict[str, Any]:
    """Return current Kanban cards, phase counts, and live high-rigor panel consensus for a workstream; with a named
    ``workstream``, its read-only ``paused`` flag, ``pause`` summary and
    ``retry_explanation`` too."""
    db_path = resolve_kanban_db_path(board)
    try:
        data = thread_cards(db_path, session_id=session_id, workstream=workstream,
                            explain=isinstance(workstream, str) and bool(workstream.strip()))
    except StateUnknown as exc:
        if not workstream:
            raise
        from ..metrics.retry_explanation import unknown_explanation
        return {"ok": False, "workstream": workstream, "paused": None, "pause": None, "pause_error": str(exc),
                "workstreams": {workstream: {"units": {}, "retry_explanation": unknown_explanation()}},
                "blocked_by": exc.blocked_by, "error": str(exc), "db_error": str(exc)}
    findings = status_findings(db_path, runs_root=default_runs_root())
    progress = build_progress_for_cards(db_path, data.get("cards", []))
    for card in data.get("cards", []):
        card["watchdog_finding"] = findings.get(str(card.get("id")))
        card["build_progress"] = progress.get(str(card.get("id")))
    panel_ids = sorted({str(c["panel_id"]) for c in data.get("cards", []) if c.get("panel_id")})
    panels: list[dict[str, Any]] = []
    if panel_ids:
        panels = [p for p in reversed(_panel_candidates(board, None, workstream, None, None)) if p["panel_id"] in panel_ids]
    pause = pause_fields(workstream, board)
    return {
        "ok": True,
        "workstream": workstream,
        **pause,
        "settings_merge_policy": load_settings(use_root=True).get("default_merge_policy", "ask"),
        **settings_value("publish_policy", resolve_default_publish_policy),
        **settings_value("gate_verify_on_ci", resolve_default_gate_verify_on_ci),
        **settings_value("merge_method", resolve_default_merge_method),
        **data,
        "panels": panels,
    }
