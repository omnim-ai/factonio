"""The title a Build gave its local Change, as the subject of the commit that lands it."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from typing import Any, Optional

from ..foundation.store_kanban import PathLike, RoOpener, open_kanban_ro
from ..foundation.vocabulary import contains_holdout_reference

BUILD_TITLE_MAX_LEN = 200
_TITLE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def valid_build_title(value: Any) -> Optional[str]:
    """``value`` stripped when it is a usable commit subject (1..`BUILD_TITLE_MAX_LEN` characters, valid UTF-8, no
    control / line-separator character, no Information Barrier reference), else ``None``."""
    if not isinstance(value, str):
        return None
    title = value.strip()
    try:
        title.encode("utf-8")
    except UnicodeEncodeError:
        return None
    if not 1 <= len(title) <= BUILD_TITLE_MAX_LEN or _TITLE_CONTROL_RE.search(title):
        return None
    return None if contains_holdout_reference(title) else title


def query_local_build_title(
    db_path: PathLike, *, repo: str, branch: str, open_ro: Optional[RoOpener] = None,
) -> Optional[str]:
    """The `valid_build_title` ``pr_title`` of the newest completed run whose metadata is ``phase: build`` for exactly
    ``repo`` and ``branch`` (read-only; the exact match is filtered in SQL before the bound, so newer runs of other
    branches never displace it). ``None`` when there is none, its title is invalid, or `kanban.db` is missing or
    unreadable."""
    try:
        conn = (open_ro or open_kanban_ro)(db_path)
        if conn is None:
            return None
        with closing(conn):
            rows = conn.execute(
                "SELECT metadata FROM task_runs WHERE outcome = 'completed' AND CASE WHEN json_valid(metadata) THEN "
                "json_extract(metadata, '$.phase') = 'build' AND json_extract(metadata, '$.repo') = ? "
                "AND json_extract(metadata, '$.branch') = ? END ORDER BY ended_at DESC, id DESC LIMIT 20",
                (repo, branch),
            ).fetchall()
    except (sqlite3.Error, OSError):
        return None
    for row in rows:
        try:
            meta = json.loads(row[0]) if isinstance(row[0], str) else None
        except (ValueError, TypeError, RecursionError):  # corrupt or too deeply nested to decode: not a title
            continue
        if isinstance(meta, dict) and (meta.get("phase"), meta.get("repo"), meta.get("branch")) == ("build", repo, branch):
            return valid_build_title(meta.get("pr_title"))
    return None
