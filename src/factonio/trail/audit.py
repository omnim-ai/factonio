"""`trail --audit`: deterministic, read-only pre-handoff evidence audit over active decisions."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..foundation.vocabulary import (
    AUDIT_FINDING_KINDS,
    CLOSE_CHANGE_REASONS,
    MECHANICAL_VERIFY_DECISIONS,
    GATE_LOOSENING_TOKENS,
    canonical_or_legacy,
    norm_token_text,
)
from .store import facade, filter_sql, read_trail_snapshot, resolve_db_path, row_to_dict, row_workstream, workstream_column

_HIGH_STAKES_PHASES = frozenset({"verify", "escape", "retro", "merge", "publish"})
_OVERRIDE_DECISION_TOKENS = ("override", "countersign")
_ARTIFACT_KEYS = (
    "change_id", "pr_number", "head_sha", "commit", "patch_id", "command", "proof", "proof_command", "repro",
    "panel_id", "tests_passed", "tests_run", "occurrences", "url", "files", "decision_id", "gate",
    "verdict", "lane_count",
)
_ESCALATION_RESULTS = frozenset(
    {"blocked", "escalated", "needs_input", "reject", "inconclusive", "conflict", "proof_failed", "fail"}
)
_RESOLVING_RESULTS = frozenset({
    "pass", "merged", "resolved", "adopted", "continuous", "ready", "published", "superseded", "abandoned", "archived",
})
# A `fail` row (e.g. a blocking Mechanical Verification receipt) is closed only by a later row that passed, merged or published
# the exact same target in the same workstream and repo: never by an unrelated PR or branch logged in the workstream.
_FAIL_RESOLVING_RESULTS = frozenset({"pass", "merged", "published"})
# Dispatch rows only *describe* work (a card title may be "fix the gate_loosening detector"), and
# rejection/refusal rows quote the defect they blocked; neither enacts a loosening, so their prose is
# not scanned. They are flagged only when evidence carries a truthy override key. A failing or pending
# Mechanical Verification `mechanical_verify` receipt *blocked* the PR (possibly for gate_loosening), so it is one too.
_NON_ENACTING_DECISIONS = frozenset({"start", "spawn_design", "spawn_implement", "spawn_build", "spawn_verify"})
# `evidence.decision_kind` of a `POST /v2/trail/decisions` note / correction: it records, never enacts. Honoured only
# when the stored decision code is that same kind, so a mislabelled override row is still audited.
_NON_ENACTING_KINDS = frozenset({"note", "correction"})
_BASE_KEYS = ("ts", "workstream", "repo_slug", "phase", "card_id", "actor", "decision", "result")


class _Resolver(NamedTuple):
    ts: Any
    seq: Any
    scope: tuple[str, Optional[str]]
    pr_number: Optional[int]
    repo_slug: str
    result: str
    target: Optional[tuple[str, Any]]
    base_branch: Optional[str]
    archived_cards: frozenset[str]
    archived_prs: frozenset[int]


def phase_family(phase: Any) -> str:
    """``verify-diff`` / ``verify:blackbox`` / ``verify_panel`` all belong to ``verify``."""
    return re.split(r"[-:_./ ]", str(phase or "").strip().lower(), maxsplit=1)[0]


def _is_nullish(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict, tuple)) and len(value) == 0)


def _is_non_enacting(decision: str, result: str) -> bool:
    return (
        decision in _NON_ENACTING_DECISIONS
        or result == "refused"
        or (decision == "verify_panel_consensus" and result == "reject")
        or (decision in MECHANICAL_VERIFY_DECISIONS and result in ("fail", "pending"))
    )


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "none", "null")
    return bool(value)


def _override_keys(evidence: Mapping[str, Any]) -> list[str]:
    """Gate-loosening tokens named by a truthy top-level evidence *key* (an explicit override)."""
    keys = {norm_token_text(str(k)) for k, v in evidence.items() if _truthy_flag(v)}
    return [t for t in GATE_LOOSENING_TOKENS if norm_token_text(t) in keys]


def _evidence_pr_number(evidence: Any) -> Optional[int]:
    """Positive numbered ``change_id`` / ``pr_number`` from ``evidence`` or ``evidence["gate"]``; ``None`` otherwise."""
    if not isinstance(evidence, Mapping):
        return None
    raw_gate = evidence.get("gate")
    gate: Mapping[str, Any] = raw_gate if isinstance(raw_gate, Mapping) else {}
    for value in (evidence.get("change_id"), evidence.get("pr_number"), gate.get("change_id"), gate.get("pr_number")):
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str):
            # Evidence is arbitrary logged JSON: accept only short ASCII decimals so
            # Unicode digits ('²') or overlong strings can never raise inside int().
            text = value.strip()
            if not (text.isascii() and text.isdigit() and len(text) <= 18):
                continue
            try:
                number = int(text)
            except ValueError:
                continue
            if number > 0:
                return number
    return None


_ARCHIVING_RESULTS: Mapping[str, tuple[str, ...]] = {
    "archive_workstream": ("archived",),
    "close_change": CLOSE_CHANGE_REASONS,
    "close_pr": CLOSE_CHANGE_REASONS,  # historical read-only pre-rename name
}
# A partial-archive ``error`` / ``refused`` row resolves only the cards it lists as durably archived, never its PRs.
_PARTIAL_ARCHIVE_RESULTS = ("error", "refused")


def _archived_scope(decision: Any, result: Any, evidence: Any) -> tuple[frozenset[str], frozenset[int]]:
    """Cards / numbered Changes an ``archive_workstream`` / ``close_change`` row explicitly lists in its evidence.

    A successful row covers its listed cards and PRs; a partial-archive ``error`` / ``refused`` row only its
    listed cards.
    """
    decision_s, result_l = str(decision or "").strip(), str(result or "").strip().lower()
    partial = decision_s in _ARCHIVING_RESULTS and result_l in _PARTIAL_ARCHIVE_RESULTS
    if not (partial or result_l in _ARCHIVING_RESULTS.get(decision_s, ())) or not isinstance(evidence, Mapping):
        return frozenset(), frozenset()
    cards, prs = evidence.get("archived_card_ids"), canonical_or_legacy(evidence, "change_ids", "pr_numbers")
    return (
        frozenset(c for c in cards if isinstance(c, str) and c.strip()) if isinstance(cards, list) else frozenset(),
        frozenset(
            n for n in prs if isinstance(n, int) and not isinstance(n, bool) and n > 0
        ) if isinstance(prs, list) and not partial else frozenset(),
    )


def _target_identity(evidence: Any) -> Optional[tuple[str, Any]]:
    """Exact target of a row: ``("pr", n)`` for a non-bool positive int ``change_id`` / ``pr_number``, else
    ``("branch", name)`` for a ``branch`` (or a local branch ``change_id``)."""
    if not isinstance(evidence, Mapping):
        return None
    for key in ("change_id", "pr_number"):
        number = evidence.get(key)
        if type(number) is int and number > 0:
            return ("pr", number)
    branch = evidence.get("branch")
    if not (isinstance(branch, str) and branch.strip()):
        branch = evidence.get("change_id")
    if isinstance(branch, str) and branch.strip():
        return ("branch", branch)
    return None


def _base_branch(evidence: Any) -> Optional[str]:
    value = evidence.get("base_branch") if isinstance(evidence, Mapping) else None
    return value if isinstance(value, str) and value.strip() else None


def _resolver(raw: sqlite3.Row) -> _Resolver:
    evidence = row_to_dict(raw)["evidence"]
    cards, prs = _archived_scope(raw["decision"], raw["result"], evidence)
    return _Resolver(
        raw["ts"], raw["_seq"], _audit_scope(raw), _evidence_pr_number(evidence), str(raw["repo_slug"] or ""),
        str(raw["result"] or "").strip().lower(), _target_identity(evidence), _base_branch(evidence), cards, prs,
    )


def _audit_scope(row: Any) -> tuple[str, Optional[str]]:
    """``(workstream, card_id)``; a row without a card is scoped to its whole workstream (``card_id=None``)."""
    return (str(row_workstream(row) or ""), str(row["card_id"] or "") or None)


def _empty_audit(filters: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "clean": True,
        "inspected": 0,
        "active_inspected": 0,
        "counts": {kind: 0 for kind in AUDIT_FINDING_KINDS},
        "findings": [],
        "filters": filters,
    }


def _finding(kind: str, head: dict[str, Any], message: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, **head, "message": message, **extra}


def _missing_evidence_finding(
    row: dict[str, Any], evidence: Mapping[str, Any], head: dict[str, Any]
) -> Optional[dict[str, Any]]:
    gaps = []
    if not str(row["why"] or "").strip():
        gaps.append("blank why")
    if not evidence or all(_is_nullish(v) for v in evidence.values()):
        gaps.append("empty evidence")
    if not gaps:
        return None
    return _finding("missing_evidence", head, "Decision has " + " and ".join(gaps) + ".", gaps=gaps)


def _weak_evidence_finding(
    decision_l: str, family: str, evidence: Mapping[str, Any], head: dict[str, Any]
) -> Optional[dict[str, Any]]:
    override = any(tok in decision_l for tok in _OVERRIDE_DECISION_TOKENS)
    if not (family in _HIGH_STAKES_PHASES or override):
        return None
    if any(not _is_nullish(evidence.get(k)) for k in _ARTIFACT_KEYS):
        return None
    why_stakes = "override/countersign decision" if override else f"high-stakes phase '{family}'"
    return _finding(
        "weak_evidence",
        head,
        f"{why_stakes.capitalize()} cites no verifiable artifact "
        f"(expected one of: {', '.join(_ARTIFACT_KEYS)}).",
    )


def _same_target(row: dict[str, Any], evidence: Any, r: _Resolver) -> bool:
    """Whether ``r`` resolves exactly the ``fail`` row's target (same repo, PR or branch + base branch)."""
    if r.result not in _FAIL_RESOLVING_RESULTS or r.repo_slug != str(row["repo_slug"] or ""):
        return False
    target = _target_identity(evidence)
    if target is None:
        # No target to match: only a later row on the very same card closes it.
        card = _audit_scope(row)[1]
        return card is not None and r.scope[1] == card
    if r.target != target:
        return False
    if target[0] == "pr":
        return True
    base = _base_branch(evidence)
    return base is None or r.base_branch is None or r.base_branch == base


def _scope_resolves(row: dict[str, Any], evidence: Any, r: _Resolver) -> bool:
    scope = _audit_scope(row)
    if r.result in _PARTIAL_ARCHIVE_RESULTS:
        return scope[1] is not None and scope[1] in r.archived_cards
    pr_number = _evidence_pr_number(evidence)
    return (
        scope[1] is None
        or r.scope[1] == scope[1]
        or scope[1] in r.archived_cards
        # A PR outlives its cards: a later merge/rebase card resolving (or an archive listing) the same PR closes it.
        or (pr_number is not None and (r.pr_number == pr_number or pr_number in r.archived_prs))
    )


def _escalation_closed(raw: sqlite3.Row, row: dict[str, Any], evidence: Any, resolvers: list[_Resolver]) -> bool:
    workstream = _audit_scope(row)[0]
    matches = _same_target if str(row["result"] or "").strip().lower() == "fail" else _scope_resolves
    return any(
        (r.ts, r.seq) > (raw["ts"], raw["_seq"]) and r.scope[0] == workstream and matches(row, evidence, r)
        for r in resolvers
    )


def _unclosed_escalation_finding(
    raw: sqlite3.Row,
    row: dict[str, Any],
    evidence: Any,
    family: str,
    result_l: str,
    resolvers: list[_Resolver],
    head: dict[str, Any],
) -> Optional[dict[str, Any]]:
    if not (family == "escape" or result_l in _ESCALATION_RESULTS) or result_l in _RESOLVING_RESULTS:
        return None
    if _escalation_closed(raw, row, evidence, resolvers):
        return None
    scope = _audit_scope(row)
    what = "escape row" if family == "escape" else f"result '{result_l}'"
    return _finding(
        "unclosed_escalation",
        head,
        f"Unresolved {what}: no later {'/'.join(sorted(_RESOLVING_RESULTS))} row for "
        f"{'card ' + scope[1] if scope[1] else 'workstream ' + (scope[0] or '(none)')}.",
    )


def _receipt_gate_check_exempt(evidence: Mapping[str, Any], decision_l: str, result_l: str) -> bool:
    """A Mechanical Verification receipt's structured ``gate_loosening`` check result is not an override when it found no
    loosening, or when the receipt failed / is pending (it *blocked* the PR). A boolean or scalar value, or a
    passing receipt whose check reports anything but ``loosened: False``, is still audited as a loosening."""
    check = evidence.get("gate_loosening")
    return (
        decision_l.strip() in MECHANICAL_VERIFY_DECISIONS
        and isinstance(check, dict)
        and (check.get("loosened") is False or result_l in ("fail", "pending"))
    )


def _gate_loosening_tokens(row: dict[str, Any], evidence: Mapping[str, Any], decision_l: str, result_l: str) -> list[str]:
    if _receipt_gate_check_exempt(evidence, decision_l, result_l):
        evidence = {k: v for k, v in evidence.items() if k != "gate_loosening"}
    if _is_non_enacting(decision_l.strip(), result_l):
        return _override_keys(evidence)
    # False/None evidence values record that a gate was *not* loosened; leave them out.
    asserted = {k: v for k, v in evidence.items() if v is not None and v is not False}
    haystack = norm_token_text(
        " ".join(
            [str(row["decision"] or ""), str(row["why"] or ""), str(row["result"] or ""),
             json.dumps(asserted, sort_keys=True, default=str)]
        )
    )
    return [t for t in GATE_LOOSENING_TOKENS if norm_token_text(t) in haystack]


def _gate_loosening_finding(
    row: dict[str, Any], evidence: Mapping[str, Any], decision_l: str, result_l: str, head: dict[str, Any]
) -> Optional[dict[str, Any]]:
    tokens = _gate_loosening_tokens(row, evidence, decision_l, result_l)
    if not tokens:
        return None
    return _finding(
        "gate_loosening",
        head,
        f"Gate-loosening signal ({', '.join(tokens)}): confirm spec.md authorization and a countersign.",
        tokens=tokens,
    )


def is_non_enacting_kind(decision: Any, evidence: Any) -> bool:
    """A `note` / `correction` row of `POST /v2/trail/decisions`: its ``evidence.decision_kind`` names its own code."""
    kind = evidence.get("decision_kind") if isinstance(evidence, Mapping) else None
    return isinstance(kind, str) and kind in _NON_ENACTING_KINDS and str(decision or "").strip().lower() == kind


def _row_findings(raw: sqlite3.Row, resolvers: list[_Resolver]) -> list[dict[str, Any]]:
    """Every finding for one active row, in `AUDIT_FINDING_KINDS` check order (none for a non-enacting kind)."""
    row = row_to_dict(raw)
    evidence = row["evidence"]
    if is_non_enacting_kind(row["decision"], evidence):
        return []
    decision_l = str(row["decision"] or "").lower()
    result_l = str(row["result"] or "").strip().lower()
    family = phase_family(row["phase"])
    head = {"decision_id": row["id"], **{k: row[k] for k in _BASE_KEYS}}
    candidates = [
        _missing_evidence_finding(row, evidence, head),
        _weak_evidence_finding(decision_l, family, evidence, head),
        _unclosed_escalation_finding(raw, row, evidence, family, result_l, resolvers, head),
        _gate_loosening_finding(row, evidence, decision_l, result_l, head),
    ]
    return [f for f in candidates if f is not None]


def audit_trail_evidence(
    *,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Audit every matching active decision for evidence gaps before a human handoff.

    Strictly read-only: an absent `trail.db` yields a clean empty result and is not created; an
    existing path that is not a readable regular file (directory, dangling symlink) fails closed
    with ``ok=False, clean=False`` and an ``error``.
    Superseded rows are skipped (their correction is audited instead). Findings:

    - ``missing_evidence``: blank ``why`` or empty / all-null ``evidence``.
    - ``weak_evidence``: a ``verify`` / ``escape`` / ``retro`` / ``merge`` / ``publish`` row, or an override /
      countersign decision, whose evidence names no verifiable artifact (`_ARTIFACT_KEYS`).
    - ``unclosed_escalation``: an ``escape`` row or an escalating ``result`` with no later active
      resolving row in the same scope (``(workstream, card_id)``, or the workstream when no card is set).
      A row whose evidence names a numbered ``change_id`` / ``pr_number`` (or its ``gate.`` form) is also closed by
      a later resolving row in the same workstream for the same Change, whichever card logged it. A later
      ``archive_workstream`` ``archived`` row in the same workstream also closes rows whose card is listed in
      its ``evidence.archived_card_ids`` or whose Change is listed in its ``evidence.change_ids``; a partial-archive
      ``archive_workstream`` / ``close_change`` ``error`` or ``refused`` row closes only rows whose card it lists. A ``fail`` row
      is closed only by a later ``pass`` / ``merged`` / ``published`` row in the same workstream and repo for the
      exact same target (integer ``change_id`` / ``pr_number``, or ``branch`` plus matching ``base_branch``); without a
      target, only by one on the same card.
    - ``gate_loosening``: a gate-loosening token in ``decision``/``why``/``result``/``evidence``.
      Non-enacting rows (``start`` / ``spawn_*`` dispatches, ``refused`` results, rejecting
      ``verify_panel_consensus``, failing / pending ``mechanical_verify`` receipts) are flagged only for a
      truthy override key in ``evidence``. A ``mechanical_verify`` receipt's structured ``gate_loosening``
      check object is exempt only when it reports ``loosened: False`` or the receipt failed / is pending.

    A ``note`` / ``correction`` row whose ``evidence.decision_kind`` equals its decision code (`is_non_enacting_kind`)
    yields no finding; legacy rows without that key are audited as above.

    Resolution rows are looked up across every phase, so ``--phase verify`` still sees a later
    ``merged`` row. Returns ``{ok, clean, inspected, active_inspected, counts, findings, filters}``.
    """
    filters = {
        "workstream": workstream or None,
        "repo": repo or None,
        "phase": phase or None,
        "card_id": card_id or None,
    }
    path = resolve_db_path(db_path)

    def _unreadable(reason: str) -> dict[str, Any]:
        return {**_empty_audit(filters), "ok": False, "clean": False, "error": f"trail.db unreadable: {reason}"}

    # Only genuine absence is clean-empty; an existing directory, dangling symlink, special file,
    # or stat failure must fail closed so a misconfigured store is never certified clean.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return _empty_audit(filters)
    except OSError as exc:
        return _unreadable(f"{path}: {exc}")
    try:
        st = os.stat(path)
    except OSError as exc:
        return _unreadable(f"{path}: {exc}")
    if not stat.S_ISREG(st.st_mode):
        return _unreadable(f"{path} is not a regular file")
    seams = facade()
    try:
        with closing(seams._open_trail_ro(path)) as conn:
            conn.execute(f"PRAGMA busy_timeout={seams._BUSY_TIMEOUT_MS}")
            return audit_trail_on_conn(conn, workstream=workstream, repo=repo, phase=phase, card_id=card_id)
    except (sqlite3.Error, OSError) as exc:
        return _unreadable(str(exc))


def _active_resolvers(conn: sqlite3.Connection, superseded: set[Any]) -> list[_Resolver]:
    marks = ", ".join("?" for _ in _RESOLVING_RESULTS)
    archive_marks = ", ".join("?" for _ in _ARCHIVING_RESULTS)
    partial_marks = ", ".join("?" for _ in _PARTIAL_ARCHIVE_RESULTS)
    return [
        _resolver(r)
        for r in conn.execute(
            f"SELECT rowid AS _seq, * FROM decisions"
            f" WHERE lower(trim(result)) IN ({marks})"
            f" OR (trim(decision) IN ({archive_marks}) AND lower(trim(result)) IN ({partial_marks}))",
            [*sorted(_RESOLVING_RESULTS), *sorted(_ARCHIVING_RESULTS), *_PARTIAL_ARCHIVE_RESULTS],
        ).fetchall()
        if r["id"] not in superseded
    ]


def audit_trail_on_conn(
    conn: sqlite3.Connection,
    *,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
) -> dict[str, Any]:
    """`audit_trail_evidence` over the caller's open read-only ``conn``: its rows, supersession set and resolvers
    are read inside one `read_trail_snapshot` (joining the caller's snapshot when one is already open).

    Raises ``sqlite3.Error`` on an unreadable store; the path-validating wrapper maps it to ``ok=False``.
    """
    filters = {
        "workstream": workstream or None,
        "repo": repo or None,
        "phase": phase or None,
        "card_id": card_id or None,
    }
    with read_trail_snapshot(conn):
        where_sql, params = filter_sql(workstream=workstream, repo=repo, phase=phase, card_id=card_id, since=None,
                                       workstream_col=workstream_column(conn, "decisions"))
        rows = conn.execute(
            f"SELECT rowid AS _seq, * FROM decisions{where_sql} ORDER BY ts ASC, rowid ASC", params
        ).fetchall()
        superseded = {
            r[0] for r in conn.execute("SELECT supersedes_id FROM decisions WHERE supersedes_id IS NOT NULL")
        }
        resolvers = _active_resolvers(conn, superseded)

    findings: list[dict[str, Any]] = []
    active = 0
    for raw in rows:
        if raw["id"] in superseded:
            continue
        active += 1
        findings.extend(_row_findings(raw, resolvers))

    counts = {kind: sum(1 for f in findings if f["kind"] == kind) for kind in AUDIT_FINDING_KINDS}
    return {
        "ok": True,
        "clean": not findings,
        "inspected": len(rows),
        "active_inspected": active,
        "counts": counts,
        "findings": findings,
        "filters": filters,
    }
