"""Read-only liveness signals of Kanban cards for the dispatcher watchdog: local pid probes, bounded workspace /
run-dir mtime walks, `git status` stamps and batched comment / run / event activity reads of `kanban.db`.
"""

from __future__ import annotations

import os
import socket
import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional

from ..config.config import get_root_hermes_home_path
from ..foundation.git_cli import parse_status_z, run_git_ro
from ..foundation.store_kanban import chunked_in_query


_NON_PROGRESS_EVENT_KINDS = ("heartbeat",)
# Dispatcher bookkeeping written when a run starts; never evidence that the worker did anything.
_STARTUP_EVENT_KINDS = ("created", "claimed", "spawned", "owner_admitted", "worker_bound")
# Bounded metadata walks so a huge worktree/run dir cannot stall the dispatcher tick.
_MTIME_WALK_LIMIT = 2000
_STATUS_MTIME_LIMIT = 2000
_GIT_TIMEOUT_S = 5


def is_pid_alive(pid: int) -> Optional[bool]:
    """POSIX liveness probe: True/False when knowable, None when the platform cannot tell."""
    if os.name != "posix":
        return None
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_i <= 0:
        return None
    try:
        os.kill(pid_i, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _claim_is_remote(claim_lock: Any) -> bool:
    """Kanban claim locks are ``<host>:<pid>``; a PID on another host cannot be probed locally."""
    text = str(claim_lock or "").strip()
    if ":" not in text:
        return False
    host = text.rsplit(":", 1)[0].strip()
    if not host:
        return False
    try:
        return host != (socket.gethostname() or "")
    except Exception:
        return False


def float_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def max_activity_ts(*values: Any) -> Optional[float]:
    nums = [v for v in (float_or_none(x) for x in values) if v is not None]
    return max(nums) if nums else None


def _walk_max_mtime(root: Path, *, skip_dirs: tuple[str, ...] = ()) -> Optional[float]:
    """Latest ``st_mtime`` under ``root`` (metadata only, never opens files), bounded."""
    try:
        best = root.stat().st_mtime
    except OSError:
        return None
    acc: dict[str, Any] = {"seen": 0, "best": best}
    stack = [root]
    while stack and acc["seen"] < _MTIME_WALK_LIMIT:
        try:
            _scan_dir_mtimes(stack.pop(), stack, acc, skip_dirs)
        except OSError:
            continue
    return acc["best"]


def _scan_dir_mtimes(current: Path, stack: list[Path], acc: dict[str, Any], skip_dirs: tuple[str, ...]) -> None:
    """Fold one directory's entry mtimes into ``acc`` and queue its subdirectories."""
    with os.scandir(current) as it:
        for entry in it:
            acc["seen"] += 1
            if acc["seen"] >= _MTIME_WALK_LIMIT:
                break
            st = _entry_stat(entry)
            if st is None:
                continue
            acc["best"] = max(acc["best"], st.st_mtime)
            if entry.is_dir(follow_symlinks=False) and entry.name not in skip_dirs:
                stack.append(Path(entry.path))


def _entry_stat(entry: os.DirEntry[str]) -> Optional[os.stat_result]:
    try:
        return entry.stat(follow_symlinks=False)
    except OSError:
        return None


def _git(args: list[str], cwd: Path) -> Optional[str]:
    # --no-optional-locks (run_git_ro): never refresh/lock the worker's index from a read-only probe.
    proc = run_git_ro(args, cwd=cwd, timeout=_GIT_TIMEOUT_S, capture_errors=True)
    return proc.stdout if proc.returncode == 0 else None


def workspace_activity_ts(workspace_path: Any) -> Optional[float]:
    """Latest git/tree activity in a card workspace: HEAD commit, index, and dirty-file mtimes."""
    if not workspace_path:
        return None
    ws = Path(str(workspace_path)).expanduser()
    if not ws.is_dir():
        return None
    if not (ws / ".git").exists():
        return _walk_max_mtime(ws, skip_dirs=(".git", "node_modules", "__pycache__"))
    stamps = _git_activity_stamps(ws)
    return max(stamps) if stamps else None


def _git_activity_stamps(ws: Path) -> list[float]:
    stamps: list[float] = []
    ct = _git(["log", "-1", "--format=%ct"], ws)
    if ct and ct.strip().isdigit():
        stamps.append(float(ct.strip()))
    git_dir = _git(["rev-parse", "--absolute-git-dir"], ws)
    if git_dir and git_dir.strip():
        stamps.extend(_lstat_mtimes([Path(git_dir.strip()) / "index"], follow=True))
    # ``--untracked-files=all`` lists files inside new directories individually, so a fresh
    # write to an existing nested file is seen (a collapsed ``newdir/`` mtime would not change).
    status = _git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], ws)
    if status:
        stamps.extend(_lstat_mtimes([ws / rel for _code, rel in parse_status_z(status)[:_STATUS_MTIME_LIMIT]]))
    return stamps


def _lstat_mtimes(paths: list[Path], *, follow: bool = False) -> list[float]:
    """mtimes of ``paths`` that exist (``stat`` when ``follow``, else ``lstat``), skipping OSErrors."""
    out: list[float] = []
    for path in paths:
        try:
            out.append((path.stat() if follow else path.lstat()).st_mtime)
        except OSError:
            continue
    return out


def default_runs_root() -> Optional[Path]:
    try:
        return get_root_hermes_home_path() / "plugin-data" / "factonio" / "runs"
    except Exception:
        return None


def run_dir_activity_ts(runs_root: Optional[Path], workstream: Any) -> Optional[float]:
    if runs_root is None or not workstream:
        return None
    workstream_s = str(workstream)
    if "/" in workstream_s or workstream_s in (".", ".."):
        return None
    run_dir = Path(runs_root) / workstream_s
    if not run_dir.is_dir():
        return None
    return _walk_max_mtime(run_dir)


def batched_card_activity(
    conn: sqlite3.Connection,
    task_ids: list[Any],
    *,
    running_ids: list[Any],
    comment_cols: Optional[set[str]],
    run_select: Optional[str],
    event_cols: Optional[set[str]],
) -> dict[str, dict[Any, Any]]:
    """Per-card side-effect inputs for `scan_stuck_cards` in a bounded number of chunked queries.

    Returns ``comments`` (newest 8 per card), ``runs`` (latest run), ``last_event`` (``created_at`` of
    the newest event), and, for ``running_ids`` only, ``event_ts`` / ``progress_event_ts`` (latest
    non-heartbeat event, and latest event that is neither a heartbeat nor startup bookkeeping).
    A ``None`` column set / select skips that table, matching boards without it.
    """
    out: dict[str, dict[Any, Any]] = {
        "comments": {}, "runs": {}, "last_event": {}, "event_ts": {}, "progress_event_ts": {},
    }
    if not task_ids:
        return out
    if comment_cols is not None:
        _collect_recent_comments(conn, task_ids, comment_cols, out["comments"])
    if run_select is not None:
        _collect_latest_runs(conn, task_ids, run_select, out["runs"])
    if event_cols is not None:
        _collect_event_activity(conn, task_ids, running_ids, event_cols, out)
    return out


def _collect_recent_comments(
    conn: sqlite3.Connection, task_ids: list[Any], comment_cols: set[str], comments: dict[Any, Any]
) -> None:
    author_col = "author" if "author" in comment_cols else "NULL AS author"
    body_col = "body" if "body" in comment_cols else "NULL AS body"
    # rowid DESC breaks created_at ties like Hermes's (task_id, created_at) index scan does.
    for c in chunked_in_query(
        conn,
        "SELECT task_id, author, body, created_at FROM ("
        f"SELECT task_id, {author_col}, {body_col}, created_at, ROW_NUMBER() OVER ("
        "PARTITION BY task_id ORDER BY created_at DESC, rowid DESC) AS rn_ FROM task_comments"
        " WHERE task_id IN ({placeholders})) WHERE rn_ <= 8 ORDER BY task_id, rn_",
        task_ids,
    ):
        comments.setdefault(c["task_id"], []).append(
            {"author": c["author"], "body": c["body"], "created_at": c["created_at"]}
        )


def _collect_latest_runs(
    conn: sqlite3.Connection, task_ids: list[Any], run_select: str, runs: dict[Any, Any]
) -> None:
    for r in chunked_in_query(
        conn,
        f"SELECT task_id AS task_id_, {run_select} FROM task_runs WHERE id IN ("
        "SELECT MAX(id) FROM task_runs WHERE task_id IN ({placeholders}) GROUP BY task_id)",
        task_ids,
    ):
        run = dict(r)
        runs[run.pop("task_id_")] = run


def _collect_event_activity(
    conn: sqlite3.Connection,
    task_ids: list[Any],
    running_ids: list[Any],
    event_cols: set[str],
    out: dict[str, dict[Any, Any]],
) -> None:
    for e in chunked_in_query(
        conn,
        "SELECT task_id, created_at FROM task_events WHERE id IN ("
        "SELECT MAX(id) FROM task_events WHERE task_id IN ({placeholders}) GROUP BY task_id)",
        task_ids,
    ):
        out["last_event"][e["task_id"]] = e["created_at"]
    if "kind" not in event_cols or not running_ids:
        return
    excluded = (*_NON_PROGRESS_EVENT_KINDS, *_STARTUP_EVENT_KINDS)
    for key, kinds in (("event_ts", _NON_PROGRESS_EVENT_KINDS), ("progress_event_ts", excluded)):
        marks = ", ".join("?" for _ in kinds)
        for e in chunked_in_query(
            conn,
            "SELECT task_id, MAX(created_at) AS ts FROM task_events WHERE task_id IN ({placeholders})"
            f" AND (kind IS NULL OR kind NOT IN ({marks})) GROUP BY task_id",
            running_ids,
            suffix_params=kinds,
        ):
            out[key][e["task_id"]] = e["ts"]


def probe_local_pid(
    pid: Optional[int], claim: Any, pid_probe: Callable[[int], Optional[bool]]
) -> Optional[bool]:
    pid_alive: Optional[bool] = None
    if pid is not None and not _claim_is_remote(claim):
        try:
            pid_alive = pid_probe(pid)
        except Exception:
            pid_alive = None
    return pid_alive
