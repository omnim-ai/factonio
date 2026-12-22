"""The records behind every owner question, read once and watched (thin read-only shell of `decision_obligations`).

`read_live` is one global read: the memoized Workstream views, registered Harnesses and the ordered owner events
beside them. `Mark` is what decides whether any of those records moved since; a writer compares it inside its own
transaction before it trusts an earlier read.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..foundation.store_kanban import current_board
from ..foundation.vocabulary import DECISION_REQUEST_DECISIONS
from ..harness.approval import approval_revisions, approvals_store_path
from ..verification import decision_requests as core
from . import memo, repos, watermark
from .decision_obligations import Sources, obligations, unestablished
from .watermark import StoreUnavailableError as StoreUnavailableError

# Owner events that can bring identical facts back: a countersign withdrawn, a reviewer policy restored.
_REOPENING = ("countersign_rejection", "countersign_specialist", "update_specialist_policy")
_LEDGER_KINDS = ", ".join(f"'{name}'" for name in DECISION_REQUEST_DECISIONS)


@dataclass(frozen=True)
class Mark:
    """What decides whether the governing records moved: the newest Kanban event and Trail row outside the ledger, the
    file-backed settings and gate snapshots, and every Harness file."""

    kanban: tuple[str, int]
    trail: int
    files: tuple[tuple[str, str], ...]
    harness: tuple[tuple[str, str], ...]


def _change_token(*paths: Path) -> str:
    """Inode and change time of each file: a rewrite with the old bytes still moves it."""
    out = []
    for path in paths:
        try:
            st = os.stat(path)
            out.append(f"{st.st_ino}:{st.st_size}:{st.st_ctime_ns}")
        except OSError:
            out.append("absent")
    return ";".join(out)


def _harness_tokens(registry: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """Per slug: its manifest files' change token and its own approval revision, so only a change of this
    Repository's approval asks for a fresh review of its waiting grant. A store that cannot prove its revisions
    falls back to its change token. Any program may write the manifest files and leaves no record, so even an equal
    rewrite of one asks for a fresh review: it may have changed and returned."""
    try:
        approved = approval_revisions(f"repo:{slug}" for slug in registry)
    except (OSError, ValueError):
        approved = {}
    unproven = "" if approved else "unproven:" + _change_token(approvals_store_path())
    out = {}
    for slug, entry in registry.items():
        raw = entry.get("path")
        root = Path(raw).expanduser() / ".factonio" if isinstance(raw, str) and raw.strip() else None
        files = () if root is None else (root / "harness.json", root / "verify.md")
        out[slug] = f"{_change_token(*files)};{approved.get(f'repo:{slug}', unproven)}"
    return out


def read_mark() -> Mark:
    """`watermark.StoreUnavailableError` when a governing store cannot be read."""
    try:
        with watermark.open_kanban() as kconn, watermark.open_trail() as tconn:
            newest = None if tconn is None or not watermark.has_table(tconn, "decisions") else tconn.execute(
                f"SELECT rowid FROM decisions WHERE decision NOT IN ({_LEDGER_KINDS}) ORDER BY rowid DESC LIMIT 1").fetchone()
            kanban = (watermark.store_identities()[0], watermark.kanban_max_event_id(kconn))
        files = watermark.read_fingerprints()
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(watermark.STORE_UNAVAILABLE) from exc
    return Mark(kanban, 0 if newest is None else int(newest[0]), files,
                tuple(sorted(_harness_tokens(repos.read_registry()).items())))


def _events(mark: Mark) -> dict[tuple[str, str, str], int]:
    def read() -> dict[tuple[str, str, str], int]:
        names = ", ".join(f"'{name}'" for name in _REOPENING)
        change = "CASE WHEN json_valid(evidence_json) THEN json_extract(evidence_json, '$.change_id') END"
        with watermark.open_trail() as tconn:
            if tconn is None or not watermark.has_table(tconn, "decisions"):
                return {}
            rows = tconn.execute(f"SELECT decision, lower(COALESCE(repo_slug, '')), COALESCE({change}, ''), MAX(rowid) "
                                 f"FROM decisions WHERE decision IN ({names}) GROUP BY 1, 2, 3").fetchall()
        return {(str(d), str(r), str(c)): int(n) for d, r, c, n in rows}

    try:
        found: dict[tuple[str, str, str], int] = memo.get_or_compute(
            ("decision_events", str(watermark.store_identities()[1])), mark.trail, read)
        return found
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(watermark.STORE_UNAVAILABLE) from exc


@dataclass(frozen=True)
class Reading:
    """One global inbox read and the obligations it proves."""

    mark: Mark
    scope: Any  # `workstreams.ScopeRead`
    roots: tuple[str, ...]
    repos_version: Any
    repos: Mapping[str, Any]
    sources: Sources

    def live(self) -> dict[str, core.Governing]:
        return obligations(self.scope.views, self.repos, self.sources, self.roots, self.scope.loose_replies)

    def unknown(self) -> frozenset[tuple[str, str]]:
        return unestablished(self.repos)


LoadScope = Callable[..., Any]  # `workstreams.load_scope`, handed in by the adapter that composes the read


def read_live(load_scope: LoadScope, focus_session: Optional[str] = None) -> Reading:
    """The governing records of every obligation, read once (memoized views). Read-only."""
    mark = read_mark()
    scope = load_scope(None, focus_session=focus_session)
    roots = watermark.host_roots(repos.read_registry())
    version, payload = repos.load_repos_versioned()
    return Reading(mark, scope, roots, version, payload, Sources(current_board(), _events(mark), dict(mark.harness)))
