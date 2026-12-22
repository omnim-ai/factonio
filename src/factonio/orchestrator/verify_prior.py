"""Read-only inputs of a new Code Check / Behavior Check Card: its lane's ``## Prior Findings`` and, apart from them,
its ``## Prior Review History``, the Retry-round public-surface rule and the recurring non-code findings that refuse
Verify (kanban.db and trail.db reads only; the rules live in `verification.findings_ledger` and
`verification.review_correction`)."""

from __future__ import annotations

import sqlite3
from typing import Any, Callable, Optional

from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..trail import query_decisions_in_append_order
from ..verification.findings_ledger import (
    REPRO_CONTRACT_STAMP, VERIFICATION_FIX, VERIFY_LANES, build_card_count, build_findings_ledger,
    completed_verdict_lanes, non_code_recurrences, parse_prior_findings_stamp, parse_prior_sources_stamp,
    prior_findings, prior_findings_stamp, prior_sources_stamp, recorded_findings, render_prior_findings,
    requires_repro_detail, resolved_recurrences, review_reports, surface_rule_section, unit_builds,
    verdict_report_section,
)
from ..verification.review_correction import (
    REVIEW_CONTRACT_STAMP, build_corrections, link_rule, linkable_entries, linkable_stamp, mask_restricted,
    masked_note, parse_linkable, render_review_history, requires_review_contract,
)
from .guards import linked_cards, unit_label, withheld_names


def verify_round_inputs(workstream: str, board: Optional[str], unit: Optional[str]) -> dict[str, Any]:
    """``{"code" | "behavior": open prior entries (each with its ``recorded`` finding) or None, "builds": n,
    "history": {lane: its ``## Prior Review History`` section}, "linkable": {lane: its earlier blocking code entries
    (`review_correction.linkable_entries`)}}`` for ``unit`` (``None``: the implicit Unit).

    A lane gets a list (possibly empty) only when the Unit already has a completed Verdict of that lane; ``None``
    means its Cards carry no Prior Findings. History comes from the same read: the lane's own completed Verdicts and,
    for Code Check, the newest Build's corrections. An unreadable `kanban.db` or parent-link table refuses
    (``ValueError``) before any Verify Card or `spawn_verify` row exists.
    """
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status == "unreadable":
        raise ValueError(f"{unit_label(unit)}: kanban.db is unreadable; the Verify Cards' Prior Findings cannot be "
                         "assembled.")
    lanes = completed_verdict_lanes(tasks, runs, unit=unit) & set(VERIFY_LANES)
    out: dict[str, Any] = {"code": None, "behavior": None, "builds": build_card_count(tasks, unit), "history": {},
                           "linkable": {}}
    if lanes:
        cards, hidden = linked_cards(board, tasks), withheld_names(workstream, unit, tasks, runs)
        ledger = build_findings_ledger(cards, runs, [], unit=unit, restricted_names=hidden)
        recorded = recorded_findings(cards, runs, unit=unit)
        out.update({lane: [_without_names(e, hidden) for e in prior_findings(ledger, lane, recorded)] for lane in lanes})
        out["linkable"] = {lane: linkable_entries(ledger["entries"], lane) for lane in lanes}
        builds, reports = unit_builds(cards, unit), review_reports(cards, runs, unit=unit)
        corrections = build_corrections(str(builds[-1]["id"]), runs.get(builds[-1]["id"])) if builds else None
        out["history"] = {lane: render_review_history(lane, ledger["entries"], reports, corrections, hidden)
                          for lane in lanes}
    return out


def _without_names(entry: dict[str, Any], hidden: Optional[list[str]]) -> dict[str, Any]:
    """A prior ``entry`` whose ``recorded`` finding shows no ``hidden`` name (`withheld_names`): masked in place
    (``masked``) or, when that would lose an observation, ``restricted`` to the ledger's projection. Behavior Check's own
    findings stay as recorded."""
    if entry["lane"] == "behavior":
        return entry
    shown = mask_restricted(entry["recorded"], hidden)
    return {**entry, "restricted": True} if shown is None else \
        {**entry, "recorded": shown, "masked": shown != entry["recorded"]}


def _sources(entries: list[dict[str, Any]]) -> dict[str, tuple[Any, Any]]:
    """Each listed prior id's source run and head, from the same read as its text (`verify_round_inputs`)."""
    return {e["id"]: (e["source"].get("run_id"), e["head_sha"]) for e in entries}


def lane_additions(inputs: dict[str, Any], lane: str) -> tuple[str, str]:
    """``(header stamp lines, trailing sections)`` a ``lane`` Card adds: the Prior findings stamp, the source run and
    head each listed id was read from and the section when the lane has earlier Verdicts, then its review history,
    plus (Code Check) the ``repro_detail`` and review contract stamps and, in a Retry round, the public-surface rule.
    Every new Card stamps the ids its blocking findings may link to (`review_correction.linkable_stamp`)."""
    entries, linkable = inputs.get(lane), (inputs.get("linkable") or {}).get(lane, [])
    stamp, sections = ("", "") if entries is None else (
        prior_findings_stamp(entries) + prior_sources_stamp(_sources(entries)), render_prior_findings(entries)
        + masked_note([e["id"] for e in entries if e.get("masked")]))
    sections = link_rule(linkable) + sections + (inputs.get("history") or {}).get(lane, "")
    stamp = (f"{REPRO_CONTRACT_STAMP}\n{REVIEW_CONTRACT_STAMP}\n" if lane == "code" else "") + stamp \
        + linkable_stamp(linkable)
    if lane == "code" and inputs.get("builds", 0) > 1:
        sections += surface_rule_section(inputs["builds"])
    return stamp, sections


def lane_body(inputs: dict[str, Any], lane: str, header_body: Callable[[str], str], tail: str) -> str:
    """A ``lane`` Verify Card body: ``header_body(prior stamp line)`` + ``tail``, then the `## Verdict Report` and the
    lane's additions (`lane_additions`); the stamp must parse back (`require_prior_stamp`)."""
    stamp, sections = lane_additions(inputs, lane)
    body = header_body(stamp) + tail + verdict_report_section(lane) + sections
    require_prior_stamp(body, inputs, lane)
    return body


def require_prior_stamp(body: str, inputs: dict[str, Any], lane: str) -> None:
    """A generated Card body must parse back to exactly the ids, kinds and severities it lists, each bound to its
    source run and head, and a Code Check Card (only) to the ``repro_detail`` and review contracts, before any Card
    exists."""
    entries = inputs.get(lane)
    expected = None if entries is None else {e["id"]: (e["kind"], e["severity"]) for e in entries}
    sources = None if entries is None else parse_prior_sources_stamp(prior_sources_stamp(_sources(entries)))
    linkable = parse_linkable(linkable_stamp((inputs.get("linkable") or {}).get(lane, [])))
    if parse_prior_findings_stamp(body) != expected or parse_linkable(body) != linkable \
            or requires_repro_detail(body) != (lane == "code") or requires_review_contract(body) != (lane == "code") \
            or parse_prior_sources_stamp(body) != sources or set(sources or {}) != set(expected or {}):
        raise ValueError("Generated Verification card body: the Prior findings stamp does not parse back.")


def guard_recurrences(workstream: str, board: Optional[str], unit: Optional[str]) -> None:
    """Refuse Verify (``ValueError``) while a non-code finding of ``unit`` recurred (`non_code_recurrences`) with no
    ``verification_fix`` row resolving that exact ``F@C`` token. Read-only, so it runs before Mechanical
    Verification: a refusal leaves no receipt, Card or trail row. Unreadable stores refuse too (fail closed)."""
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status == "unreadable":
        raise ValueError(f"{unit_label(unit)}: kanban.db is unreadable; recurring findings cannot be checked.")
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
