"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal, overload
from .store import (
    DAMAGED_RECORD as DAMAGED_RECORD,
    PREVIOUS, TYPES, Event, KeyReused, LedgerUnavailable, New, append, histories, latest_id, ledger_path, present,
    backup_age, commands as commands, new_id as new_id, preview_restore, read, restore, save_backup, view_anchors,
)


from .owed import delayed as delayed, outstanding as outstanding


def attempts(events: list[Event], kind: str) -> list[tuple[Event, Event | None]]:
    ends = {e.cause: e for e in events if e.type == "action.settled"}
    return [(e, ends.get(e.id)) for e in reversed(events)
            if e.type == "action.requested" and e.data["kind"] == kind]


def check_location(check: Callable[[Path], Path]) -> None:
    check(ledger_path())


__all__ = ["PREVIOUS", "TYPES", "Event", "KeyReused", "LedgerUnavailable", "New", "append", "ledger_path",
           "histories", "latest_id", "view_anchors", "present", "read", "preview_restore", "restore", "backup_age", "back_up", "KEEP_BACKUPS"]
KEEP_BACKUPS = 10


@overload
def back_up(*, daily: Literal[False] = False) -> Path: ...


@overload
def back_up(*, daily: bool) -> Path | None: ...


def back_up(*, daily: bool = False) -> Path | None:
    """Daily ticks reuse a recent backup or skip an unused home. Manual requests always make a copy."""
    return save_backup(KEEP_BACKUPS, daily=daily)
