"""Append-only SQLite event ledger for the root Hermes home."""

from pathlib import Path

from .store import (
    PREVIOUS, TYPES, Event, KeyReused, LedgerUnavailable, New, append, histories, latest_id, ledger_path, present,
    read, restore, save_backup,
)

__all__ = ["PREVIOUS", "TYPES", "Event", "KeyReused", "LedgerUnavailable", "New", "append", "ledger_path",
           "histories", "latest_id", "present", "read", "restore", "back_up", "KEEP_BACKUPS"]
KEEP_BACKUPS = 10


def back_up() -> Path:
    return save_backup(KEEP_BACKUPS)
