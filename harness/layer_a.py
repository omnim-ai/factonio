"""Black-box Layer A: run hidden scenario scripts against the built artifact behind the information barrier."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from ..formal_verification import classify_holdout_script
from ..vocabulary import redact_holdout_text
from .check import check_harness
from .runtime import (
    facade,
    is_git_repo_path,
    is_real_file_under,
    make_tree_writable,
    path_fingerprint,
    resolve_repo,
)
from .schema import (
    BAD_SCENARIO_ENTRIES_ERROR,
    DEFAULT_HOOK_TIMEOUT,
    is_ignored_scenario_dir,
    optional_unit_slug,
    resolve_unit_scenario_scope,
    validate_timeout,
)


LAYER_A_MAX_ENTRIES = 200
SCRIPT_ARGV: dict[str, Callable[[Path], list[str]]] = {
    "python": lambda script: [sys.executable, str(script)],
    "node": lambda script: ["node", str(script)],
}


def validate_scenario_dir(holdout_dir: Any) -> Path:
    """The resolved scenario directory; ``ValueError`` (never naming the path) unless it is a real directory."""
    if isinstance(holdout_dir, bool) or not isinstance(holdout_dir, (str, os.PathLike)) or not str(holdout_dir).strip():
        raise ValueError("run-layer-a requires a non-empty scenario directory path")
    raw = Path(holdout_dir).expanduser()
    if raw.is_symlink() or not raw.is_dir():
        raise ValueError("the scenario directory must be an existing real directory (not a symlink or a file)")
    return raw.resolve()


def scenario_entry_kind(path: str) -> str:
    """``dir``, ``file`` (a regular file the OS lets us read, prose included) or ``bad``."""
    try:
        mode = os.lstat(path).st_mode
        if stat.S_ISDIR(mode):
            return "dir"
        if not stat.S_ISREG(mode):
            return "bad"
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            os.read(fd, 1)
        finally:
            os.close(fd)
    except OSError:
        return "bad"
    return "file"


def _listable_entry_kind(path: str) -> str:
    """`scenario_entry_kind`, except a directory that cannot be opened and listed (symlinks never followed) is ``bad``."""
    kind = scenario_entry_kind(path)
    if kind != "dir":
        return kind
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.listdir(fd)
        finally:
            os.close(fd)
    except OSError:
        return "bad"
    return "dir"


def _immediate_kinds(root: Path) -> Optional[dict[str, str]]:
    """`_listable_entry_kind` of every immediate entry of ``root`` (no symlink followed); ``None`` if unlistable."""
    try:
        names = os.listdir(root)
    except OSError:
        return None
    return {n: _listable_entry_kind(os.path.join(root, n)) for n in sorted(names)}


def _unit_dir(root: Path, scope: dict[str, Any]) -> dict[str, Any]:
    """``scoped_dir`` for a resolved scope; a unit directory resolving outside ``root`` fails closed."""
    if scope["mode"] in ("all", "flat"):
        return {**scope, "scoped_dir": root}
    candidate = (root / scope["subdir"]).resolve() if scope["mode"] == "unit" else None
    if candidate is not None and candidate.is_relative_to(root) and candidate != root:
        return {**scope, "scoped_dir": candidate}
    errors = scope["errors"] or [f"1 {BAD_SCENARIO_ENTRIES_ERROR}"]
    return {**scope, "mode": "missing" if scope["mode"] == "missing" else "bad", "subdir": None,
            "scoped_dir": None, "errors": errors}


def resolve_holdout_scope(holdout_dir: str | Path, *, unit: Optional[str] = None) -> dict[str, Any]:
    """``{root, scoped_dir, unit, mode, subdir, errors}`` for one run over ``holdout_dir`` (`resolve_unit_scenario_scope`).

    ``unit`` is validated before the disk is touched; only the immediate entries are inspected and no symlink is
    followed. ``scoped_dir`` is the directory to run (``root`` itself, or ``root/<unit>``), or ``None`` when the run
    must fail closed with the barrier-safe ``errors``. Read-only. ``ValueError`` on an invalid unit or directory.
    """
    clean = optional_unit_slug(unit)
    root = validate_scenario_dir(holdout_dir)
    if clean is None:
        return {"root": root, **_unit_dir(root, resolve_unit_scenario_scope(None, ()))}
    kinds = _immediate_kinds(root)
    bad = 1 if kinds is None else sum(1 for k in kinds.values() if k == "bad")
    kinds = kinds or {}
    scope = resolve_unit_scenario_scope(clean, [n for n, k in kinds.items() if k == "dir"],
                                        unit_entry_kind=kinds.get(clean), top_bad_count=bad)
    return {"root": root, **_unit_dir(root, scope)}


def walk_scenarios(top: Path) -> tuple[list[str], list[str]]:
    """Sorted relative POSIX paths of the regular files under ``top`` (no symlinks followed, at most
    `LAYER_A_MAX_ENTRIES` entries) and barrier-safe errors for symlinks, special or unreadable entries."""
    files: list[str] = []
    errors: list[str] = []
    walk_errors: list[OSError] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(top, onerror=walk_errors.append, followlinks=False):
        dirnames.sort()
        sub = os.path.relpath(dirpath, top).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > LAYER_A_MAX_ENTRIES:
            return files, [*errors, f"scenario directory exceeds {LAYER_A_MAX_ENTRIES} entries"]
        kinds = {n: scenario_entry_kind(os.path.join(dirpath, n)) for n in [*dirnames, *filenames]}
        bad = sum(1 for kind in kinds.values() if kind == "bad")
        if bad:
            errors.append(f"{bad} {BAD_SCENARIO_ENTRIES_ERROR}")
        # `kinds` was checked first, so a symlink named like a cache directory still fails closed above.
        dirnames[:] = [d for d in dirnames if kinds[d] == "dir" and not is_ignored_scenario_dir(d)]
        files.extend(prefix + n for n in sorted(filenames) if kinds[n] == "file")
    if walk_errors:
        errors.append(f"{len(walk_errors)} scenario directory(ies) could not be listed")
    return sorted(files), errors


def classify_scenarios(top: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Every scenario file as ``{name, executable, rel, runner}``; ``name`` is an opaque ``scenario-NN``."""
    files, errors = walk_scenarios(top)
    scenarios = []
    for idx, rel in enumerate(files, 1):
        runner = classify_holdout_script(rel)
        scenarios.append({"name": f"scenario-{idx:02d}", "executable": runner is not None, "rel": rel,
                          "runner": runner})
    return scenarios, errors


def run_scenario_script(scenario: dict[str, Any], top: Path, root: Path, timeout: int,
                         env: dict[str, str]) -> Optional[str]:
    """Run one executable scenario (``shell=False``) from the repo root; a barrier-safe error or ``None``."""
    name, rel = scenario["name"], scenario["rel"]
    script = top / rel
    if not is_real_file_under(top, rel) or not script.resolve().is_relative_to(top):
        return f"{name} is not a regular file inside the scenario directory"
    res = facade()._run_command(SCRIPT_ARGV[scenario["runner"]](script), root, timeout, env)
    if res["ok"]:
        return None
    return f"{name} timed out after {timeout}s" if res["timed_out"] else f"{name} failed (exit {res['exit_code']})"


MAX_LAYER_A_SCAN = 10_000


def layer_a_scan_roots(root: Path, is_git: bool) -> Optional[list[tuple[Path, frozenset[str]]]]:
    """``(top, skipped_dirs)`` walks: ``root`` (its ``.git`` included) plus, for a linked worktree, its whole git
    dir and the whole shared common dir (objects, refs, config, hooks, ...) except the sibling ``worktrees/``
    metadata; ``None`` when git cannot resolve them (fail closed)."""
    if not (is_git and (root / ".git").is_file()):
        return [(root, frozenset())]
    procs = [facade()._git_ro(root, ["rev-parse", "--path-format=absolute", flag]) for flag in ("--git-dir", "--git-common-dir")]
    if any(p.returncode != 0 or not p.stdout.strip() for p in procs):
        return None
    git_dir, common = (Path(p.stdout.strip()) for p in procs)
    return [(root, frozenset()), (git_dir, frozenset()), (common, frozenset({str(common / "worktrees")}))]


def layer_a_walk(top: Path, entries: dict[str, tuple[Any, ...]], skip: frozenset[str] = frozenset()) -> bool:
    """Fingerprint ``top`` and every directory, file and symlink beneath it (no symlink followed, ignored files
    included, ``skip`` directories pruned unread) into ``entries``; False past `_MAX_LAYER_A_SCAN` entries or when a
    directory cannot be listed."""
    entries[str(top)] = path_fingerprint(top)
    if entries[str(top)][0] != "dir":
        return True
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(top, onerror=walk_errors.append, followlinks=False):
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) not in skip]
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            entries[path] = path_fingerprint(Path(path))
        if len(entries) > facade()._MAX_LAYER_A_SCAN:
            return False
    return not walk_errors


def snapshot_layer_a_state(root: Path, is_git: bool) -> dict[str, Any]:
    """Read-only full-tree snapshot for Layer A: every path under ``root`` (``.gitignore``d files and ``.git/``
    included) and linked-worktree git metadata; ``truncated`` when bounded out, unresolvable or unreadable."""
    tops = layer_a_scan_roots(root, is_git)
    entries: dict[str, tuple[Any, ...]] = {}
    complete = tops is not None and all(layer_a_walk(top, entries, skip) for top, skip in tops)
    unreadable = any(fp[0] == "error" for fp in entries.values())
    return {"entries": entries, "truncated": not complete or unreadable}


def remove_temp_dir(tmp_dir: Path) -> bool:
    """Remove a scenario ``TMPDIR`` after restoring owner ``rwx`` on it and every real directory below it (a
    symlink or file put in its place is unlinked, never followed); True only when nothing is left."""
    try:
        if tmp_dir.is_symlink() or not tmp_dir.is_dir():
            os.unlink(tmp_dir)
        else:
            make_tree_writable(tmp_dir)
            facade().shutil.rmtree(tmp_dir)
    except OSError:
        pass
    return not os.path.lexists(tmp_dir)


def run_scenario_scripts(root: Path, top: Path, scripts: list[dict[str, Any]], timeout: int) -> dict[str, Any]:
    """Run every executable scenario between two full-tree snapshots in an isolated, always-removed ``TMPDIR``."""
    is_git = is_git_repo_path(root)
    before = snapshot_layer_a_state(root, is_git)
    tmp_dir = Path(tempfile.mkdtemp(prefix="factonio-layer-a-"))
    try:
        env = {**os.environ, "TMPDIR": str(tmp_dir), "TEMP": str(tmp_dir), "TMP": str(tmp_dir),
               "PYTHONDONTWRITEBYTECODE": "1"}
        errors = [err for err in (run_scenario_script(s, top, root, timeout, env) for s in scripts) if err]
    finally:
        cleaned = remove_temp_dir(tmp_dir)
    after = snapshot_layer_a_state(root, is_git)
    tree_same = not before["truncated"] and not after["truncated"] and before["entries"] == after["entries"]
    passed = len(scripts) - len(errors)
    if not cleaned:
        errors.append("Temporary directory cleanup failed.")
    if not tree_same:
        errors.append("the repository changed while scenario scripts ran, or its state could not be verified")
    repo_clean = cleaned and tree_same
    return {"run": len(scripts), "passed": passed, "repo_clean": repo_clean, "errors": errors}


def harness_flags(chk: dict[str, Any]) -> dict[str, bool]:
    formal = chk.get("formal_invariants") or {}
    in_sync = not chk.get("manifest_errors") and not any(
        formal.get(key) for key in ("stale_formal_specs", "dead_cover_globs", "unresolved_sync_commits", "errors"))
    return {
        "harness_valid": bool(chk.get("valid")),
        "doctor_ok": bool((chk.get("doctor") or {}).get("ok")),
        "hooks_ok": bool((chk.get("hook_results") or {}).get("ok")),
        "cqs_ok": bool((chk.get("cqs_results") or {}).get("ok")),
        "formal_specs_in_sync": bool(in_sync),
    }


def hook_evidence(chk: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(required_hooks, hook_results)`` fast-path evidence from a `check_harness` result."""
    required = [{"name": h["name"], "kind": h["kind"], "optional": False} for h in (chk.get("hooks") or [])
                if isinstance(h, dict) and not h.get("optional", False) and h.get("name") and h.get("kind")]
    results = [{"name": r["name"], "ok": bool(r.get("ok"))}
               for r in ((chk.get("hook_results") or {}).get("results") or [])
               if isinstance(r, dict) and not r.get("optional", False) and r.get("name")]
    return required, results


def public_error(text: str, hidden: tuple[str, ...]) -> str:
    for secret in hidden:
        text = text.replace(secret, "[scenario-dir]")
    return redact_holdout_text(text)


def run_blackbox_layer_a(
    repo_spec: str,
    *,
    holdout_dir: str | Path,
    base_ref: Optional[str] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    unit: Optional[str] = None,
) -> dict[str, Any]:
    """Deterministic, zero-LLM Black-Box Layer A: `check_harness` (Doctor, hooks, CQS, ``base_ref`` gates) plus
    every executable scenario script in ``holdout_dir`` (``.py`` via ``sys.executable``, ``.js`` / ``.mjs`` /
    ``.cjs`` via ``node``; ``shell=False``, bounded ``timeout``, isolated ``TMPDIR``, no bytecode) with the repo
    snapshot before and after (any change fails closed).

    ``unit`` scopes the run with `resolve_holdout_scope`: only ``holdout_dir/<unit>/`` when it exists, the flat
    directory when it has no unit directories, and otherwise zero scripts and a fail-closed ``unit_scenarios_missing``
    error; the result then carries ``unit`` (omitted when unscoped, keeping the legacy key set).

    The receipt is barrier-safe: scenarios are opaque ``scenario-NN`` names with an ``executable`` flag, and no
    path, file name, script output or scenario prose reaches any field. ``layer_a_result`` (no holdout-named
    keys) and ``holdout_scenarios`` / ``required_hooks`` / ``hook_results`` / ``formal_specs_in_sync`` are the
    `spawn_verification_pair(fast_path=...)` evidence. ``ValueError`` on an invalid timeout, unit or directory."""
    timeout = validate_timeout(timeout)
    clean_unit = optional_unit_slug(unit)
    target = resolve_repo(repo_spec)
    scope = resolve_holdout_scope(holdout_dir, unit=clean_unit)
    top: Optional[Path] = scope["scoped_dir"]
    hidden = tuple(dict.fromkeys([str(scope["root"]), *([str(top)] if top else []),
                                  str(Path(holdout_dir).expanduser()), str(holdout_dir)]))
    scenarios, discovery_errors = classify_scenarios(top) if top is not None else ([], list(scope["errors"]))
    chk = check_harness(repo_spec, run_doctor=True, run_hooks=True, run_cqs=True, base_ref=base_ref)
    flags = harness_flags(chk)
    scripts: dict[str, Any] = {"run": 0, "passed": 0, "repo_clean": True, "errors": []}
    if top is not None:
        scripts = run_scenario_scripts(target["path"], top, [s for s in scenarios if s["executable"]], timeout)
    executable_ok = top is not None and not discovery_errors and not scripts["errors"]
    ok = all(flags.values()) and executable_ok
    required_hooks, hook_results = hook_evidence(chk)
    errors = [*(public_error(str(e), hidden) for e in chk.get("errors") or []), *discovery_errors, *scripts["errors"]]
    return {
        "ok": ok,
        "ran": True,
        "repo": target["repo"],
        **{k: flags[k] for k in ("doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync")},
        "executable_holdouts_ok": executable_ok,
        "required_hooks": required_hooks,
        "hook_results": hook_results,
        "layer_a_result": {
            "ran": True, "ok": ok, **flags, "scripts_ok": executable_ok, "repo_clean": scripts["repo_clean"],
            "scripts_run": scripts["run"], "scripts_passed": scripts["passed"],
        },
        "holdout_scenarios": [{"name": s["name"], "executable": s["executable"]} for s in scenarios],
        "errors": errors,
        **({} if clean_unit is None else {"unit": clean_unit}),
    }
