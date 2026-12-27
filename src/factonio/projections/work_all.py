"""`GET /v2/work/all`: every Workstream, history included, one row each by the week it was created (Pure Core).

`all_view` filters the entries of `work.work_index` (Repository, status, search), has each match placed by the caller
(`work.history_row`), then cuts one page of the whole result.
The search is a literal, case-insensitive substring of what a response serves: title, slug, Unit and planned titles, and
Change numbers. Weeks start on Monday in the reader's time zone. Counts cover the whole result, never the page. A cursor
names its filters and the exact rows of the result it was cut from: with other filters it is refused, and once any of those
rows changed it is stale, so no two pages mix.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, NamedTuple, Optional, Protocol
from zoneinfo import ZoneInfo

from . import taxonomy

QUERY_PARAMS: tuple[str, ...] = ("repo", "status", "q", "tz", "limit", "before")
LIMIT_DEFAULT, LIMIT_MAX = 50, 200
SEARCH_MAX = 200
STATUSES: tuple[str, ...] = tuple(dict(taxonomy.WORKSTREAM_STATUSES))
STALE = "The history changed since this page was read. Start again from the first page."
_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}")
_ZONE_RE = re.compile(r"[A-Z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+){0,2}")  # never a host's own ``localtime``, ``posix/`` or ``right/``
_CURSOR_RE = re.compile(r"([1-9][0-9]{0,8})\.([0-9a-f]{16})\.([0-9a-f]{32})")
_NUMBER_RE = re.compile(r"#?([0-9]+)", re.ASCII)


class StaleSnapshot(Exception):
    """The result a cursor was cut from is not the current one."""


class Repository(Protocol):
    """What the filter needs of `work.RepoFilter`."""

    @property
    def full_name(self) -> str: ...

    def matches(self, repo: Any) -> bool: ...


Entry = Mapping[str, Any]
# The served row of an entry, and whether a fact it is placed by could not be read.
Placed = Callable[[Entry], tuple[dict[str, Any], bool]]


class AllQuery(NamedTuple):
    repo: Optional[Repository] = None
    status: Optional[str] = None
    q: Optional[str] = None  # trimmed and casefolded
    tz: str = "UTC"
    limit: int = LIMIT_DEFAULT
    offset: int = 0
    snapshot: Optional[str] = None  # of the page before; ``None`` on the first


def _digest(value: Any, chars: int) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()[:chars]


def _filters(query: AllQuery, offset: int) -> str:
    return _digest([query.repo and query.repo.full_name, query.status, query.q, query.tz, offset], 16)


def _zone(name: str) -> tzinfo:
    """The IANA zone ``name``; ``ValueError`` when it is none this host knows."""
    if name == "UTC":  # known without the host's zone files
        return timezone.utc
    try:
        if _ZONE_RE.fullmatch(name):
            return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        pass
    raise ValueError("tz must be an IANA time zone name.")


def _search(raw: str) -> str:
    text = raw.strip()
    if not 0 < len(text) <= SEARCH_MAX or "\0" in text:
        raise ValueError(f"q must have 1 to {SEARCH_MAX} characters besides surrounding spaces.")
    return text.casefold()


def parse_query(params: Mapping[str, str], repo: Optional[Repository]) -> AllQuery:
    """The query of ``params`` (already restricted to `QUERY_PARAMS`; ``repo``: its Repository); ``ValueError`` names the
    bad one, a cursor of other filters included."""
    limit = params.get("limit", str(LIMIT_DEFAULT))
    if not _LIMIT_RE.fullmatch(limit) or int(limit) > LIMIT_MAX:
        raise ValueError(f"limit must be an integer 1..{LIMIT_MAX}.")
    status, zone = params.get("status"), params.get("tz", "UTC")
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}.")
    _zone(zone)
    query = AllQuery(repo, status, _search(params["q"]) if "q" in params else None, zone, int(limit))
    if "before" not in params:
        return query
    cursor = _CURSOR_RE.fullmatch(params["before"])
    if cursor is None or _filters(query, int(cursor[1])) != cursor[2]:
        raise ValueError("before must be the next_cursor of a page with the same filters.")
    return query._replace(offset=int(cursor[1]), snapshot=cursor[3])


def week_start(created_ms: Optional[int], zone: tzinfo) -> Optional[str]:
    """The Monday (ISO date) of the week of ``created_ms`` in ``zone``; ``None`` for an unknown or impossible time."""
    if created_ms is None:
        return None
    try:
        day = datetime.fromtimestamp(created_ms // 1000, zone).date()
        return (day - timedelta(days=day.weekday())).isoformat()
    except (OverflowError, ValueError, OSError):
        return None


def _is_found(entry: Entry, q: str) -> bool:
    number = _NUMBER_RE.fullmatch(q)
    found = entry["search"]
    return any(q in text for text in found["texts"]) or (number is not None and any(number[1] in n for n in found["numbers"]))


def _is_listed(entry: Entry, query: AllQuery) -> bool:
    return (query.repo is None or query.repo.matches(entry["repo"])) and query.status in (None, entry["status"])


def all_view(entries: Sequence[Entry], placed: Placed, query: AllQuery) -> dict[str, Any]:
    """The response body: ``query``'s page, newest created first (slug on ties, unknown times last), in weeks that carry
    their whole count. ``partial``: the pause state or the plan of a matching open Workstream could not be read, or a
    Workstream the search does not find, Done or not, has a text that could not be read, so it may match.
    `StaleSnapshot` when the rows are not those the cursor was cut from."""
    zone = _zone(query.tz)
    dated, partial = [], False
    for entry in entries:
        if not _is_listed(entry, query):
            continue
        if query.q is None or _is_found(entry, query.q):
            row, unread = placed(entry)
            dated.append((week_start(entry["created_ms"], zone), row))
        else:
            unread = entry["search"]["unread"]
        partial = partial or unread
    dated.sort(key=lambda d: (d[0] is None, -(d[1]["created_ms"] or 0), d[1]["workstream"]))
    snapshot = _digest(dated, 32)
    if query.snapshot not in (None, snapshot):
        raise StaleSnapshot(STALE)
    counts = Counter(start for start, _ in dated)
    end = query.offset + query.limit
    weeks: dict[Optional[str], list[dict[str, Any]]] = {}
    for start, row in dated[query.offset:end]:
        weeks.setdefault(start, []).append(row)
    more = end < len(dated)
    return {"weeks": [{"start": start, "count": counts[start], "rows": rows} for start, rows in weeks.items()],
            "total_count": len(dated), "has_more": more,
            "next_cursor": f"{end}.{_filters(query, end)}.{snapshot}" if more else None,
            "partial": partial}
