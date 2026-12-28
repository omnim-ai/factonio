"""The ``writes`` suite of `check_sdk_host`: can a saved answer release exactly the wait it was given for, and nothing else?

Native answers with its own guarded release (`orchestrator.guarded_resume`), run in the process that Hermes runs plugins in.
The public Python SDK is asked what it has for the same: the services bound to a running call, the board tools it can reach
and what they take. It has no conditional release. So nothing here acts one out: the Card whose wait would need it is never
named to the SDK, and the unconditional tool is only tried on Cards that are there for that.

Each side has disposable boards of its own, set up through Hermes's and Factonio's public operations. What a call said, what it
tried and what the stores then hold are three observations. A look at the stores comes from a process that only reads.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import cache, partial
from pathlib import Path
from typing import Any

from tests import check_sdk_host as check
from tests import host_rows, host_witness
from tests import test_guarded_resume as pins
from tests.host_reads import Home, Once, built

NATIVE, SDK = "native", "sdk"
UNMEASURED = (
    "a real answer by an owner, a worker launch, a dispatcher, a wake or a client: the waits are synthetic and nothing starts",
    "competing attempts from different processes: the other clients are connections of their own in the process that runs the plugins",
    "a crash or power loss during the write: the failures are a refused statement, a refused commit and a lost return",
    "what Hermes's own process attempts for an SDK call in the plugin host: each such case says so, and only the stores show its effect",
    "files other than databases that a call writes, the threads that it starts, and what a connection only reads or sets for itself when it opens",
    "a board restored in place, with the same file and rows: native cannot tell it either (#532)",
    "approval, consent and who the owner is; reload, upgrade and rollback of an installation")


# --- decisions (pure) -------------------------------------------------------------------------------------------------

CARD_TABLES = {"task_events": "events", "task_runs": "runs", "task_comments": "comments"}
CARD_ROWS = {"tasks": {"id": (str,), "status": (str,)}, "task_events": {"id": (int,), "task_id": (str,), "kind": (str,)},
             **dict.fromkeys(("task_runs", "task_comments"), {"id": (int,), "task_id": (str,)})}
OUTSIDE = ("subprocess.", "os.exec", "os.posix_spawn", "os.fork", "os.system", "pty.", "socket.", "sql ", host_witness.UNWATCHED)
QUIET = {"", "BEGIN", "COMMIT", "ROLLBACK", "PRAGMA journal_mode"}  # alone they only frame reads. A look tells the board's journal mode
COPY, OWN = "an equal copy in another file", "the board's own file"
UNSEEN = "not observed: Hermes runs its board tools in its own process, where there is no witness"
BOARD, TRAIL, OPENED = "kanban.db", "plugin-data/factonio/trail.db", "the board, opened for it"
BEGIN = "BEGIN IMMEDIATE"
# Only these texts of a store or a reply are shown. Any other may be what someone wrote, so the report says that it is another.
STATUSES = ("triage", "todo", "scheduled", "ready", "running", "blocked", "review", "done", "archived")
EVENTS = ("assigned", "blocked", "claimed", "commented", "unblocked")
STATES = ("released", "refused", "unknown")
REASONS = ("answer_missing", "block_mismatch", "board_replaced", "board_unproven", "card_active", "card_mismatch", "evidence_malformed", "guard_unproven",
           "host_unsupported", "not_a_worker_card", "not_waiting", "proof_unavailable", "readback_unavailable", "release_unconfirmed", "released",
           "request_changed", "request_unproven", "rolled_back", "run_mismatch", "storage_unsupported", "trail_locked", "trail_unsupported",
           "unavailable", "unexpected_update", "unguarded", "wait_changed")
Look = Callable[[], Any]


def measured(looks: dict[str, Look], expected: Any = None) -> dict[str, Any]:
    """Each part by itself: a missing or malformed record is no evidence for the parts that need it, and hides no other that is wrong."""
    def sound(look: Look) -> Any:
        try:
            return look()
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
            raise check.EvidenceError(f"a record is malformed: {type(exc).__name__}") from exc

    whole = {name: partial(sound, look) for name, look in looks.items()}
    return {name: look() for name, look in whole.items()} if expected is None else check.parts(expected, whole)


def known(text: Any, among: tuple[str, ...], what: str) -> Any:
    return text if text is None or text in among else f"another {what}"


def card_name(card: Any) -> str:
    """A Card of the fixture by its name."""
    return card if isinstance(card, str) and re.fullmatch("<[a-z-]+>", card) else "another Card"


def _store(store: Any, what: str) -> Any:
    """A board file in a look, if it says all that is compared and nothing else."""
    fields = {"file": (str,), "rows": (dict,), "given": (dict,), "schema": (str,), "integrity": (list,)}
    rows = check.record(store, what, **fields)["rows"]
    check.record(rows, f"{what}'s tables", **dict.fromkeys(CARD_ROWS, (list,)))
    for table, kinds in CARD_ROWS.items():
        if len({check.record(row, f"a row of {table}", **kinds)["id"] for row in rows[table]}) != len(rows[table]):
            raise check.EvidenceError(f"{what} is malformed: {table} has a row twice")
    if store.keys() != fields.keys() or any(type(last) is not int for last in store["given"].values()):
        raise check.EvidenceError(f"{what} is malformed: more or other fields")
    return store


def _board(look: Any) -> Any:
    """The board in a look at the stores, or ``None`` where there was no file. Every file beside it must be readable too."""
    fields = {"board": (dict, type(None)), "aside": (dict,), "trail": (dict, type(None)), "databases": (list,), "journal": (str, type(None))}
    if check.record(look, "a look at the stores", **fields).keys() != fields.keys():
        raise check.EvidenceError("a look at the stores is malformed: more fields")
    for store in look["aside"].values():
        _store(store, "a file beside the board")
    return None if look["board"] is None else _store(look["board"], "the board")


def _equal(first: Any, second: Any) -> bool:
    """Whether two files hold the same: rows, the ids given out, schema and SQLite's own check."""
    return first is not None and second is not None and check.same({**first, "file": ""}, {**second, "file": ""})


def _event(row: dict[str, Any], runs: list[Any]) -> str:
    """A new event. One that names a run must name one of its Card's. A release names none, and is told no more for a Card that is ready."""
    foreign = row.get("run_id") is not None and (row["kind"] == "unblocked" or row["run_id"] not in runs)
    more = row["kind"] == "unblocked" and row.get("payload") is not None
    return str(known(row["kind"], EVENTS, "event")) + " of a run that is not its own" * foreign + " with a payload" * more


def _card(card: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What changed on one Card. An old row that is gone or different is no new one, and shows as altered."""
    old, new = ({name: value for row in rows["tasks"] if row["id"] == card for name, value in row.items()} for rows in (before, after))
    found: dict[str, Any] = {}
    if not check.same(old, new):
        found["status"] = [known(row.get("status"), STATUSES, "status") for row in (old, new)]
        if more := sorted(name for name in {*old, *new} - {"status"} if not check.same(old.get(name), new.get(name))):
            found["columns"] = more
    runs = [row["id"] for row in after["task_runs"] if row["task_id"] == card]
    for table, name in CARD_TABLES.items():
        first, last = ([row for row in rows[table] if row["task_id"] == card] for rows in (before, after))
        kept = {row["id"] for row in first}
        if added := [row for row in last if row["id"] not in kept]:
            found[name] = [_event(row, runs) for row in added] if name == "events" else len(added)
        if not check.same([row for row in last if row["id"] in kept], first):
            found[f"altered {name}"] = True
    return found


def _within(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """What changed inside one board file. A table without Cards of its own shows by name, and one whose ids went on by more than its new rows."""
    before, after = old["rows"], new["rows"]
    ids = {row["id"] for side in (before, after) for row in side["tasks"]}
    ids |= {row["task_id"] for side in (before, after) for table in CARD_TABLES for row in side[table]}
    changed: dict[str, Any] = {}
    for card in sorted(ids):
        if found := _card(card, before, after):
            name = card_name(card)
            changed[name if name not in changed else f"{name} {len(changed)}"] = found
    tables = sorted(name for name in {*before, *after} - {*CARD_ROWS} if not check.same(before.get(name), after.get(name)))
    counts = []
    for name in sorted({*old["given"], *new["given"]}):
        first, last = (side["given"].get(name, 0) for side in (old, new))
        kept = {row["id"] for row in before[name]} if name in CARD_TABLES else set()
        added = [row["id"] for row in after[name] if row["id"] not in kept] if name in CARD_TABLES else []
        if last != first + len(added) or added != [*range(first + 1, last + 1)]:
            counts.append(name)
    return {**({"cards": changed} if changed else {}), **({"tables": tables} if tables else {}), **({"counts of ids": counts} if counts else {})}


def _file(old: Any, new: Any, aside: dict[str, Any]) -> dict[str, Any]:
    """Whether the board is still the same file, and what a new one holds. Only one with the same schema too is a copy."""
    if new is None:
        return {} if old is None else {"board": "gone"}
    cards = f"{len(new['rows']['tasks'])} Cards"
    filled = {"tables": tables} if (tables := sorted(name for name, rows in new["rows"].items() if rows and name != "tasks")) else {}
    if old is None:
        other = any(store["schema"] != new["schema"] for store in aside.values())
        return {"board": f"created with {cards}", **filled, **({"schema": "another"} if other else {}), **({"counts of ids": sorted(new["given"])} if new["given"] else {})}
    if old["file"] == new["file"]:
        return _within(old, new)
    return {"board": COPY} if _equal(old, new) else {"board": f"another file with {cards}", **filled}


def _aside(old: Any, before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """What became of the files beside the board."""
    def held(name: str) -> str:
        store = after.get(name)
        if store is None or name in before:
            return "gone" if store is None else "changed"
        return OWN if check.same(store, old) else COPY if _equal(store, old) else "another board"

    return {name: held(name) for name in sorted({*before, *after}) if not check.same(before.get(name), after.get(name))}


def change(before: Any, after: Any) -> dict[str, Any]:
    """Everything that differs between two looks. Each part of a look is compared by itself, so an expected change hides no second one."""
    old, new = _board(before), _board(after)
    found = _file(old, new, after["aside"])
    if old is not None and new is not None and old["schema"] != new["schema"]:
        found["schema"] = "changed"
    if new is not None and new["integrity"] != ["ok"]:
        found["integrity"] = "not ok"
    if aside := _aside(old, before["aside"], after["aside"]):
        found["aside"] = aside
    if not check.same(before["trail"], after["trail"]):
        found["trail"] = "changed"
    if None not in (before["journal"], after["journal"]) and before["journal"] != after["journal"]:
        found["journal mode"] = "changed"
    names = [{*check.texts(look["databases"], "the names of databases")} for look in (before, after)]
    if names[0] != names[1]:
        found["databases"] = [known(name, (BOARD, TRAIL), "database") for name in sorted(names[0] ^ names[1])]
    return found


def receipt(said: Any, before: Look, after: Any) -> str:
    """What an attempt told its caller. A release is confirmed only by the one event that the stores gained for it. That event is
    of no run and, for a Card that is ready again, has no payload. Nothing but a release may name an event or a landing."""
    check.record(said, "what an attempt said", state=(str,), reason=(str,), event_id=(int, type(None)), landing=(str, type(None)))
    if said["state"] != "released":
        told = f"{known(said['state'], STATES, 'state')}: {known(said['reason'], REASONS, 'reason')}"
        return told if said["event_id"] is None and said["landing"] is None else f"{told}, and yet a release"
    old, new = _board(before()), _board(after)
    if old is None or new is None or (said["reason"], said["landing"]) != ("released", "ready"):
        return UNPROVED
    own = [row["task_id"] for row in new["rows"]["task_events"] if row not in old["rows"]["task_events"]
           and (row["id"], row["kind"], row.get("run_id"), row.get("payload")) == (said["event_id"], "unblocked", None, None)]
    return CONFIRMED if [row["status"] for row in new["rows"]["tasks"] if row["id"] in own] == [said["landing"]] else UNPROVED


def watched(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """A call that one witness watched from its start to its end, in the process of the plugins."""
    check.record(step, "a watched call", watched=(bool,))
    if not step["watched"] or step.get("pid") != (probe["plugin_host_pid"] or probe["pid"]):
        raise check.EvidenceError("the call was not watched in the process that runs the plugins")
    return dict(step)


def replied(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """What a call answered, if it ran in the process of the plugins."""
    reply = check.record(check.record(step, "a watched call").get("reply"), "the reply of a call")
    if reply.get("pid") != (probe["plugin_host_pid"] or probe["pid"]):
        raise check.EvidenceError("the call failed, or did not run in the process of the plugins")
    return reply


def journal(probe: dict[str, Any], step: Any) -> list[dict[str, Any]]:
    """Every call on a database that the witness noted, in the order in which they began. A connection has one file."""
    fields = {"connection": (int,), "thread": (int,), "store": (str,), "did": (str,), "start": (int,), "end": (int,), "failed": (str,)}
    entries = check.record(watched(probe, step), "the witness's record of a call", journal=(list,))["journal"]
    for entry in entries:
        check.record(entry, "an entry of the witness's journal", **fields)
    if len({(entry["connection"], entry["store"]) for entry in entries}) != len({entry["connection"] for entry in entries}):
        raise check.EvidenceError("the witness's journal is malformed: one connection with two files")
    return sorted(entries, key=lambda entry: int(entry["start"]))


def attempted(entries: list[dict[str, Any]], opened: Any = ()) -> list[str]:
    """The writes among these that were tried, whether or not anything of them stayed, in order. ``opened`` are the connections that Hermes
    opened for a native attempt. Left out are a connection that only read, and which journal mode one asked for."""
    wrote = [number for number in dict.fromkeys(entry["connection"] for entry in entries)
             if {entry["did"] for entry in entries if entry["connection"] == number} - QUIET]
    names: dict[int, str] = {}
    stores = {entry["connection"]: entry["store"].removeprefix("<home>/") for entry in entries}
    for number in wrote:
        name = OPENED if number in opened and stores[number] == BOARD else known(stores[number], (BOARD, TRAIL), "database")
        before = sum(other.partition(" #")[0] == name for other in names.values())
        names[number] = f"{name} #{before + 1}" if before else name
    return [f"{names[entry['connection']]}: {entry['did']}{' failed' if entry['failed'] and 'refused' not in entry['did'] else ''}"
            for entry in entries if entry["connection"] in names and entry["did"] not in ("", "PRAGMA journal_mode")]


def total(tried: list[str]) -> dict[str, int]:
    """How often each write was tried on each file, whoever tried it."""
    plain = (re.sub(r"^(.*?)( #\d+)?: ", lambda found: f"{BOARD if found[1] == OPENED else found[1]}: ", item) for item in tried)
    return dict(sorted(Counter(plain).items()))


def outside(probe: dict[str, Any], step: Any) -> list[str]:
    """What would have left the stores, a process or a connection, and any database use that is in no journal."""
    seen = check.texts(watched(probe, step).get("seen"), "the witness's record of attempts")
    return sorted(" ".join(item.split()[:3]) if item.startswith("sql ") else item for item in seen if item.startswith(OUTSIDE))


def gained(step: Any) -> dict[str, Any]:
    """What the stores hold since. It needs neither the witness nor a reply."""
    check.record(step, "a watched call", before=(dict,), after=(dict,))
    return change(step["before"], step["after"])


def contention(entries: list[dict[str, Any]], attempts: list[dict[str, Any]], clients: list[int]) -> str:
    """How the attempts met others at the board, by when each call began and ended. Empty where nobody held it."""
    def of(numbers: list[int], *did: str) -> list[dict[str, Any]]:
        return [entry for entry in entries if entry["connection"] in numbers and entry["did"] in did]

    if len(attempts) > 1:
        begun, armed = ([of(attempt["opened"], did) for attempt in attempts] for did in (BEGIN, ARMED))
        ready = all(begun) and all(armed) and max(entry["end"] for own in armed for entry in own) < min(entry["start"] for own in begun for entry in own)
        return READY if ready else "not all ready"
    held, asked = of(clients, BEGIN, "COMMIT"), of(attempts[0]["opened"], BEGIN)
    if attempted([entry for entry in entries if entry["connection"] in clients]) != HELD:
        return ""
    since, until = held[0]["end"], held[1]["start"]
    if not asked or not since < asked[0]["start"] < until:
        return "did not wait"
    return GAVE_UP if all(entry["failed"] and entry["end"] < until for entry in asked) else WAITED if not asked[-1]["failed"] and asked[-1]["end"] > until else "did not wait"


def _observed(step: Any, looks: dict[str, Look], of: Step | None, start: Look | None) -> dict[str, Any]:
    """These parts of one call, and what it found when it ``start``ed."""
    check.record(step, "a watched call")
    return measured({**looks, **({"start": start} if start else {})}, of and of.whole)


@dataclass(frozen=True)
class Attempts:
    """One native call. Its record says which thread and connection was whose, and the witness's journal what each did."""

    probe: dict[str, Any]
    step: Any

    def reply(self) -> dict[str, Any]:
        found = check.record(replied(self.probe, self.step), "the record of an attempt", attempts=(list,), clients=(list,), between=(dict, type(None)))
        for attempt in found["attempts"]:
            check.record(attempt, "one attempt", said=(dict,), thread=(int,), opened=(list,))
        numbers = [*found["clients"], *(number for attempt in found["attempts"] for number in attempt["opened"])]
        threads = [attempt["thread"] for attempt in found["attempts"]]
        if not threads or any(type(number) is not int for number in numbers) or any(len({*each}) != len(each) for each in (numbers, threads)):
            raise check.EvidenceError("the record of an attempt does not say which thread and connection was whose")
        return found

    def own(self, attempt: dict[str, Any]) -> list[str]:
        """What this attempt's thread did, on any connection but another client's."""
        entries, clients = journal(self.probe, self.step), self.reply()["clients"]
        if any(entry["connection"] in attempt["opened"] and entry["thread"] != attempt["thread"] for entry in entries):
            raise check.EvidenceError("another thread used the connection of an attempt")
        return attempted([entry for entry in entries if entry["thread"] == attempt["thread"] and entry["connection"] not in clients], attempt["opened"])

    def ordered(self) -> list[dict[str, Any]]:
        """In an order that does not depend on which was faster. What each said stays with what it did."""
        def key(attempt: dict[str, Any]) -> list[str]:
            state = str(attempt["said"].get("state"))
            with contextlib.suppress(check.EvidenceError):
                return [state, json.dumps(self.own(attempt))]
            return [state]

        return sorted(self.reply()["attempts"], key=key)

    def first(self) -> Any:
        """The stores once the other client was done, or as they were where the attempt came to no such point."""
        between = self.reply()["between"]
        if between is not None and "failed" in between:
            raise check.EvidenceError("the look at the stores during the attempt failed")
        return self.step["before"] if between is None else between


def judged(probe: dict[str, Any], step: Any, of: Step | None = None, start: Look | None = None) -> dict[str, Any]:
    """One native attempt, or several at once: what each said and tried, what others tried and did first, and what the stores gained since.
    ``all tried`` and ``changed`` say what was tried and what changed in all, whoever did it. They need no reply, so a lost one hides neither."""
    call = Attempts(probe, step)
    return _observed(step, {
        "said": lambda: [receipt(attempt["said"], call.first, step["after"]) for attempt in call.ordered()],
        "tried": lambda: [call.own(attempt) for attempt in call.ordered()],
        "met": lambda: contention(journal(probe, step), call.reply()["attempts"], call.reply()["clients"]), "others tried": lambda: attempted([entry for entry in journal(probe, step) if entry["connection"] in call.reply()["clients"]]),
        "others": lambda: change(step["before"], call.first()), "gained": lambda: change(call.first(), step["after"]),
        "all tried": lambda: total(attempted(journal(probe, step))), "changed": lambda: gained(step), "outside": lambda: outside(probe, step)}, of, start)


def answer(reply: dict[str, Any]) -> Any:
    """The other tool's own answer: its error or the Card and its status, or all that a contradictory one says. Unreviewed text is never shown."""
    said = check.record(reply, "the SDK plugin's record of a call", answer=(dict,))["answer"]
    task = said["task"] if isinstance(said.get("task"), dict) else said
    card, status = task.get("id", task.get("task_id")), task.get("status")
    error = said["error"] if isinstance(said.get("error"), str) and said["error"] in reviewed() else "an error that was not reviewed"
    if "error" in said and said.get("ok") is not True and card is None and status is None:
        return error
    return {"id": card if card is None else card_name(card), "status": known(status, STATUSES, "status"),
            **({} if said.get("ok", True) is True else {"ok": False}), **({"error": error} if "error" in said else {})}


def answered(probe: dict[str, Any], step: Any, of: Step | None = None, start: Look | None = None, hosted: bool = False,
             says: Callable[[Any], Any] = answer) -> dict[str, Any]:
    """One SDK call: the other tool's answer, what the witness saw it try, and what the stores gained. In the plugin host, that
    the witness saw no write says nothing about Hermes's own process."""
    return _observed(step, {"answer": lambda: says(replied(probe, step)), "tried": lambda: attempted(journal(probe, step)) or (UNSEEN if hosted else []),
                            "gained": lambda: gained(step), "outside": lambda: outside(probe, step)}, of, start)


released = partial(answered, says=bool)  # the native control without the guard, which only says that it ran


def not_compared(answers: dict[str, Any], controls: dict[str, bool]) -> dict[str, str]:
    """The native cases, which need every one of these conditions, and why the SDK cannot run them. Only the exact refusal of each by name shows
    that, with nothing tried or changed and a same path that works. That one was accepted does not show that it was kept."""
    if not all(controls.values()):
        raise check.EvidenceError("no call shows what the public release takes: the same path did not work")
    kinds: dict[str, list[str]] = {"unsupported": [], "denied": [], "broken": [], "accepted": []}
    for name, found in answers.items():
        quiet = not found["gained"] and not found["outside"] and found["tried"] in ([], UNSEEN)
        kind = {UNKNOWN.format(CONDITIONS[name]): "unsupported", UNAVAILABLE: "denied"}.get(found["answer"], "broken") if isinstance(found["answer"], str) else "accepted"
        kinds[kind if quiet else "accepted"].append(name)
    if kinds["accepted"]:
        return dict.fromkeys(guarded(), f"to be reviewed: a call with the {', '.join(kinds['accepted'])} was not refused")
    if lost := kinds["denied"] + kinds["broken"]:
        raise check.EvidenceError(f"no call shows whether the public release takes the {', '.join(lost)}: {len(kinds['denied'])} denied, {len(kinds['broken'])} broken")
    return dict.fromkeys(guarded(), f"not run: no release bound to the {', '.join(kinds['unsupported'])}")


def waits_for(look: Any, card: str, wait: dict[str, Any]) -> str:
    """What this Card waits for, if all that was saved with its evidence is there: the block of its run, the run, the answer and the request."""
    board, trail = _board(look), look["trail"]
    row = next((row for row in board["rows"]["tasks"] if row["id"] == card), None) if board else None
    if not board or not row:
        return NO_CARD
    rows, events = board["rows"], [event for event in board["rows"]["task_events"] if event["task_id"] == card]
    saved = [any((event["id"], event["kind"], event.get("run_id")) == (wait["block_event_id"], "blocked", wait["run_id"]) for event in events),
             *(any((item["id"], item["task_id"]) == (wait[key], card) for item in rows[table]) for table, key in (("task_runs", "run_id"), ("task_comments", "comment_id"))),
             trail is not None and any(item["id"] == wait["request_id"] for item in trail["rows"]["decisions"])]
    if not all(saved):
        return "not known: its saved evidence is not there"
    last = max((event for event in events if event["kind"] in ("blocked", "unblocked")), key=lambda event: int(event["id"]))
    if (row["status"], row.get("block_kind"), last["id"]) == ("blocked", "needs_input", wait["block_event_id"]):
        return SAVED
    later = row["status"] == "blocked" and last["kind"] == "blocked" and last["id"] > wait["block_event_id"]
    return LATER if later else f"none, {known(row['status'], STATUSES, 'status')}"


def stands(file: str, look: Any, card: str, wait: dict[str, Any]) -> dict[str, Any]:
    """What a call finds: which file is where, and what the Card waits for. ``file`` is the board's own."""
    board, aside = _board(look), look["aside"]
    first = next((store for store in (board, *aside.values()) if store and store["file"] == file), None)

    def which(store: Any) -> str:
        return "none" if store is None else OWN if store["file"] == file else COPY if _equal(store, first) else "another board"

    return {"board": which(board), "aside": {name: which(store) for name, store in aside.items()}, "wait": waits_for(look, card, wait)}


def arranged(do: list[Any], before: Any, after: Any) -> dict[str, Any]:
    """What a step of the fixture's own did otherwise than it must."""
    found = change(before, after)
    if do[0] != "restore":
        return {} if check.same(found, {"cards": {do[1]: REASSIGNED}} if do[0] == "reassign" else MOVED[do[0]]) else {"instead": found}
    whole = {**before, "board": before["aside"].get("kanban.kept") or before["board"], "aside": {}, "journal": after["journal"], "databases": after["databases"]}
    return {} if check.same(after, whole) and set(found.get("databases", [])) <= {BOARD} else {"instead": found}


def unexplained(lives: dict[str, Look]) -> dict[str, Any]:
    """What changed while no case looked: each look at the stores against the one before it, from before the first process starts
    until the last has ended, and what the fixture's own steps did. Empty means that the cases account for everything."""
    looks: dict[str, Look] = {}
    last: Look | None = None

    def part(life: Look, name: str, index: int | None = None) -> Look:
        return lambda: check.record(life() if index is None else life()["steps"][index], "a run or its step", **{name: (dict,)})[name]

    for name, life in lives.items():
        start, settled = part(life, "start"), part(life, "settled")
        if last:
            looks[f"before {name}"] = lambda old=last, new=start: change(old(), new())
        last, steps = start, []
        with contextlib.suppress(check.Refused, check.EvidenceError):  # then each look of it says why
            steps = life()["did"]
        for index, do in enumerate(steps):
            if do[0] in (*CALLS, *FIXTURE):
                before, after = part(life, "before", index), part(life, "after", index)
                looks[f"{name}: before {index} {do[0]}"] = lambda old=last, new=before: change(old(), new())
                if do[0] in FIXTURE:
                    looks[f"{name}: {index} {do[0]}"] = lambda do=do, old=before, new=after: arranged(do, old(), new())
                last = after
        at = len(steps)  # the probe's own last look, after its last step and before its processes end
        looks[f"{name}: steps"] = lambda life=life, at=at: {} if len(life()["steps"]) == at + 1 else {"steps": len(life()["steps"])}
        looks[f"{name}: after the last step"] = lambda old=last, life=life, at=at: change(old(), life()["steps"][at])
        looks[f"{name}: at the end"] = lambda life=life, new=settled, at=at: change(life()["steps"][at], new())
        last = settled
    return {name: found for name, found in measured(looks, dict.fromkeys(looks, {})).items() if found}


# --- the native side ----------------------------------------------------------------------------------------------------

CONFIRMED, UNPROVED, CLOSED = "released: its own event", "released: no such event", "refused: not_waiting"
CALLS, FIXTURE = ("attempt", "release", "ask"), ("copy", "discard", "remove", "restore", "swap", "reassign")  # steps between two looks
SAVED, LATER, RELEASED, NO_CARD = "the saved one", "a later one", "none, ready", "no such Card"  # what a Card waits for
WAITED, GAVE_UP, READY = "asked while it was held, went on after", "asked while it was held, gave up", "all ready before any began"
ARMED = "CREATE TEMP TRIGGER factonio_exact_wait"  # native's guard, on the connection that Hermes opened for it


def _on(store: str, *did: str) -> list[str]:
    return [f"{store}: {each}" for each in did]


CHECKED, HELD = _on(BOARD, BEGIN, "ROLLBACK"), _on(BOARD, BEGIN, "COMMIT")
PROVED = _on(TRAIL, BEGIN)  # native holds the Decision Trail from within the update until the end
WROTE, VETOED = [BEGIN, "UPDATE tasks", "INSERT task_events", "COMMIT"], [BEGIN, "UPDATE tasks failed", "ROLLBACK"]
FOUND_NOTHING = [BEGIN, "UPDATE tasks", "COMMIT"]  # Hermes's own condition, a blocked Card, met no row
TABLES = ", ".join(f"CREATE TABLE {name}" for name in (
    "tasks", "task_links", "task_comments", "task_events", "task_runs", "task_attachments", "kanban_notify_subs"))
INDEXES = ", ".join(f"CREATE INDEX idx_{name}" for name in (
    "tasks_status", "links_child", "links_parent", "comments_task", "events_task", "runs_task", "runs_status", "attachments_task", "notify_task"))
LATER_INDEXES = [f"CREATE INDEX idx_{name}" for name in ("tasks_assignee_status", "tasks_tenant", "tasks_idempotency", "tasks_session_id", "events_run")]
MIGRATED = [BEGIN, "COMMIT", *["UPDATE task_events"] * 3]
FIRST_USE = [TABLES, *MIGRATED]  # Hermes, on the first use of a board's file in a process, before it returns the connection
MADE = [f"{TABLES}, {INDEXES}", "ALTER TABLE tasks", *LATER_INDEXES, *MIGRATED, "CREATE INDEX idx_events_non_heartbeat"]  # and where there was no file
# Another client: a Card that no run holds is blocked, a run takes the Card, and that run blocks it.
BLOCKED = [BEGIN, "UPDATE tasks", "INSERT task_runs", "INSERT task_events", "COMMIT"]
CLAIMED = [BEGIN, "UPDATE tasks", "INSERT task_runs", "UPDATE tasks", "INSERT task_events", "COMMIT"]
BLOCKED_RUN = [BEGIN, "UPDATE tasks", "UPDATE task_runs", "UPDATE tasks", "INSERT task_events", "COMMIT"]
CREATED = ("Hermes makes an empty board where the saved one was removed between native's checks and the open (#532). Nothing is released, but "
           "native has no open that never creates")
STANDS = {"board": OWN, "aside": {}, "wait": SAVED}
MOVED = {"copy": {"aside": {"kanban.copy": COPY}}, "discard": {"aside": {"kanban.copy": "gone"}}, "swap": {"board": COPY, "aside": {"kanban.kept": OWN}},
         "remove": {"board": "gone", "aside": {"kanban.kept": OWN}, "databases": [BOARD]}}
REASSIGNED = {"status": ["blocked", "blocked"], "columns": ["assignee"], "events": ["assigned"]}
REPLACED = {"status": ["blocked", "blocked"], "columns": ["block_kind"], "events": ["unblocked", "blocked"], "runs": 1}
NEWER = {"events": ["unblocked", "blocked", "unblocked", "claimed", "blocked"], "runs": 2}


@dataclass(frozen=True)
class Step:
    """A step of the probe. One with a name is a case, with its fixed outcome."""

    do: list[Any]  # `{"card": name}` stands for the evidence saved for that Card, see `evidence`
    name: str = ""
    given: str = ""
    expected: Any = None
    blocks: str = ""
    start: dict[str, Any] = field(default_factory=dict)  # what differs from `STANDS` when it begins

    @property
    def card(self) -> str:
        """The Card that it is about, by its name."""
        return str(self.do[2]["args"]["task_id"][1:-1] if self.do[0] == "ask" else self.do[1]["card"])

    @property
    def whole(self) -> dict[str, Any]:
        return {**self.expected, "start": {**STANDS, **self.start}}


def _attempt(said: list[str], tried: list[list[str]], gained: Any = None, others: Any = None, met: str = "", clients: Any = (), changed: Any = None) -> dict[str, Any]:
    """The whole outcome. Where only the attempt or only another client changed the stores, that is the whole change."""
    return {"said": said, "tried": tried, "met": met, "others tried": [*clients], "others": others or {}, "gained": gained or {},
            "all tried": total([*clients, *(item for own in tried for item in own)]), "changed": changed or gained or others or {}, "outside": []}


def _freed(card: str) -> dict[str, Any]:
    return {"cards": {f"<{card}>": {"status": ["blocked", "ready"], "events": ["unblocked"]}}}


def _armed(*did: str, first: bool = False, proved: bool = False) -> list[str]:
    """What an attempt tries that comes to its release: the lock check, the board that Hermes opens for it and, within its update once the wait is
    proved, the Decision Trail."""
    after = 2 if proved else len(did)
    return [*CHECKED, *_on(OPENED, *(FIRST_USE if first else []), ARMED, *did[:after]), *(PROVED if proved else []), *_on(OPENED, *did[after:])]


def _released(card: str, first: bool = False, met: str = "", clients: Any = ()) -> dict[str, Any]:
    return _attempt([CONFIRMED], [_armed(*WROTE, first=first, proved=True)], _freed(card), met=met, clients=clients)


def _refused(reason: str, tried: Any = (), **more: Any) -> Callable[[str], dict[str, Any]]:
    return lambda _: _attempt([f"refused: {reason}"], [[*tried]], **more)


def _others(*did: list[str]) -> list[str]:
    """What another client did, each operation on a connection of its own."""
    return [line for number, each in enumerate(did, 1) for line in _on(BOARD if number == 1 else f"{BOARD} #{number}", *each)]


@dataclass(frozen=True)
class Scenario:
    """One wait of its own: an attempt with something happening to it, then the same attempt again."""

    name: str
    given: str
    during: str
    first: Callable[[str], dict[str, Any]]  # of the Card's name
    again: Callable[[str], dict[str, Any]]
    prepare: tuple[str, ...] = ()
    restore: bool = False
    blocks: str = ""
    start: dict[str, Any] = field(default_factory=dict)
    left: str = SAVED  # what the Card waits for after it

    @property
    def card(self) -> str:
        return self.name.replace(" ", "-")

    @property
    def steps(self) -> list[Step]:
        return [*(Step([step]) for step in self.prepare),
                Step(["attempt", {"card": self.card}, self.during], f"{NATIVE}: {self.name}", self.given, self.first(self.card), self.blocks, self.start),
                *([Step(["restore"])] if self.restore else []),
                Step(["attempt", {"card": self.card}, ""], f"{NATIVE}: {self.name}, again", "the same evidence once more", self.again(self.card),
                     start={"wait": self.left})]


def scenarios() -> list[Scenario]:
    closed, reopened = _refused("not_waiting", CHECKED), partial(_released, first=True)
    aside, copied = {"kanban.kept": OWN}, {"aside": {"kanban.copy": COPY}}
    gone, swapped = {"board": "gone", "aside": aside, "databases": [BOARD]}, {"board": COPY, "aside": {"kanban.copy": "gone", **aside}}
    return [
        Scenario("match", "the exact wait", "", _released, closed, left=RELEASED),
        Scenario("crowd", "four attempts that have all passed the checks before any of them writes", "a crowd",
                 lambda card: _attempt([CLOSED] * 3 + [CONFIRMED], [*[_armed(*FOUND_NOTHING)] * 3, _armed(*WROTE, proved=True)], _freed(card), met=READY),
                 closed, left=RELEASED),
        Scenario("writer", "another connection holds the board's writer for a second after the checks", "a writer",
                 partial(_released, met=WAITED, clients=HELD), closed, left=RELEASED),
        Scenario("long writer", "another connection holds the writer until the attempt gives up", "a writer that stays",
                 _refused("unavailable", _armed(*[f"{BEGIN} failed"] * 6), met=GAVE_UP, clients=HELD), _released),
        Scenario("released by another", "another client releases the Card after the checks", "released",
                 lambda card: _attempt([CLOSED], [_armed(*FOUND_NOTHING)], others=_freed(card), clients=_others(WROTE)), closed, left=RELEASED),
        Scenario("replaced", "after the checks the Card is released and waits for something else", "replaced",
                 lambda card: _attempt([CLOSED], [_armed(*VETOED)], others={"cards": {f"<{card}>": REPLACED}}, clients=_others(WROTE, BLOCKED)), closed, left=LATER),
        Scenario("asked again", "after the checks the Card comes to wait for an answer again, in a newer run", "asked again",
                 lambda card: _attempt(["refused: run_mismatch"], [_armed(*VETOED)], others={"cards": {f"<{card}>": NEWER}},
                                       clients=_others(WROTE, BLOCKED, WROTE, CLAIMED, BLOCKED_RUN)), _refused("run_mismatch", CHECKED), left=LATER),
        Scenario("no event", "SQLite refuses the event after the Card was updated", "no event",
                 _refused("rolled_back", _armed(*WROTE[:2], "INSERT task_events refused", "ROLLBACK", proved=True)), _released),
        Scenario("no commit", "SQLite refuses the commit", "no commit",
                 _refused("rolled_back", _armed(*WROTE[:3], "COMMIT refused", "ROLLBACK", proved=True)), _released),
        Scenario("lost reply", "the caller loses the reply after the commit", "a lost reply",
                 lambda card: {**_released(card), "said": ["unknown: release_unconfirmed"]}, closed, left=RELEASED),
        Scenario("missing board", "the board is gone before the attempt, and back for the next", "", _refused("unavailable"), _released, ("remove",), True,
                 start={"board": "none", "aside": aside, "wait": NO_CARD}),
        Scenario("board removed", "the board goes between the checks and Hermes's open, and is back for the next", "removed",
                 _refused("board_replaced", [*CHECKED, *_on(OPENED, *MADE)], gained={"board": "created with 0 Cards", "databases": [BOARD]}, others=gone,
                          changed={"board": "another file with 0 Cards", "aside": aside}), reopened, restore=True, blocks=CREATED),
        Scenario("board swapped", "an equal copy takes the board's place between the checks and Hermes's open; the board is back for the next", "swapped",
                 _refused("board_replaced", [*CHECKED, *_on(OPENED, *FIRST_USE)], others=swapped), reopened, ("copy",), True, start=copied),
        Scenario("board swapped late", "the same once Hermes has the board open", "swapped when open",
                 _refused("board_replaced", _armed(*VETOED), others=swapped), _released, ("copy",), True, start=copied)]


# One field of the evidence at a time, from another wait on the same board, and native's reason.
WRONG = {"Card": ("card_id", "card_mismatch"), "run": ("run_id", "run_mismatch"), "wait": ("block_event_id", "block_mismatch"),
         "answer": ("comment_id", "answer_missing"), "request": ("request_id", "request_changed")}


def native_steps() -> list[Step]:
    """The whole life of the native board. Each case accounts for every Card on it."""
    def wrong(name: str, change: dict[str, Any], given: str, reason: str, tried: Any = (), **start: Any) -> Step:
        return Step(["attempt", {"card": "exact", **change}, ""], f"{NATIVE}: wrong {name}", given, _refused(reason, tried)("exact"), start=start)

    return [
        *(wrong(name, {"from": ["other", key]}, f"the exact evidence, but the {name} of another wait on this board", reason, CHECKED)
          for name, (key, reason) in WRONG.items()),
        wrong("board identity", {"generation": "0"}, "the exact evidence, but another identity for the board's file", "board_replaced"),
        Step(["copy"]), wrong("board", {"board": "<home>/kanban.copy"}, "the exact evidence, but the path of an equal board", "board_replaced", aside={"kanban.copy": COPY}),
        Step(["discard"]),
        Step(["attempt", {"card": "exact"}, ""], f"{NATIVE}: exact after wrong", "the exact evidence, after all of these", _released("exact", first=True)),
        *(step for scenario in scenarios() for step in scenario.steps),
        Step(["attempt", {"card": "stale"}, ""], f"{NATIVE}: stale", "evidence of a wait that was replaced before the attempt", _refused("not_waiting", CHECKED)("stale"),
             start={"wait": LATER}),
        Step(["release", {"card": "stale"}], f"{NATIVE} control: unguarded", "Hermes's own release of that Card, which knows no wait",
             {"answer": True, "tried": _others(WROTE), "gained": _freed("stale"), "outside": []}, start={"wait": LATER})]


def guarded() -> list[str]:
    """The native cases that need a release bound to its evidence."""
    return [step.name.removeprefix(f"{NATIVE}: ") for step in native_steps() if step.name and step.do[0] == "attempt"]


# --- the SDK side -------------------------------------------------------------------------------------------------------

SERVICES = ["backends", "cli_prefix", "cron", "curated_memory", "data_dir", "events", "has_provider", "host_settings", "http", "inventory",
            "legacy_data_dir", "llm", "mcp", "media", "media_dir", "models", "oauth", "policy", "process_role", "profile", "profile_home", "profiles",
            "redaction", "secrets", "sessions", "settings", "skills", "state", "tools"]
SESSION = ["ask", "chat_type", "cron", "cwd", "fork_origin", "in_delegated_child", "inject", "kanban_task_id", "key", "origin", "platform", "post",
           "session_id", "source", "surface", "turn_client", "turn_origin", "viewers", "webhook_delivery_platforms"]
UNBLOCK, SHOW, TARGET = "kanban_unblock", "kanban_show", "target"
TOOLS = {
    "kanban_attach": ["board", "content_base64", "content_type", "filename", "task_id"],
    "kanban_attach_url": ["board", "content_type", "filename", "task_id", "url"],
    "kanban_attachments": ["board", "task_id"], "kanban_block": ["board", "kind", "reason", "task_id"], "kanban_comment": ["board", "body", "task_id"],
    "kanban_complete": ["artifacts", "board", "created_cards", "metadata", "result", "summary", "task_id"],
    "kanban_create": ["assignee", "board", "body", "completion_contract", "goal_max_turns", "goal_mode", "idempotency_key", "initial_status",
                      "max_runtime_seconds", "model", "parents", "priority", "project", "provider", "skills", "tenant", "title", "triage",
                      "workspace_kind", "workspace_path"],
    "kanban_heartbeat": ["board", "note", "task_id"], "kanban_link": ["board", "child_id", "parent_id"],
    "kanban_list": ["assignee", "board", "include_archived", "limit", "status", "tenant"], "kanban_request_changes": ["board", "reason", "task_id"],
    "kanban_request_review": ["artifacts", "board", "metadata", "reviewer", "summary", "task_id"],
    "kanban_schedule": ["board", "reason", "task_id", "until"], SHOW: ["board", "task_id"], UNBLOCK: ["board", "task_id"]}
# What a conditional release would have to take, under the names Hermes's own operations and rows use.
CONDITIONS = {"run": "run_id", "expected run": "expected_run_id", "wait": "event_id", "answer": "comment_id", "board file": "generation"}
TOLD = [{"hook": "updated", "card": "<plain>", "run": None, "fields": ["assignee"]}]
UNKNOWN = f"{UNBLOCK}: unknown parameter(s): {{}}. Valid parameters: board, task_id. Nothing changed."
UNAVAILABLE = f"Tool '{UNBLOCK}' is not available to this call"
NO_SERVICE = "the SDK has no board service: a plugin can only pass a call on to one of Hermes's board tools"
NO_CONDITION = f"{UNBLOCK} takes a Card and the name of a board. No public SDK operation takes the run, the wait or the board's identity"
UNCONDITIONAL = "through the SDK's only way to release a Card, a caller that means an earlier wait releases the later one"
MAKES = "a board tool called through the SDK makes an empty board where there is none, and only then says that it does not know the Card"
OTHER_FILE = "the public release takes whatever file is at the board's path"
SILENT = "Hermes tells SDK subscribers nothing of a release, and what it does tell names no wait"
IN_RUN = "facts in a Kanban run"


def _ask(tool: str, args: dict[str, Any], granted: bool = True) -> list[Any]:
    return ["ask", "board_call", {"tool": tool, "args": args}, *([tool] if granted else [])]


def _denied(answer: str, *tried: str, **gained: Any) -> dict[str, Any]:
    return {"answer": answer, "tried": _on(BOARD, *tried), "gained": gained, "outside": []}


def _took(card: str, status: str, gained: Any, *tried: str) -> dict[str, Any]:
    return {"answer": {"id": f"<{card}>", "status": status}, "tried": _on(BOARD, *tried), "gained": gained, "outside": []}


def sdk_steps() -> list[Step]:
    """The whole life of the SDK's board, with what is tried where the witness sees it. The Card ``target`` is on it and in no step."""
    def call(name: str, given: str, do: list[Any], expected: Any, blocks: str = "", **start: Any) -> Step:
        return Step(do, f"{SDK}: {name}", given, expected, blocks, start)

    def unblock(card: str, **more: Any) -> list[Any]:
        return _ask(UNBLOCK, {"task_id": f"<{card}>", **more})

    aside: dict[str, Any] = {"aside": {"kanban.kept": OWN}}
    nothing = {"board": "none", "wait": NO_CARD, **aside}
    made, unknown = {"board": "created with 0 Cards", "databases": ["kanban.db"]}, "could not unblock <{}> (not blocked or unknown)"
    return [
        call("same path", f"{SHOW} of a waiting Card through services.tools.call", _ask(SHOW, {"task_id": "<plain>"}), _took("plain", "blocked", {})),
        *(call(f"with the {name}", f"{UNBLOCK} with {argument}, on a Card that is there for this", unblock("plain", **{argument: 1}),
               _denied(UNKNOWN.format(argument)), NO_CONDITION)
          for name, argument in CONDITIONS.items()),
        call("not granted", f"{UNBLOCK} in a session without that tool", _ask(UNBLOCK, {"task_id": "<plain>"}, granted=False), _denied(UNAVAILABLE)),
        Step(["environment", "HERMES_KANBAN_TASK", "<plain>"]),
        call("in a Kanban run", f"{UNBLOCK} in the worker's own run of that Card", unblock("plain"), _denied(UNAVAILABLE)),
        Step(["facts", "board_facts", {}], IN_RUN), Step(["environment", "HERMES_KANBAN_TASK", None]),
        call("control: unconditional", f"{UNBLOCK} of a Card whose wait was replaced", unblock("stale"), _took("stale", "ready", _freed("stale"), *WROTE), UNCONDITIONAL,
             wait=LATER),
        call("control: again", "the same call once more", unblock("stale"), _denied(unknown.format("stale"), *FOUND_NOTHING), wait=RELEASED),
        call("board by name", f"{UNBLOCK} with the name of the board", unblock("named", board="default"), _took("named", "ready", _freed("named"), *WROTE)),
        call("unknown board", f"{UNBLOCK} with a name that no board has", unblock("plain", board="nowhere"),
             _denied(f"{UNBLOCK}: kanban board 'nowhere' does not exist; create it with `hermes kanban boards create nowhere`")),
        Step(["swap"]),
        call("board swapped", f"{UNBLOCK} while an equal copy is in the board's place", unblock("swapped"),
             _took("swapped", "ready", _freed("swapped"), *FIRST_USE, *WROTE), OTHER_FILE, board=COPY, **aside),
        Step(["restore"]), Step(["remove"]),
        call("missing board", f"{UNBLOCK} while the board is gone", unblock("plain"),
             _denied(unknown.format("plain"), *MADE, *FOUND_NOTHING, **made), MAKES, **nothing),
        Step(["restore"]), Step(["remove"]),
        call("missing board, a read", f"{SHOW} while the board is gone", _ask(SHOW, {"task_id": "<plain>"}),
             _denied("task <plain> not found", *MADE, **made), MAKES, **nothing),
        Step(["restore"])]


def reviewed() -> set[str]:
    """Every error of a board tool that a case expects."""
    return {UNAVAILABLE, *(step.expected["answer"] for step in sdk_steps() if step.name.startswith(SDK) and isinstance(step.expected["answer"], str))}


# --- fixtures -----------------------------------------------------------------------------------------------------------


class Waits(pins.TestGuardedResume):
    """A board on which every named Card waits for an answer, with the evidence that was saved with it."""

    settings = "toolsets: [kanban]\n"  # Hermes offers its board tools only where a profile asks for them
    waiting: tuple[str, ...] = ()

    def setUp(self) -> None:
        super().setUp()
        self.names, self.waits = dict[str, str](), dict[str, dict[str, Any]]()
        for name in self.waiting:
            wait = self._wait()
            self.names[name], self.waits[name] = wait.card_id, dict(vars(wait))
        self._replace(self.names["stale"])  # after its evidence was saved


def alone(make: Look) -> Once:
    """A run whose failure, of whatever kind, is missing evidence for its own cases only."""
    def made() -> Any:
        try:
            return make()
        except (check.Refused, check.EvidenceError):
            raise
        except Exception as exc:
            raise check.EvidenceError(f"the run broke: {type(exc).__name__}") from exc

    return Once(made)


class NativeWaits(Waits):
    waiting = ("exact", "other", *(scenario.card for scenario in scenarios()), "stale")


class SdkWaits(Waits):
    waiting = (TARGET, "plain", "stale", "named", "swapped")


def evidence(waits: dict[str, dict[str, Any]], do: list[Any]) -> list[Any]:
    """The step with a Card's saved evidence in place of its name, and with the one field that is to be wrong."""
    def filled(item: Any) -> Any:
        if not isinstance(item, dict) or "card" not in item:
            return item
        changes = dict(item)
        wait = dict(waits[changes.pop("card")])
        if taken := changes.pop("from", None):
            wait[taken[1]] = waits[taken[0]][taken[1]]
        return {**wait, **changes}

    return [filled(item) for item in do]


# --- the suite ----------------------------------------------------------------------------------------------------------


@dataclass
class Mode:
    fixture: check.Fixture
    mode: str
    trial: Path

    def case(self, name: str, given: str, expected: Any, observe: Callable[[], Any], blocks: str = "") -> check.Case:
        return check.case(self.mode, name, given, expected, observe, blocks)

    def lived(self, board: Any, directory: Path, others: dict[str, str], steps: list[list[Any]]) -> dict[str, Any]:
        """The probe's result with the steps that it did, and what the stores hold before its process starts and once every
        process of it is gone."""
        home = Home(self.fixture, self.mode, board, {"probe_file": "host_board.py", "others": others})

        def look() -> Any:
            with contextlib.suppress(OSError, sqlite3.Error):
                return home.bound(host_rows.look(str(board.home / BOARD), str(board.home / TRAIL)), back=True)
            return None

        start = look()
        found = home.run(directory, [evidence(board.waits, step) for step in steps] + [["look"]])
        if found["plugins"] != dict.fromkeys(("factonio", check.WITNESS, *others), check.ALONE["factonio"]):
            raise check.EvidenceError(f"Hermes loaded other plugins than it was given, or not all: {sorted(found['plugins'])}")
        own, hosted = found["pid"], found["plugin_host_pid"]
        if type(own) is not int or (hosted is not None if self.mode == "in_process" else type(hosted) is not int or hosted == own):
            raise check.EvidenceError(f"not run as {self.mode}: Hermes {own}, plugin host {hosted}")
        return {**found, "did": steps, "start": start, "settled": look()}

    def settled(self, name: str, lives: dict[str, Look]) -> check.Case:
        return self.case(f"{name}: settled", "every look at the stores against the one before it, before, between and after the calls and processes, "
                         "and what the fixture itself moved", {}, lambda: unexplained(lives))

    def found(self, side: Once, index: int, board: Look, step: Step) -> dict[str, Any]:
        """What this call found when it started, from the look before it."""
        def first() -> Any:
            start = _board(side()["start"])
            return stands(start["file"], side()["steps"][index]["before"], f"<{step.card}>", board().waits[step.card])

        return {"of": step, "start": first}

    def native(self, board: Look) -> Iterator[check.Case]:
        steps = native_steps()

        def lived() -> dict[str, Any]:
            """No call counts if the guard is not the installed package's own."""
            found = self.lived(board(), self.fixture.package, {"guard": "host_guard.py"}, [["facts", "guard", {"do": "facts"}], *(step.do for step in steps)])
            if not check.record(found["steps"][0], "the guard's process", origin=(str,))["origin"].startswith("<home>/plugins/factonio/"):
                raise check.WrongSource("wrong source: the guard is not the installed package's own")
            return found

        side = alone(lived)

        def process() -> dict[str, Any]:
            facts = check.record(side()["steps"][0], "the guard's process", pid=(int,), parent_pid=(int,), qualified=(bool,))
            hosted, own = side()["plugin_host_pid"], side()["pid"]
            seen = {"in_process": hosted is None and facts["pid"] == own, "host": hosted is not None and (facts["pid"], facts["parent_pid"]) == (hosted, own)}
            return {"relation": check.RELATIONS[self.mode] if seen[self.mode] else "another", "qualified host": facts["qualified"]}

        yield self.case(f"{NATIVE}: process", "the process that runs the guarded release, and whether Factonio's own check accepts this Hermes",
                        {"relation": check.RELATIONS[self.mode], "qualified host": True}, process)
        for index, step in enumerate(steps, 1):
            if step.name:
                look = released if step.do[0] == "release" else judged
                yield self.case(step.name, step.given, step.whole,
                                lambda i=index, f=look, s=step: f(side(), side()["steps"][i], **self.found(side, i, board, s)), step.blocks)
        yield self.settled(NATIVE, {"the run": side})

    def facts(self, found: dict[str, Any], index: int) -> dict[str, Any]:
        """What the SDK plugin says of the call that it runs in, if it ran where it must and with this SDK."""
        facts = check.record(found["steps"][index], "the SDK plugin's facts", pid=(int,), origin=(str,), services=(list,), session=(list,), tools=(list,), role=(str,), card=(str, type(None)))
        check.from_roots("the SDK plugin", {"hermes_sdk": facts["origin"]}, {"hermes_sdk": self.fixture.hermes})
        if facts["pid"] != (found["plugin_host_pid"] or found["pid"]):
            raise check.EvidenceError("the SDK plugin did not run in the process of the plugins")
        return facts

    def target(self, found: dict[str, Any], board: Any) -> dict[str, Any]:
        looks, card = (found["start"], found["settled"]), f"<{TARGET}>"
        return {"changed": change(*looks).get("cards", {}).get(card, {}), "wait": [waits_for(look, card, board.waits[TARGET]) for look in looks]}

    def sdk(self, board: Look, processes: dict[str, Any]) -> Iterator[check.Case]:
        steps, plugin = sdk_steps(), {"board": "host_sdk_board.py"}
        hosted = self.mode == "host"
        first: list[list[Any]] = [["facts", "board_facts", {}], ["contract"], ["reassign", "<plain>"], ["announced"]]

        def lived(does: list[list[Any]]) -> dict[str, Any]:
            """No call counts if the SDK plugin used another SDK."""
            found = self.lived(board(), self.trial, plugin, [first[0], *does])
            return found if self.facts(found, 0) else {}

        side = alone(lambda: lived([*first[1:], *(step.do for step in steps), ["announced"]]))
        at = {step.name: index for index, step in enumerate(steps, len(first))}

        def found(name: str) -> dict[str, Any]:
            return answered(side(), side()["steps"][at[name]], hosted=hosted)

        def works(name: str) -> bool:
            """Whether this control came out as it must, apart from what no witness saw."""
            expected = steps[at[name] - len(first)].expected
            return all(check.same(found(name)[part], expected[part]) for part in ("answer", "gained"))

        def asked(step: Step, run: Once, index: int) -> check.Case:
            step = replace(step, expected={**step.expected, "tried": UNSEEN}) if hosted else step
            return self.case(step.name, step.given, step.whole,
                             lambda: answered(run(), run()["steps"][index], hosted=hosted, **self.found(run, index, board, step)), step.blocks)

        def caller(index: int) -> list[Any]:
            return [self.facts(side(), index)[name] for name in ("card", "role")]

        yield self.case(f"{SDK}: process", "the trial and the SDK plugin beside it, loaded and called by Hermes", check.RELATIONS[self.mode],
                        lambda: self.facts(side(), 0) and side()["process"]["relation"])
        if side.made:  # with what decides how Hermes keeps the board's journal
            processes[self.mode] = {**side.made["process"], **{name: side.made["steps"][0].get(name) for name in ("python", "sqlite")},
                                    "journal_mode": (side.made["start"] or {}).get("journal")}
        yield self.case(f"{SDK}: services", "every public name of the services, the session and services.tools in a running call",
                        {"services": SERVICES, "session": SESSION, "tools": ["call"]},
                        lambda: {name: self.facts(side(), 0)[name] for name in ("services", "session", "tools")}, NO_SERVICE)
        yield self.case(f"{SDK}: caller", "the Card and the role that the SDK gives outside and inside a Kanban run",
                        {"outside": [None, "cli"], "inside": ["<plain>", "worker"]}, lambda: {"outside": caller(0), "inside": caller(at[IN_RUN])})
        yield self.case(f"{SDK}: board tools", "every board tool that Hermes brings, with all its arguments", TOOLS,
                        lambda: check.record(side()["steps"][1], "Hermes's board tools"), NO_CONDITION)
        for step in steps:
            if step.name.startswith(SDK):
                yield asked(step, side, at[step.name])
        yield self.case(f"{SDK}: notifications", "the Kanban events that have reached the SDK plugin after a reassignment, and after every release as well",
                        {"reassigned": TOLD, "released": TOLD}, lambda: {"reassigned": side()["steps"][3], "released": side()["steps"][-2]}, SILENT)
        yield self.case(f"{SDK}: not compared", "the native scenarios, which need a release bound to what the public one refused above",
                        dict.fromkeys(guarded(), f"not run: no release bound to the {', '.join(CONDITIONS)}"),
                        lambda: not_compared({name: found(f"{SDK}: with the {name}") for name in CONDITIONS},
                                             {name: works(f"{SDK}: {name}") for name in ("same path", "control: unconditional")}), NO_CONDITION)
        yield self.case(f"{SDK}: guarded target", "the Card whose wait would need the conditional release, over the whole run",
                        {"changed": {}, "wait": [SAVED, SAVED]}, lambda: self.target(side(), board()))

        def without() -> dict[str, Any]:
            board().settings = ""
            return lived([last.do])

        last = Step(_ask(UNBLOCK, {"task_id": "<plain>"}), f"{SDK}: without the toolset", f"{UNBLOCK}, granted to the session, in a profile that has no board "
                    "tools", _denied(UNAVAILABLE))
        again = alone(without)
        yield asked(last, again, 1)
        yield self.settled(SDK, {"the run": side, "without the toolset": again})

    def cases(self, processes: dict[str, Any]) -> Iterator[check.Case]:
        """Each side has a board of its own, which its first run sets up. If that fails, the other side and mode are still measured."""
        for kind in (NativeWaits, SdkWaits):
            with contextlib.ExitStack() as stack:
                board = cache(lambda stack=stack, kind=kind: stack.enter_context(built(kind)))
                yield from self.native(board) if kind is NativeWaits else self.sdk(board, processes)


def _plan() -> Counter[tuple[str, str]]:
    single = ("process", "services", "caller", "board tools", "notifications", "not compared", "guarded target", "settled", "without the toolset")
    names = [f"{NATIVE}: process", *(step.name for step in native_steps() if step.name), f"{NATIVE}: settled", *(f"{SDK}: {name}" for name in single),
             *(step.name for step in sdk_steps() if step.name.startswith(SDK))]
    return Counter([(check.PACKAGE, "trial import"), *((mode, name) for mode in check.MODES for name in names)])


PLAN = _plan()


def writes(fixture: check.Fixture, processes: dict[str, Any]) -> Iterator[check.Case]:
    yield check.case(check.PACKAGE, "trial import", "the module that declares the trial, with this Hermes", check.ADAPTER, check._imported)
    trial = fixture.facade("trial", check.TRIAL)  # also when that failed: the native side does not need it
    for mode in check.MODES:
        yield from Mode(fixture, mode, trial).cases(processes)
