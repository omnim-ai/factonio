"""`harness init --prove`, red-before-green, probe sensitivity, formal model check and trace replay proofs, plus the
non-clobbering `harness formal-starter` / `harness o11y-starter` / `harness flag-starter` / `harness arch-starter` /
`harness structure-starter` writers."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shlex
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from .profiles import (
    ARCHITECTURE_BASELINE,
    ARCHITECTURE_CHECK,
    ARCHITECTURE_COMMAND,
    ARCHITECTURE_TEST,
    STACK_STARTERS,
    manifest_stack,
    python_source_paths,
    scaffold_hooks_for_profile,
    static_storage_advisories,
    toolkit_metadata,
    validate_starter_name as validate_starter_template_name,
)
from ..config.config import registered_repo_for_path
from ..foundation.ports import EnvRunnerError, EnvSession, FormalBackendConfig, FormalVerifyRequest
from ..foundation.registries import FORMAL_BACKEND_REGISTRY, token_stack_ids, validate_formal_config
from ..foundation.validators import effective_opt_ins
from .approval import (
    compute_harness_command_digest, enforce_harness_approval, require_harness_approved, resolve_approval_key,
)
from .detect import DOCTOR_TOOL_CHECKS, build_feature_map, detect_repo_profile
from .formal_starter import (
    DEFAULT_STARTER_BACKEND,
    DEFAULT_STARTER_NAME,
    STARTER_DIR,
    formal_starter_next_steps,
    formal_starter_run_command,
    formal_starter_template_names,
    render_formal_starter,
    validate_starter_name,
)
from .arch_starter import ARCH_STARTER_DIR, arch_starter_template_names, render_arch_starter
from .structure_starter import (
    DEFAULT_STRUCTURE_STACK,
    STRUCTURE_STARTER_DIR,
    render_structure_starter,
    structure_starter_template_names,
)
from .flags import (
    FLAG_STARTER_DIR,
    FLAG_STARTER_FILES,
    flag_starter_hook,
    flag_starter_next_steps,
    flag_starter_run_command,
    render_flag_starter,
)
from .o11y_starter import (
    STARTER_DIR as O11Y_STARTER_DIR,
    o11y_starter_next_steps,
    o11y_starter_run_command,
    o11y_starter_template_name,
    render_o11y_starter,
    suggested_o11y_hook,
)
from .gaps import opt_in_opportunities
from .storage import storage_commands, storage_repo_facts
from .loosening import committed_text
from .markdown import render_verify_md, update_verify_md_schema_line
from .mechanical_verify import (
    create_private_checkout,
    remove_private_checkout,
    setup_index_listing,
    setup_mutation_error,
    symbolic_full_name,
)
from .work_root import WORK_ROOT_WARNING
from .runtime import (
    CONTAINER_RUNNER,
    SESSION_FAILED_ERROR,
    active_runtime,
    atomic_write,
    discover_harness,
    execution_approval_kwargs,
    facade,
    git_common_dir,
    harness_paths,
    head_commit,
    is_git_repo_path,
    is_real_file_under,
    read_confined_file,
    list_repo_files,
    load_json,
    now_iso,
    open_runner_session,
    resolve_commit,
    resolve_runtime_config,
    resolve_repo,
    restore_tree,
    run_harness_hooks,
    run_setup_steps,
    runner_session_scope,
    snapshot_cache_env,
    private_clone_setup_error,
    private_clone_snapshot,
    runtime_runner,
    session_command,
    summarize_hook_results,
    snapshot_tree,
    walk_files,
)
from .schema import (
    DEFAULT_HOOK_TIMEOUT,
    DEFAULT_SETUP_TIMEOUT,
    ENV_EXIT_CODES,
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    HARNESS_SCHEMA_VERSION,
    V3_ONLY_MANIFEST_KEYS,
    V4_ONLY_MANIFEST_KEYS,
    VERIFY_MD_NAME,
    as_dict,
    fmt_cmd,
    is_str_list,
    migrate_manifest,
    normalize_setup_receipt,
    normalize_setup_steps,
    schema_deprecation_error,
    unnormalized_repo_glob,
    validate_command,
    validate_hooks,
    validate_manifest,
    validate_ref,
    validate_repo_file_path,
    setup_command_errors,
    stack_keeping_carried_packs,
    validate_sensitivity_probes,
    validate_timeout,
    schema_version_errors,
    version_key_errors,
)


def unproven() -> dict[str, Any]:
    return {"ran": False, "ok": None, "doctor": None, "hooks": None, "mutation_proofs": None,
            "sensitivity_proofs": None, "evidence_survived": None, "errors": []}


def prove_evidence_survives() -> dict[str, Any]:
    """Write an evidence artifact, delete the scratch workdir (simulated Cleanup), and re-read the artifact."""
    root = Path(tempfile.mkdtemp(prefix="factonio-harness-proof-"))
    survived, error = False, None
    try:
        work, evidence = root / "work", root / "evidence"
        work.mkdir()
        evidence.mkdir()
        payload = {"probe": "evidence-survival", "nonce": secrets.token_hex(8), "written_at": now_iso()}
        (work / "scratch.txt").write_text("scratch\n", encoding="utf-8")
        artifact = evidence / "proof-evidence.json"
        artifact.write_text(json.dumps(payload), encoding="utf-8")
        facade().shutil.rmtree(work)
        if work.exists():
            error = "Cleanup left the scratch workdir behind"
        elif not artifact.is_file():
            error = "Evidence artifact did not survive workdir cleanup"
        elif json.loads(artifact.read_text(encoding="utf-8")) != payload:
            error = "Evidence artifact was altered by workdir cleanup"
        else:
            survived = True
    except (OSError, ValueError, RecursionError) as exc:
        error = f"Evidence survival probe failed: {exc}"
    finally:
        facade().shutil.rmtree(root, ignore_errors=True)
    return {"ok": survived, "error": error, "temp_root_removed": not root.exists()}


def proof_extra_commands(manifest: dict[str, Any]) -> list[Any]:
    """The `formal_spec` ``mutation_proof`` and `sensitivity_probes` commands `run_harness_proof` runs."""
    proofs = [as_dict(h.get("mutation_proof")).get("command") for h in manifest["hooks"]
              if h.get("kind") == "formal_spec"]
    probes = [c for p in manifest.get("sensitivity_probes") or [] for c in (p["command"], p["negative_command"])]
    return [*proofs, *probes]


def run_harness_proof(repo_path: Path, manifest: dict[str, Any], *, approval_key: Optional[str] = None
                      ) -> dict[str, Any]:
    """Run Doctor, every required hook, every `formal_spec` mutation_proof and every `sensitivity_probes` entry in
    ONE session of ``manifest``'s runtime, then the host-side evidence-survival probe; ``ok`` only when all pass (receipts are recorded in ``manifest`` then). Raises
    `HarnessApprovalError` before running anything unless the owner approved ``manifest``'s command digest for
    ``approval_key`` (default: the checkout's key)."""
    errors: list[str] = []
    required = [h for h in manifest["hooks"] if not h.get("optional")]
    doctor_cmds = list(manifest["phases"].get("doctor") or [])
    approval = enforce_harness_approval(repo_path, approval_key=approval_key, manifest=manifest,
                                        doctor_commands=doctor_cmds, hooks=required,
                                        extra_commands=proof_extra_commands(manifest),
                                        **execution_approval_kwargs(manifest, []))
    probes = list(manifest.get("sensitivity_probes") or [])
    try:  # ONE session of ``manifest``'s runtime; a failed (e.g. tampering) startup runs nothing and proves nothing
        with runner_session_scope(repo_path, manifest, None) as session:
            doctor = facade()._run_doctor(repo_path, doctor_cmds, approval=approval, runner_session=session)
            hooks = run_harness_hooks(repo_path, hooks=required, approval=approval, runner_session=session,
                                      **snapshot_cache_env(manifest))
            mutation = run_mutation_proofs(repo_path, manifest["hooks"], runner_session=session)
            sensitivity = run_sensitivity_probes(repo_path, probes, runner_session=session)
    except EnvRunnerError as exc:
        failed = SESSION_FAILED_ERROR.format(exc)
        return {"ran": True, "ok": False, "doctor": {"ok": False, "ran": 0, "results": [], "error": failed},
                "hooks": {**summarize_hook_results([]), "ok": False, "error": failed}, "mutation_proofs": [],
                "sensitivity_proofs": [], "evidence_survived": False, "errors": [failed]}
    for r in doctor["results"]:
        if not r["ok"]:
            errors.append(f"Doctor command failed: `{fmt_cmd(r['command'])}` (exit {r['exit_code']})")
    for name in hooks["failed_required"]:
        errors.append(f"Required hook {name!r} failed")
    errors.extend(m["error"] for m in mutation if m["error"])
    errors.extend(e for s in sensitivity for e in s["errors"])
    evidence = prove_evidence_survives()
    if not evidence["ok"]:
        errors.append(evidence["error"] or "Evidence artifact did not survive workdir cleanup")
    if not errors:
        record_mutation_receipts(repo_path, manifest["hooks"], mutation)
        record_sensitivity_receipts(repo_path, probes, sensitivity)
    return {
        "ran": True,
        "ok": not errors,
        "doctor": doctor,
        "hooks": hooks,
        "mutation_proofs": mutation,
        "sensitivity_proofs": sensitivity,
        "evidence_survived": bool(evidence["ok"]),
        "errors": errors,
    }


def mutation_proof_error(name: str, res: dict[str, Any]) -> Optional[str]:
    """Why a `mutation_proof` run proves nothing: it passed (vacuous) or could not run (timeout, 126, 127)."""
    code = res["exit_code"]
    if res["timed_out"] or code is None or code in ENV_EXIT_CODES:
        why = "timed out" if res["timed_out"] else f"exit {code}"
        return f"formal_spec {name!r} mutation_proof could not run ({why})"
    if code == 0:
        return f"formal_spec {name!r} mutation_proof exited 0: the mutated model was not rejected (vacuous proof)"
    return None


def run_mutation_proofs(repo_path: Path, hooks: list[dict[str, Any]], *,
                        runner_session: Optional[EnvSession] = None) -> list[dict[str, Any]]:
    """Run every `formal_spec` hook's `mutation_proof.command` (in ``runner_session``, else on the host); each must
    exit with a real nonzero code."""
    out: list[dict[str, Any]] = []
    for hook in hooks:
        if hook.get("kind") != "formal_spec":
            continue
        command = as_dict(hook.get("mutation_proof")).get("command")
        res = session_command(runner_session, command, repo_path, int(hook.get("timeout") or DEFAULT_HOOK_TIMEOUT))
        error = mutation_proof_error(hook["name"], res)
        out.append({**res, "name": hook["name"], "ok": error is None, "error": error})
    return out


def record_mutation_receipts(repo_path: Path, hooks: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
    by_name = {r["name"]: r for r in results}
    head = head_commit(repo_path) if is_git_repo_path(repo_path) else None
    for hook in hooks:
        res = by_name.get(hook.get("name"))
        if res is None:
            continue
        receipt: dict[str, Any] = {"command": hook["mutation_proof"]["command"], "verified_at": now_iso(),
                                   "exit_code": res["exit_code"]}
        if head:
            receipt["verified_commit"] = head
        hook["mutation_proof"] = receipt


def require_real_harness_paths(hdir: Path, files: tuple[Path, ...], *, dry_run: bool,
                               verb: str = "initialize") -> None:
    """Refuse (unless ``dry_run``) a symlinked or non-directory `.factonio/` and symlinked or non-regular harness
    files: writes would go through the link to a target that the rollback snapshot never records."""
    if dry_run:
        return
    if os.path.lexists(hdir) and (hdir.is_symlink() or not hdir.is_dir()):
        raise ValueError(f"Refusing to {verb} harness: {HARNESS_DIR_NAME} must be a real directory, "
                         "not a symlink or non-directory.")
    for path in files:
        if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
            raise ValueError(f"Refusing to {verb} harness: {path.name} must be a regular file, "
                             "not a symlink or directory.")


def refused(base: dict[str, Any], existing: list[str]) -> dict[str, Any]:
    return {
        **base,
        "ok": False,
        "written": False,
        "refused": True,
        "existing": existing,
        "proof": unproven(),
        "error": f"Harness already exists ({', '.join(existing)}); pass force=True (--force) to overwrite.",
    }


def prior_hooks(repo_path: Path, harness_json: Path) -> list[dict[str, Any]]:
    """The committed harness's valid hooks (``[]`` when malformed), refusing a deprecated schema v1 harness."""
    prior = load_json(harness_json)
    # discover_harness also sees deprecated kinds in the effective verify.md hooks (md-only / hybrid harness).
    deprecated = schema_deprecation_error(prior) or discover_harness(repo_path)["schema_error"]
    if deprecated:
        # Silently dropping v1 hooks on regeneration would remove every gate they declare.
        raise ValueError(f"Refusing to regenerate over a deprecated harness: {deprecated}; pass explicit hooks")
    try:
        return validate_hooks(prior.get("hooks"))
    except ValueError:
        return []


ARCHITECTURE_TEMPLATE = Path(__file__).resolve().parent / "templates" / "python_architecture_invariants.py"
STARTER_TEMPLATE_DIR = ARCHITECTURE_TEMPLATE.parent
MAX_STARTER_TEMPLATE_BYTES = 64 * 1024


def read_starter_template(name: str) -> str:
    """The UTF-8 text of the shipped starter template ``name``: a regular, non-symlink file of at most
    `MAX_STARTER_TEMPLATE_BYTES` under `STARTER_TEMPLATE_DIR`; ``ValueError`` otherwise."""
    path = STARTER_TEMPLATE_DIR / validate_starter_template_name(name)
    error = f"starter template {name} must be a regular, non-symlink file of at most {MAX_STARTER_TEMPLATE_BYTES} bytes"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise ValueError(error) from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(error)
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_STARTER_TEMPLATE_BYTES + 1)
    if len(data) > MAX_STARTER_TEMPLATE_BYTES:
        raise ValueError(error)
    return data.decode("utf-8")


def starter_texts_for(stacks: list[str]) -> dict[str, str]:
    """Every `STACK_STARTERS` template of the matched ``stacks``, by name (`read_starter_template`)."""
    names = dict.fromkeys(name for stack in stacks for name in STACK_STARTERS.get(stack, ()))
    return {name: read_starter_template(name) for name in names}


def scaffold_hooks(repo_path: Path, profile: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Ratcheted hooks + planned `.factonio/` files for a fresh repository (`harness_profiles`). No repo command
    runs here: external native hooks are scaffolded ``optional`` for the repo owner to promote."""
    files = list_repo_files(repo_path)[0]
    sources: dict[str, str] = {}
    template: Optional[str] = None
    if "python" in profile["stack_profiles"] and ARCHITECTURE_TEST not in files:
        # The template's own filesystem walk defines the scanned sources, so the baseline uses the same walk.
        walked = python_source_paths(walk_files(repo_path)[0])
        sources = {rel: (repo_path / rel).read_text(encoding="utf-8", errors="replace") for rel in walked}
        template = facade()._ARCHITECTURE_TEMPLATE.read_text(encoding="utf-8")
    hooks, planned = scaffold_hooks_for_profile(profile, files=files, python_sources=sources, template_text=template,
                                                starter_texts=starter_texts_for(profile["stack_profiles"]))
    return validate_hooks(hooks), planned


TOOLCHAIN_PROBE_TIMEOUT = 20


def toolchain_prober(repo_path: Path) -> tuple[Callable[[list[str]], bool], list[str]]:
    """``(runs, failed)``: ``runs(argv)`` runs a read-only toolchain version check (``cargo --version``) once per
    argv and reports exit 0; ``failed`` collects every check that did not."""
    verdicts: dict[tuple[str, ...], bool] = {}
    failed: list[str] = []

    def runs(argv: list[str]) -> bool:
        key = tuple(argv)
        if key not in verdicts:
            verdicts[key] = bool(facade()._run_command(argv, repo_path, TOOLCHAIN_PROBE_TIMEOUT)["ok"])
            if not verdicts[key]:
                failed.append(" ".join(argv))
        return verdicts[key]

    return runs, failed


def runnable_doctor(phases: dict[str, Any], runs: Callable[[list[str]], bool]) -> dict[str, Any]:
    """A fresh scaffold's phases without stack toolchain checks (`DOCTOR_TOOL_CHECKS`) that cannot run here (a
    rustup ``cargo`` shim with no default toolchain), so ``init --prove`` never fails on a missing external tool."""
    tool_checks = set(DOCTOR_TOOL_CHECKS.values())
    doctor = [c for c in phases["doctor"] if c not in tool_checks or runs(shlex.split(c))]
    return {**phases, "doctor": doctor}


def bootstrap_hooks(repo_path: Path, hooks: Optional[list[dict[str, Any]]], existing: list[str],
                     harness_json: Path, profile: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, dict[str, str]]:
    """``(hooks, preserved_hooks, planned files)``: explicit hooks win, then the prior harness's hooks, and only a
    fresh repository (no hooks either way) is scaffolded."""
    if hooks is not None:
        return validate_hooks(hooks), False, {}
    prior = prior_hooks(repo_path, harness_json) if existing else []
    if prior:
        return prior, True, {}
    scaffolded, planned = scaffold_hooks(repo_path, profile)
    return scaffolded, False, planned


def bootstrap_manifest(target: dict[str, Any], repo_path: Path, profile: dict[str, Any],
                        hook_list: list[dict[str, Any]], probes: list[dict[str, Any]]) -> dict[str, Any]:
    manifest = {
        "schema_version": HARNESS_SCHEMA_VERSION,
        "repo": target["repo"],
        "generated_at": now_iso(),
        "base_commit": head_commit(repo_path) if is_git_repo_path(repo_path) else None,
        "stack": manifest_stack(profile["stack"], profile["stack_profiles"]),
        "runtime": {"runner": "host"},
        "cache_env": profile["effective_cache_env"],
        "regenerable_dirs": profile["effective_regenerable_dirs"],
        "phases": facade()._phases_for(profile),
        "feature_map": build_feature_map(profile),
        "hooks": hook_list,
        **({"toolkit": toolkit} if (toolkit := toolkit_metadata(profile)) else {}),
        "discovered_surfaces": {
            "routes": profile["routes"],
            "cli_commands": profile["cli_commands"],
            "entrypoints": profile["entrypoints"],
        },
    }
    return {**manifest, "sensitivity_probes": probes} if probes else manifest


def toolkit_for_stack(manifest: dict[str, Any]) -> dict[str, Any]:
    """``manifest`` whose fresh ``toolkit`` keeps only the stacks its final ``stack`` selects (carried ``generic``
    metadata can restore a prior ``stack`` in place of the detected one); the key is dropped when nothing is left."""
    selected = set(token_stack_ids(manifest["stack"]))
    toolkit = {s: entry for s, entry in (manifest.get("toolkit") or {}).items() if s in selected}
    rest = {k: v for k, v in manifest.items() if k != "toolkit"}
    return {**rest, "toolkit": toolkit} if toolkit else rest


def _require_valid_manifest(manifest: dict[str, Any]) -> None:
    invalid = validate_manifest(manifest)
    if invalid:
        raise ValueError(f"Refusing to write an invalid harness.json: {'; '.join(invalid)}")


def _bootstrap_probes(sensitivity_probes: Optional[list[dict[str, Any]]], harness_json: Path,
                      existing: list[str]) -> list[dict[str, Any]]:
    """Explicit ``sensitivity_probes`` win; otherwise the prior harness's are kept."""
    if sensitivity_probes is not None:
        return validate_sensitivity_probes(sensitivity_probes)
    return prior_sensitivity_probes(harness_json, existing)


def _apply_carried_fields(manifest: dict[str, Any], carried: dict[str, Any], harness_json: Path) -> dict[str, Any]:
    """``manifest`` with the ``--force`` ``carried`` fields; carried v4 fields keep the prior ``stack`` tokens
    selecting the Stack Packs they reference, and a fresh ``toolkit`` follows that final ``stack``."""
    merged = {**manifest, **carried}
    if not V4_ONLY_MANIFEST_KEYS.intersection(carried):
        return merged
    merged["stack"] = stack_keeping_carried_packs(merged["stack"], load_json(harness_json).get("stack"), carried)
    return merged if "toolkit" in carried else toolkit_for_stack(merged)


def prior_sensitivity_probes(harness_json: Path, existing: list[str]) -> list[dict[str, Any]]:
    """The committed harness's `sensitivity_probes` (kept on ``--force``); an invalid list fails closed, since
    dropping it would silently remove every probe it declares."""
    if not existing or not harness_json.is_file():
        return []
    try:
        return validate_sensitivity_probes(load_json(harness_json).get("sensitivity_probes"))
    except ValueError as exc:
        raise ValueError(f"Refusing to regenerate over invalid sensitivity_probes: {exc}; pass explicit "
                         "sensitivity_probes") from exc


def prior_setup_fields(harness_json: Path, existing: list[str]) -> dict[str, Any]:
    """The committed harness's opt-in setup (a v2 ``setup_command`` carried forward as v3 ``setup_steps``),
    ``setup_timeout``, other schema-v3 fields and the schema-v4 ``toolkit`` / ``gap_waivers`` (kept verbatim on
    ``--force``); an invalid value fails closed instead of being silently dropped."""
    if not existing or not harness_json.is_file():
        return {}
    prior = load_json(harness_json)
    # `version_key_errors` is silent on an unsupported version, so carrying its versioned keys needs a supported one.
    versioned = (V3_ONLY_MANIFEST_KEYS | V4_ONLY_MANIFEST_KEYS).intersection(prior)
    # Carried v4 fields can restore Stack Packs from the prior `stack`, so an explicit malformed one (even `null`)
    # fails closed instead of reading as omitted.
    bad_stack = (V4_ONLY_MANIFEST_KEYS.intersection(prior) and "stack" in prior
                 and not is_str_list(prior["stack"]))
    errors = (setup_command_errors(prior) + version_key_errors(prior)
              + (schema_version_errors(prior.get("schema_version")) if versioned else [])
              + (["harness.json `stack` must be a list of strings"] if bad_stack else []))
    if errors:
        raise ValueError(f"Refusing to regenerate over invalid setup fields: {'; '.join(errors)}")
    carried = {key: prior[key] for key in ("setup_timeout", *sorted(V3_ONLY_MANIFEST_KEYS), *sorted(V4_ONLY_MANIFEST_KEYS))
               if key in prior}
    steps = normalize_setup_steps(prior)
    return {**carried, **({"setup_steps": steps} if steps else {})}


def dry_run_proof_manifest(manifest: dict[str, Any], planned: dict[str, str], repo_path: Path,
                            scratch: Path) -> dict[str, Any]:
    """``manifest`` with the planned files materialized under ``scratch`` (never the repo): the scaffolded
    architecture hook runs the planned checker against ``repo_path`` with the planned baseline, without its SARIF
    report (writing it would touch the repo)."""
    for rel, content in planned.items():
        atomic_write(scratch / rel, content)
    proof_cmd = ["python3", str(scratch / ARCHITECTURE_CHECK), "--root", str(repo_path),
                 "--baseline", str(scratch / ARCHITECTURE_BASELINE)]
    hooks = [{**{k: v for k, v in h.items() if k != "report"}, "command": proof_cmd}
             if planned and h["command"] == ARCHITECTURE_COMMAND else h for h in manifest["hooks"]]
    return {**manifest, "hooks": hooks}


def bootstrap_dry_run(result: dict[str, Any], repo_path: Path, manifest: dict[str, Any],
                       planned: dict[str, str], prove: bool) -> dict[str, Any]:
    dry = {**result, "written": False, "verify_md_content": render_verify_md(manifest),
           "harness_json_content": json.dumps(manifest, indent=2) + "\n"}
    if not prove:
        return dry
    with tempfile.TemporaryDirectory(prefix="factonio-harness-dry-run-") as scratch:
        proof = run_harness_proof(repo_path, dry_run_proof_manifest(manifest, planned, repo_path, Path(scratch)))
    # The proof copy shares every non-substituted hook object and the `sensitivity_probes` list, so the
    # `mutation_proof` and sensitivity receipts land in ``manifest``.
    dry["proof"] = proof
    if not proof["ok"]:
        dry.update(ok=False, error="Harness proof failed: " + "; ".join(proof["errors"]))
    else:
        dry.update(verify_md_content=render_verify_md(manifest), harness_json_content=json.dumps(manifest, indent=2) + "\n")
    return dry


def write_harness(paths: tuple[Path, Path], repo_path: Path, manifest: dict[str, Any], planned: dict[str, str],
                   prove: bool) -> Optional[dict[str, Any]]:
    """Write `harness.json`, `verify.md` and the planned files, then run the proof when ``prove``."""
    harness_json, verify_md = paths
    for rel, content in planned.items():
        atomic_write(repo_path / rel, content)
    atomic_write(harness_json, json.dumps(manifest, indent=2) + "\n")
    atomic_write(verify_md, render_verify_md(manifest))
    proof = run_harness_proof(repo_path, manifest) if prove else None
    if proof is not None and proof["ok"] and (proof["mutation_proofs"] or proof["sensitivity_proofs"]):
        # Persist the `mutation_proof` / `sensitivity_probes` receipts recorded by the proof.
        atomic_write(harness_json, json.dumps(manifest, indent=2) + "\n")
        atomic_write(verify_md, render_verify_md(manifest))
    return proof


def write_harness_with_rollback(hdir: Path, paths: tuple[Path, Path], repo_path: Path, manifest: dict[str, Any],
                                 planned: dict[str, str], prove: bool) -> Optional[dict[str, Any]]:
    """`write_harness`, restoring the whole `.factonio/` tree (planned files included) when the proof fails or
    anything raises. A `mutation_proof` may touch any file under `.factonio/`, so refuse before any write or
    proof when that tree cannot be snapshotted completely."""
    try:
        snapshot = snapshot_tree(hdir) if prove else None
    except OSError as exc:
        raise ValueError(f"Refusing to prove: cannot snapshot {hdir} for rollback ({exc})") from exc
    try:
        proof = write_harness(paths, repo_path, manifest, planned, prove)
    except BaseException:
        if prove:
            restore_tree(hdir, snapshot)
        raise
    if proof is not None and not proof["ok"]:
        restore_tree(hdir, snapshot)
    return proof


def proof_failed_result(result: dict[str, Any], target: dict[str, Any], manifest: dict[str, Any],
                         proof: dict[str, Any], trail: dict[str, Any]) -> dict[str, Any]:
    from ..trail import record_transition

    row = record_transition(
        "bootstrap_verify",
        workstream=trail["workstream"] or "",
        repo_slug=target["slug"] or target["repo"],
        phase="harness",
        card_id=trail["card_id"] or "",
        why=f"Harness proof failed; restored prior {HARNESS_DIR_NAME}/ state",
        evidence={
            "proof": {
                "errors": proof["errors"],
                "doctor_ok": proof["doctor"]["ok"],
                "failed_required_hooks": proof["hooks"]["failed_required"],
                "failed_mutation_proofs": [m["name"] for m in proof["mutation_proofs"] if not m["ok"]],
                "failed_sensitivity_probes": [s["name"] for s in proof["sensitivity_proofs"] if not s["ok"]],
                "evidence_survived": proof["evidence_survived"],
            },
            "base_commit": manifest["base_commit"],
            "force": trail["force"],
        },
        result="proof_failed",
    )
    return {
        **result,
        "ok": False,
        "written": False,
        "overwritten": False,
        "rolled_back": True,
        "error": "Harness proof failed: " + "; ".join(proof["errors"]),
        "trail_decision_id": (row or {}).get("id"),
    }


def written_result(result: dict[str, Any], target: dict[str, Any], manifest: dict[str, Any],
                    proof: Optional[dict[str, Any]], trail: dict[str, Any]) -> dict[str, Any]:
    from ..trail import record_transition

    existing = result["existing"]
    evidence: dict[str, Any] = {
        "files": [f"{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}", f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}"],
        "scaffolded_files": result["scaffolded_files"],
        "base_commit": manifest["base_commit"],
        "stack": manifest["stack"],
        "features": len(manifest["feature_map"]),
        "hooks": [h["name"] for h in manifest["hooks"]],
        "routes": len(result["profile"]["routes"]),
        "cli_commands": len(result["profile"]["cli_commands"]),
        "force": trail["force"],
    }
    if proof is not None:
        evidence["proof"] = {"ok": True, "doctor": proof["doctor"]["ran"], "hooks": proof["hooks"]["ran"],
                             "mutation_proofs": len(proof["mutation_proofs"]),
                             "sensitivity_proofs": len(proof["sensitivity_proofs"]), "evidence_survived": True}
    row = record_transition(
        "bootstrap_verify",
        workstream=trail["workstream"] or "",
        repo_slug=target["slug"] or target["repo"],
        phase="harness",
        card_id=trail["card_id"] or "",
        why=f"Bootstrapped {HARNESS_DIR_NAME}/ verification harness"
        + (" (forced overwrite)" if existing else "")
        + (" and proved it" if proof is not None else ""),
        evidence=evidence,
        result="overwritten" if existing else "written",
    )
    return {**result, "written": True, "trail_decision_id": (row or {}).get("id")}


def bootstrap_verify_harness(
    repo_spec: str,
    *,
    force: bool = False,
    hooks: Optional[list[dict[str, Any]]] = None,
    dry_run: bool = False,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    prove: bool = False,
    sensitivity_probes: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Generate `.factonio/verify.md` + `.factonio/harness.json` (refuses overwrite unless ``force``).

    Explicit ``hooks`` and the prior harness's hooks are kept; a fresh repository (no hooks either way) gets
    ratcheted schema-v2 hooks from `harness_profiles` plus any planned `.factonio/` files (a Python repo without
    `tests/test_architecture_invariants.py` gets `architecture_check.py` + `architecture_baseline.json`). With
    ``prove`` the generated harness must pass Doctor, every required hook, and an evidence-survival probe
    (optional hooks are not run); otherwise it fails closed and restores the prior `.factonio/` state. External
    native hooks (`npm test`, `depcruise`, `go vet`, `cargo check`, ...) are always scaffolded ``optional``, so
    a fresh init never runs them. ``dry_run`` writes nothing to the repo: with ``prove`` the planned files are
    staged in a temporary directory and the proof runs read-only against the checkout. Explicit
    ``sensitivity_probes`` (else the prior harness's) are proven too and get receipts on success. ``force`` keeps
    each prior ``stack`` token selecting a Stack Pack the carried ``toolkit`` / ``gap_waivers`` reference; an
    assembled manifest failing `validate_manifest` raises ``ValueError`` before anything is written.
    """
    target = resolve_repo(repo_spec)
    repo_path: Path = target["path"]
    hdir, verify_md, harness_json = harness_paths(repo_path)
    validate_hooks(hooks)
    validate_sensitivity_probes(sensitivity_probes)
    require_real_harness_paths(hdir, (harness_json, verify_md), dry_run=dry_run)
    existing = [str(p) for p in (verify_md, harness_json) if p.exists()]
    base = {
        "repo": target["repo"],
        "repo_path": str(repo_path),
        "harness_dir": str(hdir),
        "verify_md": str(verify_md),
        "harness_json": str(harness_json),
        "dry_run": bool(dry_run),
    }
    if existing and not force and not dry_run:
        return refused(base, existing)

    profile = detect_repo_profile(repo_path)
    runs, unrunnable = facade()._toolchain_prober(repo_path)
    hook_list, preserved_hooks, planned = bootstrap_hooks(repo_path, hooks, existing, harness_json, profile)
    planned_paths = tuple(repo_path / rel for rel in sorted(planned))
    require_real_harness_paths(hdir, (harness_json, verify_md, *planned_paths), dry_run=dry_run)
    clobbered = [str(p) for p in planned_paths if os.path.lexists(p)]
    if clobbered and not force and not dry_run:
        return refused(base, clobbered)
    probes = _bootstrap_probes(sensitivity_probes, harness_json, existing)
    manifest = _apply_carried_fields(bootstrap_manifest(target, repo_path, profile, hook_list, probes),
                                     prior_setup_fields(harness_json, existing), harness_json)
    if hooks is None and not preserved_hooks:
        manifest["phases"] = runnable_doctor(manifest["phases"], runs)
    _require_valid_manifest(manifest)
    registered = registered_repo_for_path(repo_path)
    result = {
        **base,
        "ok": True,
        "refused": False,
        "existing": existing,
        "would_overwrite": bool(existing),
        "overwritten": bool(existing) and not dry_run,
        "preserved_hooks": preserved_hooks,
        "scaffolded_files": sorted(planned),
        "unrunnable_toolchains": sorted(unrunnable),
        "manifest": manifest,
        "profile": {k: v for k, v in profile.items() if k != "source_files"},
        "proof": unproven(),
        "storage_advisories": static_storage_advisories(
            storage_repo_facts(repo_path, storage_commands(manifest), profile["effective_cache_env"])),
        "opt_in_opportunities": opt_in_opportunities(profile, effective_opt_ins(registered),
                                                     str((registered or {}).get("slug") or "")),
    }
    if dry_run:
        return bootstrap_dry_run(result, repo_path, manifest, planned, prove)

    proof = write_harness_with_rollback(hdir, (harness_json, verify_md), repo_path, manifest, planned, prove)
    trail = {"workstream": workstream, "card_id": card_id, "force": bool(force)}
    if proof is not None:
        result["proof"] = proof
    if proof is not None and not proof["ok"]:
        return proof_failed_result(result, target, manifest, proof, trail)
    return written_result(result, target, manifest, proof, trail)


def validate_test_files(root: Path, test_files: Any) -> list[str]:
    if test_files is None:
        return []
    if not is_str_list(test_files, non_empty_items=True):
        raise ValueError(f"test_files must be a list of repo-relative file paths; got {test_files!r}")
    out: list[str] = []
    for raw in test_files:
        rel = raw.strip()
        if unnormalized_repo_glob(rel) or rel.endswith("/") or any(ch in rel for ch in "*?["):
            raise ValueError(f"test file {raw!r} must be a normalized repo-relative path (no globs, '.', '..')")
        if rel == ".git" or rel.startswith(".git/"):
            raise ValueError(f"test file {rel!r} must not be git metadata (.git)")
        if not is_real_file_under(root, rel):
            raise ValueError(f"test file {rel!r} must be a regular file in the checkout (no symlinks)")
        if rel not in out:
            out.append(rel)
    return out


def overlay_test_files(root: Path, worktree: Path, rels: list[str]) -> None:
    """Copy each validated test file from the checkout into the throwaway worktree, never through a symlink."""
    for rel in rels:
        dst = worktree
        for comp in rel.split("/")[:-1]:
            dst = dst / comp
            if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
                raise ValueError(f"cannot overlay {rel!r}: {dst.relative_to(worktree)} is not a real directory at base")
            dst.mkdir(exist_ok=True)
        dst = dst / rel.rsplit("/", 1)[-1]
        if dst.is_symlink() or (dst.exists() and not dst.is_file()):
            raise ValueError(f"cannot overlay {rel!r}: the base has a non-regular file there")
        facade().shutil.copyfile(root / rel, dst)
        facade().shutil.copymode(root / rel, dst)


def red_failure_error(res: dict[str, Any]) -> Optional[str]:
    """Why a base-ref run is no red proof (it passed, timed out or could not run), else None."""
    code = res["exit_code"]
    if res["timed_out"]:
        return "the command timed out at the base (no real failure observed)"
    if code is None or code in ENV_EXIT_CODES:
        return f"the command could not run at the base (exit {code})"
    if code == 0:
        return "the command already passes at the base: the test does not prove the change"
    return None


def red_setup_plan(root: Path, base_sha: str) -> Optional[dict[str, Any]]:
    """The base commit's own committed harness setup and runtime (``{manifest, snapshot, steps, timeout, cache_env,
    legacy}``) `prove_red_before_green` runs in the base worktree before the command, or ``None`` when ``base_sha``
    commits no harness.json, or neither setup nor a non-``host`` runtime; ``ValueError`` (fail closed) on an
    unreadable, non-object or invalid committed setup or runtime."""
    try:
        text = committed_text(root, base_sha, f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}", strict=True)
        md_text = committed_text(root, base_sha, f"{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}", strict=True)
    except OSError as exc:
        raise ValueError(f"prove-red cannot read the base harness: {exc}") from exc
    if text is None:
        return None
    try:
        manifest = json.loads(text)
    except (ValueError, RecursionError):
        manifest = None
    if not isinstance(manifest, dict):
        raise ValueError("prove-red refuses a base harness.json that is not a JSON object")
    errors = schema_version_errors(manifest.get("schema_version")) + setup_command_errors(manifest) \
        + version_key_errors(manifest)
    if errors:
        raise ValueError(f"prove-red refuses a base harness with invalid setup fields: {'; '.join(errors)}")
    steps = normalize_setup_steps(manifest)
    if not steps and resolve_runtime_config(manifest).runner == "host":
        return None
    return {"manifest": manifest, "snapshot": (manifest, md_text), "steps": steps,
            "timeout": manifest.get("setup_timeout", DEFAULT_SETUP_TIMEOUT),
            **snapshot_cache_env(manifest), "legacy": "setup_steps" not in manifest}


def red_setup_unapproved(repo_spec: str, root: Path, plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the owner has not approved the base's setup ``plan`` (its committed harness, steps, ``cache_env`` and
    ``runtime``), else None."""
    if plan is None:
        return None
    verdict = require_harness_approved(root, approval_key=resolve_approval_key(repo_spec), snapshot=plan["snapshot"],
                                       **execution_approval_kwargs(plan["manifest"], plan["steps"]))
    return None if verdict["approved"] else str(verdict["error"])


def red_runtime_loosened(root: Path, ref: str, base_sha: str, head_manifest: Any,
                         plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the live harness gate is loosened vs the immutable ``base_sha`` that ``ref`` resolved to (host-side
    `detect_harness_gate_loosening`, e.g. a changed ``runtime``; ``ref`` only names it in messages) when the head or
    base side would open a non-``host`` runner session, else None: a loosened gate opens no session (an uncomparable
    one fails closed too)."""
    base_runner = runtime_runner(plan["manifest"]) if plan else "host"
    if runtime_runner(head_manifest) == "host" and base_runner == "host":
        return None
    try:
        gate = facade().detect_harness_gate_loosening(root, base_sha)
    except (ValueError, OSError) as exc:
        return f"prove-red could not compare the harness gate against {ref}, so no runtime session opened: {exc}"
    if not gate["loosened"]:
        return None
    findings = "; ".join(str(f) for f in gate.get("findings") or []) or "loosened"
    return f"prove-red refuses to open a runtime session: the harness gate is loosened vs {ref} ({findings})"


def red_manifest_invalid(root: Path, base_sha: str, head_manifest: Any,
                         plan: Optional[dict[str, Any]]) -> Optional[str]:
    """Why the present head or committed base harness.json fails `validate_manifest` when either side would open a
    non-``host`` runner session, else None: an invalid manifest opens no session (absent or ``host``-only sides keep
    the permissive prove-red checks)."""
    base_manifest = plan["manifest"] if plan else None
    if runtime_runner(head_manifest) == "host" and runtime_runner(base_manifest) == "host":
        return None
    if plan is None:
        text = committed_text(root, base_sha, f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}")
        try:
            base_manifest = json.loads(text) if text is not None else None  # red_setup_plan accepted it as an object
        except (ValueError, RecursionError) as exc:
            return f"prove-red refuses an unparsable base harness.json, so no runtime session opened: {exc}"
    for side, manifest in (("head", head_manifest), ("base", base_manifest)):
        errors = validate_manifest(manifest) if isinstance(manifest, dict) else []
        if errors:
            return f"prove-red refuses an invalid {side} harness.json, so no runtime session opened: {'; '.join(errors)}"
    return None


def red_head_unapproved(repo_spec: str, root: Path, manifest: Any) -> Optional[str]:
    """Why the owner has not approved the non-``host`` runtime the live ``manifest`` runs the head command under,
    else None (a ``host`` runtime needs no approval)."""
    if resolve_runtime_config(manifest).runner == "host":
        return None
    verdict = require_harness_approved(root, approval_key=resolve_approval_key(repo_spec),
                                       runtime=active_runtime(manifest))
    return None if verdict["approved"] else str(verdict["error"])


def run_red_setup(wt: Path, base_sha: str, plan: Optional[dict[str, Any]], result: dict[str, Any],
                  session: Optional[EnvSession] = None, approval_key: Optional[str] = None) -> bool:
    """Run the approved base setup ``plan`` in the pristine base worktree ``wt`` (before the test files are
    overlaid, in ``session``); a setup failure, or a setup that changed a tracked file, the index, ``HEAD``, the
    harness or the clone's `private_clone_snapshot` (e.g. planted a ref), is recorded as an error (never as a red proof) and returns False so the command is not run at the base."""
    if plan is None or not plan["steps"]:
        return True
    before = private_clone_snapshot(wt)
    index_before = setup_index_listing(wt)
    res = run_setup_steps(wt, plan["steps"], plan["timeout"], cache_env=plan["cache_env"], legacy=plan["legacy"],
                          runner_session=session, approval_key=approval_key,
                          cache_env_opt_outs=plan["cache_env_opt_outs"], slotted_cache_env=plan["slotted_cache_env"])
    if res["ok"]:
        why = (setup_mutation_error(wt, base_sha, index_before, ((str(wt), os.path.realpath(wt)), ()))
               or private_clone_setup_error(wt, before))
        res = {**res, "status": "fail", "ok": False} if why else res
    else:
        why = res["error"] or ("timed out" if res["timed_out"] else f"exited with code {res['exit_code']}")
    result["setup"] = normalize_setup_receipt(res)
    if why is None:
        return True
    label = res["label"] or ("setup_command" if plan["legacy"] else "setup_steps")
    result["errors"].append(f"setup failed at the base ({label}: {why}): a setup failure is no red proof")
    return False


def _resolve_red_base(repo_spec: str, base_ref: str) -> tuple[dict[str, Any], Path, str, str]:
    """``(target, root, ref, base_sha)`` for a git checkout whose ``base_ref`` resolves to a commit, else ``ValueError``."""
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    if not is_git_repo_path(root):
        raise ValueError(f"{root} is not a git repository")
    ref = validate_ref(base_ref)
    base_sha = resolve_commit(root, ref)
    if not base_sha:
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
    return target, root, ref, base_sha


def prove_red_before_green(
    repo_spec: str,
    *,
    base_ref: str,
    command: str | list[str],
    test_files: Optional[list[str]] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Prove ``command`` passes on the current checkout and genuinely fails (nonzero, not 126/127, no timeout)
    in a private throwaway clone detached at ``base_ref`` (with ``test_files`` overlaid from the checkout). The base
    commit's own committed setup (a v2 ``setup_command`` or v3 ``setup_steps``) runs in that clone first, only
    once the owner approved that harness (else nothing runs); a setup failure, or a setup that mutates the base's
    tracked files / index / ``HEAD`` / harness, fails closed instead of counting as red. A non-``host`` runtime
    (the live harness's for the head run, the base commit's for setup and the base run) needs the owner's approval
    and runs the command in ONE session of that runner per side. ``base_ref`` is pinned privately in the clone (named
    base-ref probes resolve there). The clone (which shares no git config or hooks with the registered checkout) is
    always removed, after the base session closed."""
    target, root, ref, base_sha = _resolve_red_base(repo_spec, base_ref)
    cmd = validate_command(command, "command")
    timeout = validate_timeout(timeout)
    rels = validate_test_files(root, test_files)
    plan = red_setup_plan(root, base_sha)
    head_manifest = discover_harness(root)["manifest"]
    result: dict[str, Any] = {
        "ok": False, "red_proven": False, "repo": target["repo"], "repo_path": str(root), "base_ref": ref,
        "base_commit": base_sha, "head_commit": head_commit(root), "command": cmd, "test_files": rels,
        "head_result": None, "base_result": None, "worktree_removed": None, "errors": [], "warnings": [],
        "checkout_root": None,
        "setup": normalize_setup_receipt(None),
    }
    unapproved = (red_manifest_invalid(root, base_sha, head_manifest, plan)
                  or red_runtime_loosened(root, ref, base_sha, head_manifest, plan)
                  or red_setup_unapproved(repo_spec, root, plan)
                  or red_head_unapproved(repo_spec, root, head_manifest))
    if unapproved is not None:
        result["errors"].append(unapproved)
        return result
    try:
        with open_runner_session(root, head_manifest) as session:
            head_res = session_command(session, cmd, root, timeout)
    except EnvRunnerError as exc:
        result["errors"].append(f"the head runtime session failed: {exc}")
        return result
    result["head_result"] = head_res
    if not head_res["ok"]:
        why = "timed out" if head_res["timed_out"] else f"exit {head_res['exit_code']}"
        result["errors"].append(f"the command does not pass on the current checkout ({why}); fix it before proving red")
        return result
    common_dir = git_common_dir(root)
    if common_dir is None:
        result["errors"].append("could not resolve the git directory of the checkout")
        return result
    # A private alternates-backed clone, never a linked worktree: base setup cannot touch the registered .git/.
    base_manifest = plan["manifest"] if plan else None
    run, wt, pinned, cloned = create_private_checkout(root, common_dir, base_sha,
                                                      (ref, base_sha, symbolic_full_name(root, ref)),
                                                      self_contained=runtime_runner(base_manifest) == CONTAINER_RUNNER,
                                                      prefix="prove")
    result["checkout_root"] = run.root_kind
    if run.root_kind != "work":
        result["warnings"].append(WORK_ROOT_WARNING)
    try:
        if not cloned:
            result["errors"].append(f"could not check out {base_sha[:12]} in a private throwaway clone")
        else:
            with open_runner_session(wt, base_manifest) as session:  # a tampering startup raises before the run
                _run_base_in_clone(root, wt, (pinned, base_sha), plan, rels, cmd, timeout, result, session)
    except (OSError, ValueError, EnvRunnerError) as exc:
        result["errors"].append(f"prove-red setup failed: {exc}")
    finally:
        result["worktree_removed"] = remove_private_checkout(run)
    result["red_proven"] = result["ok"] = not result["errors"]
    return result


def _run_base_in_clone(
    root: Path, wt: Path, base: tuple[str, str], plan: Optional[dict[str, Any]], rels: list[str], cmd: list[str],
    timeout: int, result: dict[str, Any], session: Optional[EnvSession] = None,
) -> None:
    """Run the approved base setup, overlay ``rels`` and the command in clone ``wt`` (in ``session``); record the red
    verdict. ``base`` is ``(pinned_ref, base_sha)``: a pin that no longer resolves to ``base_sha`` on the host after
    startup and setup runs no base command."""
    pinned, base_sha = base
    base_res = None
    if run_red_setup(wt, base_sha, plan, result, session, resolve_approval_key(root)):  # the checkout's cache root
        if resolve_commit(wt, pinned) != base_sha:
            result["errors"].append(f"the pinned base ref {pinned!r} no longer resolves to {base_sha[:12]} after "
                                    "startup and setup: no red proof")
            return
        overlay_test_files(root, wt, rels)
        base_res = session_command(session, cmd, wt, timeout)
    result["base_result"] = base_res
    error = red_failure_error(base_res) if base_res is not None else None
    if error:
        result["errors"].append(error)


def sensitivity_verdict(positive: dict[str, Any], negative: Optional[dict[str, Any]]) -> dict[str, Any]:
    """``{ok, vacuous, unrunnable, errors}`` for one positive / negative control pair."""
    if not positive["ok"]:
        why = "timed out" if positive["timed_out"] else f"exit {positive['exit_code']}"
        return {"ok": False, "vacuous": False, "unrunnable": False,
                "errors": [f"the positive control does not pass ({why}); fix it before proving sensitivity"]}
    if negative is None:
        return {"ok": False, "vacuous": False, "unrunnable": True,
                "errors": ["the negative control result is missing: it proves nothing (unrunnable probe)"]}
    code = negative["exit_code"]
    if negative["timed_out"] or code is None or code in ENV_EXIT_CODES:
        why = "timed out" if negative["timed_out"] else f"exit {code}"
        return {"ok": False, "vacuous": False, "unrunnable": True,
                "errors": [f"the negative control could not run ({why}): it proves nothing (unrunnable probe)"]}
    if code == 0:
        return {"ok": False, "vacuous": True, "unrunnable": False,
                "errors": ["the negative control exited 0: the check does not detect the injected fault (vacuous probe)"]}
    return {"ok": True, "vacuous": False, "unrunnable": False, "errors": []}


def prove_sensitivity_pair(root: Path, command: Any, negative_command: Any, timeout: int, *,
                           runner_session: Optional[EnvSession] = None) -> dict[str, Any]:
    """`sensitivity_verdict` of ``command`` then ``negative_command`` (only after a passing positive control), both
    run in ``runner_session``, else on the host."""
    positive = session_command(runner_session, command, root, timeout)
    negative = session_command(runner_session, negative_command, root, timeout) if positive["ok"] else None
    return {**sensitivity_verdict(positive, negative), "positive_result": positive, "negative_result": negative}


def prove_probe_sensitivity(
    repo_spec: str,
    *,
    command: str | list[str],
    negative_command: str | list[str],
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Prove a verification probe is sensitive: ``command`` (positive control) must exit 0 on the checkout and
    ``negative_command`` (the same check with a fault injected) must exit with a real nonzero code. Exit 0 is
    flagged ``vacuous``; 126 / 127 / a timeout ``unrunnable``. Both run in place: the repo is never copied and
    nothing here writes to it."""
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    cmd = validate_command(command, "command")
    negative = validate_command(negative_command, "negative_command")
    timeout = validate_timeout(timeout)
    proof = prove_sensitivity_pair(root, cmd, negative, timeout)
    return {"repo": target["repo"], "repo_path": str(root), "command": cmd, "negative_command": negative,
            "timeout": timeout, **proof, "sensitive": proof["ok"]}


def _confined_text(root: Path, rel: str, what: str) -> str:
    """UTF-8 text of the regular, non-symlink repo file ``rel`` (`read_confined_file`); ``ValueError`` otherwise."""
    try:
        return read_confined_file(root, rel).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{what} {rel} is unreadable, a symlink or not a regular file in the repository: {exc}") \
            from exc


def load_trace_config(root: Path, config_path: Any, spec_path: Optional[str]) -> FormalBackendConfig:
    rel = validate_repo_file_path(config_path, "config_path")
    try:
        raw = json.loads(_confined_text(root, rel, "trace config"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"trace config {rel} is unreadable: {exc}") from exc
    if isinstance(raw, dict) and spec_path is not None:
        raw = {**raw, "spec_path": spec_path}
    return validate_formal_config(raw)


def formal_sources(root: Path, spec_rel: str, suffix: str) -> dict[str, str]:
    """name -> text of the spec and every sibling ``*<suffix>`` (imports resolve among them), each a regular
    non-symlink file inside the repository (`ValueError` on a missing spec or any symlinked / special sibling)."""
    parent, _, name = spec_rel.rpartition("/")
    sources = {name: _confined_text(root, spec_rel, "spec")}
    try:
        names = sorted(n for n in os.listdir(Path(os.path.realpath(root)) / parent) if n.endswith(suffix))
    except OSError as exc:
        raise ValueError(f"spec directory of {spec_rel} is unreadable: {exc}") from exc
    for sibling in names:
        sources.setdefault(sibling, _confined_text(root, f"{parent}/{sibling}" if parent else sibling, "spec"))
    return sources


def verify_formal_trace(
    repo_spec: str,
    *,
    config_path: str,
    trace_path: str,
    spec_path: Optional[str] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Replay a schema-v1 JSONL boundary trace against the repo's formal spec (`harness verify-trace`).

    ``config_path`` (``spec_path`` overrides its spec) and ``trace_path`` are normalized repo-relative paths (an
    absolute or ``..`` path raises ``ValueError``); the config, spec, sibling spec files and trace must be regular
    non-symlink files inside the repository. The config's optional ``backend`` (``quint`` when omitted) selects the
    registered `ports.FormalBackend`, which validates the trace fail-closed before replaying it in a temp dir
    (``quint``: `quint test --backend typescript`, pinned `npx --yes @informalsystems/quint@0.35.0`; ``tlc``: one TLC
    run per trace from ``$FACTONIO_TLA2TOOLS_JAR``). ``ValueError``
    on an invalid repo / config / timeout; an invalid trace or failed replay is ``ok: False``.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    timeout = validate_timeout(timeout)
    config = load_trace_config(root, config_path, spec_path)
    backend = FORMAL_BACKEND_REGISTRY.get(config.backend)
    trace_rel = validate_repo_file_path(trace_path, "trace_path")
    out: dict[str, Any] = {"ok": False, "repo": target["repo"], "spec": config.options["spec_path"],
                           "module": config.options.get("module"), "backend": backend.engine,
                           "formal_backend": config.backend, "trace_path": str(root / trace_rel),
                           "trace_count": 0, "record_count": 0, "exit_code": None, "timed_out": False,
                           "unrunnable": False, "stdout": "", "stderr": "", "errors": []}
    try:
        text = _confined_text(root, trace_rel, "trace")
        sources = formal_sources(root, config.options["spec_path"], backend.spec_suffix)
    except ValueError as exc:
        out["errors"].append(f"invalid trace: {exc}")
        return out
    result = backend.verify(FormalVerifyRequest(config, sources, text, False, False, timeout))
    if not result.steps:  # rejected before any spawn: an invalid trace, or (tlc) a missing jar is unrunnable
        out.update({"unrunnable": result.unrunnable, "errors": list(result.errors)})
        return out
    step = result.steps[-1]
    out.update({"ok": result.ok, "trace_count": result.trace_count, "record_count": result.record_count,
                "exit_code": step.exit_code, "timed_out": step.timed_out, "unrunnable": result.unrunnable,
                "stdout": step.stdout, "stderr": step.stderr})
    if not result.ok:
        why = "could not run" if result.unrunnable else "rejected the trace"
        out["errors"].append(f"{config.backend} {step.name} {why} (exit {step.exit_code})")
    return out


def verify_formal_model(
    repo_spec: str,
    *,
    config_path: str,
    spec_path: Optional[str] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Syntax-check and model-check the repo's formal spec with its trace config's backend (`harness verify-model`).

    The same config, spec and sibling rules as `verify_formal_trace`, without a trace: ``quint`` runs ``parse`` ->
    ``typecheck`` -> ``run`` (the config's invariants, bounds and seed), ``tlc`` runs SANY -> TLC (bounded
    simulation, or exhaustive with ``mode: "check"`` including ``properties``), stopping at the first failed step.
    ``ValueError`` on an invalid repo / config / timeout; a failed, timed-out or unrunnable step is ``ok: False``.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    timeout = validate_timeout(timeout)
    config = load_trace_config(root, config_path, spec_path)
    backend = FORMAL_BACKEND_REGISTRY.get(config.backend)
    out: dict[str, Any] = {"ok": False, "repo": target["repo"], "spec": config.options["spec_path"],
                           "module": config.options.get("module"), "backend": backend.engine,
                           "formal_backend": config.backend, "model_check_ok": None, "steps": [],
                           "exit_code": None, "timed_out": False, "unrunnable": False, "stdout": "", "stderr": "",
                           "errors": []}
    try:
        sources = formal_sources(root, config.options["spec_path"], backend.spec_suffix)
    except ValueError as exc:
        out["errors"].append(f"invalid spec: {exc}")
        return out
    result = backend.verify(FormalVerifyRequest(config, sources, None, True, True, timeout))
    out["steps"] = [{"name": s.name, "ok": s.ok, "exit_code": s.exit_code, "timed_out": s.timed_out,
                     "unrunnable": s.unrunnable} for s in result.steps]
    if not result.steps:  # rejected before any spawn, e.g. (tlc) a missing jar is unrunnable
        out.update({"unrunnable": result.unrunnable, "errors": list(result.errors)})
        return out
    step = result.steps[-1]
    out.update({"ok": result.ok, "model_check_ok": result.model_check_ok, "exit_code": step.exit_code,
                "timed_out": step.timed_out, "unrunnable": result.unrunnable, "stdout": step.stdout,
                "stderr": step.stderr})
    if not result.ok:
        why = "could not run" if result.unrunnable else "failed"
        out["errors"].append(f"{config.backend} {step.name} {why} (exit {step.exit_code})")
    return out


FORMAL_STARTER_TEMPLATES = Path(__file__).resolve().parent / "templates" / "formal"


def _starter_blockers(root: Path, files: list[dict[str, str]], starter_dir: str) -> tuple[list[str], str]:
    """Repo-relative paths that block writing the kit into ``starter_dir``, and why (empty when it can be written)."""
    parents = (f["path"].rpartition("/")[0] for f in files)
    for rel in dict.fromkeys((".factonio", starter_dir, *parents)):
        path = root / rel
        if os.path.islink(path) or (os.path.lexists(path) and not path.is_dir()):
            return [rel], f"{rel} is a symlink or not a directory"
    existing = [f["path"] for f in files if os.path.lexists(root / f["path"])]
    return existing, "would overwrite existing path(s)" if existing else ""


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _open_child_dir(parent_fd: int, name: str, created_dirs: list[tuple[int, str]]) -> int:
    """Open (creating when missing) directory ``name`` under ``parent_fd``; a symlink or non-directory raises."""
    try:
        os.mkdir(name, dir_fd=parent_fd)
        created_dirs.append((parent_fd, name))
    except FileExistsError:
        pass
    return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)


def _write_new(dir_fd: int, name: str, content: str, created_files: list[tuple[int, str]]) -> None:
    """Create ``name`` under ``dir_fd`` exclusively (a path that appeared since the check is never clobbered)."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    created_files.append((dir_fd, name))
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def _rollback_starter(created_dirs: list[tuple[int, str]], created_files: list[tuple[int, str]]) -> None:
    for dir_fd, name in reversed(created_files):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=dir_fd)
    for parent_fd, name in reversed(created_dirs):
        with contextlib.suppress(OSError):  # not empty: something else wrote into it meanwhile; keep it
            os.rmdir(name, dir_fd=parent_fd)


def _write_starter_kit(root: Path, files: list[dict[str, str]], starter_dir: str) -> None:
    """Create missing dirs and every file exclusively in ``starter_dir`` (or a subdirectory of it), all relative to
    directory fds opened without following symlinks (a ``.factonio`` / ``starter_dir`` / subdirectory swapped for a
    symlink raises ``OSError``); on any failure remove what this call created."""
    dir_fds: list[int] = []
    created_dirs: list[tuple[int, str]] = []
    created_files: list[tuple[int, str]] = []
    try:
        dir_fds.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY))
        for name in starter_dir.split("/"):
            dir_fds.append(_open_child_dir(dir_fds[-1], name, created_dirs))
        starter_fd = dir_fds[-1]
        for f in files:
            *subdirs, name = f["path"].removeprefix(f"{starter_dir}/").split("/")
            fd = starter_fd
            for sub in subdirs:
                fd = _open_child_dir(fd, sub, created_dirs)
                dir_fds.append(fd)
            _write_new(fd, name, f["content"], created_files)
    except BaseException:
        _rollback_starter(created_dirs, created_files)
        raise
    finally:
        for fd in dir_fds:
            os.close(fd)


def scaffold_formal_starter(repo_spec: str, *, stack: str, name: str = DEFAULT_STARTER_NAME,
                            dry_run: bool = False, backend: str = DEFAULT_STARTER_BACKEND) -> dict[str, Any]:
    """Write (or with ``dry_run`` only render) one ``backend`` (``quint`` / ``tlc``) formal starter kit under
    ``.factonio/formal/``, all-or-nothing.

    ``ValueError`` on an unknown stack or backend, an invalid name or repo. Never overwrites: any existing target
    path (a dangling symlink included) or a symlinked / non-directory ``.factonio`` / ``.factonio/formal`` is ``ok:
    False, refused: True`` with the blocking repo-relative paths in ``existing`` and nothing written. An ``OSError`` while
    writing (e.g. a directory swapped for a symlink after the check) removes what was created and propagates. Never
    edits ``harness.json``.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    names = formal_starter_template_names(stack, backend)
    validate_starter_name(name)
    templates = {n: (FORMAL_STARTER_TEMPLATES / n).read_text(encoding="utf-8") for n in names.values()}
    files = render_formal_starter(stack, name, templates, backend)
    res: dict[str, Any] = {"ok": True, "written": False, "dry_run": bool(dry_run), "repo": target["repo"],
                           "repo_path": str(root), "stack": stack, "backend": backend, "name": name,
                           "files": [{"path": f["path"], "role": f["role"]} for f in files],
                           "run_emitter": formal_starter_run_command(stack, name),
                           "next_steps": formal_starter_next_steps(str(root), stack, name, backend)}
    return _scaffold_starter(res, root, files, STARTER_DIR, dry_run)


def _scaffold_starter(res: dict[str, Any], root: Path, files: list[dict[str, str]], starter_dir: str,
                      dry_run: bool) -> dict[str, Any]:
    """``res`` refused (nothing written) when a path blocks ``starter_dir``; else with the rendered ``files`` on
    ``dry_run``, or after writing them all-or-nothing."""
    existing, why = _starter_blockers(root, files, starter_dir)
    if existing:
        res.update({"ok": False, "refused": True, "existing": existing,
                    "error": f"{why}: {', '.join(existing)}"})
        return res
    if dry_run:
        res["files"] = files
        return res
    _write_starter_kit(root, files, starter_dir)
    res["written"] = True
    return res


O11Y_STARTER_TEMPLATES = Path(__file__).resolve().parent / "templates" / "o11y"


def scaffold_o11y_starter(repo_spec: str, *, stack: str, dry_run: bool = False) -> dict[str, Any]:
    """Write (or with ``dry_run`` only render) the ``stack`` OTLP/JSON capture under ``.factonio/o11y/``.

    ``ValueError`` on an unknown stack or repo. Never overwrites: an existing target (a dangling symlink included)
    or a symlinked / non-directory ``.factonio`` / ``.factonio/o11y`` is ``ok: False, refused: True`` with the
    blocking repo-relative paths in ``existing`` and nothing written. An ``OSError`` while writing removes what was
    created and propagates. Never edits ``harness.json``; ``suggested_hook`` is for the owner to declare.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    name = o11y_starter_template_name(stack)
    files = render_o11y_starter(stack, {name: (O11Y_STARTER_TEMPLATES / name).read_text(encoding="utf-8")})
    res: dict[str, Any] = {"ok": True, "written": False, "dry_run": bool(dry_run), "repo": target["repo"],
                           "repo_path": str(root), "stack": stack,
                           "files": [{"path": f["path"], "role": f["role"]} for f in files],
                           "run_demo": o11y_starter_run_command(stack),
                           "next_steps": o11y_starter_next_steps(str(root), stack),
                           "suggested_hook": suggested_o11y_hook(stack)}
    return _scaffold_starter(res, root, files, O11Y_STARTER_DIR, dry_run)


HARNESS_TEMPLATES = Path(__file__).resolve().parent / "templates"


def scaffold_flag_starter(repo_spec: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Write (or with ``dry_run`` only render) the feature-flag audit script and empty registry under ``.factonio/``,
    all-or-nothing.

    ``ValueError`` on an unknown repo. Never overwrites: an existing target (a dangling symlink included) or a
    symlinked / non-directory ``.factonio`` is ``ok: False, refused: True`` with the blocking repo-relative paths in
    ``existing`` and nothing written. An ``OSError`` while writing removes what was created and propagates. Never
    edits ``harness.json``; ``hook`` is for the owner to declare.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    files = render_flag_starter({name: (HARNESS_TEMPLATES / name).read_text(encoding="utf-8")
                                 for name, _ in FLAG_STARTER_FILES})
    res: dict[str, Any] = {"ok": True, "written": False, "dry_run": bool(dry_run), "repo": target["repo"],
                           "repo_path": str(root), "files": [{"path": f["path"], "role": f["role"]} for f in files],
                           "run_audit": flag_starter_run_command(), "hook": flag_starter_hook(),
                           "next_steps": flag_starter_next_steps(str(root))}
    return _scaffold_starter(res, root, files, FLAG_STARTER_DIR, dry_run)


def scaffold_arch_starter(repo_spec: str, *, stack: str, dry_run: bool = False) -> dict[str, Any]:
    """Write (or with ``dry_run`` only render) the ``stack`` (``go`` / ``rust``) architecture graph check script and
    its empty baseline under ``.factonio/``, all-or-nothing.

    ``ValueError`` on an unknown stack or repo. Never overwrites: an existing target (a dangling symlink included) or
    a symlinked / non-directory ``.factonio`` is ``ok: False, refused: True`` with the blocking repo-relative paths in
    ``existing`` and nothing written. An ``OSError`` while writing removes what was created and propagates. Never
    edits ``harness.json``; ``suggested_hook`` is for the owner to declare.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    [name] = arch_starter_template_names(stack)
    kit = render_arch_starter(stack, (HARNESS_TEMPLATES / name).read_text(encoding="utf-8"))
    files = kit["files"]
    res: dict[str, Any] = {"ok": True, "written": False, "dry_run": bool(dry_run), "repo": target["repo"],
                           "repo_path": str(root), "stack": stack,
                           "files": [{"path": f["path"], "role": f["role"]} for f in files],
                           "run_check": kit["run_check"], "next_steps": kit["next_steps"],
                           "suggested_hook": kit["suggested_hook"]}
    return _scaffold_starter(res, root, files, ARCH_STARTER_DIR, dry_run)


def scaffold_structure_starter(repo_spec: str, *, stack: str = DEFAULT_STRUCTURE_STACK,
                               dry_run: bool = False) -> dict[str, Any]:
    """Write (or with ``dry_run`` only render) the file-LOC structure check script, its ``structure.json`` config and,
    unless ``stack`` is ``generic``, the stack's native-linter structural recipe under ``.factonio/``, all-or-nothing.

    ``ValueError`` on an unknown stack or repo. Never overwrites: an existing target (a dangling symlink included) or
    a symlinked / non-directory ``.factonio`` (or recipe directory) is ``ok: False, refused: True`` with the blocking
    repo-relative paths in ``existing`` and nothing written. An ``OSError`` while writing removes what was created
    and propagates. Never edits ``harness.json``; ``suggested_hooks`` are for the owner to declare.
    """
    target = resolve_repo(repo_spec)
    root: Path = target["path"]
    kit = render_structure_starter(stack, {name: (HARNESS_TEMPLATES / name).read_text(encoding="utf-8")
                                           for name in structure_starter_template_names(stack)})
    files = kit["files"]
    res: dict[str, Any] = {"ok": True, "written": False, "dry_run": bool(dry_run), "repo": target["repo"],
                           "repo_path": str(root), "stack": stack,
                           "files": [{"path": f["path"], "role": f["role"]} for f in files],
                           "run_check": kit["run_check"], "next_steps": kit["next_steps"],
                           "suggested_hooks": kit["suggested_hooks"]}
    return _scaffold_starter(res, root, files, STRUCTURE_STARTER_DIR, dry_run)


def run_sensitivity_probes(repo_path: Path, probes: list[dict[str, Any]], *,
                           runner_session: Optional[EnvSession] = None) -> list[dict[str, Any]]:
    """Prove every declared `sensitivity_probes` entry (`harness init --prove`) in ``runner_session``, else on the
    host."""
    out: list[dict[str, Any]] = []
    for probe in probes:
        timeout = int(probe.get("timeout") or DEFAULT_HOOK_TIMEOUT)
        proof = prove_sensitivity_pair(repo_path, probe["command"], probe["negative_command"], timeout,
                                       runner_session=runner_session)
        errors = [f"sensitivity probe {probe['name']!r}: {e}" for e in proof["errors"]]
        negative_exit = (proof["negative_result"] or {}).get("exit_code")
        out.append({**proof, "name": probe["name"], "exit_code": negative_exit, "errors": errors,
                    "error": "; ".join(errors) or None})
    return out


def record_sensitivity_receipts(repo_path: Path, probes: list[dict[str, Any]],
                                 results: list[dict[str, Any]]) -> None:
    """Stamp each proven probe (in place) with `verified_commit` / `verified_at` / the negative `exit_code`."""
    by_name = {r["name"]: r for r in results if r["ok"]}
    head = head_commit(repo_path) if is_git_repo_path(repo_path) else None
    for probe in probes:
        res = by_name.get(probe["name"])
        if res is None:
            continue
        probe.pop("verified_commit", None)
        probe.update(verified_at=now_iso(), exit_code=res["negative_result"]["exit_code"])
        if head:
            probe["verified_commit"] = head


def migrate_approval_reminder(repo: str) -> str:
    return (f"Run `hermes factonio harness approve {repo}` as the owner: the migrated command digest differs from "
            "the approved one, so every Doctor command, hook and setup step stays blocked until it is re-approved.")


def _migration_source(target: dict[str, Any]) -> tuple[Path, Path, dict[str, Any], Optional[bytes]]:
    """``(harness_json, verify_md, manifest, verify_md bytes or None)`` of a readable `.factonio/` with regular,
    non-symlinked files; ``ValueError`` otherwise (nothing is read through a link)."""
    root: Path = target["path"]
    hdir, verify_md, harness_json = harness_paths(root)
    require_real_harness_paths(hdir, (harness_json, verify_md), dry_run=False, verb="migrate")
    info = discover_harness(root)
    if info["unreadable"] or info["manifest_error"] or not isinstance(info["manifest"], dict):
        raise ValueError(f"No readable {HARNESS_DIR_NAME}/harness.json object to migrate"
                         + (f": {info['manifest_error']}" if info["manifest_error"] else ""))
    md = verify_md.read_bytes() if os.path.lexists(verify_md) else None
    return harness_json, verify_md, info["manifest"], md


def _write_migration(paths: tuple[Path, Path], manifest_text: str, md: Optional[bytes]) -> None:
    """Write both files, restoring the previous `harness.json` bytes when the `verify.md` write fails."""
    harness_json, verify_md = paths
    before = harness_json.read_bytes()
    atomic_write(harness_json, manifest_text)
    try:
        if md is not None:
            atomic_write(verify_md, md)
    except BaseException:
        atomic_write(harness_json, before)
        raise


def _record_migration(target: dict[str, Any], result: dict[str, Any], workstream: Optional[str],
                      card_id: Optional[str]) -> Optional[str]:
    from ..trail import best_effort, record_transition

    with best_effort():
        row = record_transition(
            "harness_migrate", workstream=workstream or "", repo_slug=target["slug"] or target["repo"],
            phase="harness", card_id=card_id or "",
            why=(f"Migrated {HARNESS_DIR_NAME}/harness.json from schema_version {result['from_schema_version']} to "
                 f"{HARNESS_SCHEMA_VERSION}"),
            evidence={"from_schema_version": result["from_schema_version"], "schema_version": HARNESS_SCHEMA_VERSION,
                      "converted_setup_command": result["converted_setup_command"],
                      "verify_md_updated": result["verify_md_updated"], "hooks": result["hooks"]},
            result="migrated",
        )
    return (row or {}).get("id")


def migrate_harness(repo_spec: str, *, dry_run: bool = False, workstream: Optional[str] = None,
                    card_id: Optional[str] = None) -> dict[str, Any]:
    """Idempotently upgrade a valid schema v2 or v3 `.factonio/harness.json` to schema v4 (`migrate_manifest`: every
    key and value kept verbatim, a v2 ``setup_command`` converted to one root ``setup_steps`` entry) and set only the
    generated ``(schema_version N)`` header line of `verify.md` (hand-edited prose is kept byte-for-byte). An
    already-v4 manifest writes nothing (``already_current``); ``dry_run`` returns the migrated manifest without
    writing. A write records ``harness_migrate`` in ``trail.db``. ``approval_reminder`` tells the owner to
    re-approve only when the owner approval digest changes (``None`` when it is equal, e.g. v3 -> v4).
    ``ValueError`` on an invalid or unreadable harness."""
    target = resolve_repo(repo_spec)
    harness_json, verify_md, manifest, md = _migration_source(target)
    version = manifest.get("schema_version")
    base = {"ok": True, "repo": target["repo"], "repo_path": str(target["path"]), "harness_json": str(harness_json),
            "verify_md": str(verify_md), "dry_run": bool(dry_run), "from_schema_version": version,
            "schema_version": HARNESS_SCHEMA_VERSION, "written": False}
    migrated = migrate_manifest(manifest)
    if migrated == manifest:
        return {**base, "already_current": True, "changed": False, "manifest": migrated, "approval_reminder": None}
    md_text = md.decode("utf-8") if md is not None else None
    new_md = update_verify_md_schema_line(md_text, HARNESS_SCHEMA_VERSION) if md_text is not None else None
    digest_changed = (compute_harness_command_digest(manifest, md_text)[0]
                      != compute_harness_command_digest(migrated, new_md)[0])
    result = {**base, "already_current": False, "changed": True, "manifest": migrated,
              "converted_setup_command": "setup_command" in manifest, "verify_md_updated": new_md != md_text,
              "hooks": [h.get("name") for h in migrated.get("hooks") or [] if isinstance(h, dict)],
              "approval_reminder": migrate_approval_reminder(target["repo"]) if digest_changed else None}
    if dry_run:
        return result
    _write_migration((harness_json, verify_md), json.dumps(migrated, indent=2) + "\n",
                     new_md.encode("utf-8") if new_md is not None and new_md != md_text else None)
    return {**result, "written": True, "trail_decision_id": _record_migration(target, result, workstream, card_id)}
