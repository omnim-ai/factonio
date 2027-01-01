"""The offline boundary between the old Trail and the first owner's decision."""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ..foundation import store_kanban as board
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from . import store


def _open_trail(path: Path, *, writable: bool = False) -> sqlite3.Connection:
    mode = "rw" if writable else "ro"
    return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)


def scope_board(conn: sqlite3.Connection, writable: bool) -> None:
    """Use identities, not clocks. A moved board keeps its earlier Cards; a new one has no timestamp to beat."""
    try:
        first = store.current_era()
    except store.LedgerUnavailable:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        raise
    if not first:
        return
    marks = first.data["boards"]
    earlier = marks.get(hashlib.sha256(os.fsencode(board.board_file(conn) or "")).hexdigest())
    if earlier is None:
        earlier = [card for ids in marks.values() for card in ids]
    # Only this connection sees the view. Quote even a malformed Card id as data, not SQL.
    quoted, = conn.execute("SELECT quote(?)", (json.dumps(earlier),)).fetchone()
    conn.execute(f"CREATE TEMP VIEW {'factonio_tasks' if writable else 'tasks'} AS "
                 f"SELECT rowid AS rowid, * FROM main.tasks WHERE id NOT IN (SELECT value FROM json_each({quoted}))")


def backup_file(path: Path) -> Path:
    """A backup may be given by its name alone, as the pages show it: they never name a folder of this computer."""
    return store.ledger_path().parent / "backups" / path if len(path.parts) == 1 and not path.exists() else path


def _sides(trail: Path) -> list[Path]:
    return [side for suffix in ("-wal", "-shm", "-journal") if store.regular_file(side := trail.with_name(trail.name + suffix))]


def _keep(state: store.Cutoff, folder: Path, status: str) -> None:
    if store.regular_file(state.trail):
        _keep_trail(state.trail, folder, status)
    for key, conn in state.boards.items():
        _save_database(conn, folder / ("kanban.db" if key == state.primary else f"kanban-{key}.db"))
    registry = state.live.with_name("repos.json")
    if store.regular_file(registry):
        shutil.copyfile(registry, folder / registry.name)


def _save_database(conn: sqlite3.Connection, target: Path) -> None:
    target.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(target)) as dest:
        conn.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")


def _keep_trail(trail: Path, folder: Path, state: str) -> None:
    """A checked copy of the old Trail; of a damaged or empty one, its exact bytes."""
    if state == "damaged" or not trail.stat().st_size:
        for part in (trail, *_sides(trail)):
            shutil.copyfile(part, folder / part.name)
            (folder / part.name).chmod(0o600)
    else:
        with closing(_open_trail(trail)) as old:
            _save_database(old, folder / trail.name)


def archive_path(identity: str) -> Path:
    return store.ledger_path().parent / f"switch-{identity}" / "trail.db"


def _returnable(trail: Path, first: store.Event | None) -> None:
    if not first:
        raise store.LedgerUnavailable("There is no completed switch to take back.")
    archive = archive_path(first.id)
    if not store.regular_file(archive) or archive.stat().st_mode & 0o222:
        raise store.LedgerUnavailable("There is no verified read-only Trail to return. Keep using this version.")
    if store.regular_file(trail):
        if not store.returning(trail, first.id):
            raise store.late(trail)
    else:
        for side in _sides(trail):
            original = archive.with_name(side.name)
            if not store.regular_file(archive.with_name("returning")) or not store.regular_file(original) or not filecmp.cmp(
                    original, side, shallow=False):
                raise store.late(side)


def _switch_back(state: store.Cutoff, decision: store.New) -> dict[str, str]:
    first, live, trail = state.first, state.live, state.trail
    assert first
    archive = archive_path(first.id)
    saved = live.with_name(f"replaced-{first.id}.db")
    with TemporaryDirectory(dir=live.parent) as temp:
        folder = Path(temp)
        snapshot = folder / saved.name
        state.save_return(snapshot, decision)
        snapshot.replace(saved)
        _returnable(trail, first)
        if not store.regular_file(trail):
            parts = [*_sides(archive), archive]
            for part in parts:
                store.checked_restore(part, folder / part.name, first.data["trail"])
            marker = folder / "returning"
            marker.write_text(str((folder / trail.name).stat().st_ino))
            marker.replace(archive.parent / marker.name)
            for part in parts:  # SQLite must never see the main file before its committed WAL.
                (folder / part.name).rename(live.parent / part.name)
        store.finish_return(live, first)
    return {"replaced": str(saved)}


def cards_mark(connections: dict[str, sqlite3.Connection]) -> dict[str, list[str]]:
    return {key: [r[0] for r in conn.execute("SELECT id FROM tasks ORDER BY id")] for key, conn in connections.items()}


def _retire(first: store.Event, folder: Path) -> Path:
    trail = folder.parent / "trail.db"
    archive = folder / trail.name
    missing = first.data["trail"] == "missing"
    if missing == store.regular_file(trail):
        raise store.LedgerUnavailable("The Trail changed during the backup. Run `hermes factonio ledger switch` again.")
    with ExitStack() as stack:
        if first.data["trail"] == "damaged":
            for side in _sides(trail):  # part of what may still be recovered from it
                side.rename(folder / side.name)
        elif not missing and trail.stat().st_mode & 0o222 and trail.stat().st_size:
            old = stack.enter_context(closing(_open_trail(trail, writable=True)))
            old.execute("PRAGMA journal_mode=DELETE")
            old.execute("BEGIN EXCLUSIVE")
        store.no_sidecars(trail)
        with store.boards() as fresh:
            if cards_mark(fresh) != first.data["boards"] or any(r["status"] not in INACTIVE_CARD_STATUSES
                    for conn in fresh.values() for r in store.cards(conn)):
                raise store.LedgerUnavailable("A board changed during the backup. Run `hermes factonio ledger switch` again.")
        if missing:
            (folder / "missing").touch(mode=0o400)
            return folder
        trail.chmod(0o400)
        trail.rename(archive)
        return archive


def previous_ledger(live: Path, first: store.Event | None) -> Path:
    trail = live.with_name("trail.db")
    if not first:
        if store.era_on_disk(live):
            raise store.NotReady(store.loss_message(live))
        if not store.regular_file(trail):
            if store.regular_file(live) or not store.has_cards():
                raise store.LedgerUnavailable("No old Trail. This installation needs no switch.")
            if live.with_suffix(".lock").stat().st_size or store.backup_age() is not None:
                raise store.NotReady(store.loss_message(live))
        return live
    archive = archive_path(first.id)
    if not store.regular_file(trail):
        raise store.LedgerUnavailable("Already switched.")
    if store.regular_file(archive) or first.data["trail"] == "missing" or any(
            event.seq > 1 for events in store.switch_histories(live).values() for event in events):
        raise store.late(trail)
    backup = archive.parent / "backup"
    if not store.regular_file(backup / trail.name) or first.data["previous"] != store.regular_file(backup / live.name):
        raise store.LedgerUnavailable("The original backup is incomplete. Recover the switch folder before retrying.")
    _rejoin(trail, archive)
    return backup / live.name


def _rejoin(trail: Path, archive: Path) -> None:
    # Publication stopped between side-file moves. Reassemble the source before reading or backing it up again.
    for side in _sides(archive):
        original = trail.with_name(side.name)
        if store.regular_file(original):
            raise store.LedgerUnavailable(f"Two copies of {side.name} remain. Compare {side} and {original} before retrying.")
        side.rename(original)


@contextmanager
def locked(action: str) -> Iterator[store.Cutoff]:
    with store.switch_files() as (live, first):
        if action == "switch-back":
            _returnable(live.with_name("trail.db"), first)
            previous = live
        else:
            if first and store.returning(live.with_name("trail.db"), first.id):
                store.finish_return(live, first)
                first = None
            previous = previous_ledger(live, first)
        with store.boards() as boards:
            primary = board.board_id()
            if primary not in boards:
                raise store.LedgerUnavailable("Cannot switch without the board.")
            yield store.Cutoff(live, primary, boards, store.switch_histories(previous), first, previous, _keep, _retire, _switch_back)


def check_current_work(workstream: str) -> None:
    # This is only a better explanation. The handler still owns the health check and unknown-state response.
    try:
        if not store.era_on_disk(store.ledger_path()):
            return
        first = store.current_era()
        if not first or store.read(workstream):
            return
    except (store.LedgerUnavailable, OSError):
        return
    earlier = {card for ids in first.data["boards"].values() for card in ids}
    conn = board.open_kanban_ro(board.resolve_kanban_db_path(), strict=True, whole_board=True)
    if conn is not None:
        with closing(conn):
            ids = {row["id"] for row in store.cards(conn) if row["workstream"] == workstream}
            if ids and ids <= earlier:
                raise store.LedgerUnavailable(f"{workstream} is from before the switch. Start new work from the original request.")


def trail_stamp(path: Path) -> list[str]:
    """Bind even undecodable bytes on both reads, before any SQLite recovery on a copy."""
    stamps = []
    for part in (path, *_sides(path)):
        if store.regular_file(part):
            with part.open("rb") as source:
                stamps.append(part.name + hashlib.file_digest(source, "sha256").hexdigest())
    return stamps


def _validate_row(row: tuple[Any, ...]) -> None:
    "".join(row).encode()  # Reject bad text and non-text columns, but keep reading other rows.
    if not isinstance(json.loads(row[6]), dict):
        raise ValueError


def trail_rows(path: Path) -> tuple[str, list[tuple[Any, ...]]]:
    if not store.regular_file(path):
        store.no_sidecars(path)
        return "missing", []
    if not path.stat().st_size:
        return ("damaged" if _sides(path) else "empty"), []
    # Even a read-only SQLite connection may rewrite the shared WAL index. Inspect a private copy.
    with TemporaryDirectory(dir=path.parent) as temp:
        _keep_trail(path, Path(temp), "damaged")
        rows: list[tuple[Any, ...]] = []
        status = "read"
        try:
            with closing(_open_trail(Path(temp) / path.name, writable=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.text_factory = lambda raw: raw.decode(errors="surrogateescape")
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    status = "damaged"
                columns = {row[1] for row in db.execute("PRAGMA table_info(decisions)")}
                name = "tenant" if "tenant" in columns and "workstream" not in columns else "workstream"  # until v0.4.2
                query = (f"SELECT id, {name}, repo_slug, decision, result, card_id, evidence_json, ts, phase, actor, why "
                         "FROM decisions NOT INDEXED WHERE id NOT IN (SELECT supersedes_id FROM decisions NOT INDEXED "
                         "WHERE supersedes_id IS NOT NULL) ORDER BY rowid")
                for row in db.execute(query):
                    try:
                        _validate_row(row)
                    except (TypeError, ValueError, RecursionError):
                        status = "damaged"
                        if isinstance(row[1], str):
                            rows.append(("", row[1], "", "", "", "", "{}"))
                    else:
                        rows.append(row[:7])
        except (UnicodeError, sqlite3.DatabaseError) as exc:
            # Errors in the private copy's contents are damage. Resource failures are not evidence about the Trail.
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                    sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN):
                raise
            status = "damaged"
        return status, rows
