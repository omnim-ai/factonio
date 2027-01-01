"""Read Change closures on their original Trail snapshot."""
import sqlite3
from typing import Any, Optional

from ..foundation.validators import validate_repo_path
from .store import enrich


def _same_change(stored: Any, wanted: Any) -> bool:
    """Same Change id and type: a positive number (never a bool) or an exact local branch name."""
    if isinstance(stored, bool) or isinstance(wanted, bool) or type(stored) is not type(wanted):
        return False
    return isinstance(stored, (int, str)) and bool(stored) and stored == wanted


def _same_repo(stored: Any, wanted: Any) -> bool:
    """Case-insensitive equality of two valid ``group/.../repo`` paths (never a lossy slug comparison)."""
    try:
        return validate_repo_path(stored).lower() == validate_repo_path(wanted).lower()
    except ValueError:
        return False


_CLOSINGS_SQL = (
    "SELECT * FROM decisions WHERE decision IN ('close_change', 'close_pr') ORDER BY ts DESC, rowid DESC"
)
_CLOSED_FLAGS = ("closed", "change_closed", "change_already_closed")


def closed_record(conn: sqlite3.Connection, repo: Any, change_id: Any) -> Optional[dict[str, Any]]:
    """The newest unsuperseded ``close_change`` (or historical ``close_pr``) row of (``repo``, numbered ``change_id``)
    on the caller's ``conn`` that recorded the Change closed: any result but ``refused`` / ``error``, or one whose
    evidence says it was (e.g. a partial close)."""
    for row in enrich(conn, conn.execute(_CLOSINGS_SQL).fetchall()):
        ev = row["evidence"] if isinstance(row["evidence"], dict) else {}
        number = ev.get("change_id", ev.get("pr_number"))  # historical ``close_pr`` rows named ``pr_number``
        if row.get("is_superseded") is False and _same_repo(ev.get("repo"), repo) and _same_change(number, change_id) \
                and (row.get("result") not in ("refused", "error") or any(ev.get(k) is True for k in _CLOSED_FLAGS)):
            return row
    return None
