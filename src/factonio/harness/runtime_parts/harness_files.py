"""Reads of the `.factonio/` harness files and checkout manifests (`verify.md`, `harness.json`), the
read-only harness summary, and the setup-mutation messages naming what setup changed.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..markdown import effective_hooks_and_phases, md_v5_key_errors, split_sections
from ..schema import (
    HARNESS_DIR_NAME, HARNESS_JSON_NAME, HOOK_KINDS, MAX_FILE_BYTES, MAX_OUTPUT_CHARS, REQUIRED_SECTIONS,
    SUPPORTED_HARNESS_SCHEMA_VERSIONS, VERIFY_MD_NAME, hook_report_version_errors, is_str_list,
    DuplicateHookKeyError, reject_duplicate_hook_keys, schema_deprecation_error, validate_hooks, validate_manifest,
    validate_sensitivity_probes, sanitize_mutation_paths, setup_command_errors, version_key_errors,
)
from .fs_primitives import ABSENT_ERRNOS, path_is_file, read_confined_file
from .git_repo import verify_md_hook_errors


def read_text(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def tail(text: Optional[str], limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


def harness_paths(repo_path: Path) -> tuple[Path, Path, Path]:
    hdir = repo_path / HARNESS_DIR_NAME
    return hdir, hdir / VERIFY_MD_NAME, hdir / HARNESS_JSON_NAME


def load_json(path: Path, *, strict_batch: bool = False) -> dict[str, Any]:
    """The JSON object at ``path`` (``{}`` when absent, unreadable, malformed or not an object). ``strict_batch`` (a
    harness.json) raises `DuplicateHookKeyError` on a repeated hook ``batch`` / ``resources`` or claimed resource name
    instead of reading it last-wins."""
    if not path_is_file(path):
        return {}
    try:
        data = json.loads(read_text(path), object_pairs_hook=reject_duplicate_hook_keys if strict_batch else None)
    except DuplicateHookKeyError:
        raise
    except (ValueError, OSError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


SETUP_MUTATION_ERROR = (f"setup modified tracked files, the git index, HEAD, a git ref or other git metadata, or "
                        f"{HARNESS_DIR_NAME}/ (setup must only add untracked or ignored files such as dependencies)")


# Every setup run's env defaults (an argv ``env KEY=...`` prefix or a manifest ``cache_env`` entry overrides them):
# Husky's ``prepare`` script would otherwise write ``core.hooksPath`` into the checkout's git config.
SETUP_ENV_DEFAULTS: dict[str, str] = {"HUSKY": "0"}


def _index_records(listing: str) -> Optional[dict[str, tuple[str, ...]]]:
    """The `git ls-files -s -v -z` ``listing`` records (``<tag> <mode> <oid> <stage>``) by path, or None when a
    record is unparsable."""
    out: dict[str, list[str]] = {}
    for record in listing.split("\0"):
        meta, sep, path = record.partition("\t")
        if record and not (sep and path):
            return None
        if record:
            out.setdefault(path, []).append(meta)
    return {path: tuple(sorted(meta)) for path, meta in out.items()}


def _changed_keys(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return [k for k in sorted(before.keys() | after.keys()) if before.get(k, ()) != after.get(k, ())]


def setup_state_changes(before: tuple[Any, ...], after: tuple[Any, ...],
                        git_dir_labels: Sequence[str] = (".git",)) -> list[str]:
    """What differs between two `setup_state_snapshot` tuples, as repo-relative names: ``.factonio/<rel>``, ``HEAD``
    (commit or attached ref), ``<path> (index)`` (``git index`` when a listing is unparsable), tracked file paths,
    ``refs/...`` and git-meta ``<git_dir_labels[idx]>/<rel>`` (``.git`` for an index past the labels)."""
    changes = [f"{HARNESS_DIR_NAME}/{rel}" if rel else HARNESS_DIR_NAME
               for rel in _changed_keys(before[0] or {}, after[0] or {})]
    if len(before) < 7 or len(after) < 7:
        return changes
    if (before[1], before[6]) != (after[1], after[6]):
        changes.append("HEAD")
    if before[2] != after[2]:
        old, new = _index_records(before[2]), _index_records(after[2])
        paths = [f"{p} (index)" for p in _changed_keys(old, new)] if old is not None and new is not None else []
        changes.extend(paths or ["git index"])
    changes.extend(_changed_keys(before[3], after[3]))
    refs = [{line.split("\0", 1)[0]: line for line in snap[5].splitlines() if line} for snap in (before, after)]
    changes.extend(_changed_keys(*refs))
    for key in _changed_keys(before[4], after[4]):
        idx, _, rel = key.partition(":")
        label = git_dir_labels[int(idx)] if idx.isdigit() and int(idx) < len(git_dir_labels) else ".git"
        changes.append(f"{label}/{rel}")
    return changes


def setup_mutation_message(changes: Sequence[str]) -> str:
    """`SETUP_MUTATION_ERROR` followed by the sorted, deduplicated, capped and sanitized `sanitize_mutation_paths` of
    ``changes`` (the bare constant when there are none)."""
    return f"{SETUP_MUTATION_ERROR}: {sanitize_mutation_paths(changes)}" if changes else SETUP_MUTATION_ERROR


UNREADABLE_HARNESS_ERROR = (f"{HARNESS_DIR_NAME}/ harness files are unreadable (permission or I/O error, a symlink or a "
                            "non-regular file)")


UNREADABLE_MANIFEST_ERROR = (f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME} is unreadable (permission or I/O error, a symlink or a "
                             "non-regular file)")


def _stat_regular(path: Path) -> tuple[bool, bool]:
    """``(is_regular_file, unreadable)`` via `os.lstat` (never following a symlink), identically on Python 3.11-3.14:
    a missing path or ancestor is absent; a symlink, directory or special file, or any other `OSError` (e.g.
    ``EACCES``), is unreadable (fail closed)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        return False, exc.errno not in ABSENT_ERRNOS
    return (True, False) if stat.S_ISREG(mode) else (False, True)


def harness_dir_bad(hdir: Path) -> bool:
    """True when ``hdir`` exists but is not a real directory (e.g. a symlink out of the repository) or cannot be
    `lstat`-ed; a missing ``hdir`` is fine (no harness)."""
    try:
        return not stat.S_ISDIR(os.lstat(hdir).st_mode)
    except OSError as exc:
        return exc.errno not in ABSENT_ERRNOS


def read_harness_file(root: Path, name: str) -> Optional[str]:
    """Up to `MAX_FILE_BYTES` of the regular file `.factonio/<name>` below ``root`` decoded as UTF-8 (read through
    `read_confined_file`'s pinned ``O_DIRECTORY | O_NOFOLLOW`` descriptor walk, so neither ``.factonio`` nor the leaf
    can be swapped for a symlink between check and read), or None when that read raises `OSError`."""
    try:
        data = read_confined_file(root, f"{HARNESS_DIR_NAME}/{name}", MAX_FILE_BYTES)
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def _load_manifest(text: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    try:
        loaded = json.loads(text, object_pairs_hook=reject_duplicate_hook_keys)
    except (ValueError, RecursionError) as exc:
        return None, f"harness.json is not valid JSON: {exc}"
    if isinstance(loaded, dict):
        return loaded, None
    return None, "harness.json must contain a JSON object"


def _harness_tree_unreadable(hdir: Path) -> bool:
    """True when ``hdir`` (a real `.factonio/` directory) or any real directory below it cannot be listed or searched
    (e.g. ``chmod 000`` / ``chmod 400`` on ``.factonio/formal``, even when empty). Symlinks are never followed; a
    missing ``hdir`` is not unreadable."""
    try:
        if not stat.S_ISDIR(os.lstat(hdir).st_mode):
            return False
    except OSError as exc:
        return exc.errno not in ABSENT_ERRNOS
    errors: list[OSError] = []
    for dirpath, _, _ in os.walk(hdir, onerror=errors.append, followlinks=False):
        try:
            os.stat(os.path.join(dirpath, "."))
        except OSError as exc:
            errors.append(exc)
    return any(exc.errno not in ABSENT_ERRNOS for exc in errors)


def _read_harness_files(root: Path, hdir: Path, verify_md: Path, harness_json: Path,
                        is_dir_bad: Callable[[Path], bool]) -> dict[str, Any]:
    """Permission-safe stat and read of both harness files: ``has_md`` / ``has_json`` / ``md_text`` / ``manifest`` /
    ``manifest_error`` / ``unreadable`` (any stat or read `OSError`, or an unlistable / unsearchable directory under
    ``hdir``, reported with a relative, path-free error)."""
    dir_bad = is_dir_bad(hdir)
    has_md, md_bad = (False, True) if dir_bad else _stat_regular(verify_md)
    has_json, json_bad = (False, dir_bad) if dir_bad else _stat_regular(harness_json)
    md_text = read_harness_file(root, VERIFY_MD_NAME) if has_md else ""
    json_text = read_harness_file(root, HARNESS_JSON_NAME) if has_json else None
    md_bad = md_bad or md_text is None or _harness_tree_unreadable(hdir)
    json_bad = json_bad or (has_json and json_text is None)
    manifest, manifest_error = _load_manifest(json_text) if json_text is not None else (None, None)
    if md_bad or json_bad:
        manifest = None
        manifest_error = UNREADABLE_MANIFEST_ERROR if not md_bad else UNREADABLE_HARNESS_ERROR
    return {"has_md": has_md, "has_json": has_json, "md_text": md_text or "", "manifest": manifest,
            "manifest_error": manifest_error, "unreadable": md_bad or json_bad}


def discover_harness_dir(repo_path: str | Path,
                         is_dir_bad: Callable[[Path], bool] = harness_dir_bad) -> dict[str, Any]:
    """`discover_harness` with ``is_dir_bad`` checking `.factonio/` itself (the `runtime` facade passes its own
    `_harness_dir_bad`, so patching that name there still reaches its discovery)."""
    root = Path(repo_path).expanduser()
    hdir, verify_md, harness_json = harness_paths(root)
    files = _read_harness_files(root, hdir, verify_md, harness_json, is_dir_bad)
    has_md, has_json, manifest = files["has_md"], files["has_json"], files["manifest"]
    sections_map = split_sections(files["md_text"]) if has_md else {}
    hooks, phases = effective_hooks_and_phases(manifest, sections_map if has_md else None)
    return {
        "present": has_md,
        "schema_error": schema_deprecation_error(manifest, hooks),
        "mode": "full" if (has_md and has_json) else ("verify_md_only" if has_md else ("json_only" if has_json else "absent")),
        "harness_dir": str(hdir),
        "verify_md": str(verify_md) if has_md else None,
        "harness_json": str(harness_json) if has_json else None,
        "sections": list(sections_map),
        "missing_sections": [s for s in REQUIRED_SECTIONS if s not in sections_map] if has_md else list(REQUIRED_SECTIONS),
        "manifest": manifest,
        "verify_md_text": files["md_text"] if has_md else None,
        "manifest_error": files["manifest_error"],
        "unreadable": files["unreadable"],
        "phases": phases,
        "hooks": hooks,
        # verify.md hook lines declaring `batch` (schedules live only in harness.json); `verify_md_hook_errors` and
        # `harness_plan_errors` refuse them whichever file the hooks come from
        "md_v5_key_errors": md_v5_key_errors(sections_map.get("Hooks", "")),
        "sensitivity_probes": discovered_probes(manifest),
    }


def discovered_probes(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The manifest's valid `sensitivity_probes` (``[]`` when absent or invalid: `check` reports the error)."""
    try:
        return validate_sensitivity_probes((manifest or {}).get("sensitivity_probes"))
    except ValueError:
        return []


def summarize_harness_readonly(repo_path: Optional[str | Path]) -> dict[str, Any]:
    """Dashboard-safe `.factonio/` summary from direct file reads only.

    Runs no subprocess, git command, Doctor check or hook. A missing or non-directory path reads as
    absent; malformed `harness.json` (invalid JSON, non-object, a schema_version other than 2, 3 or 4, non-list
    or non-object hooks, an invalid ``setup_command`` / ``setup_timeout`` or schema-v3 field, a v3-only key on v2)
    or a deprecated/unknown hook kind sets ``has_manifest_error`` instead of raising. No setup ever runs here.
    """
    summary: dict[str, Any] = {
        "present": False,
        "mode": "absent",
        "required_hooks": 0,
        "optional_hooks": 0,
        "invariant_hooks": 0,
        "formal_spec_hooks": 0,
        "visual_diff_hooks": 0,
        "frozen_visual_hooks": 0,
        "has_manifest_error": False,
    }
    if not repo_path or not str(repo_path).strip():
        return summary
    try:
        root = Path(repo_path).expanduser()
        if not root.is_dir():
            return summary
        info = discover_harness_dir(root)
    except (OSError, ValueError):
        return {**summary, "has_manifest_error": True}
    manifest = info.get("manifest")
    # An omitted "hooks" key is valid; an explicit null (or any non-list) is a schema error.
    raw_hooks = manifest.get("hooks", []) if isinstance(manifest, dict) else []
    error = bool(info.get("manifest_error")) or (
        isinstance(manifest, dict)
        and (
            type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") not in SUPPORTED_HARNESS_SCHEMA_VERSIONS
            or not isinstance(raw_hooks, list)
            or not all(isinstance(h, dict) for h in raw_hooks)
        )
    )
    hooks = [h for h in info.get("hooks") or [] if isinstance(h, dict)]
    error = error or any("kind" in h and h["kind"] not in HOOK_KINDS for h in hooks)
    error = error or (isinstance(manifest, dict) and bool(setup_command_errors(manifest) or version_key_errors(manifest)))
    formal = sum(1 for h in hooks if h.get("kind") == "formal_spec")
    visual = [h for h in hooks if h.get("kind") == "visual_diff"]
    summary.update({
        "present": bool(info.get("present")),
        "mode": str(info.get("mode") or "absent"),
        "required_hooks": sum(1 for h in hooks if h.get("optional") is not True),
        "optional_hooks": sum(1 for h in hooks if h.get("optional") is True),
        # `invariant_hooks` is the Desktop UI's field for formal-model hooks: in schema v2 it counts `formal_spec`.
        "invariant_hooks": formal,
        "formal_spec_hooks": formal,
        "visual_diff_hooks": len(visual),
        "frozen_visual_hooks": sum(
            1 for h in visual if is_str_list(h.get("baseline_paths"), non_empty_items=True) and h["baseline_paths"] and h.get("frozen_baseline") is not False
        ),
        "has_manifest_error": bool(error),
    })
    return summary


def harness_plan_errors(info: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """The complete-plan preflight of a `discover_harness_dir` result ``info`` that Check (so Mechanical Checks),
    Mechanical Verification, audit and init share before anything runs or is written: ``(harness.json errors,
    verify.md hook errors)``. It judges the ORIGINAL declaration, never discovery's tolerant projection: a corrupt
    harness.json, `validate_manifest` (a JSON-string ``hooks`` list decoded duplicate-aware, the whole batch schedule
    included) and `verify_md_hook_errors`; when those pass, the hook runner's own `hook_plan_errors` must pass too, so
    no entry point is more permissive than the runner."""
    manifest = info.get("manifest")
    if info.get("manifest_error"):
        manifest_errors = [str(info["manifest_error"])]
    else:
        manifest_errors = validate_manifest(manifest) if isinstance(manifest, dict) else []
    md_errors = verify_md_hook_errors(dict(info))
    return manifest_errors, md_errors if manifest_errors or md_errors else hook_plan_errors(info)


def hook_plan_errors(info: Mapping[str, Any]) -> list[str]:
    """Errors of the complete ORIGINAL hook plan of a `discover_harness_dir` result ``info``: every verify.md
    ``batch`` key, then the effective declaration (harness.json's raw ``hooks``, a JSON-string list decoded
    duplicate-aware, else the verify.md hooks) under the manifest's schema version: version-gated keys
    (`hook_report_version_errors`), then `validate_hooks` (the whole dense batch schedule). The hook runner refuses
    on it before any selection and `harness_plan_errors` includes it; the manifest's other fields are not judged
    here (explicit hooks may run against a harness whose remaining fields are invalid), but a corrupt harness.json
    (invalid JSON, a repeated key) is: its hooks cannot be known, so verify.md's never stand in for them. An
    unreadable harness is left to owner approval, which cannot digest it and refuses."""
    errors = [f"{VERIFY_MD_NAME} {e}" for e in info.get("md_v5_key_errors") or []]  # batch and resources
    if info.get("manifest_error") and not info.get("unreadable"):
        return [*errors, str(info["manifest_error"])]
    manifest = info.get("manifest")
    declared = manifest.get("hooks") if isinstance(manifest, dict) and manifest.get("hooks") is not None \
        else info.get("hooks")
    if declared is None or (isinstance(declared, list) and not declared):
        return errors
    errors += hook_report_version_errors(manifest, declared)
    try:
        validate_hooks(declared)
    except ValueError as exc:
        errors.append(str(exc))
    return errors


def committed_plan_errors(manifest: dict[str, Any], md_text: Optional[str]) -> list[str]:
    """`hook_plan_errors` of a harness read from a commit instead of the checkout: its parsed ``manifest`` and
    ``verify.md`` text (``None`` when absent)."""
    sections = None if md_text is None else split_sections(md_text)
    return hook_plan_errors({"manifest": manifest, "hooks": effective_hooks_and_phases(manifest, sections)[0],
                             "md_v5_key_errors": md_v5_key_errors((sections or {}).get("Hooks", ""))})


def refuse_invalid_plan(info: Mapping[str, Any]) -> None:
    """``ValueError`` listing every `hook_plan_errors` of ``info``: no hook runs from an invalid plan, whatever subset
    a caller selects."""
    errors = hook_plan_errors(info)
    if errors:
        raise ValueError("; ".join(errors))


def selected_hooks(root: Path, hooks: Optional[list[dict[str, Any]]],
                    kinds: Optional[list[str]], manifest: Optional[dict[str, Any]] = None,
                    names: Optional[Sequence[str]] = None) -> list[dict[str, Any]]:
    """Validated hooks to run (the discovered harness's when ``hooks`` is None), filtered to ``kinds`` and to the
    declared ``names`` after the whole plan validated (each keeps its ``batch`` and ``resources`` claim and its
    manifest order, so `batch_groups` omits emptied batches); an unknown kind or name fails closed before anything
    runs. A hook declaring ``report``,
    ``exclusive`` or ``flake_runs`` is rejected unless the harness (the discovered one, else ``manifest``: explicit
    ``hooks`` run against the caller's discovered manifest) is a schema-v3 harness.json, and ``batch`` unless it is
    schema v5 (`hook_report_version_errors`). Explicit ``hooks`` may be a subset of the approved schedule (owner
    approval binds each one's batch membership), selected only once the discovered complete plan passed
    `refuse_invalid_plan`, and each must claim exactly the ``resources`` its declaration (same name) claims; once the
    declaration claims any resource, every explicit hook must be declared (claims stay outside the approval digest,
    so a renamed or weaker copy is refused here, before anything queues or runs)."""
    bad = [k for k in kinds or [] if k not in HOOK_KINDS]
    if bad:
        raise ValueError(f"Unknown hook kind(s): {', '.join(bad)}. Allowed: {', '.join(HOOK_KINDS)}")
    explicit = hooks is not None
    info = discover_harness_dir(root)
    if hooks is None and info["schema_error"]:
        raise ValueError(info["schema_error"])
    refuse_invalid_plan(info)
    if hooks is None:
        hooks, manifest = info["hooks"], info["manifest"]
    version_errors = hook_report_version_errors(manifest, hooks)
    if version_errors:
        raise ValueError(version_errors[0])
    hook_list = validate_hooks(hooks, subset=explicit)
    if explicit:
        hook_list = _in_manifest_order(hook_list, info)
    if names is not None and (isinstance(names, str) or not names or not all(isinstance(n, str) for n in names)):
        raise ValueError("Hook names must be a non-empty list of declared hook names")
    unknown = sorted(set(names or ()) - {h["name"] for h in hook_list})
    if unknown:
        raise ValueError(f"Unknown hook name(s): {', '.join(map(repr, unknown))}")
    return [h for h in hook_list if (kinds is None or h["kind"] in kinds) and (names is None or h["name"] in names)]


def _in_manifest_order(hook_list: list[dict[str, Any]], info: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Explicit hooks checked against the declaration, in its (manifest) order when every one is declared, as name and
    kind selection keeps them, so a reordered subset never changes batch or slot admission order. ``ValueError`` when
    an explicit hook's ``resources`` differ from its declaration's (same name) or, once any declared hook claims
    resources, when an explicit hook is not declared at all or runs another command than its declaration (a renamed
    copy could drop a claim, and another hook's approved command under an unclaimed name would run outside its claim
    and credit the wrong check). A harness without claims keeps accepting approved ad hoc hooks, in the caller's
    order: there is no claim to weaken."""
    declared = {h["name"]: h for h in validate_hooks(info.get("hooks") or [])}
    claims = any(h.get("resources") for h in declared.values())
    undeclared = sorted(h["name"] for h in hook_list if h["name"] not in declared)
    if undeclared and claims:
        raise ValueError(f"Hook(s) {', '.join(map(repr, undeclared))} are not declared in the repository's harness")
    changed = sorted(h["name"] for h in hook_list if h["name"] in declared
                     and h.get("resources") != declared[h["name"]].get("resources"))
    if changed:
        raise ValueError(f"Hook(s) {', '.join(map(repr, changed))} must claim exactly the resources "
                         f"{HARNESS_JSON_NAME} declares for them")
    other = sorted(h["name"] for h in hook_list if claims and h["command"] != declared[h["name"]]["command"])
    if other:
        raise ValueError(f"Hook(s) {', '.join(map(repr, other))} must run exactly the command "
                         f"{HARNESS_JSON_NAME} declares for them")
    if undeclared:
        return hook_list
    order = {name: i for i, name in enumerate(declared)}
    return sorted(hook_list, key=lambda h: order[h["name"]])
