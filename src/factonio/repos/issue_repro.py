"""Deterministic evaluation of reproduction runs and `verify-existing-fix` evidence."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..foundation.validators import is_full_sha


MIN_REQUIRED_RUNS = 2


def _validate_required(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_REQUIRED_RUNS:
        raise ValueError(f"{name} must be an integer >= {MIN_REQUIRED_RUNS} (the 2x gate cannot be lowered)")
    return value


def _run_identity(run: Mapping[str, Any], index: int) -> Optional[str]:
    raw = run.get("run_id")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = run.get("env_id")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        raise ValueError(f"run {index} run_id/env_id must be a string or integer")
    text = str(raw).strip()
    return text or None


def _parse_run_reproduced(run: Mapping[str, Any], index: int) -> bool:
    """The run's boolean outcome from `reproduced` and/or `passed` (which must agree)."""
    has_rep, has_pass = "reproduced" in run, "passed" in run
    if not has_rep and not has_pass:
        raise ValueError(f"run {index} needs a boolean 'reproduced' or 'passed'")
    if has_rep and not isinstance(run["reproduced"], bool):
        raise ValueError(f"run {index} 'reproduced' must be a boolean")
    if has_pass and not isinstance(run["passed"], bool):
        raise ValueError(f"run {index} 'passed' must be a boolean")
    if has_rep and has_pass and run["reproduced"] == run["passed"]:
        raise ValueError(f"run {index} has contradictory 'reproduced' and 'passed'")
    return bool(run["reproduced"] if has_rep else not run["passed"])


def _normalize_run_sha(run: Mapping[str, Any]) -> Optional[str]:
    """Lowercased `head_sha` (or `sha`); a non-string is kept as its ``repr`` so it never validates."""
    sha = run.get("head_sha")
    if sha is None:
        sha = run.get("sha")
    if sha is None:
        return None
    sha_text = sha.strip().lower() if isinstance(sha, str) else repr(sha)
    return sha_text or None


def _normalize_run(run: Any, index: int) -> dict[str, Any]:
    """A run is a mapping with a boolean `reproduced` and/or `passed` (scenario passed = not reproduced), a
    boolean `fresh_state` and a `run_id` (or `env_id`). Bare booleans and runs missing `fresh_state` or an
    identity are kept for reporting but never count as independent evidence."""
    if isinstance(run, bool):
        return {"index": index, "reproduced": run, "fresh_state": None, "run_id": None, "head_sha": None}
    if not isinstance(run, Mapping):
        raise ValueError(f"run {index} must be an object with 'reproduced' or 'passed'")
    reproduced = _parse_run_reproduced(run, index)
    fresh: Optional[bool] = None
    if "fresh_state" in run:
        if not isinstance(run["fresh_state"], bool):
            raise ValueError(f"run {index} 'fresh_state' must be a boolean")
        fresh = run["fresh_state"]
    return {
        "index": index,
        "reproduced": reproduced,
        "fresh_state": fresh,
        "run_id": _run_identity(run, index),
        "head_sha": _normalize_run_sha(run),
    }


def _normalize_runs(runs: Any, name: str) -> list[dict[str, Any]]:
    if isinstance(runs, (str, bytes)) or not isinstance(runs, Sequence):
        raise ValueError(f"{name} must be a list")
    return [_normalize_run(r, i) for i, r in enumerate(runs)]


def _run_rejection_reason(run: Mapping[str, Any], seen: set[str]) -> Optional[str]:
    """Why a run is not independent evidence (fresh state + distinct run_id), else None."""
    if run["fresh_state"] is None:
        return "missing_fresh_state"
    if run["fresh_state"] is False:
        return "not_fresh_state"
    if not run["run_id"]:
        return "missing_run_id"
    if run["run_id"] in seen:
        return "duplicate_run_id"
    return None


def _tally_verdict(*, flaky: bool, reproduced: bool, kept: int, required: int) -> str:
    if flaky:
        return "flaky"
    if reproduced:
        return "reproduced"
    if kept < required:
        return "insufficient_runs"
    return "not_reproduced"


def _tally(normalized: list[dict[str, Any]], required: int, pre_rejected: Optional[Mapping[int, str]] = None) -> dict[str, Any]:
    """Count independent runs (explicit `fresh_state: true`, distinct non-blank `run_id`), preserving the
    caller's original run indices in `rejected_runs`."""
    pre = dict(pre_rejected or {})
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for run in normalized:
        reason = pre.get(run["index"])
        if reason is None:
            reason = _run_rejection_reason(run, seen)
        if reason:
            rejected.append({"index": run["index"], "reason": reason})
            continue
        seen.add(run["run_id"])
        kept.append(run)
    yes = sum(1 for r in kept if r["reproduced"])
    no = len(kept) - yes
    flaky = yes > 0 and no > 0
    reproduced = not flaky and yes >= required
    verdict = _tally_verdict(flaky=flaky, reproduced=reproduced, kept=len(kept), required=required)
    return {
        "reproduced": reproduced,
        "flaky": flaky,
        "verdict": verdict,
        "required_passes": required,
        "runs_total": len(normalized),
        "independent_runs": len(kept),
        "reproduced_count": yes,
        "not_reproduced_count": no,
        "rejected_runs": rejected,
    }


def evaluate_reproduction_runs(runs: Sequence[Any], required_passes: int = 2) -> dict[str, Any]:
    """Deterministic N-of-N independent fresh-state reproduction gate (N >= 2, default 2x).

    Only runs with explicit `fresh_state: true` and a distinct non-blank `run_id` count. `reproduced` is true
    only when at least `required_passes` independent runs reproduce and none fail to; any mix of reproduced
    and not-reproduced independent runs is `flaky` (so 1-of-2 is never reproduced).
    """
    required = _validate_required(required_passes, "required_passes")
    return _tally(_normalize_runs(runs, "runs"), required)


def validate_head_sha(value: Any, name: str = "head_sha") -> str:
    sha = value.strip().lower() if isinstance(value, str) else ""
    if not is_full_sha(sha):
        raise ValueError(f"{name} must be a full 40- or 64-character hex commit SHA (abbreviated SHAs and refs are rejected)")
    return sha


def _run_sha_problem(run: Mapping[str, Any]) -> Optional[str]:
    """`missing_head_sha` / `invalid_head_sha` when a run's commit is not a full 40/64-char hex SHA."""
    sha = run["head_sha"]
    if not sha:
        return "missing_head_sha"
    return None if is_full_sha(sha) else "invalid_head_sha"


_FIX_RECOMMENDATIONS = {
    "verified_fix": (
        "Do not write a duplicate fix: the existing PR fixes the bug at its exact head. Route it to "
        "`factonio_spawn_verify` / the merge gate instead."
    ),
    "fix_incomplete": (
        "The existing PR does not fix the bug at its exact head. Write the fix: "
        "`factonio_start(mode=\"bug\", issue_number=N)` citing the PR and both before/after run sets."
    ),
    "not_reproduced": (
        "The bug did not reproduce on the base branch: do not write a fix; ask the reporter for a reproduction."
    ),
    "flaky": (
        "Base-branch runs disagree: stabilize the reproduction (fresh state, pinned inputs) and re-run 2x before "
        "deciding; do not write a duplicate fix."
    ),
}


def _before_run_rejects(normalized_before: list[dict[str, Any]], sha: str, base: Optional[str]) -> dict[int, str]:
    before_rejects: dict[int, str] = {}
    for r in normalized_before:
        problem = _run_sha_problem(r)
        if problem:
            before_rejects[r["index"]] = problem
        elif r["head_sha"] == sha:
            before_rejects[r["index"]] = "before_on_pr_head"
        elif base is not None and r["head_sha"] != base:
            before_rejects[r["index"]] = "not_base_sha"
    return before_rejects


def _resolve_before_base_sha(
    normalized_before: list[dict[str, Any]], before_rejects: Mapping[int, str], base: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """``(base_sha, source)``: the pinned base, else the one commit shared by every eligible before-run."""
    if base is not None:
        return base, "pinned"
    candidates = sorted({
        r["head_sha"] for r in normalized_before
        if r["index"] not in before_rejects and r["fresh_state"] is True and r["run_id"]
    })
    if len(candidates) > 1:
        raise ValueError(
            "verify-existing-fix before-runs span multiple base commits (" + ", ".join(c[:12] for c in candidates)
            + "); every before-run must be on one base commit (pin base_sha)"
        )
    if candidates:
        return candidates[0], "inferred"
    return None, None


def _existing_fix_verdict(before: Mapping[str, Any], after: Mapping[str, Any], required: int) -> str:
    base_deterministic = before["reproduced_count"] >= required and before["not_reproduced_count"] == 0
    if before["reproduced_count"] == 0:
        return "not_reproduced"
    if not base_deterministic:
        return "flaky"
    if after["reproduced_count"] > 0:
        return "fix_incomplete"
    return "verified_fix"


def evaluate_existing_fix_verification(
    before_runs: Sequence[Any],
    after_runs: Sequence[Any],
    *,
    pr_number: int,
    head_sha: str,
    required_runs: int = 2,
    base_sha: Optional[str] = None,
) -> dict[str, Any]:
    """Deterministic `verify-existing-fix`: >= 2x before (bug on base) + >= 2x after (exact PR head_sha).

    `head_sha` (and `base_sha` when given) must be full 40-char hex commit SHAs. Every run must carry its own
    full `head_sha`; runs without one are rejected (`missing_head_sha` / `invalid_head_sha`). Before-runs on
    the PR head are rejected, and every counted before-run must share one base commit: the pinned `base_sha`,
    or, when omitted, a single commit common to all eligible before-runs (mixed commits raise). After-runs on
    any commit other than the exact `head_sha` are excluded; a `run_id` reused across the two sets raises.
    Too few independent runs on either side raises `ValueError` (fail closed). Verdicts:
    `not_reproduced` (no base reproduction), `flaky` (base reproduces non-deterministically),
    `fix_incomplete` (base reproduces deterministically and any exact-head run still reproduces) and
    `verified_fix` (deterministic base reproduction, every exact-head run passes).
    `should_write_duplicate_fix` is true only for `fix_incomplete`.
    """
    required = _validate_required(required_runs, "required_runs")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        raise ValueError("pr_number must be a positive integer")
    sha = validate_head_sha(head_sha)
    base = validate_head_sha(base_sha, "base_sha") if base_sha is not None else None
    if base is not None and base == sha:
        raise ValueError("base_sha must differ from the PR head_sha")

    normalized_before = _normalize_runs(before_runs, "before_runs")
    normalized_after = _normalize_runs(after_runs, "after_runs")
    reused = sorted(
        {r["run_id"] for r in normalized_before if r["run_id"]} & {r["run_id"] for r in normalized_after if r["run_id"]}
    )
    if reused:
        raise ValueError(f"run_id(s) reused across before_runs and after_runs: {', '.join(reused)}")

    before_rejects = _before_run_rejects(normalized_before, sha, base)
    base, base_source = _resolve_before_base_sha(normalized_before, before_rejects, base)
    before = _tally(normalized_before, required, before_rejects)
    if before["independent_runs"] < required:
        raise ValueError(
            f"verify-existing-fix needs >= {required} independent fresh-state before-runs on the base branch "
            f"(got {before['independent_runs']})"
        )

    stale = [
        {"index": r["index"], "head_sha": r["head_sha"], "reason": _run_sha_problem(r) or "stale_head_sha"}
        for r in normalized_after
        if r["head_sha"] != sha
    ]
    after = _tally(normalized_after, required, {e["index"]: e["reason"] for e in stale})
    after["excluded_runs"] = stale
    if after["independent_runs"] < required:
        raise ValueError(
            f"verify-existing-fix needs >= {required} independent fresh-state after-runs on PR #{pr_number} "
            f"at exact head_sha {sha} (got {after['independent_runs']}; {len(stale)} run(s) on another or unknown commit)"
        )

    verdict = _existing_fix_verdict(before, after, required)
    return {
        "verdict": verdict,
        "should_write_duplicate_fix": verdict == "fix_incomplete",
        "pr_number": pr_number,
        "head_sha": sha,
        "base_sha": base,
        "base_sha_source": base_source,
        "required_runs": required,
        "before": before,
        "after": after,
        "recommendation": _FIX_RECOMMENDATIONS[verdict],
    }
