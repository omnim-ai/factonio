"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Literal, overload
from .store import (
    PREVIOUS, TYPES, Event, KeyReused, LedgerUnavailable, New, append, histories, latest_id, ledger_path, present,
    backup_age, preview_restore, read, restore, save_backup,
)


def check_location(check: Callable[[Path], Path]) -> None:
    check(ledger_path())


__all__ = ["PREVIOUS", "TYPES", "Event", "KeyReused", "LedgerUnavailable", "New", "append", "ledger_path",
           "histories", "latest_id", "present", "read", "preview_restore", "restore", "backup_age", "back_up", "KEEP_BACKUPS"]
KEEP_BACKUPS = 10


@overload
def back_up(*, daily: Literal[False] = False) -> Path: ...


@overload
def back_up(*, daily: bool) -> Path | None: ...


def back_up(*, daily: bool = False) -> Path | None:
    """Daily ticks reuse a recent backup or skip an unused home. Manual requests always make a copy."""
    return save_backup(KEEP_BACKUPS, daily=daily)
