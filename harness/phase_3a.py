"""Phase 3a local runner: the zero-LLM deterministic gate on a throwaway detached worktree of an exact commit."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..validators import validate_full_sha
from .layer_a import (
    classify_scenarios,
    harness_flags,
    hook_evidence,
    optional_hook_evidence,
    parallel_hooks_kwargs,
    public_error,
    remove_temp_dir,
    resolve_holdout_scope,
)
from .loosening import existed_at
from .runtime import (
    ProgressCallback,
    discover_harness,
    facade,
    git_common_dir,
    make_tree_writable,
    resolve_repo,
    restore_git_common_dir,
    snapshot_git_common_dir,
)
from .schema import (
    DEFAULT_HOOK_TIMEOUT,
    DEFAULT_SETUP_TIMEOUT,
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    VERIFY_MD_NAME,
    diff_git_common_dir_snapshots,
    format_git_common_dir_mutation_error,
    normalize_setup_receipt,
    optional_unit_slug,
    scrub_worktree_paths,
    validate_manifest,
    validate_setup_command,
    validate_setup_timeout,
    validate_timeout,
)

_SKIPPED_LAYER_A: dict[str, Any] = {"status": "skipped", "ran": False, "ok": True}
_HARNESS_FLAG_KEYS = ("harness_valid", "doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync")
_SETUP_DETAIL_CHARS = 200
_STRICT_STAT_CONFIG = ("-c", "core.checkStat=default", "-c", "core.trustctime=true", "-c", "core.fsmonitor=false",
                       *(("-c", "core.filemode=true") if os.name == "posix" else ()))
_INDEX_LISTING = ["ls-files", "-v", "-z"]
_SETUP_PROBES: tuple[tuple[str, ...], ...] = (
    ("diff", "--name-only", "-z", "HEAD", "--"),
    ("diff", "--cached", "--name-only", "-z", "HEAD", "--"),
    ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored", "--", HARNESS_DIR_NAME),
)
_FAILED_CLOSED = "Phase 3a failed closed before Doctor, hooks and CQS"
_LATE_COMMON_DIR_SOURCE = "Doctor, hooks or CQS"
_COMMON_DIR_SNAPSHOT_ERROR = ("could not resolve or safely snapshot the shared git common-dir (config, info/, hooks/) "
                              "of the registered checkout before running repository commands; Phase 3a failed closed")
_ALL_COMMON_DIR_SURFACES = ["config", "info/", "hooks/"]
CommonDirCheck = Callable[[str], Optional[str]]


class _CommonDirGuard:
    """Strict pre-run snapshot of the registered checkout's shared git common-dir (`config`, `info/`, `hooks/`): a
    repository command run in the linked worktree writes there (`git config`, `info/exclude`, `hooks/`), outside the
    throwaway worktree."""

    def __init__(self, common_dir: Path, before: dict[str, Any]) -> None:
        self.common_dir = common_dir
        self.before = before
        self.failed = False

    @classmethod
    def take(cls, root: Path) -> Optional["_CommonDirGuard"]:
        """None when the common dir cannot be resolved or safely snapshotted (Phase 3a then fails closed)."""
        common_dir = git_common_dir(root)
        if common_dir is None:
            return None
        try:
            return cls(common_dir, snapshot_git_common_dir(common_dir, strict=True))
        except OSError:
            return None

    def check(self, source: str) -> Optional[str]:
        """None when nothing changed since the pre-run snapshot (zero writes); else restore it and return the
        barrier-safe public error (a restore failure is reported once)."""
        try:
            after: Optional[dict[str, Any]] = snapshot_git_common_dir(self.common_dir, strict=False)
        except OSError:
            after = None
        changed = _ALL_COMMON_DIR_SURFACES if after is None else diff_git_common_dir_snapshots(self.before, after)
        if not changed:
            return None
        restored = restore_git_common_dir(self.common_dir, self.before, after)
        if not restored and self.failed:
            return None
        self.failed = self.failed or not restored
        return format_git_common_dir_mutation_error(changed, source=source, restored=restored)


def _git_toplevel(root: Path) -> bool:
    """True when ``root`` is itself the top of a git work tree (not merely nested inside one)."""
    proc = facade()._git_ro(root, ["rev-parse", "--show-toplevel"])
    if proc.returncode != 0 or not proc.stdout.strip():
        return False
    try:
        return Path(proc.stdout.strip()).resolve() == root.resolve()
    except OSError:
        return False


def _commit_available(root: Path, sha: str) -> bool:
    return facade()._git_ro(root, ["cat-file", "-e", f"{sha}^{{commit}}"]).returncode == 0


def _scenarios(holdout_dir: Any, *, unit: Optional[str] = None
               ) -> tuple[Optional[list[dict[str, Any]]], tuple[str, ...]]:
    """``(scenarios, hidden)`` from a read-only listing (nothing is executed): an absent directory has no
    scenarios (``[]``); an invalid directory, an unresolvable ``unit`` scope (`resolve_holdout_scope`) or a walk error
    is unclassified (``None``, so Behavior Check is required) and never fails Phase 3a itself."""
    if holdout_dir is None or not os.path.lexists(os.path.expanduser(str(holdout_dir))):
        return [], ()
    hidden = tuple(dict.fromkeys([str(holdout_dir), str(Path(holdout_dir).expanduser())]))
    try:
        scope = resolve_holdout_scope(holdout_dir, unit=unit)
    except ValueError:
        return None, hidden
    top: Optional[Path] = scope["scoped_dir"]
    hidden = tuple(dict.fromkeys([*hidden, str(scope["root"]), *([str(top)] if top else [])]))
    if top is None:
        return None, hidden
    scenarios, errors = classify_scenarios(top)
    return (None if errors else scenarios), hidden


def _unpinned_result(root: Path, scenarios: Optional[list[dict[str, Any]]], why: str) -> dict[str, Any]:
    """No exact commit to check out: ``skipped`` when there is no harness to run, else ``fail``."""
    harness_present = bool(discover_harness(root).get("present"))
    result = _base_result(harness_present=False, scenarios=scenarios)
    if harness_present:
        result["local_layer_a"] = {**_SKIPPED_LAYER_A, "status": "fail", "ok": False}
        result["public_errors"] = [why]
        result["harness_present"] = True
        result["formal_spec"] = {"status": "fail", "in_sync": False, "checked": False, "errors": []}
    return result


def _pin_failure(root: Path, scenarios: Optional[list[dict[str, Any]]], why: str) -> dict[str, Any]:
    """A real git checkout whose exact commit could not be checked out: always ``fail``, harness or not."""
    result = _base_result(harness_present=bool(discover_harness(root).get("present")), scenarios=scenarios)
    result["local_layer_a"] = {**_SKIPPED_LAYER_A, "status": "fail", "ok": False}
    result["public_errors"] = [why]
    result["formal_spec"] = {"status": "fail", "in_sync": False, "checked": False, "errors": []}
    return result


def _base_result(*, harness_present: bool, scenarios: Optional[list[dict[str, Any]]]) -> dict[str, Any]:
    return {
        "ran": False,
        "harness_present": harness_present,
        "local_layer_a": dict(_SKIPPED_LAYER_A),
        "formal_spec": {"status": "skipped", "in_sync": True, "checked": False, "hook_count": 0, "stale_count": 0,
                        "errors": []},
        "gate_loosening": {"checked": False, "loosened": False, "findings": []},
        "required_hooks": [],
        "hook_results": [],
        "scenarios": None if scenarios is None else [dict(s) for s in scenarios],
        "changed_files": [],
        "pure_core_globs": [],
        "public_errors": [],
        "setup": normalize_setup_receipt(None),
    }


def _add_worktree(root: Path, sha: str) -> tuple[Path, Path, bool]:
    """``(tmp_dir, worktree, ok)``; the attempted worktree path is returned even when ``ok`` is False.

    ``git worktree add`` can register and populate the worktree and still exit nonzero (e.g. a failing
    ``post-checkout`` hook), so the caller must roll back the attempted path on failure too.
    """
    tmp = Path(tempfile.mkdtemp(prefix="factonio-phase3a-wt-"))
    wt = tmp / "wt"
    proc = facade().run_git(["worktree", "add", "--detach", str(wt), sha], cwd=root, timeout=300, capture_errors=True)
    return tmp, wt, proc.returncode == 0 and wt.is_dir()


def _worktree_registered(root: Path, paths: set[str]) -> bool:
    """True when ``git worktree list`` still names any of ``paths`` (or cannot be listed: fail closed)."""
    proc = facade()._git_ro(root, ["worktree", "list", "--porcelain", "-z"])
    if proc.returncode != 0:
        return True
    listed = {f[len("worktree "):] for f in proc.stdout.split("\0") if f.startswith("worktree ")}
    return bool(listed & paths)


def _restore_tree_permissions(tmp: Path) -> None:
    """Owner ``rwx`` on ``tmp`` and every real directory below it (never following a symlink), so a command that ran
    ``chmod 000`` inside the worktree cannot block its removal."""
    try:
        if os.path.lexists(tmp) and not tmp.is_symlink() and tmp.is_dir():
            make_tree_writable(tmp)
    except OSError:
        pass


def _remove_worktree(root: Path, tmp: Path, wt: Path) -> bool:
    """Remove the throwaway worktree, its git registration and its temp dir; True only when nothing is left."""
    _restore_tree_permissions(tmp)
    paths = {str(wt), str(wt.resolve())}
    removed = facade().run_git(["worktree", "remove", "--force", str(wt)], cwd=root, timeout=120,
                               capture_errors=True).returncode == 0
    cleaned = remove_temp_dir(tmp)
    if not removed:
        removed = facade().run_git(["worktree", "prune"], cwd=root, timeout=120, capture_errors=True).returncode == 0
    return cleaned and removed and not _worktree_registered(root, paths)


def _changed_files(root: Path, base_ref: Optional[str], sha: str) -> list[str]:
    if not base_ref:
        return []
    proc = facade()._git_ro(root, ["diff", "--name-only", "-z", f"{base_ref}...{sha}", "--"], timeout=60)
    return sorted(p for p in proc.stdout.split("\0") if p) if proc.returncode == 0 else []


def _ref_resolves(root: Path, ref: Optional[str]) -> bool:
    return bool(ref) and facade()._git_ro(root, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]).returncode == 0


def _pure_core_globs(info: dict[str, Any]) -> list[str]:
    globs = (info.get("manifest") or {}).get("pure_core_globs")
    if not isinstance(globs, list):
        return []
    return [g for g in globs if isinstance(g, str) and g.strip()]


def _formal_duration(chk: dict[str, Any]) -> dict[str, Any]:
    """``{"duration_s": total}`` of the `formal_spec` hooks that ran (wall seconds), else ``{}``."""
    durations = [r["duration_s"] for r in (chk.get("hook_results") or {}).get("results") or []
                 if isinstance(r, dict) and r.get("kind") == "formal_spec" and type(r.get("duration_s")) in (int, float)]
    return {"duration_s": round(sum(durations), 3)} if durations else {}


def _formal_spec(chk: dict[str, Any], in_sync: bool, hidden: tuple[str, ...]) -> dict[str, Any]:
    formal = chk.get("formal_invariants") or {}
    count = sum(1 for h in chk.get("hooks") or [] if isinstance(h, dict) and h.get("kind") == "formal_spec")
    status = "skipped" if not count and in_sync else "pass" if in_sync else "fail"
    return {"status": status, "in_sync": in_sync, "checked": bool(formal.get("checked")), "hook_count": count,
            "stale_count": len(formal.get("stale_formal_specs") or []),
            "errors": [public_error(str(e), hidden) for e in formal.get("errors") or []], **_formal_duration(chk)}


def _removed_harness_files(work: Path, base_ref: str) -> list[str]:
    """One finding per `.factonio/` harness file committed at ``base_ref`` but missing from ``work``."""
    names = (f"{HARNESS_DIR_NAME}/{name}" for name in (VERIFY_MD_NAME, HARNESS_JSON_NAME))
    return [f"Gate loosening: {rel} committed at the base was removed"
            for rel in names if existed_at(work, base_ref, rel) and not os.path.lexists(work / rel)]


def _gate(gate: dict[str, Any], removed: list[str], hidden: tuple[str, ...]) -> dict[str, Any]:
    findings = [*removed, *(public_error(str(f), hidden) for f in gate.get("findings") or [])]
    return {"checked": bool(gate.get("checked") or removed),
            "loosened": bool(removed) or gate.get("loosened") is not False, "findings": findings}


def _harness_result(work: Path, base_ref: str, hidden: tuple[str, ...],
                    progress_cb: Optional[ProgressCallback] = None) -> dict[str, Any]:
    """`check_harness` (schema, Doctor, every hook, CQS, formal specs, gate loosening vs ``base_ref``) in ``work``."""
    checker = facade().check_harness
    chk = checker(str(work), run_doctor=True, run_hooks=True, run_cqs=True, base_ref=base_ref,
                  progress_cb=progress_cb, **parallel_hooks_kwargs(checker))
    flags = harness_flags(chk)
    required, results = hook_evidence(chk, timings=True)
    removed = _removed_harness_files(work, base_ref)
    errors = [*removed, *(public_error(str(e), hidden) for e in chk.get("errors") or [])]
    return {
        "flags": flags,
        "formal_spec": _formal_spec(chk, flags["formal_specs_in_sync"], hidden),
        "gate_loosening": _gate(chk.get("gate_loosening") or {}, removed, hidden),
        "required_hooks": required,
        "hook_results": results,
        "optional_hook_results": optional_hook_evidence(chk),
        "public_errors": errors,
    }


def _absent_harness_result(work: Path, base_ref: str, hidden: tuple[str, ...]) -> dict[str, Any]:
    """No `.factonio/` file at HEAD: gate loosening vs ``base_ref`` still runs, so a harness removed since the base
    fails closed while a never-harnessed repository stays clean."""
    gate = _gate(facade().detect_harness_gate_loosening(work, base_ref), _removed_harness_files(work, base_ref),
                 hidden)
    gate["checked"] = True
    return {"gate_loosening": gate, "public_errors": list(gate["findings"]) if gate["loosened"] else []}


def _setup_plan(info: dict[str, Any]) -> Optional[tuple[list[str], int | float]]:
    """``(argv, timeout)`` of the opt-in ``setup_command`` of a valid schema-v2 manifest, else ``None`` (zero-install;
    an invalid manifest is left to fail `check_harness`)."""
    manifest = info.get("manifest")
    if (not info.get("present") or info.get("manifest_error") or not isinstance(manifest, dict)
            or "setup_command" not in manifest or validate_manifest(manifest)):
        return None
    timeout = validate_setup_timeout(manifest["setup_timeout"]) if "setup_timeout" in manifest \
        else DEFAULT_SETUP_TIMEOUT
    return validate_setup_command(manifest["setup_command"]), timeout


def _first_output_line(res: dict[str, Any]) -> str:
    for stream in (res.get("stderr"), res.get("stdout")):
        line = next((ln.strip() for ln in str(stream or "").splitlines() if ln.strip()), "")
        if line:
            return f" (first output line: {line[:_SETUP_DETAIL_CHARS]})"
    return ""


def _git_probe(work: Path, args: list[str]) -> Optional[str]:
    """Read-only git stdout in ``work`` with stat checks pinned strict (setup may rewrite the shared git config to
    hide content changes behind a lax stat), or ``None`` when git fails."""
    proc = facade()._git_ro(work, [*_STRICT_STAT_CONFIG, *args], timeout=120)
    return proc.stdout if proc.returncode == 0 else None


def _z_paths(out: str, *, status: bool) -> list[str]:
    entries = [e for e in out.split("\0") if e]
    return [e[3:] if status and len(e) > 3 and e[2] == " " else e for e in entries]


def _setup_mutation(work: Path, sha: str, index_before: Optional[str]) -> Optional[str]:
    """Why ``setup_command`` broke the checked-out commit, or ``None`` when it changed no tracked file, no index
    entry or flag, no ``HEAD`` and nothing under ``.factonio/`` (any git failure fails closed, and so does a worktree
    or ``.factonio/`` it made unreadable).

    shortcut: git attributes / clean filters injected outside the restored shared git common-dir (e.g. a global
    ``~/.gitconfig``) are not neutralised; a content hash of every tracked file would close that if setup is ever
    treated as hostile rather than as a careless installer."""
    if discover_harness(work).get("unreadable"):
        return f"setup_command made the worktree or {HARNESS_DIR_NAME}/ harness files unreadable"
    head = _git_probe(work, ["rev-parse", "--verify", "-q", "HEAD^{commit}"])
    if head is None or head.strip() != sha:
        return f"setup_command moved HEAD away from {sha[:12]}"
    if index_before is None or _git_probe(work, _INDEX_LISTING) != index_before:
        return "setup_command changed the git index (staged, removed or flagged tracked files)"
    changed: list[str] = []
    for args in _SETUP_PROBES:
        out = _git_probe(work, list(args))
        if out is None:
            return f"could not verify that setup_command left tracked files and {HARNESS_DIR_NAME}/ unchanged"
        changed += _z_paths(out, status=args[0] == "status")
    if not changed:
        return None
    paths = sorted(set(changed))
    more = f" (+{len(paths) - 5} more)" if len(paths) > 5 else ""
    return (f"setup_command modified tracked files or {HARNESS_DIR_NAME}/ (setup must only add untracked or ignored "
            f"files such as dependencies): {', '.join(paths[:5])}{more}")


def _run_setup(work: Path, sha: str, plan: tuple[list[str], int | float],
               common_check: CommonDirCheck) -> tuple[dict[str, Any], list[str]]:
    """``(setup receipt, public errors)``: runs ``setup_command`` once in ``work`` with ``shell=False``, restores the
    shared git common-dir it mutated (before any read-only probe), then fails closed unless the checked-out commit
    (tracked files, index, ``HEAD``, ``.factonio/``) and the common-dir are untouched."""
    argv, timeout = plan
    index_before = _git_probe(work, _INDEX_LISTING)
    res = facade()._run_command(argv, work, timeout)
    common = common_check("setup_command")
    setup = normalize_setup_receipt({**res, "ran": True, "status": "pass" if res.get("ok") is True else "fail"})
    if not setup["ok"]:
        why = f"timed out after {timeout:g}s" if setup["timed_out"] else f"exited with code {setup['exit_code']}"
        return setup, [f"setup_command {why}; Phase 3a failed fast before Doctor, hooks and CQS"
                       f"{_first_output_line(res)}", *([common] if common else [])]
    whys = [f"{why}; {_FAILED_CLOSED}" for why in (_setup_mutation(work, sha, index_before), common) if why]
    return (normalize_setup_receipt({**setup, "status": "fail"}) if whys else setup), whys


def _ref_tamper_gate(work: Path, ref: str, hidden: tuple[str, ...]) -> dict[str, Any]:
    """Gate loosening of ``work`` against ``ref``; loosened (fail closed) when setup broke ``work``'s git metadata
    (e.g. deleted or re-initialised ``.git``) or permissions so ``ref`` can no longer be compared. The exception text
    names the temp worktree path, so it is never surfaced."""
    try:
        loosening = facade().detect_harness_gate_loosening(work, ref)
    except (ValueError, OSError):
        why = (f"Gate loosening: could not compare {HARNESS_DIR_NAME}/ against {ref} after setup_command broke git "
               f"metadata or made {HARNESS_DIR_NAME}/ unreadable")
        return {"checked": False, "loosened": True, "findings": [public_error(why, hidden)]}
    return _gate(loosening, _removed_harness_files(work, ref), hidden)


def _tamper_gate(work: Path, refs: tuple[str, ...], hidden: tuple[str, ...]) -> dict[str, Any]:
    """Strictly read-only gate loosening of the setup-tampered ``work`` against each of ``refs`` (the base, and the
    target commit so setup-only removals of gates the target added are named too), merged without duplicates."""
    gates = [_ref_tamper_gate(work, ref, hidden) for ref in dict.fromkeys(refs)]
    return {"checked": any(g["checked"] for g in gates), "loosened": any(g["loosened"] for g in gates),
            "findings": list(dict.fromkeys(f for g in gates for f in g["findings"]))}


def _setup_failed(result: dict[str, Any], whys: list[str], hidden: tuple[str, ...], gate: dict[str, Any]
                  ) -> dict[str, Any]:
    """Fail closed before Doctor, hooks and CQS, still reporting what setup loosened (read-only)."""
    result["local_layer_a"] = {"status": "fail", "ran": True, "ok": False, **dict.fromkeys(_HARNESS_FLAG_KEYS, False)}
    result["formal_spec"] = {**result["formal_spec"], "status": "fail", "in_sync": False}
    result["gate_loosening"] = gate
    result["public_errors"] = [*(public_error(why, hidden) for why in whys),
                               *(gate["findings"] if gate["loosened"] else [])]
    return result


def _run_in_worktree(root: Path, work: Path, sha: str, base_ref: str,
                     scenario_info: tuple[Optional[list[dict[str, Any]]], tuple[str, ...]],
                     common_check: CommonDirCheck, progress_cb: Optional[ProgressCallback] = None) -> dict[str, Any]:
    scenarios, hidden = scenario_info
    info = discover_harness(work)
    result = _base_result(harness_present=bool(info.get("present")), scenarios=scenarios)
    result.update(ran=True, changed_files=_changed_files(root, base_ref, sha), pure_core_globs=_pure_core_globs(info))
    plan = _setup_plan(info)
    if plan is not None:  # before Doctor, hooks, CQS and gate loosening, so they all see the prepared worktree
        result["setup"], whys = _run_setup(work, sha, plan, common_check)
        if whys:
            return _setup_failed(result, whys, hidden, _tamper_gate(work, (base_ref, sha), hidden))
    flags: dict[str, bool] = {}
    if info.get("mode") != "absent":
        harness = _harness_result(work, base_ref, hidden, progress_cb)
        flags = harness.pop("flags")
        result.update(harness)
    else:
        result.update(_absent_harness_result(work, base_ref, hidden))
    ok = all(flags.values()) and not result["public_errors"]
    status = "skipped" if not flags and not result["public_errors"] else "pass" if ok else "fail"
    result["local_layer_a"] = {"status": status, "ran": True, "ok": ok, **flags}
    return result


def run_phase_3a_local(
    repo_spec: str,
    *,
    head_sha: Optional[str] = None,
    base_ref: Optional[str] = None,
    holdout_dir: Optional[str | Path] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    unit: Optional[str] = None,
    progress_cb: Optional[ProgressCallback] = None,
) -> dict[str, Any]:
    """Phase 3a local checks of exactly ``head_sha`` in a throwaway detached worktree of the registered checkout.

    The worktree is always removed (a failed cleanup fails closed); the registered checkout's files are never
    touched, and its shared git common-dir (`config`, `info/`, `hooks/`) is snapshotted before any repository command
    runs and restored (failing closed) when setup, Doctor, a hook or CQS mutated it. With a `.factonio/` harness: `check_harness` with Doctor, every hook, CQS, formal specs and gate
    loosening against ``base_ref``; without one, only gate loosening against ``base_ref`` (so a harness removed since
    the base fails closed). In a git checkout an unset or unresolvable ``base_ref`` always fails closed, before any
    harness-presence branch, so a missing ref or failed fetch can never skip the comparison. Nothing in
    ``holdout_dir`` is ever executed: it is only listed read-only into opaque ``scenario-NN`` prose labels (``None``
    when unclassifiable, which requires Behavior Check). Returns `formal_verification.build_deterministic_verify_evidence`
    keyword fields; ``public_errors`` never name hidden scenarios. In a git checkout a missing ``head_sha``, an
    unavailable commit or a failed ``git worktree add`` always fails closed. Only a non-git checkout cannot be pinned:
    ``skipped`` without a harness, else ``fail``. ``unit`` (validated first, before any repo, git or disk access) scopes
    the inventory to ``holdout_dir/<unit>/`` via `resolve_holdout_scope`.
    ``progress_cb`` (optional, best effort) receives the public per-hook progress events of `run_harness_hooks`; a run
    that checked out the commit records its monotonic wall ``duration_s`` on ``local_layer_a``.
    """
    clean_unit = optional_unit_slug(unit)
    validate_timeout(timeout)
    root: Path = resolve_repo(repo_spec)["path"]
    scenario_info = _scenarios(holdout_dir, unit=clean_unit)
    scenarios = scenario_info[0]
    is_git = _git_toplevel(root)
    if head_sha is None:
        why = "head_sha is required to pin Phase 3a to an exact commit"
        return (_pin_failure if is_git else _unpinned_result)(root, scenarios, why)
    sha = validate_full_sha(head_sha, "head_sha")
    if not is_git:
        return _unpinned_result(root, scenarios, "the registered checkout is not a git repository")
    if not _commit_available(root, sha):
        return _pin_failure(root, scenarios, f"commit {sha[:12]} is not available in the checkout")
    if base_ref is None or not _ref_resolves(root, base_ref):
        why = (f"base_unresolved: base ref {base_ref or '(none)'!r} cannot be resolved in the checkout, so gate "
               f"loosening cannot be checked against the base; Phase 3a fails closed")
        return _pin_failure(root, scenarios, why)
    started = time.monotonic()
    tmp, wt, added = _add_worktree(root, sha)
    if not added:
        rolled_back = _remove_worktree(root, tmp, wt)
        why = f"could not check out {sha[:12]} in a detached worktree"
        return _pin_failure(root, scenarios, why if rolled_back else f"{why}; partial worktree cleanup failed")
    worktree_paths = _worktree_paths(tmp, wt)
    guard: Optional[_CommonDirGuard] = None
    try:
        guard = _CommonDirGuard.take(root)
        result = (_run_in_worktree(root, wt, sha, base_ref, scenario_info, guard.check, progress_cb) if guard
                  else _pin_failure(root, scenarios, _COMMON_DIR_SNAPSHOT_ERROR))
    finally:
        late = guard.check(_LATE_COMMON_DIR_SOURCE) if guard else None
        cleaned = _remove_worktree(root, tmp, wt)
    result["local_layer_a"]["duration_s"] = round(time.monotonic() - started, 3)
    for why in ([late] if late else []) + ([] if cleaned else ["Phase 3a worktree cleanup failed."]):
        result["public_errors"].append(why)
        result["local_layer_a"].update(status="fail", ok=False)
    return _scrub_worktree_paths(result, worktree_paths)


def _worktree_paths(tmp: Path, wt: Path) -> tuple[str, ...]:
    """Every spelling of the throwaway worktree's location (taken before any command could break it)."""
    return tuple(dict.fromkeys([str(wt), str(tmp), os.path.realpath(wt), os.path.realpath(tmp), tmp.name]))


def _scrub_worktree_paths(result: dict[str, Any], paths: tuple[str, ...]) -> dict[str, Any]:
    """No temp worktree path in ``public_errors``, ``gate_loosening.findings`` or ``formal_spec.errors``."""
    for holder, key in ((result, "public_errors"), (result["gate_loosening"], "findings"),
                        (result["formal_spec"], "errors")):
        holder[key] = [scrub_worktree_paths(str(text), paths) for text in holder.get(key) or []]
    return result
