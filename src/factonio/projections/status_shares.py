"""`GET /status` ``unresolved_attention`` shares a cold `/v2` read decided (`workstreams.load_scope`), reused by
`GET /status` only at exactly the store state that read saw (process-local `memo` slot, no disk I/O)."""

from __future__ import annotations

import os
from collections.abc import Hashable, Mapping
from typing import Optional

from .. import trail
from ..foundation.store_kanban import resolve_kanban_db_path
from . import memo
from .watermark import Watermark


def status_shares_key(paths: tuple[str, str]) -> tuple[str, str, str]:
    """Memo key of the per-workstream `GET /status` ``unresolved_attention`` shares (resolved store paths)."""
    return ("status_unresolved", paths[0], paths[1])


def status_version(mark: Watermark) -> Hashable:
    """The `GET /status` ``counts`` memo version: `kanban.db` / `trail.db` watermark, lineage and registry."""
    return (mark.k, mark.t, mark.lin, mark.fingerprints()["r"])


def status_shares(mark: Watermark) -> Optional[Mapping[str, int]]:
    """``{workstream: unresolved_attention}`` a read decided at exactly ``mark``'s store state, else ``None``."""
    paths = (os.path.realpath(resolve_kanban_db_path()), os.path.realpath(trail.trail_db_path()))
    shares: Optional[Mapping[str, int]] = memo.peek(status_shares_key(paths), status_version(mark))
    return shares
