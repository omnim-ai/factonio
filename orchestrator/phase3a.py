"""Phase 3a: zero-LLM Deterministic Verification Gate (local Layer A + remote CI pre-gate)."""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config import holdout_dir_path, resolve_gate_verify_on_ci, resolve_rigor
from ..formal_verification import (
    build_deterministic_verify_evidence,
    ci_pre_gate_required,
    derive_fast_path_from_receipt,
    evaluate_ci_pre_gate,
    phase_3a_blocking_reasons,
    validate_deterministic_verify_receipt,
)
from ..git_cli import run_git
from ..harness import DEFAULT_HOOK_TIMEOUT, normalize_setup_receipt, run_phase_3a_local
from ..trail import LiveCheckTracker, find_deterministic_verify_receipt, log_decision, scrub_public
from ..validators import is_full_sha, require_clean_str, stamp_token, validate_branch_field, validate_tenant_slug
from ..vocabulary import DETERMINISTIC_VERIFY_DECISION
from .common import facade, mapping_or_empty, optional_unit, unit_field
from .verify_cards import resolve_verify_target, verification_mode, verify_task_ids


# ---------------------------------------------------------------------------
# Phase 3a: zero-LLM deterministic gate (local Layer A + remote CI pre-gate), pinned to head_sha in trail.db
# ---------------------------------------------------------------------------

P3A_RECEIPT_FIELDS = (
    "harness_present", "local_layer_a", "formal_spec", "gate_loosening", "required_hooks", "hook_results",
    "optional_hook_results", "scenarios", "changed_files", "pure_core_globs", "has_ui", "public_errors",
)


P3A_SKIPPED_LOCAL: dict[str, Any] = {"status": "skipped", "ran": False, "ok": True}


def git_ok(cwd: str, args: list[str]) -> Optional[str]:
    """Stripped stdout of a read-only git probe, or ``None`` when it fails (never raises)."""
    try:
        proc = run_git(["--no-optional-locks", *args], cwd=cwd, timeout=60, capture_errors=True)
    except Exception:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def fetch_pr_commit(repo_path: str, pr: int, sha: str, base: str) -> None:
    """Best effort: fetch the PR head and ``origin/<base>`` when either is missing (Phase 3a then fails closed)."""
    have_head = git_ok(repo_path, ["cat-file", "-e", f"{sha}^{{commit}}"]) is not None
    have_base = git_ok(repo_path, ["rev-parse", "--verify", "-q", f"refs/remotes/origin/{base}^{{commit}}"])
    if have_head and have_base:
        return
    try:
        run_git(["fetch", "--no-tags", "origin", f"refs/pull/{pr}/head", f"+refs/heads/{base}:refs/remotes/origin/{base}"],
                cwd=repo_path, timeout=300, capture_errors=True)
    except Exception as exc:
        facade().logger.warning("factonio phase 3a: fetching PR #%s failed: %s", pr, exc)


def safe_pr_gate(pr_gate_fn: Any, full_repo: str, pr: int) -> dict[str, Any]:
    """A live `inspect_pr_gate` result; any error becomes a failed gate (``ok: False``), never an exception."""
    from ..repos import inspect_pr_gate

    try:
        gate = (pr_gate_fn or inspect_pr_gate)(full_repo, pr, fetch=True, record_trail=False)
    except Exception as exc:
        return {"ok": False, "error": scrub_public(str(exc))}
    return gate if isinstance(gate, dict) else {"ok": False, "error": "malformed PR gate result"}


def p3a_target(repo: dict[str, Any], tenant: Any, pr_number: Any, branch: Any, base_branch: Any, head_sha: Any,
               rigor: Any, gate_verify_on_ci: Any, unit: Any = None) -> dict[str, Any]:
    """Validated Phase 3a target and policy; ``ValueError`` (fail closed) before anything runs."""
    clean_unit = optional_unit(unit)
    require_clean_str(tenant, "tenant", non_empty=True)
    pr, local = resolve_verify_target(repo, pr_number, branch, base_branch, head_sha)
    slug = str(repo["slug"])
    eff_rigor = resolve_rigor(repo_slug=slug, override=rigor)
    policy = resolve_gate_verify_on_ci(repo=repo, override=gate_verify_on_ci)
    mode = "local" if local else "pr"
    sha = local["head_sha"] if local else (head_sha.strip().lower() if is_full_sha(head_sha) else None)
    base = local["base_branch"] if local else None  # a PR's actual base is resolved from live PR metadata
    return {
        "tenant": str(tenant).strip(), "slug": slug, "full_repo": str(repo["repo"]), "path": str(repo.get("path") or ""),
        "pr": pr, "local": local, "target_mode": mode, "rigor": eff_rigor, "policy": policy, "head_sha": sha,
        "base_branch": base, "branch": local["branch"] if local else None,
        "ci_required": ci_pre_gate_required(policy=policy, rigor=eff_rigor, target_mode=mode), "unit": clean_unit,
    }


def p3a_result(t: dict[str, Any], status: str, *, receipt: Optional[dict[str, Any]] = None,
               decision_id: Optional[str] = None, reasons: Optional[list[str]] = None, reused: bool = False,
               mode: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    rec = receipt or {}
    return {
        "ok": status in ("pass", "skipped"),
        "status": status,
        "phase_3a_status": status,
        "decision_id": decision_id,
        "receipt": receipt,
        "reused": reused,
        "reasons": list(reasons or []),
        "public_errors": list(rec.get("public_errors") or []),
        "verification_mode": mode,
        "tenant": t["tenant"],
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


def p3a_mode(t: dict[str, Any], receipt: dict[str, Any], has_ui: Any, globs: Any) -> Optional[dict[str, Any]]:
    """Earned fast path from a passing harnessed receipt (``None`` keeps full verification)."""
    if receipt.get("status") != "pass" or receipt.get("harness_present") is not True:
        return None
    return derive_fast_path_from_receipt(receipt, rigor=t["rigor"], has_ui=has_ui, pure_core_globs=globs)


def p3a_log(t: dict[str, Any], receipt: dict[str, Any], *, impl_card_id: Optional[str], actor: str) -> str:
    target = f"local branch {t['branch']}" if t["local"] else f"PR #{t['pr']}"
    if t["unit"] is not None:
        target += f" (unit {t['unit']})"
    row = log_decision(
        DETERMINISTIC_VERIFY_DECISION, tenant=t["tenant"], repo_slug=t["slug"], phase="verify",
        card_id=impl_card_id or "", actor=actor, evidence=receipt, result=receipt["status"],
        why=f"Phase 3a {receipt['status']} for {target} at {receipt['head_sha'][:12]}",
    )
    return str(row["id"])


def p3a_receipt(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any],
                duration_s: Optional[float] = None) -> dict[str, Any]:
    """The Phase 3a receipt, stamped with its validated ``unit`` (``None`` when unscoped) for unit-scoped reuse and
    the fixed-key opt-in ``setup_command`` outcome (``skipped`` when none ran). ``duration_s`` is this run's overall
    wall time (a re-evaluated reused receipt keeps its original timings)."""
    if duration_s is None and isinstance(fields.get("duration_s"), (int, float)):
        duration_s = fields["duration_s"]
    receipt = build_deterministic_verify_evidence(
        target_mode=t["target_mode"], repo=t["full_repo"], head_sha=t["head_sha"], ci_gate=ci,
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"],
        base_ref=p3a_base_ref(t) if t["base_branch"] else None, duration_s=duration_s,
        **{k: fields[k] for k in P3A_RECEIPT_FIELDS if k in fields},
    )
    receipt["unit"] = t["unit"]
    receipt["setup"] = normalize_setup_receipt(fields.get("setup"))
    return receipt


def p3a_base_ref(t: dict[str, Any]) -> str:
    return f"refs/heads/{t['base_branch']}" if t["local"] else f"origin/{t['base_branch']}"


def p3a_reuse(t: dict[str, Any], ci: Optional[dict[str, Any]]) -> Optional[tuple[str, dict[str, Any], bool]]:
    """``(decision_id, receipt, fresh)`` from a passing receipt on this exact target and head, else ``None``.

    A receipt whose local checks passed but whose CI pre-gate was ``skipped`` / ``pending`` is re-evaluated with the
    live CI result (``fresh``: a new receipt row must be logged) instead of re-running the local checks."""
    row = find_deterministic_verify_receipt(
        tenant=t["tenant"], repo_slug=t["slug"], target_mode=t["target_mode"], head_sha=t["head_sha"],
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"], unit=t["unit"],
    )
    receipt: dict[str, Any] = row["evidence"] if row is not None else {}
    if row is None or mapping_or_empty(receipt).get("unit") != t["unit"]:
        return None  # defense in depth: never reuse another unit's (or an unscoped) receipt
    kw = {"target_mode": t["target_mode"], "head_sha": t["head_sha"], "pr_number": t["pr"], "branch": t["branch"],
          "base_branch": t["base_branch"]}
    if validate_deterministic_verify_receipt(receipt, **kw, require_ci_pass=t["ci_required"])[0]:
        return str(row["id"]), receipt, False
    if ci is None or ci["status"] != "pass" or not isinstance(receipt, Mapping):
        return None
    if mapping_or_empty(receipt.get("local_layer_a")).get("ran") is not True:
        return None  # a CI-blocked receipt never ran its local checks: run them now
    local_only = {**receipt, "ci_gate": {**mapping_or_empty(receipt.get("ci_gate")), "status": "skipped", "ok": True}}
    local_only.update(status="pass", ok=True)
    if not validate_deterministic_verify_receipt(local_only, **kw)[0]:
        return None
    return "", p3a_receipt(t, ci, receipt), True


def accepts_progress_cb(runner: Any) -> bool:
    """Only `run_phase_3a_local` or a runner whose signature takes ``progress_cb`` (or ``**kwargs``) gets it, so
    fixed-signature runner stubs keep working unchanged."""
    if runner is run_phase_3a_local:
        return True
    try:
        params = inspect.signature(runner).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "progress_cb" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def with_local_duration(fields: Any, duration_s: float) -> Any:
    """Stamp the measured wall ``duration_s`` on ``local_layer_a`` when the runner did not report one."""
    local = fields.get("local_layer_a") if isinstance(fields, dict) else None
    if not isinstance(local, Mapping) or "duration_s" in local:
        return fields
    return {**fields, "local_layer_a": {**local, "duration_s": round(duration_s, 3)}}


def p3a_local(t: dict[str, Any], *, run_layer_a_fn: Any, timeout: int, head_drift: Optional[str],
              progress_cb: Any = None) -> dict[str, Any]:
    """Local Layer A fields for the receipt (a head drift or unresolved PR base fails closed without running)."""
    if head_drift:
        return {"local_layer_a": {**P3A_SKIPPED_LOCAL, "status": "fail", "ok": False}, "public_errors": [head_drift]}
    if t["pr"] is not None and t["head_sha"] and t["path"] and Path(t["path"]).is_dir():
        fetch_pr_commit(t["path"], t["pr"], t["head_sha"], t["base_branch"])
    runner = run_layer_a_fn or run_phase_3a_local
    extra = {"progress_cb": progress_cb} if progress_cb is not None and accepts_progress_cb(runner) else {}
    started = time.monotonic()
    try:
        fields = runner(t["path"] or t["slug"], head_sha=t["head_sha"], base_ref=p3a_base_ref(t),
                        holdout_dir=holdout_dir_path(t["tenant"]), timeout=timeout, **unit_field(t["unit"]), **extra)
    except Exception as exc:  # any runner crash fails the gate closed, with a barrier-scrubbed reason
        return {"local_layer_a": {**P3A_SKIPPED_LOCAL, "status": "fail", "ok": False},
                "public_errors": [f"Phase 3a local checks could not run: {scrub_public(str(exc))}"]}
    return with_local_duration(fields, time.monotonic() - started)


def p3a_pr_metadata(t: dict[str, Any], pr_gate_fn: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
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
                      f"metadata; Phase 3a fails closed")
    t["base_branch"] = base
    return gate, None


def p3a_head_drift(t: dict[str, Any]) -> Optional[str]:
    """For a local target: an error unless ``refs/heads/<branch>`` is exactly ``head_sha``."""
    if not t["local"]:
        return None
    tip = git_ok(t["path"], ["rev-parse", "--verify", "-q", f"refs/heads/{t['branch']}^{{commit}}"]) \
        if t["path"] and Path(t["path"]).is_dir() else None
    if tip is not None and tip.lower() == t["head_sha"]:
        return None
    return f"head_drift: refs/heads/{t['branch']} is not at the expected head_sha {t['head_sha'][:12]}"


def p3a_unpinned(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any]) -> dict[str, Any]:
    """No full head SHA could be pinned: no receipt; ``skipped`` only when nothing deterministic needs to run."""
    local = mapping_or_empty(fields.get("local_layer_a"))
    errors = [str(e) for e in fields.get("public_errors") or []]
    if ci["status"] in ("fail", "pending"):
        return p3a_result(t, ci["status"], reasons=list(ci["reasons"]))
    if local.get("status") == "skipped" and not errors:
        return p3a_result(t, "skipped", reasons=["no full head_sha to pin; nothing deterministic to check"])
    res = p3a_result(t, "fail", reasons=errors or ["Phase 3a could not be pinned to a full head_sha"])
    res.update(public_errors=errors)
    return res


def run_deterministic_verify(
    repo_spec: str,
    tenant: str,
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
    run_layer_a_fn: Any = None,
    pr_gate_fn: Any = None,
    unit: Optional[str] = None,
) -> dict[str, Any]:
    """Phase 3a: the synchronous, zero-LLM, fail-closed deterministic gate before any Phase 3b card.

    Resolves the target (``pr_number`` XOR ``branch`` + full ``head_sha``), the effective ``rigor`` and the
    ``gate_verify_on_ci`` CI pre-gate policy. A PR target's actual base branch always comes from live PR metadata
    (`inspect_pr_gate`, whatever the policy); an unresolvable base fails closed. A passing ``deterministic_verify``
    receipt for exactly this target, base branch and ``head_sha`` is reused unless ``force_rerun``. Otherwise a
    required remote CI pre-gate (live `inspect_pr_gate`)
    that fails or is pending is recorded and returned without running local checks; else `run_phase_3a_local`
    checks the exact commit in a private alternates-backed clone. The barrier-safe receipt is logged to `trail.db`
    (``decision="deterministic_verify"``) and, on ``pass``, the earned fast path is returned as
    ``verification_mode``. ``status`` is ``pass``, ``fail``, ``pending`` or (nothing to pin and nothing to check)
    ``skipped``. ``unit`` (validated before anything runs) scopes the hidden scenarios to ``holdout/<unit>/``
    (`harness.resolve_holdout_scope`), is stamped on the receipt and returned additively, and a receipt is only reused
    for the same unit. ``ValueError`` on an unregistered repo or invalid target / rigor / policy / unit.

    While it runs, a barrier-safe live progress snapshot (`trail.LiveCheckTracker`: pillar states, per-hook status and
    timings) is published for `GET /cards` and always removed in a ``finally``; the receipt records the overall,
    CI pre-gate, Layer A, formal and per-hook wall ``duration_s`` (plus hook ``timeout_s``).
    """
    validate_tenant_slug(tenant)
    clean_unit = optional_unit(unit)
    repo = facade().get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    t = p3a_target(repo, tenant, pr_number, branch, base_branch, head_sha, rigor, gate_verify_on_ci, clean_unit)
    live = p3a_live_tracker(t)
    try:
        return p3a_run(t, live, head_sha=head_sha, impl_card_id=impl_card_id, has_ui=has_ui,
                       pure_core_globs=pure_core_globs, force_rerun=force_rerun, timeout=timeout, actor=actor,
                       run_layer_a_fn=run_layer_a_fn, pr_gate_fn=pr_gate_fn)
    finally:
        live.clear()


def p3a_live_tracker(t: dict[str, Any]) -> LiveCheckTracker:
    """Publish this run's live Phase 3a progress snapshot (best effort; removed by the caller's ``finally``)."""
    return LiveCheckTracker.start(
        tenant=t["tenant"], repo=t["slug"], repo_slug=t["slug"], target_mode=t["target_mode"], pr_number=t["pr"],
        branch=t["branch"], base_branch=t["base_branch"], head_sha=t["head_sha"], ci_policy=t["policy"],
        ci_required=t["ci_required"],
    )


def p3a_ci(t: dict[str, Any], live: LiveCheckTracker, pr_gate_fn: Any,
           head_sha: Any) -> tuple[dict[str, Any], Optional[str]]:
    """``(ci_gate, base_error)``: live PR metadata plus the timed remote CI pre-gate (``duration_s`` when required)."""
    live.pillar("ci", "running" if t["ci_required"] else "skipped")
    started = time.monotonic()
    gate, base_error = p3a_pr_metadata(t, pr_gate_fn)  # before receipt reuse and local checks, for every policy
    ci = evaluate_ci_pre_gate(policy=t["policy"], rigor=t["rigor"], target_mode=t["target_mode"],
                              pr_gate_result=gate if t["ci_required"] else None,
                              expected_head_sha=t["head_sha"] or head_sha)
    if t["ci_required"]:
        ci = {**ci, "duration_s": round(time.monotonic() - started, 3)}
        live.pillar("ci", ci["status"])
    live.update(head_sha=t["head_sha"], base_branch=t["base_branch"])
    return ci, base_error


def p3a_run(t: dict[str, Any], live: LiveCheckTracker, *, head_sha: Optional[str], impl_card_id: Optional[str],
            has_ui: Optional[bool], pure_core_globs: Optional[list[str]], force_rerun: bool, timeout: int,
            actor: str, run_layer_a_fn: Any, pr_gate_fn: Any) -> dict[str, Any]:
    started = time.monotonic()
    ci, base_error = p3a_ci(t, live, pr_gate_fn, head_sha)
    if t["head_sha"] is None:
        fields = p3a_local(t, run_layer_a_fn=run_layer_a_fn, timeout=timeout, head_drift=base_error)
        return p3a_unpinned(t, ci, fields)
    # before any receipt reuse: an unresolved PR base or a moved local branch never reuses an old pass
    drift = base_error or p3a_head_drift(t)
    may_reuse = not force_rerun and drift is None and (not t["ci_required"] or ci["status"] == "pass")
    reused = p3a_reuse(t, ci if t["ci_required"] else None) if may_reuse else None
    if reused is not None and not reused[2]:
        decision_id, receipt, _ = reused
        return p3a_result(t, "pass", receipt=receipt, decision_id=decision_id, reused=True,
                          mode=p3a_mode(t, receipt, has_ui, pure_core_globs))
    if reused is not None:
        receipt = reused[1]
    elif ci["status"] in ("fail", "pending"):
        receipt = p3a_receipt(t, ci, {"local_layer_a": P3A_SKIPPED_LOCAL, "has_ui": has_ui},
                              duration_s=time.monotonic() - started)
    else:
        live.pillar("harness", "running")
        fields = p3a_local(t, run_layer_a_fn=run_layer_a_fn, timeout=timeout, head_drift=drift,
                           progress_cb=live.progress)
        live.pillar("harness", status_of_local(fields))
        receipt = p3a_receipt(t, ci, {**fields, "has_ui": has_ui,
                                      **({"pure_core_globs": pure_core_globs} if pure_core_globs else {})},
                              duration_s=time.monotonic() - started)
    decision_id = facade()._p3a_log(t, receipt, impl_card_id=impl_card_id, actor=actor)
    fail, waiting = phase_3a_blocking_reasons(receipt)
    return p3a_result(t, receipt["status"], receipt=receipt, decision_id=decision_id, reasons=fail + waiting,
                      mode=p3a_mode(t, receipt, has_ui, pure_core_globs))


def status_of_local(fields: Any) -> str:
    local = fields.get("local_layer_a") if isinstance(fields, Mapping) else None
    status = local.get("status") if isinstance(local, Mapping) else None
    return status if status in ("pass", "fail", "skipped") else "fail"


def p3a_proven_line(receipt: Mapping[str, Any]) -> str:
    hooks = [h for h in receipt.get("hook_results") or [] if isinstance(h, Mapping)]
    passed = sum(1 for h in hooks if h.get("ok") is True)
    ci = mapping_or_empty(receipt.get("ci_gate")).get("status")
    formal = mapping_or_empty(receipt.get("formal_spec")).get("status")
    return (f"- Proven on this head: {passed}/{len(hooks)} required hooks passed (unit tests, lint, type checks and "
            f"every other declared check), Doctor and CQS ok, formal specs `{formal}`, no gate loosening, remote CI "
            f"pre-gate `{ci}`\n")


def phase_3a_sections(gate: Optional[Mapping[str, Any]]) -> tuple[str, str]:
    """``(diff_stamp, blackbox_stamp)`` for a passing pinned Phase 3a receipt; the Diff stamp never names the harness
    directory or hidden scenarios. ``("", "")`` when Phase 3a did not pass with a recorded receipt."""
    if not gate or gate.get("status") != "pass" or not gate.get("decision_id") or not gate.get("receipt"):
        return "", ""
    receipt, did = gate["receipt"], stamp_token(gate["decision_id"], "unknown")
    title = "\n## Phase 3a Deterministic Gate Receipt\n"
    pin = f"- Receipt: `{did}` (`deterministic_verify`, status `pass`) pinned to head `{receipt['head_sha']}`\n"
    record = f"Record `phase_3a_receipt: {did}` in your metadata.\n"
    if receipt.get("harness_present") is not True:
        diff = title + pin + "- No verification harness: Phase 3a proved no tests, lint or type checks here; run the full Code Check.\n"
        bb_rule = "- Nothing deterministic was proven locally; run Layer A and Layer B as usual. "
        return diff, title + pin + bb_rule + record
    proven = p3a_proven_line(receipt)
    diff = (title + "### Phase 3a Deterministic Gate (Passed — Do Not Re-Run)\n" + pin + proven
            + "- Do NOT re-run unit tests, `ruff`, `mypy`, hooks, formal specs or other deterministic checks already "
              "proven on this head. Run a targeted command ONLY to reproduce a specific new bug or counterexample you "
              "found in the diff.\n")
    bb = (title + "### Phase 3a Deterministic Gate (Passed — Layer B Only)\n" + pin + proven
          + "- Do NOT re-run Doctor, `.factonio/` hooks, unit tests, lint, type checks, formal specs or CQS already "
            "proven on this head. Execute ONLY Layer B: prose Holdouts, interactive, exploratory and UI scenarios. "
          + record)
    return diff, bb


def p3a_blocked(gate: dict[str, Any]) -> dict[str, Any]:
    """Phase 3a ``fail`` / ``pending``: zero Phase 3b cards."""
    return {
        **gate,
        "ok": False,
        "blocked_by": "deterministic_gate",
        "phase_3a_blocked": True,
        "phase_3a_decision_id": gate["decision_id"],
        "phase_3a_receipt": gate["receipt"],
        "phase_3a_reasons": list(gate["reasons"]),
        "phase_3a": p3a_summary(gate),
        "spawned_cards": [],
        **verify_task_ids(None, None),
        "blackbox_card_id": None,
        "panel": None,
    }


def p3a_summary(gate: Mapping[str, Any]) -> dict[str, Any]:
    """Compact scrubbed Phase 3a summary for results and the `spawn_verify` row (no receipt body)."""
    receipt = mapping_or_empty(gate.get("receipt"))
    return scrub_public({
        "status": gate.get("status"),
        "decision_id": gate.get("decision_id"),
        "reused": gate.get("reused"),
        "head_sha": gate.get("head_sha"),
        "gate_verify_on_ci": gate.get("gate_verify_on_ci"),
        "ci_gate": mapping_or_empty(receipt.get("ci_gate")).get("status"),
        "local_layer_a": mapping_or_empty(receipt.get("local_layer_a")).get("status"),
        "formal_spec": mapping_or_empty(receipt.get("formal_spec")).get("status"),
        "harness_present": receipt.get("harness_present"),
        **unit_field(gate.get("unit")),
    })


def p3a_spawn_inputs(gate: dict[str, Any], fast_path: Optional[Mapping[str, Any]], rigor: str
                     ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]]]:
    """``(mode, layer_a_evidence)``. A real Phase 3a receipt is authoritative: the mode and Layer A evidence come
    only from it (a caller's ``fast_path`` can never override it). Without a receipt the caller's ``fast_path``
    still applies (backward compatible)."""
    receipt = gate.get("receipt")
    if fast_path is not None and not receipt:
        return verification_mode(fast_path, rigor), fast_path
    mode = gate.get("verification_mode")
    local = mapping_or_empty(receipt).get("local_layer_a")
    return mode, ({"layer_a_result": local} if mode is not None else None)


def p3a_spawned(res: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
    panel = res.get("panel") or {}
    lanes = panel.get("lanes") or [res]
    ids = [lane.get(k) for lane in lanes for k in ("verify_code_task_id", "verify_behavior_task_id")]
    return {**res, "phase_3a_status": gate["status"], "phase_3a_decision_id": gate["decision_id"],
            "phase_3a": p3a_summary(gate), "spawned_cards": [i for i in ids if i]}
