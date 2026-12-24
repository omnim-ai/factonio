"""Repository registry commands (`add`, `update`, `remove`, `list`, `models`, `panel`): argument builders,
handlers and printers."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import (
    DESIGN_PROVIDERS,
    OPT_IN_PHASES,
    check_cross_model_warning,
    list_repos,
    resolve_all_phase_models,
    resolve_phase_model,
    MERGE_METHODS,
    resolve_generated_rebuild_command,
    resolve_repo_max_retries,
    resolve_rigor,
    resolve_verify_panel,
    strict_generated_rebuild_command,
)
from ..foundation.validators import MODEL_PHASE_SELECTORS, effective_opt_ins, resolve_model_phase_selector
from ..foundation.vocabulary import FORGE_IDS, OPT_IN_STATES, REPO_OPT_IN_FIELDS, canonical_glossary_phase
from .commands_common import (
    cli_int,
    effective_ci_pre_gates,
    effective_merge_methods,
    emit_error_and_exit,
    emit_json,
    exit_unless,
    GATE_CI_HELP,
    publish_policy_errors,
    publish_policy_label,
    target_badge,
)


def _print_panel(res: dict[str, Any]) -> None:
    badge = target_badge(res)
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


_POLICY_HELP = "Publish Policy: 'ask' keeps each Unit on a verified local branch until publish-change."
_MERGE_METHOD_HELP = "Merge method `gh pr merge` uses at the Merge Gate (default: settings.default_merge_method)"


_O11Y_HELP = "Owner-only opt-in for o11y_check, stored per Repository for future `harness audit` gap gating (default: off)."
_FLAG_AUDIT_HELP = "Owner-only opt-in for flag_audit, stored per Repository for future `harness audit` gap gating (default: off)."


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


def rebuild_command_kwargs(args: Any) -> dict[str, Any]:
    if getattr(args, "clear_generated_rebuild_command", False):
        return {"generated_rebuild_command": None}
    text = getattr(args, "generated_rebuild_command", None)
    return {} if text is None else {"generated_rebuild_command": _parse_rebuild_command(text)}


def rebuild_command_label(r: dict[str, Any]) -> str:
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


def retry_limit_kwargs(args: Any) -> dict[str, Any]:
    """A supplied ``--max-retries`` value; ASCII decimal text becomes ``int``, the rest stays raw."""
    value = getattr(args, "max_retries", None)
    return {} if value is None else {"max_retries": cli_int(value)}


_INTEGRATION_CLEARS: dict[str, tuple[str, ...]] = {
    "clear_integration": ("integration_remote", "integration_repo"),
    "clear_integration_publish_policy": ("integration_publish_policy",),
    "clear_integration_merge_policy": ("integration_merge_policy",),
}


def _add_integration_arguments(p: Any) -> None:
    # Raw strings: the domain validates them, so a bad value exits 1 without echoing it.
    p.add_argument("--integration-remote", default=None, metavar="NAME",
                   help="Owner-only: existing Git remote of the fork that collects verified Units (never origin).")
    p.add_argument("--integration-repo", default=None, metavar="PATH",
                   help="Owner-only: the fork's owner/repo or group/.../repo path on the same forge host.")
    p.add_argument("--integration-publish-policy", default=None, metavar="{auto,ask}",
                   help="Owner-only: publish policy for the fork (default: ask, whatever --publish-policy is).")
    p.add_argument("--integration-merge-policy", default=None, metavar="{auto,ask}",
                   help="Owner-only: merge policy for the fork (default: ask, whatever --merge-policy is).")
    p.add_argument("--clear-integration", action="store_true", help="Owner-only: remove the fork remote and repo.")
    p.add_argument("--clear-integration-publish-policy", action="store_true",
                   help="Owner-only: reset the fork publish policy to ask.")
    p.add_argument("--clear-integration-merge-policy", action="store_true",
                   help="Owner-only: reset the fork merge policy to ask.")


def integration_kwargs(args: Any) -> dict[str, Any]:
    """The passed fork settings, a clear flag as ``None``; setting and clearing the same setting is refused."""
    from ..repos import INTEGRATION_FIELDS

    given = {f: getattr(args, f) for f in INTEGRATION_FIELDS if getattr(args, f, None) is not None}
    cleared = [f for flag, fields in _INTEGRATION_CLEARS.items() if getattr(args, flag, False) for f in fields]
    both = [f"--{f.replace('_', '-')}" for f in cleared if f in given]
    if both:
        raise ValueError(f"{', '.join(both)} cannot be combined with the flag that clears it")
    return {**given, **dict.fromkeys(cleared)}


def integration_line(r: dict[str, Any]) -> str:
    from ..repos.integration_fork import integration_view

    view = integration_view(r)
    fork = f"{view['integration_repo']} (remote {view['integration_remote']})" if view["integration_repo"] else "none"
    return (f"  Integration fork: {fork} | Publish: {view['integration_publish_policy'] or 'invalid'}"
            f" | Merge: {view['integration_merge_policy'] or 'invalid'}")


def build_add_parser(p: Any) -> Any:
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
    p.add_argument("--gate-verify-on-ci", choices=["auto", "always", "never"], default=None, help=GATE_CI_HELP)
    p.add_argument("--generated-rebuild-command", default=None, metavar="CMD", help=_REBUILD_HELP + ".")
    _add_opt_in_arguments(p)
    _add_integration_arguments(p)
    return p


def _add_opt_in_arguments(p: Any) -> None:
    p.add_argument("--o11y-check", choices=list(OPT_IN_STATES), default=None, help=_O11Y_HELP)
    p.add_argument("--flag-audit", choices=list(OPT_IN_STATES), default=None, help=_FLAG_AUDIT_HELP)


def opt_ins_line(r: dict[str, Any]) -> str:
    opt_ins = effective_opt_ins(r)
    return f"  O11y check: {opt_ins['o11y_check']} | Flag audit: {opt_ins['flag_audit']}"


def max_retries_label(r: dict[str, Any]) -> str:
    """The repo's resolved Retry limit (`resolve_repo_max_retries`); ``invalid`` when it fails closed."""
    limit = resolve_repo_max_retries(r)
    return str(limit) if limit is not None else "invalid"


def build_update_parser(p: Any) -> Any:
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
        help=GATE_CI_HELP + " 'inherit' clears the override.",
    )
    rebuild = p.add_mutually_exclusive_group()
    rebuild.add_argument("--generated-rebuild-command", default=None, metavar="CMD", help=_REBUILD_HELP + ".")
    rebuild.add_argument(
        "--clear-generated-rebuild-command", action="store_true", help="Remove the generated rebuild command.",
    )
    _add_opt_in_arguments(p)
    _add_integration_arguments(p)
    return p


UPDATE_FIELDS = (
    "merge_policy", "merge_method", "publish_policy", "default_branch",
    "design_provider", "design_approval", "default_rigor", "overlap_rebase_policy", "gate_verify_on_ci",
    *REPO_OPT_IN_FIELDS,
)


def build_remove_parser(p: Any) -> Any:
    p.add_argument("repo", help="Repository slug or 'owner/repo'.")
    return p


def handle_remove(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..repos import remove_repo

    res = remove_repo(args.repo)
    if as_json:
        emit_json(res)
    else:
        print(f"Removed {res['removed']}" if res.get("ok") else res.get("error"))
    exit_unless(res.get("ok"))


def _repo_tags(r: dict[str, Any]) -> list[str]:
    tags = [
        f"branch={r.get('default_branch', 'main')}",
        f"merge={r.get('merge_policy', 'ask')}",
        f"merge_method={r.get('effective_merge_method') or 'invalid'}",
        f"publish={publish_policy_label(r)}",
        f"max_retries={max_retries_label(r)}",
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
        tags.append("generated_rebuild=" + ("invalid" if rebuild_command_label(r) in ("none", "invalid") else "on"))
    return tags


def _print_repo_list(repos: dict[str, Any]) -> None:
    if not repos:
        print("No repositories registered. Run: hermes factonio add owner/repo")
        return
    for slug, r in sorted(repos.items()):
        print(f"- {slug}: {r.get('repo')} ({r.get('path')}) [{' '.join(_repo_tags(r))}]")
    print("\nEdit settings with: hermes factonio update <repo> --merge-policy ... (see --help)")


def handle_list(args: Any, as_json: bool, plugin_dir: Path) -> None:
    repos = list_repos()
    ci_gates, ci_errors = effective_ci_pre_gates(repos)
    methods, method_errors = effective_merge_methods(repos)
    repos = {
        slug: {**r, "effective_gate_verify_on_ci": ci_gates[slug], "effective_merge_method": methods[slug]}
        if isinstance(r, dict) else r
        for slug, r in repos.items()
    }
    policy_errors = publish_policy_errors(repos) + ci_errors + method_errors
    if as_json:
        payload: dict[str, Any] = {"repos": repos}
        if policy_errors:
            payload.update(ok=False, errors=policy_errors)
        emit_json(payload)
    else:
        _print_repo_list(repos)
        for err in policy_errors:
            print(f"Error: {err}", file=sys.stderr)
    exit_unless(not policy_errors)


def build_models_parser(p: Any) -> Any:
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
        emit_error_and_exit(exc, as_json)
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


def handle_models(args: Any, as_json: bool, plugin_dir: Path) -> None:
    models, labels = _selected_phase_models(args, as_json)
    warn = check_cross_model_warning(repo_slug=args.repo)
    panel = resolve_verify_panel(repo_slug=args.repo)
    rigor = _rigor_or_none(args.repo)
    if as_json:
        payload = {"models": models, "warning": warn, "verify_panel": panel, "default_rigor": rigor}
        if args.phase is not None:
            payload["phase"] = next(iter(labels.values()))
        emit_json(payload)
        return
    for phase, info in models.items():
        print(_phase_model_line(phase, labels[phase], info))
    _print_verify_panel(panel, rigor)
    for text in _models_warnings(models, panel, rigor, warn):
        print(f"\nWarning: {text}")
    print("\nConfigure per-phase models in `hermes model` -> Auxiliary Models (factonio_*).")


def build_panel_parser(p: Any) -> Any:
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


def handle_panel(args: Any, as_json: bool, plugin_dir: Path) -> None:
    from ..orchestrator import evaluate_verification_panel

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
        emit_json(res)
    elif not res.get("ok"):
        print(f"Error: {res.get('error')}", file=sys.stderr)
    else:
        _print_panel(res)
    exit_unless(res.get("ok"))
