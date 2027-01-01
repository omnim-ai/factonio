"""Thin shell of `interventions`: the per-card block facts of one `/v2` read, from the request's already-open
board and ledger connections (each inside its read snapshot). Three chunked, card-id-indexed queries per batch
whatever the number of cards: the newest block event, the comments since it and the bound Trail rows. `load_detail`
reads one card's detail facts (`GET /v2/inbox/{item_id}` only; never on a list read).
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.git_storage import symlink_free
from ..foundation.store_kanban import chunked_in_query, read_snapshot, table_columns
from .interventions import (
    BOUND_DECISIONS,
    COMMENT_MAX_BYTES,
    DETAIL_EVENT_KINDS,
    LOADED_DECISIONS,
    detail,
    overdue_output,
)
from .watermark import (
    STORE_UNAVAILABLE,
    StoreChangedError,
    StoreUnavailableError,
    Watermark,
    has_table,
    open_kanban,
    open_ledger_snapshot,
    pin_kanban,
    read_watermark,
    store_identities,
    watermark_on,
)
from .workstream_units import epoch_ms

BlockFacts = dict[str, dict[str, Any]]  # card id -> {reason, event, rows, replies_since, comments}
_BLOCK_KINDS = "('blocked', 'block_loop_detected')"
_NEWEST_BLOCK = f"SELECT MAX(id) FROM task_events WHERE kind IN {_BLOCK_KINDS}"


def _json(raw: Any) -> Any:
    try:
        return json.loads(raw) if isinstance(raw, (str, bytes)) else None
    except ValueError:
        return None


def _events(conn: sqlite3.Connection, ids: list[str]) -> BlockFacts:
    rows = chunked_in_query(conn, "SELECT task_id, id, run_id, kind, payload, created_at FROM task_events WHERE id IN "
                            f"({_NEWEST_BLOCK} AND task_id IN ({{placeholders}}) GROUP BY task_id)", ids)
    out: BlockFacts = {}
    for task_id, event_id, run_id, kind, raw, created in rows:
        payload = _json(raw)
        payload = payload if isinstance(payload, dict) else {}
        out[str(task_id)] = {"reason": payload.get("reason"), "replies_since": 0, "rows": [], "comments": {},
                             "event": {"id": event_id, "run_id": run_id, "kind": kind, "payload": payload,
                                       "created_ms": epoch_ms(created)}}
    return out


def _replies_since(conn: sqlite3.Connection, ids: list[str]) -> dict[str, int]:
    """Comments by anyone but the card's assignee added after the card's newest block event: its later ``commented``
    events (each `kanban_db.add_comment` appends one, so event ids order them exactly, never second-resolution
    timestamps)."""
    rows = chunked_in_query(
        conn, "SELECT c.task_id, COUNT(*) FROM task_events c JOIN tasks t ON t.id = c.task_id WHERE c.kind = 'commented' "
        f"AND c.task_id IN ({{placeholders}}) AND c.id > ({_NEWEST_BLOCK} AND task_id = c.task_id) AND TRIM(COALESCE("
        "CASE WHEN json_valid(c.payload) THEN json_extract(c.payload, '$.author') END, '')) != TRIM(COALESCE("
        "t.assignee, '')) GROUP BY c.task_id", ids)
    return {str(task_id): int(count) for task_id, count in rows}


_MAX_LISTED_WORKTREES = 512  # git's worktree list entries read per registered checkout; more are not recognized


def _root(entry: Any) -> Optional[str]:
    """A registered checkout's root, lexically normalized (``~`` expanded; symlinks are never resolved)."""
    root = entry.get("path") if isinstance(entry, Mapping) else None
    if not isinstance(root, str) or not root.strip() or "\0" in root:
        return None
    path = os.path.normpath(os.path.expanduser(root.strip()))
    return path if os.path.isabs(path) else None


def listed_worktrees(root: str) -> set[str]:
    """The linked worktrees git itself lists for the checkout at ``root``, read as files (nothing runs): each
    ``<root>/.git/worktrees/<id>/gitdir`` names ``<worktree>/.git`` (absolute, or relative to that entry), served
    lexically normalized. An unreadable or malformed entry is skipped (that worktree is not recognized)."""
    base = os.path.join(root, ".git", "worktrees")
    try:
        names = sorted(os.listdir(base))[:_MAX_LISTED_WORKTREES] if not os.path.islink(base) else []
    except OSError:
        return set()
    out: set[str] = set()
    for name in names:
        try:  # never follow a symlink nor wait on a FIFO; only a regular file is read
            fd = os.open(os.path.join(base, name, "gitdir"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, encoding="utf-8", errors="strict") as fh:
                text = fh.read(4096).strip() if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else ""
        except (OSError, UnicodeDecodeError):
            continue
        if text and "\0" not in text and "\n" not in text and os.path.basename(text) == ".git":
            out.add(os.path.dirname(os.path.normpath(os.path.join(base, name, text))))  # relative: to its entry
    return out


def repo_of(path: Any, registry: Mapping[str, Any]) -> Optional[str]:
    """The registered slug whose checkout ``path`` is, else ``None``: an absolute path without a ``..`` component and
    without a symlink in any component (`git_storage.symlink_free`) that, lexically normalized, is exactly that
    Repository's registered root or one of its worktrees git lists (`listed_worktrees`). A subdirectory, a traversal,
    a symlink alias (even one resolving exactly to the root) or a path two slugs claim fails closed to ``None``."""
    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path or ".." in path.split(os.sep):
        return None
    written = os.path.normpath(path)
    found = [str(slug) for slug, entry in registry.items()
             if (root := _root(entry)) is not None and (written == root or written in listed_worktrees(root))]
    return found[0] if len(found) == 1 and symlink_free(written) else None


def checkout_root(path: Any, slug: str, registry: Mapping[str, Any]) -> Optional[str]:
    """The registered root of ``slug`` when ``path`` is that Repository's checkout (`repo_of`), else ``None``."""
    return _root(registry.get(slug)) if repo_of(path, registry) == slug else None


def _reported_path(checkout: Mapping[str, Any], registry: Mapping[str, Any]) -> Optional[str]:
    """Only a registered root or a listed worktree can match the recorded fingerprint."""
    import hashlib

    for entry in registry.values():
        if root := _root(entry):
            for path in (root, *listed_worktrees(root)):
                if hashlib.sha256(path.encode()).hexdigest() == checkout.get("checkout_id"):
                    return path
    return None


def _evidence(decision: str, evidence: Any, registry: Mapping[str, Any]) -> Any:
    """Row evidence with every ``role_drift`` checkout ``path`` replaced by its registered ``repo`` (or ``None``), its
    ``files`` and uncapped ``count`` kept as stored, copy paths dropped and the missed deadline kept only as a
    valid pair (`interventions.overdue_output`): no host path reaches the pure core."""
    if decision != "role_drift" or not isinstance(evidence, dict):
        return evidence
    checkouts = [{"repo": repo_of(_reported_path(c, registry), registry), "files": c.get("files"), "count": c.get("count")}
                 for c in evidence.get("checkouts") or () if isinstance(c, Mapping)]
    overdue = overdue_output(evidence)
    return {"run_id": evidence.get("run_id"), "checkouts": checkouts, "copies": bool(evidence.get("copies")),
            **({"primary_output": overdue[0], "limit_seconds": overdue[1]} if overdue is not None else {})}


def _trail_rows(conn: Optional[sqlite3.Connection], ids: list[str], registry: Mapping[str, Any]
                ) -> dict[str, list[dict[str, Any]]]:
    from .. import ledger
    wanted = set(ids)
    out: dict[str, list[dict[str, Any]]] = {}
    for history in ledger.histories("observation.recorded").values():
        for row in observations(history, wanted):
            row["evidence"] = _evidence(row["decision"], row["evidence"], registry)
            out.setdefault(row["card_id"], []).append(row)
    return out


def observations(history: list[Any], wanted: set[str]) -> list[dict[str, Any]]:
    rows = [e for e in history if e.type == "observation.recorded" and e.data.get("kind") in LOADED_DECISIONS
            and e.data.get("card_id") in wanted]
    corrected = {e.cause for e in rows if e.data.get("correction")}
    return [dict(id=e.id, ts_ms=epoch_ms(e.at), decision=e.data["kind"], card_id=e.data["card_id"],
                 evidence=e.data["evidence"], superseded=e.id in corrected) for e in rows]


def load_blocks(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], cards: Sequence[Mapping[str, Any]],
                registry: Mapping[str, Any]) -> BlockFacts:
    """``{card id: {reason, event, rows, replies_since, comments}}`` of every ``blocked`` / ``triage`` card in ``cards``:
    its newest block event (``reason`` is that event's), the comments since it and its `LOADED_DECISIONS` Trail rows
    and saved answers (oldest first, host paths replaced by registered slugs), with the comments those answers name.
    ``sqlite3.Error`` propagates (callers fail closed)."""
    ids = sorted({str(c.get("id")) for c in cards if c.get("status") in ("blocked", "triage")})
    if not ids or not has_table(kconn, "task_events"):
        return {}
    out = _events(kconn, ids)
    for card_id, count in _replies_since(kconn, ids).items():
        if card_id in out:
            out[card_id]["replies_since"] = count
    trail_rows = _trail_rows(tconn, ids, registry)
    for card_id, rows in trail_rows.items():
        if card_id in out:
            out[card_id]["rows"] = rows
    return out


def card_trail_rows(tconn: Optional[sqlite3.Connection], card_id: str) -> list[dict[str, Any]]:
    from .. import ledger
    return [r for h in ledger.histories("observation.recorded").values() for r in observations(h, {card_id})]


def current_block(kconn: sqlite3.Connection, card_id: str) -> Optional[dict[str, Any]]:
    """The newest block event of one card on ``kconn`` (`load_blocks` ``event``), else ``None``."""
    found = _events(kconn, [card_id]).get(card_id) if has_table(kconn, "task_events") else None
    return None if found is None else found["event"]


def load_recheck(card_id: str, registry: Mapping[str, Any]) -> dict[str, Any]:
    """``{event, rows}`` of one card for `POST /v2/inbox/{item_id}/recheck`: its newest block event and its
    `card_trail_rows`, each store read in one snapshot that commits do not discard (`watermark.pin_kanban`). Never
    called by a read route. `StoreUnavailableError` when a store cannot be read."""
    try:
        with pin_kanban() as kconn, open_ledger_snapshot() as tconn, read_snapshot(kconn):
            found = _events(kconn, [card_id]).get(card_id) if kconn is not None and has_table(
                kconn, "task_events") else None
            rows = card_trail_rows(tconn, card_id)
            for row in rows:
                if row["decision"] == "role_drift":
                    evidence = row["evidence"]
                    row["evidence"] = dict(evidence, checkouts=[dict(c, path=_reported_path(c, registry))
                                                               for c in evidence.get("checkouts") or ()])
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return {"event": (found or {}).get("event"), "rows": rows}


# --- `GET /v2/inbox/{item_id}`: one card's detail facts from one read snapshot per store ---------------------------

_DETAIL_ATTEMPTS = 3  # the inbox read and the card read must see one store state; else re-read, then fail closed
_DETAIL_EVENTS = ", ".join(f"'{kind}'" for kind in DETAIL_EVENT_KINDS)


def _card_rows(kconn: sqlite3.Connection, card_id: str) -> dict[str, Any]:
    """The card's assignee and reason, its block / close events, comments and runs: four card-id-indexed queries
    whatever the number of rows (a comment body is read to one byte past `COMMENT_MAX_BYTES` characters; ``cut``
    records that the read dropped its suffix). Free text stays source text: the pure core withholds its lines
    (`served.served_lines`) before any display cleanup could hide a protected one."""
    task = kconn.execute("SELECT assignee, result, status FROM tasks WHERE id = ?", (card_id,)).fetchone()
    events = kconn.execute(f"SELECT id, run_id, kind, payload, created_at FROM task_events WHERE task_id = ? AND kind "
                           f"IN ({_DETAIL_EVENTS}) ORDER BY id", (card_id,)).fetchall()
    comments = kconn.execute(f"SELECT author, substr(body, 1, {COMMENT_MAX_BYTES + 1}), created_at, length(body) > "
                             f"{COMMENT_MAX_BYTES + 1} FROM task_comments WHERE task_id = ? ORDER BY created_at, id",
                             (card_id,)).fetchall() \
        if has_table(kconn, "task_comments") else []
    summary = "summary" if "summary" in table_columns(kconn, "task_runs", strict=True) else "NULL"
    runs = kconn.execute(f"SELECT id, profile, outcome, started_at, ended_at, {summary} FROM task_runs WHERE task_id = ? "
                         "ORDER BY id", (card_id,)).fetchall()
    payloads = [(e, _json(e[3])) for e in events]
    return {"assignee": task[0] if task else None,
            "reason": task[1] if task and task[2] in ("blocked", "triage") else None,
            "events": [{"id": e[0], "run_id": e[1], "kind": e[2], "created_ms": epoch_ms(e[4]),
                        "payload": p if isinstance(p, dict) else {}} for e, p in payloads],
            "comments": [{"author": a, "body": b, "created_ms": epoch_ms(t), "cut": bool(cut)}
                         for a, b, t, cut in comments],
            "runs": [{"id": r[0], "profile": r[1], "outcome": r[2], "started_ms": epoch_ms(r[3]),
                      "ended_ms": epoch_ms(r[4]), "summary": r[5]} for r in runs]}


def _card_decisions(tconn: Optional[sqlite3.Connection], card_id: str, registry: Mapping[str, Any]
                    ) -> list[dict[str, Any]]:
    """Card history, oldest first, excluding worker questions whose answers are joined by block in `_card_facts`."""
    from .. import ledger
    from ..trail.history import history_rows
    histories = ledger.histories(tuple(ledger.TYPES))
    rows = history_rows(histories)
    bound = {r["id"]: _evidence(r["decision"], r["evidence"], registry)
             for history in histories.values() for r in observations(history, {card_id}) if r["decision"] in BOUND_DECISIONS}
    # The answer below is tied to its exact block. Neither the question nor its delivery is another decision.
    worker = {e.id for events in histories.values() for e in events if e.data.get("kind") == "worker_question"}
    worker.update(e.id for events in histories.values() for e in events if e.type == "action.settled" and e.cause in worker)
    return [dict(r, ts_ms=epoch_ms(r["ts"]), superseded=r["is_superseded"], evidence=bound.get(r["id"]))
            for r in reversed(rows) if r["card_id"] == card_id and r["id"] not in worker]


def _card_facts(card_id: Optional[str], registry: Mapping[str, Any]) -> tuple[Optional[dict[str, Any]], Watermark]:
    """``(facts of card_id or None, the watermark they were read at)`` through one board and one ledger
    connection inside one read snapshot each; free text unredacted (the pure core's line policy withholds it)."""
    identities = store_identities()
    with open_kanban() as kconn, open_ledger_snapshot() as tconn, read_snapshot(kconn):
        mark = watermark_on(kconn, tconn, identities)
        if card_id is None or kconn is None or not has_table(kconn, "task_events"):
            return None, mark
        facts = _card_rows(kconn, card_id)
        rows = _card_decisions(tconn, card_id, registry)
        from ..ledger import LedgerUnavailable
        from ..ledger.questions import all_questions
        from datetime import datetime
        try:
            questions = all_questions()
        except LedgerUnavailable as exc:
            raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
        for q in questions:
            if q.asked.data["kind"] != "worker_question" or not q.end or q.end.type != "decision.made":
                continue
            target = q.asked.data["facts"]
            if target["card_id"] == card_id:
                rows.append({"id": q.end.id, "ts_ms": epoch_ms(datetime.fromisoformat(q.end.at).timestamp()), "decision": q.end.type, "actor": "human",
                             "why": q.view()["label"], "result": "recorded", "superseded": False,
                             "evidence": {"wait": {"block_event_id": target["block"]}}})
        facts["rows"] = rows
        return facts, mark


def load_detail(item_id: str, load_items: Callable[[], Sequence[Mapping[str, Any]]], registry: Mapping[str, Any],
                roots: Sequence[str], decisions_before: Optional[str] = None, prior_before: Optional[str] = None
                ) -> Optional[dict[str, Any]]:
    """The `interventions.detail` body of the served inbox item ``item_id`` (``load_items``: the global inbox items;
    ``decisions_before`` / ``prior_before``: a served ``decisions_next`` / ``prior_next``, else
    `interventions.CursorError`), else
    ``None``. The inbox and the card facts are read between two equal watermarks, so both describe one store
    state; otherwise the read is redone, then `StoreUnavailableError` (never a mixed or partial body)."""
    try:
        for _ in range(_DETAIL_ATTEMPTS):
            before = read_watermark()
            item = next((i for i in load_items() if i.get("id") == item_id), None)
            if item is None:
                return None
            try:
                facts, after = _card_facts(item.get("card_id"), registry)
            except StoreChangedError:
                continue
            if after == before:
                return detail(item, facts, roots, decisions_before, prior_before)
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    raise StoreUnavailableError(STORE_UNAVAILABLE)
