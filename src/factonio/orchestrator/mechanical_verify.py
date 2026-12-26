"""Mechanical Verification: the zero-LLM gate (local Mechanical Checks + remote CI pre-gate) before AI Verification."""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import date, datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import holdout_dir_path, resolve_gate_verify_on_ci
from ..verification.delivery_target import VerifyRound, VerifyStage, proof_problem
from ..verification.formal import (
    build_mechanical_verify_evidence,
    ci_pre_gate_required,
    derive_fast_path_from_receipt,
    evaluate_ci_pre_gate,
    has_passing_local_proof,
    mechanical_verify_blocking_reasons,
    validate_mechanical_verify_receipt,
)
from ..harness.journey_acceptance import ACCEPTED_KEY, acceptance_stamp_line, with_journey_acceptance
from ..harness.journey_receipt import (
    acceptance_receipt_errors, claims_acceptance, is_journey_receipt, journey_receipt_errors, receipt_base_ref,
    with_journey_fields,
)
from ..foundation.git_cli import run_git
from ..repos.change_diff import measure_diff
from ..repos.forge import change_head_refspec
from ..repos.git_ops import remote_branch_commit
from ..repos.verify_stage import resolve_stage, stage_moved, stage_rigor
from ..trail.loosening_acceptance import journey_acceptances
from ..harness import DEFAULT_HOOK_TIMEOUT, normalize_setup_receipt, run_mechanical_verify_local
from ..trail import LiveCheckTracker, find_mechanical_verify_receipt, log_decision, scrub_public
from ..foundation.validators import (
    DIFF_EVIDENCE_KEY, is_full_sha, require_clean_str, stamp_token, validate_branch_field, validate_workstream_slug,
)
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISION, WORK_ROOT_WARNING
from .common import effective_ui, facade, mapping_or_empty, optional_unit, unit_field
from .mechanical_stamp import escape_public_path, mv_proven_line, optional_not_run, watched_files_line
from .verify_cards import receipt_behavior_rule, resolve_verify_target, verification_mode, verify_task_ids

MV_RECEIPT_FIELDS = (
    "harness_present", "mechanical_checks", "formal_spec", "gate_loosening", "required_hooks", "hook_results",
    "optional_hook_results", "scenarios", "changed_files", "pure_core_globs", "has_ui", "public_errors",
    "checkout_root", "failure_log_ref",
)


DIRECT_ROUND = VerifyRound(VerifyStage())  # a target built without one
MV_SKIPPED_LOCAL: dict[str, Any] = {"status": "skipped", "ran": False, "ok": True}


def git_ok(cwd: str, args: list[str]) -> Optional[str]:
    """Stripped stdout of a read-only git probe, or ``None`` when it fails (never raises)."""
    try:
        proc = run_git(["--no-optional-locks", *args], cwd=cwd, timeout=60, capture_errors=True)
    except Exception:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def fetch_pr_commit(repo_path: str, head_refspec: Optional[str], sha: str, base: str) -> None:
    """Best effort: fetch the Change head (its forge's ``head_refspec``, `repos.forge.change_head_refspec`) and
    ``origin/<base>`` when either is missing (Mechanical Verification then fails closed)."""
    have_head = git_ok(repo_path, ["cat-file", "-e", f"{sha}^{{commit}}"]) is not None
    have_base = git_ok(repo_path, ["rev-parse", "--verify", "-q", f"refs/remotes/origin/{base}^{{commit}}"])
    if have_head and have_base:
        return
    try:
        run_git(["fetch", "--no-tags", "origin", *([head_refspec] if head_refspec else []),
                 f"+refs/heads/{base}:refs/remotes/origin/{base}"], cwd=repo_path, timeout=300, capture_errors=True)
    except Exception as exc:
        facade().logger.warning("factonio mechanical verify: fetching %s failed: %s", head_refspec, exc)


def safe_pr_gate(pr_gate_fn: Any, full_repo: str, pr: int) -> dict[str, Any]:
    """A live `inspect_pr_gate` result (its Merge Gate snapshot captured as ``mechanical_verify``); any error becomes a
    failed gate (``ok: False``), never an exception."""
    from ..repos import inspect_pr_gate

    try:
        if pr_gate_fn is None:
            gate = inspect_pr_gate(full_repo, pr, fetch=True, record_trail=False, source="mechanical_verify")
        else:
            gate = pr_gate_fn(full_repo, pr, fetch=True, record_trail=False)
    except Exception as exc:
        return {"ok": False, "error": scrub_public(str(exc))}
    return gate if isinstance(gate, dict) else {"ok": False, "error": "malformed PR gate result"}


def mv_target(repo: dict[str, Any], workstream: Any, pr_number: Any, branch: Any, base_branch: Any, head_sha: Any,
               rigor: Any, gate_verify_on_ci: Any, unit: Any = None, verify_round: Optional[VerifyRound] = None
              ) -> dict[str, Any]:
    """Validated Mechanical Verification target and policy; ``ValueError`` (fail closed) before anything runs."""
    clean_unit = optional_unit(unit)
    require_clean_str(workstream, "workstream", non_empty=True)
    pr, local = resolve_verify_target(repo, pr_number, branch, base_branch, head_sha)
    slug = str(repo["slug"])
    current = verify_round or VerifyRound(resolve_stage(repo, str(workstream).strip(), local, clean_unit))
    eff_rigor = stage_rigor(current.stage, slug, rigor)
    policy = resolve_gate_verify_on_ci(repo=repo, override=gate_verify_on_ci)
    mode = "local" if local else "pr"
    sha = local["head_sha"] if local else (head_sha.strip().lower() if is_full_sha(head_sha) else None)
    base = local["base_branch"] if local else None  # a PR's actual base is resolved from live PR metadata
    return {
        "workstream": str(workstream).strip(), "slug": slug, "full_repo": str(repo["repo"]), "path": str(repo.get("path") or ""),
        "pr": pr, "head_refspec": change_head_refspec(repo, pr) if pr is not None else None,
        "local": local, "target_mode": mode, "rigor": eff_rigor, "policy": policy, "head_sha": sha,
        "repo": repo, "verify_round": current, "base_branch": base, "branch": local["branch"] if local else None,
        "ci_required": ci_pre_gate_required(policy=policy, rigor=eff_rigor, target_mode=mode), "unit": clean_unit,
    }


def mv_result(t: dict[str, Any], status: str, *, receipt: Optional[dict[str, Any]] = None,
               decision_id: Optional[str] = None, reasons: Optional[list[str]] = None, reused: bool = False,
               mode: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    rec = receipt or {}
    return {
        "ok": status in ("pass", "skipped"),
        "status": status,
        "mechanical_verify_status": status,
        "decision_id": decision_id,
        "receipt": receipt,
        "reused": reused,
        "reasons": list(reasons or []),
        "public_errors": list(rec.get("public_errors") or []),
        "warnings": [*checkout_root_warnings(rec), *optional_not_run(rec)],
        "verification_mode": mode,
        "workstream": t["workstream"],
        "repo": t["full_repo"],
        "target_mode": t["target_mode"],
        "pr_number": t["pr"],
        "branch": t["branch"],
        "base_branch": t["base_branch"],
        "head_sha": t["head_sha"],
        "rigor": t["rigor"],
        "gate_verify_on_ci": t["policy"],
        "ci_required": t["ci_required"],
        **unit_field(t["unit"]),
    }


def checkout_root_warnings(receipt: Mapping[str, Any]) -> list[str]:
    """The public non-blocking warnings derived from a (fresh or reused) receipt: exactly `WORK_ROOT_WARNING` when its
    throwaway checkout fell back to the system temp directory, else none (legacy receipts included)."""
    return [WORK_ROOT_WARNING] if receipt.get("checkout_root") == "temp_fallback" else []


def mv_mode(t: dict[str, Any], receipt: dict[str, Any], has_ui: Any, globs: Any) -> Optional[dict[str, Any]]:
    """Earned fast path from a passing harnessed receipt (``None`` keeps full verification, always after an owner
    accepted a journey loosening)."""
    if receipt.get("status") != "pass" or receipt.get("harness_present") is not True or ACCEPTED_KEY in receipt:
        return None
    ui = effective_ui(receipt, has_ui) is not False  # unknown reviews as a UI change: full verification
    return derive_fast_path_from_receipt(receipt, rigor=t["rigor"], has_ui=ui, pure_core_globs=globs)


def mv_log(t: dict[str, Any], receipt: dict[str, Any], *, impl_card_id: Optional[str], actor: str) -> str:
    target = f"local branch {t['branch']}" if t["local"] else f"PR #{t['pr']}"
    if t["unit"] is not None:
        target += f" (unit {t['unit']})"
    # A local branch has no forge snapshot to keep its lines changed, so its row records them (display only).
    diff = measure_diff(Path(t["path"]) if t["path"] else None, mv_base_ref(t), t["head_sha"]) if t["local"] else None
    row = log_decision(
        MECHANICAL_VERIFY_DECISION, workstream=t["workstream"], repo_slug=t["slug"], phase="verify",
        card_id=impl_card_id or "", actor=actor, result=receipt["status"],
        evidence=receipt if diff is None else {**receipt, DIFF_EVIDENCE_KEY: diff},
        why=f"Mechanical Verification {receipt['status']} for {target} at {receipt['head_sha'][:12]}",
    )
    return str(row["id"])


def mv_receipt(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any],
                duration_s: Optional[float] = None) -> dict[str, Any]:
    """The Mechanical Verification receipt, stamped with its validated ``unit`` (``None`` when unscoped) for unit-scoped reuse and
    the fixed-key opt-in ``setup_command`` outcome (``skipped`` when none ran). ``duration_s`` is this run's overall
    wall time (a re-evaluated reused receipt keeps its original timings)."""
    if duration_s is None and isinstance(fields.get("duration_s"), (int, float)):
        duration_s = fields["duration_s"]
    receipt = build_mechanical_verify_evidence(
        target_mode=t["target_mode"], repo=t["full_repo"], head_sha=t["head_sha"], ci_gate=ci,
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"],
        base_ref=mv_base_ref(t) if t["base_branch"] else None, duration_s=duration_s,
        **{k: fields[k] for k in MV_RECEIPT_FIELDS if k in fields},
    )
    receipt["unit"] = t["unit"]
    if "verify_round" in t:
        receipt.update(t["verify_round"].provenance(mv_compared_base(t)))
    receipt["setup"] = normalize_setup_receipt(fields.get("setup"))
    receipt["watched_file_changes"] = public_watched_files(fields.get("watched_file_changes"))
    receipt.update({"optional_not_run": optional_not_run(fields)} if optional_not_run(fields) else {})
    return with_journey_acceptance(with_journey_fields(receipt, fields), fields)


def mv_compared_base(t: dict[str, Any]) -> Optional[str]:
    """The commit `mv_base_ref` names in the registered checkout, which the local checks compared."""
    if not (t["base_branch"] and t["path"] and Path(t["path"]).is_dir()):
        return None
    return git_ok(t["path"], ["rev-parse", "--verify", "-q", f"{mv_base_ref(t)}^{{commit}}"])


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def mv_current_base(t: dict[str, Any]) -> Optional[str]:
    """The current base commit: a local branch's ``refs/heads/<base>`` in the registered checkout, else the forge's
    ``<base>`` read live (`remote_branch_commit`, so a failed base fetch never passes stale evidence or acceptance)."""
    if t["local"]:
        return mv_compared_base(t)
    if not (t["base_branch"] and t["path"] and Path(t["path"]).is_dir()):
        return None
    return remote_branch_commit(Path(t["path"]), "origin", t["base_branch"])


def mv_journey_errors(t: dict[str, Any], receipt: Any) -> list[str]:
    """Why a stored journey ``receipt`` (or one recording an owner-accepted journey loosening) may not be reused today
    against `mv_current_base` (`journey_receipt_errors`, `acceptance_receipt_errors`); ``[]`` for a legacy receipt."""
    accepted = claims_acceptance(receipt)
    if not is_journey_receipt(receipt) and not accepted:
        return []
    base = mv_current_base(t)
    return journey_receipt_errors(receipt, as_of=utc_today(), base_sha=base) + acceptance_receipt_errors(
        receipt, journey_acceptances(t["full_repo"], t["head_sha"]) if accepted else [], base)


def public_watched_files(paths: Any) -> list[str]:
    """Every distinct non-blocking ``watched_files`` change for the receipt, in order: barrier-scrubbed and losslessly
    escaped by `escape_public_path` so a path never breaks the Code Check stamp's code spans or lines, yet two
    distinct paths never collapse into one."""
    items = paths if isinstance(paths, (list, tuple)) else []
    raw = dict.fromkeys(p for p in items if isinstance(p, str) and p)
    return [str(scrub_public(escape_public_path(p))) for p in raw]


def mv_base_ref(t: dict[str, Any]) -> str:
    return receipt_base_ref(t["target_mode"], t["base_branch"])


def mv_reuse(t: dict[str, Any], ci: Optional[dict[str, Any]]) -> Optional[tuple[str, dict[str, Any], bool]]:
    """``(decision_id, receipt, fresh)`` from the newest receipt on this exact target and head, else ``None``. ``ci`` is
    the live CI pre-gate and never a failed one.

    A passing receipt is returned as is unless ``ci`` is pending, and so is a pending one while the public CI facts are
    unchanged. Otherwise a receipt whose local checks passed is re-evaluated with ``ci`` (``fresh``: a new receipt row
    must be logged) instead of re-running them. A journey receipt is reused only while `mv_journey_errors` finds it
    fresh (today, the current base commit)."""
    row = find_mechanical_verify_receipt(
        workstream=t["workstream"], repo_slug=t["slug"], target_mode=t["target_mode"], head_sha=t["head_sha"],
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"], unit=t["unit"],
    )
    raw = row["evidence"] if row is not None else {}
    receipt = canonical_receipt(raw)
    if row is None or mapping_or_empty(receipt).get("unit") != t["unit"]:
        return None  # defense in depth: never reuse another unit's (or an unscoped) receipt
    if proof_problem(receipt, t.get("verify_round", DIRECT_ROUND).stage) is not None:
        return None  # it proved another stage, integration binding or bound base commit: run it again
    if mv_journey_errors(t, raw):
        return None  # journey evidence binds the receipt to today and the current base commit: run it again
    kw = {"target_mode": t["target_mode"], "head_sha": t["head_sha"], "pr_number": t["pr"], "branch": t["branch"],
          "base_branch": t["base_branch"]}
    # Validate the raw stored row (not its canonical view) so a stray legacy block is barrier-checked too.
    waiting = ci is not None and ci["status"] == "pending"
    if not waiting and validate_mechanical_verify_receipt(raw, **kw, require_ci_pass=t["ci_required"])[0]:
        return str(row["id"]), receipt, False
    if ci is None or row.get("result") != receipt.get("status") or not has_passing_local_proof(raw, **kw):
        return None  # failed, contradictory or never-run local checks: run them now
    stored = receipt.get("watched_file_changes")  # already escaped once: never re-escaped
    watched = [p for p in stored if isinstance(p, str)] if isinstance(stored, list) else []
    # ``base_sha`` stays the commit those local checks compared, wherever the base branch is now.
    fresh = {**mv_receipt(t, ci, receipt), "watched_file_changes": watched, "base_sha": receipt.get("base_sha")}
    if fresh["status"] == receipt["status"] == "pending" and ci_facts(fresh) == ci_facts(receipt):
        return str(row["id"]), receipt, False
    return "", fresh, True


def ci_facts(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """The receipt's public remote CI result without how long reading it took."""
    return {k: v for k, v in mapping_or_empty(receipt.get("ci_gate")).items() if k != "duration_s"}


def canonical_receipt(receipt: Any) -> dict[str, Any]:
    """A stored receipt with a historical pre-rename ``local_layer_a`` block moved to ``mechanical_checks`` (only when
    the canonical key is absent), so reuse, re-logging and stamps see one shape; other values pass through as-is."""
    if not isinstance(receipt, Mapping):
        return {}
    out = {k: v for k, v in receipt.items() if k != "local_layer_a"}
    if "mechanical_checks" not in receipt and "local_layer_a" in receipt:
        out["mechanical_checks"] = receipt["local_layer_a"]
    return out


def runner_accepts(runner: Any, name: str) -> bool:
    """Only `run_mechanical_verify_local` or a runner whose signature takes ``name`` (or ``**kwargs``) gets it, so
    fixed-signature runner stubs keep working unchanged."""
    if runner is run_mechanical_verify_local:
        return True
    try:
        params = inspect.signature(runner).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def with_local_duration(fields: Any, duration_s: float) -> Any:
    """Stamp the measured wall ``duration_s`` on ``mechanical_checks`` when the runner did not report one."""
    local = fields.get("mechanical_checks") if isinstance(fields, dict) else None
    if not isinstance(local, Mapping) or "duration_s" in local:
        return fields
    return {**fields, "mechanical_checks": {**local, "duration_s": round(duration_s, 3)}}


def mv_local(t: dict[str, Any], *, run_mechanical_checks_fn: Any, timeout: int, head_drift: Optional[str],
              progress_cb: Any = None) -> dict[str, Any]:
    """Local Mechanical Checks fields for the receipt (a head drift or unresolved PR base fails closed without running)."""
    if head_drift:
        return {"mechanical_checks": {**MV_SKIPPED_LOCAL, "status": "fail", "ok": False}, "public_errors": [head_drift]}
    if t["pr"] is not None and t["head_sha"] and t["path"] and Path(t["path"]).is_dir():
        fetch_pr_commit(t["path"], t["head_refspec"], t["head_sha"], t["base_branch"])
    runner = run_mechanical_checks_fn or run_mechanical_verify_local
    extra = {"progress_cb": progress_cb} if progress_cb is not None and runner_accepts(runner, "progress_cb") else {}
    accepted = journey_acceptances(t["full_repo"], t["head_sha"])  # only of the live base, never a stale cached one
    if accepted and runner_accepts(runner, "accepted_journey_loosening"):
        base = str(mv_current_base(t)).lower()
        extra["accepted_journey_loosening"] = [c for c in accepted if c["base_sha"] == base]
    started = time.monotonic()
    try:
        fields = runner(t["path"] or t["slug"], head_sha=t["head_sha"], base_ref=mv_base_ref(t),
                        holdout_dir=holdout_dir_path(t["workstream"]), timeout=timeout, **unit_field(t["unit"]), **extra)
    except Exception as exc:  # any runner crash fails the gate closed, with a barrier-scrubbed reason
        return {"mechanical_checks": {**MV_SKIPPED_LOCAL, "status": "fail", "ok": False},
                "public_errors": [f"Mechanical Verification local checks could not run: {scrub_public(str(exc))}"]}
    moved = stage_moved(t["repo"], t["workstream"], t["verify_round"].stage)
    if moved is not None:  # what ran proves a stage that is gone: never a passing receipt
        fields = {**fields, "mechanical_checks": {**MV_SKIPPED_LOCAL, "status": "fail", "ok": False},
                  "public_errors": [*(fields.get("public_errors") or []), moved]}
    return with_local_duration(fields, time.monotonic() - started)


def mv_pr_metadata(t: dict[str, Any], pr_gate_fn: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """``(live PR gate, error)`` for a PR target, whatever the CI pre-gate policy; ``(None, None)`` for a local one.

    Pins the PR's actual base branch (and, when unpinned, its head) into ``t``. A failed query or a missing / malformed
    ``base_branch`` is an error: gate loosening must never be judged against a guessed base such as the default
    branch, because a stacked PR's own base may carry harness gates the default branch predates."""
    if t["pr"] is None:
        return None, None
    gate = safe_pr_gate(pr_gate_fn, t["full_repo"], t["pr"])
    if t["head_sha"] is None and gate.get("ok") and is_full_sha(gate.get("head_sha")):
        t["head_sha"] = str(gate["head_sha"]).lower()
    raw = gate.get("base_branch") if gate.get("ok") is True else None
    try:
        base = validate_branch_field(raw, "base_branch")
    except ValueError:
        base = None
    if base is None or base != raw:
        return gate, (f"base_unresolved: the actual base branch of PR #{t['pr']} could not be resolved from live PR "
                      f"metadata; Mechanical Verification fails closed")
    t["base_branch"] = base
    return gate, None


def mv_head_drift(t: dict[str, Any]) -> Optional[str]:
    """Error unless a local target's ``refs/heads/<branch>`` (resume ``exact_commit``: the commit) is ``head_sha``."""
    if not t["local"]:
        return None
    ref = f"{t['head_sha']}^{{commit}}" if t.get("exact_commit") else f"refs/heads/{t['branch']}^{{commit}}"
    tip = git_ok(t["path"], ["rev-parse", "--verify", "-q", ref]) if t["path"] and Path(t["path"]).is_dir() else None
    if tip is not None and tip.lower() == t["head_sha"]:
        return None
    where = "the recorded commit" if t.get("exact_commit") else f"refs/heads/{t['branch']}"
    return f"head_drift: {where} is not at the expected head_sha {t['head_sha'][:12]}"


def mv_unpinned(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any]) -> dict[str, Any]:
    """No full head SHA could be pinned: no receipt; ``skipped`` only when nothing deterministic needs to run."""
    local = mapping_or_empty(fields.get("mechanical_checks"))
    errors = [str(e) for e in fields.get("public_errors") or []]
    if ci["status"] in ("fail", "pending"):
        return mv_result(t, ci["status"], reasons=list(ci["reasons"]))
    if local.get("status") == "skipped" and not errors:
        return mv_result(t, "skipped", reasons=["no full head_sha to pin; nothing deterministic to check"])
    res = mv_result(t, "fail", reasons=errors or ["Mechanical Verification could not be pinned to a full head_sha"])
    res.update(public_errors=errors)
    return res


def run_mechanical_verify(
    repo_spec: str,
    workstream: str,
    pr_number: Optional[int] = None,
    *,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    head_sha: Optional[str] = None,
    impl_card_id: Optional[str] = None,
    rigor: Optional[str] = None,
    gate_verify_on_ci: Optional[str] = None,
    has_ui: Optional[bool] = None,
    pure_core_globs: Optional[list[str]] = None,
    force_rerun: bool = False,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    actor: str = "orchestrator",
    run_mechanical_checks_fn: Any = None,
    pr_gate_fn: Any = None,
    unit: Optional[str] = None, exact_commit: bool = False, verify_round: Optional[VerifyRound] = None,
) -> dict[str, Any]:
    """Mechanical Verification: the synchronous, zero-LLM, fail-closed gate before any AI Verification card.

    Resolves the target (``pr_number`` XOR ``branch`` + full ``head_sha``), the effective ``rigor`` and the
    ``gate_verify_on_ci`` CI pre-gate policy. A PR target's actual base branch always comes from live PR metadata
    (`inspect_pr_gate`, whatever the policy); an unresolvable base fails closed. A required remote CI pre-gate that
    fails is recorded and returned without running local checks. Otherwise passing local checks recorded for exactly
    this target, base branch and ``head_sha`` are reused unless ``force_rerun`` (`mv_reuse`), else
    `run_mechanical_verify_local` checks the exact commit in a private alternates-backed clone; while required CI is
    pending, clean local checks give ``pending`` and any local failure ``fail``. The barrier-safe receipt is logged to
    `trail.db` (``decision="mechanical_verify"``) and, on ``pass``, the earned fast path is returned as
    ``verification_mode``. ``status`` is ``pass``, ``fail``, ``pending`` or (nothing to pin and nothing to check)
    ``skipped``. ``unit`` (validated before anything runs) scopes the hidden scenarios to ``holdout/<unit>/``
    (`harness.resolve_holdout_scope`), is stamped on the receipt and returned additively, and a receipt is only reused
    for the same unit, stage and integration binding (`proof_problem`). ``verify_round``: the request a Verify already
    resolved (default: resolved here, for no round). ``ValueError`` on an unregistered repo or invalid target / rigor /
    policy / unit.

    While it runs, a barrier-safe live progress snapshot (`trail.LiveCheckTracker`: check_group states, per-hook status and
    timings) is published for `GET /cards` and always removed in a ``finally``; the receipt records the overall,
    CI pre-gate, Mechanical Checks, formal and per-hook wall ``duration_s`` (plus hook ``timeout_s``).
    """
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    repo = facade().get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    t = mv_target(repo, workstream, pr_number, branch, base_branch, head_sha, rigor, gate_verify_on_ci, clean_unit,
                  verify_round)
    t["exact_commit"] = exact_commit is True
    live, held = mv_live_tracker(t), _HELD.get()
    try:
        res = mv_run(t, live, head_sha=head_sha, impl_card_id=impl_card_id, has_ui=has_ui,
                       pure_core_globs=pure_core_globs, force_rerun=force_rerun, timeout=timeout, actor=actor,
                       run_mechanical_checks_fn=run_mechanical_checks_fn, pr_gate_fn=pr_gate_fn)
        if held is not None and res["ok"]:
            live.update(handoff=True)
            held.append(live)
        return res
    finally:
        if held is None or live not in held:
            live.clear()


_HELD: ContextVar[Optional[list[LiveCheckTracker]]] = ContextVar("factonio_verify_live", default=None)


def live_until_cards(spawn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """``spawn`` (one whole Verify) with the live snapshot of checks that passed kept as a ``handoff`` until it returns, so
    between their receipt and the Cards it creates the sidebar still sees that Verify at work. Nothing else reads it."""
    @wraps(spawn)
    def run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        held: list[LiveCheckTracker] = []
        token = _HELD.set(held)
        try:
            return spawn(*args, **kwargs)
        finally:
            _HELD.reset(token)
            for live in held:
                live.clear()
    return run


def mv_live_tracker(t: dict[str, Any]) -> LiveCheckTracker:
    """Publish this run's live Mechanical Verification progress snapshot (best effort; removed by the caller's ``finally``)."""
    return LiveCheckTracker.start(
        workstream=t["workstream"], repo=t["slug"], repo_slug=t["slug"], target_mode=t["target_mode"], pr_number=t["pr"],
        branch=t["branch"], base_branch=t["base_branch"], head_sha=t["head_sha"], ci_policy=t["policy"],
        ci_required=t["ci_required"],
    )


def mv_ci(t: dict[str, Any], live: LiveCheckTracker, pr_gate_fn: Any,
           head_sha: Any) -> tuple[dict[str, Any], Optional[str]]:
    """``(ci_gate, base_error)``: live PR metadata plus the timed remote CI pre-gate (``duration_s`` when required)."""
    live.check_group("ci", "running" if t["ci_required"] else "skipped")
    started = time.monotonic()
    gate, base_error = mv_pr_metadata(t, pr_gate_fn)  # before receipt reuse and local checks, for every policy
    ci = evaluate_ci_pre_gate(policy=t["policy"], rigor=t["rigor"], target_mode=t["target_mode"],
                              pr_gate_result=gate if t["ci_required"] else None,
                              expected_head_sha=t["head_sha"] or head_sha)
    if t["ci_required"]:
        ci = {**ci, "duration_s": round(time.monotonic() - started, 3)}
        live.check_group("ci", ci["status"])
    live.update(head_sha=t["head_sha"], base_branch=t["base_branch"])
    return ci, base_error


def mv_run(t: dict[str, Any], live: LiveCheckTracker, *, head_sha: Optional[str], impl_card_id: Optional[str],
            has_ui: Optional[bool], pure_core_globs: Optional[list[str]], force_rerun: bool, timeout: int,
            actor: str, run_mechanical_checks_fn: Any, pr_gate_fn: Any) -> dict[str, Any]:
    started = time.monotonic()
    ci, base_error = mv_ci(t, live, pr_gate_fn, head_sha)
    if t["head_sha"] is None:
        fields = {} if ci["status"] == "fail" else mv_local(
            t, run_mechanical_checks_fn=run_mechanical_checks_fn, timeout=timeout, head_drift=base_error)
        return mv_unpinned(t, ci, fields)
    # before any receipt reuse: an unresolved PR base or a moved local branch never reuses an old pass
    drift = base_error or mv_head_drift(t)
    may_reuse = not force_rerun and drift is None and ci["status"] != "fail"
    reused = mv_reuse(t, ci) if may_reuse else None
    decision_id = reused[0] if reused is not None and not reused[2] else None
    same_decision = decision_id is not None
    if reused is not None:
        receipt = reused[1]
    elif ci["status"] == "fail":
        receipt = mv_receipt(t, ci, {"mechanical_checks": MV_SKIPPED_LOCAL, "has_ui": has_ui},
                              duration_s=time.monotonic() - started)
    else:
        live.check_group("harness", "running")
        fields = mv_local(t, run_mechanical_checks_fn=run_mechanical_checks_fn, timeout=timeout, head_drift=drift,
                           progress_cb=live.progress)
        live.check_group("harness", status_of_local(fields))
        receipt = mv_receipt(t, ci, {**fields, "has_ui": has_ui,
                                      **({"pure_core_globs": pure_core_globs} if pure_core_globs else {})},
                              duration_s=time.monotonic() - started)
    if decision_id is None:
        decision_id = facade()._mv_log(t, receipt, impl_card_id=impl_card_id, actor=actor)
    fail, waiting = mechanical_verify_blocking_reasons(receipt)
    return mv_result(t, receipt["status"], receipt=receipt, decision_id=decision_id, reasons=fail + waiting,
                      reused=same_decision, mode=mv_mode(t, receipt, has_ui, pure_core_globs))


def status_of_local(fields: Any) -> str:
    local = fields.get("mechanical_checks") if isinstance(fields, Mapping) else None
    status = local.get("status") if isinstance(local, Mapping) else None
    return status if status in ("pass", "fail", "skipped") else "fail"


def mechanical_verify_sections(gate: Optional[Mapping[str, Any]], *, zero_scope: bool = False) -> tuple[str, str]:
    """``(diff_stamp, blackbox_stamp)`` for a passing pinned Mechanical Verification receipt; the Diff stamp never names the harness
    directory or hidden scenarios, and lists any non-blocking ``watched_file_changes`` for review. ``("", "")`` when
    Mechanical Verification did not pass with a recorded receipt. ``zero_scope``: see `verify_cards.receipt_behavior_rule`."""
    if not gate or gate.get("status") != "pass" or not gate.get("decision_id") or not gate.get("receipt"):
        return "", ""
    receipt, did = gate["receipt"], stamp_token(gate["decision_id"], "unknown")
    title = "\n## Mechanical Verification Receipt\n"
    pin = f"- Receipt: `{did}` (`mechanical_verify`, status `pass`) pinned to head `{receipt['head_sha']}`\n"
    record = f"Record `mechanical_verify_receipt: {did}` in your metadata.\n"
    watched = watched_files_line(receipt)
    if receipt.get("harness_present") is not True:
        diff = title + pin + "- No verification harness: Mechanical Verification proved no tests, lint or type checks here; run the full Code Check.\n" + watched
        bb_rule = receipt_behavior_rule(zero_scope, proven=False)[1]
        return diff, title + pin + bb_rule + record
    proven = mv_proven_line(receipt)
    diff = (title + "### Mechanical Verification (Passed — Do Not Re-Run)\n" + pin + proven
            + "- Do NOT re-run unit tests, `ruff`, `mypy`, hooks, formal specs or other deterministic checks already "
              "proven on this head. Run a targeted command ONLY to reproduce a specific new bug or counterexample you "
              "found in the diff.\n" + acceptance_stamp_line(receipt) + watched)
    focus, run = receipt_behavior_rule(zero_scope, proven=True)
    bb = (title + f"### Mechanical Verification (Passed — {focus})\n" + pin + proven
          + "- Do NOT re-run the baseline already proven on this head: the declared Doctor, `.factonio/` hook, read-only probe "
            "and formal-spec commands, run as declared. " + run + record)
    return diff, bb


def mv_blocked(gate: dict[str, Any]) -> dict[str, Any]:
    """Mechanical Verification ``fail`` / ``pending``: zero AI Verification cards."""
    return {
        **gate,
        "ok": False,
        "blocked_by": "mechanical_verification",
        "mechanical_verify_blocked": True,
        "mechanical_verify_decision_id": gate["decision_id"],
        "mechanical_verify_receipt": gate["receipt"],
        "mechanical_verify_reasons": list(gate["reasons"]),
        "mechanical_verify": mv_summary(gate),
        "spawned_cards": [],
        **verify_task_ids(None, None),
        "blackbox_card_id": None,
        "panel": None,
    }


def mv_summary(gate: Mapping[str, Any]) -> dict[str, Any]:
    """Compact scrubbed Mechanical Verification summary for results and the `spawn_verify` row (no receipt body)."""
    receipt = mapping_or_empty(gate.get("receipt"))
    return scrub_public({
        "status": gate.get("status"),
        "decision_id": gate.get("decision_id"),
        "reused": gate.get("reused"),
        "head_sha": gate.get("head_sha"),
        "gate_verify_on_ci": gate.get("gate_verify_on_ci"),
        "ci_gate": mapping_or_empty(receipt.get("ci_gate")).get("status"),
        "mechanical_checks": mapping_or_empty(receipt.get("mechanical_checks")).get("status"),
        "formal_spec": mapping_or_empty(receipt.get("formal_spec")).get("status"),
        "harness_present": receipt.get("harness_present"),
        **({"warnings": gate["warnings"]} if gate.get("warnings") else {}),
        **unit_field(gate.get("unit")),
    })


def mv_spawn_inputs(gate: dict[str, Any], fast_path: Optional[Mapping[str, Any]], rigor: str
                     ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]]]:
    """``(mode, mechanical_checks_evidence)``. A real Mechanical Verification receipt is authoritative: the mode and
    Mechanical Checks evidence come only from it (a caller's ``fast_path`` can never override it). Without a receipt
    the caller's ``fast_path`` still applies (backward compatible)."""
    receipt = gate.get("receipt")
    if fast_path is not None and not receipt:
        return verification_mode(fast_path, rigor), fast_path
    mode = gate.get("verification_mode")
    local = mapping_or_empty(receipt).get("mechanical_checks")
    return mode, ({"mechanical_checks_result": local} if mode is not None else None)
