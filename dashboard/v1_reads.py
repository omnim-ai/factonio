"""`GET /cards`, `GET /workstreams` and `GET /trail*` bodies: barrier re-checks, forge Change links, background kicks."""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Optional

from fastapi import HTTPException

from . import bootstrap, validation

_metrics = importlib.import_module(f"{bootstrap.PKG_NAME}.metrics")
_assignments = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.assignments")
_repos = importlib.import_module(f"{bootstrap.PKG_NAME}.repos")
_repos_forge = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.forge")
_summaries = importlib.import_module(f"{bootstrap.PKG_NAME}.summaries")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_receipts = importlib.import_module(f"{bootstrap.PKG_NAME}.harness.public_evidence")
_RECEIPT_DECISIONS = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary").MECHANICAL_VERIFY_DECISIONS
_REQUIRED_HARNESS_KEY = importlib.import_module(f"{bootstrap.PKG_NAME}.trail.live_progress").REQUIRED_HARNESS_KEY


def cards(session_id: Optional[str], workstream: Optional[str], limit: Optional[int], ungrouped: bool,
          tenant: Optional[str]) -> Any:
    validation.reject_retired_tenant(tenant)
    gate_targets: dict[str, list[dict[str, Any]]] = {}
    result = _metrics.thread_cards(
        validation.kanban_db(), session_id=session_id, workstream=workstream, limit=limit, ungrouped=ungrouped,
        gate_targets=gate_targets,
    )
    for entry in (result.get("workstreams") or {}).values():
        for key in ("mechanical_verifications", "governing_trail", "change_gates"):
            if isinstance(entry, dict) and key in entry:
                entry[key] = validation.scrub_public(entry[key])
        if isinstance(entry, dict):
            for gate in entry.get("mechanical_verifications") or []:
                gate.pop(_REQUIRED_HARNESS_KEY, None)
            _recheck_workstream_summaries(entry)
    entries: dict[str, Any] = {}
    for card in result.get("cards") or []:
        _recheck_card_summaries(card)
        _apply_forge_change(card, entries)
    if isinstance(workstream, str) and workstream.strip():
        kick_gate_refresh(result, workstream, gate_targets.get(workstream) or [])
    kick_summary_drainer()
    return validation.scrub_public(result)


def kick_gate_refresh(result: dict[str, Any], workstream: str, targets: list[dict[str, Any]]) -> None:
    """Non-blocking TTL refresh of the expanded ``workstream``'s open, unmerged remote Changes (only from an explicit
    `GET /cards?workstream=` fetch, never from `GET /workstreams`); ``targets`` span the complete workstream (the
    `change_gates` scope), never just the card page. Never raises."""
    entry = (result.get("workstreams") or {}).get(workstream)
    if isinstance(entry, dict):
        _repos.kick_gate_refresh_if_due(_metrics.open_gate_targets(entry, targets))


def _apply_forge_change(card: dict[str, Any], entries: dict[str, Any]) -> None:
    """Forge-neutral ``change`` (``{forge, change_id, url}``) of a card's numbered target, its ``url`` from the
    registered forge (`ForgeAdapter.change_url`; ``None`` on the local forge) so no client hardcodes github.com."""
    pr = card.get("pr")
    if not isinstance(pr, dict) or not isinstance(pr.get("repo"), str):
        card["change"] = None
        return
    key = pr["repo"].strip().lower()
    if key not in entries:
        try:
            entries[key] = _repos.get_repo(pr["repo"])
        except ValueError:  # an unreadable repos.json is reported by the cards projection itself
            entries[key] = None
    entry = entries[key]
    try:
        forge = _repos_forge.repo_forge_id(entry)
    except ValueError:
        forge = None
    url = pr.get("url") if entry is None else _repos_forge.change_url(entry, pr.get("number"))
    pr["url"] = url
    card["change"] = {"forge": forge, "change_id": pr.get("number"), "url": url}


def workstreams(session_id: Optional[str], tenant: Optional[str]) -> Any:
    validation.reject_retired_tenant(tenant)
    questions = importlib.import_module(f"{bootstrap.PKG_NAME}.ledger.questions")
    pending = {(q.asked.stream, q.asked.data["facts"]["card_id"]) for q in questions.all_questions()
               if not q.end and q.asked.data["kind"] == "design"}
    result = _metrics.session_workstreams(validation.kanban_db(), session_id=session_id, pending_designs=pending)
    for entry in result.get("workstreams") or []:
        for field in _SUMMARY_TEXT_FIELDS:
            if not validation.barrier_clean(entry.get(field)):
                entry[field] = None
        for key in _SUMMARY_FORBIDDEN_KEYS:
            entry.pop(key, None)
    kick_summary_drainer()
    return validation.scrub_public(result)


_SUMMARY_TEXT_FIELDS = ("display_name", "fallback_name", "attention_subtitle")


_SUMMARY_FORBIDDEN_KEYS = ("cards", "mechanical_verifications", "report_path", "governing_trail", "change_gates")


_CARD_SUMMARY_FIELDS = ("display_title", "attention_summary", "watchdog_alert")


_WORKSTREAM_SUMMARY_MAPS = ("unit_names", "panel_summaries", "gate_summaries")


def _recheck_workstream_summaries(entry: dict[str, Any]) -> None:
    if "display_name" in entry and not validation.barrier_clean(entry["display_name"]):
        entry["display_name"] = None
    for field in _WORKSTREAM_SUMMARY_MAPS:
        value = entry.get(field)
        if isinstance(value, dict):
            entry[field] = {k: v for k, v in value.items() if validation.barrier_clean({k: v})}


def _recheck_card_summaries(card: Any) -> None:
    if not isinstance(card, dict):
        return
    for field in _CARD_SUMMARY_FIELDS:
        if field in card and not validation.barrier_clean(card[field]):
            card[field] = None


def kick_summary_drainer() -> bool:
    """Start the summary drainer only when due `pending` rows exist (read-only probe; never creates the DB); whether
    a drainer thread was started."""
    try:
        return _summaries.kick_drainer_if_pending() is not None
    except (OSError, sqlite3.Error, RuntimeError):  # RuntimeError: thread start refused; reads still succeed
        return False


def _workstream_names() -> dict[str, str]:
    """``{workstream: human name}`` of every ready, barrier-clean `workstream_name` row (``{}`` on any failure)."""
    names = _summaries.read_ready("workstream_name")
    return {k: v for k, v in names.items()
            if isinstance(k, str) and isinstance(v, str) and validation.barrier_clean({k: v})}


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    """A trail row without host paths or, on a Mechanical Verification receipt, path-like hook names."""
    if row.get("decision") in _RECEIPT_DECISIONS and isinstance(row.get("evidence"), dict):
        row = {**row, "evidence": _receipts.public_receipt(row["evidence"])}
    return validation.scrub_host_paths(row)


def trail(workstream: Optional[str], repo: Optional[str], phase: Optional[str], card_id: Optional[str], limit: int,
          actor: Optional[str], q: Optional[str], signal: Optional[str], include_superseded: Optional[bool],
          tenant: Optional[str]) -> Any:
    validation.reject_retired_tenant(tenant)
    names = _workstream_names()
    try:
        payload = _trail.trail_payload(
            workstream=workstream, repo=repo, phase=phase, card_id=card_id, limit=limit,
            actor=actor, q=q, signal=signal, include_superseded=include_superseded, extra_workstream_names=names,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unreadable") from exc
    kick_summary_drainer()
    decisions = [_public_row(d) for d in _assignments.with_assignments(payload.get("decisions") or [])]
    return validation.scrub_public({**payload, "decisions": decisions, "workstream_names": names})


def trail_audit(workstream: Optional[str], repo: Optional[str], phase: Optional[str], card_id: Optional[str],
                tenant: Optional[str]) -> Any:
    validation.reject_retired_tenant(tenant)
    audit = _trail.audit_trail_evidence(workstream=workstream, repo=repo, phase=phase, card_id=card_id)
    if not audit.get("ok"):
        raise HTTPException(status_code=503, detail="trail.db unreadable: the decision trail cannot be audited.")
    return validation.scrub_public(audit)


def trail_decision(decision_id: str) -> Any:
    try:
        row = _trail.get_decision(decision_id)
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail="trail.db unreadable") from exc
    if row is None:
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Decision {decision_id!r} not found."))
    return {"decision": validation.scrub_public(_public_row(_assignments.with_assignments([row])[0]))}
