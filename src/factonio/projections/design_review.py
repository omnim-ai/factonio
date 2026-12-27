"""Whether a Design that awaits the owner has the material its newest hand-off names (read-only, #846).

`load_handoffs` reads the newest run of each such Card inside the view's board snapshot and `recorded` decides which files
of the Card's own directory it names. `at` looks at those files on every Inbox read, outside every memo: no store row
moves when a file does. The result describes evidence only. The Card's status, its actions and the approval authority
never depend on it, and it never makes a Design approvable.

``revision`` identifies the named files as this read found them, so two reads tell a replacement apart. It is no proof
that they are the files handed over.

shortcut: a hand-off records file names, never their content, so a replacement in the second it ended still reads as
`REVIEWABLE`; compare content once the Design hand-off records a digest of each file.
shortcut: ``revision`` covers each file's identity, size, times and first `_HEAD_BYTES`, never all of a large preview;
digest whole files if a filesystem is found that keeps all of these across a later edit.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config.config import PLUGIN_ID
from ..foundation.confined_fs import observed_absent, open_parent
from ..foundation.store_kanban import chunked_in_query, get_root_hermes_home_path
from ..foundation.validators import safe_workstream_dirname
from ..verification.panel_parts.stamps import card_header_block
from ..verification.plan_review import DESIGNS_DIR, design_key
from .served import MISSING, REVIEWABLE, STALE, UNKNOWN, serve_path

NOTES = "DESIGN.md"
PREVIEWS_MAX = 32
_HEAD_BYTES = 4096  # a file that starts with this much white space counts as empty
_HANDOFFS = ("completed", "review_requested")
NO_HANDOFF = "The latest attempt recorded no design hand-off."
NO_NOTES = f"The latest hand-off names no {NOTES} notes."
NO_PREVIEW = "The latest hand-off names no preview."
ONLY_NOTES = f"Every preview the latest hand-off names is the {NOTES} notes again."
NOT_OWN = "The latest hand-off names files that cannot be checked as this design\u2019s own."
NOT_READ = "The files of this design could not be checked."
OLDER = "The files the latest hand-off names are older than this design."

Fact = dict[str, Any]
View = tuple[Mapping[str, Any], Mapping[str, Any]]  # `workstreams.project_view`


def _result(state: str, why: Optional[str], run_id: Optional[int] = None, previews: Sequence[str] = (),
            revision: Optional[str] = None) -> Fact:
    return {"state": state, "why": why, "run_id": run_id, "notes": NOTES if state == REVIEWABLE else None,
            "previews": list(previews) if state == REVIEWABLE else [], "revision": revision}


# --- what the newest run recorded ----------------------------------------------------------------------------------


def load_handoffs(conn: sqlite3.Connection, cards: Iterable[Mapping[str, Any]]) -> dict[str, Fact]:
    """`recorded` of every ``done`` or ``review`` Design Card in ``cards``, by Card id, in one query."""
    ids = sorted({str(c.get("id")) for c in cards if c.get("phase") == "design" and c.get("status") in ("done", "review")})
    rows = chunked_in_query(
        conn, "SELECT t.id, t.tenant, t.body, t.created_at, r.id, r.outcome, r.ended_at, CASE WHEN json_valid(r.metadata) "
              "AND json_extract(r.metadata, '$.phase') = 'design' THEN json_array(json_extract(r.metadata, '$.design_doc'), "
              "json_extract(r.metadata, '$.preview_files')) END FROM tasks t LEFT JOIN task_runs r ON r.id = (SELECT "
              "MAX(id) FROM task_runs WHERE task_id = t.id) WHERE t.id IN ({placeholders})", ids) if ids else ()
    base = get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs"
    return {str(row[0]): recorded(row, base) for row in rows}


def _own_name(value: Any, roots: Sequence[str]) -> Optional[str]:
    """The path of ``value`` below the Card's own directory, spelled as one of ``roots``; ``None`` for anything else."""
    if not isinstance(value, str) or not value or "\0" in value:
        return None
    name = value if not value.startswith("/") else next((value[len(r) + 1:] for r in roots if value.startswith(f"{r}/")), "")
    return name if all(part not in ("", ".", "..") for part in name.split("/")) \
        and serve_path(os.fsencode(name)) == name else None


def recorded(row: Sequence[Any], base: Path) -> Fact:
    """``{run_id, created, ended, dir, previews, gap}`` of one `load_handoffs` row: the files its newest run handed over
    in the directory the Card was given below ``base``, or why that names nothing to review (``gap``)."""
    _, workstream, body, created, run_id, outcome, ended, raw = row
    key = design_key(card_header_block(body))
    own = f"{safe_workstream_dirname(workstream)}/{'design' if key is None else f'{DESIGNS_DIR}/{key}'}"
    fact: Fact = {"run_id": run_id, "created": created, "ended": ended, "dir": own, "previews": [], "gap": NO_HANDOFF}
    if outcome not in _HANDOFFS or raw is None or type(created) is not int or type(ended) is not int:
        return fact
    roots = (str(base / own), f"{os.path.realpath(base)}/{own}")
    doc, previews = json.loads(raw)
    if not doc or not previews:
        return {**fact, "gap": NO_PREVIEW if doc else NO_NOTES}
    names = [_own_name(p, roots) for p in previews] if isinstance(previews, list) else [None]
    if _own_name(doc, roots) != NOTES or None in names or len(names) > PREVIEWS_MAX:
        return {**fact, "gap": NOT_OWN}
    shown = [name for name in dict.fromkeys(names) if name != NOTES]  # the notes are no preview of themselves
    return {**fact, "previews": shown, "gap": None if shown else NO_PREVIEW}


# --- what is there now ----------------------------------------------------------------------------------------------


class _Seen(NamedTuple):
    blank: bool
    changed: int  # ctime, whole seconds: unlike mtime, a copy or move that keeps an old time still sets it
    mark: tuple[int | str, ...]  # its inode first; differs once the file was replaced or edited


def _look(root: Path, rel: str) -> Optional[_Seen]:
    """The regular file ``rel`` below ``root``, no symlink followed; ``None`` when none is there, `OSError` when that
    cannot be told."""
    try:
        parent, leaf = open_parent(root, rel)
        try:
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        finally:
            os.close(parent)
    except OSError as exc:
        if observed_absent(exc):
            return None
        raise
    try:
        found = os.fstat(fd)
        if not stat.S_ISREG(found.st_mode):
            return None
        head = os.read(fd, _HEAD_BYTES)
        return _Seen(not head.strip(), int(found.st_ctime), (
            found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns, hashlib.sha256(head).hexdigest()))
    finally:
        os.close(fd)


def check(fact: Mapping[str, Any], root: Path) -> Fact:
    """The review state of one `recorded` hand-off against the files below the Hermes home ``root`` now."""
    if fact["gap"] is not None:
        return _result(MISSING, fact["gap"], fact["run_id"])
    names = [*fact["previews"], NOTES]
    try:
        seen, again = ([_look(root, f"plugin-data/{PLUGIN_ID}/runs/{fact['dir']}/{name}") for name in names] for _ in range(2))
    except OSError:
        return _result(UNKNOWN, NOT_READ, fact["run_id"])
    if seen != again:  # a file changed while they were read, so the times and bytes may belong to different contents
        return _result(UNKNOWN, NOT_READ, fact["run_id"])
    for name, file in zip(names, seen, strict=True):
        if file is None or file.blank:
            return _result(MISSING, f"{name} is missing or empty.", fact["run_id"])
    *shown, notes = [file for file in seen if file is not None]
    if all(file.mark[0] == notes.mark[0] for file in shown):
        return _result(MISSING, ONLY_NOTES, fact["run_id"])
    times = {name: file.changed for name, file in zip(names, seen, strict=True) if file is not None}
    marks = [(name, file.mark) for name, file in zip(names, seen, strict=True) if file is not None]
    revision = hashlib.sha256(json.dumps(marks).encode("utf-8")).hexdigest()
    late = next((name for name in names if times[name] > fact["ended"]), None)
    if late is not None:
        return _result(STALE, f"{late} changed after the latest hand-off.", fact["run_id"], revision=revision)
    if max(times.values()) < fact["created"]:
        return _result(STALE, OLDER, fact["run_id"], revision=revision)
    return _result(REVIEWABLE, None, fact["run_id"], fact["previews"], revision)


def at(views: Iterable[View]) -> dict[str, Fact]:
    """`check` of every Design that awaits the owner in an open Workstream of ``views``, by Card id."""
    root = get_root_hermes_home_path()
    return {str(d["card_id"]): check(d["handoff"], root) for _, facts in views if facts.get("closed") is not True
            for d in facts["designs"] if d.get("handoff") is not None}
