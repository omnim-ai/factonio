"""CLI subcommand registration (`hermes factonio ...`) as a declarative `CommandSpec` registry."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, NoReturn, Optional

from ..arena.arena import ARENA_TARGETS, evaluate_arena, spawn_arena
from ..config.config import (
    DESIGN_PROVIDERS,
    OPT_IN_PHASES,
    check_cross_model_warning,
    in_worker_context,
    list_repos,
    resolve_all_phase_models,
    resolve_phase_model,
    MERGE_METHODS,
    resolve_default_gate_verify_on_ci,
    resolve_default_merge_method,
    resolve_default_publish_policy,
    resolve_gate_verify_on_ci,
    resolve_generated_rebuild_command,
    resolve_merge_method,
    resolve_publish_policy,
    resolve_repo_max_retries,
    resolve_rigor,
    resolve_verify_panel,
    strict_generated_rebuild_command,
    strict_overlap_rebase_policy,
)
from ..evals.eval_skills import add_eval_arguments, run_eval_cli
from ..harness import (
    ARCH_STARTER_STACKS,
    DEFAULT_HOOK_TIMEOUT,
    DEFAULT_STARTER_BACKEND,
    DEFAULT_STARTER_NAME,
    FORMAL_STARTER_BACKENDS,
    O11Y_STARTER_STACKS,
    STORAGE_ADVISORY_TEXT,
    approve_harness,
    audit_harness,
    bootstrap_verify_harness,
    check_harness,
    harness_env,
    harness_setup,
    migrate_harness,
    prove_probe_sensitivity,
    prove_red_before_green,
    run_mechanical_checks,
    scaffold_arch_starter,
    scaffold_structure_starter,
    scaffold_flag_starter,
    scaffold_formal_starter,
    scaffold_o11y_starter,
    show_harness,
    verify_formal_model,
    verify_formal_trace,
)
from ..harness.structure_starter import STRUCTURE_STARTER_STACKS
from ..repos.cache_gc import SELECTORS as CACHE_SELECTORS, cache_status, prune_caches
from ..repos.issues import triage_repo_issues
from ..repos.worktrees import SIZE_NOTE, human_size
from ..metrics import RANGE_SECONDS, capture_metrics_snapshot, compute_metrics, default_kanban_db_path
from ..orchestrator import (
    WORKSTREAM_MODES,
    evaluate_verification_panel,
    spawn_verification_pair,
    start_workstream,
    workstream_status,
)
from ..setup.profile_setup import init_factonio_profile, run_doctor
from ..repos import (
    CountersignConflictError,
    CountersignForgeError,
    CountersignOwnerOnlyError,
    CountersignUnavailableError,
    RepoNotFoundError,
    add_repo,
    archive_workstream,
    audit_worktrees,
    close_pr,
    countersign_change,
    inspect_change_gate,
    inspect_stack_gate,
    land_change,
    owner_only_fields_error,
    prune_safe_worktrees,
    publish_pr,
    strip_regenerable_worktrees,
    remove_repo,
    restack_pr,
    restack_stack,
    revoke_countersign,
    update_repo,
)
from ..foundation.store_kanban import resolve_env_workstream
from ..runtime.otlp_sinks import (
    WorkstreamExport,
    export_traces_url,
    export_workstreams,
    save_telemetry,
    send_lines,
    telemetry_status,
    telemetry_updates,
    write_export_file,
)
from ..trail import (
    RECALL_DEFAULT_LIMIT,
    audit_trail_evidence,
    recall_decisions,
    render_recall_markdown,
    render_recall_text,
    render_trail_audit_markdown,
    render_trail_audit_text,
    metrics_history_payload,
    render_metric_snapshots_text,
    render_trail_markdown,
    render_trail_text,
    trail_payload,
)
from ..foundation.validators import (
    MODEL_PHASE_SELECTORS,
    effective_opt_ins,
    resolve_model_phase_selector,
    validate_full_sha,
)
from ..foundation.vocabulary import (
    CLOSE_CHANGE_REASONS,
    FORGE_IDS,
    LAND_METHODS,
    OPT_IN_STATES,
    REPO_OPT_IN_FIELDS,
    canonical_glossary_phase,
)


def _cli_trail_context() -> dict[str, Any]:
    """Trail workstream/card/actor for CLI-originated rows, from the Kanban worker env when present."""
    card = os.environ.get("HERMES_KANBAN_TASK") or None
    return {
        "workstream": resolve_env_workstream(),
        "card_id": card,
        "actor": "worker" if card else "orchestrator",
    }


def _publish_policy_label(repo: dict[str, Any]) -> str:
    """Effective publish policy for display; legacy entries inherit the global default."""
    try:
        return resolve_publish_policy(repo=repo)
    except ValueError:
        return "invalid"


def _publish_policy_errors(repos: dict[str, Any]) -> list[str]:
    """Every persisted publish-policy problem (global default and per-repo, ``null``/``""`` included)."""
    errors: list[str] = []
    try:
        resolve_default_publish_policy()
    except ValueError as exc:
        errors.append(str(exc))
    for slug, r in sorted(repos.items()):
        if isinstance(r, dict) and "publish_policy" in r:
            try:
                resolve_publish_policy(repo={**r, "slug": r.get("slug") or slug})
            except ValueError as exc:
                errors.append(str(exc))
    return errors


def _effective_per_repo(
    repos: dict[str, Any], resolve_default: Callable[[], str], resolve: Callable[..., str],
) -> tuple[dict[str, Optional[str]], list[str]]:
    """``({slug: effective value or None}, errors)`` via a strict resolver pair, inherited default included."""
    effective: dict[str, Optional[str]] = {}
    errors: list[str] = []
    try:
        resolve_default()
    except ValueError as exc:
        errors.append(str(exc))
    for slug, r in sorted(repos.items()):
        try:
            effective[slug] = resolve(repo={**r, "slug": r.get("slug") or slug} if isinstance(r, dict) else None)
        except ValueError as exc:
            effective[slug] = None
            if str(exc) not in errors:
                errors.append(str(exc))
    return effective, errors


def _effective_ci_pre_gates(repos: dict[str, Any]) -> tuple[dict[str, Optional[str]], list[str]]:
    """Effective ``gate_verify_on_ci`` per Repository (see `_effective_per_repo`)."""
    return _effective_per_repo(repos, resolve_default_gate_verify_on_ci, resolve_gate_verify_on_ci)


def _effective_merge_methods(repos: dict[str, Any]) -> tuple[dict[str, Optional[str]], list[str]]:
    """Effective ``merge_method`` per Repository (see `_effective_per_repo`)."""
    return _effective_per_repo(repos, resolve_default_merge_method, resolve_merge_method)


def _merge_method_label(repo: dict[str, Any]) -> str:
    """Effective merge method for display; ``invalid`` when a stored value fails closed."""
    try:
        return resolve_merge_method(repo=repo)
    except ValueError:
        return "invalid"


# --- Shared CLI output / error / exit helpers -------------------------------------------------------------


def _emit_json(data: Any) -> None:
    """Print the machine-readable JSON contract every `--json` path shares."""
    print(json.dumps(data, indent=2, default=str))


def _emit_error_and_exit(message: Any, as_json: bool, *, stream: Any = None, code: int = 1) -> NoReturn:
    """Report a fail-closed CLI error as ``{"ok": false, "error": ...}`` JSON or ``Error: ...`` text; exit ``code``."""
    if as_json:
        print(json.dumps({"ok": False, "error": str(message)}, indent=2))
    else:
        print(f"Error: {message}", file=stream if stream is not None else sys.stderr)
    sys.exit(code)


def _exit_unless(ok: Any) -> None:
    if not ok:
        sys.exit(1)


def _add_json_flag(parser: Any, help: str = "Output machine-readable JSON.") -> None:
    """Per-subcommand `--json`; ``SUPPRESS`` keeps a pre-subcommand `--json` from being clobbered."""
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=help)


def _print_audit(res: dict[str, Any]) -> None:
    for repo in res["repos"]:
        base = repo.get("base_ref") or "?"
        print(f"{repo.get('repo') or repo.get('slug')} ({repo['path']}) base={base}")
        if repo.get("error"):
            print(f"  Error: {repo['error']}")
            continue
        if repo.get("pr_error"):
            print(f"  Note: PR lookup skipped ({repo['pr_error']})")
        if not repo["worktrees"]:
            print("  (no linked worktrees)")
        for wt in repo["worktrees"]:
            age = "?" if wt.get("age_days") is None else f"{wt['age_days']}d"
            card = wt.get("active_card") or "-"
            size = ("" if wt.get("size_exact", True) else ">=") + wt["size_human"]
            print(
                f"  {wt['bucket']:<16} {size:>12} {age:>7}  {wt.get('branch') or '(detached)'}"
                f"  merged={wt['merged']} dirty={wt['dirty']} remote={wt['remote']} pr={wt['pr']} card={card}"
            )
            print(f"    {wt['path']}" + (f"  [{wt['hold_reason']}]" if wt.get("hold_reason") else ""))
    s = res["summary"]
    counts = " ".join(f"{k}={v}" for k, v in s["by_bucket"].items())
    total = ("" if s.get("size_exact", True) else ">=") + s["total_human"]
    print(f"\n{s['count']} worktrees, {total} total; {counts}")
    print(f"Note: {SIZE_NOTE}; '>=' marks a lower bound (measurement capped per worktree).")
    if s["by_bucket"].get("safe"):
        print(f"Reclaimable with --prune-safe: {_bound(s.get('safe_exact', True))}{s['safe_human']}")


def _bound(exact: Any) -> str:
    """``>=`` before a size that is only a lower bound (its measurement was capped or incomplete)."""
    return "" if exact else ">="


def _print_prune(res: dict[str, Any]) -> None:
    for item in res["removed"]:
        print(f"Removed {item['path']} ({_bound(item['size_exact'])}{item['size_human']}, {item['method']})")
        dropped = item.get("dropped_scratch") or []
        if dropped:
            print(f"        dropped untracked scratch: {', '.join(dropped)}")
    for item in res["held"]:
        print(f"Held    {item['path']} [{item['bucket']}: {item['hold_reason']}]")
    for item in res["errors"]:
        print(f"Error   {item['path']}: {item['error']}")
    print(f"\nReclaimed {_bound(res['reclaimed_exact'])}{res['reclaimed_human']} from {len(res['removed'])} "
          f"worktree(s); held {len(res['held'])}.")


def _print_visual_baseline_changes(res: dict[str, Any]) -> None:
    for change in res.get("visual_baseline_changes") or []:
        print(f"  visual_baseline_changes: {change['name']}: {', '.join(change.get('changed_files') or [])}")


def _print_stateful_core_gaps(res: dict[str, Any]) -> None:
    for gap in (res.get("stateful_core") or {}).get("gaps") or []:
        print(f"  stateful_core_gaps: {gap['path']} ({gap['stack']}): " + ", ".join(s["signal"] for s in gap["signals"]))


def _print_gap_report(res: dict[str, Any]) -> None:
    report = res.get("gap_report")
    if not report:
        return
    n = report["summary"]
    print(f"  gap_report: {n['gap']} gap(s), {n['optional_only']} optional-only, {n['waived']} waived, "
          f"{n['gated']} gated, {n['planned']} planned (advisory, non-blocking)")
    for cat in report["categories"]:
        _print_gap_category(cat)
    for entry in report["toolkit"]:
        if entry["action"] is not None:
            have = {"adopt": entry["adopted"], "migrate": entry["non_canonical"]}.get(entry["action"]) or []
            print(f"  toolkit: {entry['stack']} {entry['category']} {entry['action']}: "
                  f"{', '.join(have) or '-'} -> {', '.join(entry['canonical'])}")
    planned = [c["category"] for c in report["categories"] if c["status"] == "planned"]
    if planned:
        print(f"  planned: {', '.join(planned)} (Phase 2 seams)")


def _print_gap_category(cat: dict[str, Any]) -> None:
    actions = f"(actions: {', '.join(cat['actions']) or '-'})"
    if cat["status"] == "gap":
        print(f"  gap: {cat['category']} {actions}")
    elif cat["status"] == "optional_only":
        print(f"  optional_only: {cat['category']} [{', '.join(cat['optional_hooks'])}] {actions}")
    elif cat["status"] == "waived" and cat["waivers"]:
        print(f"  waived: {cat['category']} [{', '.join(w['label'] for w in cat['waivers'])}]: "
              + "; ".join(str(w["reason"]) for w in cat["waivers"]))


def _print_storage_advisories(codes: Any) -> None:
    for code in codes or []:
        print(f"  advisory: {code} ({STORAGE_ADVISORY_TEXT.get(code, '')})")


def _print_opt_in_opportunities(entries: list[dict[str, Any]]) -> None:
    if not entries:
        return
    print("  Opt-in checks (owner-only, per Repository, default off):")
    for e in entries:
        enable = ""
        if e["setting"] == "off":
            how = f"{e['command']} (or Dashboard Repo Policy Settings)" if e["command"] else (
                "register the Repository first (hermes factonio add)")
            enable = f" | enable: {how}"
        print(f"    {e['title']} ({e['category']}): {e['setting']} | detected: {', '.join(e['signals']) or 'none'}{enable}")


def _print_harness_init(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"Refused: {res['error']}")
        return
    proof = res.get("proof") or {}
    m = res["manifest"]
    if proof.get("ran") and not proof.get("ok"):
        restored = "" if res.get("dry_run") else "; restored the prior .factonio/ state"
        print(f"Proof FAILED: nothing written for {res['repo']}{restored}")
    else:
        verb = "Would write" if res.get("dry_run") else ("Overwrote" if res.get("overwritten") else "Wrote")
        print(f"{verb} {res['verify_md']} and {res['harness_json']}")
    print(
        f"  Stack: {', '.join(m['stack']) or '-'} | features={len(m['feature_map'])} hooks={len(m['hooks'])}"
        f" routes={len(m['discovered_surfaces']['routes'])} cli={len(m['discovered_surfaces']['cli_commands'])}"
    )
    _print_opt_in_opportunities(res.get("opt_in_opportunities") or [])
    if proof.get("ran"):
        doctor, hooks = proof.get("doctor") or {}, proof.get("hooks") or {}
        print(
            f"  Proof: {'OK' if proof.get('ok') else 'FAILED'} | doctor={doctor.get('ran', 0)} "
            f"hooks={hooks.get('passed', 0)}/{hooks.get('ran', 0)} evidence_survived={proof.get('evidence_survived')}"
        )
        for err in proof.get("errors") or []:
            print(f"  Error: {err}")
    _print_storage_advisories(res.get("storage_advisories"))
    if res.get("dry_run"):
        print("\n" + res["verify_md_content"])


def _print_harness_show(res: dict[str, Any]) -> None:
    if not res.get("ok"):
        print(f"Error: {res.get('error')}")
        return
    print(res.get("verify_md_content") or "")
    if res.get("harness_json"):
        print(f"(manifest: {res['harness_json']}, schema_version={(res.get('manifest') or {}).get('schema_version')})")


def _print_harness_check(res: dict[str, Any]) -> None:
    print(f"{'OK' if res['ok'] else 'FAIL'}: {res['repo']} harness ({res['mode']})")
    for err in res["errors"]:
        print(f"  Error: {err}")
    for warn in res["warnings"]:
        print(f"  Warning: {warn}")
    for label, block in (("Doctor", res.get("doctor")), ("Hooks", res.get("hook_results"))):
        for r in (block or {}).get("results", []):
            name = r.get("name") or r["command"]
            print(f"  {label}: [{'OK  ' if r['ok'] else 'FAIL'}] {name} (exit {r['exit_code']})")
    for inv in (res.get("formal_invariants") or {}).get("invariants") or []:
        since = f" since {str(inv.get('sync_commit'))[:12]}" if inv.get("sync_commit") else ""
        print(f"  formal_spec: [{inv.get('status')}] {inv.get('name')} covers {', '.join(inv.get('covers') or [])}{since}")
    for r in (res.get("read_only_probes_results") or {}).get("results") or []:
        why = "" if r["ok"] else " (" + "; ".join(r.get("reasons") or []) + ")"
        print(f"  Read-Only Probe: [{'OK  ' if r['ok'] else 'FAIL'}] {r.get('feature')}: {r.get('command')}{why}")
    _print_visual_baseline_changes(res)
    _print_storage_advisories((res.get("storage") or {}).get("advisories"))


def _print_harness_prove_red(res: dict[str, Any]) -> None:
    verdict = "RED PROVEN" if res.get("red_proven") else "NOT PROVEN"
    print(f"{verdict}: {res['repo']} `{res.get('command')}` vs base {str(res.get('base_commit') or '-')[:12]}")
    for label, key in (("HEAD", "head_result"), ("base", "base_result")):
        r = res.get(key) or {}
        if r:
            print(f"  {label}: exit {r.get('exit_code')}{' (timed out)' if r.get('timed_out') else ''}")
    if res.get("test_files"):
        print("  Overlaid test files: " + ", ".join(res["test_files"]))
    for err in res.get("errors") or []:
        print(f"  Error: {err}")


def _print_harness_prove_sensitivity(res: dict[str, Any]) -> None:
    flag = " (vacuous)" if res.get("vacuous") else " (unrunnable)" if res.get("unrunnable") else ""
    print(f"{'SENSITIVE' if res.get('sensitive') else 'NOT SENSITIVE'}{flag}: {res['repo']}")
    for label, key in (("positive", "positive_result"), ("negative", "negative_result")):
        r = res.get(key) or {}
        if r:
            print(f"  {label}: exit {r.get('exit_code')}{' (timed out)' if r.get('timed_out') else ''}")
    for err in res.get("errors") or []:
        print(f"  Error: {err}")


def _print_harness_verify_trace(res: dict[str, Any]) -> None:
    flag = " (unrunnable)" if res.get("unrunnable") else ""
    print(f"{'PASS' if res.get('ok') else 'FAIL'}{flag}: {res['repo']} trace replay of {res.get('spec')} "
          f"({res.get('trace_count', 0)} trace(s), {res.get('record_count', 0)} record(s), "
          f"exit {res.get('exit_code')})")
    for err in res.get("errors") or []:
        print(f"  Error: {err}")


def _print_harness_verify_model(res: dict[str, Any]) -> None:
    flag = " (unrunnable)" if res.get("unrunnable") else ""
    steps = ", ".join(f"{s['name']} {'ok' if s['ok'] else 'FAILED'}" for s in res.get("steps") or []) or "none"
    print(f"{'PASS' if res.get('ok') else 'FAIL'}{flag}: {res['repo']} {res.get('formal_backend')} model check of "
          f"{res.get('spec')} (steps: {steps}; exit {res.get('exit_code')})")
    for err in res.get("errors") or []:
        print(f"  Error: {err}")


def _print_harness_run_mechanical_checks(res: dict[str, Any]) -> None:
    la = res.get("mechanical_checks_result") or {}
    scenarios = res.get("holdout_scenarios")
    inventory = "unclassified" if scenarios is None else f"{len(scenarios)} prose scenario(s)"
    print(f"{'PASS' if res.get('ok') else 'FAIL'}: {res['repo']} Mechanical Checks Repository checks "
          f"(hidden scenarios: {inventory}; never executed)")
    if res.get("unit"):
        print(f"  unit: {res['unit']}")
    for key in ("harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync"):
        print(f"  {key}: {la.get(key)}")
    for err in res.get("errors") or []:
        print(f"  Error: {err}")


def _fmt_cmd(cmd: Any) -> str:
    return shlex.join(cmd) if isinstance(cmd, list) and all(isinstance(c, str) for c in cmd) else str(cmd)


def _approval_command_lines(commands: dict[str, Any]) -> list[str]:
    lines = [f"  setup_command: {_fmt_cmd(commands['setup_command'])}"] if commands.get("setup_command") else []
    lines += [f"  setup_steps: ({step.get('cwd')}) {_fmt_cmd(step.get('argv'))}"
              for step in commands.get("setup_steps") or [] if isinstance(step, dict)]
    lines += [f"  {key}: {json.dumps(commands[key], sort_keys=True)}" for key in ("cache_env", "runtime")
              if commands.get(key) is not None]
    for source in ("doctor", "hooks", "mutation_proofs", "read_only_probe_commands"):
        lines += [f"  {source}: {_fmt_cmd(cmd)}" for cmd in commands.get(source) or []]
    for probe in commands.get("sensitivity_probes") or []:
        pair = f"{_fmt_cmd(probe.get('command'))} / {_fmt_cmd(probe.get('negative_command'))}"
        lines.append(f"  sensitivity_probes: {pair}")
    return lines


def _print_harness_approve(res: dict[str, Any]) -> None:
    if res.get("revoked"):
        print(f"REVOKED: {res['repo']} harness approval ({res['approval_key']}; previous digest "
              f"{res.get('previous_digest') or '-'})")
        return
    at = f" at {res['ref']} ({str(res.get('commit') or '')[:12]})" if res.get("ref") else ""
    print(f"APPROVED: {res['repo']} harness commands{at} ({res['approval_key']})")
    print(f"  sha256: {res['digest']}")
    for line in _approval_command_lines(res.get("commands") or {}) or ["  (no auto-executed commands)"]:
        print(line)


_AUDIT_LIST_KEYS = (
    "uncovered_changed_files", "stale_features", "orphaned_globs",
    "new_routes", "removed_routes", "new_cli_commands", "removed_cli_commands",
)


def _print_harness_audit(res: dict[str, Any]) -> None:
    print(f"{res['severity'].upper()}: {res['repo']} harness drift (base={str(res.get('base_commit') or '-')[:12]})")
    for key in _AUDIT_LIST_KEYS:
        if res.get(key):
            print(f"  {key}: {', '.join(res[key])}")
    for inv in res.get("stale_invariants") or []:
        print(
            f"  stale_invariants: {inv['name']} ({inv.get('sync_source')} {str(inv.get('sync_commit') or '-')[:12]}): "
            + ", ".join(inv.get("changed_files") or [])
        )
    for dead in res.get("dead_cover_globs") or []:
        print(f"  dead_cover_globs: {dead['hook']}: {dead['glob']}")
    for item in res.get("unresolved_sync_commits") or []:
        print(f"  unresolved_sync_commits: {item['name']}: {item['sync_commit']}")
    _print_visual_baseline_changes(res)
    _print_stateful_core_gaps(res)
    classification = (res.get("drift_classification") or {}).get("classification")
    if classification and classification != "clean":
        print(f"  classification: {classification}")
    _print_gap_report(res)
    for warn in res.get("warnings") or []:
        print(f"  Warning: {warn}")
    for rec in res.get("recommendations") or []:
        print(f"  -> {rec}")


def _print_harness_migrate(res: dict[str, Any]) -> None:
    if res.get("already_current"):
        print(f"OK: {res['repo']} harness is already schema_version {res.get('schema_version')} (nothing written)")
        return
    verb = "WOULD MIGRATE" if res.get("dry_run") else "MIGRATED"
    print(f"{verb}: {res['repo']} harness schema_version {res.get('from_schema_version')} -> "
          f"{res.get('schema_version')}")
    if res.get("converted_setup_command"):
        print("  setup_command -> setup_steps")
    if res.get("verify_md_updated"):
        print("  verify.md schema header updated")
    if res.get("approval_reminder"):
        print(f"  -> {res['approval_reminder']}")


def _print_harness_env(res: dict[str, Any]) -> None:
    for name, value in res["env"].items():
        quoted = "'" + value.replace("'", "'\"'\"'") + "'"
        print(f"export {name}={quoted}")
    for warn in res["warnings"]:
        print(f"Warning: {warn}", file=sys.stderr)


def _print_harness_setup(res: dict[str, Any]) -> None:
    setup = res["setup"]
    print(f"{'OK' if res['ok'] else 'FAIL'}: {res['repo']} setup {setup['status']} ({res['approval_key']}; exit "
          f"{setup['exit_code']}{', timed out' if setup['timed_out'] else ''}; {setup['duration_s']}s)")
    for line in ([f"Error: {res['label']}: {res['error']}"] if res.get("error") else []) + \
            [f"Warning: {w}" for w in res["warnings"]]:
        print(f"  {line}")
    for stream in ("stdout", "stderr"):
        if not res["ok"] and res.get(stream):
            print(f"  {stream}:\n{res[stream]}")


def _print_harness_formal_starter(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"REFUSED: {res['repo']} formal starter: {res.get('error')} (nothing written)")
        return
    verb = "WOULD WRITE" if res.get("dry_run") else "WROTE"
    print(f"{verb}: {res['repo']} {res['stack']} {res.get('backend', 'quint')} formal starter `{res['name']}` "
          f"({len(res['files'])} files)")
    for item in res["files"]:
        print(f"  {item['role']}: {item['path']}")
    print(f"  run emitter: {res['run_emitter']}")
    for step in res.get("next_steps") or []:
        print(f"  next: {step}")
    for item in res["files"] if res.get("dry_run") else []:
        print(f"\n--- {item['path']} ---\n{item['content']}", end="")


def _print_harness_o11y_starter(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"REFUSED: {res['repo']} o11y starter: {res.get('error')} (nothing written)")
        return
    verb = "WOULD WRITE" if res.get("dry_run") else "WROTE"
    print(f"{verb}: {res['repo']} {res['stack']} o11y starter ({len(res['files'])} file)")
    for item in res["files"]:
        print(f"  {item['role']}: {item['path']}")
    print(f"  run demo: {res['run_demo']}")
    for step in res["next_steps"]:
        print(f"  next: {step}")
    print(f"  suggested hook: {json.dumps(res['suggested_hook'])}")
    for item in res["files"] if res.get("dry_run") else []:
        print(f"\n--- {item['path']} ---\n{item['content']}", end="")


def _print_harness_flag_starter(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"REFUSED: {res['repo']} flag starter: {res.get('error')} (nothing written)")
        return
    verb = "WOULD WRITE" if res.get("dry_run") else "WROTE"
    print(f"{verb}: {res['repo']} flag starter ({len(res['files'])} files)")
    for item in res["files"]:
        print(f"  {item['role']}: {item['path']}")
    print(f"  run audit: {res['run_audit']}")
    for step in res["next_steps"]:
        print(f"  next: {step}")
    print(f"  hook: {json.dumps(res['hook'])}")
    for item in res["files"] if res.get("dry_run") else []:
        print(f"\n--- {item['path']} ---\n{item['content']}", end="")


def _print_harness_arch_starter(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"REFUSED: {res['repo']} architecture starter: {res.get('error')} (nothing written)")
        return
    verb = "WOULD WRITE" if res.get("dry_run") else "WROTE"
    print(f"{verb}: {res['repo']} {res['stack']} architecture starter ({len(res['files'])} files)")
    for item in res["files"]:
        print(f"  {item['role']}: {item['path']}")
    print(f"  run check: {res['run_check']}")
    for step in res["next_steps"]:
        print(f"  next: {step}")
    print(f"  suggested hook: {json.dumps(res['suggested_hook'])}")
    for item in res["files"] if res.get("dry_run") else []:
        print(f"\n--- {item['path']} ---\n{item['content']}", end="")


def _print_harness_structure_starter(res: dict[str, Any]) -> None:
    if res.get("refused"):
        print(f"REFUSED: {res['repo']} structure starter: {res.get('error')} (nothing written)")
        return
    verb = "WOULD WRITE" if res.get("dry_run") else "WROTE"
    print(f"{verb}: {res['repo']} {res['stack']} structure starter ({len(res['files'])} files)")
    for item in res["files"]:
        print(f"  {item['role']}: {item['path']}")
    print(f"  run check: {res['run_check']}")
    for step in res["next_steps"]:
        print(f"  next: {step}")
    for hook in res["suggested_hooks"]:
        print(f"  suggested hook: {json.dumps(hook)}")
    for item in res["files"] if res.get("dry_run") else []:
        print(f"\n--- {item['path']} ---\n{item['content']}", end="")


_HARNESS_PRINTERS: dict[str, Callable[[dict[str, Any]], None]] = {
    "init": _print_harness_init,
    "show": _print_harness_show,
    "check": _print_harness_check,
    "audit": _print_harness_audit,
    "prove-red": _print_harness_prove_red,
    "prove-sensitivity": _print_harness_prove_sensitivity,
    "verify-trace": _print_harness_verify_trace,
    "verify-model": _print_harness_verify_model,
    "run-mechanical-checks": _print_harness_run_mechanical_checks,
    "approve": _print_harness_approve,
    "migrate": _print_harness_migrate,
    "env": _print_harness_env,
    "setup": _print_harness_setup,
    "formal-starter": _print_harness_formal_starter,
    "o11y-starter": _print_harness_o11y_starter,
    "flag-starter": _print_harness_flag_starter,
    "arch-starter": _print_harness_arch_starter,
    "structure-starter": _print_harness_structure_starter,
}


def _print_harness(action: str, res: dict[str, Any]) -> None:
    _HARNESS_PRINTERS.get(action, _print_harness_audit)(res)


def _target_badge(item: dict[str, Any]) -> str:
    """``owner/repo#N`` for a PR target, ``owner/repo@branch`` for an unpublished local branch, else ``""``."""
    pr = item.get("pr") or {}
    if pr:
        return f"{pr.get('repo')}#{pr.get('number')}"
    local = item.get("local_target") or {}
    if local:
        return f"{local.get('repo') or ''}@{local.get('branch')}"
    return ""


def _print_panel(res: dict[str, Any]) -> None:
    badge = _target_badge(res)
    pr_label = f" {badge}" if badge else ""
    merge = "merge allowed" if res.get("merge_allowed") else "merge blocked"
    print(f"{str(res['consensus']).upper()}: Verification Panel {res['panel_id']}{pr_label} ({merge})")
    print(f"  Vendors: {', '.join(res.get('vendors') or []) or '-'} | {res.get('reason')}")
    local = res.get("local_target") or {}
    if local:
        print(f"  Local target: {local.get('branch')} (base {local.get('base_branch') or '-'}) at {local.get('head_sha')}")
    for lane in res.get("lanes") or []:
        verdict = lane.get("verdict") or "-"
        phase = canonical_glossary_phase(str(lane.get("phase")))
        print(f"  {lane.get('task_id')} | {lane.get('status'):<8} | {phase:<15} | {lane.get('vendor')} ({lane.get('model')}) -> {verdict}")
    if res.get("disagreement_summary"):
        print(f"  Disagreement: {res['disagreement_summary']}")
    for finding in (res.get("findings") or [])[:20]:
        print(f"  Finding [{finding['lane']}]: {finding['item']}")
    if res.get("recorded"):
        print(f"  Recorded verify_panel_consensus {res.get('decision_id')} in trail.db")


def _rate(value: Any) -> str:
    return "-" if value is None else f"{float(value) * 100:.1f}%"


def _print_metrics(m: dict[str, Any]) -> None:
    t, v, rw, esc = m["totals"], m["verification"], m["rework"], m["escapes"]
    print(f"Factonio metrics (range={m['range']}" + (f", workstream={m['workstream']}" if m.get("workstream") else "") + ")")
    print(
        f"  Cards: total={t['cards']} done={t['done']} running={t['running']} blocked={t['blocked']}"
        f" triage={t['triage']} | workstreams={t['workstreams']}"
    )
    for label, key in (("Code Check", "code"), ("Behavior Check", "behavior")):
        b = v[key]
        mechanical_checks = f" mechanical_only={b['mechanical_only']}" if b.get("mechanical_only") else ""
        print(f"  {label}: pass={b['pass']} reject={b['reject']} inconclusive={b['inconclusive']} "
              f"pass_rate={_rate(b['pass_rate'])}{mechanical_checks}")
    print(
        f"  Rework: cards_with_rework={rw['cards_with_rework']} avg_runs={rw['avg_runs_per_build_card'] or '-'}"
        f" first_pass_rate={_rate(rw.get('first_pass_rate'))}"
    )
    print(f"  Escapes: {esc['count']}/{esc['verified_total']} escape_rate={_rate(esc['escape_rate'])}")
    for phase, info in m["phases"].items():
        med = "-" if info["median_seconds"] is None else f"{info['median_seconds']:.0f}s"
        print(f"  Phase {canonical_glossary_phase(phase):<15} count={info['count']} done={info['done']} median={med}")
    vp = m.get("verification_panels") or {}
    if vp:
        print(
            f"  Panels: total={vp['total']} pass={vp['pass']} reject={vp['reject']} inconclusive={vp['inconclusive']}"
            f" pending={vp['pending']} disagreements={vp['disagreements']}"
        )
    h = m.get("history") or {}
    print(f"  History: {h.get('snapshot_count', 0)} snapshot(s), latest={h.get('latest_ts') or '-'}")


def _print_history(payload: dict[str, Any]) -> None:
    s = payload["summary"]
    by_source = " ".join(f"{k}={v}" for k, v in s["by_source"].items()) or "-"
    print(f"Metric snapshots: total={s['total']} (showing {len(payload['snapshots'])}) sources: {by_source}")
    print(render_metric_snapshots_text(payload["snapshots"]))


def _panel_member_text(entry: Mapping[str, Any]) -> str:
    effort = f"; reasoning_effort: {entry['reasoning_effort']}" if entry.get("reasoning_effort") else ""
    return f"{entry['label']} [{entry.get('vendor') or 'unknown'}{effort}]"


def _effort_suffix(info: Mapping[str, Any]) -> str:
    if info.get("reasoning_effort_source") == "invalid":
        return " [reasoning_effort: invalid]"
    return f" [reasoning_effort: {info['reasoning_effort']}]" if info.get("reasoning_effort") else ""


def _print_verify_panel(panel: dict[str, Any], rigor: Any) -> None:
    print(f"\n  default rigor -> {rigor or '(invalid)'}")
    if panel["entries"]:
        rendered = ", ".join(_panel_member_text(e) for e in panel["entries"])
        state = "valid" if panel["valid"] else "INVALID"
        print(f"  Verification Panel -> {rendered} ({panel['source']}, {state})")
    else:
        print("  Verification Panel -> (unset)")


def _print_restack_one(r: dict[str, Any]) -> None:
    if r.get("conflict"):
        verdict = "CONFLICT"
    elif not r.get("ok"):
        verdict = "ERROR"
    else:
        verdict = "CONTINUOUS" if r.get("verdict_continuous") else "REVERIFY"
    old = str(r.get("old_head_sha") or "?")[:10]
    new = str(r.get("new_head_sha") or "-")[:10]
    print(
        f"{verdict}: {r.get('repo')}#{r.get('pr_number')} {r.get('old_base_branch')} -> {r.get('target_base')}"
        f" head {old} -> {new} ({r.get('rebase_mode') or 'n/a'}, old base via {r.get('old_base_source') or 'n/a'})"
    )
    print(f"  patch-id before={r.get('before_patch_id')} after={r.get('after_patch_id')}")
    print(f"  pushed={r.get('pushed')} retargeted={r.get('retargeted')} dry_run={r.get('dry_run')}")
    if r.get("conflict_files"):
        print(f"  Conflicting files: {', '.join(r['conflict_files'])}")
    _print_restack_generated(r)
    if r.get("error"):
        print(f"  Error: {r['error']}")


def _print_restack_generated(r: dict[str, Any]) -> None:
    conflicts, overlap = r.get("generated_conflict_files") or [], r.get("generated_overlapping_files") or []
    if conflicts:
        kind = "generated-only" if r.get("generated_only_conflict") else "mixed"
        print(f"  Generated conflict ({kind}): {', '.join(conflicts)}")
    if overlap:
        print(f"  Generated overlap (re-verify): {', '.join(overlap)}")
    if r.get("generated_rebuilt"):
        print("  Generated files rebuilt with generated_rebuild_command (re-verify required)")



def _metrics_history_or_fail(args: Any, as_json: bool) -> dict[str, Any]:
    try:
        return metrics_history_payload(
            workstream=args.workstream,
            repo=args.repo,
            source=args.source,
            since=args.since if args.since is not None else args.range_key,
            limit=args.limit,
        )
    except ValueError as exc:
        _emit_error_and_exit(str(exc), as_json)
    except (sqlite3.Error, OSError) as exc:
        _emit_error_and_exit(f"trail.db metric history unavailable: {exc}", as_json)


def _capture_manual_snapshot(args: Any, as_json: bool) -> dict[str, Any]:
    snapshot = capture_metrics_snapshot(
        source="manual",
        range_key=args.range_key or "all",
        repo_slug=args.repo,
        workstream=args.workstream,
        extra={"trigger": "cli"},
        lock_budget_s=None,
    )
    if snapshot is None:
        _emit_error_and_exit("could not capture a metrics snapshot (trail.db unavailable; see logs)", as_json)
    return snapshot


def _emit_metrics_history(args: Any, as_json: bool, snapshot: Optional[dict[str, Any]]) -> None:
    payload = _metrics_history_or_fail(args, as_json)
    if snapshot is not None:
        payload = {"snapshot": snapshot, **payload}
    if as_json:
        _emit_json(payload)
        return
    if snapshot is not None:
        print(f"Captured metric snapshot {snapshot['id']} at {snapshot['ts']}")
    _print_history(payload)


def _emit_metrics_snapshot(snapshot: dict[str, Any], as_json: bool) -> None:
    if as_json:
        _emit_json({"ok": True, "snapshot": snapshot})
        return
    print(f"Captured metric snapshot {snapshot['id']} at {snapshot['ts']} (source=manual, range={snapshot['range_key']})")
    print(render_metric_snapshots_text([snapshot]))


def _handle_metrics(args: Any, as_json: bool, plugin_dir: Path) -> None:
    """`hermes factonio metrics`: live KPIs, `--snapshot` capture, and/or `--history` time series."""
    if not 1 <= int(args.limit) <= 1000:
        _emit_error_and_exit("--limit must be between 1 and 1000", as_json)
    snapshot = _capture_manual_snapshot(args, as_json) if args.snapshot else None
    if args.history:
        _emit_metrics_history(args, as_json, snapshot)
        return
    if snapshot is not None:
        _emit_metrics_snapshot(snapshot, as_json)
        return
    metrics = compute_metrics(default_kanban_db_path(), range_key=args.range_key or "30d", workstream=args.workstream)
    if as_json:
        _emit_json(metrics)
    else:
        _print_metrics(metrics)


def _print_stack_gate(stack: dict) -> None:
    if not stack.get("ok"):
        print(f"Error: {stack.get('error')}")
        return
    verdict = "READY" if stack.get("ready_to_merge") else "BLOCKED"
    category = stack.get("highest_blocker_category")
    if category and not stack.get("ready_to_merge"):
        verdict = f"BLOCKED ({category})"
    order = " -> ".join(f"#{n}" for n in stack.get("order") or [])
    print(f"{verdict}: {stack.get('repo')} stack {order}")
    run = ", ".join(f"#{n}" for n in stack.get("contiguous_ready_run") or []) or "none"
    ceiling = (stack.get("ceiling") or {}).get("pr_number")
    frontier = (stack.get("lowest_pending_frontier") or {}).get("pr_number")
    print(f"  Ready run: {run}; ceiling: {f'#{ceiling}' if ceiling else 'none'}; pending frontier: "
          f"{f'#{frontier}' if frontier else 'none'}")
    for warning in stack.get("warnings") or []:
        print(f"  Warning: {warning}")
    for key, entries in (stack.get("categories_summary") or {}).items():
        for entry in entries:
            print(f"  {key} #{entry['pr_number']}: {'; '.join(entry['blockers'])}")
    action = stack.get("next_action") or {}
    target = f" on #{action['pr_number']}" if action.get("pr_number") else ""
    print(f"  Next action: {action.get('action')}{target}")


def _print_arena(action: str, res: dict[str, Any]) -> None:
    if action == "spawn":
        judge = res.get("judge") or {}
        print(f"Spawned arena {res['arena_id']} ({res['target']}) in workstream {res['workstream']} for {res['repo']}")
        for cand in res["candidates"]:
            print(f"  candidate {cand['slot']:<16} {cand['task_id']}  {cand['label']} [{cand.get('vendor') or 'unknown'}]")
        if res.get("judge_task_id"):
            cross = "cross-vendor" if judge.get("cross_vendor") else "NOT cross-vendor"
            print(f"  judge     {res['judge_task_id']}  {judge.get('label') or '(profile default)'} ({cross})")
        else:
            print("  judge     (not spawned; run `hermes factonio arena status --arena-id ... --spawn-judge`)")
    else:
        print(f"{str(res['status']).upper()}: arena {res['arena_id']} ({res['target']}, workstream {res['workstream']})")
        for cand in res["candidates"]:
            art = cand["artifact"]
            size = f"{art['size_bytes']}B" if art["exists"] else "missing"
            print(f"  candidate {cand['slot']:<16} {cand['task_id']}  {cand['status']:<8} artifact={size}")
        judge = res.get("judge")
        print(f"  judge     {judge['task_id']}  {judge['status']}" if judge else "  judge     (none)")
        print(
            f"  ready_for_synthesis={res['ready_for_synthesis']} synthesized={res['synthesized']}"
            f" canonical_artifact_exists={res['canonical_artifact_exists']}"
        )
    for note in res.get("advisories") or []:
        print(f"  Advisory: {note}")


def _run_arena(args: Any) -> dict[str, Any]:
    if args.action == "spawn":
        if not args.repo or not args.request:
            raise ValueError("arena spawn needs a repo and --request")
        return spawn_arena(
            args.repo,
            args.workstream,
            args.request,
            target=args.target,
            title=args.title,
            candidate_models=args.candidates,
            judge_model=args.judge_model,
            auto_judge=not args.no_judge,
            strict_cross_vendor=bool(args.strict_cross_vendor),
            parents=args.parents,
        )
    return evaluate_arena(
        arena_id=args.arena_id,
        workstream=args.workstream,
        spawn_judge=bool(args.spawn_judge),
        judge_model=args.judge_model,
        strict_cross_vendor=bool(args.strict_cross_vendor),
    )


def _handle_arena(args: Any, as_json: bool, plugin_dir: Path) -> None:
    """`hermes factonio arena {spawn|status}`: exit 1 on a fail-closed spawn or an unknown arena."""
    try:
        res = _run_arena(args)
    except (ValueError, OSError) as exc:
        res = {"ok": False, "error": str(exc)}
    if as_json:
        _emit_json({"action": args.action, **res})
    elif not res.get("ok"):
        print(f"Error: {res.get('error')}", file=sys.stderr)
    else:
        _print_arena(args.action, res)
    _exit_unless(res.get("ok"))


def _print_issue_triage(res: dict[str, Any]) -> None:
    summary = res["summary"]
    counts = ", ".join(f"{k}={v}" for k, v in summary["counts"].items() if v)
    print(f"Issue intake for {res['repo']} (read-only): {summary['total']} issue(s){': ' + counts if counts else ''}")
    for item in res["issues"]:
        flag = " [STOP THE LINE]" if item["stop_the_line"] else ""
        print(f"  #{item['number']} {item['disposition']}{flag} (untrusted title: {item['title']!r})")
        print(f"      next: {item['next_action']}")
        for pr in item["dedup"]["linked_prs"]:
            print(f"      linked PR #{pr['number']} head={str(pr.get('head_sha') or '?')[:12]}")
        for dup in item["dedup"]["duplicate_of"]:
            print(f"      duplicate of #{dup['number']} ({dup['reason']})")
        env = item.get("environment") or {}
        if env.get("matched_features"):
            print("      .factonio/ features: " + ", ".join(f["id"] for f in env["matched_features"]))
        signals = item["untrusted_issue"]["injection_signals"]
        if signals:
            print("      untrusted-text signals (ignored): " + ", ".join(signals))
    if summary.get("stop_the_line_outside_filter"):
        print("Stop-the-line issues outside --label filter (included): "
              + ", ".join(f"#{n}" for n in summary["stop_the_line_outside_filter"]))
    if res.get("issues_truncated"):
        print("WARNING: open issues exceeded the enumeration safety cap; automation is blocked for every issue.")
    if res.get("pr_dedup_truncated"):
        why = res.get("pr_dedup_reason") or "open pull requests exceeded the enumeration safety cap"
        print(f"WARNING: {why}; automation is blocked for every issue.")
    if res.get("trail_decision_id"):
        print(f"Logged issue_intake_triage to trail.db ({res['trail_decision_id']}).")


# --- Per-command parser builders and handlers -----------------------------------------------------------
# Each builder calls the subparser factory with a literal command name: `harness/detect.py` discovers CLI surfaces by
# scanning this file for those literals, and multi-action commands keep a positional `action` (no nested subparsers).

_POLICY_HELP = "Publish Policy: 'ask' keeps each Unit on a verified local branch until publish-change."
_MERGE_METHOD_HELP = "Merge method `gh pr merge` uses at the Merge Gate (default: settings.default_merge_method)"
_GATE_CI_HELP = (
    "Remote CI pre-gate before the AI Code Check and Behavior Check: 'auto' (green CI before a high-Rigor "
    "Verification Panel on PRs), 'always' (before every PR Verify) or 'never' (local Mechanical Verification only)."
)
_O11Y_HELP = "Owner-only opt-in for o11y_check, stored per Repository for future `harness audit` gap gating (default: off)."
_FLAG_AUDIT_HELP = "Owner-only opt-in for flag_audit, stored per Repository for future `harness audit` gap gating (default: off)."


def _parser_init(sub: Any) -> Any:
    p = sub.add_parser("init", help="Create or update the dedicated headless `factonio` worker profile.")
    p.add_argument("--apply-config", action="store_true", help="Apply recommended root kanban config keys.")
    p.add_argument("--force", action="store_true", help="Overwrite the factonio worker SOUL.md.")
    p.add_argument("--workers", type=int, default=None, help="Set max concurrent workers (default: 4).")
    p.add_argument(
        "--force-link",
        action="store_true",
        help="Point the worker plugins/factonio link at this checkout even if it is an ephemeral worktree/workspace.",
    )
    return p


def _print_init(res: dict[str, Any]) -> None:
    state = "Created" if res["created"] else "Updated"
    print(f"{state} dedicated profile '{res['profile']}' at {res['profile_dir']}")
    link = res["plugin_link"]
    print(f"  Plugin link: {link['action']} -> {link['target'] or '(not linked)'}")
    for warning in res.get("warnings") or []:
        print(f"  Warning: {warning}")
    if res["worker_config"]["changed"]:
        print(f"  Worker config updated: {', '.join(res['worker_config']['changed'])}")
    pending = res["root_config"]["pending"]
    if pending and not res["root_config"]["applied"]:
        print("  Recommended root config.yaml updates (re-run with --apply-config to apply):")
        for k, v in pending.items():
            print(f"    {k}: {v['current']!r} -> {v['recommended']!r}")
    elif res["root_config"]["applied"]:
        print(f"  Applied root config: {', '.join(res['root_config']['applied'])}")


def _handle_init(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = init_factonio_profile(
        plugin_dir,
        apply_root_config=bool(args.apply_config),
        force_soul=bool(args.force),
        max_concurrent_workers=args.workers,
        force_plugin_link=bool(args.force_link),
    )
    if as_json:
        _emit_json(res)
    else:
        _print_init(res)


_REBUILD_HELP = (
    "Operator rebuild command for linguist-generated files, run without a shell during restack (split like a "
    "shell, e.g. 'bun run build:desktop')"
)


def _parse_rebuild_command(text: str) -> list[str]:
    """Split ``--generated-rebuild-command`` like a shell (no shell runs it later) and validate the argv."""
    try:
        argv = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"--generated-rebuild-command: {exc}") from exc
    return strict_generated_rebuild_command(argv, source="--generated-rebuild-command")


def _rebuild_command_kwargs(args: Any) -> dict[str, Any]:
    if getattr(args, "clear_generated_rebuild_command", False):
        return {"generated_rebuild_command": None}
    text = getattr(args, "generated_rebuild_command", None)
    return {} if text is None else {"generated_rebuild_command": _parse_rebuild_command(text)}


def _rebuild_command_label(r: dict[str, Any]) -> str:
    try:
        cmd = resolve_generated_rebuild_command(r)
    except ValueError:
        return "invalid"
    return "none" if cmd is None else shlex.join(cmd)


_OVERLAP_HELP = (
    "Merge Gate trunk-overlap policy: strict blocks any same-file overlap; conflicts_only allows it only when "
    "GitHub reports MERGEABLE"
)


def _add_retry_limit_arguments(p: Any) -> None:
    # A raw string: the domain validates it, so a bad value exits 1, not argparse's 2.
    p.add_argument("--max-retries", default=None, metavar="N",
                   help="Max Retries per Unit before escalating (>= 1).")


def _retry_limit_kwargs(args: Any) -> dict[str, Any]:
    """A supplied ``--max-retries`` value; ASCII decimal text becomes ``int``, the rest stays raw."""
    value = getattr(args, "max_retries", None)
    return {} if value is None else {"max_retries": _cli_int(value)}


def _cli_int(text: str) -> Any:
    stripped = text.strip()
    digits = stripped[1:] if stripped.startswith("-") else stripped
    return int(stripped) if digits.isascii() and digits.isdigit() else text


def _parser_add(sub: Any) -> Any:
    p = sub.add_parser("add", help="Register a GitHub, GitLab or local Repository with Factonio.")
    p.add_argument(
        "repo", nargs="?", default=None,
        help="'owner/repo', 'group/subgroup/.../repo', a forge URL, or 'local/<name>' (omit with --local --path).",
    )
    p.add_argument("--forge", choices=list(FORGE_IDS), default=None,
                   help="Forge (inferred from github.com / gitlab.com URLs and local specs; required with --host or a "
                        "self-hosted URL).")
    p.add_argument("--path", dest="local_path", default=None, help="Local checkout path override.")
    p.add_argument(
        "--local", dest="local_only", action="store_true",
        help="Register an existing local Git checkout (--path) on the local forge (publish policy 'ask').",
    )
    p.add_argument("--host", default=None,
                   help="Self-hosted forge host, optionally host:port (GitHub Enterprise or GitLab; needs --forge).")
    p.add_argument("--merge-policy", choices=["auto", "ask"], default=None, help="Merge Gate policy.")
    p.add_argument("--publish-policy", choices=["auto", "ask"], default=None, help=_POLICY_HELP)
    p.add_argument("--merge-method", choices=list(MERGE_METHODS), default=None, help=_MERGE_METHOD_HELP + ".")
    _add_retry_limit_arguments(p)
    p.add_argument(
        "--overlap-rebase-policy", default=None, metavar="{strict,conflicts_only}", help=_OVERLAP_HELP + ".",
    )
    p.add_argument("--no-clone", action="store_true", help="Do not clone if local directory is absent.")
    p.add_argument("--gate-verify-on-ci", choices=["auto", "always", "never"], default=None, help=_GATE_CI_HELP)
    p.add_argument("--generated-rebuild-command", default=None, metavar="CMD", help=_REBUILD_HELP + ".")
    _add_opt_in_arguments(p)
    return p


def _add_opt_in_arguments(p: Any) -> None:
    p.add_argument("--o11y-check", choices=list(OPT_IN_STATES), default=None, help=_O11Y_HELP)
    p.add_argument("--flag-audit", choices=list(OPT_IN_STATES), default=None, help=_FLAG_AUDIT_HELP)


def _opt_ins_line(r: dict[str, Any]) -> str:
    opt_ins = effective_opt_ins(r)
    return f"  O11y check: {opt_ins['o11y_check']} | Flag audit: {opt_ins['flag_audit']}"


def _max_retries_label(r: dict[str, Any]) -> str:
    """The repo's resolved Retry limit (`resolve_repo_max_retries`); ``invalid`` when it fails closed."""
    limit = resolve_repo_max_retries(r)
    return str(limit) if limit is not None else "invalid"


def _refuse_owner_only_in_worker(fields: Any, as_json: bool) -> None:
    """Worker-profile CLI runs never set ``OWNER_ONLY_REPO_FIELDS``; the owner CLI keeps every field."""
    error = owner_only_fields_error(fields) if in_worker_context() else None
    if error:
        _emit_error_and_exit(error, as_json)


def _refuse_in_worker(command: str, as_json: bool) -> None:
    if in_worker_context():
        _emit_error_and_exit(
            f"`hermes factonio {command}` is owner-only: run it outside the factonio worker profile and outside any "
            "Kanban worker run (HERMES_KANBAN_TASK).", as_json,
        )


def _handle_add(args: Any, as_json: bool, plugin_dir: Path) -> None:
    policy_kwargs = {
        k: getattr(args, k)
        for k in ("publish_policy", "overlap_rebase_policy", "gate_verify_on_ci", "merge_method", *REPO_OPT_IN_FIELDS)
        if getattr(args, k, None) is not None
    }
    policy_kwargs.update(_retry_limit_kwargs(args))
    try:
        if "overlap_rebase_policy" in policy_kwargs:
            strict_overlap_rebase_policy(policy_kwargs["overlap_rebase_policy"], source="overlap_rebase_policy")
        policy_kwargs.update(_rebuild_command_kwargs(args))
        _refuse_owner_only_in_worker([*policy_kwargs, *(["merge_policy"] if args.merge_policy is not None else [])],
                                     as_json)
        res = add_repo(
            args.repo,
            local_path=args.local_path,
            merge_policy=args.merge_policy,
            clone=not bool(args.no_clone),
            host=args.host,
            local_only=bool(args.local_only),
            forge=args.forge,
            **policy_kwargs,
        )
    except ValueError as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
        return
    r = res["repo"]
    print(f"Registered {r['repo']} (slug: {r['slug']})")
    print(f"  Forge: {r.get('forge') or 'github'}" + (f" ({r['host']})" if r.get("host") else "")
          + (" (local-only, no remote)" if r.get("local_only") else ""))
    print(f"  Path: {r['path']} (project: {r['project_slug']})")
    print(f"  Default branch: {r['default_branch']} | Required checks: {len(r['required_checks'])}")
    print(
        f"  Merge policy: {r['merge_policy']} | Merge method: {_merge_method_label(r)}"
        f" | Publish policy: {_publish_policy_label(r)} | Max retries: {_max_retries_label(r)}"
    )
    print(f"  CI pre-gate: {r.get('gate_verify_on_ci') or 'inherit'}")
    print(f"  Generated rebuild: {_rebuild_command_label(r)}")
    print(_opt_ins_line(r))


def _parser_update(sub: Any) -> Any:
    p = sub.add_parser(
        "update",
        aliases=["edit"],
        help="Update configuration parameters for a registered Repository.",
    )
    p.add_argument("repo", help="Repository slug or 'owner/repo'.")
    p.add_argument("--merge-policy", choices=["auto", "ask"], default=None, help="Merge Gate policy.")
    p.add_argument(
        "--merge-method", choices=[*MERGE_METHODS, "inherit"], default=None,
        help=_MERGE_METHOD_HELP + " ('inherit' clears it).",
    )
    p.add_argument("--publish-policy", choices=["auto", "ask"], default=None, help=_POLICY_HELP)
    _add_retry_limit_arguments(p)
    p.add_argument("--default-branch", default=None, help="Base branch for PRs and worktrees.")
    p.add_argument(
        "--design-provider",
        choices=[*DESIGN_PROVIDERS, "inherit"],
        default=None,
        help="Design Phase provider override ('inherit' clears it to use the global default).",
    )
    p.add_argument(
        "--design-approval",
        choices=["ask", "auto", "inherit"],
        default=None,
        help="Design approval override ('inherit' clears it to use the global default).",
    )
    p.add_argument(
        "--default-rigor",
        choices=["standard", "high", "inherit"],
        default=None,
        help="Rigor override; 'high' runs a multi-vendor Verification Panel ('inherit' clears it).",
    )
    p.add_argument(
        "--overlap-rebase-policy",
        default=None,
        metavar="{strict,conflicts_only,inherit}",
        help=_OVERLAP_HELP + " ('inherit' clears it).",
    )
    p.add_argument(
        "--gate-verify-on-ci",
        choices=["auto", "always", "never", "inherit"],
        default=None,
        help=_GATE_CI_HELP + " 'inherit' clears the override.",
    )
    rebuild = p.add_mutually_exclusive_group()
    rebuild.add_argument("--generated-rebuild-command", default=None, metavar="CMD", help=_REBUILD_HELP + ".")
    rebuild.add_argument(
        "--clear-generated-rebuild-command", action="store_true", help="Remove the generated rebuild command.",
    )
    _add_opt_in_arguments(p)
    return p


_UPDATE_FIELDS = (
    "merge_policy", "merge_method", "publish_policy", "default_branch",
    "design_provider", "design_approval", "default_rigor", "overlap_rebase_policy", "gate_verify_on_ci",
    *REPO_OPT_IN_FIELDS,
)


def _handle_update(args: Any, as_json: bool, plugin_dir: Path) -> None:
    flag_map = {field: getattr(args, field, None) for field in _UPDATE_FIELDS}
    kwargs = {k: v for k, v in flag_map.items() if v is not None}
    kwargs.update(_retry_limit_kwargs(args))
    try:
        kwargs.update(_rebuild_command_kwargs(args))
        _refuse_owner_only_in_worker(kwargs, as_json)
        res = update_repo(args.repo, actor="cli", **kwargs)
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
        return
    r = res["repo"]
    print(f"Updated {r.get('repo')} (slug: {r['slug']}): {', '.join(res['updated_fields'])}")
    print(
        f"  Branch: {r.get('default_branch', 'main')} | Merge policy: {r.get('merge_policy', 'ask')}"
        f" | Merge method: {_merge_method_label(r)}"
        f" | Publish policy: {_publish_policy_label(r)} | Max retries: {_max_retries_label(r)}"
    )
    print(
        f"  Design provider: {r.get('design_provider') or 'inherit'}"
        f" | Design approval: {r.get('design_approval') or 'inherit'}"
        f" | Default rigor: {r.get('default_rigor') or 'inherit'}"
        f" | Overlap rebase: {r.get('overlap_rebase_policy') or 'inherit'}"
        f" | CI pre-gate: {r.get('gate_verify_on_ci') or 'inherit'}"
    )
    print(f"  Generated rebuild: {_rebuild_command_label(r)}")
    print(_opt_ins_line(r))


def _parser_remove(sub: Any) -> Any:
    p = sub.add_parser("remove", help="Unregister a Repository from Factonio (keeps local files).")
    p.add_argument("repo", help="Repository slug or 'owner/repo'.")
    return p


def _handle_remove(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = remove_repo(args.repo)
    if as_json:
        _emit_json(res)
    else:
        print(f"Removed {res['removed']}" if res.get("ok") else res.get("error"))
    _exit_unless(res.get("ok"))


def _parser_list(sub: Any) -> Any:
    return sub.add_parser("list", help="List registered Factonio Repositories.")


def _repo_tags(r: dict[str, Any]) -> list[str]:
    tags = [
        f"branch={r.get('default_branch', 'main')}",
        f"merge={r.get('merge_policy', 'ask')}",
        f"merge_method={r.get('effective_merge_method') or 'invalid'}",
        f"publish={_publish_policy_label(r)}",
        f"max_retries={_max_retries_label(r)}",
    ]
    for key, label in (
        ("design_provider", "design"),
        ("design_approval", "design_approval"),
        ("default_rigor", "rigor"),
        ("overlap_rebase_policy", "overlap_rebase"),
    ):
        if r.get(key):
            tags.append(f"{label}={r[key]}")
    if r.get("effective_gate_verify_on_ci"):
        tags.append(f"ci_pre_gate={r['effective_gate_verify_on_ci']}")
    if "generated_rebuild_command" in r:
        tags.append("generated_rebuild=" + ("invalid" if _rebuild_command_label(r) in ("none", "invalid") else "on"))
    return tags


def _print_repo_list(repos: dict[str, Any]) -> None:
    if not repos:
        print("No repositories registered. Run: hermes factonio add owner/repo")
        return
    for slug, r in sorted(repos.items()):
        print(f"- {slug}: {r.get('repo')} ({r.get('path')}) [{' '.join(_repo_tags(r))}]")
    print("\nEdit settings with: hermes factonio update <repo> --merge-policy ... (see --help)")


def _handle_list(args: Any, as_json: bool, plugin_dir: Path) -> None:
    repos = list_repos()
    ci_gates, ci_errors = _effective_ci_pre_gates(repos)
    methods, method_errors = _effective_merge_methods(repos)
    repos = {
        slug: {**r, "effective_gate_verify_on_ci": ci_gates[slug], "effective_merge_method": methods[slug]}
        if isinstance(r, dict) else r
        for slug, r in repos.items()
    }
    policy_errors = _publish_policy_errors(repos) + ci_errors + method_errors
    if as_json:
        payload: dict[str, Any] = {"repos": repos}
        if policy_errors:
            payload.update(ok=False, errors=policy_errors)
        _emit_json(payload)
    else:
        _print_repo_list(repos)
        for err in policy_errors:
            print(f"Error: {err}", file=sys.stderr)
    _exit_unless(not policy_errors)


def _parser_models(sub: Any) -> Any:
    p = sub.add_parser("models", help="Show resolved provider/model per Factonio Phase.")
    p.add_argument("--repo", default=None, help="Optional Repository slug to include per-Repository overrides.")
    p.add_argument(
        "--phase",
        default=None,
        metavar="PHASE",
        help="Show one Phase or Verify pass: " + ", ".join(MODEL_PHASE_SELECTORS)
        + " (canonical build / verify-code / verify-behavior or their legacy names).",
    )
    return p


def _selected_phase_models(args: Any, as_json: bool) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Resolved models (all Phases, or the one ``--phase`` selects) and their canonical display labels."""
    if args.phase is None:
        models = resolve_all_phase_models(repo_slug=args.repo)
        return models, {phase: canonical_glossary_phase(phase) for phase in models}
    try:
        phase, subphase = resolve_model_phase_selector(args.phase)
        info = resolve_phase_model(phase, repo_slug=args.repo, subphase=subphase)
    except ValueError as exc:
        _emit_error_and_exit(exc, as_json)
    return {phase: info}, {phase: subphase or canonical_glossary_phase(phase)}


def _rigor_or_none(repo_slug: Optional[str]) -> Optional[str]:
    try:
        return resolve_rigor(repo_slug=repo_slug)
    except ValueError:
        return None


def _phase_model_line(phase: str, label: str, info: dict[str, Any]) -> str:
    target = f"{info['provider']}/{info['model']}" if info.get("provider") else (info.get("model") or "(unset)")
    if phase in OPT_IN_PHASES and not info.get("model"):
        target = "Off (not configured)"
    return f"  {label:<15} -> {target:<36} ({info['source']}){_effort_suffix(info)}"


def _models_warnings(models: dict[str, Any], panel: dict[str, Any], rigor: Optional[str], warn: Any) -> list[str]:
    warnings = [panel["warning"]] if rigor == "high" and not panel["valid"] else []
    warnings += [info["reasoning_effort_warning"] for info in models.values() if info.get("reasoning_effort_warning")]
    return warnings + ([warn] if warn else [])


def _handle_models(args: Any, as_json: bool, plugin_dir: Path) -> None:
    models, labels = _selected_phase_models(args, as_json)
    warn = check_cross_model_warning(repo_slug=args.repo)
    panel = resolve_verify_panel(repo_slug=args.repo)
    rigor = _rigor_or_none(args.repo)
    if as_json:
        payload = {"models": models, "warning": warn, "verify_panel": panel, "default_rigor": rigor}
        if args.phase is not None:
            payload["phase"] = next(iter(labels.values()))
        _emit_json(payload)
        return
    for phase, info in models.items():
        print(_phase_model_line(phase, labels[phase], info))
    _print_verify_panel(panel, rigor)
    for text in _models_warnings(models, panel, rigor, warn):
        print(f"\nWarning: {text}")
    print("\nConfigure per-phase models in `hermes model` -> Auxiliary Models (factonio_*).")


def _parser_panel(sub: Any) -> Any:
    p = sub.add_parser(
        "panel",
        help="Evaluate a high-rigor Verification Panel's fail-closed consensus (read-only Kanban).",
    )
    p.add_argument("panel_id", nargs="?", default=None, help="Panel id (vp_...); default: latest match.")
    p.add_argument("--workstream", default=None, help="Workstream (latest Verification Panel when panel_id is omitted).")
    p.add_argument("--change", dest="pr_number", type=int, default=None, help="Change number filter.")
    p.add_argument("--branch", default=None, help="Unpublished local branch target filter (publish_policy: ask).")
    p.add_argument(
        "--record",
        action="store_true",
        help="Record a terminal consensus as verify_panel_consensus in trail.db.",
    )
    return p


def _handle_panel(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        res = evaluate_verification_panel(
            panel_id=args.panel_id,
            workstream=args.workstream,
            pr_number=args.pr_number,
            branch=args.branch,
            record_trail=bool(args.record),
        )
    except ValueError as exc:
        res = {"ok": False, "error": str(exc)}
    if as_json:
        _emit_json(res)
    elif not res.get("ok"):
        print(f"Error: {res.get('error')}", file=sys.stderr)
    else:
        _print_panel(res)
    _exit_unless(res.get("ok"))


def _parser_start(sub: Any) -> Any:
    p = sub.add_parser(
        "start",
        help="Start a Workstream (feature, bug, quick, refactor, perf, or read-only investigate).",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("request", help="Full problem statement, goal, or issue context.")
    p.add_argument("--mode", choices=list(WORKSTREAM_MODES), default="feature", help="Workstream Mode.")
    p.add_argument("--title", default=None, help="Short Workstream title.")
    p.add_argument("--issue", dest="issue_number", type=int, default=None, help="GitHub issue number.")
    p.add_argument(
        "--skip-define",
        action="store_true",
        help="Skip Define and open a Build Card (rejected for --mode investigate).",
    )
    p.add_argument("--escaped-from", default=None, help="Verify Card id the Escaped Regression escaped from.")
    p.add_argument(
        "--unit",
        default=None,
        help="Unit slug stamped on the direct Build Card (only with --mode quick or --skip-define).",
    )
    return p


def _handle_start(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        res = start_workstream(
            args.repo,
            args.request,
            mode=args.mode,
            title=args.title,
            issue_number=args.issue_number,
            skip_define=bool(args.skip_define),
            escaped_from=args.escaped_from,
            **({"unit": args.unit} if args.unit is not None else {}),
        )
    except ValueError as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
        return
    print(f"Started {res['mode']} workstream {res['workstream']} on {res['repo']}")
    print(f"  Card: {res['task_id']} ({res['phase']}, skill {res['skill']})")
    if res.get("unit"):
        print(f"  Unit: {res['unit']}")
    if res.get("read_only"):
        print(f"  Read-only investigation report: {res['report_path']}")
    elif res["phase"] == "define":
        print(f"  Spec: {res['spec_path']}")


def _parser_status(sub: Any) -> Any:
    p = sub.add_parser("status", help="Show active Factonio Workstreams and their Kanban Cards.")
    p.add_argument("--workstream", default=None, help="Filter by Workstream.")
    return p


def _print_status(res: dict[str, Any]) -> None:
    c = res["counts"]
    print(f"Factonio Cards: running={c['running']} ready={c['ready']} blocked={c['blocked']} triage={c['triage']} done={c['done']}")
    if res.get("settings_publish_policy_error"):
        print(f"Warning: {res['settings_publish_policy_error']}")
    if res.get("settings_gate_verify_on_ci_error"):
        print(f"Warning: {res['settings_gate_verify_on_ci_error']}")
    else:
        print(f"CI pre-gate (default_gate_verify_on_ci): {res.get('settings_gate_verify_on_ci')}")
    if res.get("settings_merge_method_error"):
        print(f"Warning: {res['settings_merge_method_error']}")
    else:
        print(f"Merge method (default_merge_method): {res.get('settings_merge_method')}")
    for card in res["cards"][:20]:
        badge = _target_badge(card)
        target = f" [{badge}]" if badge else ""
        print(f"  {card['id']} | {card['status']:<7} | {canonical_glossary_phase(str(card['phase'])):<15} | "
              f"{card['title']}{target}")
    for panel_summary in res.get("panels") or []:
        badge = _target_badge(panel_summary)
        print(
            f"  Panel {panel_summary['panel_id']}: {panel_summary['consensus']}"
            f" ({panel_summary['completed_count']}/{panel_summary['lane_count']} lanes done)"
            + (f" [{badge}]" if badge else "")
        )


def _handle_status(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = workstream_status(workstream=args.workstream)
    if as_json:
        _emit_json(res)
    else:
        _print_status(res)


def _parser_verify(sub: Any) -> Any:
    p = sub.add_parser(
        "verify",
        help="Run the zero-LLM Mechanical Verification, then spawn the Code Check and Behavior Check Cards.",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("--workstream", required=True, help="Workstream.")
    p.add_argument("--change", dest="pr_number", type=int, default=None,
                   help="Change number: GitHub PR / GitLab MR (change target).")
    p.add_argument("--branch", default=None, help="Unpublished local branch (local target; needs --head-sha).")
    p.add_argument("--head-sha", default=None, help="Expected full head commit SHA.")
    p.add_argument("--base-branch", default=None, help="Local target only: base branch (default: the Repository default).")
    p.add_argument("--mechanical-only", action="store_true", help="Run the Mechanical Verification only; spawn no Cards.")
    p.add_argument("--rigor", choices=["standard", "high"], default=None, help="Verify Rigor override.")
    p.add_argument("--gate-verify-on-ci", choices=["auto", "always", "never"], default=None, help=_GATE_CI_HELP)
    ui = p.add_mutually_exclusive_group()
    ui.add_argument("--has-ui", dest="has_ui", action="store_const", const=True, default=None,
                    help="The change touches UI: always full Verify (Code Check + Behavior Check).")
    ui.add_argument("--no-ui", dest="has_ui", action="store_const", const=False,
                    help="The change touches no UI: a passing pure-core Mechanical Verification receipt may earn the fast path.")
    p.add_argument("--impl-card-id", default=None, help="Parent Build Card id.")
    p.add_argument("--run-hint", default=None, help="Build/run/preview hint for the Behavior Check Card.")
    p.add_argument("--unit", default=None,
                   help="Unit slug: scope the Mechanical Verification and the Behavior Check Card to holdout/<unit>/ and stamp "
                   "`- Unit:`.")
    return p


def _print_verify(res: dict[str, Any]) -> None:
    target = f"PR #{res.get('pr_number')}" if res.get("pr_number") is not None else f"branch {res.get('branch')}"
    sha = (res.get("head_sha") or "")[:12] or "unpinned"
    print(f"Mechanical Verification: {res.get('mechanical_verify_status')} for {res.get('repo')} {target} at {sha}"
          f" (receipt {res.get('mechanical_verify_decision_id') or 'none'}, CI pre-gate {res.get('gate_verify_on_ci')})")
    if res.get("unit"):
        print(f"  unit: {res['unit']}")
    for reason in res.get("mechanical_verify_reasons") or res.get("reasons") or []:
        print(f"  - {reason}")
    for err in res.get("public_errors") or []:
        print(f"  ! {err}")
    for warning in res.get("warnings") or []:
        print(f"  warning: {warning}")
    mode = res.get("verification_mode")
    if isinstance(mode, dict) and not res.get("blocked_by"):
        print(f"Verification: diff_mode={mode.get('diff_mode')} blackbox_mode={res.get('blackbox_mode')}")
    if res.get("blocked_by"):
        print("Blocked: no Verify Cards were spawned.")
    elif res.get("spawned_cards"):
        print("Spawned: " + ", ".join(res["spawned_cards"]))


def _handle_verify(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        res = spawn_verification_pair(
            args.repo, args.workstream, args.pr_number, branch=args.branch, base_branch=args.base_branch,
            head_sha=args.head_sha, impl_card_id=args.impl_card_id, run_hint=args.run_hint, rigor=args.rigor,
            gate_verify_on_ci=args.gate_verify_on_ci, mechanical_only=bool(args.mechanical_only),
            has_ui=args.has_ui, unit=getattr(args, "unit", None),
        )
    except ValueError as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        _print_verify(res)
    _exit_unless(res.get("ok"))


def _parser_change_gate(sub: Any) -> Any:
    p = sub.add_parser("change-gate", help="Inspect a Change's live HEAD, review and CI status on its forge.")
    p.add_argument("repo", help="Repository slug or 'owner/repo'.")
    p.add_argument("change_id", nargs="?", default=None,
                   help="Change id: PR / MR number, or the branch on a local-forge Repository (or --stack).")
    p.add_argument(
        "--stack",
        default=None,
        help="Comma-separated stacked change numbers (e.g. 12,13,14) gated bottom-to-top in blocker-category order.",
    )
    p.add_argument("--verified-sha", default=None, help="HEAD the verdicts were given on (patch continuity).")
    p.add_argument("--fetch", action="store_true", help="Fetch base/head into the registered checkout first.")
    return p


def _handle_stack_gate(args: Any, as_json: bool) -> None:
    try:
        numbers = [int(tok) for tok in str(args.stack).replace(" ", "").split(",") if tok]
        stack = inspect_stack_gate(args.repo, numbers, fetch=bool(args.fetch), **_cli_trail_context())
    except ValueError as exc:
        stack = {"ok": False, "error": str(exc), "ready_to_merge": False}
    if as_json:
        _emit_json(stack)
    else:
        _print_stack_gate(stack)
    _exit_unless(stack.get("ready_to_merge"))


def _pr_gate_verdict(res: dict[str, Any]) -> str:
    if res["ready_to_merge"]:
        return "READY"
    category = res.get("blocker_category")
    return f"BLOCKED ({category})" if category else "BLOCKED"


def _overlap_waived_suffix(drift: dict[str, Any]) -> str:
    return " overlap_waived=True" if drift.get("overlap_waived") else ""


def _generated_overlap_note(drift: dict[str, Any]) -> Optional[str]:
    generated = drift.get("generated_overlapping_files") or []
    if generated:
        only = "generated only" if drift.get("generated_only_overlap") else "mixed with hand-authored files"
        return f"  Generated overlap ({only}; rebuild after rebase): " + ", ".join(str(f) for f in generated[:10])
    if drift.get("has_overlap") and drift.get("generated_attr_checked") is False:
        return "  Generated overlap: linguist-generated lookup failed; overlap is not waived"
    return None


def _print_pr_gate_signals(res: dict[str, Any]) -> None:
    if res.get("approval_gates"):
        print(f"  Approval gates: {', '.join(res['approval_gates'])}")
    if res.get("review_automation_running"):
        print(f"  Review automation running: {', '.join(res.get('pending_review_automations') or [])}")
    if res.get("checks", {}).get("failed") and res.get("had_previous_passing_ci"):
        print("  Flake signal: an earlier commit on this PR had passing CI (rerun failed jobs once)")
    drift = res.get("trunk_drift")
    if isinstance(drift, dict):
        print(
            f"  Trunk drift: policy={drift.get('policy')} rebase_required={bool(drift.get('rebase_required'))}"
            f" ahead={drift.get('trunk_commits_ahead')}" + _overlap_waived_suffix(drift)
        )
        note = _generated_overlap_note(drift)
        if note:
            print(note)
    cont = res.get("patch_continuity")
    if isinstance(cont, dict):
        print(f"  Patch continuity: continuous={bool(cont.get('continuous'))} ({cont.get('reason') or cont.get('error')})")


def _print_pr_gate(res: dict[str, Any]) -> None:
    if not res.get("ok"):
        print(f"Error: {res.get('error')}")
        sys.exit(1)
    print(f"{_pr_gate_verdict(res)}: {res['repo']}#{res['change_id']} ({res['state']}, head={str(res['head_sha'])[:10]})")
    print(f"  Checks: passed={len(res['checks']['passed'])} failed={len(res['checks']['failed'])} pending={len(res['checks']['pending'])}")
    print(
        f"  Review: decision={res.get('review_decision') or 'NONE'} "
        f"unresolved_threads={len(res.get('unresolved_threads') or [])}"
    )
    _print_pr_gate_signals(res)
    for b in res["blockers"]:
        print(f"  Blocker: {b}")


def _handle_change_gate(args: Any, as_json: bool, plugin_dir: Path) -> None:
    if getattr(args, "stack", None):
        _handle_stack_gate(args, as_json)
        return
    if args.change_id is None:
        _emit_error_and_exit("pass a change_id or --stack 12,13,14", as_json, stream=sys.stdout)
    try:
        res = inspect_change_gate(
            args.repo, args.change_id, verified_head_sha=args.verified_sha, fetch=bool(args.fetch),
            **_cli_trail_context(),
        )
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json, stream=sys.stdout)
    if as_json:
        _emit_json(res)
    else:
        _print_pr_gate(res)
    _exit_unless(res.get("ready_to_merge"))


def _parser_restack(sub: Any) -> Any:
    p = sub.add_parser(
        "restack-change",
        help="Rebase a stacked Change (or every child of a parent) onto its new base with patch-id continuity.",
    )
    p.add_argument("repo", help="Repository slug or 'owner/repo'.")
    p.add_argument("change_id", type=int, nargs="?", default=None,
                   help="Child change number (omit to restack all children).")
    p.add_argument("--parent-change", dest="parent_change", type=int, default=None,
                   help="Parent change number whose head was the old base.")
    p.add_argument("--from-branch", default=None, help="Restack all open Changes targeting this branch.")
    p.add_argument("--new-base", default=None, help="New base branch (default: parent's base or the Repository default).")
    p.add_argument("--old-base-sha", default=None, help="Commit the Change was stacked on (overrides --parent-change).")
    p.add_argument("--verified-sha", default=None, help="HEAD the existing verdict was given on.")
    p.add_argument("--no-push", action="store_true", help="Do not push the rebased head.")
    p.add_argument("--no-retarget", action="store_true", help="Do not retarget the Change base on its forge.")
    p.add_argument("--dry-run", action="store_true", help="Rebase and compare patch-ids only; no push/retarget.")
    return p


def _run_restack(args: Any) -> dict[str, Any]:
    common = {
        "new_base": args.new_base,
        "old_base_sha": args.old_base_sha,
        "verified_head_sha": args.verified_sha,
        "push": not args.no_push,
        "retarget": not args.no_retarget,
        "dry_run": bool(args.dry_run),
        "actor": "cli",
    }
    if args.change_id is not None:
        return restack_pr(args.repo, args.change_id, parent_pr=args.parent_change, **common)
    if args.parent_change is None and not args.from_branch:
        raise ValueError("pass a change_id, --parent-change, or --from-branch")
    return restack_stack(args.repo, parent_pr=args.parent_change, from_branch=args.from_branch, **common)


def _print_restack(res: dict[str, Any]) -> None:
    if "results" not in res:
        _print_restack_one(res)
        return
    print(f"Restack children of {res.get('from_branch')} -> {res.get('new_base') or '(default)'}: {len(res['results'])} change(s)")
    if res.get("error"):
        print(f"  Error: {res['error']}")
    for item in res["results"]:
        _print_restack_one(item)


def _handle_restack(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        res = _run_restack(args)
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        _print_restack(res)
    _exit_unless(res.get("ok"))


def _parser_publish_change(sub: Any) -> Any:
    p = sub.add_parser(
        "publish-change",
        help="Push a verified local branch by exact SHA and open its Change (GitHub PR / GitLab MR; fail-closed on drift).",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("branch", help="Local feature branch to publish.")
    p.add_argument("--expected-head-sha", required=True, help="Full commit SHA local verification passed on.")
    p.add_argument("--title", required=True, help="Single-line Change title.")
    body_group = p.add_mutually_exclusive_group()
    body_group.add_argument("--body", default=None, help="Change body text.")
    body_group.add_argument("--body-file", default=None,
                            help="UTF-8 Change body file, relative to the registered repository checkout (a regular, "
                                 "non-hidden, non-symlink file inside it).")
    p.add_argument("--base", dest="base_branch", default=None, help="Change base branch (default: the Repository default).")
    p.add_argument("--draft", action="store_true", help="Open the Change as a draft.")
    p.add_argument("--remote", default="origin", help="Git remote to push to (default: origin).")
    p.add_argument("--workstream", default=None, help="Workstream for the Decision Trail.")
    p.add_argument("--card-id", default=None, help="Kanban Card id for the Decision Trail.")
    return p


def _print_publish(res: dict[str, Any]) -> None:
    if res.get("published"):
        state = "draft " if res.get("draft") else ""
        print(f"Published {state}change {res['repo']}#{res['change_id']}: {res['url'] or '(no URL)'}")
        print(f"  {res['branch']} -> {res['base_branch']} at {res['head_sha']}")
        return
    label = "Refused" if res.get("refused") else "Error"
    print(f"{label}: {res.get('error')}", file=sys.stderr)
    print(f"  pushed={bool(res.get('pushed'))} created={bool(res.get('created'))}", file=sys.stderr)


def _handle_publish_change(args: Any, as_json: bool, plugin_dir: Path) -> None:
    _refuse_in_worker("publish-change", as_json)
    res = publish_pr(
        args.repo,
        args.branch,
        expected_head_sha=args.expected_head_sha,
        title=args.title,
        body=args.body,
        body_file=args.body_file,
        base_branch=args.base_branch,
        draft=bool(args.draft),
        remote=args.remote,
        workstream=args.workstream,
        card_id=args.card_id,
        actor="cli",
    )
    if as_json:
        _emit_json(res)
    else:
        _print_publish(res)
    _exit_unless(res.get("published"))


def _parser_land_change(sub: Any) -> Any:
    p = sub.add_parser(
        "land-change",
        help="Owner-only: land a verified Change at its exact HEAD SHA through the Merge Gate (any merge_policy).",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("change_id", help="Change id: PR / MR number, or the branch on a local-forge Repository.")
    p.add_argument("--expected-head-sha", required=True, help="Full commit SHA the Code Check and Behavior Check passed on.")
    p.add_argument("--method", choices=list(LAND_METHODS), default=None,
                   help="Merge method (default: the Repository's merge_method, then settings.default_merge_method); "
                        "fast-forward (ff-only) lands only a local-forge branch.")
    p.add_argument("--keep-branch", action="store_true", help="Keep the head branch after landing.")
    p.add_argument("--allow-patch-continuity", action="store_true",
                   help="Accept a live head whose `git patch-id --stable` matches the verified patch.")
    p.add_argument("--allow-stacked-merge", action="store_true", help="Land a stacked Change into its parent branch.")
    p.add_argument("--fetch", action="store_true", help="Fetch base/head into the registered checkout first.")
    p.add_argument("--workstream", default=None, help="Workstream for the Decision Trail.")
    p.add_argument("--card-id", default=None, help="Kanban Card id for the Decision Trail.")
    return p


def _print_land(res: dict[str, Any], repo: str, change_id: Any) -> None:
    if res.get("merged") or res.get("queued"):
        state = "Landed" if res.get("merged") else "Queued"
        print(f"{state} {repo}#{change_id} at {res.get('head_sha')} ({res.get('method')})")
        return
    print(f"Refused: {res.get('error')}", file=sys.stderr)


def _handle_land_change(args: Any, as_json: bool, plugin_dir: Path) -> None:
    _refuse_in_worker("land-change", as_json)
    try:
        res = land_change(
            args.repo, args.change_id, expected_head_sha=validate_full_sha(args.expected_head_sha),
            method=args.method, delete_branch=not args.keep_branch,
            allow_patch_continuity=bool(args.allow_patch_continuity),
            allow_stacked_merge=bool(args.allow_stacked_merge), fetch=bool(args.fetch),
            workstream=args.workstream, card_id=args.card_id, actor="cli",
        )
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        _print_land(res, args.repo, args.change_id)
    _exit_unless(res.get("merged") or res.get("queued"))


def _parser_countersign(sub: Any) -> Any:
    p = sub.add_parser(
        "countersign",
        help="Owner-only: accept a rejected / inconclusive verification round of one Change at its exact HEAD SHA "
             "(or --revoke a countersign), so land-change can land it.",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("change_id", help="Change id: PR / MR number, or the branch on a local-forge Repository.")
    p.add_argument("--expected-head-sha", default=None, help="Full commit SHA the rejected round ran on.")
    p.add_argument("--card", dest="cards", action="append", default=[],
                   help="A rejected / inconclusive Code Check or Behavior Check card id (repeat for each).")
    p.add_argument("--panel", default=None, help="The rejecting / inconclusive Verification Panel id.")
    p.add_argument("--revoke", default=None, metavar="DECISION_ID", help="Revoke this active countersign instead.")
    p.add_argument("--why", default=None, help="Required owner rationale recorded in the Decision Trail.")
    p.add_argument("--confirm", action="store_true", help="Required: confirm you accept the rejected round's risk.")
    p.add_argument("--workstream", default=None, help="Workstream of the failing cards (needed when they span several).")
    return p


def _countersign_preflight(args: Any) -> Optional[str]:
    if not args.confirm:
        return "countersign needs --confirm (an explicit owner acceptance of the rejected round)"
    if not isinstance(args.why, str) or not args.why.strip():
        return "countersign needs a non-empty --why rationale"
    if args.revoke is not None:
        if args.cards or args.panel is not None or args.expected_head_sha is not None:
            return "--revoke takes only --why and --confirm (no --card, --panel or --expected-head-sha)"
        return None
    if args.expected_head_sha is None:
        return "countersign needs --expected-head-sha"
    if not args.cards and args.panel is None:
        return "countersign needs the failing --card id(s) and / or the failing --panel id"
    return None


def _print_countersign(res: dict[str, Any]) -> None:
    if res.get("revoked"):
        row = res["revoked"]
        print(f"Revoked countersign {row.get('supersedes_id')} ({row.get('id')})")
        return
    row = res["countersign"]
    ev = row.get("evidence") or {}
    how = " (already countersigned)" if res.get("already_countersigned") else ""
    print(f"Countersigned {ev.get('repo')}#{ev.get('change_id')} at {ev.get('head_sha')}: {row.get('id')}{how}")
    if res.get("reconciled"):
        print(f"  Reconciled the out-of-band merge: land_change {res['reconciled'].get('land_change_id')}")


def _handle_countersign(args: Any, as_json: bool, plugin_dir: Path) -> None:
    _refuse_in_worker("countersign", as_json)
    error = _countersign_preflight(args)
    if error is not None:
        _emit_error_and_exit(error, as_json)
    try:
        if args.revoke is not None:
            res = revoke_countersign(args.repo, args.change_id, args.revoke, why=args.why, actor="cli")
        else:
            res = countersign_change(
                args.repo, args.change_id, expected_head_sha=args.expected_head_sha, verify_card_ids=args.cards,
                panel_id=args.panel, why=args.why, actor="cli", workstream=args.workstream,
            )
    except CountersignConflictError as exc:
        expected = exc.expected
        _emit_error_and_exit(f"{exc} (expected verify_card_ids {expected.get('verify_card_ids')}, panel_id "
                             f"{expected.get('panel_id')!r})", as_json)
    except (CountersignOwnerOnlyError, CountersignForgeError, CountersignUnavailableError, RepoNotFoundError,
            ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        _print_countersign(res)


def _parser_close_change(sub: Any) -> Any:
    p = sub.add_parser(
        "close-change",
        help="Close (abandon) or supersede a Factonio Change (PR / MR) and archive its Kanban Cards (fail-closed).",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("change_id", type=int, help="Change number to close.")
    p.add_argument("--reason", choices=CLOSE_CHANGE_REASONS, default="abandoned",
                   help="Why the Change closes (default: abandoned).")
    p.add_argument("--superseded-by", dest="superseded_by", type=int, default=None,
                   help="Replacement change number (only with --reason superseded).")
    p.add_argument("--delete-branch", action="store_true", help="Delete the Change's head branch when closing it.")
    p.add_argument("--archive-workstream", action="store_true",
                   help="Archive every Card of the Change's Workstream, not only the Cards targeting this Change.")
    p.add_argument("--workstream", default=None, help="Workstream (default: inferred from kanban.db).")
    p.add_argument("--card-id", default=None, help="Kanban Card id for the Decision Trail.")
    p.add_argument("--why", default=None, help="Rationale recorded in the Decision Trail.")
    return p


def _print_close_change(res: dict[str, Any]) -> None:
    if res.get("ok"):
        how = "already closed" if res.get("pr_already_closed") else "closed"
        print(f"Change {res['repo']}#{res['pr_number']} {how} ({res['reason']}); archived {res['archived_count']} Card(s)")
        return
    label = "Refused" if res.get("refused") else "Error"
    print(f"{label}: {res.get('error')}", file=sys.stderr)
    if res.get("running_card_ids"):
        print(f"  running: {', '.join(res['running_card_ids'])}", file=sys.stderr)


def _handle_close_change(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = close_pr(
        args.repo,
        args.change_id,
        reason=args.reason,
        superseded_by_pr=args.superseded_by,
        delete_branch=bool(args.delete_branch),
        archive_workstream=bool(args.archive_workstream),
        workstream=args.workstream,
        card_id=args.card_id,
        why=args.why,
        actor="cli",
    )
    if as_json:
        _emit_json(res)
    else:
        _print_close_change(res)
    _exit_unless(res.get("ok"))


def _parser_archive(sub: Any) -> Any:
    p = sub.add_parser(
        "archive",
        help="Archive every Factonio Kanban Card of a Workstream (refuses while any Card is running).",
    )
    p.add_argument("workstream", help="Workstream to archive.")
    p.add_argument("--repo", default=None, help="Repository slug or 'owner/repo' for the Decision Trail.")
    p.add_argument("--why", default=None, help="Rationale recorded in the Decision Trail.")
    return p


def _print_archive(res: dict[str, Any]) -> None:
    if res.get("ok"):
        if res.get("already_archived"):
            print(f"Workstream {res['workstream']} is already archived.")
        else:
            print(f"Archived {res['archived_count']} Card(s) in Workstream {res['workstream']}.")
        return
    label = "Refused" if res.get("refused") else "Error"
    print(f"{label}: {res.get('error')}", file=sys.stderr)


def _handle_archive(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = archive_workstream(args.workstream, why=args.why, repo_spec=args.repo, actor="cli")
    if as_json:
        _emit_json(res)
    else:
        _print_archive(res)
    _exit_unless(res.get("ok"))


def _parser_worktrees(sub: Any) -> Any:
    p = sub.add_parser(
        "worktrees",
        help="Audit git worktrees into safety buckets (read-only unless --prune-safe or --strip-regenerable).",
    )
    p.add_argument("repo", nargs="?", default=None, help="Repository slug, 'owner/repo', or local path (default: all registered).")
    p.add_argument("--base", default=None, help="Base ref for merged detection (default: origin/<default_branch>).")
    p.add_argument(
        "--prune-safe",
        action="store_true",
        help="Remove ONLY worktrees in the 'safe' bucket; held/review worktrees are never touched.",
    )
    p.add_argument(
        "--strip-regenerable",
        action="store_true",
        help="Remove only regenerable ignored entries (node_modules/, __pycache__/, ...) from linked worktrees that "
        "are not the registered checkout, not locked and not owned by an active Kanban card.",
    )
    p.add_argument("--dry-run", action="store_true", help="--strip-regenerable: list what would be removed.")
    return p


def _worktrees_mode(args: Any) -> str:
    """``audit`` / ``prune`` / ``strip``; `ValueError` for a combination that could surprise (fail closed)."""
    prune, strip = bool(getattr(args, "prune_safe", False)), bool(getattr(args, "strip_regenerable", False))
    if prune and strip:
        raise ValueError("--strip-regenerable cannot be combined with --prune-safe")
    if getattr(args, "dry_run", False) and not strip:
        raise ValueError("--dry-run only applies to --strip-regenerable")
    return "strip" if strip else ("prune" if prune else "audit")


def _handle_worktrees(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        mode = _worktrees_mode(args)
        if mode == "strip":
            res = strip_regenerable_worktrees(args.repo, dry_run=bool(args.dry_run))
        else:
            res = (prune_safe_worktrees if mode == "prune" else audit_worktrees)(args.repo, base_ref=args.base)
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        {"strip": _print_strip, "prune": _print_prune, "audit": _print_audit}[mode](res)
    _exit_unless(res.get("ok"))


def _print_strip(res: dict[str, Any]) -> None:
    verb = "Would strip" if res["dry_run"] else "Stripped"
    for item in res["stripped"]:
        print(f"{verb:<11} {item['path']}: {item['entry']} ({human_size(item['bytes'])})")
    for item in res["skipped"]:
        print(f"Skipped     {item['path']} [{item['reason']}]")
    for item in res["errors"]:
        print(f"Error       {item['path']}: {item.get('entry') or ''} {item['error']}")
    for err in res["kanban_errors"]:
        print(f"Kanban      {err}")
    print(f"\n{'Reclaimable' if res['dry_run'] else 'Reclaimed'}: {res['reclaimed_human']} ({SIZE_NOTE})")


def _parser_cache(sub: Any) -> Any:
    p = sub.add_parser(
        "cache",
        help="Report (status, read-only) or prune (owner only) the persistent Repository caches and throwaway "
        "checkouts below plugin-data/factonio/.",
    )
    p.add_argument("action", choices=["status", "prune"], help="Cache action.")
    p.add_argument("repo", nargs="?", default=None,
                   help="Registered Repository slug or 'owner/repo' (default: every registered Repository).")
    p.add_argument("--deps", action="store_true", help="prune: the Repositories' dependency snapshots (deps/).")
    p.add_argument("--orphans", action="store_true",
                   help="prune: cache roots of no registered Repository and leftover .trash-* entries (global).")
    p.add_argument("--work", action="store_true",
                   help="prune: stale throwaway checkouts and mv-slots of no registered Repository (global).")
    p.add_argument("--tool-caches", action="store_true",
                   help="prune: the Repositories' cache_env tool cache directories.")
    p.add_argument("--dry-run", action="store_true", help="prune: report what would be removed; change nothing.")
    return p


def _handle_cache(args: Any, as_json: bool, plugin_dir: Path) -> None:
    selectors = [s for s in CACHE_SELECTORS if getattr(args, s, False)]
    if args.action == "prune" and not selectors:
        message = "cache prune needs at least one of --deps, --orphans, --work, --tool-caches"
        print(json.dumps({"ok": False, "error": message}) if as_json else f"Error: {message}",
              file=sys.stdout if as_json else sys.stderr)
        sys.exit(2)
    try:
        res = cache_status(args.repo) if args.action == "status" else \
            prune_caches(args.repo, selectors, dry_run=bool(args.dry_run))
    except (RepoNotFoundError, ValueError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        (_print_cache_status if args.action == "status" else _print_cache_prune)(res)
    _exit_unless(res.get("ok"))


def _size_label(item: dict[str, Any]) -> str:
    return _bound(item.get("exact", True)) + str(item["human"])


def _print_cache_status(res: dict[str, Any]) -> None:
    for name in ("caches", "work"):
        area = res[name]
        print(f"{name}/: " + ("usable" if area["usable"] else f"REFUSED ({area['error']})"))
    for repo in res["repos"]:
        root = repo["cache_root"]
        state = "in use" if root["in_use"] else ("usable" if root["usable"] else ("unusable" if root["exists"]
                                                                                  else "absent"))
        print(f"{repo['slug']}: cache root {root['id']} ({state})")
        for env in repo["cache_env"]:
            print(f"  {env['name']:<20} {_size_label(env):>12}  {', '.join(env['keys']) or '-'}")
        deps = repo["deps"]
        print(f"  deps: {deps['count']} snapshot(s), {deps['human']}, last used {deps['last_used'] or '-'}")
        slots = repo["busy_slots"]
        print(f"  busy slots: cache {slots['cache'] or '-'}, mv {slots['mv'] or '-'}")
    for item in res["caches"]["orphans"]:
        print(f"orphan cache root {item['name']} {_size_label(item)}" + (" [busy]" if item["busy"] else ""))
    for item in res["work"]["stale"]:
        print(f"stale work/{item['name']} {_size_label(item)}")
    print(f"Note: {res['note']}")


def _print_cache_prune(res: dict[str, Any]) -> None:
    verb = "Would remove" if res["dry_run"] else "Removed"
    for item in res["removed"]:
        print(f"{verb:<12} {item['kind']} {item['repo'] or '-'} {item['name']} ({_size_label(item)})")
    for item in res["busy"]:
        print(f"{'Busy':<12} {item['kind']} {item['repo'] or '-'} {item['name']} (kept)")
    for item in res["errors"]:
        print(f"{'Error':<12} {item['kind']} {item['repo'] or '-'} {item['name']}: {item['error']}")
    print(f"\n{'Reclaimable' if res['dry_run'] else 'Reclaimed'}: {_bound(res['reclaimed_exact'])}"
          f"{res['reclaimed_human']} (logical bytes)")


_TRAIL_PHASE_HELP = (
    "Filter by Phase (define, design, build, verify, verify-code, verify-behavior, gate, merge, escape, ...); "
    "legacy implement / verify-diff / verify-blackbox rows match their canonical name."
)


def _parser_trail(sub: Any) -> Any:
    p = sub.add_parser("trail", help="Show the append-only Factonio Decision Trail (trail.db).")
    p.add_argument("--workstream", default=None, help="Filter by Workstream.")
    p.add_argument("--repo", default=None, help="Filter by Repository slug or 'owner/repo'.")
    p.add_argument("--phase", default=None, help=_TRAIL_PHASE_HELP)
    p.add_argument("--card", dest="card_id", default=None, help="Filter by Kanban Card id.")
    p.add_argument(
        "--limit", type=int, default=None, help="Max decisions to show, newest first (default: 50; --recall: 12)."
    )
    p.add_argument("--markdown", action="store_true", help="Render a Markdown table (for PRs, retros, handoffs).")
    p.add_argument(
        "--audit",
        action="store_true",
        help="Read-only pre-handoff evidence audit over every matching active decision "
        "(exit 0 when clean, 1 when findings exist).",
    )
    p.add_argument(
        "--recall",
        action="store_true",
        help="Read-only cross-workstream recall: prior escapes, superseded dead ends, rejects/blocks, "
        "and --query-relevant decisions (scope with --repo; --workstream is excluded).",
    )
    p.add_argument("--query", default=None, help="recall: free-text request to match relevant decisions.")
    # No argparse ``choices``: a choices check would consume a stray value first and mask the "unrecognized
    # arguments" error of a retired flag such as ``--tenant ws-a``; `_handle_trail` rejects any other action (exit 2).
    p.add_argument("action", nargs="?", default=None, metavar="{export-otlp}",
                   help="export-otlp: print every matching Workstream as one OTLP/JSON trace line (read-only).")
    p.add_argument("--out", default=None, metavar="PATH",
                   help="export-otlp: atomically write the JSONL to PATH (its parent must exist) instead of stdout.")
    p.add_argument("--send", action="store_true",
                   help="export-otlp: POST each line to the configured otlp_endpoint (owner only).")
    return p


def _emit_rendered(data: Any, as_json: bool, markdown: bool, render_md: Callable, render_text: Callable) -> None:
    if as_json:
        _emit_json(data)
    elif markdown:
        print(render_md(data), end="")
    else:
        print(render_text(data))


def _handle_trail_recall(args: Any, as_json: bool) -> None:
    if getattr(args, "audit", False):
        _emit_error_and_exit("--recall and --audit are mutually exclusive", as_json)
    recall = recall_decisions(
        repo=args.repo,
        query=args.query,
        exclude_workstream=args.workstream,
        limit=args.limit if args.limit is not None else RECALL_DEFAULT_LIMIT,
    )
    _emit_rendered(recall, as_json, args.markdown, render_recall_markdown, render_recall_text)
    _exit_unless(recall.get("ok"))


def _handle_trail_audit(args: Any, as_json: bool) -> None:
    audit = audit_trail_evidence(workstream=args.workstream, repo=args.repo, phase=args.phase, card_id=args.card_id)
    _emit_rendered(audit, as_json, args.markdown, render_trail_audit_markdown, render_trail_audit_text)
    _exit_unless(audit.get("clean"))


def _render_trail_summary_text(payload: dict[str, Any]) -> str:
    summary = payload["summary"]
    return (
        f"Decision trail: total={summary['total']} active={summary['active']} "
        f"superseded={summary['superseded']} (showing {len(payload['decisions'])})\n"
        + render_trail_text(payload["decisions"])
    )


# `trail` flags `export-otlp` rejects (exit 2): (argparse dest, flag).
_NOT_EXPORT_FLAGS = (("audit", "--audit"), ("recall", "--recall"), ("query", "--query"), ("phase", "--phase"),
                     ("card_id", "--card"), ("limit", "--limit"), ("markdown", "--markdown"))


def _usage_error_exit(message: str, as_json: bool) -> NoReturn:
    """A CLI usage error (argparse's exit code 2) as ``{"ok": false, "error"}`` JSON or ``Error:`` on stderr."""
    if as_json:
        print(json.dumps({"ok": False, "error": message}, indent=2))
    else:
        print(f"Error: {message}", file=sys.stderr)
    sys.exit(2)


def _collect_trail_export(args: Any) -> tuple[list[WorkstreamExport], Optional[str], Optional[str]]:
    """The exports, the ``--out`` path written and the ``--send`` URL; ``ValueError`` / ``OSError`` /
    ``sqlite3.Error`` before anything is written or sent (no matching Workstream, corrupt store, bad ``--out``)."""
    url = export_traces_url() if args.send else None
    exports = export_workstreams(workstream=args.workstream or None, repo=args.repo or None)
    if not exports:
        raise ValueError("no matching Workstream in trail.db or kanban.db")
    text = "".join(f"{e.line}\n" for e in exports)
    out = write_export_file(args.out, text) if args.out is not None else None
    return exports, out, url


def _handle_trail_export(args: Any, as_json: bool) -> None:
    # Identity, not equality: `--limit 0` == False must still be rejected.
    rejected = [flag for dest, flag in _NOT_EXPORT_FLAGS
                if getattr(args, dest, None) is not None and getattr(args, dest) is not False]
    if rejected:
        _usage_error_exit(f"trail export-otlp does not accept {', '.join(rejected)}", as_json)
    if args.send:
        _refuse_in_worker("trail export-otlp --send", as_json)
    try:
        exports, out, url = _collect_trail_export(args)
    except (ValueError, OSError, sqlite3.Error) as exc:
        _emit_error_and_exit(exc, as_json)
    send = send_lines(url, [e.line for e in exports]) if url else None
    res: dict[str, Any] = {
        "ok": not (send and send["failed"]), "workstreams": [e.summary() for e in exports],
        "spans": sum(e.spans for e in exports), "events": sum(e.events for e in exports), "out": out, "send": send,
        "requests": None if out is not None else [e.request for e in exports],
    }
    if send and send["failed"]:
        res["error"] = f"{send['failed']} of {len(exports)} OTLP request(s) failed"
    _print_trail_export(res, exports, as_json)
    _exit_unless(res["ok"])


def _print_trail_export(res: dict[str, Any], exports: list[WorkstreamExport], as_json: bool) -> None:
    if as_json:
        _emit_json(res)
        return
    send = res["send"]
    sent = f"Sent {send['sent']} of {len(exports)} request(s) to the OTLP endpoint." if send else ""
    if res["out"] is None:
        print("".join(f"{e.line}\n" for e in exports), end="")
        if sent:
            print(sent, file=sys.stderr)
    else:
        print(f"Exported {len(exports)} Workstream(s) ({res['spans']} spans, {res['events']} events) to "
              f"{res['out']}. {sent}".rstrip())
    if "error" in res:
        print(f"Error: {res['error']}", file=sys.stderr)


_TRAIL_ACTIONS = ("export-otlp",)


def _handle_trail(args: Any, as_json: bool, plugin_dir: Path) -> None:
    action = getattr(args, "action", None)
    if action is not None and action not in _TRAIL_ACTIONS:
        _usage_error_exit(f"invalid trail action (choose from {', '.join(_TRAIL_ACTIONS)})", as_json)
    if action == "export-otlp":
        _handle_trail_export(args, as_json)
        return
    if getattr(args, "out", None) is not None or getattr(args, "send", False):
        _usage_error_exit("--out and --send require `hermes factonio trail export-otlp`", as_json)
    if getattr(args, "recall", False):
        _handle_trail_recall(args, as_json)
        return
    if getattr(args, "audit", False):
        _handle_trail_audit(args, as_json)
        return
    payload = trail_payload(
        workstream=args.workstream,
        repo=args.repo,
        phase=args.phase,
        card_id=args.card_id,
        limit=args.limit if args.limit is not None else 50,
    )
    _emit_rendered(
        payload, as_json, args.markdown, lambda p: render_trail_markdown(p["decisions"]), _render_trail_summary_text
    )


def _parser_metrics(sub: Any) -> Any:
    p = sub.add_parser(
        "metrics",
        help="Show factory KPIs, capture a long-term trail.db snapshot, or show snapshot history.",
    )
    p.add_argument(
        "--range", dest="range_key", choices=list(RANGE_SECONDS), default=None,
        help="KPI window (default 30d; --snapshot defaults to all; with --history it is the --since fallback).",
    )
    p.add_argument("--workstream", default=None, help="Filter KPIs/history by workstream; tags a --snapshot.")
    p.add_argument("--repo", default=None, help="Filter history by Repository slug or 'owner/repo'; tags a --snapshot.")
    p.add_argument("--history", action="store_true", help="Show long-term metric snapshots (oldest first).")
    p.add_argument("--snapshot", action="store_true", help="Capture a factory-wide snapshot into trail.db now.")
    p.add_argument("--source", default=None, help="history: filter by source (merge, panel_consensus, retro, manual).")
    p.add_argument("--since", default=None, help="history: 1d, 3d, 7d, 30d, 90d, all, or an ISO-8601 timestamp.")
    p.add_argument("--limit", type=int, default=100, help="history: latest N snapshots, 1..1000 (default: 100).")
    return p


def _parser_harness(sub: Any) -> Any:
    p = sub.add_parser(
        "harness",
        help="Bootstrap, validate, show, drift-audit, prove red-before-green, prove probe sensitivity, replay a "
        "formal JSONL trace (verify-trace) or model-check a formal spec (verify-model), run the zero-LLM "
        "Mechanical Checks, migrate schema v2/v3 to v4, print (env) or run (setup) "
        "the owner-approved cache environment and setup of a Worktree, scaffold a non-clobbering formal starter kit "
        "(formal-starter), OTLP/JSON span capture (o11y-starter) or feature-flag audit script and registry "
        "(flag-starter), Go / Rust architecture graph check and baseline (arch-starter), git-relative file-LOC "
        "check, config and native-linter structural recipe (structure-starter), or (owner only) approve the exact "
        "auto-executed command digest of a Repository's .factonio/ harness.",
    )
    p.add_argument("action", choices=["init", "check", "show", "audit", "prove-red", "prove-sensitivity",
                                      "verify-trace", "verify-model", "run-mechanical-checks", "approve", "migrate",
                                      "env", "setup",
                                      "formal-starter", "o11y-starter", "flag-starter", "arch-starter",
                                      "structure-starter"],
                   help="Harness action.")
    p.add_argument("repo", help="Repository slug, 'owner/repo', or local checkout path (env / setup: the registered "
                   "checkout or one of its linked Worktrees).")
    p.add_argument("--force", action="store_true", help="init: overwrite an existing harness (hooks are kept).")
    p.add_argument("--dry-run", action="store_true",
                   help="init / migrate: print the generated or migrated harness without writing (migrate "
                        "--dry-run --json prints the full migrated manifest, including the converted setup argv).")
    p.add_argument(
        "--base",
        dest="base_ref",
        default=None,
        help="audit: git ref to compare against (default: harness base_commit); "
        "check / run-mechanical-checks: git ref whose committed harness gates must not be loosened (default: HEAD); "
        "prove-red: required base ref at which --cmd must fail.",
    )
    p.add_argument(
        "--prove",
        action="store_true",
        help="init: run Doctor, required hooks and an evidence-survival probe; fail closed and roll back on failure.",
    )
    p.add_argument("--run-doctor", action="store_true", help="check: also run the Doctor commands.")
    p.add_argument("--run-hooks", action="store_true", help="check: also run declared hooks.")
    p.add_argument("--parallel-hooks", action="store_true",
                   help="check: run hooks concurrently (bounded pool, manifest-ordered report); "
                   "also FACTONIO_PARALLEL_HOOKS=1.")
    p.add_argument("--run-read-only-probes", action="store_true",
                   help="check: run every read_only feature command twice and fail on mutation or divergence.")
    p.add_argument("--cmd", default=None, help="prove-red: command that must pass now and fail at --base; "
                   "prove-sensitivity: positive control that must exit 0.")
    p.add_argument("--negative-cmd", dest="negative_cmd", default=None,
                   help="prove-sensitivity: the same check with a fault injected; must exit with a real nonzero code.")
    p.add_argument("--test-file", dest="test_files", action="append", default=None,
                   help="prove-red: Repository-relative test file overlaid onto the base worktree (repeatable).")
    p.add_argument("--config", dest="config_path", default=None,
                   help="verify-trace / verify-model: Repository-relative formal trace config JSON (e.g. a formal_spec "
                   "trace_config).")
    p.add_argument("--trace", dest="trace_path", default=None,
                   help="verify-trace: schema-v1 JSONL boundary trace (relative paths resolve against the Repository).")
    p.add_argument("--spec", dest="spec_path", default=None,
                   help="verify-trace / verify-model: override the config's Repository-relative `.qnt` / `.tla` "
                   "spec_path.")
    p.add_argument("--holdout-dir", dest="holdout_dir", default=None,
                   help="run-mechanical-checks: optional hidden scenario directory, only listed read-only (never executed) "
                   "into an opaque prose inventory.")
    p.add_argument("--unit", default=None,
                   help="run-mechanical-checks: Unit slug; list only <holdout-dir>/<unit>/ (flat dirs whole; an unresolvable "
                   "scope leaves the inventory unclassified).")
    p.add_argument("--timeout", type=int, default=None,
                   help=f"prove-red / prove-sensitivity / verify-trace / verify-model / run-mechanical-checks: per-run "
                   f"timeout in seconds (default {DEFAULT_HOOK_TIMEOUT}); setup: wall budget (default: the manifest's "
                   "setup_timeout).")
    p.add_argument("--ref", default=None,
                   help="approve: approve the harness committed at this git ref (read with git show; the checkout "
                   "is never touched) instead of the working tree.")
    p.add_argument("--revoke", action="store_true", help="approve: clear the Repository's active approval.")
    p.add_argument("--stack", default=None,
                   help="formal-starter / o11y-starter (required): python, js_ts, go or rust (the emitter's or "
                   "capture's language); arch-starter (required): go or rust (the architecture graph source); "
                   "structure-starter: python, js_ts, go, rust or generic (default; the include globs and native "
                   "recipe).")
    p.add_argument("--name", default=None,
                   help="formal-starter: Quint module / file stem (default state_machine; ^[a-z][a-z0-9_]{0,47}$).")
    p.add_argument("--backend", default=None, choices=FORMAL_STARTER_BACKENDS,
                   help="formal-starter: the kit's formal backend, quint (default) or tlc (TLA+ model and trace "
                   "config).")
    return p


def _hook_timeout(args: Any) -> int:
    timeout = getattr(args, "timeout", None)
    return DEFAULT_HOOK_TIMEOUT if timeout is None else timeout


def _run_harness_prove_red(args: Any) -> dict[str, Any]:
    if not args.base_ref or not getattr(args, "cmd", None):
        raise ValueError("harness prove-red requires --base <ref> and --cmd \"<command>\"")
    return prove_red_before_green(
        args.repo, base_ref=args.base_ref, command=args.cmd, test_files=getattr(args, "test_files", None),
        timeout=_hook_timeout(args),
    )


def _run_harness_prove_sensitivity(args: Any) -> dict[str, Any]:
    if not getattr(args, "cmd", None) or not getattr(args, "negative_cmd", None):
        raise ValueError("harness prove-sensitivity requires --cmd \"<positive>\" and --negative-cmd \"<faulted>\"")
    return prove_probe_sensitivity(args.repo, command=args.cmd, negative_command=args.negative_cmd,
                                   timeout=_hook_timeout(args))


def _run_harness_verify_trace(args: Any) -> dict[str, Any]:
    if not getattr(args, "config_path", None) or not getattr(args, "trace_path", None):
        raise ValueError("harness verify-trace requires --config <trace_config.json> and --trace <trace.jsonl>")
    return verify_formal_trace(args.repo, config_path=args.config_path, trace_path=args.trace_path,
                               spec_path=getattr(args, "spec_path", None),
                               timeout=_hook_timeout(args))


def _run_harness_verify_model(args: Any) -> dict[str, Any]:
    if not getattr(args, "config_path", None):
        raise ValueError("harness verify-model requires --config <trace_config.json>")
    if getattr(args, "trace_path", None):
        raise ValueError("harness verify-model checks the model only; replay a trace with harness verify-trace")
    return verify_formal_model(args.repo, config_path=args.config_path, spec_path=getattr(args, "spec_path", None),
                               timeout=_hook_timeout(args))


def _run_harness_run_mechanical_checks(args: Any) -> dict[str, Any]:
    return run_mechanical_checks(args.repo, holdout_dir=getattr(args, "holdout_dir", None), base_ref=args.base_ref,
                                timeout=_hook_timeout(args), unit=getattr(args, "unit", None))


def _run_harness_migrate(args: Any) -> dict[str, Any]:
    dry_run = bool(getattr(args, "dry_run", False))
    if not dry_run:
        _refuse_in_worker("harness migrate", bool(getattr(args, "json", False)))
    return migrate_harness(args.repo, dry_run=dry_run,
                           **{k: v for k, v in _cli_trail_context().items() if k != "actor"})


def _run_harness_formal_starter(args: Any) -> dict[str, Any]:
    if getattr(args, "force", False):
        raise ValueError("harness formal-starter never overwrites existing files; --force is not supported")
    if not getattr(args, "stack", None):
        raise ValueError("harness formal-starter requires --stack python|js_ts|go|rust")
    name = getattr(args, "name", None)
    try:
        backend = getattr(args, "backend", None)
        return scaffold_formal_starter(args.repo, stack=args.stack,
                                       name=DEFAULT_STARTER_NAME if name is None else name,
                                       dry_run=bool(getattr(args, "dry_run", False)),
                                       backend=DEFAULT_STARTER_BACKEND if backend is None else backend)
    except OSError as exc:  # the partial kit is already rolled back
        raise ValueError(f"harness formal-starter could not write the kit (nothing kept): {exc}") from exc


def _o11y_starter_refusal(args: Any) -> Optional[str]:
    if getattr(args, "force", False):
        return "harness o11y-starter never overwrites existing files; --force is not supported"
    for flag in ("name", "backend"):
        if getattr(args, flag, None) is not None:
            return f"harness o11y-starter writes one fixed file; --{flag} is not supported"
    stack = getattr(args, "stack", None)
    if stack not in O11Y_STARTER_STACKS:
        return f"harness o11y-starter requires --stack {'|'.join(O11Y_STARTER_STACKS)}; got {stack!r}"
    return None


def _run_harness_o11y_starter(args: Any) -> dict[str, Any]:
    """Unsupported or missing arguments are a ``refused`` result (``REFUSED:``, exit 1), never a write."""
    dry_run = bool(getattr(args, "dry_run", False))
    stack = getattr(args, "stack", None)
    refusal = _o11y_starter_refusal(args)
    if refusal is not None:
        return {"ok": False, "written": False, "dry_run": dry_run, "refused": True, "repo": args.repo,
                "stack": stack, "error": refusal}
    try:
        return scaffold_o11y_starter(args.repo, stack=args.stack, dry_run=dry_run)
    except OSError as exc:  # the partial write is already rolled back
        raise ValueError(f"harness o11y-starter could not write the capture (nothing kept): {exc}") from exc


def _run_harness_flag_starter(args: Any) -> dict[str, Any]:
    for flag, set_ in (("--force", getattr(args, "force", False)), ("--stack", getattr(args, "stack", None) is not None),
                       ("--name", getattr(args, "name", None) is not None),
                       ("--backend", getattr(args, "backend", None) is not None)):
        if set_:
            raise ValueError(f"harness flag-starter writes two fixed files and never overwrites; {flag} is not "
                             "supported")
    try:
        return scaffold_flag_starter(args.repo, dry_run=bool(getattr(args, "dry_run", False)))
    except OSError as exc:  # the partial write is already rolled back
        raise ValueError(f"harness flag-starter could not write the kit (nothing kept): {exc}") from exc


def _arch_starter_refusal(args: Any) -> Optional[str]:
    if getattr(args, "force", False):
        return "harness arch-starter never overwrites existing files; --force is not supported"
    for flag in ("name", "backend"):
        if getattr(args, flag, None) is not None:
            return f"harness arch-starter writes two fixed files; --{flag} is not supported"
    stack = getattr(args, "stack", None)
    if stack not in ARCH_STARTER_STACKS:
        return f"harness arch-starter requires --stack {'|'.join(ARCH_STARTER_STACKS)}; got {stack!r}"
    return None


def _run_harness_arch_starter(args: Any) -> dict[str, Any]:
    """Unsupported or missing arguments are a ``refused`` result (``REFUSED:``, exit 1), never a write."""
    dry_run = bool(getattr(args, "dry_run", False))
    refusal = _arch_starter_refusal(args)
    if refusal is not None:
        return {"ok": False, "written": False, "dry_run": dry_run, "refused": True, "repo": args.repo,
                "stack": getattr(args, "stack", None), "error": refusal}
    try:
        return scaffold_arch_starter(args.repo, stack=args.stack, dry_run=dry_run)
    except OSError as exc:  # the partial write is already rolled back
        raise ValueError(f"harness arch-starter could not write the kit (nothing kept): {exc}") from exc


def _structure_starter_refusal(args: Any) -> Optional[str]:
    if getattr(args, "force", False):
        return "harness structure-starter never overwrites existing files; --force is not supported"
    for flag in ("name", "backend"):
        if getattr(args, flag, None) is not None:
            return f"harness structure-starter writes fixed files; --{flag} is not supported"
    stack = getattr(args, "stack", None)
    if stack is not None and stack not in STRUCTURE_STARTER_STACKS:
        return f"harness structure-starter requires --stack {'|'.join(STRUCTURE_STARTER_STACKS)}; got {stack!r}"
    return None


def _run_harness_structure_starter(args: Any) -> dict[str, Any]:
    """Unsupported arguments are a ``refused`` result (``REFUSED:``, exit 1), never a write; ``--stack`` defaults to
    ``generic``."""
    dry_run = bool(getattr(args, "dry_run", False))
    refusal = _structure_starter_refusal(args)
    if refusal is not None:
        return {"ok": False, "written": False, "dry_run": dry_run, "refused": True, "repo": args.repo,
                "stack": getattr(args, "stack", None), "error": refusal}
    try:
        return scaffold_structure_starter(args.repo, stack=args.stack or "generic", dry_run=dry_run)
    except OSError as exc:  # the partial write is already rolled back
        raise ValueError(f"harness structure-starter could not write the kit (nothing kept): {exc}") from exc


_HARNESS_RUNNERS: dict[str, Callable[[Any], dict[str, Any]]] = {
    "prove-red": _run_harness_prove_red,
    "prove-sensitivity": _run_harness_prove_sensitivity,
    "verify-trace": _run_harness_verify_trace,
    "verify-model": _run_harness_verify_model,
    "run-mechanical-checks": _run_harness_run_mechanical_checks,
    "approve": lambda args: approve_harness(args.repo, ref=getattr(args, "ref", None),
                                            revoke=bool(getattr(args, "revoke", False))),
    "migrate": _run_harness_migrate,
    "env": lambda args: harness_env(args.repo),
    "setup": lambda args: harness_setup(args.repo, timeout=getattr(args, "timeout", None)),
    "formal-starter": _run_harness_formal_starter,
    "o11y-starter": _run_harness_o11y_starter,
    "flag-starter": _run_harness_flag_starter,
    "arch-starter": _run_harness_arch_starter,
    "structure-starter": _run_harness_structure_starter,
}


def _run_harness(args: Any) -> dict[str, Any]:
    action = args.action
    if action == "init":
        return bootstrap_verify_harness(args.repo, force=bool(args.force), dry_run=bool(args.dry_run), prove=bool(args.prove))
    if action == "check":
        return check_harness(
            args.repo, run_doctor=bool(args.run_doctor), run_hooks=bool(args.run_hooks), base_ref=args.base_ref,
            run_read_only_probes=bool(getattr(args, "run_read_only_probes", False)),
            parallel_hooks=bool(getattr(args, "parallel_hooks", False)),
        )
    if action in _HARNESS_RUNNERS:
        return _HARNESS_RUNNERS[action](args)
    if action == "show":
        return show_harness(args.repo)
    return audit_harness(args.repo, base_ref=args.base_ref, **_cli_trail_context())


def _handle_harness(args: Any, as_json: bool, plugin_dir: Path) -> None:
    action = args.action
    try:
        res = _run_harness(args)
    except ValueError as exc:  # verify-model: exit 2 on invalid args/config (1 stays its fail/unrunnable exit)
        _emit_error_and_exit(exc, as_json, code=2 if action == "verify-model" else 1)
    if as_json:
        _emit_json(res if action == "env" else {"action": action, **res})  # env: exactly its documented keys
    else:
        _print_harness(action, res)
    _exit_unless(res.get("ok") and not (action == "audit" and res.get("drifted")))


def _parser_issues(sub: Any) -> Any:
    p = sub.add_parser(
        "issues",
        help="Read-only GitHub Issues intake triage (stop-the-line, allowlist, dedup, .factonio/ translation).",
    )
    p.add_argument("repo", help="Registered Repository slug or 'owner/repo'.")
    p.add_argument("--issue", type=int, default=None, help="Triage one issue number only.")
    p.add_argument("--label", action="append", default=None, help="Only non-urgent open issues with this label (repeatable; stop-the-line issues are always included).")
    p.add_argument("--require-label", default=None, help="Opt-in label every automated issue must carry.")
    p.add_argument(
        "--allow-author", action="append", default=None, help="Login allowed regardless of association (repeatable)."
    )
    p.add_argument(
        "--allow-label", action="append", default=None, help="Maintainer label that passes the author gate (repeatable)."
    )
    p.add_argument(
        "--limit",
        type=int,
        default=30,
        help=(
            "Total issues to triage (default 30, max 100): every stop-the-line issue is always included, even "
            "beyond the limit, and the remaining slots go to the oldest non-urgent issues."
        ),
    )
    return p


def _handle_issues(args: Any, as_json: bool, plugin_dir: Path) -> None:
    try:
        res = triage_repo_issues(
            args.repo,
            issue_number=args.issue,
            labels=args.label,
            require_opt_in_label=args.require_label,
            allowed_authors=args.allow_author,
            allowed_labels=args.allow_label,
            limit=args.limit,
        )
    except (ValueError, RuntimeError) as exc:
        _emit_error_and_exit(exc, as_json)
    if as_json:
        _emit_json(res)
    else:
        _print_issue_triage(res)


def _parser_eval(sub: Any) -> Any:
    p = sub.add_parser(
        "eval",
        help="Blind A/B skill/model eval, Information Barrier transcript audit, skill bloat or portability check (offline).",
    )
    add_eval_arguments(p, json_default=argparse.SUPPRESS)
    return p


def _handle_eval(args: Any, as_json: bool, plugin_dir: Path) -> None:
    code = run_eval_cli(args)
    if code:
        sys.exit(code)


def _parser_doctor(sub: Any) -> Any:
    return sub.add_parser("doctor", help="Verify git, gh auth, worker profile, Kanban config, and Phase models.")


def _print_doctor(res: dict[str, Any]) -> None:
    for chk in res["checks"]:
        mark = "OK  " if chk["ok"] else "FAIL"
        print(f"  [{mark}] {chk['name']}: {chk['detail']}")
    if res["warnings"]:
        print("\nWarnings:")
        for w in res["warnings"]:
            print(f"  - {w}")


def _handle_doctor(args: Any, as_json: bool, plugin_dir: Path) -> None:
    res = run_doctor(plugin_dir)
    if as_json:
        _emit_json(res)
    else:
        _print_doctor(res)
    _exit_unless(res["ok"])


def _parser_arena(sub: Any) -> Any:
    p = sub.add_parser(
        "arena",
        help="Opt-in arena: competing cross-vendor define/design candidates plus a judge (spawn), or its progress (status).",
    )
    p.add_argument("action", choices=["spawn", "status"], help="Arena action.")
    p.add_argument("repo", nargs="?", default=None, help="spawn: Repository slug or 'owner/repo'.")
    p.add_argument("--request", default=None, help="spawn: problem statement or design brief for every candidate.")
    p.add_argument("--target", choices=list(ARENA_TARGETS), default="define", help="spawn: define or design.")
    p.add_argument("--workstream", default=None, help="Workstream (spawn: omit to derive; status: latest arena).")
    p.add_argument("--title", default=None, help="spawn: short arena title.")
    p.add_argument(
        "--candidate",
        dest="candidates",
        action="append",
        default=None,
        help="spawn: candidate 'provider/model' (repeat; default: the configured verify_panel).",
    )
    p.add_argument("--judge-model", default=None, help="Judge 'provider/model' override.")
    p.add_argument("--no-judge", action="store_true", help="spawn: do not create the judge Card yet.")
    p.add_argument(
        "--strict-cross-vendor",
        action="store_true",
        help="Fail closed unless the judge's vendor family differs from every candidate's.",
    )
    p.add_argument("--parent", dest="parents", action="append", default=None, help="spawn: parent Card id (repeat).")
    p.add_argument("--arena-id", default=None, help="status: arena id (ar_...).")
    p.add_argument("--spawn-judge", action="store_true", help="status: create the judge Card if none exists.")
    return p


# --- telemetry -------------------------------------------------------------------------------------------------------

_TELEMETRY_WRITE_FLAGS = ("export", "endpoint", "clear_endpoint", "file_path", "clear_file_path")


def _parser_telemetry(sub: Any) -> Any:
    p = sub.add_parser(
        "telemetry",
        help="Show (read-only) or set (owner only) the OTLP trace export settings in the root config.yaml.",
    )
    p.add_argument("--export", default=None, metavar="off|file|http|both", help="Set otlp_export (owner only).")
    endpoint = p.add_mutually_exclusive_group()
    endpoint.add_argument("--endpoint", default=None, metavar="URL",
                          help="Set otlp_endpoint: an http(s) OTLP collector base URL (owner only).")
    endpoint.add_argument("--clear-endpoint", action="store_true", help="Unset otlp_endpoint (owner only).")
    file_path = p.add_mutually_exclusive_group()
    file_path.add_argument("--file-path", default=None, metavar="PATH",
                           help="Set otlp_file_path: an absolute JSONL file path (owner only).")
    file_path.add_argument("--clear-file-path", action="store_true",
                           help="Restore the default traces/factory-traces.jsonl file sink (owner only).")
    return p


def _handle_telemetry(args: Any, as_json: bool, plugin_dir: Path) -> None:
    updated: list[str] = []
    if any(getattr(args, k, None) not in (None, False) for k in _TELEMETRY_WRITE_FLAGS):
        _refuse_in_worker("telemetry --export/--endpoint/--file-path", as_json)
        try:
            updates = telemetry_updates(
                export=args.export, endpoint=args.endpoint, clear_endpoint=bool(args.clear_endpoint),
                file_path=args.file_path, clear_file_path=bool(args.clear_file_path))
            save_telemetry(updates)
        except ValueError as exc:
            _emit_error_and_exit(exc, as_json)
        updated = sorted(updates)
    res = {"ok": True, "updated": updated, **telemetry_status()}
    if as_json:
        _emit_json(res)
        return
    _print_telemetry(res)


def _print_telemetry(res: dict[str, Any]) -> None:
    if res["updated"]:
        print(f"Updated {', '.join(res['updated'])}")
    export, endpoint, file = res["otlp_export"], res["otlp_endpoint"], res["otlp_file"]
    print(f"OTLP trace export: {export['effective']} ({export['source']})")
    print(f"  Endpoint: {endpoint['traces_url'] or 'not set'} ({endpoint['source']})")
    print(f"  File sink: {file['path'] or 'disabled'} ({file['source']})")
    print(f"  Active sinks: {', '.join(k for k, on in res['sinks'].items() if on) or 'none'}")
    print(f"  Auth headers: {res['auth_headers_configured']} from {' / '.join(res['auth_header_env'])}; "
          f"compression: {res['compression']}")
    for warning in res["warnings"]:
        print(f"  Warning: {warning}")


# --- Declarative registry ---------------------------------------------------------------------------------

CommandHandler = Callable[[argparse.Namespace, bool, Path], None]


@dataclass(frozen=True)
class CommandSpec:
    """One `hermes factonio <name>` subcommand: its parser builder and its handler."""

    name: str
    register_parser: Callable[[Any], Any]
    handler: CommandHandler
    aliases: tuple[str, ...] = ()
    json_help: str = "Output machine-readable JSON."
    adds_own_json: bool = False


COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("init", _parser_init, _handle_init),
    CommandSpec("add", _parser_add, _handle_add),
    CommandSpec("update", _parser_update, _handle_update, aliases=("edit",)),
    CommandSpec("remove", _parser_remove, _handle_remove),
    CommandSpec("list", _parser_list, _handle_list),
    CommandSpec("models", _parser_models, _handle_models),
    CommandSpec("panel", _parser_panel, _handle_panel),
    CommandSpec("start", _parser_start, _handle_start),
    CommandSpec("status", _parser_status, _handle_status),
    CommandSpec("verify", _parser_verify, _handle_verify),
    CommandSpec("change-gate", _parser_change_gate, _handle_change_gate),
    CommandSpec("restack-change", _parser_restack, _handle_restack),
    CommandSpec("publish-change", _parser_publish_change, _handle_publish_change),
    CommandSpec("land-change", _parser_land_change, _handle_land_change),
    CommandSpec("countersign", _parser_countersign, _handle_countersign),
    CommandSpec("close-change", _parser_close_change, _handle_close_change),
    CommandSpec("archive", _parser_archive, _handle_archive),
    CommandSpec("worktrees", _parser_worktrees, _handle_worktrees),
    CommandSpec("cache", _parser_cache, _handle_cache),
    CommandSpec("trail", _parser_trail, _handle_trail, json_help="Output the {decisions, summary, filters} JSON contract."),
    CommandSpec("metrics", _parser_metrics, _handle_metrics),
    CommandSpec("harness", _parser_harness, _handle_harness),
    CommandSpec("issues", _parser_issues, _handle_issues),
    CommandSpec("eval", _parser_eval, _handle_eval, adds_own_json=True),
    CommandSpec("doctor", _parser_doctor, _handle_doctor),
    CommandSpec("arena", _parser_arena, _handle_arena),
    CommandSpec("telemetry", _parser_telemetry, _handle_telemetry),
)

_COMMANDS_BY_NAME: dict[str, CommandSpec] = {
    name: spec for spec in COMMAND_SPECS for name in (spec.name, *spec.aliases)
}

_USAGE = (
    "Usage: hermes factonio {init|add|update|remove|list|models|start|status|verify|panel|change-gate|publish-change"
    "|land-change|countersign|close-change|archive|restack-change|worktrees|cache"
    "|harness|eval|issues|trail|metrics|arena|telemetry|doctor} [--json]"
)


def setup_parser(parser: Any) -> None:
    """Build the `hermes factonio` parser: a root `--json` plus every `CommandSpec` subparser."""
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON.")
    sub = parser.add_subparsers(dest="factonio_cmd")
    for spec in COMMAND_SPECS:
        command_parser = spec.register_parser(sub)
        if not spec.adds_own_json:
            _add_json_flag(command_parser, help=spec.json_help)


def handle_cli(args: Any, plugin_dir: Path) -> None:
    """Dispatch parsed `hermes factonio` args to the matching `CommandSpec` handler."""
    spec = _COMMANDS_BY_NAME.get(getattr(args, "factonio_cmd", None) or "")
    if spec is None:
        print(_USAGE)
        return
    spec.handler(args, bool(getattr(args, "json", False)), plugin_dir)


def register_cli(ctx: Any, plugin_dir: Path) -> None:
    """Register `hermes factonio <subcommand>`."""
    ctx.register_cli_command(
        "factonio",
        help=(
            "Manage the Factonio pure-Hermes software factory "
            "(init, add, update, models, start, status, verify, panel, change-gate, publish-change, land-change, countersign, close-change, archive, restack-change, worktrees, cache, "
            "harness, "
            "eval, issues, "
            "trail, metrics, arena, telemetry, doctor)."
        ),
        setup_fn=setup_parser,
        handler_fn=lambda args: handle_cli(args, plugin_dir),
    )
