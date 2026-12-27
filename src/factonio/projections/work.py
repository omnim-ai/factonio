"""`GET /v2/work/active`: every Workstream that is not history, once, in the group that says what it needs; and the
``work_view`` of one Workstream's detail, from the same facts (Pure Core). `work_all` pages the whole history of the same rows.

`work_index` folds the views of one `workstreams.load_scope` read and its global inbox into lightweight entries; `active_view` groups
them for one request from what no view version keys: the pause states, the clock and the Repository filter. Pending
decisions win over every other fact. A Workstream is ``finished`` or ``idle`` only on complete evidence: anything unread
or unconfirmed keeps it visible in ``in_progress`` with the doubt named, and so does activity whose time no store
recorded, unless it is bounded to 14 days ago. A plan that only cannot be matched to the started
Units is named too, but quiet work still folds as ``idle``. Counts always cover the whole matching set.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from . import inbox, taxonomy, work_done
from .pins import digest
from .work_facts import is_finished, search_text
from .workstream_pause import PAUSED_LABEL

QUERY_PARAMS: tuple[str, ...] = ("repo",)
GROUPS: tuple[str, ...] = ("needs_you", "in_progress", "finished", "idle", "maintenance")
IDLE_MS = 14 * 86_400_000
FINISHED_LABEL = "Finished"
_LANE_LABELS: dict[str, str] = dict(taxonomy.INBOX_LANES)
_TYPE_LABELS: dict[str, str] = dict(taxonomy.INTERVENTION_TYPES)
LOOSE_ROW_PREFIX = "item:"  # no Workstream slug holds a ``:``, so the row of a loose item never shares a Workstream's id
_SETTLED_ACTIVITY = frozenset({"merged", "closed"})
_ROW_KEYS = ("id", "workstream", "title", "repo", "status", "created_ms", "latest_activity_ms", "progress", "items")

Entry = dict[str, Any]
# A view's detail with its Units' needs and status lines decided by its inbox items (`workstreams.with_attention`).
Attention = Callable[[inbox.WorkstreamView], Mapping[str, Any]]


class WorkIndex(NamedTuple):
    workstreams: list[Entry]
    loose: list[Entry]  # one per inbox item no served Workstream owns


class RepoFilter(NamedTuple):
    slug: str
    full_name: str  # lowercase ``owner/name``

    def matches(self, repo: Any) -> bool:
        return isinstance(repo, str) and repo.strip().lower() in (self.slug.lower(), self.full_name)


# --- entries (one per read) --------------------------------------------------------------------------------------


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _item_ref(item: Mapping[str, Any]) -> dict[str, Any]:
    kind = item["kind"]
    label = _TYPE_LABELS.get((item.get("intervention") or {}).get("type", "")) if kind == "reply_blocked" else None
    return {"id": item["id"], "unit_key": item["unit_key"], "lane": item["lane"],
            "label": label or inbox.KIND_LABELS[kind]}


def _pending(items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [i for i in items if i["lane"] == "needs_you"]


def _decision_line(items: Sequence[Mapping[str, Any]]) -> str:
    """The one decision's label, else how many there are and where: ``4 decisions · 2 Units + 1 question``."""
    if len(items) == 1:
        return str(items[0]["label"])
    units = len({i["unit_key"] for i in items if i["unit_key"] is not None})
    rest = sum(1 for i in items if i["unit_key"] is None)
    where = [_count(units, "Unit", "Units")] if units else []
    if units and rest:
        where.append(_count(rest, "question", "questions"))
    return " · ".join(filter(None, [_count(len(items), "decision", "decisions"), " + ".join(where)]))


def _progress(detail: Mapping[str, Any]) -> Optional[dict[str, int]]:
    """Settled Units of all known ones; ``None`` while no plan or planned count says how many there will be."""
    plan, units = detail["dependency_plan"], detail["units"]
    total = len(plan["nodes"]) + len(plan["outside_unit_keys"]) if plan else detail["planned_units"]
    if not total:
        return None
    return {"done": sum(1 for u in units if u["activity"] in _SETTLED_ACTIVITY), "total": max(total, len(units))}


def _activity_line(detail: Mapping[str, Any]) -> str:
    """What the Workstream is doing: its first unsettled Unit's served phase sentence, else the running framing step,
    else its served reason or status."""
    line = next((u["status_line"] for u in detail["units"] if u["activity"] not in _SETTLED_ACTIVITY), None)
    step = next((s["label"] for s in detail["framing_steps"] if s["status"] == "running"), None)
    return str(line or step or detail["status_reason"] or detail["status_label"])


def _workstream_entry(detail: Mapping[str, Any], facts: Mapping[str, Any], items: Sequence[Mapping[str, Any]],
                      public: Callable[[str], str]) -> Entry:
    kept = ("workstream", "title", "repo", "status", "status_label", "created_ms", "latest_activity_ms")
    return {**{k: detail[k] for k in kept}, "id": detail["workstream"], "progress": _progress(detail),
            "line": _activity_line(detail), "closed": facts["closed"] is True, "facts": facts["work"],
            "items": [_item_ref(i) for i in items], "search": search_text(detail, facts["work"], public)}


def _loose_entry(item: Mapping[str, Any]) -> Entry:
    ref = _item_ref(item)
    return {"id": f"{LOOSE_ROW_PREFIX}{item['id']}", "workstream": None, "title": item["title"], "repo": item["repo"], "status": None,
            "status_label": _LANE_LABELS[item["lane"]], "created_ms": item["created_ms"], "latest_activity_ms": None,
            "progress": None, "line": item["lane_reason"] or ref["label"], "items": [ref]}


def _partition(items: Sequence[Mapping[str, Any]], owners: Iterable[str], field: str
               ) -> tuple[dict[str, list[Mapping[str, Any]]], list[Mapping[str, Any]]]:
    """``items`` by the key of ``owners`` their ``field`` names, and those it names none of; both in the given order."""
    owned: dict[str, list[Mapping[str, Any]]] = {key: [] for key in owners}
    loose: list[Mapping[str, Any]] = []
    for item in items:
        mine = owned.get(item[field]) if item[field] is not None else None
        (loose if mine is None else mine).append(item)
    return owned, loose


def work_index(views: Sequence[inbox.WorkstreamView], items: Sequence[Mapping[str, Any]],
               attention: Attention, public: Callable[[str], str] = str) -> WorkIndex:
    """Every Workstream of ``views`` with its own ``items`` (already in `inbox.order_items` order), and one loose entry
    per item that none of them owns, so no item is dropped or shown twice. ``public``: how a response serves a text."""
    owned, loose = _partition(items, (view[0]["workstream"] for view in views), "workstream")
    return WorkIndex([_workstream_entry(attention(v), v[1], owned[v[0]["workstream"]], public) for v in views],
                     [_loose_entry(item) for item in loose])


# --- groups (one per request) -------------------------------------------------------------------------------------


def _blocking_doubt(entry: Entry, paused: Optional[bool]) -> Optional[str]:
    """The first unknown fact that keeps an open Workstream in ``in_progress``, in words; ``None`` when nothing does."""
    facts = entry["facts"]
    if paused is None:
        return "Pause state unknown"
    if facts["plan"] == "unreadable":
        return "Plan could not be read"
    if facts["unconfirmed"] and not facts["running"]:  # a running Unit's new Change is simply not read yet
        return "Change state not confirmed"
    return "Last activity unknown" if entry["latest_activity_ms"] is None else None


def _is_quiet(since_ms: Optional[int], now_ms: int) -> bool:
    return since_ms is not None and now_ms - since_ms >= IDLE_MS


def doubt(entry: Entry, paused: Optional[bool], now_ms: int) -> Optional[str]:
    """What is unknown about an open Workstream, in words: `_blocking_doubt`, else activity without a recorded time that
    may be newer than an old last one; then a plan its Units do not confirm."""
    facts = entry["facts"]
    undated = _is_quiet(entry["latest_activity_ms"], now_ms) and not _is_quiet(facts["undated_ms"], now_ms)
    known = _blocking_doubt(entry, paused) or ("Last activity not confirmed" if undated else None)
    return " · ".join(filter(None, [known, "Plan not confirmed" if facts["plan"] == "unproven" else None])) or None


def group_of(entry: Entry, paused: Optional[bool], now_ms: int) -> Optional[str]:
    """The one `GROUPS` code of a Workstream entry; ``None`` when it belongs only to history."""
    lanes = {i["lane"] for i in entry["items"]}
    if "needs_you" in lanes:
        return "needs_you"
    if entry["closed"]:
        return "maintenance" if lanes else None
    facts = entry["facts"]
    if paused is False and is_finished(False, facts, lanes, entry["latest_activity_ms"] is not None):
        return "finished"
    if paused or facts["running"] or "handled" in lanes or _blocking_doubt(entry, paused) is not None:
        return "in_progress"
    return "idle" if all(_is_quiet(t, now_ms) for t in (entry["latest_activity_ms"], facts["undated_ms"])) else "in_progress"


def _row(entry: Entry, group: Optional[str], paused: Optional[bool], now_ms: int) -> dict[str, Any]:
    pending = _pending(entry["items"])
    done = group == "finished"  # proven whatever its last activity
    unknown = doubt(entry, paused, now_ms) if entry["workstream"] is not None and not entry["closed"] and not done else None
    line = _decision_line(pending) if pending else FINISHED_LABEL if done else None if paused else entry["line"]
    summary = " · ".join(filter(None, [PAUSED_LABEL if paused else None, line, None if pending else unknown]))
    label = PAUSED_LABEL if paused else FINISHED_LABEL if done else entry["status_label"]
    return {**{k: entry[k] for k in _ROW_KEYS}, "status_label": label, "summary": summary, "paused": paused,
            "uncertain": unknown, "decision_count": len(pending)}


def _row_order(row: Mapping[str, Any]) -> tuple[bool, int, str, str]:
    """Newest created first, undated last, then the Workstream slug or the loose item's own id."""
    return row["created_ms"] is None, -(row["created_ms"] or 0), row["workstream"] or row["items"][0]["id"], row["id"]


def _is_unread(entry: Entry, paused: Optional[bool]) -> bool:
    """Whether the pause state or the plan of an open Workstream could not be read."""
    return entry["workstream"] is not None and not entry["closed"] and (paused is None or entry["facts"]["plan"] == "unreadable")


def _section(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {"count": len(rows), "rows": sorted(rows, key=_row_order)}


def _decisions(rows: Sequence[Mapping[str, Any]]) -> int:
    return sum(r["decision_count"] for r in rows)


def _placed(entry: Entry, paused: Mapping[str, Optional[bool]], now_ms: int) -> tuple[Optional[str], Optional[bool]]:
    """``(group, pause state)`` of any entry; a loose item has no pause state."""
    if entry["workstream"] is None:
        return ("needs_you" if _pending(entry["items"]) else "maintenance"), None
    state = paused.get(entry["workstream"])
    return group_of(entry, state, now_ms), state


def history_row(entry: Entry, paused: Mapping[str, Optional[bool]], now_ms: int) -> tuple[dict[str, Any], bool]:
    """``(row, unread)`` of a Workstream's entry, as `active_view` serves it also when it belongs only to history;
    ``unread``: its pause state or plan could not be read."""
    group, state = _placed(entry, paused, now_ms)
    return _row(entry, group, state, now_ms), _is_unread(entry, state)


def active_view(index: WorkIndex, paused: Mapping[str, Optional[bool]], now_ms: int,
                repo: Optional[RepoFilter] = None) -> dict[str, Any]:
    """The response body. Under a ``repo`` filter a pending decision whose Repository is unknown is kept in ``outside``,
    counted apart. ``partial``: a pause state or a plan of an open Workstream shown here, in a group or in ``outside``,
    could not be read, so some rows are placed cautiously."""
    grouped: dict[str, list[dict[str, Any]]] = {kind: [] for kind in GROUPS}
    outside: list[dict[str, Any]] = []
    unread = False
    for entry in (*index.workstreams, *index.loose):
        group, state = _placed(entry, paused, now_ms)
        if group is None:
            continue
        if repo is None or repo.matches(entry["repo"]):
            section = grouped[group]
        elif not entry["repo"] and group == "needs_you":
            section = outside
        else:
            continue
        section.append(_row(entry, group, state, now_ms))
        unread = unread or _is_unread(entry, state)
    matching = [e for e in index.workstreams if repo is None or repo.matches(e["repo"])]
    return {"groups": [{"kind": kind, **_section(rows)} for kind, rows in grouped.items()],
            "active_count": len(grouped["needs_you"]) + len(grouped["in_progress"]), "all_count": len(matching),
            "decision_count": _decisions(grouped["needs_you"]),
            "outside": {**_section(outside), "decision_count": _decisions(outside)}, "partial": unread}


# --- one Workstream's detail (``work_view``) ----------------------------------------------------------------------


def blocked_reason(at_limit: Optional[str], items: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Why a Unit cannot go on without the owner, in served words: ``at_limit`` (`retry_limit.blocked_reason`), else its
    first pending item's reason. ``None`` otherwise: a Queued Unit's wait is its ``queue_reason``."""
    pending = _pending(items)
    return at_limit or (pending[0].get("reason") if pending else None)


def _entry(unit: Mapping[str, Any], items: Sequence[Mapping[str, Any]], at_limit: Optional[str]) -> dict[str, Any]:
    return {"key": unit["key"], "status_label": unit["status_line"], "blocked_reason": blocked_reason(at_limit, items),
            "item_ids": [i["id"] for i in items]}


def work_view(detail: Mapping[str, Any], facts: Mapping[str, Any], items: Sequence[Mapping[str, Any]], paused: Optional[bool],
              now_ms: int) -> dict[str, Any]:
    """``{open, planned, done, item_ids, uncertain}`` of one served ``detail``, every started Unit and every inbox
    item once. A Unit is ``done`` only when its Change is confirmed merged or closed and nothing on it waits for the
    owner. Units are matched by key, never by title or position; an item of a Unit ``detail`` does not serve stays with the
    Workstream. ``facts``: its view's attention facts;
    ``items``: its inbox items in `inbox.order_items` order. ``uncertain``: the doubt its row in the Work index names."""
    owned, own = _partition(items, (u["key"] for u in detail["units"]), "unit_key")
    groups: dict[str, list[dict[str, Any]]] = {"open": [], "done": []}
    for unit in detail["units"]:
        mine = owned.pop(unit["key"], [])  # two Units served under one key: the items are listed once
        done = unit["activity"] in _SETTLED_ACTIVITY and not _pending(mine)
        groups["done" if done else "open"].append(_entry(unit, mine, facts["retry_reasons"].get(unit["key"])))
    settled = facts["closed"] is True or (paused is False and detail.get("finished") is True)
    return {**groups, "planned": [dict(p) for p in facts["work"]["planned"]], "item_ids": [i["id"] for i in own],
            "uncertain": None if settled else doubt({"latest_activity_ms": detail["latest_activity_ms"], "facts": facts["work"]}, paused, now_ms)}


def _unread(entry: Entry, paused: Optional[bool]) -> Optional[str]:
    facts = entry["facts"]
    for failed, what in ((paused is None, "Its pause state"), (facts["plan"] == "unreadable", "Its plan"),
                         (not facts["name_readable"], "Its name")):
        if failed:
            return f"{what} could not be read."
    return None


def standing(entry: Entry, paused: Optional[bool], now_ms: int) -> work_done.Standing:
    """One Workstream as Work shows it now, with the pin a review of it carries."""
    row, _ = history_row(entry, {entry["workstream"]: paused}, now_ms)
    return work_done.Standing(row, group_of(entry, paused, now_ms), digest([entry["facts"]["reviewed"], row]), entry["closed"],
                              entry["facts"]["plan"], entry["facts"]["cards"], _unread(entry, paused),
                              entry["facts"]["done_id"])


def done_review(index: WorkIndex, paused: Mapping[str, Optional[bool]], now_ms: int, repo: Optional[RepoFilter],
                is_worker: bool) -> tuple[list[dict[str, Any]], Optional[str]]:
    """``(entries, why nothing here can be confirmed)`` of the Finished group under ``repo``."""
    view = active_view(index, paused, now_ms, repo)
    by_name = {e["workstream"]: e for e in index.workstreams}
    [rows] = [g["rows"] for g in view["groups"] if g["kind"] == "finished"]
    shown = [standing(by_name[r["workstream"]], paused.get(r["workstream"]), now_ms) for r in rows]
    entries = [{"workstream": s.row["workstream"], "title": s.row["title"], "repo": s.row["repo"], "pin": s.pin} for s in shown]
    if is_worker:
        return entries, work_done.WORKER_REASON
    if view["partial"] or any(s.unread is not None for s in shown):
        return entries, work_done.PARTIAL_REASON
    where = "" if repo is None else " in this Repository"
    return entries, None if entries else f"No finished Workstream{where} waits to be marked Done."
