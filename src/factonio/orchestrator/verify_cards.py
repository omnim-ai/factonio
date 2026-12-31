"""Verify target validation and Code Check / Behavior Check card body rendering."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import holdout_dir_path, infer_model_vendor
from ..verification.formal import evaluate_verification_fast_path
from ..foundation.git_cli import run_git, run_git_ro
from ..harness import HOOK_KINDS, REQUIRED_SECTIONS, resolve_holdout_scope, scenario_inventory
from ..repos.forge import repo_forge, repo_identity
from ..repos.git_ops import is_local_only_repo
from ..foundation.validators import (
    is_full_sha,
    require_clean_str,
    stamp_token,
    validate_branch_field,
    validate_full_sha,
    validate_git_ref_name,
    validate_pr_number,
)
from .common import facade, shell_block
from .run_documents import AssignedContract, capture_contract, input_sha256, read_run_document
from .contracts import contract_hooks_line, contract_journey_lines, contract_runtime_lines, safe_inline_token


def format_harness_section(repo_path: str | Path, *, checkout: str = "the PR head", fallback: str = "the PR",
                           proven: bool = False, zero_scope: bool = False) -> str:
    """Black-Box-only card section pointing at the repo's `.factonio/` harness ("" when absent). ``proven``: a
    passing Mechanical Verification receipt already ran Doctor, every hook and read-only probes on this head, so they are not re-run.
    ``zero_scope`` (`zero_scope`): there are no Exploratory Checks to drive."""
    try:
        info = facade().discover_harness(repo_path)
    except Exception:
        return ""
    if not info.get("present"):
        return ""
    verify_md = safe_inline_token(info.get("verify_md"))
    if not verify_md:
        return ""
    stages = " -> ".join(REQUIRED_SECTIONS)
    lines = ["## Repo Verification Harness", f"- Playbook: `{verify_md}` (`.factonio/verify.md`)"]
    manifest = safe_inline_token(info.get("harness_json"))
    if manifest:
        lines.append(f"- Manifest: `{manifest}` (`.factonio/harness.json`)")
    hooks_line = contract_hooks_line(info.get("hooks") or [], forbid_holdout=False)
    if hooks_line:
        lines.append(hooks_line)
    lines += contract_journey_lines(info.get("hooks") or [], forbid_holdout=False)
    lines += contract_runtime_lines(info.get("manifest"), strict_barrier=False)
    run_hooks = (
        f"Mechanical Verification already ran Doctor, every declared hook ({', '.join(HOOK_KINDS)}) and read-only probes on this exact head (see "
        f"the Mechanical Verification receipt): do not re-run them; use the playbook only to launch, drive and clean up "
        f"{'the acceptance criteria' if zero_scope else 'Exploratory Checks'}. "
        if proven else
        f"Run every declared hook ({', '.join(HOOK_KINDS)}) or `hermes factonio harness check <repo> --run-doctor "
        f"--run-hooks --json` from the checkout: a failing required hook is a `reject`, a failing optional hook is a "
        f"`disclosed_limits` entry. "
    )
    lines += [
        "",
        f"Read `.factonio/verify.md` (and `.factonio/harness.json` when present) from your fresh checkout of {checkout} "
        f"(fall back to the paths above if {fallback} does not carry them). Execute its stages in order: {stages}. "
        f"{run_hooks}The harness is a black-box playbook, not implementation source: it does not lift "
        f"the ban on `git diff` or reading source files.",
    ]
    return "\n".join(lines) + "\n"


def diff_card_body(
    *,
    full_repo: str,
    repo_path: str,
    pr_ref: str,
    pr_number: Optional[int],
    sha_line: str,
    workstream: str,
    spec_path: Path,
    design_dir: Optional[Path],
    panel_line: str = "",
    local: Optional[dict[str, str]] = None,
    unit_line: str = "",
    local_only: bool = False,
    diff_command: Optional[str] = None,
    stats_command: Optional[str] = None,
    prior_line: str = "",
) -> str:
    # Code Check: sees spec + approved design (if any) + PR diff; NEVER given holdout_dir.
    design_line = f"- Approved Design directory: `{design_dir}`\n" if design_dir else ""
    design_note = f" and `{design_dir}`" if design_dir else ""
    stats_line = (f"- Added and deleted lines per file, if you need them: `{stats_command}` (complete only when `files` has "
                  f"`changedFiles` rows; it never replaces the diff audit)\n") if stats_command else ""
    if local is not None:
        branch, base, sha = local["branch"], local["base_branch"], local["head_sha"]
        cmds = local_verify_commands(repo_path, local)
        lead = "This is a local-only repository (no remote): audit" if local_only else "Audit"
        diff_step = f"2. {lead} the diff {local_diff_against(repo_path, local)}"
        return (
            f"## Factonio Code Check Card (local branch target)\n"
            f"- Repository: `{full_repo}` (`{repo_path}`)\n"
            f"{local_target_lines(local)}"
            f"{sha_line}"
            f"- Workstream: `{workstream}`\n"
            f"{unit_line}"
            f"{prior_line}"
            f"{panel_line}"
            f"- Specification: `{spec_path}`\n"
            f"{design_line}\n"
            f"## Local Target (unpublished; no pull request)\n"
            f"1. Confirm this command prints exactly `{sha}` (expected_head_sha). Any other value is a `reject` "
            f"with finding `head_drift`; never verify a moving tip.{EXACT_COMMIT_NOTE if local.get('exact_commit') else ''}\n"
            f"{shell_block(cmds['rev_parse'])}"
            f"{diff_step}"
            f"3. There is no pull / merge request: skip the forge diff, `factonio_change_gate` and remote CI. Do not push, create branches "
            f"or edit the checkout; run probes in a scratch clone.\n\n"
            f"## Information Barrier\n"
            f"Audit the local diff against `{spec_path}`{design_note}. "
            f"Do not inspect any `holdout/` directory. Return structured metadata with `verdict: pass|reject`, "
            f"`repo: {full_repo}`, `branch: {branch}`, `base_branch: {base}`, `head_sha: {sha}`, and `findings: [...]`.\n"
        )
    return (
        f"## Factonio Code Check Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Pull Request: `{pr_ref}`\n"
        f"{sha_line}"
        f"- Workstream: `{workstream}`\n"
        f"{unit_line}"
        f"{prior_line}"
        f"{panel_line}"
        f"- Specification: `{spec_path}`\n"
        f"{design_line}"
        f"{stats_line}\n"
        f"## Information Barrier\n"
        f"Audit the Change diff (`{diff_command or f'git -C {shlex.quote(repo_path)} diff'}`) against `{spec_path}`"
        f"{design_note}. "
        f"Do not inspect any `holdout/` directory. Return structured metadata with `verdict: pass|reject` (its "
        f"reason in `summary`), `pr_number: {pr_number}`, `repo: {full_repo}`, the exact reviewed `head_sha`, and "
        f"`findings: [...]`.\n"
    )


def diff_forge_kwargs(repo: Mapping[str, Any], change_id: Optional[int] = None) -> dict[str, Any]:
    """Code Check card kwargs for the repository's forge: local-only diffs and the forge's own diff command for
    ``change_id`` (`ForgeAdapter.card_snippets`: ``gh pr diff`` / ``glab mr diff``, host-pinned), plus ``stats_command``
    where the forge has one."""
    if change_id is None or is_local_only_repo(repo):
        return {"local_only": is_local_only_repo(repo), "diff_command": None}
    snippets = repo_forge(repo).card_snippets(repo_identity(repo), change_id=change_id)
    stats = {"stats_command": snippets.view_file_stats} if snippets.view_file_stats else {}
    return {"local_only": False, "diff_command": snippets.view_diff or None, **stats}


def bb_acceptance_line(contract: Optional[AssignedContract]) -> str:
    """The Behavior Check's one contract link and the digest its bytes must have, never a working document."""
    if contract is None:
        return "- Acceptance Contract: none assigned; it is unavailable, so the Verdict is `inconclusive`\n"
    note = ("public Goals, Acceptance Criteria, Non-goals & Verification commands only" if contract.whole_document
            else "read ONLY the Goals & Acceptance Criteria sections")
    return (f"- Acceptance Contract: `{contract.path}` ({note})\n"
            f"- Acceptance Contract SHA-256: `{contract.sha256}` (this round's fixed version: judge only by bytes with this "
            "digest; when the file is missing, unreadable or differs, the contract is unavailable and the Verdict "
            "`inconclusive`; no other document replaces it)\n")


def has_acceptance_file(workstream: str) -> Optional[bytes]:
    """The bytes of the run's `acceptance.md` when it is a document (`run_documents.read_run_document`), else ``None``:
    a new Behavior Check then gets the Goals of `spec.md`."""
    return read_run_document(facade().acceptance_file_path(workstream))


def assign_contract(ctx: dict[str, Any]) -> None:
    """Capture the one Acceptance Contract of the new round's Behavior Check as ``ctx["contract"]``, before any Card. The
    same read feeds its version, link, digest and receipt and, when it is of the Specification, the round's pinned digest
    of that. ``ValueError`` when none is certain and stored: never another source instead."""
    try:
        # Only a recorded direct start has no Define contract. Its review keeps the original source selection.
        document = ctx["acceptance"] if ctx["acceptance"] is not None else has_acceptance_file(ctx["workstream"])
        contract, spec = capture_contract(ctx["workstream"], document, ctx["common"]["spec_path"])
    except (OSError, ValueError, ImportError) as exc:
        reason = exc.strerror or exc if isinstance(exc, OSError) else exc
        raise ValueError(f"Verify refused before creating any Card: the Acceptance Contract of the Behavior Check could not "
                         f"be taken from `acceptance.md` or the Specification `{ctx['common']['spec_path']}` and stored: "
                         f"{reason}. Repair that, then run Verify again.") from exc
    ctx["contract"] = contract
    if spec is not None:
        ctx["review_inputs"] = {**ctx["review_inputs"], "specification": input_sha256(spec)}


FIXTURE_ENTRYPOINT = "tools/verify_fixture.py"
_FIXTURE_USE = ("for populated stores or the authenticated Dashboard API (local and Panel lanes alike), launch "
                "`python3 -B tools/verify_fixture.py` from your checkout; its `--help` documents the session. It keeps "
                "worker authority.\n")


def _git_has(root: Path, obj: str) -> bool:
    return run_git_ro(["cat-file", "-e", obj], cwd=root, capture_errors=True).returncode == 0


def factonio_fixture_line(repo_path: str | Path, head_sha: Optional[str]) -> str:
    """Behavior brief pointer to the disposable Dashboard fixture, only when the Repository is Factonio itself. It is
    decided at the exact target ``head_sha`` in the registered checkout; when that commit is not available there, the
    pointer is conditional on the worker's checkout containing the entrypoint."""
    root = Path(repo_path)
    if not (root / "src" / "factonio" / "__init__.py").is_file():
        return ""
    if is_full_sha(head_sha) and _git_has(root, f"{head_sha}^{{commit}}"):
        return f"- Factonio Dashboard fixture: {_FIXTURE_USE}" if _git_has(root, f"{head_sha}:{FIXTURE_ENTRYPOINT}") else ""
    return f"- Factonio Dashboard fixture (only if your checkout contains `{FIXTURE_ENTRYPOINT}`): {_FIXTURE_USE}"


def blackbox_card_body(
    *,
    full_repo: str,
    repo_path: str,
    pr_ref: str,
    pr_number: Optional[int],
    sha_line: str,
    workstream: str,
    spec_path: Path,
    design_dir: Optional[Path],
    holdout_dir: Path,
    hint_section: str,
    panel_line: str = "",
    local: Optional[dict[str, str]] = None,
    contract: Optional[AssignedContract] = None,
    unit_line: str = "",
    prior_line: str = "",
    head_sha: Optional[str] = None,
    zero_scope: bool = False,
) -> str:
    # Behavior Check: sees acceptance criteria + approved design previews (if any) + holdout + built app;
    # FORBIDDEN from reading git diff or source files. `spec_path` is never linked: only the assigned ``contract`` is.
    acceptance_line = bb_acceptance_line(contract)
    design_line = f"- Approved Design directory: `{design_dir}`\n" if design_dir else ""
    design_note = f", comparing rendered UI fidelity against `{design_dir}`" if design_dir else ""
    fixture_line = factonio_fixture_line(repo_path, local["head_sha"] if local is not None else head_sha)
    scenarios = (f" (`{holdout_dir}` holds zero hidden scenarios for this scope, so Exploratory Checks are skipped: "
                 f"record that limit in `disclosed_limits`)" if zero_scope else f" plus every scenario under `{holdout_dir}`")
    if local is not None:
        branch, base, sha = local["branch"], local["base_branch"], local["head_sha"]
        cmds = local_verify_commands(repo_path, local)
        return (
            f"## Factonio Behavior Check Card (local branch target)\n"
            f"- Repository: `{full_repo}` (`{repo_path}`)\n"
            f"{local_target_lines(local)}"
            f"{sha_line}"
            f"- Workstream: `{workstream}`\n"
            f"{unit_line}"
            f"{prior_line}"
            f"{panel_line}"
            f"{acceptance_line}"
            f"{design_line}"
            f"- Hidden Holdout directory: `{holdout_dir}`\n"
            f"{fixture_line}"
            f"{hint_section}\n"
            f"## Local Target (unpublished; no pull request)\n"
            f"Build an isolated scratch checkout of the exact commit from the local repository (no network, no PR):\n"
            f"{shell_block(cmds['checkout'])}"
            f"Confirm `git rev-parse HEAD` prints exactly `{sha}` before running anything; a mismatch is `inconclusive`. "
            f"Never modify `{repo_path}` or its worktrees, and never push.\n\n"
            f"## Information Barrier\n"
            f"Verify observable behavior only by building/running that checkout and executing the acceptance criteria"
            f"{scenarios}{design_note}. "
            f"NEVER run `git diff`, NEVER inspect diffs, and NEVER read implementation source code. "
            f"Return structured metadata with `verdict: pass|reject|inconclusive`, `repo: {full_repo}`, "
            f"`branch: {branch}`, `base_branch: {base}`, `head_sha: {sha}`, `scenarios_run`, and `findings: [...]`.\n"
        )
    return (
        f"## Factonio Behavior Check Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Pull Request: `{pr_ref}`\n"
        f"{sha_line}"
        f"- Workstream: `{workstream}`\n"
        f"{unit_line}"
        f"{prior_line}"
        f"{panel_line}"
        f"{acceptance_line}"
        f"{design_line}"
        f"- Hidden Holdout directory: `{holdout_dir}`\n"
        f"{fixture_line}"
        f"{hint_section}\n"
        f"## Information Barrier\n"
        f"Verify observable behavior only by building/running the PR branch in a fresh checkout or test harness "
        f"and executing the acceptance criteria{scenarios}{design_note}. "
        f"NEVER run `git diff`, NEVER inspect PR diffs, and NEVER read implementation source code. "
        f"Return structured metadata with `verdict: pass|reject|inconclusive` (its reason in `summary`), "
        f"`pr_number: {pr_number}`, `repo: {full_repo}`, the exact verified `head_sha`, `scenarios_run`, and "
        f"`findings: [...]`.\n"
    )


EXACT_COMMIT_NOTE = (" This round verifies the recorded commit itself (the owner's resume): the branch may have moved "
                     "or been deleted since, so never read the branch tip.")


def local_verify_commands(repo_path: str, local: dict[str, str]) -> dict[str, str]:
    """Runnable shell commands for a local-branch target; every dynamic argument is ``shlex.quote``-d.

    Git ref validation guarantees a well-formed ref, not a shell-safe word: names such as
    ``feat/x;id`` or ``feat/$(id)`` are valid refs, so quoting is required independently.
    """
    q = shlex.quote
    repo, branch, sha = q(str(repo_path)), local["branch"], local["head_sha"]
    return {
        # The owner's resume verifies the recorded commit itself: its branch may have moved or been deleted since.
        "rev_parse": (f"git -C {repo} rev-parse --verify {q(f'{sha}^{{commit}}')}" if local.get("exact_commit")
                      else f"git -C {repo} rev-parse {q(f'refs/heads/{branch}')}"),
        "checkout": f"git clone --no-hardlinks {repo} app && cd app && git checkout --detach {q(sha)}",
    }


def local_diff_against(repo_path: str, local: Mapping[str, str]) -> str:
    """The base a local target's reviewers diff against and their command, on the commit `review_key` holds
    (`verify_identity.pin_review_base`)."""
    diff = f"git -C {shlex.quote(str(repo_path))} diff {local['review_base']}...{local['head_sha']}"
    return (f"against `{local['review_base_ref']}`, pinned to its commit when this round was created "
            f"(do not `git fetch` or use a newer base):\n{shell_block(diff)}")


def local_target_lines(local: dict[str, str]) -> str:
    # The `Local branch target:` stamp is parsed by verification.local_target_from_body; keep the format stable.
    return (
        f"- Local branch target: `{local['branch']}` (base=`{local['base_branch']}`, head=`{local['head_sha']}`)\n"
        f"- Change: none (unpublished local branch; publish later with `factonio_publish_change`)\n"
    )


def validate_local_branch(value: Any, field: str, cwd: Path) -> str:
    """Strict plain-branch validation for a local verification target (mirrors `repos.publish_pr`)."""
    require_clean_str(value, field)
    name = validate_branch_field(value, field)
    if "`" in name:
        raise ValueError(f"{field} must not contain backticks; got {value!r}")
    validate_git_ref_name(cwd, name, field, run_git=run_git)
    return name


def ref_check_cwd(repo: Mapping[str, Any]) -> Path:
    """Where `validate_local_branch` runs ``git check-ref-format`` for ``repo``: its ``~``-expanded checkout, or the
    temp dir when that is unset or missing (ref-format checks need no repository; a missing ``cwd`` would crash)."""
    import tempfile

    raw_path = str(repo.get("path") or "")
    repo_dir = Path(raw_path).expanduser()
    return repo_dir if raw_path and repo_dir.is_dir() else Path(tempfile.gettempdir())


def resolve_verify_target(
    repo: dict[str, Any],
    pr_number: Any,
    branch: Any,
    base_branch: Any,
    head_sha: Any,
) -> tuple[Optional[int], Optional[dict[str, str]]]:
    """Validate the PR-XOR-local-branch verification target; raises ``ValueError`` (fail closed)."""
    if pr_number is not None and branch is not None:
        raise ValueError("Pass either pr_number (PR target) or branch + head_sha (local target), not both.")
    if pr_number is None and branch is None:
        raise ValueError("Pass pr_number (PR target) or branch + head_sha (unpublished local branch target).")
    if pr_number is not None:
        if is_local_only_repo(repo):
            raise ValueError(
                f"{repo.get('repo')} is a local-only repository with no pull requests; pass branch + head_sha "
                "(an unpublished local branch target) instead of pr_number."
            )
        if base_branch is not None:
            raise ValueError("base_branch applies only to a local branch target; the PR defines its own base.")
        return validate_pr_number(pr_number), None

    cwd = ref_check_cwd(repo)
    clean_branch = validate_local_branch(branch, "branch", cwd)
    sha = validate_full_sha(head_sha, "head_sha")
    if base_branch is not None:
        target_base = validate_local_branch(base_branch, "base_branch", cwd)
    else:
        target_base = validate_local_branch(str(repo.get("default_branch") or "main"), "default_branch", cwd)
    if clean_branch == target_base:
        raise ValueError(f"branch {clean_branch!r} must differ from the target base branch {target_base!r}.")
    return None, {"branch": clean_branch, "base_branch": target_base, "head_sha": sha}


PANEL_LANE_NOTE = (
    "\n## Verification Panel Lane\n"
    "You are one independent lane of a high-rigor multi-vendor panel. Do not read, wait for, or coordinate with "
    "other panel lanes; give your own verdict. The orchestrator aggregates lanes fail-closed with "
    "`factonio_evaluate_panel`: any reject or inconclusive lane blocks the merge.\n"
)


def panel_card_line(panel_id: str, entry: Mapping[str, Any]) -> str:
    vendor = stamp_token(entry.get("vendor"), "unknown")
    model = stamp_token(entry.get("label") or entry.get("model"), "unknown")
    return f"- Verification panel: `{panel_id}` (rigor=`high`, vendor=`{vendor}`, model=`{model}`)\n"


def behavior_entry(resolved: Mapping[str, Any]) -> dict[str, Any]:
    """The Behavior Check's model as a panel stamps it: its actual vendor family and label (``None``: not named)."""
    provider, model = resolved.get("provider") or None, resolved.get("model") or None
    return {"provider": provider, "model": model, "vendor": infer_model_vendor(provider, model),
            "label": f"{provider}/{model}" if provider and model else model}


FAST_PATH_KEYS: frozenset[str] = frozenset({
    "enabled", "changed_files", "pure_core_globs", "required_hooks", "hook_results", "mechanical_checks_result",
    "holdout_scenarios", "has_ui", "formal_specs_in_sync",
})


def verification_mode(fast_path: Optional[Mapping[str, Any]], rigor: str) -> Optional[dict[str, Any]]:
    """`evaluate_verification_fast_path` over the caller's evidence (``None`` keeps full verification)."""
    if fast_path is None:
        return None
    if not isinstance(fast_path, Mapping):
        raise ValueError("fast_path must be an object of fast-path evidence")
    unknown = sorted(str(k) for k in fast_path if k not in FAST_PATH_KEYS and k != "rigor")
    if unknown:
        raise ValueError(f"fast_path has unknown key(s) {unknown!r}; allowed: {', '.join(sorted(FAST_PATH_KEYS))}")
    evidence = {k: v for k, v in fast_path.items() if k != "rigor"}
    return evaluate_verification_fast_path(**evidence, rigor=rigor)


def bullets(items: list[str]) -> str:
    return "".join(f"- {item}\n" for item in items)


ZERO_SCOPE_NOTICE = ("This scope has zero hidden scenarios, so Exploratory Checks are skipped: record that limit in "
                     "`disclosed_limits`.")
ZERO_SCOPE_EXPLORATORY = "skipped (zero hidden scenarios in this scope; record that limit in `disclosed_limits`)"


def zero_scope(inventory: Any, mode: Optional[Mapping[str, Any]] = None) -> bool:
    """The Behavior briefing decision: ``True`` only for a proven empty classified scenario inventory (``[]``) that no
    fast-path evidence contradicts (``mode`` without `blackbox_escalation_reasons`). An unknown inventory (``None``: a
    listing error or an unresolvable scope), any scenario or contrary evidence is never zero."""
    return isinstance(inventory, list) and not inventory and not (mode or {}).get("blackbox_escalation_reasons")


def mode_sections(mode: Optional[dict[str, Any]], *, zero: bool = False) -> tuple[str, str]:
    """``(diff_suffix, blackbox_suffix)`` card sections. The Diff section carries only the diff mode and the
    Diff escalation reasons: never holdout data or `blackbox_escalation_reasons`. A ``zero`` scope (`zero_scope`)
    always gets a Behavior section whose Exploratory Checks are skipped, even without a ``mode``."""
    if mode is None:
        return "", (_behavior_execution(ZERO_SCOPE_EXPLORATORY, []) if zero else "")
    fast = mode["diff_mode"] == "fast_path"
    diff = ("\n## Verification Mode\n"
            f"- Diff mode: `{mode['diff_mode']}`"
            + (" (earned fast path: run the Gate-Integrity + Intent pass from `factonio:verify-code`)\n" if fast
               else " (run the full Code Check)\n")
            + bullets([f"Escalation: {r}" for r in mode["diff_escalation_reasons"]]))
    exploratory_checks = ZERO_SCOPE_EXPLORATORY if zero else (
        "required" if mode["exploratory_checks_required"] else "skipped (every prerequisite holds)")
    return diff, _behavior_execution(exploratory_checks,
                                     mode["diff_escalation_reasons"] + mode["blackbox_escalation_reasons"])


def _behavior_execution(exploratory_checks: str, reasons: list[str]) -> str:
    return ("\n## Behavior Check Execution\n"
            "- Mechanical Checks (Repository Harness Drive & deterministic hooks): required\n"
            f"- Exploratory Checks (prose / exploratory scenarios): {exploratory_checks}\n"
            + bullets([f"Escalation: {r}" for r in reasons]))


def receipt_behavior_rule(zero: bool, *, proven: bool) -> tuple[str, str]:
    """``(heading focus, rule)`` of the Behavior Check receipt stamp: with a harness-``proven`` baseline, Exploratory
    Checks only (or, for a ``zero`` scope, the acceptance criteria only); without, everything runs as usual."""
    if not proven:
        return "", ("- Nothing deterministic was proven locally; run Mechanical Checks as usual. " + ZERO_SCOPE_NOTICE + " "
                    if zero else "- Nothing deterministic was proven locally; run Mechanical Checks and Exploratory Checks as usual. ")
    if zero:
        return "Acceptance Criteria Only", "Check the acceptance criteria. " + ZERO_SCOPE_NOTICE + " "
    return "Exploratory Checks Only", (
        "Execute Exploratory Checks: run EVERY prose scenario, including scenarios that run tests or Repository commands "
        "with a varied environment (`PATH`, env vars), flags (`-run`, `-count`, `-shuffle`), injected faults or isolated "
        "inputs (a scenario is never `inconclusive` merely because it runs a test command), plus interactive, exploratory "
        "and UI scenarios. ")


def mode_result(mode: Optional[dict[str, Any]]) -> dict[str, Any]:
    return {} if mode is None else {"verification_mode": mode}


def verify_harness_hint(repo_path: str, local: Optional[dict[str, str]], run_hint: Optional[str],
                        proven: bool = False, zero_scope: bool = False) -> tuple[str, str]:
    """``(hint_section, harness_section)`` for Black-Box cards."""
    hint_section = f"\n## Run / Target Hint\n{run_hint.strip()}\n" if run_hint else ""
    if local:
        harness_section = facade()._format_harness_section(repo_path, checkout=f"`{local['head_sha']}`", fallback="that commit",
                                                           proven=proven, zero_scope=zero_scope)
    else:
        harness_section = facade()._format_harness_section(repo_path, proven=proven, zero_scope=zero_scope)
    if harness_section:
        hint_section += f"\n{harness_section}"
    return hint_section, harness_section


def scoped_holdout_dir(workstream: str, unit: Optional[str]) -> Path:
    """The Black-Box card's hidden scenario directory: ``holdout/<unit>`` when that unit directory exists, else
    ``holdout/`` (`harness.resolve_holdout_scope`; an absent or malformed root stays ``holdout/``)."""
    root = holdout_dir_path(workstream)
    if unit is None:
        return root
    try:
        subdir = resolve_holdout_scope(root, unit=unit)["subdir"]
    except ValueError:
        return root
    return root / subdir if subdir else root


def scope_is_zero(workstream: str, unit: Optional[str], mode: Optional[Mapping[str, Any]] = None) -> bool:
    """`zero_scope` over the Unit's hidden scenario inventory listed afresh for this round (a reused receipt never
    hides scenarios added since); a listing error is unknown, never zero."""
    try:
        inventory = scenario_inventory(holdout_dir_path(workstream), unit=unit)[0]
    except (OSError, ValueError):
        return False
    return zero_scope(inventory, mode)


def verify_task_ids(code_id: Optional[str], behavior_id: Optional[str]) -> dict[str, Optional[str]]:
    """Canonical Code Check / Behavior Check card ids."""
    return {"verify_code_task_id": code_id, "verify_behavior_task_id": behavior_id}


def verify_models(code_model: Any, behavior_model: Any) -> dict[str, Any]:
    """Canonical ``code_model`` / ``behavior_model``."""
    return {"code_model": code_model, "behavior_model": behavior_model}
