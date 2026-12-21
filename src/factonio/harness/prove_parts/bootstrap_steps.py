"""Steps of `harness init` / `harness migrate`: the bootstrapped manifest and the fields carried over from a
prior harness, the dry-run proof, the rolled-back write and the result payloads.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from ..profiles import (
    ARCHITECTURE_BASELINE, ARCHITECTURE_CHECK, ARCHITECTURE_COMMAND, manifest_stack, toolkit_metadata,
)
from ...foundation.registries import token_stack_ids
from ..approval import compute_harness_command_digest
from ..detect import build_feature_map
from ..markdown import render_verify_md, update_verify_md_schema_line
from ..runtime import discover_harness, now_iso
from ..runtime_parts.fs_primitives import atomic_write, facade, restore_tree, snapshot_tree
from ..runtime_parts.harness_files import harness_paths, harness_plan_errors, load_json
from ..runtime_parts.git_repo import head_commit, is_git_repo_path, resolve_repo
from ..schema import (
    V5_ONLY_HOOK_KEYS, DuplicateHookKeyError, HARNESS_DIR_NAME, HARNESS_JSON_NAME, HARNESS_SCHEMA_VERSION, V3_ONLY_MANIFEST_KEYS,
    V4_ONLY_MANIFEST_KEYS, V5_SCHEMA_VERSION, parse_hooks_input, parse_hooks_list,
    VERIFY_MD_NAME, is_str_list, migrate_manifest, normalize_setup_steps, schema_deprecation_error, validate_hooks,
    setup_command_errors, stack_keeping_carried_packs, validate_sensitivity_probes, schema_version_errors,
    version_key_errors,
)
from .proof_runs import run_harness_proof, unproven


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


def _declares_v5_keys(hooks: Any) -> bool:
    """Whether any hook declares a schema-v5 key (``batch`` or ``resources``) that regeneration must keep."""
    return any(isinstance(h, dict) and any(k in h for k in V5_ONLY_HOOK_KEYS) for h in parse_hooks_list(hooks))


# A schema-v5 marker in text that does not decode (quotes may be escaped: a JSON-string hooks list in a broken file).
_V5_TEXT_RE = re.compile(r'"schema_version\\?"\s*:\s*5\b|"(?:batch|resources)\\?"\s*:')


def _may_declare_v5_keys(manifest: Mapping[str, Any]) -> bool:
    """`_declares_v5_keys` of ``manifest``'s hooks, but a present ``hooks`` value that does not decode to a list is
    never read as "none": it counts when the manifest is schema v5 or its text names a v5 key."""
    hooks = manifest.get("hooks")
    try:
        parse_hooks_input(hooks)
    except ValueError:
        text = hooks if isinstance(hooks, str) else json.dumps(hooks)
        return manifest.get("schema_version") == V5_SCHEMA_VERSION or _V5_TEXT_RE.search(text) is not None
    return _declares_v5_keys(hooks)


def _json_may_declare_v5_keys(info: Mapping[str, Any]) -> bool:
    """`_may_declare_v5_keys` of the discovered harness.json; one that is not valid JSON is judged by its text."""
    if isinstance(info.get("manifest"), dict):
        return _may_declare_v5_keys(info["manifest"])
    if not info.get("harness_json"):
        return False
    try:
        text = Path(info["harness_json"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _V5_TEXT_RE.search(text) is not None


def refuse_invalid_batch_plan(info: Mapping[str, Any]) -> None:
    """init's use of the shared complete-plan preflight (`harness_plan_errors` of the discovered ``info``):
    regeneration may repair an otherwise invalid harness, but never one declaring a ``batch`` or ``resources`` claim
    (in harness.json hooks, a JSON-string list included, or on a verify.md hook line) while its plan is invalid,
    nor schema-v5 hooks that do not decode, since regenerating would silently flatten or drop that schedule or
    claim. Raises ``ValueError`` before anything is written, dry runs included."""
    errors = [e for group in harness_plan_errors(info) for e in group]
    if errors and (info.get("md_v5_key_errors") or _json_may_declare_v5_keys(info)):
        raise ValueError(f"Refusing to regenerate over an invalid batch schedule or resource claim: {'; '.join(errors)}")


def prior_manifest(harness_json: Path) -> dict[str, Any]:
    """The prior harness.json object (``{}`` when absent or unparseable) every ``--force`` reader shares; a repeated
    hook ``batch`` / ``resources`` or claimed resource name (conflicting or equal) refuses regeneration, ``dry_run``
    included, since reading it last-wins would silently rewrite the schedule or claim."""
    try:
        return load_json(harness_json, strict_batch=True)
    except DuplicateHookKeyError as exc:
        raise ValueError(f"Refusing to regenerate over an invalid batch schedule or resource claim: harness.json {exc}; remove the "
                         "repeated key first") from exc


def prior_hooks(repo_path: Path, harness_json: Path) -> list[dict[str, Any]]:
    """The committed harness's valid hooks (``[]`` when malformed), refusing a deprecated schema v1 harness and an
    invalid batch schedule or resource claim (dropping it would silently flatten the ordered checks or run a claimed
    hook outside its shared slots)."""
    prior = prior_manifest(harness_json)
    # discover_harness also sees deprecated kinds in the effective verify.md hooks (md-only / hybrid harness).
    deprecated = schema_deprecation_error(prior) or discover_harness(repo_path)["schema_error"]
    if deprecated:
        # Silently dropping v1 hooks on regeneration would remove every gate they declare.
        raise ValueError(f"Refusing to regenerate over a deprecated harness: {deprecated}; pass explicit hooks")
    try:
        return validate_hooks(prior.get("hooks"))
    except ValueError as exc:
        if _may_declare_v5_keys(prior):
            raise ValueError(f"Refusing to regenerate over an invalid batch schedule or resource claim: {exc}; pass "
                             "explicit hooks") from exc
        return []


def bootstrap_manifest(target: dict[str, Any], repo_path: Path, profile: dict[str, Any],
                        hook_list: list[dict[str, Any]], probes: list[dict[str, Any]]) -> dict[str, Any]:
    manifest = {
        # Batched or resource-claiming hooks opt in to schema v5; everything else keeps the default.
        "schema_version": V5_SCHEMA_VERSION if _declares_v5_keys(hook_list) else HARNESS_SCHEMA_VERSION,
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


def bootstrap_probes(sensitivity_probes: Optional[list[dict[str, Any]]], harness_json: Path,
                      existing: list[str]) -> list[dict[str, Any]]:
    """Explicit ``sensitivity_probes`` win; otherwise the prior harness's are kept."""
    if sensitivity_probes is not None:
        return validate_sensitivity_probes(sensitivity_probes)
    return prior_sensitivity_probes(harness_json, existing)


def apply_carried_fields(manifest: dict[str, Any], carried: dict[str, Any], harness_json: Path) -> dict[str, Any]:
    """``manifest`` with the ``--force`` ``carried`` fields; carried v4 fields keep the prior ``stack`` tokens
    selecting the Stack Packs they reference, and a fresh ``toolkit`` follows that final ``stack``."""
    merged = {**manifest, **carried}
    if not V4_ONLY_MANIFEST_KEYS.intersection(carried):
        return merged
    merged["stack"] = stack_keeping_carried_packs(merged["stack"], prior_manifest(harness_json).get("stack"), carried)
    return merged if "toolkit" in carried else toolkit_for_stack(merged)


def prior_sensitivity_probes(harness_json: Path, existing: list[str]) -> list[dict[str, Any]]:
    """The committed harness's `sensitivity_probes` (kept on ``--force``); an invalid list fails closed, since
    dropping it would silently remove every probe it declares."""
    if not existing or not harness_json.is_file():
        return []
    try:
        return validate_sensitivity_probes(prior_manifest(harness_json).get("sensitivity_probes"))
    except ValueError as exc:
        raise ValueError(f"Refusing to regenerate over invalid sensitivity_probes: {exc}; pass explicit "
                         "sensitivity_probes") from exc


def prior_setup_fields(harness_json: Path, existing: list[str]) -> dict[str, Any]:
    """The committed harness's opt-in setup (a v2 ``setup_command`` carried forward as v3 ``setup_steps``),
    ``setup_timeout``, other schema-v3 fields and the schema-v4 ``toolkit`` / ``gap_waivers`` (kept verbatim on
    ``--force``), plus a prior schema v5 (never downgraded; a flat v5 plan stays valid); an invalid value
    fails closed instead of being silently dropped."""
    if not existing or not harness_json.is_file():
        return {}
    prior = prior_manifest(harness_json)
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
    v5 = prior.get("schema_version") == V5_SCHEMA_VERSION
    return {**carried, **({"setup_steps": steps} if steps else {}), **({"schema_version": V5_SCHEMA_VERSION} if v5 else {})}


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
    from ...trail import record_transition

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
    from ...trail import record_transition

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
    from ...trail import best_effort, record_transition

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
    already-v4 or v5 manifest writes nothing (``already_current``; v5 is never downgraded); ``dry_run`` returns the migrated manifest without
    writing. A write records ``harness_migrate`` in ``trail.db``. ``approval_reminder`` tells the owner to
    re-approve only when the owner approval digest changes (``None`` when it is equal, e.g. v3 -> v4).
    ``ValueError`` on an invalid or unreadable harness."""
    target = resolve_repo(repo_spec)
    harness_json, verify_md, manifest, md = _migration_source(target)
    version = manifest.get("schema_version")
    migrated = migrate_manifest(manifest)
    base = {"ok": True, "repo": target["repo"], "repo_path": str(target["path"]), "harness_json": str(harness_json),
            "verify_md": str(verify_md), "dry_run": bool(dry_run), "from_schema_version": version,
            "schema_version": migrated["schema_version"], "written": False}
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
