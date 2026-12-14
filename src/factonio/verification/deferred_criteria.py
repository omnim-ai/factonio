"""Deferred Merge Gate criteria (Pure Core, zero I/O): the closed vocabulary, the fail-closed parser of a Verdict's
``deferred_criteria`` metadata, and the two decisions the shells apply.

A Behavior Check records each acceptance criterion that needs a published Change as ``{"kind", "criterion"}`` in
``deferred_criteria`` instead of judging it. Local verification may then let a later passing round supersede an
earlier deferral-only ``inconclusive`` card (`superseded_card_ids`), and every land path turns the deferral into a
Merge Gate requirement (`deferral_ci_status`).
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional, Sequence

DEFERRED_CRITERIA_KINDS = ("forge_checks", "forge_review")
DEFERRED_CRITERIA_FIELD = "deferred_criteria"
INCONCLUSIVE_CAUSE_FIELD = "inconclusive_cause"
INCONCLUSIVE_CAUSE_DEFERRED = "deferred_criteria"
# Forges whose Merge Gate reports checks and review state at the exact head; a `local` branch has neither.
EVIDENCE_FORGES = ("github", "gitlab")
# Merge Gate blocker categories the forge's review rules fill (threads, review decision, draft, approval gates).
REVIEW_CATEGORIES = ("review_threads", "human_approval")


def _criterion_ok(entry: Any) -> bool:
    if not isinstance(entry, Mapping) or set(entry) != {"kind", "criterion"}:
        return False
    kind, text = entry["kind"], entry["criterion"]
    return kind in DEFERRED_CRITERIA_KINDS and isinstance(text, str) and bool(text.strip()) and "\x00" not in text


def deferred_kinds(metadata: Any) -> Optional[frozenset[str]]:
    """The kinds a Verdict's ``metadata`` defers: an empty set when ``deferred_criteria`` is absent; ``None`` (fail
    closed) when the metadata is not a mapping or the value is not a list of exactly ``{"kind", "criterion"}`` objects
    with a vocabulary ``kind`` and a non-blank, NUL-free ``criterion`` string."""
    if not isinstance(metadata, Mapping):
        return None
    if DEFERRED_CRITERIA_FIELD not in metadata:
        return frozenset()
    raw = metadata[DEFERRED_CRITERIA_FIELD]
    if not isinstance(raw, list) or not all(_criterion_ok(e) for e in raw):
        return None
    return frozenset(e["kind"] for e in raw)


def _created_at(lane: Mapping[str, Any]) -> Optional[float]:
    ts = lane.get("created_at")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
        return None
    return float(ts)


def _behavior_lane(lane: Mapping[str, Any], verdict: str) -> bool:
    """A done standard (non-panel) Behavior Check card with exactly ``verdict``."""
    return (lane.get("phase") == "verify-behavior" and not lane.get("panel_id") and lane.get("status") == "done"
            and lane.get("verdict") == verdict and _created_at(lane) is not None)


def _deferral_only(lane: Mapping[str, Any]) -> Optional[frozenset[str]]:
    """The non-empty kinds of a deferral-only ``inconclusive`` Behavior Check, else ``None``."""
    meta = lane.get("metadata")
    if not _behavior_lane(lane, "inconclusive") or not isinstance(meta, Mapping):
        return None
    if meta.get(INCONCLUSIVE_CAUSE_FIELD) != INCONCLUSIVE_CAUSE_DEFERRED:
        return None
    kinds = deferred_kinds(meta)
    return kinds or None


def superseded_card_ids(lanes: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """Ids of the deferral-only ``inconclusive`` Behavior Checks a later pass supersedes, among the local lanes of one
    ``(repo, branch, head_sha)`` (each ``{task_id, phase, status, verdict, panel_id, base, created_at, metadata}``).

    The earlier card is a done standard Behavior Check with ``verdict: inconclusive``, ``inconclusive_cause:
    "deferred_criteria"`` and a well-formed non-empty deferral; a superseding card is a done standard Behavior Check
    with ``verdict: pass``, strictly newer ``created_at``, the same ``base`` and a well-formed deferral of a superset
    of the earlier kinds. Any other card (a reject, a Code Check, a panel lane, another cause) is never superseded."""
    out: set[str] = set()
    for lane in lanes:
        kinds = _deferral_only(lane)
        if kinds is None:
            continue
        earlier = _created_at(lane) or 0.0  # `_behavior_lane` admits only a finite created_at
        for later in lanes:
            later_kinds = deferred_kinds(later.get("metadata"))
            if (_behavior_lane(later, "pass") and (_created_at(later) or 0.0) > earlier
                    and later.get("base") == lane.get("base") and later_kinds is not None and kinds <= later_kinds):
                out.add(str(lane["task_id"]))
                break
    return frozenset(out)


def _names(checks: Mapping[str, Any], key: str) -> Optional[list[Any]]:
    value = checks.get(key)
    return value if isinstance(value, list) else None


def _succeeded(details: list[Any]) -> bool:
    """Whether a ``check_details`` row reports a genuinely successful check (``status: pass``); the Merge Gate's
    ``checks.passed`` bucket also holds skipped checks, which never evidence ``forge_checks``."""
    return any(isinstance(d, Mapping) and d.get("status") == "pass" for d in details)


def _checks_unmet(checks: Any, details: Any) -> Optional[tuple[str, str]]:
    """``(ci_status, why)`` while ``forge_checks`` is unmet: at least one successful (`_succeeded`) and no failed or
    pending check."""
    if not isinstance(checks, Mapping) or not isinstance(details, list):
        return "failing", "the Merge Gate reports no readable checks"
    passed, failed, pending = (_names(checks, k) for k in ("passed", "failed", "pending"))
    if passed is None or failed is None or pending is None:
        return "failing", "the Merge Gate reports no readable checks"
    if failed:
        return "failing", f"{len(failed)} check(s) failed at the exact head"
    if pending:
        return "pending", f"{len(pending)} check(s) still pending at the exact head"
    if not passed:
        return "pending", "no checks reported yet at the exact head; wait for CI"
    if not _succeeded(details):
        return "failing", "no check succeeded at the exact head (only skipped checks are reported)"
    return None


def _review_unmet(categories: Any) -> Optional[str]:
    if not isinstance(categories, Mapping):
        return "the Merge Gate's review state is unreadable"
    blocked = [c for c in REVIEW_CATEGORIES if not isinstance(categories.get(c, []), list) or categories.get(c)]
    return f"review rules block the exact head ({', '.join(blocked)})" if blocked else None


def deferral_ci_status(
    ci_status: Any, kinds: Optional[frozenset[str]], *, forge: Any, checks: Any, check_details: Any,
    blocker_categories: Any,
) -> tuple[Any, Optional[str]]:
    """``(ci_status fact, why the deferral is unmet or None)`` for landing a Change whose bound Behavior Checks defer
    ``kinds`` (`deferred_kinds` union; ``None``: one is malformed). No deferral keeps ``ci_status`` unchanged. A
    malformed deferral, a forge outside `EVIDENCE_FORGES` or an unmet kind is never ``green``: ``forge_checks`` needs
    no failed or pending check in the Merge Gate's ``checks`` and at least one successful one in its ``check_details``
    (status ``pass``; a skipped check is never evidence); ``forge_review`` needs empty `REVIEW_CATEGORIES` in its
    ``blocker_categories``. A ``ci_status`` that already refuses is kept."""
    if kinds is not None and not kinds:
        return ci_status, None
    if kinds is None:
        status, why = "failing", "a bound Behavior Check's deferred_criteria is malformed; re-verify the exact head"
    elif forge not in EVIDENCE_FORGES:
        status, why = "failing", (f"deferred {', '.join(sorted(kinds))} cannot be evidenced on a local branch; "
                                  "publish the Change to a forge")
    else:
        unmet: list[tuple[str, str]] = []
        if "forge_checks" in kinds and (checks_unmet := _checks_unmet(checks, check_details)) is not None:
            unmet.append((checks_unmet[0], f"forge_checks: {checks_unmet[1]}"))
        if "forge_review" in kinds and (review_unmet := _review_unmet(blocker_categories)) is not None:
            unmet.append(("failing", f"forge_review: {review_unmet}"))
        if not unmet:
            return ci_status, None
        status = "pending" if all(s == "pending" for s, _ in unmet) else "failing"
        why = "deferred criteria unmet: " + "; ".join(w for _, w in unmet)
    return (status if ci_status == "green" else ci_status), why
