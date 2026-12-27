"""The ``writes`` suite of `check_sdk_host`: can a saved answer release exactly the wait it was given for, and nothing else?

Native answers with its own guarded release (`orchestrator.guarded_resume`), run in the process that Hermes runs plugins in.
The public Python SDK is asked what it has for the same: the services bound to a running call, the board tools it can reach
and what they take. It has no conditional release. So nothing here acts one out: the Card whose wait would need it is never
named to the SDK, and the unconditional tool is only tried on Cards that are there for that.

Each side has disposable boards of its own, set up through Hermes's and Factonio's public operations. What a call said, what it
tried and what the stores then hold are three observations. A look at the stores comes from a process that only reads.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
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
    "files other than databases that a call writes and threads that it starts; and a native attempt's statements on any connection but the "
    "one that Hermes opens for it, such as the Decision Trail's",
    "a board restored in place, with the same file and rows: native cannot tell it either (#532)",
    "approval, consent and who the owner is; reload, upgrade and rollback of an installation")


# --- decisions (pure) -------------------------------------------------------------------------------------------------

CARD_TABLES = {"task_events": "events", "task_runs": "runs", "task_comments": "comments"}
OUTSIDE = ("subprocess.", "os.exec", "os.posix_spawn", "os.fork", "os.system", "pty.", "socket.")
COPY = "an equal copy in another file"
ROWS = ("insert", "update", "delete")
SETTINGS = {f"sql {sqlite3.SQLITE_PRAGMA} {name}" for name in (
    "database_list", "schema_version", "page_count", "integrity_check", "journal_mode", "journal_size_limit", "synchronous",
    "wal_autocheckpoint", "foreign_keys", "secure_delete", "cell_size_check")}  # what Hermes asks and sets when it opens a board
UNSEEN = "not observed: Hermes runs its board tools in its own process, where there is no witness"


def _board(look: Any) -> Any:
    """The board in a look at the stores, if it is one that Cards can be read from, or ``None`` where there was no file."""
    board = check.record(look, "a look at the stores", board=(dict, type(None)), trail=(dict, type(None)), databases=(list,))["board"]
    if board is not None:
        rows = check.record(board, "a look at the board", file=(str,), rows=(dict,), schema=(str,), integrity=(list,))["rows"]
        check.record(rows, "a look at the board's tables", **dict.fromkeys(("tasks", *CARD_TABLES), (list,)))
    return board


def _card(card: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What changed on one Card. An old row that is gone or different is no new one, and shows as altered."""
    old, new = ({name: value for row in rows["tasks"] if row["id"] == card for name, value in row.items()} for rows in (before, after))
    found: dict[str, Any] = {}
    if old != new:
        found["status"] = [old.get("status"), new.get("status")]
        if more := sorted(name for name in {*old, *new} - {"status"} if old.get(name) != new.get(name)):
            found["columns"] = more
    for table, name in CARD_TABLES.items():
        first, last = ([row for row in rows[table] if row["task_id"] == card] for rows in (before, after))
        if added := [row for row in last if row["id"] not in {row["id"] for row in first}]:
            found[name] = [row["kind"] for row in added] if name == "events" else len(added)
        if [row for row in last if row not in added] != first:
            found[f"altered {name}"] = True
    return found


def _within(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What changed inside one board file. Nothing is left out: a table without Cards of its own shows by name."""
    cards = {row["id"] for side in (before, after) for row in side["tasks"]}
    cards |= {row["task_id"] for side in (before, after) for table in CARD_TABLES for row in side[table]}
    changed = {card: found for card in sorted(cards) if (found := _card(card, before, after))}
    tables = sorted(name for name in {*before, *after} - {"tasks", *CARD_TABLES} if before.get(name) != after.get(name))
    return {**({"cards": changed} if changed else {}), **({"tables": tables} if tables else {})}


def _file(before: Any, after: Any) -> str:
    """Whether the board is still the same file, and what a new one holds. Only one with the same schema too is a copy."""
    if before is None or after is None:
        return "" if before is after else "gone" if after is None else f"created with {len(after['rows']['tasks'])} Cards"
    if before["file"] == after["file"]:
        return ""
    return COPY if all(before[part] == after[part] for part in ("rows", "schema")) else f"another file with {len(after['rows']['tasks'])} Cards"


def change(before: Any, after: Any) -> dict[str, Any]:
    """Everything that differs between two looks. Empty means that nothing does, on any Card and in the Decision Trail."""
    old, new = _board(before), _board(after)
    found: dict[str, Any] = {}
    if file := _file(old, new):
        found["board"] = file
    elif new is not None:
        found.update(_within(old["rows"], new["rows"]))
    if old is not None and new is not None and old["schema"] != new["schema"]:
        found["schema"] = "changed"
    if new is not None and new["integrity"] != ["ok"]:
        found["integrity"] = new["integrity"]
    if before["trail"] != after["trail"]:
        found["trail"] = "changed"
    if other := sorted({*before["databases"]} ^ {*after["databases"]}):
        found["databases"] = other
    return found


def receipt(said: Any, before: Any, after: Any) -> str:
    """What an attempt told its caller. A release is confirmed only by the one event that the stores gained for it."""
    check.record(said, "what an attempt said", state=(str,), reason=(str,), event_id=(int, type(None)), landing=(str, type(None)))
    if said["state"] != "released":
        return f"{said['state']}: {said['reason']}"
    old, new = _board(before), _board(after)
    if old is None or new is None:
        return UNPROVED
    own = [row["task_id"] for row in new["rows"]["task_events"] if row not in old["rows"]["task_events"] and (row["id"], row["kind"]) == (said["event_id"], "unblocked")]
    return CONFIRMED if [row["status"] for row in new["rows"]["tasks"] if row["id"] in own] == [said["landing"]] else UNPROVED


def watched(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """A call that ran in the process of the plugins and was watched there, with both looks at the stores."""
    check.record(step, "a watched call", reply=(dict,), watched=(bool,), before=(dict,), after=(dict,))
    runs_plugins = probe["plugin_host_pid"] or probe["pid"]
    if not step["watched"] or step.get("pid") != runs_plugins:
        raise check.EvidenceError("the call was not watched in the process that runs the plugins")
    check.texts(step.get("seen"), "the witness's record of attempts")
    if step["reply"].get("pid") != runs_plugins:
        raise check.EvidenceError(f"the call did not run in the process of the plugins: {str(step['reply'].get('error'))[:200]}")
    return dict(step)


def attempted(seen: list[str]) -> list[str]:
    """The database writes among what the witness saw, whether or not anything of them stayed, in the words of an attempt's
    own record. It sees no ``ROLLBACK``: an update without a ``COMMIT`` was not kept. Every step on a schema is ``schema``, one
    after its equal is left out, and so is what only opens a board."""
    tried: list[str] = []
    for item in seen:
        if item == host_witness.UNWATCHED:
            found = item
        elif not item.startswith("sql ") or item in SETTINGS:
            continue
        else:
            verb, _, name = item.removeprefix("sql ").partition(" ")
            if verb in ROWS:
                found = "schema" if name.startswith("sqlite_") else f"{verb.upper()} {name}"
            elif verb == str(sqlite3.SQLITE_PRAGMA):
                found = f"PRAGMA {name}"
            else:
                found = "schema" if verb.isdigit() else verb
        tried += [found] if tried[-1:] != [found] else []
    return tried


def gained(step: dict[str, Any], start: Any = None) -> dict[str, Any]:
    """What the stores hold since, and what would have left them: a process or a connection."""
    return {"gained": change(start or step["before"], step["after"]), "outside": sorted({item for item in step["seen"] if item.startswith(OUTSIDE)})}


def judged(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """One native attempt: what it said and tried, what others did first, and what the stores gained since."""
    found = watched(probe, step)
    reply = check.record(found["reply"], "the record of an attempt", said=(list,), tried=(list,), ran_in=(list,), between=(dict, type(None)),
                         waited=(bool, type(None)))
    if set(reply["ran_in"]) - {found["pid"]}:
        raise check.EvidenceError("the attempt opened the board in another process")
    start = reply["between"] or found["before"]
    return {"said": sorted(receipt(said, start, found["after"]) for said in reply["said"]), "tried": sorted(reply["tried"]), "waited": reply["waited"],
            "others": change(found["before"], start), **gained(found, start)}


def released(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """The control without the guard."""
    found = watched(probe, step)
    return {"tried": attempted(found["seen"]), **gained(found)}


def answered(probe: dict[str, Any], step: Any) -> dict[str, Any]:
    """One SDK call: the other tool's answer, what the witness saw it try, and what the stores gained."""
    found = watched(probe, step)
    answer = check.record(found["reply"], "the SDK plugin's record of a call", answer=(dict,))["answer"]
    task = answer["task"] if isinstance(answer.get("task"), dict) else answer
    return {"answer": answer["error"] if "error" in answer else {"id": task.get("id", task.get("task_id")), "status": task.get("status")},
            "tried": attempted(found["seen"]), **gained(found)}


def hosted(found: dict[str, Any]) -> dict[str, Any]:
    """An SDK call in the plugin host. That the witness there saw no write says nothing about Hermes's own process."""
    return {**found, "tried": found["tried"] or UNSEEN}


def unbound(answers: dict[str, dict[str, Any]]) -> list[str]:
    """The conditions that the public release refuses to take, by what became of each on a Card that is there for this."""
    return [name for name, found in answers.items() if "unknown parameter(s)" in str(found["answer"]) and not (found["gained"] or found["tried"])]


def not_compared(answers: dict[str, dict[str, Any]]) -> dict[str, str]:
    """The native scenarios, all of which need every one of these conditions, and why the SDK cannot run them."""
    missing = unbound(answers)
    return dict.fromkeys([scenario.name for scenario in scenarios()], f"not run: no release bound to the {', '.join(missing)}" if missing else "can be run")


def untouched(card: str, first: Any, last: Any) -> dict[str, Any]:
    """One Card over a whole run."""
    old, new = _board(first), _board(last)
    if old is None or new is None:
        raise check.EvidenceError("no look at the guarded Card")
    return {"changed": _card(card, old["rows"], new["rows"]), "status": next((row["status"] for row in new["rows"]["tasks"] if row["id"] == card), None)}


# --- the native side ----------------------------------------------------------------------------------------------------

CONFIRMED, UNPROVED, CLOSED = "released: its own event", "released: no such event", "refused: not_waiting"
WROTE, VETOED = ["BEGIN", "UPDATE tasks", "INSERT task_events", "COMMIT"], ["BEGIN", "UPDATE tasks", "ROLLBACK"]
FOUND_NOTHING = ["BEGIN", "UPDATE tasks", "COMMIT"]  # Hermes's own condition, a blocked Card, met no row
CREATED = ("Hermes makes an empty board where the saved one was removed between native's checks and the open (#532). Nothing is released, but "
           "native has no open that never creates")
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


def _attempt(said: list[str], tried: list[Any], gained: Any = None, others: Any = None, waited: Any = None) -> dict[str, Any]:
    return {"said": said, "tried": tried, "waited": waited, "others": others or {}, "gained": gained or {}, "outside": []}


def _freed(card: str) -> dict[str, Any]:
    return {"cards": {f"<{card}>": {"status": ["blocked", "ready"], "events": ["unblocked"]}}}


def _released(card: str) -> dict[str, Any]:
    return _attempt([CONFIRMED], [WROTE], _freed(card))


def _refused(reason: str, *tried: Any, **more: Any) -> Callable[[str], dict[str, Any]]:
    return lambda _: _attempt([f"refused: {reason}"], list(tried), **more)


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

    @property
    def card(self) -> str:
        return self.name.replace(" ", "-")

    @property
    def steps(self) -> list[Step]:
        return [*(Step([step]) for step in self.prepare),
                Step(["attempt", {"card": self.card}, self.during], f"{NATIVE}: {self.name}", self.given, self.first(self.card), self.blocks),
                *([Step(["restore"])] if self.restore else []),
                Step(["attempt", {"card": self.card}, ""], f"{NATIVE}: {self.name}, again", "the same evidence once more", self.again(self.card))]


def scenarios() -> list[Scenario]:
    closed, gone = _refused("not_waiting"), {"board": "gone", "databases": ["kanban.db"]}
    return [
        Scenario("match", "the exact wait", "", _released, closed),
        Scenario("crowd", "four attempts that have all passed the checks before any of them writes", "a crowd",
                 lambda card: _attempt([CLOSED] * 3 + [CONFIRMED], [*[FOUND_NOTHING] * 3, WROTE], _freed(card)), closed),
        Scenario("writer", "another connection holds the board's writer for a second after the checks", "a writer",
                 lambda card: _attempt([CONFIRMED], [WROTE], _freed(card), waited=True), closed),
        Scenario("long writer", "another connection holds the writer until the attempt gives up", "a writer that stays",
                 _refused("unavailable", ["BEGIN"], waited=False), _released),
        Scenario("released by another", "another client releases the Card after the checks", "released",
                 lambda card: _attempt([CLOSED], [FOUND_NOTHING], others=_freed(card)), closed),
        Scenario("replaced", "after the checks the Card is released and waits for something else", "replaced",
                 lambda card: _attempt([CLOSED], [VETOED], others={"cards": {f"<{card}>": REPLACED}}), closed),
        Scenario("asked again", "after the checks the Card comes to wait for an answer again, in a newer run", "asked again",
                 lambda card: _attempt(["refused: run_mismatch"], [VETOED], others={"cards": {f"<{card}>": NEWER}}), _refused("run_mismatch")),
        Scenario("no event", "SQLite refuses the event after the Card was updated", "no event", _refused("rolled_back", VETOED), _released),
        Scenario("no commit", "SQLite refuses the commit", "no commit", _refused("rolled_back", [*WROTE[:3], "ROLLBACK"]), _released),
        Scenario("lost reply", "the caller loses the reply after the commit", "a lost reply",
                 lambda card: _attempt(["unknown: release_unconfirmed"], [WROTE], _freed(card)), closed),
        Scenario("missing board", "the board is gone before the attempt, and back for the next", "", _refused("unavailable"), _released, ("remove",), True),
        Scenario("board removed", "the board goes between the checks and Hermes's open, and is back for the next", "removed",
                 _refused("board_replaced", [], gained={"board": "created with 0 Cards", "databases": ["kanban.db"]}, others=gone), _released,
                 restore=True, blocks=CREATED),
        Scenario("board swapped", "an equal copy takes the board's place between the checks and Hermes's open; the board is back for the next", "swapped",
                 _refused("board_replaced", [], others={"board": COPY}), _released, ("copy",), True),
        Scenario("board swapped late", "the same once Hermes has the board open", "swapped when open",
                 _refused("board_replaced", VETOED, others={"board": COPY}), _released, ("copy",), True)]


# One field of the evidence at a time, from another wait on the same board, and native's reason.
WRONG = {"Card": ("card_id", "card_mismatch"), "run": ("run_id", "run_mismatch"), "wait": ("block_event_id", "block_mismatch"),
         "answer": ("comment_id", "answer_missing"), "request": ("request_id", "request_changed")}


def native_steps() -> list[Step]:
    """The whole life of the native board. Each case accounts for every Card on it."""
    def wrong(name: str, change: dict[str, Any], given: str, reason: str) -> Step:
        return Step(["attempt", {"card": "exact", **change}, ""], f"{NATIVE}: wrong {name}", given, _attempt([f"refused: {reason}"], []))

    return [
        *(wrong(name, {"from": ["other", key]}, f"the exact evidence, but the {name} of another wait on this board", reason)
          for name, (key, reason) in WRONG.items()),
        wrong("board identity", {"generation": "0"}, "the exact evidence, but another identity for the board's file", "board_replaced"),
        Step(["copy"]), wrong("board", {"board": "<home>/kanban.copy"}, "the exact evidence, but the path of an equal board", "board_replaced"), Step(["discard"]),
        Step(["attempt", {"card": "exact"}, ""], f"{NATIVE}: exact after wrong", "the exact evidence, after all of these", _released("exact")),
        *(step for scenario in scenarios() for step in scenario.steps),
        Step(["attempt", {"card": "stale"}, ""], f"{NATIVE}: stale", "evidence of a wait that was replaced before the attempt", _attempt([CLOSED], [])),
        Step(["release", {"card": "stale"}], f"{NATIVE} control: unguarded", "Hermes's own release of that Card, which knows no wait",
             {"tried": WROTE, "gained": _freed("stale"), "outside": []})]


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
UNAVAILABLE = f"Tool '{UNBLOCK}' is not available to this call"
NO_SERVICE = "the SDK has no board service: a plugin can only pass a call on to one of Hermes's board tools"
NO_CONDITION = f"{UNBLOCK} takes a Card and the name of a board. No public SDK operation takes the run, the wait or the board's identity"
UNCONDITIONAL = "through the SDK's only way to release a Card, a caller that means an earlier wait releases the later one"
MAKES = "a board tool called through the SDK makes an empty board where there is none, and only then says that it does not know the Card"
OTHER_FILE = "the public release takes whatever file is at the board's path"
SILENT = "Hermes tells SDK subscribers nothing of a release, and what it does tell names no wait"
IN_RUN = "facts in a Kanban run"
OPENED = ["schema", "BEGIN", "COMMIT", "UPDATE task_events"]  # Hermes, on the first use of a board's file


def _ask(tool: str, args: dict[str, Any], granted: bool = True) -> list[Any]:
    return ["ask", "board_call", {"tool": tool, "args": args}, *([tool] if granted else [])]


def _denied(answer: str, *tried: str, **gained: Any) -> dict[str, Any]:
    return {"answer": answer, "tried": [*tried], "gained": gained, "outside": []}


def _took(card: str, status: str, gained: Any, *tried: str) -> dict[str, Any]:
    return {"answer": {"id": f"<{card}>", "status": status}, "tried": [*tried], "gained": gained, "outside": []}


def sdk_steps() -> list[Step]:
    """The whole life of the SDK's board, with what is tried where the witness sees it. The Card ``target`` is on it and in no step."""
    def call(name: str, given: str, do: list[Any], expected: Any, blocks: str = "") -> Step:
        return Step(do, f"{SDK}: {name}", given, expected, blocks)

    def unblock(card: str, **more: Any) -> list[Any]:
        return _ask(UNBLOCK, {"task_id": f"<{card}>", **more})

    made, unknown = {"board": "created with 0 Cards", "databases": ["kanban.db"]}, "could not unblock <{}> (not blocked or unknown)"
    return [
        call("same path", f"{SHOW} of a waiting Card through services.tools.call", _ask(SHOW, {"task_id": "<plain>"}), _took("plain", "blocked", {})),
        *(call(f"with the {name}", f"{UNBLOCK} with {argument}, on a Card that is there for this", unblock("plain", **{argument: 1}),
               _denied(f"{UNBLOCK}: unknown parameter(s): {argument}. Valid parameters: board, task_id. Nothing changed."), NO_CONDITION)
          for name, argument in CONDITIONS.items()),
        call("not granted", f"{UNBLOCK} in a session without that tool", _ask(UNBLOCK, {"task_id": "<plain>"}, granted=False), _denied(UNAVAILABLE)),
        Step(["environment", "HERMES_KANBAN_TASK", "<plain>"]),
        call("in a Kanban run", f"{UNBLOCK} in the worker's own run of that Card", unblock("plain"), _denied(UNAVAILABLE)),
        Step(["facts", "board_facts", {}], IN_RUN), Step(["environment", "HERMES_KANBAN_TASK", None]),
        call("control: unconditional", f"{UNBLOCK} of a Card whose wait was replaced", unblock("stale"), _took("stale", "ready", _freed("stale"), *WROTE), UNCONDITIONAL),
        call("control: again", "the same call once more", unblock("stale"), _denied(unknown.format("stale"), *FOUND_NOTHING)),
        call("board by name", f"{UNBLOCK} with the name of the board", unblock("named", board="default"), _took("named", "ready", _freed("named"), *WROTE)),
        call("unknown board", f"{UNBLOCK} with a name that no board has", unblock("plain", board="nowhere"),
             _denied(f"{UNBLOCK}: kanban board 'nowhere' does not exist; create it with `hermes kanban boards create nowhere`")),
        Step(["swap"]),
        call("board swapped", f"{UNBLOCK} while an equal copy is in the board's place", unblock("swapped"),
             _took("swapped", "ready", _freed("swapped"), *OPENED, *WROTE), OTHER_FILE),
        Step(["restore"]), Step(["remove"]),
        call("missing board", f"{UNBLOCK} while the board is gone", unblock("plain"),
             _denied(unknown.format("plain"), *OPENED, "schema", *FOUND_NOTHING, **made), MAKES),
        Step(["restore"]), Step(["remove"]),
        call("missing board, a read", f"{SHOW} while the board is gone", _ask(SHOW, {"task_id": "<plain>"}),
             _denied("task <plain> not found", *OPENED, "schema", **made), MAKES),
        Step(["restore"])]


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
        """The probe's result, and what the stores hold once every process of it is gone."""
        home = Home(self.fixture, self.mode, board, {"probe_file": "host_board.py", "others": others})
        found = home.run(directory, [*(evidence(board.waits, step) for step in steps), ["look"]])
        if found["plugins"] != dict.fromkeys(("factonio", check.WITNESS, *others), check.ALONE["factonio"]):
            raise check.EvidenceError(f"Hermes loaded other plugins than it was given: {found['plugins']}")
        settled = host_rows.look(str(board.home / "kanban.db"), str(board.home / "plugin-data" / "factonio" / "trail.db"))
        return {**found, "settled": home.bound(settled, back=True)}

    def settled(self, side: Once, name: str) -> check.Case:
        return self.case(f"{name}: settled", "what the stores hold after every process has ended, against the last look before", {},
                         lambda: change(side()["steps"][-1], side()["settled"]))

    def native(self, board: Any) -> Iterator[check.Case]:
        steps = native_steps()
        side = Once(lambda: self.lived(board, self.fixture.package, {"guard": "host_guard.py"}, [["facts", "guard", {"do": "facts"}], *(step.do for step in steps)]))

        def process() -> dict[str, Any]:
            facts = check.record(side()["steps"][0], "the guard's process", pid=(int,), parent_pid=(int,), qualified=(bool,), origin=(str,))
            if not facts["origin"].startswith("<home>/plugins/factonio/"):
                raise check.WrongSource("wrong source: the guard is not the installed package's own")
            hosted, own = side()["plugin_host_pid"], side()["pid"]
            seen = {"in_process": hosted is None and facts["pid"] == own, "host": hosted is not None and (facts["pid"], facts["parent_pid"]) == (hosted, own)}
            return {"relation": check.RELATIONS[self.mode] if seen[self.mode] else "another", "qualified host": facts["qualified"]}

        yield self.case(f"{NATIVE}: process", "the process that runs the guarded release, and whether Factonio's own check accepts this Hermes",
                        {"relation": check.RELATIONS[self.mode], "qualified host": True}, process)
        for index, step in enumerate(steps, 1):
            if step.name:
                look = released if step.do[0] == "release" else judged
                yield self.case(step.name, step.given, step.expected, lambda i=index, f=look: f(side(), side()["steps"][i]), step.blocks)
        yield self.settled(side, NATIVE)

    def facts(self, found: dict[str, Any], index: int) -> dict[str, Any]:
        """What the SDK plugin says of the call that it runs in."""
        facts = check.record(found["steps"][index], "the SDK plugin's facts", pid=(int,), services=(list,), session=(list,), tools=(list,), role=(str,),
                             card=(str, type(None)), origin=(str,))
        check.from_roots("the SDK plugin", {"hermes_sdk": facts["origin"]}, {"hermes_sdk": self.fixture.hermes})
        if facts["pid"] != (found["plugin_host_pid"] or found["pid"]):
            raise check.EvidenceError("the SDK plugin did not run in the process of the plugins")
        return facts

    def sdk(self, board: Any, processes: dict[str, Any]) -> Iterator[check.Case]:
        steps, plugin = sdk_steps(), {"board": "host_sdk_board.py"}
        first: list[list[Any]] = [["facts", "board_facts", {}], ["contract"], ["reassign", "<plain>"], ["announced"], ["look"]]
        side = Once(lambda: self.lived(board, self.trial, plugin, [*first, *(step.do for step in steps), ["announced"]]))
        at = {step.name: index for index, step in enumerate(steps, len(first))}

        def answer(name: str) -> dict[str, Any]:
            return answered(side(), side()["steps"][at[name]])

        def asked(name: str, given: str, expected: dict[str, Any], observe: Callable[[], dict[str, Any]], blocks: str = "") -> check.Case:
            if self.mode == "host":
                return self.case(name, given, {**expected, "tried": UNSEEN}, lambda: hosted(observe()), blocks)
            return self.case(name, given, expected, observe, blocks)

        def caller(index: int) -> list[Any]:
            return [self.facts(side(), index)[name] for name in ("card", "role")]

        yield self.case(f"{SDK}: process", "the trial and the SDK plugin beside it, loaded and called by Hermes", check.RELATIONS[self.mode],
                        lambda: self.facts(side(), 0) and side()["process"]["relation"])
        processes[self.mode] = side.made.get("process")
        yield self.case(f"{SDK}: services", "every public name of the services, the session and services.tools in a running call",
                        {"services": SERVICES, "session": SESSION, "tools": ["call"]},
                        lambda: {name: self.facts(side(), 0)[name] for name in ("services", "session", "tools")}, NO_SERVICE)
        yield self.case(f"{SDK}: caller", "the Card and the role that the SDK gives outside and inside a Kanban run",
                        {"outside": [None, "cli"], "inside": ["<plain>", "worker"]}, lambda: {"outside": caller(0), "inside": caller(at[IN_RUN])})
        yield self.case(f"{SDK}: board tools", "every board tool that Hermes brings, with all its arguments", TOOLS,
                        lambda: check.record(side()["steps"][1], "Hermes's board tools"), NO_CONDITION)
        for step in steps:
            if step.name.startswith(SDK):
                yield asked(step.name, step.given, step.expected, lambda name=step.name: answer(name), step.blocks)
        yield self.case(f"{SDK}: notifications", "the Kanban events that have reached the SDK plugin after a reassignment, and after every release as well",
                        {"reassigned": TOLD, "released": TOLD}, lambda: {"reassigned": side()["steps"][3], "released": side()["steps"][-2]}, SILENT)
        yield self.case(f"{SDK}: not compared", "the native scenarios, which need a release bound to what the public one refused above",
                        dict.fromkeys([scenario.name for scenario in scenarios()], f"not run: no release bound to the {', '.join(CONDITIONS)}"),
                        lambda: not_compared({name: answer(f"{SDK}: with the {name}") for name in CONDITIONS}), NO_CONDITION)
        yield self.case(f"{SDK}: guarded target", "the Card whose wait would need the conditional release, over the whole run",
                        {"changed": {}, "status": "blocked"}, lambda: untouched(f"<{TARGET}>", side()["steps"][4], side()["settled"]))
        yield self.settled(side, SDK)

        def without() -> dict[str, Any]:
            board.settings = ""
            found = self.lived(board, self.trial, plugin, [_ask(UNBLOCK, {"task_id": "<plain>"})])
            return answered(found, found["steps"][0])

        yield asked(f"{SDK}: without the toolset", f"{UNBLOCK}, granted to the session, in a profile that has no board tools", _denied(UNAVAILABLE), without)

    def cases(self, processes: dict[str, Any]) -> Iterator[check.Case]:
        with built(NativeWaits) as board:
            yield from self.native(board)
        with built(SdkWaits) as board:
            yield from self.sdk(board, processes)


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
