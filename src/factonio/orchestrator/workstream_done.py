"""Manual Done of a Workstream: one ledger event per closure, decided by
`metrics.workstream_closure.manual_done_decision` over the one snapshot the served status is projected from.

Owner surfaces only (CLI ``hermes factonio done``, ``POST /workstreams/{workstream}/done``, the owner / orchestrator
agent tool ``factonio_mark_done``); the closure the row feeds is `metrics.workstream_closure.workstream_closure`.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence

from ..foundation.store_kanban import WorkstreamOnOtherBoard, open_kanban_ro, real_board_path, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown, scrub_public
from ..metrics import thread_cards
from ..metrics.workstream_closure import manual_done_decision, owed_changes
from .. import ledger
from ..foundation import host_bindings
from ..foundation.validators import validate_idempotency_key
from ..trail.store import board_claim
from ..verification.decision_host import terms_digest
from .common import facade
from .pause_actions import require_archive_board

DONE_ACTORS: tuple[str, ...] = ("cli", "human", "agent", "system")
WHY_MAX_CHARS = 500
CONFIRMED: tuple[str, ...] = ("done", "already_done")
UNCONFIRMED = "Factonio's stores could not be read or written, so it is not confirmed as Done. Check the Decision Trail."
GONE = "There is no such Workstream any more."
_ACTION = "marking it Done"


def _result(workstream: Any) -> dict[str, Any]:
    echo = workstream[:200].replace("\x00", "") if isinstance(workstream, str) else None
    return {"ok": False, "done": False, "already_done": False, "refused": False, "not_found": False,
            "db_error": False, "workstream": echo, "decision_id": None, "live_card_ids": [], "open_unit_keys": [],
            "error": None}


def _clean_why(why: Any) -> Optional[str]:
    if why is None:
        return None
    if not isinstance(why, str) or not why.strip() or len(why) > WHY_MAX_CHARS or "\x00" in why:
        raise ValueError(f"why must be non-blank text of at most {WHY_MAX_CHARS} characters without NUL bytes")
    return why.strip()


class _Settled(Exception):
    """Ends the Done write transaction without a row; ``result`` is the final response."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("manual Done settled without a write")
        self.result = result


def _look(workstream: str) -> str:
    """Somebody can merge, close or reopen a Change on the forge. Look once at every one without a receipt, and write down what
    changed. What could not be read, as a sentence for the refusal."""
    from ..ledger.changes import CHANGE_EVENTS, SEEN, deliveries
    from ..repos.forge import FORGE_ERRORS, inspect_forge_change_identity

    unread, looks = [], []
    for change in deliveries(ledger.histories(CHANGE_EVENTS), [workstream])[workstream].changes:
        repo = change["key"].removeprefix("pr:").rpartition("#")[0]
        if change.get("receipt") is not False or type(change["change_id"]) is not int or not (entry := facade().get_repo(repo)):
            continue
        try:
            live = inspect_forge_change_identity(entry, change["change_id"], timeout=20)
        except FORGE_ERRORS:
            unread.append(f"#{change['change_id']}")
            continue
        state = live.state.lower()
        if state != change["state"] and state in ("open", "merged", "closed"):
            looks.append(ledger.New("observation.recorded", "system", dict(
                kind=SEEN, repo=repo, change_id=change["change_id"], state=state, head=live.head_sha)))
    if looks:
        ledger.append(workstream, lambda _: looks)
    return f" The forge could not be read for {', '.join(unread)}. Try again." if unread else ""


Snapshot = tuple[list[dict[str, Any]], Mapping[str, Any], Mapping[str, Any]]


def _snapshot(workstream: str, path: Path, tconn: sqlite3.Connection) -> Optional[Snapshot]:
    """``(live cards, meta, closure inputs)`` of ``workstream`` on the board ``path`` from ONE `thread_cards` read
    (one `kanban.db` read transaction; every `trail.db` read on ``tconn``, the Done write transaction), else ``None`` (no live card)."""
    kconn = open_kanban_ro(path, strict=True)
    if kconn is None:
        return None
    inputs: dict[str, dict[str, Any]] = {}
    with closing(kconn):
        res = thread_cards(path, workstream=workstream, conn=kconn, trail_conn=tconn, closure_inputs=inputs)
    cards = [c for c in res.get("cards") or () if isinstance(c, dict) and c.get("workstream") == workstream]
    meta = (res.get("workstreams") or {}).get(workstream)
    closure = inputs.get(workstream)
    return (cards, meta, closure) if isinstance(meta, Mapping) and closure and (cards or closure["marks"]) else None


# What an owner's review adds, asked with the open write transaction and the Cards just decided on:
# ``None`` while the Workstream is exactly what was reviewed, else ``(outcome, reason)``.
Reviewed = Callable[[sqlite3.Connection, Sequence[Mapping[str, Any]]], Optional[tuple[str, str]]]


def _decide(res: dict[str, Any], workstream: str, path: Path, row: dict[str, Any], reviewed: Optional[Reviewed]
            ) -> Callable[[sqlite3.Connection], None]:
    """Decide from the claimed board. Check a review last, so a Card added later reopens the Workstream."""
    def existing(tconn: sqlite3.Connection) -> None:
        read = _snapshot(workstream, path, tconn)
        if read is None:
            raise _Settled({**res, "not_found": True, "error": f"No live Factonio workstream {workstream!r}"})
        cards, meta, inputs = read
        units = owed_changes(inputs["delivery"], inputs["cards"])
        verdict = manual_done_decision(inputs, units, time.time())
        if verdict["action"] == "already_done":
            raise _Settled({**res, "ok": True, "done": True, "already_done": True,
                            "decision_id": verdict["decision_id"]})
        if verdict["action"] != "write":
            raise _Settled({**res, "refused": True, "error": verdict["error"],
                            "live_card_ids": verdict["live_card_ids"], "open_unit_keys": verdict["open_unit_keys"]})
        differs = reviewed(tconn, cards) if reviewed is not None else None
        if differs is not None:
            raise _Settled({**res, "outcome": differs[0], "error": differs[1]})
        row["repo_slug"] = str(meta.get("repo") or "")
        ended = [{k: unit[k] for k in ("key", "change_id", "state")} for unit in (*units, *inputs["delivery"].duplicates)]
        row["evidence"].update(units=ended, planned_units=meta.get("planned_units"),
                               card_ids=verdict["card_ids"])
    return existing


def _done_key(token: Any, request: str, res: dict[str, Any], reviewed: bool) -> str | None:
    if token is None:
        return None
    clean = validate_idempotency_key(token)
    key = "done:" + terms_digest({"key": clean})
    prior = next((e for e in ledger.commands(["done"]) if e.key == key), None)
    if prior and prior.stream == res["workstream"] and prior.data.get("request") == request:
        raise _Settled({**res, "ok": True, "done": True, "decision_id": prior.id,
                        **({"replayed": True} if reviewed else {})})
    if prior:
        raise ledger.KeyReused("That idempotency key already names another request.")
    return key


def mark_workstream_done(workstream: Any, *, why: Any = None, actor: str = "cli", idempotency_key: Any = None,
                         board: Optional[str] = None, reviewed: Optional[Reviewed] = None) -> dict[str, Any]:
    """Mark ``workstream`` Done: ``{ok, done, already_done, refused, not_found, db_error, workstream, decision_id,
    live_card_ids, open_unit_keys, error}``.

    Inside the one write transaction it reads the workstream once and applies `manual_done_decision`: a live card,
    an open change or a closure the rule would not grant refuses;
    an already closed workstream is ``already_done`` (with its event id while one is in force); otherwise append
    one Done event with the actor, reason, units, plan size and Card ids. A committed key replays its outcome.
    Before any of that, a replay included, the `kanban.db` used must be the board the Workstream lives on
    (`require_archive_board`): another one is ``refused`` (``blocked_by: other_board``, with ``board`` and
    ``workstream_board``), an unreadable Trail ``db_error`` (``blocked_by: state_unknown``).
    Unknown workstream: ``not_found``; an unreadable store: ``db_error``. Every outcome but ``done`` writes nothing.
    ``reviewed``, asked in that transaction once the rule would write, can only keep the Workstream open: its answer is
    the result's ``outcome`` and ``error``. With it a Done result also says whether a stored outcome was ``replayed``."""
    res = _result(workstream)
    try:
        clean, clean_why = validate_workstream_slug(workstream), _clean_why(why)
        if actor not in DONE_ACTORS:
            raise ValueError(f"actor must be one of {', '.join(DONE_ACTORS)}")
    except ValueError as exc:
        return {**res, "error": str(exc)}
    res["workstream"] = clean
    who = {"agent": "orchestrator", "system": "system"}.get(actor, "owner")
    request = terms_digest({"actor": who, "why": clean_why})
    row: dict[str, Any] = {"evidence": {}}
    try:
        path = real_board_path(resolve_kanban_db_path(board))
        require_archive_board(clean, str(path), _ACTION)
        unread = _look(clean)
        with board_claim(clean) as conn:
            require_archive_board(clean, str(path), _ACTION, conn)
            key = _done_key(idempotency_key, request, res, reviewed is not None)
            _decide(res, clean, path, row, reviewed)(conn)
            stored = host_bindings.record_command(clean, "done", who, {**row["evidence"], "request": request,
                                                   "repo": row["repo_slug"]}, note=clean_why or "", key=key)
    except _Settled as settled:
        return {**settled.result, "error": settled.result["error"] + unread} if settled.result["open_unit_keys"] else settled.result
    except WorkstreamOnOtherBoard as exc:
        return {**res, "refused": True, "blocked_by": exc.blocked_by, "board": exc.here,
                "workstream_board": exc.recorded, "error": str(exc)}
    except StateUnknown as exc:
        return {**res, "db_error": True, "blocked_by": exc.blocked_by, "error": str(exc)}
    except ledger.KeyReused as exc:
        return {**res, "refused": True, "error": str(exc)}
    except ValueError as exc:
        return {**res, "error": str(exc)}
    except (sqlite3.Error, OSError):
        return {**res, "db_error": True, "error": "A Factonio store is unreadable or unwritable. Please try again."}
    replayed = {} if reviewed is None else {"replayed": False}
    return {**res, "ok": True, "done": True, "decision_id": stored["decision_id"], **replayed}


class Checks(NamedTuple):
    """What the caller knows of one target. ``differs`` answers `Reviewed` for its entry; ``repeated``, of a target this
    review already closed, is its ``(outcome, reason, decision id)`` now. Both read the target again when asked."""

    differs: Callable[[Mapping[str, Any], sqlite3.Connection, Sequence[Mapping[str, Any]]], Optional[tuple[str, str]]]
    repeated: Callable[[str], tuple[str, Optional[str], Optional[str]]]
    key: Callable[[str], str]  # its idempotency key under this review


def _refusal(res: Mapping[str, Any]) -> str:
    """The closure rule's refusal in the owner's words, else its own."""
    live, units = len(res["live_card_ids"]), len(res["open_unit_keys"])
    said = [f"{live} {'Card is' if live == 1 else 'Cards are'} not finished"] if live else []
    if units:
        said.append(f"{units} {'Unit has a Change that is' if units == 1 else 'Units have Changes that are'} neither merged nor closed")
    return f"{'; '.join(said)}." if said else str(res["error"])


def _reviewed_outcome(entry: Mapping[str, Any], checks: Checks) -> tuple[str, Optional[str], Optional[str]]:
    """``(outcome, reason, decision id)`` of one target."""
    name = entry["workstream"]
    res = mark_workstream_done(name, actor="human", idempotency_key=checks.key(name),
                               reviewed=lambda tconn, cards: checks.differs(entry, tconn, cards))
    if "outcome" in res:
        return res["outcome"], res["error"], None
    if res["not_found"]:
        return "not_found", GONE, None
    if res["done"]:
        if res.get("replayed") is True:
            return checks.repeated(name)
        return "already_done" if res["already_done"] else "done", None, res["decision_id"]
    return ("refused", _refusal(res), None) if res["refused"] else ("unreadable", UNCONFIRMED, None)


def mark_reviewed_done(entries: Sequence[Mapping[str, Any]], checks: Checks) -> dict[str, Any]:
    """The owner's one confirmation of reviewed ``entries``: each is marked Done, or not, on its own, so one that fails, is
    refused or changed leaves its peers alone. ``{complete, results}``: one result per entry, in their order;
    ``complete`` when every one is confirmed Done."""
    results = []
    for entry in entries:
        try:
            outcome, reason, decision_id = _reviewed_outcome(entry, checks)
        except Exception as exc:  # one target's failure is its own; its commit may have happened, so nothing is claimed
            logging.getLogger("factonio.orchestrator").warning("factonio mark Done of %s not confirmed: %s", scrub_public(entry["workstream"]), type(exc).__name__)
            outcome, reason, decision_id = "unreadable", UNCONFIRMED, None
        results.append({"workstream": entry["workstream"], "title": entry["title"], "outcome": outcome, "reason": reason,
                        "decision_id": decision_id})
    return {"complete": all(r["outcome"] in CONFIRMED for r in results), "results": results}
