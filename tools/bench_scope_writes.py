"""Synchronized ordinary writes for `bench_scope.py writes`: the commit sequence, the writer process, what a reader
observes of itself, and how one attempt is judged against the committed states it overlapped.

Every step is one commit to one store: even steps move two Cards of a Workstream (one starts, one asks the owner) with
their events, odd steps append a Decision Trail row, every third of those superseding the one before. A burst starts once
the reader has acquired its stores (its projection has begun, where one is due) and then follows its own schedule, whatever the reader does. ``bump`` commits only a
Trail ``PRAGMA user_version``. An ``idle`` writer opens and closes its connection per commit, so each one is checkpointed
into the file; an ``active`` one keeps both stores open with frames in their WAL."""

from __future__ import annotations

import contextlib
import json
import os
import random
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

from bench_scope_seed import EPOCH

COMMITS = {"none": 0, "bump": 1, "one": 1, "repeated": 12}
REQUESTS = ("inbox", "workstreams", "pair")
# ``bump`` only reproduces the reported restart; ``work`` counts the history work beside the longest burst.
PLANS = (("idle", "none", REQUESTS), ("idle", "bump", ("inbox",)), ("idle", "one", REQUESTS),
         ("idle", "repeated", (*REQUESTS, "work")), ("active", "one", ("pair",)), ("active", "repeated", (*REQUESTS, "work")))
# Each phase's reads and whether a burst starts inside; every ``*_after`` read follows the finished burst.
STATES = {"fresh": (("cold", True), ("cold_after", False), ("warm", True), ("warm_after", False)),
          "restart": (("restart", True), ("restart_after", False))}
BURSTS = ("cold", "warm", "restart")
STEPS = len(BURSTS) * COMMITS["repeated"]
EXPENSIVE = ("cold", "restart")
MIN_SIZE = 3  # fewer Workstreams run out of the done Cards that the board steps move
WAIT_S = 600.0


def pause_s(size: int, state: str) -> float:
    """Between two commits of a burst: a few fit in one projection, and the burst outlasts three of them."""
    return size * (0.0028 if state in EXPENSIVE else 0.00025)


# --- the commit sequence ---------------------------------------------------------------------------------------------


def _row_id(step: int) -> uuid.UUID:
    return uuid.UUID(int=random.Random(step + 1).getrandbits(128))


def _board_step(conn: sqlite3.Connection, workstream: str, at: int) -> None:
    ids = [r[0] for r in conn.execute("SELECT id FROM tasks WHERE tenant = ? AND status = 'done' ORDER BY id LIMIT 2",
                                      (workstream,))]
    for card, status, kind, payload in ((ids[0], "running", None, None),
                                        (ids[1], "blocked", "needs_input", json.dumps({"reason": f"Which one, {at}?"}))):
        conn.execute("UPDATE tasks SET status = ?, block_kind = ? WHERE id = ?", (status, kind, card))
        conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
                     (card, "blocked" if kind else "claimed", payload, at))
    conn.commit()


def _trail_step(workstream: str, step: int, at: int) -> None:
    from factonio.trail import log_decision

    fixes = step % 6 == 5
    with patch("uuid.uuid4", return_value=_row_id(step)), patch(
            "factonio.trail.decisions.now_iso", return_value=datetime.fromtimestamp(at, timezone.utc).isoformat()):
        log_decision("correction" if fixes else "approve_design", workstream=workstream, phase="design",
                     why="Synthetic correction" if fixes else "", evidence={},
                     supersedes_id=f"d_{_row_id(step - 2).hex[:12]}" if fixes else None)


def apply_step(step: int, size: int, board: Optional[sqlite3.Connection] = None) -> str:
    """Commit ``step`` (on ``board`` when it stays open); the store it changed."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path

    at = EPOCH + 10_000_000 + step
    if step % 2:
        _trail_step(f"bench-{(step - step % 6) % size:04d}", step, at)
        return "trail"
    with contextlib.nullcontext(board) if board is not None else closing(sqlite3.connect(resolve_kanban_db_path())) as conn:
        _board_step(conn, f"bench-{step % size:04d}", at)
    return "board"


# --- the writer process ----------------------------------------------------------------------------------------------


def _signal(name: str) -> Path:
    return Path(os.environ["TMPDIR"]) / f"writes-{name}"


def _wait(name: str) -> None:
    end = time.monotonic() + WAIT_S
    while not _signal(name).exists():
        if time.monotonic() > end:
            raise TimeoutError(f"no {name} signal")
        time.sleep(0.0005)


def _bump() -> str:
    from factonio.trail.store import trail_db_path

    with closing(sqlite3.connect(trail_db_path())) as conn:
        conn.execute(f"PRAGMA user_version = {conn.execute('PRAGMA user_version').fetchone()[0] + 1}")
    return "trail user_version"


def write(mode: str, writes: str, size: int) -> dict[str, Any]:
    """The writer process: ready, then one burst per `BURSTS` signal. A failed commit is recorded, never repeated."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path
    from factonio.trail.store import trail_db_path

    import factonio.trail  # noqa: F401  # loaded before the first burst, not inside it

    log: list[dict[str, Any]] = []
    with contextlib.ExitStack() as held:
        board: Optional[sqlite3.Connection] = None
        if mode == "active":
            for path in (trail_db_path(), resolve_kanban_db_path()):
                board = held.enter_context(closing(sqlite3.connect(path)))
                version = board.execute("PRAGMA user_version").fetchone()[0]
                board.execute(f"PRAGMA user_version = {version}")  # a frame in the WAL, no change
        _signal("ready").touch()
        for burst, state in enumerate(BURSTS):
            _wait(f"go-{state}")
            begun = time.monotonic()
            for n in range(COMMITS[writes]):
                time.sleep(max(0.0, begun + n * pause_s(size, state) - time.monotonic()))
                step = None if writes == "bump" else burst * COMMITS[writes] + n
                entry: dict[str, Any] = {"burst": state, "step": step, "start": time.monotonic(), "error": None}
                try:
                    entry["store"] = _bump() if step is None else apply_step(step, size, board)
                except Exception as exc:
                    entry["error"] = type(exc).__name__
                log.append({**entry, "end": time.monotonic()})
            _signal(f"done-{state}").touch()
    return {"commits": log}


# --- the reader's side -----------------------------------------------------------------------------------------------


@contextlib.contextmanager
def observed(state: Optional[str]) -> Iterator[dict[str, Any]]:
    """Record every scope attempt and projection of the reads inside and, given ``state``, start that burst inside the
    first one. The burst has finished when the block is left."""
    from factonio.projections import specialists, workstreams

    seen: dict[str, Any] = {"scope_attempts": 0, "projections": [], "acquired": None}
    lock = threading.Lock()
    versions, project, load = specialists.review_versions, workstreams._project_batch, workstreams._load_once

    def go() -> None:
        if state is not None:
            _signal(f"go-{state}").touch()

    def acquired(*args: Any, **kwargs: Any) -> Any:
        with lock:
            first = seen["acquired"] is None
            seen["acquired"] = seen["acquired"] or time.monotonic()
        if first and state not in EXPENSIVE:
            go()
        return versions(*args, **kwargs)

    def projecting(names: Any, *args: Any) -> Any:
        begun = time.monotonic()
        go()
        try:
            return project(names, *args)
        finally:
            seen["projections"].append([begun, time.monotonic(), len(names)])

    def attempt(*args: Any) -> Any:
        with lock:
            seen["scope_attempts"] += 1
        return load(*args)

    with patch.object(specialists, "review_versions", acquired), patch.object(workstreams, "_project_batch", projecting), \
            patch.object(workstreams, "_load_once", attempt):
        yield seen
    go()  # a read that failed before it got that far still releases the writer
    if state is not None:
        _wait(f"done-{state}")


def sidecars() -> list[str]:
    """The ``-wal`` / ``-shm`` / ``-journal`` files beside the two stores now."""
    from factonio.foundation.store_kanban import resolve_kanban_db_path
    from factonio.trail.store import trail_db_path

    return [f"{path.name}{end}" for path in (Path(resolve_kanban_db_path()), trail_db_path())
            for end in ("-wal", "-shm", "-journal") if os.path.lexists(f"{path}{end}")]


# --- judging (pure) --------------------------------------------------------------------------------------------------


def overlap(attempt: dict[str, Any], commits: list[dict[str, Any]]) -> int:
    """Commits that landed inside the attempt: during a projection where one is due, else anywhere after acquisition."""
    begun, ended = attempt["started"], attempt["started"] + attempt["wall_s"]
    spans = [(a, b) for a, b, _ in attempt["projections"]] if attempt["state"] in EXPENSIVE else \
        [(attempt["acquired"] or ended, ended)]
    return sum(any(a <= c["start"] and c["end"] <= min(b, ended) for a, b in spans) and c["end"] >= begun
               for c in commits if c["error"] is None)


def judged(attempt: dict[str, Any], commits: list[dict[str, Any]], prefixes: list[dict[str, str]], writes: str
           ) -> dict[str, Any]:
    """The attempt with the committed prefixes its body equals. ``wrong``: none of those current while it ran (after the
    writer stopped only the last one is). ``invalid_setup``: a correct answer that its writer missed. A failure stays one."""
    if "started" not in attempt:
        return attempt
    steps = [c for c in commits if c["step"] is not None and c["error"] is None]
    ended = attempt["started"] + attempt["wall_s"]
    low, high = sum(c["end"] <= attempt["started"] for c in steps), sum(c["start"] < ended for c in steps)
    contended = COMMITS[writes] > 0 and not attempt["state"].endswith("_after")
    hits = overlap(attempt, commits) if contended else 0
    out = {**attempt, "prefix_range": [low, high], "overlap": hits, "prefixes": []}
    if attempt["outcome"] != "ok":
        return out
    out["prefixes"] = [n for n in range(low, high + 1) if prefixes[n][attempt["request"]] == attempt["digest"]]
    if not out["prefixes"]:  # after a failed commit no planned prefix is what the store holds
        broken = any(c["error"] is not None for c in commits if c["step"] is not None)
        return {**out, "outcome": "invalid_setup" if broken else "wrong"}
    needed = 0 if not contended else 3 if writes == "repeated" and attempt["state"] in EXPENSIVE else 1
    return {**out, "outcome": "ok" if hits >= needed else "invalid_setup"}


def writer_summary(commits: list[dict[str, Any]]) -> dict[str, Any]:
    good = [c["end"] - c["start"] for c in commits if c["error"] is None]
    return {"attempted": len(commits), "committed": len(good), "errors": [c["error"] for c in commits if c["error"]],
            "slowest_s": max(good, default=None)}
