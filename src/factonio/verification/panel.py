"""Pure panel consensus, Card stamps, targets and specialist run evidence.

Built-in checks and their rosters come from review_record, never from Card state.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Mapping, NamedTuple, Optional

from ..foundation.validators import FULL_SHA_LOWER_PATTERN, FULL_SHA_RE, validate_unit_slug
from ..foundation.vocabulary import (
    ARENA_TARGETS, BEHAVIOR_CHECK_MODE_FULL as BEHAVIOR_CHECK_MODE_FULL,
    BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY as BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
    INACTIVE_CARD_STATUSES, INCONCLUSIVE_VERDICTS, PASS_VERDICTS, REJECT_VERDICTS,
    SPECIALIST_PHASE, VERIFY_PHASES, WORKSTREAM_MODES, canonical_glossary_phase,
    contains_holdout_reference, mechanical_check_failed_flags, normalize_card_phase,
)
from .panel_parts.stamps import (
    ARENA_ROLES as _ARENA_ROLES, ARENA_TAG_RE as _ARENA_TAG_RE,
    card_header_block as _card_header_block, classify_phase,
    has_pr_metadata as _has_pr_metadata, known_vendor as _known_vendor,
    MODE_HEADING_HINT as _MODE_HEADING_HINT,
    MODE_HEADINGS as _MODE_HEADINGS,
    MODE_LINE_RE as _MODE_LINE_RE, PANEL_MODEL_RE as _PANEL_MODEL_RE, parse_json_list as parse_json_list,
    panel_roster as panel_roster, panel_shortfall as _panel_shortfall, PanelRoster as PanelRoster,
    recorded_lane_ids as recorded_lane_ids,
    parse_panel_tag as parse_panel_tag, parse_specialist_stamp as _parse_specialist_stamp,
    REPO_LINE_RE as _REPO_LINE_RE, REPORT_LINE_RE as _REPORT_LINE_RE,
    UNIT_BARE_RE as _UNIT_BARE_RE, UNIT_STAMP_RE as _UNIT_STAMP_RE,
)
from .panel_parts.consensus import (
    collect_lane_evidence as _collect_lane_evidence,
    lane_label as _lane_label, panel_consensus as _panel_consensus,
    panel_disagreement as _panel_disagreement, require_expected_lanes as _require_expected_lanes,
    require_whole_roster as _require_whole_roster,
    text_or_none as text_or_none,
)
from .panel_parts.refs import (
    card_status as _card_status, check_unit_retry_budget as check_unit_retry_budget,
    agreed_change as _agreed_change, closure as _closure,
    extract_pr_ref as extract_pr_ref, identity_claims as _identity_claims, of_repository as _of_repository,
    recorded_change as recorded_change,
    parse_json_dict, parse_json_object_or_none as parse_json_object_or_none,
    pr_ref_from_text as pr_ref_from_text,
)


# Orchestrator-written stamp of an unpublished local-branch verification target (spawn_verification_pair).
_LOCAL_TARGET_RE = re.compile(
    r"^- Local branch target: `([^`\n]+)` \(base=`([^`\n]+)`, head=`(" + FULL_SHA_LOWER_PATTERN + r")`\)$", re.MULTILINE
)


def _metadata_verdict(runs: list[dict[str, Any]]) -> Optional[str]:
    last = runs[-1] if runs else {}
    raw = last.get("metadata")
    if isinstance(raw, str) and '"verdict"' not in raw and "\\u" not in raw:  # no `verdict` key decodes from it
        return None
    verdict = str(parse_json_dict(raw).get("verdict") or "").strip().lower()
    if verdict in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return verdict or None


def non_review_verdict(phase: str, runs: list[dict[str, Any]]) -> Optional[str]:
    """Only Cards outside the built-in review have display verdicts in run metadata."""
    return None if canonical_glossary_phase(phase) in VERIFY_PHASES else _metadata_verdict(runs)


def specialist_verdict(runs: list[dict[str, Any]]) -> Optional[str]:
    """Specialist runs alone retain the fail-closed outcome fallback. Never infer pass."""
    verdict = _metadata_verdict(runs)
    if verdict:
        return verdict
    outcome = str((runs[-1] if runs else {}).get("outcome") or "").strip().lower()
    if outcome == "changes_requested":
        return "reject"
    if outcome in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return None


def specialist_verdict_run(runs: Any) -> tuple[Optional[str], Optional[dict[str, Any]], list[dict[str, Any]]]:
    """Newest specialist report, else newest decisive outcome, together with the run history."""
    listed = [dict(r) for r in (runs if isinstance(runs, (list, tuple)) else []) if isinstance(r, Mapping)]
    for strip_outcome in (True, False):
        for index in reversed(range(len(listed))):
            run = listed[index]
            verdict = specialist_verdict([{**run, "outcome": None} if strip_outcome else run])
            if verdict:
                return verdict, run, listed
    return None, None, listed


def parse_arena_tag(body: Any) -> Optional[dict[str, Optional[str]]]:
    """Parse the ``- Arena: `ar_...` (role=..., target=..., [slot=...,] vendor=..., model=...)`` card header stamp."""
    text = _card_header_block(body)
    m = _ARENA_TAG_RE.search(text)
    if not m:
        return None
    model = _PANEL_MODEL_RE.match(text, m.end())
    tag = {
        "arena_id": m.group(1),
        "role": m.group(2) if m.group(2) in _ARENA_ROLES else None,
        "target": m.group(3) if m.group(3) in ARENA_TARGETS else None,
        "slot": m.group(4),
        "vendor": m.group(5),
        "model": model.group(1) if model else None,
    }
    # Card bodies are free text: fail closed on any stamp field that names holdout.
    return {k: None if v is None or contains_holdout_reference(v) else v for k, v in tag.items()}


def parse_workstream_mode(task: Mapping[str, Any], runs: Optional[list[dict[str, Any]]] = None, *,
                          header: Optional[str] = None) -> Optional[dict[str, Any]]:
    """``{mode, report_path}`` stamped on a workstream card, or ``None`` for cards without mode data.

    Sources, in order: the first ``- Workstream Mode:`` / ``- Mode:`` header line, the ``[define] [investigate]`` title tag, then a
    mode contract heading anywhere in the body. ``report_path`` is only set for ``investigate``: the header's
    ``- Investigation report path:`` line, else the latest run's ``metadata.report_path``. A caller that already cut
    the body's `card_header_block` passes it as ``header``.
    """
    body = str(task.get("body") or "")
    header = _card_header_block(body) if header is None else header
    mode: Optional[str] = None
    # A `^`-anchored MULTILINE search tries every line start; the literal test skips stamp-less headers in one scan.
    m = _MODE_LINE_RE.search(header) if "Mode: `" in header else None
    if m and m.group(1) in WORKSTREAM_MODES:
        mode = m.group(1)
    elif "[define] [investigate]" in str(task.get("title") or "").lower():
        mode = "investigate"
    elif _MODE_HEADING_HINT in body:
        lines = {line.rstrip() for line in body.splitlines()}
        mode = next((k for heading, k in _MODE_HEADINGS if heading in lines), None)
    if mode is None:
        return None
    report_path: Optional[str] = None
    if mode == "investigate":
        rm = _REPORT_LINE_RE.search(header)
        if rm:
            report_path = rm.group(1).strip()
        elif runs:
            meta_path = parse_json_dict(runs[-1].get("metadata")).get("report_path")
            report_path = meta_path.strip() if isinstance(meta_path, str) and meta_path.strip() else None
    return {"mode": mode, "report_path": report_path}


def _unit_or_none(raw: str) -> Optional[str]:
    try:
        return validate_unit_slug(raw)
    except ValueError:
        return None


def unit_slug_anywhere(text: Any) -> Optional[str]:
    """The single valid `Unit` slug of every ``- Unit:`` line anywhere in ``text``, or ``None``.

    Fail closed: ``None`` for a non-string, no stamp, any stamp that fails `validate_unit_slug`
    (malformed, control characters, Information Barrier reference) or two stamps naming different Units.
    Card generation uses this to refuse any stray stamp; reading a card uses `parse_unit_slug`.
    """
    if not isinstance(text, str) or "- Unit: " not in text:  # both stamp patterns start with it
        return None
    raws = [m.group(1) for regex in (_UNIT_STAMP_RE, _UNIT_BARE_RE) for m in regex.finditer(text)]
    slugs = {_unit_or_none(raw) for raw in raws}
    if len(slugs) != 1 or None in slugs:
        return None
    return slugs.pop()


def parse_unit_slug(body: Any) -> Optional[str]:
    """The `Unit` slug stamped in a card body's trusted header (``- Unit: `<slug>```), or ``None``.

    Only `_card_header_block` is read, so a ``- Unit:`` line in free text below it never counts; the header
    itself fails closed like `unit_slug_anywhere`.
    """
    return unit_slug_anywhere(_card_header_block(body))


def verdict_bucket(verdict: Optional[str]) -> Optional[str]:
    """Bucket a lane verdict; any unrecognized completed verdict is `inconclusive` (never a pass)."""
    if verdict is None:
        return None
    norm = str(verdict).strip().lower()
    if not norm:
        return None
    if norm in REJECT_VERDICTS:
        return "reject"
    if norm in PASS_VERDICTS:
        return "pass"
    return "inconclusive"


def _normalize_panel_lane(raw: Any) -> dict[str, Any]:
    """Shallow copy of one panel lane with normalized ``verdict``/``bucket``/``complete``/``label``."""
    lane = dict(raw or {})
    verdict = lane.get("verdict")
    verdict = str(verdict).strip().lower() if verdict is not None and str(verdict).strip() else None
    status = str(lane.get("status") or "").strip().lower()
    lane.update({
        "verdict": verdict,
        "bucket": verdict_bucket(verdict),
        "complete": status == "done" and verdict is not None,
        "label": _lane_label(lane),
    })
    return lane


def _lane_role(lane: Mapping[str, Any]) -> Optional[str]:
    phase = lane.get("phase")
    return canonical_glossary_phase(phase) if isinstance(phase, str) else None


def aggregate_panel_verdicts(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    """Fail-closed consensus over high-rigor verification panel lanes.

    Each lane is a dict with ``status``, ``verdict``, ``vendor`` and ``phase`` (plus optional
    ``task_id``, ``model``, ``findings``, ``disclosed_limits``). Rules, in order: any reject-family
    verdict -> ``reject``; any inconclusive -> ``inconclusive``; any lane not done or without a
    verdict -> ``pending``; Code Checks over >= 2 distinct known vendors plus a Behavior Check (of any
    vendor) -> ``pass``; otherwise ``inconclusive`` (degenerate, `panel_shortfall`). Only ``pass`` sets
    ``merge_allowed``. ``vendors`` reports every lane's known vendor, not only the Code Checks'.
    """
    norm_lanes: list[dict[str, Any]] = []
    buckets: dict[str, list[str]] = {"pass": [], "reject": [], "inconclusive": [], "pending": []}
    findings: list[dict[str, Any]] = []
    limits: list[dict[str, Any]] = []
    vendors: list[str] = []
    for raw in lanes or []:
        lane = _normalize_panel_lane(raw)
        norm_lanes.append(lane)
        vendor = _known_vendor(lane.get("vendor"))
        if vendor and vendor not in vendors:
            vendors.append(vendor)
        bucket = lane["bucket"]
        decided = bucket is not None and (lane["complete"] or bucket != "pass")
        buckets[bucket if decided else "pending"].append(lane["label"])
        _collect_lane_evidence(lane, findings, limits)

    consensus, reason = _panel_consensus(
        norm_lanes, buckets, vendors, _panel_shortfall((_lane_role(lane), lane.get("vendor")) for lane in norm_lanes))
    has_disagreement, disagreement_summary = _panel_disagreement(norm_lanes, buckets)

    return {
        "consensus": consensus,
        "merge_allowed": consensus == "pass",
        "reason": reason,
        "lane_count": len(norm_lanes),
        "completed_count": sum(1 for lane in norm_lanes if lane["complete"]),
        "vendors": sorted(vendors),
        "distinct_vendor_count": len(vendors),
        "verdicts": buckets,
        "has_disagreement": has_disagreement,
        "disagreement_summary": disagreement_summary,
        "findings": findings,
        "disclosed_limits": limits,
        "lanes": norm_lanes,
    }


def local_target_from_body(body: Any) -> Optional[dict[str, Any]]:
    text = _card_header_block(body)
    m = _LOCAL_TARGET_RE.search(text) if "- Local branch target: `" in text else None  # see parse_workstream_mode
    if not m:
        return None
    repo = _REPO_LINE_RE.search(text)
    return {
        "repo": repo.group(1) if repo else None,
        "branch": m.group(1),
        "base_branch": m.group(2),
        "head_sha": m.group(3),
        "source": "card",
    }


def local_target_from_metadata(meta: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    if _has_pr_metadata(meta):
        return None
    branch, sha = meta.get("branch"), meta.get("head_sha")
    if not (isinstance(branch, str) and branch.strip() and isinstance(sha, str)):
        return None
    sha = sha.strip().lower()
    if not FULL_SHA_RE.fullmatch(sha) or any(c.isspace() or c == "`" for c in branch.strip()):
        return None
    base = meta.get("base_branch")
    repo = meta.get("repo")
    target: dict[str, Any] = {
        "repo": str(repo) if isinstance(repo, str) and repo.strip() else None,
        "branch": branch.strip(),
        "base_branch": base.strip() if isinstance(base, str) and base.strip() else None,
        "head_sha": sha,
        "source": "metadata",
    }
    # Prefill for the Desktop Publish PR confirmation; present only as a clean, barrier-safe string.
    for key in ("pr_title", "pr_body"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip() and not contains_holdout_reference(value):
            target[key] = value
    return target


def extract_local_target(task: dict[str, Any], runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Unpublished local-branch target (``repo``, ``branch``, ``base_branch``, ``head_sha``) or ``None``.

    The orchestrator-written ``Local branch target:`` card stamp wins over worker-reported metadata;
    metadata (latest run first) counts only with a full commit SHA and no PR reference, e.g. a
    ``publish_policy: ask`` Implementation card's completion handoff. Scanning stops at the newest
    run that published a PR, so an earlier unpublished run's handoff never reads as current.
    """
    stamped = local_target_from_body(task.get("body"))
    if stamped is not None:
        return stamped
    for run in reversed(runs):
        meta = parse_json_dict(run.get("metadata"))
        if _has_pr_metadata(meta):
            return None
        found = local_target_from_metadata(meta)
        if found is not None:
            return found
    return None


def card_targets(task: dict[str, Any], runs: list[dict[str, Any]], *, header: Optional[str] = None
                 ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """``(pr, local_target)``; at most one is set.

    Only trusted records count: a mention in the title, the body or the result is never a target, and records that
    are incomplete, contradict each other or name another repository than the ``- Repository:`` stamp give none.

    A stamped local card has no PR, even if its branch name looks like ``a/b#1``. A review card takes its target from
    its generated stamp (`identity_claims`) before any worker-reported metadata, and a Verification card's ``branch`` /
    ``head_sha`` metadata never turns it into a local-branch lane. Otherwise the newest run carrying a structured
    target (PR or local handoff) wins, then the Card's own identity fields. A caller that already cut the body's
    `card_header_block` passes it as ``header``.
    """
    if "handoff" in task:
        result = task["handoff"]
        if not result:
            return None, None
        if result["change_id"] is not None:
            return {"repo": task["repo"], "number": result["change_id"], "url": None}, None
        return None, {"repo": task["repo"], "branch": result["branch"], "base_branch": result["base"], "head_sha": result["head"]}
    text = _card_header_block(task.get("body") if header is None else header)
    stamped = local_target_from_body(text)
    if stamped is not None:
        return None, stamped
    phase, repos = classify_phase_from_card(task), _REPO_LINE_RE.findall(text)
    claims = _identity_claims(task, phase, text)
    if phase in VERIFY_PHASES or (phase == SPECIALIST_PHASE and claims):
        return _of_repository(_agreed_change(claims) if claims else recorded_change(runs), repos), None
    for run in reversed(runs):
        meta = parse_json_dict(run.get("metadata"))
        if _has_pr_metadata(meta):
            return _of_repository(recorded_change(runs), repos), None
        local = local_target_from_metadata(meta)
        if local is not None:
            return None, local
    return _of_repository(_agreed_change(claims), repos), None


def summarize_panel(
    panel_id: str, lanes: list[dict[str, Any]], *, expected_lane_ids: Optional[list[str]] = None,
    roster: Optional[PanelRoster] = None,
) -> dict[str, Any]:
    """`aggregate_panel_verdicts` plus panel identity (workstream, PR) derived from its lanes.

    ``expected_lane_ids`` (every task id spawned for the panel, when known) makes the summary fail
    closed if any spawned lane is absent, so a panel can never shrink into a passing subset. The recorded
    ``roster`` supplies those ids by default and fails it closed too when it is not whole (`PanelRoster.problem`).
    """
    agg = aggregate_panel_verdicts(lanes)
    expected = expected_lane_ids or (list(roster.lane_ids) if roster is not None else None)
    missing = _require_expected_lanes(agg, lanes, expected) if expected else []
    if roster is not None and roster.problem is not None:
        _require_whole_roster(agg, roster.problem)
    first = lanes[0] if lanes else {}
    return {
        "panel_id": panel_id,
        "workstream": first.get("workstream"),
        "pr": next((lane.get("pr") for lane in lanes if lane.get("pr")), None),
        "local_target": next((lane.get("local_target") for lane in lanes if lane.get("local_target")), None),
        "unit": next((lane.get("unit") for lane in lanes if lane.get("unit") is not None), None),
        "created_at": min((lane.get("created_at") or 0 for lane in lanes), default=None),
        "seq": max((lane.get("seq") or 0 for lane in lanes), default=0),
        **agg,
        "expected_lane_count": len(set(expected)) if expected else None,
        "missing_lane_ids": missing,
    }


def valid_mechanical_checks_receipt(receipt: Any) -> bool:
    """A clean, passing Mechanical Checks receipt (`harness.run_mechanical_checks` `mechanical_checks_result`).

    Fail closed: a mapping with ``ran is True`` and ``ok is True``, every boolean sub-flag (`mechanical_check_failed_flags`)
    exactly ``True``, no ``False`` / ``None`` value, and no holdout reference in any key or value."""
    if not isinstance(receipt, Mapping) or receipt.get("ran") is not True or receipt.get("ok") is not True:
        return False
    if mechanical_check_failed_flags(receipt) or any(v is False or v is None for v in receipt.values()):
        return False
    return not contains_holdout_reference(json.dumps(receipt, sort_keys=True, default=str))


class BuildCharge(NamedTuple):
    """Why one counted Build Card does or does not cost a Retry, and the Verify Cards that decided it."""

    reason: Literal["first_build", "round_passed", "selected_findings", "rejected", "no_pass"]
    check_ids: tuple[str, ...] = ()

    @property
    def retries(self) -> int:
        return int(self.reason not in ("first_build", "round_passed"))


def specialist_rejection(checks: list[Mapping[str, Any]], runs: Mapping[Any, Any]) -> BuildCharge | None:
    """Only a required specialist's rejection can charge from a run."""
    for card in checks:
        if (_parse_specialist_stamp(card.get("body")) or {}).get("role") != "required":
            continue
        _, _, listed = specialist_verdict_run(runs.get(card["id"]))
        if any(verdict_bucket(specialist_verdict([run])) == "reject" for run in listed):
            return BuildCharge("rejected", (str(card["id"]),))
    return None


def classify_phase_from_card(card: Mapping[str, Any]) -> str:
    """A card's canonical phase: its own valid ``phase`` field (canonical or legacy), else `classify_phase`."""
    phase = card.get("phase")
    if isinstance(phase, str):
        try:
            return normalize_card_phase(phase)
        except ValueError:
            pass
    return classify_phase(dict(card))


def _investigation_closed(cards: list[Mapping[str, Any]], report_exists: Any) -> bool:
    defines = [c for c in cards if classify_phase_from_card(c) == "define" and _card_status(c) not in ("archived", "cancelled")]
    return bool(defines) and all(_card_status(c) == "done" for c in defines) and report_exists is True


def evaluate_workstream_closure(
    mode: Optional[str],
    cards: Any,
    units: Mapping[str | None, Any],
    *,
    report_exists: bool = False,
) -> dict[str, Any]:
    """Cards supply scheduling state and investigation completion, never delivery evidence."""
    rows = [c for c in (cards if isinstance(cards, (list, tuple)) else []) if isinstance(c, Mapping)]
    active = sum(1 for c in rows if _card_status(c) not in INACTIVE_CARD_STATUSES)
    if mode == "investigate":
        closed = active == 0 and _investigation_closed(rows, report_exists)
        return _closure(closed, "investigation_complete", units_total=0, merged_units=0, active=active)
    merged_units = sum(receipt is not None for receipt in units.values())
    closed = bool(units) and merged_units == len(units) and active == 0
    return _closure(closed, "all_units_merged", units_total=len(units), merged_units=merged_units, active=active)
