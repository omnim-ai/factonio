"""Read-only verification projections over Hermes `kanban.db` (Pure Core: vocabulary, validators, store, trail).

Card phase classification, verification panel / arena / workstream-mode stamp parsing, card targets
and verdicts, fail-closed panel consensus, and local-branch verification status. `metrics` and
`orchestrator` re-export these names unchanged.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional

# `open_kanban_ro` / `query_decisions` are passed in at call time so `mock.patch("factonio.verification.<name>")`
# reaches the thin `store_kanban` / `trail` query shells.
from ..foundation.store_kanban import (
    load_runs_by_task as load_runs_by_task,
    open_kanban_ro as open_kanban_ro,
    query_local_verify_cards as query_local_verify_cards,
    query_panel_tasks as query_panel_tasks,
)
from ..trail import (
    query_decisions as _trail_query_decisions,
    query_decisions as query_decisions,
    query_decisions_by_name_safe as query_decisions_by_name_safe,
    query_decisions_safe as query_decisions_safe,
)
from ..foundation.validators import FULL_SHA_LOWER_PATTERN, FULL_SHA_RE, validate_unit_slug
from ..foundation.vocabulary import (
    ARENA_TARGETS,
    BEHAVIOR_CHECK_MODE_FULL as BEHAVIOR_CHECK_MODE_FULL,  # public re-export (orchestrator, metrics)
    BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    INACTIVE_CARD_STATUSES,
    INCONCLUSIVE_VERDICTS,
    PASS_VERDICTS,
    REJECT_VERDICTS,
    VERIFY_PHASES,
    WORKER_PROFILE,
    WORKSTREAM_MODES,
    canonical_glossary_phase,
    canonical_or_legacy,
    contains_holdout_reference,
    mechanical_check_failed_flags,
    normalize_card_phase,
)

# A Change target keeps its complete repository path (`owner/repo` or a GitLab `group/subgroup/.../repo`); a
# `path#N` / `path!N` reference starts a token, so it never matches the tail of a longer path. It is only searched
# before a token's first `://`, so it never matches inside a URL's path, query or fragment either.
_PR_REF_RE = re.compile(r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)[#!]([1-9][0-9]{0,17})(?![0-9])")
# Structured `published_pr` / `pr_url` values must be exactly one GitHub PR or GitLab MR URL (fullmatch).
_PR_URL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,17})"),
    re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/-/merge_requests/([1-9][0-9]{0,17})"),
)
# Free text is scanned token by token: a whitespace-delimited token, or a markdown link `[label](target)` that
# starts one. Only a token / link target that, once its outer wrappers are stripped, is exactly one PR URL counts,
# so a PR URL embedded in another URL's path or query string never does.
_TEXT_TOKEN_RE = re.compile(r"(?<!\S)[(<{\"'`*_~]*\[[^\]\n]*\]\(([^\s()]+)\)|\S+")
_TOKEN_WRAPPERS = "()<>[]{}\"'`*_~.,;:!?"

# Panel identity (id, rigor, vendor) is parsed independently of the free-form display `model=` label,
# so no label content can make a lane vanish from aggregation.
_PANEL_TAG_RE = re.compile(r"Verification panel: `(vp_[a-z0-9]+)` \(rigor=`([^`\n]+)`, vendor=`([^`\n]+)`")
_PANEL_MODEL_RE = re.compile(r", model=`([^\n]*)`\)")
# Arena identity is parsed independently of the free-form `model=` tail (see `_PANEL_TAG_RE`).
_ARENA_TAG_RE = re.compile(
    r"- Arena: `(ar_[0-9a-f]{6,32})` \(role=`([^`\n]+)`, target=`([^`\n]+)`(?:, slot=`([^`\n]+)`)?, vendor=`([^`\n]+)`"
)
_ARENA_ROLES: tuple[str, ...] = ("candidate", "judge")
# Generated cards stamp both the canonical ``- Workstream Mode:`` field and the ``- Mode:`` line; either parses.
_MODE_LINE_RE = re.compile(r"^- (?:Workstream )?Mode: `([a-z]+)`$", re.MULTILINE)
_REPORT_LINE_RE = re.compile(r"^- Investigation report path: `([^`\n]+)`$", re.MULTILINE)
# Mode contract headings stamped by `orchestrator.mode_contract_section` (incl. skip_define cards).
_MODE_HEADINGS: tuple[tuple[str, str], ...] = (
    ("## Investigation Contract (read-only)", "investigate"),
    ("## Refactor Contract (behavior preservation)", "refactor"),
    ("## Behavior-Preservation Contract (refactor)", "refactor"),
    ("## Performance Contract (benchmark-checklist)", "perf"),
)
# Orchestrator-written stamp of an unpublished local-branch verification target (spawn_verification_pair).
_LOCAL_TARGET_RE = re.compile(
    r"^- Local branch target: `([^`\n]+)` \(base=`([^`\n]+)`, head=`(" + FULL_SHA_LOWER_PATTERN + r")`\)$", re.MULTILINE
)
_REPO_LINE_RE = re.compile(r"^- Repository: `([^`\n]+)`", re.MULTILINE)
# `Unit` stamps: the orchestrator-written backticked line, or a strict single-token line (no prose).
_UNIT_STAMP_RE = re.compile(r"^- Unit: `([^`\n]*)`[ \t\r]*$", re.MULTILINE)
_UNIT_BARE_RE = re.compile(r"^- Unit: ([^\s`]+)[ \t\r]*$", re.MULTILINE)
# Any level-2 Markdown heading line, however indented and whether `##` is followed by spaces, a tab or nothing.
_SECTION_HEADING_RE = re.compile(r"^[ \t]*##(?:[ \t]|$)", re.MULTILINE)
# Free-text sections a card body may carry; a body that opens with one has no trusted header at all.
_UNTRUSTED_HEADING_RE = re.compile(
    r"[ \t]*##[ \t]+(?:Request|Unit|Brief|Description|Problem|Instructions|Prior Institutional Memory)", re.IGNORECASE
)
# Evidence keys naming a spawned Code Check / Behavior Check card: canonical first, then legacy.
_CODE_TASK_KEYS: tuple[str, ...] = ("verify_code_task_id", "verify_diff_task_id")
_BEHAVIOR_TASK_KEYS: tuple[str, ...] = ("verify_behavior_task_id", "verify_blackbox_task_id")
_BEHAVIOR_CARD_KEYS: tuple[str, ...] = (*_BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")


def text_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _metadata_verdict(runs: list[dict[str, Any]]) -> Optional[str]:
    last = runs[-1] if runs else {}
    verdict = str(parse_json_dict(last.get("metadata")).get("verdict") or "").strip().lower()
    if verdict in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return verdict or None


def explicit_verify_verdict(runs: list[dict[str, Any]]) -> Optional[str]:
    """Explicit verify verdict: `metadata.verdict`, else a fail-closed run outcome, else `None`.

    Never infers `pass`; high-rigor panel lanes use this directly so a done card without a
    recorded verdict stays pending and cannot unlock a merge.
    """
    verdict = _metadata_verdict(runs)
    if verdict:
        return verdict
    outcome = str((runs[-1] if runs else {}).get("outcome") or "").strip().lower()
    if outcome == "changes_requested":
        return "reject"
    if outcome in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return None


def card_verdict(phase: str, status: str, runs: list[dict[str, Any]]) -> Optional[str]:
    """Resolve a card's verdict: explicit `metadata.verdict` first, then verify-phase fallbacks.

    `inconclusive` (from metadata or run outcome) is returned as-is and never defaults to `pass`;
    `pass` is only inferred for a done verify card that recorded no verdict at all (legacy
    display/metrics behavior; panel consensus uses `explicit_verify_verdict` instead).
    """
    if canonical_glossary_phase(phase) not in VERIFY_PHASES:
        return _metadata_verdict(runs)
    verdict = explicit_verify_verdict(runs)
    if verdict:
        return verdict
    return "pass" if status == "done" else None


def parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except ValueError:
            pass
    return []


def parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _card_header_block(body: Any) -> str:
    """The orchestrator-written card header: everything before the first ``##`` heading after the leading one.

    Card stamps live in this header; free text (``## Request``, ``## Unit``, ``## Brief``, ...) follows it, so
    stamp parsers read only the header and untrusted prose can never forge a stamp. A body that opens with
    such a free-text heading has no header, and non-strings read as ``""`` too. CRLF and bare CR line endings
    are normalized to LF first, so a ``##\\r\\n`` heading ends the header exactly like ``##\\n``.
    """
    if not isinstance(body, str):
        return ""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    if _UNTRUSTED_HEADING_RE.match(text):
        return ""
    cut = next((m.start() for m in _SECTION_HEADING_RE.finditer(text) if m.start() > 0), len(text))
    return text[:cut]


def parse_panel_tag(body: Any) -> Optional[dict[str, Any]]:
    """Parse the ``- Verification panel: `vp_...` (rigor=..., vendor=..., model=...)`` card header stamp."""
    text = _card_header_block(body)
    m = _PANEL_TAG_RE.search(text)
    if not m:
        return None
    model = _PANEL_MODEL_RE.match(text, m.end())
    return {
        "panel_id": m.group(1),
        "rigor": m.group(2),
        "vendor": m.group(3),
        "model": model.group(1) if model else None,
    }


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


def parse_workstream_mode(task: Mapping[str, Any], runs: Optional[list[dict[str, Any]]] = None) -> Optional[dict[str, Any]]:
    """``{mode, report_path}`` stamped on a workstream card, or ``None`` for cards without mode data.

    Sources, in order: the first ``- Workstream Mode:`` / ``- Mode:`` header line, the ``[define] [investigate]`` title tag, then a
    mode contract heading anywhere in the body. ``report_path`` is only set for ``investigate``: the header's
    ``- Investigation report path:`` line, else the latest run's ``metadata.report_path``.
    """
    body = str(task.get("body") or "")
    header = _card_header_block(body)
    mode: Optional[str] = None
    m = _MODE_LINE_RE.search(header)
    if m and m.group(1) in WORKSTREAM_MODES:
        mode = m.group(1)
    elif "[define] [investigate]" in str(task.get("title") or "").lower():
        mode = "investigate"
    else:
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
    if not isinstance(text, str):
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


def _known_vendor(vendor: Any) -> Optional[str]:
    text = str(vendor or "").strip().lower()
    return text if text and text not in ("unknown", "none") else None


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


def _lane_label(lane: dict[str, Any]) -> str:
    phase = str(lane.get("phase") or "lane")
    vendor = lane.get("vendor") or "unknown"
    task_id = lane.get("task_id")
    return f"{phase}/{vendor}" + (f" ({task_id})" if task_id else "")


_EVIDENCE_TEXT_KEYS = ("issue", "title", "message", "summary", "description", "repro")
_EVIDENCE_MAX_ITEMS = 4
_EVIDENCE_MAX_CHARS = 160


def _evidence_text(item: Any) -> Optional[str]:
    """One-line human-readable excerpt of a finding / disclosed limit (dict or string)."""
    if isinstance(item, dict):
        text = next((str(item[k]) for k in _EVIDENCE_TEXT_KEYS if text_or_none(item.get(k))), None)
        if text is None:
            text = json.dumps(item, sort_keys=True, default=str) if item else None
    else:
        text = str(item) if item is not None else None
    text = " ".join((text or "").split())
    if not text:
        return None
    return text if len(text) <= _EVIDENCE_MAX_CHARS else text[: _EVIDENCE_MAX_CHARS - 3].rstrip() + "..."


def _lane_items(lane: dict[str, Any], key: str) -> list[Any]:
    items = lane.get(key)
    if isinstance(items, (list, tuple)):
        return list(items)
    return [items] if items else []


def _dissent_evidence(lanes: list[dict[str, Any]]) -> str:
    """Bounded excerpts of findings / disclosed limits from non-pass (reject, inconclusive) lanes."""
    excerpts: list[str] = []
    for lane in lanes:
        if lane.get("bucket") not in ("reject", "inconclusive"):
            continue
        for key, kind in (("findings", "finding"), ("disclosed_limits", "limit")):
            for item in _lane_items(lane, key):
                text = _evidence_text(item)
                if text:
                    excerpts.append(f"[{lane['label']}] {kind}: {text}")
    shown = excerpts[:_EVIDENCE_MAX_ITEMS]
    extra = len(excerpts) - len(shown)
    return "; ".join(shown) + (f" (+{extra} more)" if extra > 0 else "")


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


def _collect_lane_evidence(
    lane: dict[str, Any], findings: list[dict[str, Any]], limits: list[dict[str, Any]]
) -> None:
    for key, sink in (("findings", findings), ("disclosed_limits", limits)):
        for item in _lane_items(lane, key):
            sink.append({"lane": lane["label"], "vendor": lane.get("vendor"), "phase": lane.get("phase"), "item": item})


def _panel_consensus(
    norm_lanes: list[dict[str, Any]], buckets: dict[str, list[str]], vendors: list[str]
) -> tuple[str, str]:
    """Precedence mirrors ``panel_consensus.qnt``: reject > inconclusive > pending > pass > degenerate."""
    if buckets["reject"]:
        return "reject", f"{len(buckets['reject'])} lane(s) rejected"
    if buckets["inconclusive"]:
        return "inconclusive", f"{len(buckets['inconclusive'])} lane(s) inconclusive"
    if any(not lane["complete"] for lane in norm_lanes):
        return "pending", f"{len(buckets['pending'])} lane(s) still pending"
    if len(norm_lanes) >= 2 and len(vendors) >= 2:
        return "pass", f"all {len(norm_lanes)} lanes passed across {len(vendors)} vendor families"
    return "inconclusive", (
        f"degenerate panel: {len(norm_lanes)} lane(s) across {len(vendors)} known vendor famil"
        f"{'y' if len(vendors) == 1 else 'ies'}; a pass needs >= 2 lanes and >= 2 vendors"
    )


def _panel_disagreement(
    norm_lanes: list[dict[str, Any]], buckets: dict[str, list[str]]
) -> tuple[bool, Optional[str]]:
    decided = [b for b in ("pass", "reject", "inconclusive") if buckets[b]]
    if len(decided) <= 1:
        return False, None
    parts = [f"{b}: {', '.join(buckets[b])}" for b in decided]
    summary = "Panel lanes disagree -- " + "; ".join(parts)
    evidence = _dissent_evidence(norm_lanes)
    if evidence:
        summary += ". Dissenting evidence: " + evidence
    if buckets["pending"]:
        summary += f" ({len(buckets['pending'])} lane(s) still pending)"
    return True, summary + "."


def aggregate_panel_verdicts(lanes: list[dict[str, Any]]) -> dict[str, Any]:
    """Fail-closed consensus over high-rigor verification panel lanes.

    Each lane is a dict with ``status``, ``verdict`` and ``vendor`` (plus optional ``task_id``,
    ``phase``, ``model``, ``findings``, ``disclosed_limits``). Rules, in order: any reject-family
    verdict -> ``reject``; any inconclusive -> ``inconclusive``; any lane not done or without a
    verdict -> ``pending``; >= 2 lanes over >= 2 distinct known vendors -> ``pass``; otherwise
    ``inconclusive`` (degenerate single-vendor panel). Only ``pass`` sets ``merge_allowed``.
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

    consensus, reason = _panel_consensus(norm_lanes, buckets, vendors)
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
    m = _LOCAL_TARGET_RE.search(text)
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


def _has_pr_metadata(meta: Mapping[str, Any]) -> bool:
    return bool(meta.get("pr_number") or meta.get("published_pr") or meta.get("pr_url"))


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


def card_targets(task: dict[str, Any], runs: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """``(pr, local_target)``; at most one is set.

    A stamped local card has no PR, even if its branch name looks like ``a/b#1``. Verification cards
    only ever take their target from the orchestrator stamp: worker-reported ``branch`` / ``head_sha``
    metadata on a PR-target lane must never turn it into a local-branch lane. Otherwise the newest run
    carrying a structured target (PR or local handoff) wins; free-text ``owner/repo#N`` mentions in the
    title/body/result (e.g. ``- GitHub Issue:`` or ``- Stack parent PR:`` lines) are only a fallback.
    """
    stamped = local_target_from_body(task.get("body"))
    if stamped is not None:
        return None, stamped
    if classify_phase(task) in VERIFY_PHASES:
        return extract_pr_ref(task, runs), None
    for run in reversed(runs):
        meta = parse_json_dict(run.get("metadata"))
        if _has_pr_metadata(meta):
            return extract_pr_ref(task, runs), None
        local = local_target_from_metadata(meta)
        if local is not None:
            return None, local
    return pr_ref_from_text(task), None


def panel_lane(task: dict[str, Any], runs: list[dict[str, Any]], tag: dict[str, str]) -> dict[str, Any]:
    phase = classify_phase(task)
    status = str(task.get("status") or "")
    meta = parse_json_dict(runs[-1].get("metadata")) if runs else {}
    pr, local = card_targets(task, runs)
    return {
        "task_id": task.get("id"),
        "title": task.get("title"),
        "phase": phase,
        "status": status,
        "verdict": explicit_verify_verdict(runs) if phase in VERIFY_PHASES else None,
        "vendor": tag["vendor"],
        "model": tag["model"],
        "workstream": task.get("workstream"),
        "pr": pr,
        "local_target": local,
        "findings": meta.get("findings") if isinstance(meta.get("findings"), list) else [],
        "disclosed_limits": meta.get("disclosed_limits") if isinstance(meta.get("disclosed_limits"), list) else [],
        "created_at": task.get("created_at"),
        "seq": task.get("seq"),
        "unit": parse_unit_slug(task.get("body")),
    }


def _require_expected_lanes(agg: dict[str, Any], lanes: list[dict[str, Any]], expected: list[str]) -> list[str]:
    """Fail closed when spawned lanes are absent from ``lanes`` (missing card or unparseable stamp)."""
    observed = {str(lane.get("task_id")) for lane in lanes if lane.get("task_id")}
    missing = [tid for tid in dict.fromkeys(str(t) for t in expected if t) if tid not in observed]
    if not missing:
        return missing
    note = (
        f"{len(missing)} of {len(set(expected))} spawned panel lane(s) missing or unparseable: "
        f"{', '.join(missing)}; the panel cannot pass without every lane"
    )
    if agg["consensus"] != "reject":
        agg["consensus"] = "inconclusive"
        agg["reason"] = note
    agg["merge_allowed"] = False
    prior = agg.get("disagreement_summary")
    agg["disagreement_summary"] = f"{prior} {note}." if prior else f"{note}."
    for tid in missing:
        agg["disclosed_limits"].append(
            {"lane": tid, "vendor": None, "phase": None, "item": f"Expected panel lane {tid} missing or unparseable"}
        )
    return missing


def summarize_panel(
    panel_id: str, lanes: list[dict[str, Any]], *, expected_lane_ids: Optional[list[str]] = None
) -> dict[str, Any]:
    """`aggregate_panel_verdicts` plus panel identity (workstream, PR) derived from its lanes.

    ``expected_lane_ids`` (every task id spawned for the panel, when known) makes the summary fail
    closed if any spawned lane is absent, so a panel can never shrink into a passing subset.
    """
    agg = aggregate_panel_verdicts(lanes)
    missing = _require_expected_lanes(agg, lanes, expected_lane_ids) if expected_lane_ids else []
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
        "expected_lane_count": len(set(expected_lane_ids)) if expected_lane_ids else None,
        "missing_lane_ids": missing,
    }


def _lane_matches_filters(lane: dict[str, Any], *, pr_number: Optional[int], branch: Optional[str]) -> bool:
    if pr_number is not None and int((lane.get("pr") or {}).get("number") or -1) != int(pr_number):
        return False
    if branch is None:
        return True
    local = lane.get("local_target") or {}
    return lane.get("pr") is None and local.get("source") == "card" and local.get("branch") == branch


def load_panel_lanes(
    db_path: Path,
    *,
    panel_ids: Optional[list[str]] = None,
    workstream: Optional[str] = None,
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    assignee: str = WORKER_PROFILE,
) -> dict[str, list[dict[str, Any]]]:
    """Read panel verification cards from `kanban.db` (read-only), grouped by ``panel_id``.

    ``pr_number`` keeps only PR-target lanes for that PR; ``branch`` only local-branch-target lanes
    for that branch.
    """
    tasks, runs_by_task = query_panel_tasks(
        db_path, assignee=assignee, workstream=workstream, panel_ids=panel_ids, open_ro=open_kanban_ro
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    wanted = set(panel_ids or [])
    for task in tasks:
        tag = parse_panel_tag(task.get("body"))
        if tag is None or (wanted and tag["panel_id"] not in wanted):
            continue
        lane = panel_lane(task, runs_by_task.get(task["id"], []), tag)
        if _lane_matches_filters(lane, pr_number=pr_number, branch=branch):
            grouped.setdefault(tag["panel_id"], []).append(lane)
    return grouped


_KANBAN_UNAVAILABLE = {
    "missing": "kanban.db not found: no local verification recorded.",
    "unreadable": "kanban.db unreadable: local verification cannot be confirmed.",
}


def _status_result(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "verified": False,
        "mode": "none",
        "consensus": "none",
        "reason": "",
        "panel_id": None,
        "base_branch": None,
        "lanes": [],
    }
    base.update(fields)
    return base


def _match_local_verify_cards(
    tasks: list[dict[str, Any]],
    runs_by_task: dict[Any, list[dict[str, Any]]],
    *,
    branch: str,
    sha: str,
    repo_key: str,
) -> list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]]:
    matched: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]] = []
    for task in tasks:
        phase = classify_phase(task)
        local = local_target_from_body(task.get("body"))
        if phase not in VERIFY_PHASES or local is None:
            continue
        if local["branch"] != branch or local["head_sha"] != sha or str(local.get("repo") or "").lower() != repo_key:
            continue
        runs = runs_by_task.get(task["id"], [])
        tag = parse_panel_tag(task.get("body"))
        lane = {
            "task_id": task["id"],
            "phase": phase,
            "status": str(task.get("status") or ""),
            "verdict": explicit_verify_verdict(runs),
            "panel_id": tag["panel_id"] if tag else None,
            "vendor": tag["vendor"] if tag else None,
        }
        matched.append((task, runs, {**lane, "_base": local["base_branch"]}))
    return matched


def _apply_panel_status(
    out: dict[str, Any],
    panels: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]],
    *,
    blockers: list[dict[str, Any]],
    blocker_note: str,
    sha: str,
    trail_db: Optional[Path],
) -> None:
    def _recency(pid: str) -> tuple[float, int]:
        return max((float(t.get("created_at") or 0), int(t.get("seq") or 0)) for t, _ in panels[pid])

    pid = max(panels, key=_recency)
    panel_lanes = [panel_lane(t, r, parse_panel_tag(t.get("body")) or {}) for t, r in panels[pid]]
    expected = expected_panel_lane_ids(pid, panel_lanes, db_path=trail_db)
    summary = summarize_panel(pid, panel_lanes, expected_lane_ids=expected)
    out.update(mode="panel", panel_id=pid, consensus=str(summary["consensus"]))
    if expected is None:
        out["reason"] = f"Panel {pid} has no recorded lane roster (spawn_verify); it cannot be confirmed complete."
    elif summary["consensus"] != "pass" or summary.get("merge_allowed") is not True or summary["missing_lane_ids"]:
        out["reason"] = f"Panel {pid} consensus is {summary['consensus']}: {summary.get('reason') or 'not passing'}"
    elif blockers:
        out["reason"] = blocker_note
    else:
        out.update(verified=True, reason=f"Panel {pid} passed with every expected lane at {sha}.")


def valid_mechanical_checks_receipt(receipt: Any) -> bool:
    """A clean, passing Mechanical Checks receipt (`harness.run_mechanical_checks` `mechanical_checks_result`).

    Fail closed: a mapping with ``ran is True`` and ``ok is True``, every boolean sub-flag (`mechanical_check_failed_flags`)
    exactly ``True``, no ``False`` / ``None`` value, and no holdout reference in any key or value."""
    if not isinstance(receipt, Mapping) or receipt.get("ran") is not True or receipt.get("ok") is not True:
        return False
    if mechanical_check_failed_flags(receipt) or any(v is False or v is None for v in receipt.values()):
        return False
    return not contains_holdout_reference(json.dumps(receipt, sort_keys=True, default=str))


def _evidence_id(ev: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    """First non-``None`` evidence value among ``keys`` (canonical keys listed before legacy ones)."""
    return next((ev[key] for key in keys if ev.get(key) is not None), None)


def _mechanical_checks_row_matches(ev: Mapping[str, Any], *, branch: str, base_branch: str, sha: str) -> bool:
    return (_evidence_id(ev, _BEHAVIOR_CARD_KEYS) is None
            and (ev.get("branch"), ev.get("base_branch"), ev.get("head_sha")) == (branch, base_branch, sha))


def _spawn_verify_rows(
    workstream: Optional[str], db_path: Optional[Path], *, include_superseded: Optional[bool] = None
) -> Optional[list[dict[str, Any]]]:
    """Every ``spawn_verify`` row of ``workstream`` (unwindowed, so >500 newer verify rows never hide it); ``None``
    when `trail.db` is unreadable. A patched ``query_decisions`` seam keeps receiving the generic query."""
    if query_decisions is _trail_query_decisions:
        return query_decisions_by_name_safe("spawn_verify", workstream=workstream or None, phase="verify",
                                            include_superseded=include_superseded, db_path=db_path)
    return query_decisions_safe(workstream=workstream or None, phase="verify", limit=500, db_path=db_path,
                                include_superseded=include_superseded, query_fn=query_decisions)


def _mechanical_only_status(
    standard: list[dict[str, Any]],
    *,
    branch: str,
    base_branch: str,
    sha: str,
    workstream: Optional[str],
    trail_db: Optional[Path],
) -> str:
    """``pass`` / ``failed`` / ``none`` for the zero-LLM Mechanical Checks recorded on `spawn_verify` (read-only).

    Only the newest non-superseded ``mechanical_only`` (or historical ``layer_a_deterministic``) row naming one of ``standard``'s ``verify-code`` cards
    counts. It passes only with no Black-Box card ids, the exact ``(branch, base_branch, head_sha)`` target and a
    `valid_mechanical_checks_receipt`; any mismatch or malformed receipt is ``failed`` (fail closed)."""
    code_ids = {str(c["task_id"]) for c in standard if c["phase"] == "verify-code"}
    rows = _spawn_verify_rows(workstream, trail_db, include_superseded=False)
    if rows is None:
        return "none"
    for row in rows:
        ev = row.get("evidence") or {}
        if row.get("decision") != "spawn_verify" or ev.get("blackbox_mode") not in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY:
            continue
        if str(_evidence_id(ev, _CODE_TASK_KEYS)) not in code_ids:
            continue
        target_ok = _mechanical_checks_row_matches(ev, branch=branch, base_branch=base_branch, sha=sha)
        receipt = canonical_or_legacy(ev, "mechanical_checks_receipt", "layer_a_receipt")
        return "pass" if target_ok and valid_mechanical_checks_receipt(receipt) else "failed"
    return "none"


def _phase_passed(cards: list[dict[str, Any]], phase: str) -> bool:
    return any(c["phase"] == phase and c["status"] == "done" and c["verdict"] == "pass" for c in cards)


def _apply_standard_status(
    out: dict[str, Any],
    standard: list[dict[str, Any]],
    *,
    blockers: list[dict[str, Any]],
    blocker_note: str,
    sha: str,
    mechanical_checks: str,
) -> None:
    """Standard-pair decision: blockers refuse; passing Mechanical Checks (``mechanical_checks``) stand in for the
    missing Behavior Check card, failed ones refuse; otherwise every card must be a done explicit pass."""
    out["mode"] = "standard"
    if blockers:
        rejected = any(verdict_bucket(b["verdict"]) == "reject" for b in blockers)
        out.update(consensus="reject" if rejected else "inconclusive", reason=blocker_note)
        return
    if mechanical_checks != "none":
        out["blackbox_mode"] = BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY
    if mechanical_checks == "failed":
        out.update(consensus="pending", reason="Mechanical Checks receipt is missing, malformed, "
                   "mismatched or not passing: the target cannot be verified without a Black-Box card.")
        return
    code_ok = _phase_passed(standard, "verify-code")
    behavior_ok = mechanical_checks == "pass" or _phase_passed(standard, "verify-behavior")
    all_ok = all(c["status"] == "done" and c["verdict"] == "pass" for c in standard)
    if code_ok and behavior_ok and all_ok:
        behavior_label = "Mechanical Checks" if mechanical_checks == "pass" else "verify-behavior"
        out.update(verified=True, consensus="pass", reason=f"verify-code and {behavior_label} passed at {sha}.")
        return
    missing = [p for p, ok in (("verify-code", code_ok), ("verify-behavior", behavior_ok)) if not ok]
    detail = f"missing a done explicit pass for {', '.join(missing)}" if missing else "a card is not done with an explicit pass"
    out.update(consensus="pending", reason=f"Local verification incomplete: {detail}.")


def _group_panels(
    matched: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]],
) -> dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]]:
    panels: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = {}
    for task, runs, lane in matched:
        if lane["panel_id"]:
            panels.setdefault(lane["panel_id"], []).append((task, runs))
    return panels


def local_branch_verification_status(
    db_path: Path,
    *,
    repo: str,
    branch: str,
    head_sha: str,
    workstream: Optional[str] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Has the exact unpublished ``(repo, branch, head_sha)`` passed local verification? Read-only.

    Only Verification cards carrying the orchestrator-written ``Local branch target:`` stamp for that
    branch and full SHA (and ``- Repository:`` line for ``repo``) count. When a high-rigor panel exists
    its newest round decides: ``summarize_panel`` with the lane roster from ``spawn_verify`` must reach
    ``consensus: pass`` with ``merge_allowed`` and no missing lane (an unknown roster fails closed).
    Otherwise the standard pair needs a ``done`` ``verify-code`` and a ``done`` ``verify-behavior``
    card, every matching card ``done`` with an explicit ``pass`` verdict. Without any ``verify-behavior`` card,
    a ``spawn_verify`` row recording passing Mechanical Checks receipt for that exact target and
    ``verify-code`` card stands in for it (``blackbox_mode: mechanical_only``); a missing, malformed,
    mismatched or failing receipt refuses. Any rejecting or inconclusive standard card at that SHA refuses in
    both modes. Returns ``{verified, mode, consensus, reason, panel_id, base_branch, lanes}`` (plus
    ``blackbox_mode`` for Mechanical Checks only); `kanban.db` is opened ``mode=ro`` and never created.
    """
    sha = head_sha.strip().lower() if isinstance(head_sha, str) else ""
    repo_key = repo.strip().lower() if isinstance(repo, str) else ""
    if not (repo_key and isinstance(branch, str) and branch.strip() and FULL_SHA_RE.fullmatch(sha)):
        return _status_result(reason="Invalid verification target: repo, branch and a full head SHA are required.")
    state, tasks, runs_by_task = query_local_verify_cards(
        Path(db_path), branch=branch, workstream=workstream, open_ro=open_kanban_ro
    )
    if state != "ok":
        return _status_result(reason=_KANBAN_UNAVAILABLE[state])

    matched = _match_local_verify_cards(tasks, runs_by_task, branch=branch, sha=sha, repo_key=repo_key)
    if not matched:
        return _status_result(reason=f"No local verification cards found for {branch} at {sha}.")

    lanes = [{k: v for k, v in lane.items() if k != "_base"} for _, _, lane in matched]
    bases = sorted({lane["_base"] for _, _, lane in matched})
    if len(bases) != 1:
        return _status_result(lanes=lanes, reason=f"Conflicting verified base branches: {', '.join(bases)}.")
    out = _status_result(lanes=lanes, base_branch=bases[0])
    standard = [lane for lane in lanes if not lane["panel_id"]]
    blockers = [lane for lane in standard if verdict_bucket(lane["verdict"]) in ("reject", "inconclusive")]
    blocker_note = (
        f"{len(blockers)} standard verification card(s) rejected or were inconclusive at this SHA: "
        + ", ".join(str(b["task_id"]) for b in blockers)
    ) if blockers else ""

    panels = _group_panels(matched)
    if panels:
        _apply_panel_status(out, panels, blockers=blockers, blocker_note=blocker_note, sha=sha, trail_db=trail_db)
        return out
    has_behavior_card = any(c["phase"] == "verify-behavior" for c in standard)
    mechanical_checks = "none" if has_behavior_card else _mechanical_only_status(
        standard, branch=branch, base_branch=bases[0], sha=sha, workstream=workstream, trail_db=trail_db)
    _apply_standard_status(out, standard, blockers=blockers, blocker_note=blocker_note, sha=sha,
                           mechanical_checks=mechanical_checks)
    return out


# Exact precedence order: skills win over titles; first match wins within each table.
# Historical skills and title prefixes (implement, verify-diff, verify-blackbox) classify into the canonical phases.
_SKILL_PHASE_ORDER: tuple[tuple[str, str], ...] = (
    ("factonio:verify-diff", "verify-code"),
    ("factonio:verify-code", "verify-code"),
    ("factonio:verify-blackbox", "verify-behavior"),
    ("factonio:verify-behavior", "verify-behavior"),
    ("factonio:define", "define"),
    ("factonio:design", "design"),
    ("factonio:implement", "build"),
    ("factonio:build", "build"),
)
_TITLE_PHASE_RULES: tuple[tuple[str, Optional[str], str], ...] = (
    ("[define]", "definition:", "define"),
    ("[design]", "design:", "design"),
    ("[verify:diff]", "diff check", "verify-code"),
    ("[verify:code]", "code check", "verify-code"),
    ("[verify:blackbox]", "black-box", "verify-behavior"),
    ("[verify:behavior]", "behavior check", "verify-behavior"),
    ("[implement]", None, "build"),
    ("[build]", None, "build"),
)


def classify_phase(task: dict[str, Any]) -> str:
    """Classify a Factonio Kanban card into its pipeline phase."""
    skill_set = {s.lower() for s in parse_json_list(task.get("skills"))}
    for skill, phase in _SKILL_PHASE_ORDER:
        if skill in skill_set:
            return phase
    title = str(task.get("title") or "").lower()
    for prefix, needle, phase in _TITLE_PHASE_RULES:
        if title.startswith(prefix) or (needle is not None and needle in title):
            return phase
    return "other"


def _change_target(repo: str, number: int, url: Optional[str]) -> dict[str, Any]:
    """A numbered Change target; ``url`` only when the card carried a real forge URL (never synthesized here, so a
    non-GitHub target never gets a github.com link; shells resolve it through ``ForgeAdapter.change_url``)."""
    return {"repo": repo, "number": number, "change_id": number, "url": url}


def _change_url_target(text: str) -> Optional[dict[str, Any]]:
    for pattern in _PR_URL_RES:
        m = pattern.fullmatch(text)
        if m:
            return _change_target(m.group(1), int(m.group(2)), m.group(0))
    return None


def extract_pr_ref(task: dict[str, Any], runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for r in reversed(runs):
        meta = parse_json_dict(r.get("metadata"))
        pr_url = meta.get("published_pr") or meta.get("pr_url")
        found = _change_url_target(pr_url) if isinstance(pr_url, str) else None
        if found:
            return found
        pr_num = _positive_int(meta.get("pr_number"))
        pr_repo = meta.get("repo")
        if pr_num is not None and pr_repo:
            return _change_target(str(pr_repo), pr_num, None)
    return pr_ref_from_text(task)


def pr_ref_from_text(task: dict[str, Any]) -> Optional[dict[str, Any]]:
    blob = f"{task.get('title') or ''}\n{task.get('body') or ''}\n{task.get('result') or ''}"
    for tok in _TEXT_TOKEN_RE.finditer(blob):
        found = _change_url_target((tok.group(1) or tok.group(0)).strip(_TOKEN_WRAPPERS))
        if found:
            return found
    for word in blob.split():
        m_ref = _PR_REF_RE.search(word.partition("://")[0])
        if m_ref:
            return _change_target(m_ref.group(1), int(m_ref.group(2)), None)
    return None

def expected_panel_lane_ids(
    panel_id: str, lanes: list[dict[str, Any]], *, db_path: Optional[Path] = None
) -> Optional[list[str]]:
    """Every task id ``spawn_verification_pair`` recorded in `trail.db` for ``panel_id``; ``None`` if unknown."""
    workstream = next((lane.get("workstream") for lane in lanes if lane.get("workstream")), None)
    rows = _spawn_verify_rows(workstream, db_path)
    if rows is None:
        return None
    for row in rows:
        ev = row.get("evidence") or {}
        if row.get("decision") != "spawn_verify" or ev.get("panel_id") != panel_id:
            continue
        ids = [
            str(lane[key])
            for lane in ev.get("panel_lanes") or []
            if isinstance(lane, dict)
            for key in (*_CODE_TASK_KEYS, *_BEHAVIOR_TASK_KEYS)
            if lane.get(key)
        ]
        return list(dict.fromkeys(ids)) or None
    return None


# --- Unit, Retry and Workstream closure (pure projections; no new tables) --------------------------


def _positive_int(value: Any) -> Optional[int]:
    return value if type(value) is int and value >= 1 else None


def _run_count(runs_by_task: Mapping[Any, Any], task_id: Any) -> int:
    runs = runs_by_task.get(task_id)
    return len(runs) if isinstance(runs, (list, tuple)) else 0


def _retry_entry(workstream: str, unit: str, card_ids: list[Any], runs: Mapping[Any, Any], limit: Optional[int]) -> dict[str, Any]:
    run_count = sum(_run_count(runs, tid) for tid in card_ids)
    executions = sum(max(_run_count(runs, tid), 1) for tid in card_ids)
    retries = max(0, executions - 1)
    return {
        "workstream": workstream,
        "unit": unit,
        "card_ids": [str(tid) for tid in card_ids],
        "card_count": len(card_ids),
        "run_count": run_count,
        "executions": executions,
        "retries": retries,
        "max_retries": limit,
        "retries_remaining": max(0, limit - retries) if limit is not None else None,
        "budget_exhausted": retries >= limit if limit is not None else None,
    }


def _counted_cards(tasks: Any, runs_by_task: Mapping[Any, Any]) -> list[Mapping[str, Any]]:
    """Mapping tasks with an id, minus cancelled cards that never ran (a card that ran always counts)."""
    out: list[Mapping[str, Any]] = []
    for task in tasks if isinstance(tasks, (list, tuple)) else []:
        if not isinstance(task, Mapping) or task.get("id") is None:
            continue
        if _card_status(task) == "cancelled" and _run_count(runs_by_task, task["id"]) == 0:
            continue
        out.append(task)
    return out


def summarize_unit_retries(
    tasks: Any,
    runs_by_task: Any,
    *,
    max_retries: Optional[int] = None,
) -> dict[str, Any]:
    """Unified `Retry` accounting: ``task_runs`` attempts plus repeat Build cards on one ``(workstream, unit)``.

    Build cards with a valid Unit (a ``unit`` field, else a `parse_unit_slug` stamp) group into one
    Unit per ``(workstream, unit)``; ``executions = sum(max(runs, 1))`` and ``retries = max(0, executions - 1)``, budgeted
    against a
    positive-int ``max_retries`` (else ``None``). ``by_unit`` is keyed by slug when every Unit shares one
    workstream, else by ``(workstream, unit)``. ``by_card`` holds every counted card's own ``max(0, runs - 1)``.
    Cancelled cards that never ran are excluded; ``tasks`` are expected in chronological order.
    """
    runs = runs_by_task if isinstance(runs_by_task, Mapping) else {}
    limit = _positive_int(max_retries)
    groups: dict[tuple[str, str], list[Any]] = {}
    by_card: dict[str, int] = {}
    for task in _counted_cards(tasks, runs):
        by_card[str(task["id"])] = max(0, _run_count(runs, task["id"]) - 1)
        unit = _card_unit(task) if classify_phase_from_card(task) == "build" else None
        if unit is not None:
            groups.setdefault((str(task.get("workstream") or ""), unit), []).append(task["id"])
    single_workstream = len({workstream for workstream, _ in groups}) <= 1
    by_unit: dict[Any, dict[str, Any]] = {
        (unit if single_workstream else (workstream, unit)): _retry_entry(workstream, unit, ids, runs, limit)
        for (workstream, unit), ids in groups.items()
    }
    entries = list(by_unit.values())
    return {
        "max_retries": limit,
        "by_unit": by_unit,
        "by_card": by_card,
        "units_total": len(entries),
        "units_with_retries": sum(1 for e in entries if e["retries"] > 0),
        "total_retries": sum(e["retries"] for e in entries),
        "total_executions": sum(e["executions"] for e in entries),
    }


def check_unit_retry_budget(existing_unit_entry: Optional[Mapping[str, Any]], max_retries: Optional[int]) -> tuple[bool, str]:
    """May another Build card be spawned for a Unit? ``(allowed, reason)``, fail closed.

    No prior entry (or zero executions) is the initial Build: allowed. Otherwise the new card is retry
    number ``executions``; it needs a positive-int ``max_retries`` and ``executions <= max_retries``.
    """
    if existing_unit_entry is None:
        return True, ""
    executions = existing_unit_entry.get("executions") if isinstance(existing_unit_entry, Mapping) else None
    if type(executions) is not int or executions < 0:
        return False, "Unit retry summary is malformed (executions must be a non-negative integer)."
    if executions == 0:
        return True, ""
    limit = _positive_int(max_retries)
    if limit is None:
        return False, (f"Retry budget unknown: max_retries {max_retries!r} is not a positive integer "
                       f"({executions} execution(s) so far).")
    if executions > limit:
        return False, (f"Retry budget exhausted: {executions - 1} of {limit} retries used; "
                       f"another Build would be retry {executions}.")
    return True, ""


def classify_phase_from_card(card: Mapping[str, Any]) -> str:
    """A card's canonical phase: its own valid ``phase`` field (canonical or legacy), else `classify_phase`."""
    phase = card.get("phase")
    if isinstance(phase, str):
        try:
            return normalize_card_phase(phase)
        except ValueError:
            pass
    return classify_phase(dict(card))


def _card_status(card: Mapping[str, Any]) -> str:
    return str(card.get("status") or "").strip().lower()


def _card_unit(card: Mapping[str, Any]) -> Optional[str]:
    if "unit" in card:
        return _unit_or_none(card["unit"]) if isinstance(card["unit"], str) else None
    return parse_unit_slug(card.get("body"))


def _card_pr_key(card: Mapping[str, Any]) -> Optional[tuple[str, int]]:
    pr = card.get("pr")
    number = _positive_int(pr.get("number")) if isinstance(pr, Mapping) else None
    if number is None:
        return None
    repo = pr.get("repo") if isinstance(pr, Mapping) else None
    return (repo.strip().lower() if isinstance(repo, str) else "", number)


def _merged_keys(merged_prs: Any) -> tuple[set[tuple[str, int]], set[int]]:
    keyed: set[tuple[str, int]] = set()
    repo_less: set[int] = set()
    for m in merged_prs if isinstance(merged_prs, (list, tuple)) else []:
        number = _positive_int(m.get("number")) if isinstance(m, Mapping) else None
        if number is None:
            continue
        repo = m.get("repo")
        if repo is None:
            repo_less.add(number)
        elif isinstance(repo, str) and repo.strip():
            keyed.add((repo.strip().lower(), number))
    return keyed, repo_less


def _build_unit_key(card: Mapping[str, Any]) -> tuple[Any, ...]:
    unit = _card_unit(card)
    if unit is not None:
        return ("unit", unit)
    pr = _card_pr_key(card)
    return ("pr", *pr) if pr is not None else ("card", str(card.get("id")))


def _closure(closed: bool, reason: str, *, units_total: int, merged_units: int, active: int) -> dict[str, Any]:
    return {"closed": closed, "reason": reason if closed else None, "units_total": units_total,
            "merged_units": merged_units, "active_cards": active}


def _investigation_closed(cards: list[Mapping[str, Any]], report_exists: Any) -> bool:
    defines = [c for c in cards if classify_phase_from_card(c) == "define" and _card_status(c) not in ("archived", "cancelled")]
    return bool(defines) and all(_card_status(c) == "done" for c in defines) and report_exists is True


def evaluate_workstream_closure(
    mode: Optional[str],
    cards: Any,
    merged_prs: Any,
    *,
    report_exists: bool = False,
) -> dict[str, Any]:
    """Read-only `Workstream` closure: ``{closed, reason, units_total, merged_units, active_cards}``.

    Every card must be inactive (`INACTIVE_CARD_STATUSES`). ``investigate``: >= 1 non-archived Define card,
    all ``done``, and ``report_exists is True`` -> ``investigation_complete``. Delivery: Build cards group
    into Units (stamped ``unit``, else the card's PR, else the card) and every Unit needs a PR in
    ``merged_prs`` (``(repo, number)``, or ``number`` for a repo-less merge) -> ``all_units_merged``.
    Anything else (including malformed input) stays open.
    """
    rows = [c for c in (cards if isinstance(cards, (list, tuple)) else []) if isinstance(c, Mapping)]
    active = sum(1 for c in rows if _card_status(c) not in INACTIVE_CARD_STATUSES)
    if mode == "investigate":
        closed = active == 0 and _investigation_closed(rows, report_exists)
        return _closure(closed, "investigation_complete", units_total=0, merged_units=0, active=active)
    keyed, repo_less = _merged_keys(merged_prs)
    units: dict[tuple[Any, ...], bool] = {}
    for card in rows:
        if classify_phase_from_card(card) != "build" or _card_status(card) in ("archived", "cancelled"):
            continue
        pr = _card_pr_key(card)
        merged = pr is not None and (pr in keyed or pr[1] in repo_less)
        key = _build_unit_key(card)
        units[key] = units.get(key, False) or merged
    merged_units = sum(1 for merged in units.values() if merged)
    closed = bool(units) and merged_units == len(units) and active == 0
    return _closure(closed, "all_units_merged", units_total=len(units), merged_units=merged_units, active=active)
