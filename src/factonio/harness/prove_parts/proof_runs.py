"""The `harness init --prove` proof run and its receipts: Doctor plus hooks in a throwaway copy, `formal_spec`
mutation proofs, and probe sensitivity pairs.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any, Optional

from ...foundation.ports import EnvRunnerError, EnvSession, FormalBackendConfig
from ...foundation.registries import validate_formal_config
from ..approval import enforce_harness_approval
from ..runtime import now_iso, run_harness_hooks, runner_session_scope
from ..runtime_parts.env_sessions import SESSION_FAILED_ERROR, session_command
from ..runtime_parts.setup_approval import execution_approval_kwargs
from ..runtime_parts.fs_primitives import facade, read_confined_file
from ..runtime_parts.git_repo import head_commit, is_git_repo_path, resolve_repo
from ..runtime_parts.cache_env import snapshot_cache_env
from ..runtime_parts.hook_runs import hook_run_errors, summarize_hook_results
from ..schema import (
    DEFAULT_HOOK_TIMEOUT, ENV_EXIT_CODES, as_dict, fmt_cmd, validate_command, validate_repo_file_path,
    validate_timeout,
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
    if doctor.get("error"):
        errors.append(f"Doctor failed: {doctor['error']}")
    errors.extend(hook_run_errors(hooks))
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


def confined_text(root: Path, rel: str, what: str) -> str:
    """UTF-8 text of the regular, non-symlink repo file ``rel`` (`read_confined_file`); ``ValueError`` otherwise."""
    try:
        return read_confined_file(root, rel).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{what} {rel} is unreadable, a symlink or not a regular file in the repository: {exc}") \
            from exc


def load_trace_config(root: Path, config_path: Any, spec_path: Optional[str]) -> FormalBackendConfig:
    rel = validate_repo_file_path(config_path, "config_path")
    try:
        raw = json.loads(confined_text(root, rel, "trace config"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"trace config {rel} is unreadable: {exc}") from exc
    if isinstance(raw, dict) and spec_path is not None:
        raw = {**raw, "spec_path": spec_path}
    return validate_formal_config(raw)


def formal_sources(root: Path, spec_rel: str, suffix: str) -> dict[str, str]:
    """name -> text of the spec and every sibling ``*<suffix>`` (imports resolve among them), each a regular
    non-symlink file inside the repository (`ValueError` on a missing spec or any symlinked / special sibling)."""
    parent, _, name = spec_rel.rpartition("/")
    sources = {name: confined_text(root, spec_rel, "spec")}
    try:
        names = sorted(n for n in os.listdir(Path(os.path.realpath(root)) / parent) if n.endswith(suffix))
    except OSError as exc:
        raise ValueError(f"spec directory of {spec_rel} is unreadable: {exc}") from exc
    for sibling in names:
        sources.setdefault(sibling, confined_text(root, f"{parent}/{sibling}" if parent else sibling, "spec"))
    return sources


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
