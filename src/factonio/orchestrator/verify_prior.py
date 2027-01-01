"""Read-only inputs of a new Code Check / Behavior Check Card: its lane's ``## Prior Findings`` and, apart from them,
its ``## Prior Review History``, the repeat-Build public-surface rule and the recurring non-code findings that refuse
Verify (kanban.db and trail.db reads only; the rules live in `verification.findings_ledger` and
`verification.review_correction`)."""

from __future__ import annotations

import sqlite3
from typing import Any, Callable, Optional

from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..trail.decisions import query_decisions_in_append_order
from ..verification.findings_ledger import (
    REPRO_CONTRACT_STAMP, VERIFICATION_FIX, build_findings_ledger,
    non_code_recurrences, prior_findings, recorded_findings, render_prior_findings,
    requires_repro_detail, resolved_recurrences, review_reports, surface_rule_section,
    verdict_report_section,
)
from ..verification.review_correction import (
    REVIEW_CONTRACT_STAMP, render_review_history, requires_review_contract,
)
from .guards import linked_cards, restricted_scenario_names, unit_label


def verify_round_inputs(workstream: str, board: Optional[str], unit: Optional[str]) -> dict[str, Any]:
    """``{"code" | "behavior": open prior entries (each with its ``recorded`` finding) or None, "builds": n,
    "history": {lane: its ``## Prior Review History`` section}}`` for ``unit`` (``None``: the implicit Unit).

    A lane gets a list (possibly empty) only when the Unit already has a completed Verdict of that lane; ``None``
    means its Cards carry no Prior Findings. History comes from the same read: the lane's own completed Verdicts and,
    for Code Check, the newest Build's corrections (never a merge-only Build's). An unreadable `kanban.db` or parent-link table refuses
    (``ValueError``) before any Verify Card or `spawn_verify` row exists.
    """
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status == "unreadable":
        raise ValueError(f"{unit_label(unit)}: kanban.db is unreadable; the Verify Cards' Prior Findings cannot be "
                         "assembled.")
    from ..ledger import read
    from ..ledger.builds import UnitBuilds, builds, review_inputs
    from ..verification.review_record import check_inputs, reviews
    events = read(workstream)
    groups = builds(events)
    group = groups.get(unit, UnitBuilds())
    history = reviews(events)
    tasks = check_inputs(history, groups, review_inputs(groups, tasks))
    lanes = {c.lane for r in history.get(unit, ()) for c in (*r.checks, *r.controlling) if c.report}
    out: dict[str, Any] = {"code": None, "behavior": None, "builds": len(group.attempts), "history": {}}
    if lanes:
        cards, hidden = linked_cards(board, tasks), restricted_scenario_names(workstream)
        ledger = build_findings_ledger(cards, runs, [], unit=unit, restricted_names=hidden)
        recorded = recorded_findings(cards, runs, unit=unit)
        out.update({lane: prior_findings(ledger, lane, recorded) for lane in lanes})
        reports = review_reports(cards, runs, unit=unit)
        last = group.ordinary[-1] if group.ordinary else None
        corrections = ({"card_id": last.card_id, "run_id": last.report.id, "items": last.report.data["corrections"]}
                       if last and last.report and last.report.data["corrections"] else None)
        out["history"] = {lane: render_review_history(lane, ledger["entries"], reports, corrections, hidden)
                          for lane in lanes if lane in ("code", "behavior")}
    return out


def lane_additions(inputs: dict[str, Any], lane: str) -> tuple[str, str]:
    """Render prior findings for the worker. The round records what the worker must address."""
    entries = inputs.get(lane)
    sections = "" if entries is None else render_prior_findings(entries)
    sections += (inputs.get("history") or {}).get(lane, "")
    stamp = f"{REPRO_CONTRACT_STAMP}\n{REVIEW_CONTRACT_STAMP}\n" if lane == "code" else ""
    if lane == "code" and inputs.get("builds", 0) > 1:
        sections += surface_rule_section(inputs["builds"])
    return stamp, sections


def lane_body(inputs: dict[str, Any], lane: str, header_body: Callable[[str], str], tail: str) -> str:
    stamp, sections = lane_additions(inputs, lane)
    body = header_body(stamp) + tail + verdict_report_section(lane) + sections
    if requires_repro_detail(body) != (lane == "code") or requires_review_contract(body) != (lane == "code"):
        raise ValueError("Generated Verification card body: incorrect report contract.")
    return body


def guard_recurrences(workstream: str, board: Optional[str], unit: Optional[str]) -> None:
    """Refuse Verify (``ValueError``) while a non-code finding of ``unit`` recurred (`non_code_recurrences`) with no
    ``verification_fix`` row resolving that exact ``F@C`` token. Read-only, so it runs before Mechanical
    Verification: a refusal leaves no receipt, Card or trail row. Unreadable stores refuse too (fail closed)."""
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status == "unreadable":
        raise ValueError(f"{unit_label(unit)}: kanban.db is unreadable; recurring findings cannot be checked.")
    from ..ledger import read
    from ..ledger.builds import builds, review_inputs
    from ..verification.review_record import check_inputs, reviews
    events = read(workstream)
    groups = builds(events)
    tasks = check_inputs(reviews(events), groups, review_inputs(groups, tasks))
    tokens = non_code_recurrences(tasks, runs, unit=unit)
    if not tokens:
        return
    try:
        rows = query_decisions_in_append_order((VERIFICATION_FIX,), workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise ValueError(f"{unit_label(unit)}: trail.db is unreadable; recurring findings cannot be checked.") from None
    resolved = resolved_recurrences(rows, unit)
    unresolved = [t for t in tokens if t not in resolved]
    if unresolved:
        raise ValueError(
            f"{unit_label(unit)}: non-code findings recurred with no fix record: {', '.join(unresolved)}. Fix the "
            "scenario or the verification problem, then log `verification_fix` with factonio_log_decision and "
            'evidence {"unit": <unit, omitted for the implicit Unit>, "resolves": [<these tokens>], "fix": '
            "<what changed>} before Verify. No Mechanical Verification ran and no Card was created."
        )
