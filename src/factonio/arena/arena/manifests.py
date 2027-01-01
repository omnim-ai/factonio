"""Arena manifests on disk: paths, lookup, and per-candidate / judge state."""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Optional

from ...config.config import (
    PLUGIN_ID,
    design_dir_path,
    get_root_hermes_home_path,
    holdout_dir_path,
    run_data_dir,
    spec_file_path,
)
from ...foundation.store_kanban import open_kanban_ro
from ...foundation.validators import ARENA_ID_RE, safe_workstream_dirname, validate_workstream_slug


MANIFEST_NAME = "manifest.json"
DONE = "done"
_STUCK = frozenset({"blocked", "triage"})
# Terminal non-done candidate states: cards gone from the board vs. cards that ended without output.
GONE = frozenset({"missing", "archived"})
FAILED = frozenset({"failed", "cancelled"})


def runs_root() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"


def safe_workstream(workstream: str) -> str:
    return safe_workstream_dirname(workstream)


def optional_workstream(workstream: Any) -> Optional[str]:
    """``None`` for an omitted (``None`` / ``""``) workstream, else the exact `validate_workstream_slug` value (never stripped:
    a padded or newline-carrying workstream raises ``ValueError``)."""
    return None if workstream is None or workstream == "" else validate_workstream_slug(workstream)


def optional_arena_id(arena_id: Any) -> Optional[str]:
    """``None`` for an omitted arena id, else the exact ``ar_<hex>`` id (never stripped); ``ValueError`` otherwise."""
    if arena_id is None or arena_id == "":
        return None
    if not isinstance(arena_id, str) or not ARENA_ID_RE.fullmatch(arena_id):
        raise ValueError(f"Invalid arena_id {arena_id!r} (expected ar_<hex>).")
    return arena_id


def arena_dir_path(workstream: str, arena_id: str) -> Path:
    return run_data_dir(workstream) / "arena" / arena_id


def canonical_artifact_path(workstream: str, target: str, canonical: Any = None) -> Path:
    """The file the judge writes: a Design judge's is in the ``design_dir`` its manifest's ``canonical`` names."""
    runs = runs_root() / safe_workstream(workstream)
    if target == "define":
        return runs / "definition.json"
    named = canonical.get("design_dir") if isinstance(canonical, dict) else None
    return (Path(named) if isinstance(named, str) and named else runs / "design") / "DESIGN.md"


def arena_canonical(workstream: str, canon_target: str, design_dir: Optional[Path] = None) -> dict[str, Any]:
    canonical: dict[str, Any] = {"spec_path": str(spec_file_path(workstream))}
    if canon_target == "define":
        return {"definition_path": str(run_data_dir(workstream) / "definition.json"), "holdout_dir": str(holdout_dir_path(workstream))}
    else:
        canonical["design_dir"] = str(design_dir or design_dir_path(workstream))
    return canonical


# --- read-only evaluation ---------------------------------------------------------------------


def load_manifest(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("arena_id"):
        return None
    if "workstream" not in data and "tenant" in data:  # pre-rename manifest: read its Workstream under canonical key
        data["workstream"] = data.pop("tenant")
    return data


def _find_manifest_by_id(root: Path, arena_id: str, workstream: Optional[str]) -> tuple[Optional[Path], Optional[str]]:
    if not ARENA_ID_RE.match(arena_id):
        return None, f"Invalid arena_id {arena_id!r} (expected ar_<hex>)."
    workstreams = [safe_workstream(workstream)] if workstream else sorted(p.name for p in root.glob("*") if p.is_dir())
    for name in workstreams:
        path = root / name / "arena" / arena_id / MANIFEST_NAME
        if path.is_file():
            return path, None
    return None, f"No arena found for {arena_id}."


def _find_newest_workstream_manifest(root: Path, workstream: str) -> tuple[Optional[Path], Optional[str]]:
    newest: Optional[tuple[tuple[int, int, str], Path]] = None
    for path in (root / safe_workstream(workstream) / "arena").glob(f"ar_*/{MANIFEST_NAME}"):
        data = load_manifest(path)
        if data is None:
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        key = (created_ns(data), int(mtime_ns), str(data.get("arena_id")))
        if newest is None or key > newest[0]:
            newest = (key, path)
    if newest is None:
        return None, f"No arena found for workstream={workstream}."
    return newest[1], None


def find_manifest(arena_id: Optional[str], workstream: Optional[str]) -> tuple[Optional[Path], Optional[str]]:
    """Locate a manifest by id (optionally within a workstream) or the newest one for a workstream."""
    root = runs_root()
    if arena_id:
        return _find_manifest_by_id(root, arena_id, workstream)
    if not workstream:
        return None, "Pass arena_id and/or workstream to select an arena."
    return _find_newest_workstream_manifest(root, workstream)


def manifest_candidates(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Candidate entries of a manifest; a present non-list ``candidates`` is malformed (``ValueError``)."""
    raw = manifest.get("candidates")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Arena manifest candidates must be a list.")
    return [c for c in raw if isinstance(c, dict)]


def created_ns(manifest: dict[str, Any]) -> int:
    for key, scale in (("created_at_ns", 1), ("created_at", 1_000_000_000)):
        raw = manifest.get(key)
        if isinstance(raw, bool) or (isinstance(raw, float) and not math.isfinite(raw)):
            continue
        try:
            value = int(raw or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if value > 0:
            return value * scale
    return 0


def read_tasks(db_path: Path, ids: list[str], arena_id: str) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], Optional[str]]:
    """``(tasks_by_id, judge_cards, error)`` from a ``mode=ro`` connection (never creates or writes)."""
    try:
        conn = open_kanban_ro(db_path)
    except sqlite3.Error as exc:
        return {}, [], f"kanban.db unreadable: {exc}"
    if conn is None:
        return {}, [], f"kanban.db not found at {db_path}"
    try:
        cols = "id, title, status, created_at, completed_at, model_override"
        rows: list[Any] = []
        if ids:
            marks = ",".join("?" for _ in ids)
            rows = conn.execute(f"SELECT {cols} FROM tasks WHERE id IN ({marks})", ids).fetchall()
        judges = conn.execute(
            f"SELECT {cols} FROM tasks WHERE body LIKE ? AND status != 'archived' ORDER BY created_at, rowid",
            (f"%- Arena: `{arena_id}` (role=`judge`%",),
        ).fetchall()
    except sqlite3.Error as exc:
        return {}, [], f"kanban.db unreadable: {exc}"
    finally:
        conn.close()
    return {str(r["id"]): dict(r) for r in rows}, [dict(r) for r in judges], None


def file_info(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
        exists = path.is_file()
        size = int(st.st_size) if exists else 0
    except OSError:
        exists, size = False, 0
    return {"path": str(path), "exists": exists, "size_bytes": size}


def _count_files(directory: Path) -> int:
    try:
        return sum(1 for p in directory.rglob("*") if p.is_file())
    except OSError:
        return 0


def candidate_state(
    c: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    target: str,
    advisories: list[str],
    *,
    include_paths: bool,
) -> dict[str, Any]:
    task = tasks_by_id.get(str(c.get("task_id") or ""))
    status = str(task["status"]) if task else "missing"
    extra: dict[str, Any] = {}
    if target == "define":
        path = c.get("definition_path")
        artifact: dict[str, Any] = file_info(Path(path)) if path else {"exists": False, "size_bytes": 0, "path": ""}
        if include_paths:
            extra["holdout_files"] = _count_files(Path(str(c.get("holdout_dir") or Path(str(c.get("dir"))) / "holdout")))
    else:
        artifact = file_info(Path(str(c.get("design_dir") or Path(str(c.get("dir"))) / "design")) / "DESIGN.md")
    has_artifact = artifact["exists"] and artifact["size_bytes"] > 0
    if status == "missing":
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} is missing from kanban.db.")
    elif status in GONE:
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} is {status}; the arena cannot be synthesized without it.")
    elif status in FAILED:
        advisories.append(f"Candidate {c.get('slot')} card {c.get('task_id')} ended {status}; re-run or replace it before synthesis.")
    elif status == DONE and not has_artifact:
        where = f" {artifact['path']}" if include_paths else ""
        advisories.append(f"Candidate {c.get('slot')} is done but its artifact{where} is missing or empty.")
    entry: dict[str, Any] = {
        "slot": c.get("slot"),
        "vendor": c.get("vendor"),
        "model": c.get("label") or c.get("model"),
        "task_id": c.get("task_id"),
        "status": status,
    }
    if include_paths:
        entry["artifact"] = artifact
    entry["artifact_ready"] = bool(status == DONE and has_artifact)
    entry.update(extra)
    return entry


def judge_state(
    judge_row: Optional[dict[str, Any]],
    manifest_judge: dict[str, Any],
    advisories: list[str],
) -> Optional[dict[str, Any]]:
    if judge_row is not None:
        same = manifest_judge.get("task_id") == judge_row["id"]
        return {
            "task_id": judge_row["id"],
            "status": str(judge_row.get("status") or "unknown"),
            "vendor": manifest_judge.get("vendor") if same else None,
            "model": (manifest_judge.get("label") or manifest_judge.get("model")) if same else judge_row.get("model_override"),
            "cross_vendor": manifest_judge.get("cross_vendor") if same else None,
        }
    if manifest_judge.get("task_id"):
        advisories.append(f"Judge card {manifest_judge['task_id']} is missing from kanban.db.")
    return None


def arena_status(
    candidates: list[dict[str, Any]],
    judge_out: Optional[dict[str, Any]],
    *,
    synthesized: bool,
    all_present: bool,
    db_error: Optional[str],
    any_failed: bool,
    judge_failed: bool,
    judge_done: bool,
    ready: bool,
) -> str:
    if synthesized:
        return "synthesized"
    if not all_present or db_error:
        return "degraded"
    if any_failed or judge_failed:
        return "needs_attention"
    if any(c["status"] in _STUCK for c in candidates) or (judge_out and judge_out["status"] in _STUCK):
        return "blocked"
    if judge_done:
        return "needs_attention"
    if not all(c["status"] == DONE for c in candidates):
        return "candidates_in_progress"
    if not ready:
        return "needs_attention"
    if judge_out:
        return "judging"
    return "ready_for_synthesis"
