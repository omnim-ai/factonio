"""The ``observers`` suite of `check_sdk_host`: the trial's three hooks through Hermes's own dispatch, beside the native ones.

Each scenario is a series of moments in one worker's life: events, and changes to what Hermes, the environment or the board
says about that worker. The trial and the unmodified package each live through it in a home, board and store of their own.
Of every event the case shows, one after the other: who was subscribed, whom Hermes called and in what order, whether it
refused to build the event, what the callback decided about the worker, what its observer was offered and what Hermes got
back. Of every moment it shows what the settled store then holds more than before. None of these stands for another.

Expected values are fixed here. In the plugin host they follow from one fact (`hosted`), which has a case of its own.
"""

from __future__ import annotations

import contextlib
import json
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from tests import check_sdk_host as check
from tests import host_beside, host_events, host_witness
from tests import test_insights_observation as pins
from tests.host_reads import Home, Once, attempted
from tests.test_insights_observation import CHILD, MAIN, ROTATED, TASK, TURN, TURN2
from tests.test_sdk_host_native import HISTORIES, PROVIDERS

TRIAL, NATIVE = "trial", "native"
TURNS, COMPACTIONS, REQUESTS = "pre_llm_call", "post_compaction", "post_api_request"
NEIGHBOURS = {"before": "host_beside.py", "later": "host_beside.py"}
SECOND = MAIN + "b"  # the session that run 2 admitted
LAUNCH = "launch:kanban"
STORE_FAILS = "control: a store that fails"
SETTLE = ["witness", "settle"]
CONTENT = {"PROMPT-TEXT-123": "a prompt", "RESPONSE-TEXT-456": "a reply", "TOOL-ARGS-789": "a tool argument"}
CLOCK = time.time()  # of every event and board here, so that a run still covers its events when it starts long after they were made
# What became of an event in the callback. The first ones are the trial's own reports.
OFFERED, CONFLICT = "offered", "SDK and native evidence differ"
NO_SDK, NO_NATIVE = "no SDK worker evidence", "no native worker evidence"
DELEGATED, FORKED, UNUSABLE, FAILED = "delegated child", "fork", "no usable identity in the event", "observer failed"
NO_IDENTITY, NOT_CALLED = "no worker identity", "not called"
UNMEASURED = (
    "a real worker launch or dispatcher admission: the launch policy and the board's admission row are fixtures",
    "a model turn: what Hermes's hook dispatch returns is shown, and what a turn does with a veto is read from Hermes's code",
    "a real delegated child, fork or compaction: only Hermes's own context for one, and the event it sends",
    "correct counts of the SDK path in the plugin host: without an identity nothing gets that far",
    "whether a request's address or key is kept: no event of this suite has one",
    "what a provider really accepts as reasoning effort: no route is called and no work starts",
    "several workers in one process, a queue that overflows, and an unload while events arrive",
    "writes, wake, approvals, shared state, reload, upgrade and rollback")


# --- decisions (pure) -------------------------------------------------------------------------------------------------


def vetoes(directives: list[Any]) -> list[str]:
    """The messages that end a turn, by the rule of its caller (``agent/turn_context.py``): a block with a message."""
    return [answer["message"].strip() for answer in directives if isinstance(answer, dict) and answer.get("action") == "block"
            and isinstance(answer.get("message"), str) and answer["message"].strip()]


def seen(step: dict[str, Any], side: str) -> dict[str, Any]:
    """How far one event got, each stage from its own evidence."""
    check.record(step, "the record of an event", subscribed=(list,), notes=(list,), rejected=(list,), directives=(list,))
    notes, order = [_noted(note) for note in step["notes"]], []
    own = {TRIAL: "delivered", NATIVE: "asked"}[side]
    for note in notes:
        order += [note["plugin"]] if note["event"] == "called" else ["factonio"] if note["event"] == own else []
    if order.count("factonio") > 1:
        raise check.EvidenceError("one event reached Factonio's callback more than once")
    offered = [note["kind"] for note in notes if note["event"] == "offered"]
    outcome = next((note["outcome"] if side == TRIAL else OFFERED if offered else UNUSABLE if note["identity"] else NO_IDENTITY
                    for note in notes if note["event"] == own), NOT_CALLED)
    if (outcome == OFFERED) != bool(offered):
        raise check.EvidenceError(f"the callback says {outcome!r} and its observer was offered {offered}")
    return {"subscribed": step["subscribed"], "called": order, "refused by Hermes": step["rejected"], "outcome": outcome,
            "offered": offered, "returned": step["directives"], "vetoes": vetoes(step["directives"])}


NOTED: dict[str, dict[str, tuple[type, ...]]] = {
    "called": {"plugin": (str,)}, "delivered": {"outcome": (str,)}, "asked": {"identity": (bool,)}, "offered": {"kind": (str,)}}


def _noted(note: Any) -> dict[str, Any]:
    event = check.record(note, "a note of an event", event=(str,))["event"]
    return check.record(note, f"the note {event!r}" if event in NOTED else "a note of an event", **NOTED.get(event, {}))


def supplied(steps: list[Any]) -> list[str]:
    """The marked texts that the events among these steps really carry."""
    payloads = [json.dumps(step[2]) for step in steps if step[0] == "event"]
    return [text for text in CONTENT if any(text in payload for payload in payloads)]


def _owner(key: str, held: dict[str, Any]) -> str:
    """The run number, if the run is one of this suite's own Card, or else the board and Card with it."""
    if "source" not in held and key.isdecimal():
        return key  # named by its number alone, which the witness never does
    source = held.get("source")
    if type(source) is not list or [type(item) for item in source] != [str, str, str, int] or source[0] != key:
        raise check.EvidenceError("the record of a run is malformed: source")
    _, board, card, run = source
    return str(run) if (board, card) == (pins.BOARD, TASK) else f"{run} of {card} on {board}"


def settled(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The runs of a store that was written out and could be read whole. A store that does not exist holds none. Two runs that
    their board, Card and number do not tell apart have no counts of their own."""
    check.record(step, "the settled store")
    if step.get("written") is not True or step.get("read") is not True or step.get("state") not in ("ok", "missing"):
        raise check.EvidenceError(f"the observations were not settled: {json.dumps({k: step.get(k) for k in ('written', 'state', 'read')})}")
    runs: dict[str, dict[str, Any]] = {}
    for key, held in check.record(step, "the settled store", runs=(dict,))["runs"].items():
        check.record(held, "the record of a run", complete=(bool,), **dict.fromkeys(host_witness.COUNTS, (int, float)))
        if (name := _owner(key, held)) in runs:
            raise check.EvidenceError(f"the store holds more than one run {name}, so its counts have no certain owner")
        runs[name] = held
    return runs


def gained(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What each run's counts grew by; a count that did not change is left out."""
    changes = {run: {name: value - before.get(run, {}).get(name, 0) for name, value in counts.items() if name not in ("complete", "source")}
               for run, counts in after.items()}
    if missing := set(before) - set(after):
        raise check.EvidenceError(f"runs {sorted(missing)} are gone from the store")
    if other := sorted(run for run, counts in before.items() if counts.get("source") != after[run].get("source")):
        raise check.EvidenceError(f"runs {other} are not the ones that the store held before")
    return {run: grown for run, counts in changes.items() if (grown := {name: value for name, value in counts.items() if value})}


def kept(look: Callable[[], Any]) -> Any:
    """What this shows, or why it shows nothing, for whoever needs it: see `taken`."""
    try:
        return look()
    except check.EvidenceError as exc:
        return exc


def taken(value: Any) -> Any:
    if isinstance(value, check.EvidenceError):
        raise value
    return value


def judged(expected: dict[str, Any], moment: dict[str, Any]) -> dict[str, Any]:
    """One side of a moment: each event and the gain by itself, as in `check.parts`."""
    def named(found: dict[str, Any]) -> dict[str, Any]:
        return {**{f"event {index}": event for index, event in enumerate(found["events"], 1)}, "gained": found["gained"]}

    if len(moment["events"]) != len(expected["events"]):
        return moment
    looks = {name: lambda v=value: taken(v) for name, value in named(moment).items()}
    *events, gained = check.parts(named(expected), looks).values()
    return {"events": events, "gained": gained}


def reconciled(intended: int, runs: dict[str, dict[str, Any]], run: str = "1") -> dict[str, Any]:
    """The requests that were completed, against what the store says about them. ``complete`` is the store's own word."""
    held = runs.get(run, {})
    known = {name: held.get(name, 0) for name in ("calls", "lost", "unclassified")}
    return {"completed": intended, **known, "unreported": intended - sum(known.values()), "complete": held.get("complete")}


# --- what happens, and the fixed outcomes ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One event and how it comes out on each side. ``kind`` is what an observer that takes it is offered."""

    hook: str
    payload: dict[str, Any]
    kind: str
    trial: str = OFFERED
    native: str = OFFERED
    within: tuple[str, ...] = (LAUNCH,)
    refusal: str = ""  # Hermes's reason not to build the SDK event
    returned: tuple[Any, ...] = ()
    subscribed: bool = True  # the trial; native always is

    @property
    def step(self) -> list[Any]:
        return ["event", self.hook, self.payload, list(self.within)]

    def expected(self, side: str, neighbours: bool) -> dict[str, Any]:
        outcome = {TRIAL: self.trial, NATIVE: self.native}[side]
        refused, subscribed = (self.refusal, self.subscribed) if side == TRIAL else ("", True)
        outcome = outcome if subscribed and not refused else NOT_CALLED
        around = (["before"], ["later"]) if neighbours else ([], [])
        returned = list(self.returned)
        if refused and self.hook == TURNS:  # Hermes puts its own refusal where the callback's answer would be
            block = {"action": "block", "message": f"This turn was not started because plugin 'factonio' could not inspect it: {refused}"}
            place = 1 if returned and "before" in returned[0]["message"] else 0
            returned.insert(place, block)
        return {"subscribed": [*around[0], *(["factonio"] if subscribed else []), *around[1]],
                "called": [*around[0], *([] if outcome == NOT_CALLED else ["factonio"]), *around[1]],
                "refused by Hermes": [refused] if refused else [], "outcome": outcome,
                "offered": [self.kind] if outcome == OFFERED else [], "returned": returned, "vetoes": vetoes(returned)}


def _turn(turn: str = TURN, session: str = MAIN, history: str = "text", message: str = "", **changes: Any) -> Event:
    content = host_events.BYTES if history == "bytes" else HISTORIES[history]
    payload = {**pins._turn(session, turn), "conversation_history": [{"role": "user", "content": content}]}
    returned = {"": (), **{form.format(name): ({"action": "block", "message": said.format(name)},) for name in NEIGHBOURS
                           for form, said in ((host_beside.VETO, "synthetic veto by {}"), (host_beside.BLANK, " "))}}[message]
    return Event(TURNS, {**payload, **({"user_message": message} if message else {})}, "TurnMarker",
                 **{"refusal": REFUSED_HISTORY.get(history, ""), "returned": returned, **changes})


def _call(name: str, turn: str = TURN, session: str = MAIN, provider: str = "named", payload: Optional[dict[str, Any]] = None,
          kind: str = "CallFact", **changes: Any) -> Event:
    """A completed request; ``payload`` changes single fields of the native characterization's. It names no address: to
    price the request for an SDK observer, Hermes may ask that address for its models."""
    made = {**pins._call(name, session=session, turn=turn, ago=500, now=CLOCK), "assistant_message": {"role": "assistant", "content": "PROMPT-TEXT-123"},
            "provider": PROVIDERS[provider], "base_url": None, **(payload or {})}
    return Event(REQUESTS, made, kind, **{"refusal": "" if provider == "named" else NULL_PROVIDER, **changes})


def _compacted(old: str, new: str, **changes: Any) -> Event:
    return Event(COMPACTIONS, pins._compaction(old, new), "Rotation", **changes)


Gain = dict[str, dict[str, Any]]
ONE: Gain = {"1": {"calls": 1, "duration_sum": 2.0, "output_sum": 120}}
NONE: Gain = {}


@dataclass(frozen=True)
class Moment:
    """Events and changes, then a look at the settled store: what the trial and native have gained since the last one."""

    name: str
    given: str
    steps: tuple[Any, ...]  # an `Event`, or another step of the probe
    trial: Gain = field(default_factory=dict)
    native: Gain = field(default_factory=dict)
    blocks: str = ""

    @property
    def events(self) -> list[Event]:
        return [step for step in self.steps if isinstance(step, Event)]


@dataclass(frozen=True)
class Scenario:
    name: str
    moments: list[Moment]
    completed: int = 0  # distinct requests of run 1's own turns, to reconcile at the end
    trial: dict[str, Any] = field(default_factory=dict)  # that reconciliation
    native: dict[str, Any] = field(default_factory=dict)
    blocks: str = ""
    facade: str = "observing"
    neighbours: bool = True
    environment: dict[str, str] = field(default_factory=dict)


REFUSED_HISTORY = dict.fromkeys(("NaN", "bytes"), "not finite JSON data")
NULL_PROVIDER = "ApiReceived: invalid provider"
UNTAKEN = "Hermes cannot build the turn's event from this history, so it blocks a turn that native lets through, before any callback"
UNSEEN = "Hermes rejects a completion without a provider, so the trial is never called for a request that native is called for"
UNREPORTED = "Hermes rejects a completion whose usage is no mapping, so the trial is never called and cannot even report it as lost; native is called"
NO_DURATION = "Hermes rejects a completion without a duration, so the trial is never called for a request that native is called for"
UNSTARTED = "the trial cannot credit a turn whose start it never saw, and what remains of the run still calls itself complete"
SILENT = "a finished request is missing, and what remains of the run still calls itself complete"
MISSING = "finished requests are missing from what the trial counts and reports as lost"
UNPOLICED = "the trial needs Hermes's launch label too, so a request that native counts is not credited without it"
UNPROVED = "a compaction that Hermes sends outside the worker's launch is not proven to the trial, so what follows it in the new session is lost"


def _environment(name: str, value: Optional[str]) -> list[Any]:
    return ["environment", name, value]


def _histories() -> Scenario:
    def moment(name: str, turn: str, **gains: Any) -> Moment:
        history = name.partition(" ")[0]
        return Moment(name, f"a turn start with {history} as history, and a request finished in that turn, as if it had gone on",
                      (_turn(turn, history=history), _call(turn, turn)), **{"trial": ONE, "native": ONE, **gains})

    return Scenario("histories", [moment("text", "turn-1"), moment("NaN", "turn-2", trial=NONE, blocks=UNTAKEN),
                                  moment("bytes", "turn-3", trial=NONE, blocks=UNTAKEN), moment("text again", "turn-4")],
                    4, _whole(2, 2), _whole(4), UNSTARTED)


def _whole(calls: int, unreported: int = 0, **changes: Any) -> dict[str, Any]:
    return {"completed": calls + unreported, "calls": calls, "lost": 0, "unclassified": 0, "unreported": unreported, "complete": True, **changes}


def _refusals() -> Scenario:
    def moment(name: str, given: str, message: str, history: str = "text", blocks: str = "") -> Moment:
        return Moment(name, given, (_turn(f"turn {name}", history=history, message=message),), blocks=blocks)

    return Scenario("vetoes", [
        moment("none", "a turn that nobody refuses", ""),
        moment("by a later plugin", "a plugin called after Factonio refuses the turn", host_beside.VETO.format("later")),
        moment("by an earlier plugin", "a plugin called before Factonio refuses the turn", host_beside.VETO.format("before")),
        moment("without a message", "a later plugin blocks with a blank message, which its caller does not take for a veto", host_beside.BLANK.format("later")),
        moment("beside a NaN history", "an earlier plugin refuses a turn that Hermes also cannot show the trial", host_beside.VETO.format("before"), "NaN", UNTAKEN)])


def _providers() -> list[Scenario]:
    return [
        Scenario("a named provider, then none", [
            Moment("named", "a valid turn start and a request finished by a named provider", (_turn(), _call("a")), ONE, ONE),
            Moment("null", "another request of that turn, finished with null as provider", (_call("b", provider="null"),), NONE, ONE, UNSEEN)],
            2, _whole(1, 1), _whole(2), SILENT),
        Scenario("no provider alone", [
            Moment("null", "a valid turn start and a request finished with null as provider", (_turn(), _call("a", provider="null")), NONE, ONE, UNSEEN)],
            1, {**_whole(0, 1), "complete": None}, _whole(1))]


def _usage() -> Scenario:
    def moment(name: str, given: str, payload: dict[str, Any], gain: dict[str, Any], kind: str = "CallFact", **changes: Any) -> Moment:
        untold = changes.pop("untold", "")
        event = _call(name, payload=payload, kind=kind, **({"refusal": untold} if untold else {}))
        return Moment(name, given, (event,), NONE if untold else {"1": gain}, {"1": gain}, **changes)

    timed = {"calls": 1, "duration_sum": 2.0}
    return Scenario("usage", [
        Moment("positive", "a turn start and a request with 120 output tokens", (_turn(), _call("positive")), ONE, ONE),
        moment("no usage", "null as usage", {"usage": None}, timed), moment("no output count", "usage without output tokens", {"usage": {"input_tokens": 9}}, timed),
        moment("zero", "0 output tokens", {"usage": {"output_tokens": 0}}, {**timed, "ambiguous_output": 1}),
        moment("negative", "-1 output tokens", {"usage": {"output_tokens": -1}}, {"lost": 1}, "LostEvent"),
        moment("text", "text as output tokens", {"usage": {"output_tokens": "120"}}, {"lost": 1}, "LostEvent"),
        moment("usage as text", "text as usage", {"usage": "120"}, {"lost": 1}, "LostEvent", untold="ApiReceived: invalid usage", blocks=UNREPORTED),
        moment("no duration", "null as duration", {"api_duration": None}, {"calls": 1, "output_sum": 120}, untold="ApiReceived: invalid api_duration", blocks=NO_DURATION)],
        8, _whole(4, 2, completed=8, lost=2, complete=False), _whole(5, completed=8, lost=3, complete=False), MISSING)


def _changes() -> Scenario:
    """The same worker while one piece of its evidence is missing or says something else, and back."""
    early = _call("early")

    def during(name: str, given: str, change: list[Any], back: list[Any], event: Event, **gains: Any) -> Moment:
        return Moment(name, given, (change, event, SETTLE, back), **gains)

    def variable(name: str, value: Optional[str], given: str, trial: str = NO_NATIVE, native: str = NO_IDENTITY) -> Moment:
        held = pins._env()[name]
        return during(f"{given}", f"{name} is {value!r} in Hermes's process when the request finishes", _environment(name, value), _environment(name, held),
                      _call(given, trial=trial, native=native))

    admitted = "UPDATE task_events SET payload = ? WHERE run_id = 1"
    return Scenario("evidence that changes", [
        Moment("before the turn started", "a request finished before its turn start arrived", (early,)),
        Moment("the turn started", "the turn start, then the same request again", (_turn(), early), ONE, ONE),
        Moment("no launch", "a request finished outside any launch", (_call("unlaunched", within=(), trial=NO_SDK),), NONE, ONE, UNPOLICED),
        Moment("another source", "a request finished in a launch labelled cli", (_call("cli", within=("launch:cli",), trial=CONFLICT),), NONE, ONE, UNPOLICED),
        variable("HERMES_KANBAN_TASK", None, "no Card", NO_SDK), variable("HERMES_KANBAN_TASK", "t_other", "another Card", OFFERED, OFFERED),
        variable("HERMES_KANBAN_TASK", f" {TASK} ", "a Card with spaces"),
        variable("HERMES_KANBAN_RUN_ID", None, "no run"), variable("HERMES_KANBAN_RUN_ID", "2", "another session's run", OFFERED, OFFERED),
        variable("HERMES_KANBAN_RUN_ID", "99", "an unknown run", OFFERED, OFFERED),
        variable("HERMES_KANBAN_BOARD", "other", "another board", OFFERED, OFFERED), variable("HERMES_SESSION_SOURCE", "cli", "another native source"),
        variable("HERMES_PROFILE", "default", "another native profile"),
        during("another admission", "the board now admits another session for the run", ["board", admitted, pins._admitted(1, CHILD)],
               ["board", admitted, pins._admitted(1, MAIN)], _call("readmitted")),
        Moment("another session", "a request of a session that the run did not admit", (_turn("turn-x", "sess-other"), _call("x", "turn-x", "sess-other"))),
        Moment("an unproven start", "a turn that started outside any launch, and a request finished in it inside one",
               (_turn("turn-u", within=(), trial=NO_SDK), _call("u", "turn-u")), NONE, ONE, UNPOLICED),
        Moment("all back", "a turn start and a request with all evidence in place again", (_turn("turn-b"), _call("b", "turn-b")), ONE, ONE)])


def _lineage() -> Scenario:
    first, second = _call("a"), _call("b", session=ROTATED)
    other = _call("c", "turn-r2", SECOND)
    conflict = {"1": {"duration_sum": -2.0, "output_sum": -120, "conflicts": 1}}
    return Scenario("compaction and replay", [
        Moment("before", "a turn start and a finished request", (_turn(), first), ONE, ONE),
        Moment("the same request again", "the same event once more", (first,)),
        Moment("compacted in the turn", "a compaction into a new session, and a request of the same turn finished there", (_compacted(MAIN, ROTATED), second), ONE, ONE),
        Moment("both requests again", "the request from before the compaction in its first session, and the one after it", (first, second)),
        Moment("the next turn", "a turn start and a request in the new session", (_turn(TURN2, ROTATED), _call("d", TURN2, ROTATED)), ONE, ONE),
        Moment("a session without a compaction", "a request of the same turn in a session that no compaction explains", (_call("e", session="sess-unexplained"),)),
        Moment("another run", "the worker of run 2: its turn start, a finished request, and the first request of run 1 again",
               (_environment("HERMES_KANBAN_RUN_ID", "2"), _turn("turn-r2", SECOND), other, first), {"2": ONE["1"]}, {"2": ONE["1"]}),
        Moment("back in run 1", "the request of run 2 again, under run 1", (_environment("HERMES_KANBAN_RUN_ID", "1"), other)),
        Moment("a compaction in place", "a compaction that keeps the session, and a request there", (_compacted("", ROTATED), _call("f", session=ROTATED)), ONE, ONE),
        Moment("an unexplained new session", "a compaction that does not say where it came from, and a request of the turn in its session",
               (_compacted("", "sess-new"), _call("g", session="sess-new")), {"1": {"unclassified": 1}}, {"1": {"unclassified": 1}}),
        Moment("one ID for two requests", "the first request's ID with 60 output tokens instead of 120",
               (replace(first, payload={**first.payload, "usage": {"output_tokens": 60}}),), conflict, conflict)],
        5, _whole(4, completed=5, unclassified=1, complete=False), _whole(4, completed=5, unclassified=1, complete=False))


def _unproved() -> Scenario:
    return Scenario("an unproven compaction", [
        Moment("before", "a turn start and a finished request", (_turn(), _call("a")), ONE, ONE),
        Moment("compacted outside the launch", "a compaction sent outside any launch, and a request of the same turn finished in the new session",
               (_compacted(MAIN, ROTATED, within=(), trial=NO_SDK), _call("b", session=ROTATED)), NONE, ONE, UNPROVED)], 2, _whole(1, 1), _whole(2), SILENT)


def _children() -> Scenario:
    child = {"within": (LAUNCH, f"child:{CHILD}"), "trial": DELEGATED}
    fork = {"within": (LAUNCH, "fork:background_review"), "trial": FORKED}
    return Scenario("children and forks", [
        Moment("the worker", "the worker's own turn start and finished request", (_turn(), _call("a")), ONE, ONE),
        Moment("a child", "a delegated child's turn start and finished request, in its own session", (_turn("turn-c", CHILD, **child), _call("c", "turn-c", CHILD, **child))),
        Moment("an unmarked child", "the same, where Hermes does not say that it is a child", (_turn("turn-c", CHILD), _call("c", "turn-c", CHILD))),
        Moment("a child in the worker's turn", "a child's request that names the worker's turn", (_call("borrowed", session=CHILD, **child),)),
        Moment("a fork", "a detached fork's request, in the worker's session", (_call("f", "turn-f", **fork),)),
        Moment("an unmarked fork", "the same, where Hermes does not say that it is a fork", (_call("f", "turn-f"),)),
        Moment("a process that a child started", "a request that names the worker's own turn, in the environment Hermes gives such a process",
               (_call("p", within=(LAUNCH, "child process"), trial=DELEGATED, native=NO_IDENTITY),)),
        Moment("the worker again", "another request of the worker's own", (_call("b"),), ONE, ONE)], 2, _whole(2), _whole(2))


def _controls() -> list[Scenario]:
    absent = {"trial": NOT_CALLED, "subscribed": False}
    return [
        Scenario("control: no subscription", [
            Moment("text", "the trial's tools without its hooks: a turn start and a finished request", (_turn(**absent), _call("a", **absent)), NONE, ONE),
            Moment("NaN", "the same with a NaN history, which only a subscriber makes Hermes refuse", (_turn("turn-n", history="NaN", refusal="", **absent),))],
            facade="unsubscribed"),
        Scenario("control: a failing observer", [
            Moment("text", "the trial with an observer that raises: a turn start and a finished request", (_turn(trial=FAILED), _call("a", trial=FAILED)), NONE, ONE)],
            facade="failing"),
        Scenario("control: alone", [Moment("text", "no other plugin subscribed: a turn start and a finished request", (_turn(), _call("a")), ONE, ONE)],
                 neighbours=False),
        Scenario(STORE_FAILS, [
            Moment("text", "a turn start and a finished request", (_turn(), _call("a")), ONE, ONE),
            Moment("a failed write", "a request finished while the observations cannot be written, and later can",
                   (["store", False], _call("b"), SETTLE, ["store", True]), {"1": {"lost": 1}}, {"1": {"lost": 1}})],
            2, _whole(1, completed=2, lost=1, complete=False), _whole(1, completed=2, lost=1, complete=False)),
        Scenario("control: another profile", [
            Moment("text", "the worker's variables in the home of another profile: a turn start and a finished request",
                   (_turn(trial=CONFLICT, native=NO_IDENTITY), _call("a", trial=CONFLICT, native=NO_IDENTITY)))], environment={"HERMES_HOME": "<home>"})]


def scenarios() -> list[Scenario]:
    """Made anew for each use, because sending an event may change it."""
    return [_histories(), _refusals(), *_providers(), _usage(), _changes(), _lineage(), _unproved(), _children(), *_controls()]


def hosted(scenario: Scenario) -> Scenario:
    """The same in the plugin host, by one fact: that process lacks what native needs to know the worker by, so nothing there
    proves one. What Hermes refuses to build, and what the trial refuses on Hermes's word alone, stays as it is."""
    first = (NO_SDK, DELEGATED, FORKED)
    moments = [replace(moment, trial=NONE, native=NONE, blocks=moment.blocks if any(event.refusal for event in moment.events) else "",
                       steps=tuple(replace(step, trial=step.trial if step.trial in first else NO_NATIVE, native=NO_IDENTITY) if isinstance(step, Event) else step
                                   for step in moment.steps)) for moment in scenario.moments]
    nothing = {**_whole(0, scenario.completed), "complete": None}
    return replace(scenario, moments=moments, trial=nothing, native=nothing, blocks="")


def lives(mode: str) -> list[Scenario]:
    """The scenarios of one mode. The plugin host never has a store that could fail, because nothing is attributed there."""
    return [hosted(scenario) for scenario in scenarios() if scenario.name != STORE_FAILS] if mode == "host" else scenarios()


# The worker's variables, and those of them that Hermes passes on to the plugin host.
EVERY = sorted(pins._env())
PASSED_ON = ["HERMES_KANBAN_BOARD", "HERMES_PROFILE", "HERMES_TENANT"]
WORKER = {"card": TASK, "source": "kanban", "session": True, "profile": "factonio", "role": "worker"}
BOUND = {"card": TASK, "run": 1, "board": pins.BOARD}
NOBODY = ("Hermes does not pass the Card, run and session source on to the plugin host, so there neither the trial nor the unmodified package "
          "can tell whose request it is, and every completed request goes uncounted without a sign of it")

# Per route: what is asked, the state of Hermes's answer, the levels it proves, and what that says about high effort.
LISTED, UNPROVEN = ("listed", ["low", "high"], "listed"), "unproved"
ROUTES = {
    "a declared model": ("synthetic", "declared", *LISTED),
    "a declared model without levels": ("synthetic", "without-levels", "empty", [], UNPROVEN),
    "a declared unknown level": ("synthetic", "with-an-unknown-level", "unrecognized", [], UNPROVEN),
    "a provider that fails": ("synthetic", "failing", "unavailable", [], UNPROVEN),
    "an undeclared model of that provider": ("synthetic", "undeclared", "global list", [], UNPROVEN),
    "the declared model elsewhere": ("invented", "declared", "global list", [], UNPROVEN),
    "a known route": ("anthropic", "claude-opus-4-6", "global list", [], UNPROVEN),
    "another known route": ("openai-codex", "gpt-5.5", "global list", [], UNPROVEN),
    "an invented route": ("invented", "invented", "global list", [], UNPROVEN)}
GENERIC = "Hermes answers for a known route with the general list that an invented one gets too, so the answer proves no level for either"


# --- fixtures ---------------------------------------------------------------------------------------------------------

DELIVERED = "lambda hook, outcome: _note('delivered', hook=hook, outcome=outcome)"
FACADES = {
    "observing": f"""
from factonio.entrypoints.agent_tools_sdk import trial
from factonio.metrics.worker_observation import OBSERVER
plugin = trial(OBSERVER, {DELIVERED})
""",
    "failing": f"""
from factonio.entrypoints.agent_tools_sdk import trial
class Failing:
    def offer(self, item):
        raise RuntimeError("synthetic")
plugin = trial(Failing(), {DELIVERED})
""",
    "unsubscribed": """
from factonio.entrypoints.agent_tools_sdk import reads as plugin
""",
    # What the trial compares, side by side, from the very arguments it decides with.
    "identity": f"""
from factonio.entrypoints import agent_tools_sdk_observers as observers
from factonio.entrypoints.agent_tools_sdk import trial
from factonio.metrics.worker_observation import OBSERVER
decide = observers._refusal
def shown(ctx, native, session_id):
    ours = ctx.session
    _note("identity", sdk=dict(card=ours.kanban_task_id, source=ours.source, session=ours.session_id == session_id, profile=ctx.services.profile,
                               role=ctx.services.process_role), native=native and dict(card=native.task_id, run=native.run_id, board=native.board))
    return decide(ctx, native, session_id)
observers._refusal = shown
plugin = trial(OBSERVER, {DELIVERED})
""",
    # A tool that is no part of the trial: it asks the services that Hermes binds to a call.
    "reasoning": f"""
from factonio.entrypoints.agent_tools_sdk import trial
from factonio.entrypoints.agent_tools_sdk_observers import reasoning_answer
from factonio.metrics.worker_observation import OBSERVER
from hermes_sdk import ToolCall, ToolParams
class Route(ToolParams):
    provider: str
    model: str
def reasoning(call: ToolCall, params: Route) -> dict:
    "Synthetic."
    found = reasoning_answer(call.services, params.provider, params.model)
    return dict(pid=os.getpid(), state=found.state, levels=list(found.levels), high=found.about("high"), none=found.about("none"), unset=found.about(None))
plugin = trial(OBSERVER, {DELIVERED})
plugin.tool(reasoning)
"""}


@contextlib.contextmanager
def worker_board() -> Iterator[Any]:
    """A disposable root home whose board holds one Card with two open runs, each admitted for a session of its own."""
    with tempfile.TemporaryDirectory(prefix="factonio-observers-") as tmp:
        home = Path(tmp).resolve() / ".hermes"
        (home / "profiles" / "factonio").mkdir(parents=True)
        from tests._env import init_ledger_store
        from unittest.mock import patch
        import os
        with patch.dict(os.environ, HERMES_HOME=str(home), HERMES_KANBAN_DB=str(home / "kanban.db")):
            init_ledger_store(absent=True)
            pins._seed(home / "kanban.db", CLOCK, runs=((1, MAIN, None), (2, SECOND, None)))
        yield SimpleNamespace(home=home, names={}, settings="")


# --- the suite --------------------------------------------------------------------------------------------------------


@dataclass
class Mode:
    fixture: check.Fixture
    mode: str
    facades: dict[str, Path]

    def case(self, name: str, given: str, expected: Any, observe: Callable[[], Any], blocks: str = "") -> check.Case:
        return check.case(self.mode, name, given, expected, observe, blocks)

    def pair(self, name: str, given: str, expected: dict[str, Any], observe: Callable[[str], Any], blocks: str = "") -> check.Case:
        """One case of both sides, each looked at even when the other shows nothing. A side that shows nothing has the reason in
        its place, under its result: no side ever shows mere text. As in `check.verdict`, a failure goes before missing evidence."""
        sides = {side: self.case(name, given, expected[side], lambda s=side: observe(s)) for side in (TRIAL, NATIVE)}
        observed = {side: {found.result: found.observed} if isinstance(found.observed, str) else found.observed for side, found in sides.items()}
        results = {found.result for found in sides.values()}
        result = next(result for result in (check.UNEXPECTED, check.NO_EVIDENCE, check.EXPECTED) if result in results)
        return check.Case(self.mode, name, given, expected, observed, result, blocks if result == check.EXPECTED else "")

    def run(self, directory: Path, steps: list[Any], others: dict[str, str], environment: Optional[dict[str, str]] = None) -> dict[str, Any]:
        """One worker's life in new homes: the probe's result, without the preparation's own steps. What is wrong with one of
        these is kept for those that need it: the witness's answer for `variables`, the first look at the store for `start`."""
        with worker_board() as board:
            home = Home(self.fixture, self.mode, board, {"probe_file": "host_events.py", "others": others})
            changes = {**pins._env(), "HERMES_HOME": "<home>/profiles/factonio", **(environment or {})}
            found = home.run(directory, [["witness", "observe"], SETTLE, *steps, ["holding", *supplied(steps)]], changes)
        if found["plugins"] != dict.fromkeys(("factonio", check.WITNESS, *others), check.ALONE["factonio"]):
            raise check.EvidenceError(f"Hermes loaded other plugins than it was given: {json.dumps(found['plugins'])}")
        first, empty, *done, held = found["steps"]
        if not isinstance(start := kept(lambda: settled(empty)), check.EvidenceError) and start:
            raise check.EvidenceError("the store was not empty at the start")
        variables = kept(lambda: check.texts(check.record(first, "the witness's first answer", variables=(list,))["variables"], "the worker's variables"))
        return {**found, "variables": variables, "start": start, "steps": done, "held": held}

    def lived(self, scenario: Scenario, side: str) -> dict[str, Any]:
        """What happened to each moment of a scenario on one side."""
        steps = [step.step if isinstance(step, Event) else step for moment in scenario.moments for step in (*moment.steps, SETTLE)]
        directory = self.fixture.package if side == NATIVE else self.facades[scenario.facade]
        found = self.run(directory, steps, NEIGHBOURS if scenario.neighbours else {}, scenario.environment)
        done, before, moments = iter(found["steps"]), found.get("start", {}), []
        watching, sound = found.get("variables"), not isinstance(before, check.EvidenceError)
        for moment in scenario.moments:
            made = [(step, next(done)) for step in moment.steps]
            after = kept(lambda: settled(next(done)))
            moments.append({"events": [kept(lambda r=result: (taken(watching), seen(r, side))[1]) for step, result in made if isinstance(step, Event)],
                            "gained": kept(lambda b=before, a=after: gained(taken(b), taken(a)))})
            before = after
        # Totals are the scenario's own only in a store that was seen empty.
        return {**found, "moments": moments, "runs": before if sound else found["start"]}

    def scenario(self, scenario: Scenario) -> Iterator[check.Case]:
        sides = {side: Once(lambda s=side: self.lived(scenario, s)) for side in (TRIAL, NATIVE)}
        for index, moment in enumerate(scenario.moments):
            expected = {side: {"events": [event.expected(side, scenario.neighbours) for event in moment.events], "gained": getattr(moment, side)}
                        for side in sides}
            yield self.pair(f"{scenario.name}: {moment.name}", moment.given, expected,
                            lambda side, i=index, e=expected: judged(e[side], sides[side]()["moments"][i]), moment.blocks)
        if scenario.completed:
            yield self.pair(f"{scenario.name}: reconciled", "the requests of run 1 that finished, against its settled counts",
                            {TRIAL: scenario.trial, NATIVE: scenario.native},
                            lambda side: reconciled(scenario.completed, taken(sides[side]()["runs"])), scenario.blocks)
        sent = supplied([event.step for moment in scenario.moments for event in moment.events])
        yield self.pair(f"{scenario.name}: no content", f"the files of Factonio and of this check that hold what its events carried: {', '.join(CONTENT[text] for text in sent)}",
                        {TRIAL: [], NATIVE: []}, lambda side: self.unheld(sent, sides[side]()["held"]))

    @staticmethod
    def unheld(sent: list[str], held: Any) -> list[str]:
        if not sent:
            raise check.EvidenceError("the events carried no text to look for")
        return check.texts(held, "the list of files with content")

    def identity(self, processes: dict[str, Any]) -> Iterator[check.Case]:
        """Which process this is, and what the trial and native know of the worker there."""
        trial = Once(lambda: self.run(self.facades["identity"], [_turn().step, _turn(TURN2, within=()).step], NEIGHBOURS))
        native = Once(lambda: self.run(self.fixture.package, [], NEIGHBOURS))
        yield self.case("process identity", "the trial, loaded and called by Hermes", check.RELATIONS[self.mode], lambda: trial()["process"]["relation"])
        processes[self.mode] = trial.made.get("process")
        yield self.pair("worker variables", "the worker's variables that are set in the process that runs the plugin",
                        dict.fromkeys((TRIAL, NATIVE), PASSED_ON if self.mode == "host" else EVERY),
                        lambda side: taken({TRIAL: trial, NATIVE: native}[side]()["variables"]), NOBODY if self.mode == "host" else "")

        def known(index: int) -> dict[str, Any]:
            step = check.record(trial()["steps"][index], "the record of an event", notes=(list,))
            notes = [note for note in map(_noted, step["notes"]) if note["event"] == "identity"]
            if len(notes) != 1:
                raise check.EvidenceError(f"the trial compared the worker {len(notes)} times instead of once")
            note = check.record(notes[0], "the note 'identity'", sdk=(dict,), native=(dict, type(None)))
            return {"sdk": note["sdk"], "native": note["native"]}

        bound = None if self.mode == "host" else BOUND
        yield self.case("identity in a launch", "what the SDK and native say of the worker at a turn start inside the launch",
                        {"sdk": WORKER, "native": bound}, lambda: known(0))
        yield self.case("identity outside a launch", "the same outside any launch", {"sdk": {**WORKER, "source": ""}, "native": bound}, lambda: known(1))

    def reasoning(self) -> Iterator[check.Case]:
        """Asks Hermes's own model service, bound to a tool call. The first question is asked twice: Hermes loads the provider for it."""
        asked = [["ask", "reasoning", {"provider": provider, "model": model}] for provider, model, *_ in ROUTES.values()]
        answers = Once(lambda: self.run(self.facades["reasoning"], [
            asked[0], ["stored"], ["witness", "start"], *asked, ["witness", "stop"], ["stored"]], {"model-providers/synthetic": "host_provider.py"}))

        def answer(index: int) -> dict[str, Any]:
            found = dict(check.record(answers()["steps"][3 + index], "the answer about a route"))
            if found.pop("pid", None) != (answers()["plugin_host_pid"] or answers()["pid"]):
                raise check.EvidenceError("the question was not asked in the plugin's process")
            return found

        for index, (name, (provider, model, state, levels, high)) in enumerate(ROUTES.items()):
            yield self.case(f"reasoning: {name}", f"the levels of {provider}/{model}",
                            {"state": state, "levels": levels, "high": high, "none": UNPROVEN, "unset": "unset"}, lambda i=index: answer(i),
                            GENERIC if "known route" in name else "")

        def work() -> dict[str, Any]:
            _, before, _, *_, stopped, after = answers()["steps"]
            attempted(stopped)
            return {"attempted": stopped["seen"], "approvals": stopped["approvals"], "changed": sorted(name for name in {*before, *after} if before.get(name) != after.get(name))}

        yield self.case("reasoning: no work", "what the questions attempted in the plugin's process and changed in the home",
                        {"attempted": [], "approvals": 0, "changed": []}, work)

    def cases(self, processes: dict[str, Any]) -> Iterator[check.Case]:
        yield from self.identity(processes)
        for scenario in lives(self.mode):
            yield from self.scenario(scenario)
        yield from self.reasoning()


def _plan() -> Counter[tuple[str, str]]:
    single = ["process identity", "worker variables", "identity in a launch", "identity outside a launch", *(f"reasoning: {name}" for name in (*ROUTES, "no work"))]
    return Counter([(check.PACKAGE, "trial import"), *((mode, name) for mode in check.MODES for name in (
        *single, *(f"{scenario.name}: {name}" for scenario in lives(mode) for name in (
            *(moment.name for moment in scenario.moments), *(["reconciled"] if scenario.completed else []), "no content"))))])


PLAN = _plan()


def observers(fixture: check.Fixture, processes: dict[str, Any]) -> Iterator[check.Case]:
    yield check.case(check.PACKAGE, "trial import", "the module that declares the trial, with this Hermes", check.ADAPTER, check._imported)
    # Also when that failed: the native side does not need it.
    facades = {name: fixture.facade(name, body) for name, body in FACADES.items()}
    for mode in check.MODES:
        yield from Mode(fixture, mode, facades).cases(processes)
