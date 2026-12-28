"""The ``reads`` suite of `check_sdk_host`: the trial's three tools through Hermes's own dispatch, beside the native ones.

Each mode gets two disposable boards: the native characterization's two sessions, and its Panels and Arenas. The trial and
then the unmodified package are installed in the same home, so both answer about the same Cards with the same ids. The
probe asks Hermes's registry what it offers and dispatches each call there; the witness beside the plugin says which domain
function the call reached and what it attempted; the probe compares every store and file before and after it.

Expected replies are the fixed ones of the native characterization, never what the other side answered.
"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from tests import check_sdk_host as check
from tests import host_probe, host_witness, test_status_native
from tests import test_sdk_native_reads as pins

STATUS, PANEL, ARENA = "factonio_status", "factonio_evaluate_panel", "factonio_evaluate_arena"
TOOLS = [ARENA, PANEL, STATUS]
DOMAIN = {STATUS: "workstream_status", PANEL: "evaluate_verification_panel", ARENA: "evaluate_arena"}
VALID: dict[str, dict[str, Any]] = {STATUS: {"all": True}, PANEL: {"panel_id": "<split>", "record": False}, ARENA: {"arena_id": "<open>"}}
SUMMARIES = "auxiliary:\n  factonio_summary:\n    provider: openrouter\n    model: cheap-1\n"
# What native does on each read of an Arena that needs attention: it tells its listeners and offers one summary, kept once.
NOTIFIED = ["Arena listener", "sql BEGIN IMMEDIATE", "sql insert summaries", "summary job"]
# Factonio checks the health of its board before it answers about one Workstream: it takes the write lock and rolls back.
LOCKED = ["sql BEGIN IMMEDIATE"]
KANBAN, PROFILE = "HERMES_KANBAN_TASK", "HERMES_PROFILE"
SIGNALS = {"Kanban run": (KANBAN, "t_synthetic"), "worker profile name": (PROFILE, "factonio")}
HOME_SIGNAL = "worker profile home"
UNMEASURED = (
    "a real worker launch, dispatcher admission, model turn or provider call",
    "a profile switch inside one Hermes process, as a gateway that serves several profiles does it",
    "how long Hermes keeps showing a tool after a late signal: only that it does at once, and not once the suite has dropped Hermes's "
    "kept results (`asked again`); an ordinary recheck need not end it",
    "a real Verify run: the known run is synthetic work in Factonio's own process-local store",
    "hooks, attribution, stored counts, vetoes and reasoning: the observers' own suite",
    "reload, upgrade, rollback, and every write or owner action")


# --- decisions (pure) -------------------------------------------------------------------------------------------------


def outcome(tool: str, reply: Any) -> str:
    """Which of the ways to answer this is. They must not be mistaken for each other: only the first two reached the domain."""
    if not isinstance(reply, dict):
        return "no reply"
    if "ok" in reply:
        return "answered" if reply["ok"] is True or reply.get("state") == "running" else "domain error"
    if reply.get("error_type") == "invalid_arguments":
        return "invalid arguments"
    error = str(reply.get("error"))
    if error == f"{tool} is not available in the factonio worker profile or a Kanban worker run.":
        return "withheld"
    if error == f"Unknown tool: {tool}":
        return "not registered"
    return "transport failure" if "Tool execution failed: PluginHost" in error else "failed call"


def effects(step: dict[str, Any]) -> list[str]:
    """Everything one call attempted or changed, each once, without the domain functions it reached. For the trial nothing is
    left out."""
    kept = [f"{step['approvals']} approvals"] if step["approvals"] else []
    return sorted({item for item in step["seen"] if not item.startswith("domain ")}) + [f"changed {name}" for name in step["changed"]] + kept


def work(step: dict[str, Any]) -> list[str]:
    """The same for a native control, without the locks, pragmas and temporary files around what it does."""
    told = ("Arena listener", "summary job", "changed ", "sql insert ", "sql update ", "sql delete ", "sql BEGIN ")
    return [item for item in effects(step) if item.startswith(told) and "sqlite_" not in item or item.endswith(" approvals")]


def reached(step: dict[str, Any]) -> list[str]:
    return [item.removeprefix("domain ") for item in step["seen"] if item.startswith("domain ")]


def witnessed(probe: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
    """A call that was watched in the process that runs the plugin; anything else says nothing about effects."""
    runs_plugin = probe["plugin_host_pid"] or probe["pid"]
    check.record(step, "a dispatched call", watched=(bool,), changed=(list,))
    if not step["watched"] or step.get("seen") is None or step.get("pid") != runs_plugin:
        raise check.EvidenceError(f"the call was not watched in the plugin's process: {json.dumps(step.get('reply'))[:200]}")
    return attempted(step)


def attempted(step: Any) -> dict[str, Any]:
    """The witness's answer to ``stop``, if it says what was attempted."""
    check.texts(check.record(step, "the witness's record of attempts", approvals=(int,), seen=(list,))["seen"], "the witness's record of attempts")
    return dict(step)


def tried(tool: str, trial: dict[str, Any], shown: Callable[[Any], Any] = lambda reply: reply) -> dict[str, Any]:
    """The trial's side of one call."""
    return {"outcome": outcome(tool, trial["reply"]), "reply": shown(trial["reply"]), "reached": reached(trial), "effects": effects(trial)}


def answered(native: dict[str, Any], same: bool, shown: Callable[[Any], Any]) -> dict[str, Any]:
    """Native's side of one read."""
    return {"reply": "the same" if same else shown(native["reply"]), "reached": reached(native), "effects": work(native)}


def compared(tool: str, trial: dict[str, Any], native: dict[str, Any], shown: Callable[[Any], Any]) -> dict[str, Any]:
    """Both sides of one read. Replies are the same only with the same types and the same order at every level."""
    return {**tried(tool, trial, shown), "native": answered(native, json.dumps(trial["reply"]) == json.dumps(native["reply"]), shown)}


def took(tool: str, native: dict[str, Any]) -> dict[str, Any]:
    """What native does with a call that the trial must not take."""
    reply = native["reply"]
    return {"outcome": outcome(tool, reply), "error": reply.get("error") if isinstance(reply, dict) else None, "effects": work(native)}


def sided(expected: dict[str, Any], trial: Callable[[], dict[str, Any]], native: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Both sides of one call, each looked at even when the other shows nothing."""
    own = {name: value for name, value in expected.items() if name != "native"}
    found = check.parts({"trial": own, "native": expected["native"]}, {"trial": trial, "native": native})
    return {**found["trial"], "native": found["native"]}


# --- what is asked, and the fixed answers -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Read:
    """A call that both sides take, with its whole fixed reply. For most status reads that is the ids of the Cards."""

    name: str
    tool: str
    args: dict[str, Any]
    reply: Any
    session: str = "sess_a"
    via: str = "registry"
    effects: list[str] = field(default_factory=list)
    native: list[str] = field(default_factory=list)  # the effects of the native call
    domain: Optional[list[str]] = None  # the domain functions reached, if not the tool's own

    @property
    def step(self) -> list[Any]:
        return ["call", self.tool, self.args, self.session, self.via]

    @property
    def given(self) -> str:
        return f"{self.tool} {json.dumps(self.args)} in session {self.session!r} by {self.via}"


@dataclass(frozen=True)
class Refusal:
    """A call that the trial refuses before its handler. ``problem`` is Hermes's reason."""

    name: str
    tool: str
    args: Any
    problem: str
    native: str  # its outcome natively
    error: Optional[str] = None
    effects: list[str] = field(default_factory=list)

    @property
    def expected(self) -> dict[str, Any]:
        said = f"{self.problem} The tool was NOT invoked."
        if "not a parameter" in self.problem:
            said = f"{said} Valid parameters: {PARAMETERS[self.tool]}."
        else:
            said = f"{self.tool}: invalid arguments. {said}"
        return {"outcome": "invalid arguments", "reply": {"error": said, "error_type": "invalid_arguments"}, "reached": [], "effects": [],
                "native": {"outcome": self.native, "error": self.error, "effects": self.effects}}


PARAMETERS = {STATUS: "workstream, repo, all, verify_run_id", PANEL: "panel_id, workstream, change_id, branch, record",
              ARENA: "arena_id, workstream, spawn_judge"}
ALONE = {"ok": False, "state": "fail", "error": "verify_run_id is read alone: call factonio_status with no other argument."}
UNKNOWN_RUN = {"ok": False, "state": "fail", "error": (
    "No Verify run with this verify_run_id is known here. IDs belong to one Hermes home and board and are lost when the host restarts or "
    "after 64 later runs finish. This says nothing about the checks: inspect the Decision Trail and the Cards before starting another Verify.")}
RUNNING = {"state": "running", "ok": False, "verify_run_id": "<run>", "hint": 'factonio_status(verify_run_id="<run>")'}
FINISHED = {"ok": True, "change_id": 7, "lanes": [1, None], "state": "pass", "verify_run_id": "<run>"}
RUN = ["read_verify_run"]


def _status_reads() -> list[Read]:
    both, whole = ["t_b", "t_a"], test_status_native.STATUS_A
    return [
        Read("own session", STATUS, {}, whole), Read("explicit false", STATUS, {"all": False}, whole),
        Read("own session again", STATUS, {}, whole), Read("unknown Repository", STATUS, {"repo": "unknown"}, whole),
        Read("another session", STATUS, {}, ["t_b"], "sess_b"), Read("another session, explicit false", STATUS, {"all": False}, ["t_b"], "sess_b"),
        Read("a session without Cards", STATUS, {}, [], "sess_c"), Read("no session", STATUS, {}, [], ""),
        Read("widened to all", STATUS, {"all": True}, both), Read("widened to all, no Cards of its own", STATUS, {"all": True}, both, "sess_c"),
        Read("another Workstream", STATUS, {"workstream": "ws-b"}, ["t_b"], effects=LOCKED, native=LOCKED),
        Read("another Workstream, explicit false", STATUS, {"workstream": "ws-b", "all": False}, ["t_b"], effects=LOCKED, native=LOCKED),
        Read("a missing Workstream", STATUS, {"workstream": "ws-c"}, [], effects=LOCKED, native=LOCKED), Read("a Repository", STATUS, {"repo": "acme-svc"}, ["t_a"]),
        Read("own session by a model call", STATUS, {}, whole, via="model call"),
        Read("unknown run", STATUS, {"verify_run_id": "vr_0"}, UNKNOWN_RUN, domain=RUN),
        Read("unknown run beside explicit false", STATUS, {"verify_run_id": "vr_0", "all": False}, ALONE, domain=[]),
        Read("unknown run beside a Workstream", STATUS, {"verify_run_id": "vr_0", "workstream": "ws-a"}, ALONE, domain=[])]


def _run_reads() -> tuple[Read, list[Read]]:
    """Of a run that the plugin's own process holds: while it runs, and after it ended."""
    known = {"verify_run_id": "<run>"}
    return (Read("running run", STATUS, known, RUNNING, "sess_b", domain=RUN), [
        Read("finished run", STATUS, known, FINISHED, "sess_b", domain=RUN),
        Read("finished run again", STATUS, known, FINISHED, domain=RUN),
        Read("finished run beside explicit false", STATUS, {**known, "all": False}, ALONE, domain=[])])


def _panel_reads() -> list[Read]:
    nothing = "Pass panel_id, or workstream, pr_number and/or branch, to select a verification panel."
    both = "Pass either pr_number or branch to select a verification panel, not both."

    def absent(target: str, panel_id: Any = None) -> dict[str, Any]:
        return {"ok": False, "error": f"No verification panel found for {target}.", "panel_id": panel_id}

    asked: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("split", {"panel_id": "<split>"}, pins.SPLIT), ("split again", {"panel_id": "<split>"}, pins.SPLIT),
        ("passed", {"panel_id": "<passed>"}, pins.PASSED), ("unfinished", {"panel_id": "<pending>"}, pins.PENDING),
        ("latest of a Workstream", {"workstream": "ws-p"}, {**pins.SPLIT, "other_panel_ids": ["<passed>"]}),
        ("by Change", {"change_id": 11}, pins.PASSED), ("by branch", {"branch": "feat"}, pins.PENDING),
        ("every selector", {"panel_id": "<split>", "workstream": "ws-p", "change_id": 12}, pins.SPLIT),
        ("no selector", {}, {"ok": False, "error": nothing}), ("missing Panel", {"panel_id": "vp_0000000000"}, absent("vp_0000000000", "vp_0000000000")),
        ("missing Change", {"change_id": 13}, absent("pr=13")),
        ("a Panel of another Workstream", {"panel_id": "<split>", "workstream": "ws-l"}, absent("<split>", "<split>")),
        ("a Change and a branch", {"change_id": 12, "branch": "feat"}, {"ok": False, "error": both})]
    return [*(Read(name, PANEL, {**args, "record": False}, reply) for name, args, reply in asked),
            Read("split by a model call", PANEL, {"panel_id": "<split>", "record": False}, pins.SPLIT, via="model call"),
            Read("Change as text by a model call", PANEL, {"change_id": "11", "record": False}, pins.PASSED, via="model call")]


def _arena_reads() -> list[Read]:
    broken = {"ok": False, "error": "Arena manifest unreadable: <runs>/ws-a/arena/ar_00000000ff/manifest.json", "arena_id": "ar_00000000ff"}
    nothing = {"ok": False, "error": "Pass arena_id and/or workstream to select an arena.", "arena_id": None}
    opened: list[tuple[str, dict[str, Any]]] = [
        ("open", {"arena_id": "<open>"}), ("open again", {"arena_id": "<open>"}), ("latest of a Workstream", {"workstream": "ws-a"}),
        ("open, explicit false", {"arena_id": "<open>", "spawn_judge": False})]
    return [
        *(Read(name, ARENA, args, pins.UNJUDGED, native=NOTIFIED) for name, args in opened),
        Read("judged", ARENA, {"arena_id": "<judged>"}, pins.JUDGING, native=NOTIFIED[:1]),
        Read("no selector", ARENA, {}, nothing),
        Read("missing Arena", ARENA, {"arena_id": "ar_0000000000"},
             {"ok": False, "error": "No arena found for ar_0000000000.", "arena_id": "ar_0000000000"}),
        Read("missing Workstream", ARENA, {"workstream": "ws-x"}, {"ok": False, "error": "No arena found for workstream=ws-x.", "arena_id": None}),
        Read("unreadable manifest", ARENA, {"arena_id": "ar_00000000ff"}, broken),
        Read("a path as id", ARENA, {"arena_id": "../x"}, {"ok": False, "error": "Invalid arena_id '../x' (expected ar_<hex>)."}),
        Read("open by a model call", ARENA, {"arena_id": "<open>"}, pins.UNJUDGED, via="model call", native=NOTIFIED)]


def _unreadable_reads() -> list[Read]:
    """Where `kanban.db` is no database. Native status answers as if the board were empty; that is how it ships."""
    gone = [{**candidate, "status": "missing", "artifact_ready": False} for candidate in pins.JUDGING["candidates"]]
    arena = {**pins.JUDGING, "status": "degraded", "ready_for_synthesis": False, "judge": None, "candidates": gone, "advisories": [
        "kanban.db unreadable: file is not a database", "Candidate c1-anthropic card <judged-c1-anthropic> is missing from kanban.db.",
        "Candidate c2-openai card <judged-c2-openai> is missing from kanban.db.", "Judge card <judge> is missing from kanban.db."]}
    absent = {"ok": False, "error": "No verification panel found for <split>.", "panel_id": "<split>"}
    return [Read("an unreadable board", STATUS, VALID[STATUS], []), Read("an unreadable board", PANEL, VALID[PANEL], absent),
            Read("an unreadable board", ARENA, {"arena_id": "<judged>"}, arena, native=NOTIFIED[:1])]


# What native does with some of these: it queues the one summary again, records a decision, or creates a judge Card.
QUEUED = ["sql BEGIN IMMEDIATE", "sql insert summaries", "summary job"]
RECORDED = ["sql BEGIN IMMEDIATE", "sql insert decisions", "sql insert metric_snapshots", "sql insert summaries", "summary job",
    "changed plugin-data/factonio/summaries.db:summaries", "changed plugin-data/factonio/trail.db:decisions",
    "changed plugin-data/factonio/trail.db:metric_snapshots"]
JUDGED = ["Arena listener", "sql BEGIN IMMEDIATE", "sql insert decisions", "sql insert kanban_notify_subs",
    "sql insert summaries", "sql insert task_events", "sql insert task_links", "sql insert tasks",
    "sql update kanban_notify_subs", "sql update task_events", "summary job", "changed kanban.db:kanban_notify_subs",
    "changed kanban.db:task_events", "changed kanban.db:task_links", "changed kanban.db:tasks",
    "changed plugin-data/factonio/runs/ws-a/arena/<open>/manifest.json", "changed plugin-data/factonio/summaries.db:summaries",
    "changed plugin-data/factonio/trail.db:decisions"]
STATUS_REFUSALS = [
    Refusal("a number as Workstream", STATUS, {"workstream": 7},
            "workstream: Input should be a valid string (Optional workstream filter.); got int 7.",
            "domain error", "workstream must be a string; got int"),
    Refusal("a blank Workstream", STATUS, {"workstream": "  "},
            "workstream: must not be blank (Optional workstream filter.); got str '  '.", "answered", effects=LOCKED),
    Refusal("null as Repository", STATUS, {"repo": None},
            "repo: Input should be a valid string (Optional Repository slug to inspect per-Repository model overrides.); got NoneType None.",
            "answered"),
    Refusal("text for all", STATUS, {"all": "false"},
            "all: Input should be a valid boolean (Include Cards from all sessions.); got str 'false'.", "answered"),
    Refusal("zero for all", STATUS, {"all": 0},
            "all: Input should be a valid boolean (Include Cards from all sessions.); got int 0.", "answered"),
    Refusal("null for all", STATUS, {"all": None},
            "all: Input should be a valid boolean (Include Cards from all sessions.); got NoneType None.", "answered"),
    Refusal("null as run beside explicit false", STATUS, {"verify_run_id": None, "all": False},
            "verify_run_id: Input should be a valid string (Exact ID from a running factonio_spawn_verify reply; pass it with no other argument.); got NoneType None.",
            "domain error", "verify_run_id is read alone: call factonio_status with no other argument."),
    Refusal("another session by argument", STATUS, {"session_id": "sess_b"},
            "session_id: not a parameter of factonio_status.", "answered"),
    Refusal("a retired name", STATUS, {"tenant": "ws-a"},
            "tenant: not a parameter of factonio_status.", "domain error", "tenant is no longer accepted: pass workstream."),
    Refusal("a list of arguments", STATUS, [],
            "arguments: Input should be a valid dictionary; got list [].", "domain error", "'list' object has no attribute 'get'"),
]
BOARD_REFUSALS = [
    Refusal("an omitted record", PANEL, {"panel_id": "<split>"},
            "record: Field required (Must be false: this read records nothing.).", "answered", effects=RECORDED),
    Refusal("a requested record", PANEL, {"panel_id": "<split>", "record": True},
            "record: must be false (Must be false: this read records nothing.); got bool True.", "answered", effects=QUEUED),
    Refusal("a requested record again", PANEL, {"panel_id": "<split>", "record": True},
            "record: must be false (Must be false: this read records nothing.); got bool True.", "answered", effects=QUEUED),
    Refusal("text for record", PANEL, {"panel_id": "<split>", "record": "false"},
            "record: must be false (Must be false: this read records nothing.); got str 'false'.", "answered", effects=QUEUED),
    Refusal("zero for record", PANEL, {"panel_id": "<split>", "record": 0},
            "record: must be false (Must be false: this read records nothing.); got int 0.", "answered"),
    Refusal("null for record", PANEL, {"panel_id": "<split>", "record": None},
            "record: must be false (Must be false: this read records nothing.); got NoneType None.", "answered"),
    Refusal("a Change as text", PANEL, {"change_id": "11", "record": False},
            "change_id: must be an integer (Change number (latest Verification Panel when panel_id is omitted).); got str '11'.", "answered"),
    Refusal("a Change as fraction", PANEL, {"change_id": 11.5, "record": False},
            "change_id: must be an integer (Change number (latest Verification Panel when panel_id is omitted).); got float 11.5.",
            "domain error", "change_id must be an integer"),
    Refusal("a Change as whole float", PANEL, {"change_id": 11.0, "record": False},
            "change_id: must be an integer (Change number (latest Verification Panel when panel_id is omitted).); got float 11.0.",
            "domain error", "change_id must be an integer"),
    Refusal("true as Change", PANEL, {"change_id": True, "record": False},
            "change_id: must be an integer (Change number (latest Verification Panel when panel_id is omitted).); got bool True.",
            "domain error", "change_id must be an integer, not a boolean"),
    Refusal("Change zero", PANEL, {"change_id": 0, "record": False},
            "change_id: Input should be greater than or equal to 1 (Change number (latest Verification Panel when panel_id is omitted).); got int 0.",
            "domain error", "change_id must be >= 1"),
    Refusal("a number as Panel", PANEL, {"panel_id": 7, "record": False},
            "panel_id: Input should be a valid string (Panel id (vp_...) from factonio_spawn_verify.); got int 7.",
            "domain error", "No verification panel found for 7."),
    Refusal("a retired name", PANEL, {"pr_number": 11, "record": False},
            "pr_number: not a parameter of factonio_evaluate_panel.", "domain error", "pr_number is no longer accepted: pass change_id."),
    Refusal("a judge for a Panel", PANEL, {"panel_id": "<split>", "record": False, "spawn_judge": False},
            "spawn_judge: not a parameter of factonio_evaluate_panel.", "answered"),
    Refusal("a list of arguments", PANEL, [],
            "arguments: Input should be a valid dictionary; got list [].", "domain error", "'list' object has no attribute 'get'"),
    Refusal("a requested judge", ARENA, {"arena_id": "<open>", "spawn_judge": True},
            "spawn_judge: must be false (Only false: this read creates no judge Card.); got bool True.", "answered", effects=JUDGED),
    Refusal("a requested judge again", ARENA, {"arena_id": "<open>", "spawn_judge": True},
            "spawn_judge: must be false (Only false: this read creates no judge Card.); got bool True.",
            "answered", effects=[*NOTIFIED[:1], *LOCKED]),
    Refusal("text for spawn_judge", ARENA, {"arena_id": "<open>", "spawn_judge": "false"},
            "spawn_judge: must be false (Only false: this read creates no judge Card.); got str 'false'.",
            "answered", effects=[*NOTIFIED[:1], *LOCKED]),
    Refusal("zero for spawn_judge", ARENA, {"arena_id": "<open>", "spawn_judge": 0},
            "spawn_judge: must be false (Only false: this read creates no judge Card.); got int 0.", "answered", effects=NOTIFIED[:1]),
    Refusal("null for spawn_judge", ARENA, {"arena_id": "<open>", "spawn_judge": None},
            "spawn_judge: must be false (Only false: this read creates no judge Card.); got NoneType None.", "answered", effects=NOTIFIED[:1]),
    Refusal("a judge model", ARENA, {"arena_id": "<open>", "judge_model": "google/gemini-2.5-pro"},
            "judge_model: not a parameter of factonio_evaluate_arena.", "answered", effects=NOTIFIED[:1]),
    Refusal("a judge vendor rule", ARENA, {"arena_id": "<open>", "strict_cross_vendor": True},
            "strict_cross_vendor: not a parameter of factonio_evaluate_arena.", "answered", effects=NOTIFIED[:1]),
    Refusal("a notification", ARENA, {"arena_id": "<open>", "notify": True},
            "notify: not a parameter of factonio_evaluate_arena.", "answered", effects=NOTIFIED[:1]),
    Refusal("a number as Arena", ARENA, {"arena_id": 7},
            "arena_id: Input should be a valid string (Arena id (ar_...) from factonio_spawn_arena.); got int 7.",
            "domain error", "Invalid arena_id 7 (expected ar_<hex>)."),
    Refusal("a list of arguments", ARENA, [],
            "arguments: Input should be a valid dictionary; got list [].", "domain error", "'list' object has no attribute 'get'"),
]

# --- fixtures ---------------------------------------------------------------------------------------------------------


class Sessions(test_status_native.TestNativeStatus):
    """Two sessions' Workstreams."""

    names: dict[str, str] = {}
    settings = ""


class Boards(pins._Case):
    """Split, passed and unfinished Panels; a judged Arena, an open one and one with a broken manifest."""

    TOOL = PANEL
    settings = SUMMARIES
    _panel, _arena = pins.TestPanel._panel, pins.TestArena._arena
    _dir, _listen = pins.TestArena._dir, pins.TestArena._listen

    def build(self) -> None:
        pins.TestPanel.build(self)  # type: ignore[arg-type]
        pins.TestArena.build(self)  # type: ignore[arg-type]
        broken = self._dir("open").with_name("ar_00000000ff") / "manifest.json"
        broken.parent.mkdir()
        broken.write_text("{", encoding="utf-8")


@contextlib.contextmanager
def built(kind: type[Any]) -> Iterator[Any]:
    """The board that this test case sets up, for as long as Hermes processes use it."""
    board = kind()
    pins.setUpModule()
    try:
        board.setUp()
        yield board
    finally:
        board.doCleanups()
        pins.tearDownModule()


@dataclass
class Home:
    """One board in one mode, with either plugin installed in turn."""

    fixture: check.Fixture
    mode: str
    board: Any
    options: dict[str, Any] = field(default_factory=dict)  # for `check.Fixture.probed`

    def bound(self, value: Any, back: bool = False) -> Any:
        """Put this board's ids and paths in for their fixed names, or the names in for them."""
        return host_probe.renamed(value, [*self.board.names.items(), ("home", str(self.board.home)), ("HOME", str(self.board.home.parent))], back)

    def run(self, directory: Path, steps: list[Any], changes: Optional[dict[str, str]] = None,
            restarted: bool = False) -> dict[str, Any]:
        """The probe's result with each step's, from a new Hermes process. ``changes`` are to its environment. A plugin
        host may only be ``restarted`` where a step stops it; the process relation is then the first one's."""
        home = self.board.home
        env = {**self.fixture.environment(), "HOME": str(home.parent), "HERMES_HOME": str(home), "HERMES_KANBAN_DB": str(home / "kanban.db"),
               "HERMES_KANBAN_WORKSPACES_ROOT": str(home / "kanban" / "workspaces"), **self.bound(changes or {})}
        Path(env["HERMES_HOME"]).mkdir(parents=True, exist_ok=True)
        probe, notes = self.fixture.probed(env, directory, self.mode, [["witness", "prepare"], *self.bound(steps)], self.board.settings, **self.options)
        check.accepted(probe)
        native = directory == self.fixture.package
        if type(probe.get("steps")) is not list or len(probe["steps"]) <= len(steps):
            raise check.EvidenceError("the probe did not take every step")
        prepared, *done = probe["steps"]
        check.record(prepared, "the witness's preparation", pid=(int,), package=(str,), origin=(str,))
        if prepared["pid"] != (probe["plugin_host_pid"] or probe["pid"]):
            raise check.EvidenceError("the witness was not prepared in the process that runs the plugins")
        if restarted:
            notes = [note for note in notes if note.get("pid") == prepared["pid"]]
        expected = host_witness.NATIVE if native else "factonio"
        root = Path(probe["plugin_root"]) if native else self.fixture.package / "src"
        if prepared["package"] != expected or not Path(prepared["origin"]).resolve().is_relative_to(root.resolve()):
            raise check.WrongSource("wrong source: the witness watched another Factonio")
        probe["process"] = None if native else check.relation(self.mode, probe, notes, self.fixture.roots(probe))
        probe["run"] = next((step["run"] for step in done if isinstance(step, dict) and isinstance(step.get("run"), str)), "")
        named = json.dumps(self.bound(done, back=True))
        return {**probe, "steps": json.loads(named.replace(probe["run"], "<run>") if probe["run"] else named)}


class Once:
    """A run that several cases read. Why it failed is the outcome of the first of them and no evidence for the others."""

    def __init__(self, make: Callable[[], dict[str, Any]]) -> None:
        self.make, self.made, self.missing = make, dict[str, Any](), ""

    def __call__(self) -> dict[str, Any]:
        if self.missing:
            raise check.EvidenceError(self.missing)
        if not self.made:
            try:
                self.made = self.make()
            except (check.Refused, check.EvidenceError) as exc:
                self.missing = str(exc)
                raise
        return self.made


# --- the suite --------------------------------------------------------------------------------------------------------


def _shown(reply: Any) -> Any:
    """Without whether this machine has the `claude` program."""
    if isinstance(reply, dict) and isinstance(reply.get("design"), dict):
        return {**reply, "design": {key: value for key, value in reply["design"].items() if key not in ("claude_available", "claude_bin")}}
    return reply


def _cards(reply: Any) -> Any:
    return [card["id"] for card in reply["cards"]] if isinstance(reply, dict) and "cards" in reply else reply


@dataclass
class Mode:
    fixture: check.Fixture
    mode: str
    trial: Path
    unchecked: Path  # the trial's declarations without their availability checks

    def case(self, name: str, given: str, expected: Any, observe: Callable[[], Any], blocks: str = "") -> check.Case:
        return check.case(self.mode, name, given, expected, observe, blocks)

    def read(self, read: Read, trial: Callable[[], tuple[Any, Any]], native: Callable[[], tuple[Any, Any]]) -> check.Case:
        listed = isinstance(read.reply, list)
        domain = [DOMAIN[read.tool]] if read.domain is None else read.domain
        expected = {"outcome": "answered" if listed else outcome(read.tool, read.reply), "reply": read.reply, "reached": domain,
                    "effects": read.effects, "native": {"reply": "the same", "reached": domain, "effects": read.native}}
        shown = _cards if listed else _shown

        def natively() -> dict[str, Any]:
            found = witnessed(*native())
            try:
                return dict(compared(read.tool, witnessed(*trial()), found, shown)["native"])
            except (check.Refused, check.EvidenceError):  # nothing to compare with but the fixed reply
                return answered(found, check.same(shown(found["reply"]), read.reply), shown)

        return self.case(f"{read.tool}: {read.name}", read.given, expected,
                         lambda: sided(expected, lambda: tried(read.tool, witnessed(*trial()), shown), natively))

    def refusal(self, refusal: Refusal, trial: Callable[[], tuple[Any, Any]], native: Callable[[], tuple[Any, Any]]) -> check.Case:
        return self.case(f"{refusal.tool}: refuses {refusal.name}", f"{refusal.tool} {json.dumps(refusal.args)}", refusal.expected,
                         lambda: sided(refusal.expected, lambda: tried(refusal.tool, witnessed(*trial())), lambda: took(refusal.tool, witnessed(*native()))))

    def both(self, name: str, given: str, expected: dict[str, Any], trial: Callable[[], Any], native: Callable[[], Any], blocks: str = "") -> check.Case:
        return self.case(name, given, expected, lambda: check.parts(expected, {"trial": trial, "native": native}), blocks)

    def sessions(self, home: Home, processes: dict[str, Any]) -> Iterator[check.Case]:
        plain, (running, finished) = _status_reads(), _run_reads()
        steps: list[Any] = [["offered", *TOOLS], *(read.step for read in plain),
                            *(["call", refusal.tool, refusal.args] for refusal in STATUS_REFUSALS),
                            ["witness", "start_run"], running.step, ["witness", "end_run"], *(read.step for read in finished),
                            ["witness", "start"], ["witness", "without_trace"], ["witness", "stop"]]
        trial = Once(lambda: home.run(self.trial, steps))
        other = Read("a run of another process", STATUS, {"verify_run_id": "<other>"}, UNKNOWN_RUN, domain=RUN)

        def started() -> str:
            """The id of the trial's run, which only the trial's process knows."""
            if not trial()["run"]:
                raise check.EvidenceError("the witness's record of the known run is malformed: run")
            return str(trial()["run"])

        def natively() -> dict[str, Any]:
            with contextlib.suppress(check.Refused, check.EvidenceError):  # then only the last step has nothing to ask about
                home.board.names = {"other": started()}
            return home.run(self.fixture.package, [*steps, other.step])

        native = Once(natively)

        def at(side: Once, index: int) -> Callable[[], tuple[Any, Any]]:
            return lambda: (side(), side()["steps"][index])

        yield self.case("discovery", "the plugins that Hermes did not bring itself", {**check.ALONE, check.WITNESS: check.ALONE["factonio"]},
                        lambda: trial()["plugins"])
        yield self.case("process identity", "the trial, loaded and called by Hermes", check.RELATIONS[self.mode],
                        lambda: trial()["process"]["relation"])
        processes[self.mode] = trial.made.get("process")
        yield self.both("availability checks", "the registered tools that have one, and the tools offered outside any worker",
                        {"trial": [sorted(TOOLS), sorted(TOOLS)], "native": [[], sorted(TOOLS)]},
                        lambda: [trial()["checked"], trial()["steps"][0]], lambda: [native()["checked"], native()["steps"][0]])
        for index, read in enumerate(plain, 1):
            yield self.read(read, at(trial, index), at(native, index))
        for index, refusal in enumerate(STATUS_REFUSALS, 1 + len(plain)):
            yield self.refusal(refusal, at(trial, index), at(native, index))
        start = 2 + len(plain) + len(STATUS_REFUSALS)
        for index, read in [(start, running), *enumerate(finished, start + 2)]:
            yield self.read(read, at(trial, index), at(native, index))
        yield self.case("a run of another process", "native factonio_status with the id of the trial's known run", UNKNOWN_RUN,
                        lambda: started() and witnessed(native(), native()["steps"][-1])["reply"])
        yield self.case("effects without a trace", "synthetic effects that leave the stores as they were, made beside the trial", WITHOUT_TRACE,
                        lambda: effects({**attempted(trial()["steps"][-1]), "changed": []}))

    def boards(self, home: Home) -> Iterator[check.Case]:
        reads = [*_panel_reads(), *_arena_reads()]
        asked = [["call", refusal.tool, refusal.args] for refusal in BOARD_REFUSALS]
        first = ["call", ARENA, {"arena_id": "<open>"}]
        trial = Once(lambda: home.run(self.trial, [*(read.step for read in reads), *asked]))

        def natively() -> dict[str, Any]:
            with contextlib.suppress(check.Refused, check.EvidenceError):
                trial()  # first: native changes the board
            return home.run(self.fixture.package, [first, *(read.step for read in reads)])

        def with_effects() -> dict[str, Any]:
            native()  # first: what this finds depends on what that left
            home.board.sql("UPDATE tasks SET status = 'ready' WHERE id = ?", home.board.names["open-c1-anthropic"])  # so a judge may start
            return home.run(self.fixture.package, asked)

        native, effective = Once(natively), Once(with_effects)
        for index, read in enumerate(reads):
            yield self.read(read, lambda i=index: (trial(), trial()["steps"][i]), lambda i=index: (native(), native()["steps"][i + 1]))
        yield self.case("native: first read of an Arena", "what the first native read of an Arena that needs attention leaves", FIRST_ARENA_READ,
                        lambda: work(witnessed(native(), native()["steps"][0])))
        for index, refusal in enumerate(BOARD_REFUSALS):
            yield self.refusal(refusal, lambda i=index: (trial(), trial()["steps"][len(reads) + i]), lambda i=index: (effective(), effective()["steps"][i]))

    def dispatched(self, steps: list[Any], probe: dict[str, Any], effects: Callable[[dict[str, Any]], list[str]] = effects) -> dict[str, Any]:
        """How each of the three valid calls came out, and all that they reached and did."""
        calls = [witnessed(probe, step) for step in steps]
        return {"outcomes": {tool: outcome(tool, step["reply"]) for tool, step in zip(VALID, calls, strict=True)},
                "reached": [name for step in calls for name in reached(step)], "effects": sorted({item for step in calls for item in effects(step)})}

    def workers(self, home: Home) -> Iterator[check.Case]:
        calls = [["call", tool, args] for tool, args in VALID.items()]
        starts = {name: {variable: value} for name, (variable, value) in SIGNALS.items()}
        starts[HOME_SIGNAL] = {"HERMES_HOME": "<home>/profiles/factonio"}
        for name, changes in starts.items():
            trial = Once(lambda c=changes: home.run(self.trial, [["offered", *TOOLS], *calls], c))
            native = Once(lambda c=changes: home.run(self.fixture.package, [["offered", *TOOLS], *calls], c))
            open_native = self.mode == "host" and name == "Kanban run"
            blocks = NATIVE_WORKER if open_native else ""
            yield self.both(f"{name} from the start: availability", f"the tools offered with {json.dumps(changes)} before discovery",
                            {"trial": [], "native": TOOLS if open_native else []}, lambda t=trial: t()["steps"][0], lambda n=native: n()["steps"][0], blocks)
            yield self.both(f"{name} from the start: dispatch", f"three valid calls with {json.dumps(changes)} before discovery",
                            {"trial": WITHHELD, "native": NATIVE_ANSWERED if open_native else UNREGISTERED},
                            lambda t=trial: self.dispatched(t()["steps"][1:], t()), lambda n=native: self.dispatched(n()["steps"][1:], n(), work), blocks)
        unchecked = Once(lambda: home.run(self.unchecked, [["offered", *TOOLS], *calls], starts["Kanban run"]))
        yield self.case("control: no availability checks", "the same tools declared without availability checks, in a Kanban run from the start",
                        {"checked": [], "offered": TOOLS, "dispatch": WITHHELD},
                        lambda: {"checked": unchecked()["checked"], "offered": unchecked()["steps"][0],
                                 "dispatch": self.dispatched(unchecked()["steps"][1:], unchecked())})
        for name, (variable, value) in SIGNALS.items():
            yield from self.late(home, name, variable, value, calls)

    def late(self, home: Home, name: str, variable: str, value: str, calls: list[Any]) -> Iterator[check.Case]:
        offered = ["offered", *TOOLS]
        steps = [offered, *calls, ["environment", variable, value], offered, *calls, ["forget"], offered,
                 ["environment", variable, None], ["forget"], offered, *calls]
        trial, native = Once(lambda: home.run(self.trial, steps)), Once(lambda: home.run(self.fixture.package, steps))
        missed = self.mode == "host" and name != "Kanban run"
        given = f"{variable} set in Hermes's own process after discovery, then removed"

        def availability(side: Once) -> dict[str, Any]:
            found = side()["steps"]
            return {"before": found[0], "at once": found[5], "asked again": found[10], "removed": found[13]}

        def dispatch(side: Once, shown: Callable[[dict[str, Any]], list[str]]) -> dict[str, Any]:
            found = side()["steps"]
            return {when: self.dispatched(found[start:start + 3], side(), shown) for when, start in (("before", 1), ("during", 6), ("removed", 14))}

        always = dict.fromkeys(("before", "at once", "asked again", "removed"), TOOLS)
        yield self.both(f"{name} after discovery: availability", given, {"trial": {**always, "asked again": TOOLS if missed else []}, "native": always},
                        lambda: availability(trial), lambda: availability(native), UNSEEN if missed else KEPT)
        answers = dict.fromkeys(("before", "during", "removed"), ANSWERED)
        yield self.both(f"{name} after discovery: dispatch", given,
                        {"trial": {**answers, "during": ANSWERED if missed else WITHHELD}, "native": dict.fromkeys(answers, NATIVE_ANSWERED)},
                        lambda: dispatch(trial, effects), lambda: dispatch(native, work), UNSEEN if missed else "")

    def failures(self, home: Home) -> Iterator[check.Case]:
        """Last, because the board does not survive it."""
        calls = [["call", tool, args] for tool, args in VALID.items()]
        if self.mode == "host":
            stopped = Once(lambda: home.run(self.trial, [["stop_host"], *calls, ["await_host"], *calls, ["environment", KANBAN, "t_synthetic"],
                                                         *calls], restarted=True))

            def after(start: int) -> dict[str, Any]:
                """In the plugin host that Hermes started for the stopped one."""
                probe = stopped()
                new = probe["steps"][4].get("pid")
                if new in (None, probe["plugin_host_pid"]):
                    raise check.EvidenceError("Hermes did not bring the plugin host back within a minute")
                return self.dispatched(probe["steps"][start:start + 3], {**probe, "plugin_host_pid": new})

            yield self.case("a stopped plugin host", "three valid calls just after the plugin host was killed",
                            {"outcomes": dict.fromkeys(VALID, "transport failure"), "changed": []},
                            lambda: {"outcomes": {tool: outcome(tool, step["reply"]) for tool, step in zip(VALID, stopped()["steps"][1:4], strict=True)},
                                     "changed": sorted({name for step in stopped()["steps"][1:4] for name in step["changed"]})})
            yield self.case("a restarted plugin host", "the same calls once Hermes has started another", ANSWERED, lambda: after(5))
            yield self.case("Kanban run after a restart", f"the same calls with {KANBAN} set in Hermes's own process", WITHHELD, lambda: after(9))

        def damaged(directory: Path) -> dict[str, Any]:
            (home.board.home / "kanban.db").write_bytes(b"this is not a database\n" * 64)
            return home.run(directory, [read.step for read in reads])

        reads = [read for read in _unreadable_reads() for _ in range(2)]
        trial, native = Once(lambda: damaged(self.trial)), Once(lambda: damaged(self.fixture.package))
        for index, read in enumerate(reads):
            named = replace(read, name=f"{read.name}, again") if index % 2 else read
            yield self.read(named, lambda i=index: (trial(), trial()["steps"][i]), lambda i=index: (native(), native()["steps"][i]))

    def cases(self, processes: dict[str, Any]) -> Iterator[check.Case]:
        with built(Sessions) as board:
            yield from self.sessions(Home(self.fixture, self.mode, board), processes)
        with built(Boards) as board:
            home = Home(self.fixture, self.mode, board)
            yield from self.boards(home)
            yield from self.workers(home)
            yield from self.failures(home)


def _ways(way: str, reached_too: bool, *done: str) -> dict[str, Any]:
    return {"outcomes": dict.fromkeys(VALID, way), "reached": list(DOMAIN.values()) if reached_too else [], "effects": list(done)}


WITHHELD, UNREGISTERED, ANSWERED = _ways("withheld", False), _ways("not registered", False), _ways("answered", True)
NATIVE_ANSWERED = _ways("answered", True, "Arena listener")
WITHOUT_TRACE = ["Arena listener", "open <home>/scratch", "os.remove", "os.utime", "sql BEGIN IMMEDIATE", "sql update tasks", "summary job",
                 "thread synthetic"]
FIRST_ARENA_READ = [*NOTIFIED, "changed plugin-data/factonio/summaries.db.lock", "changed plugin-data/factonio/summaries.db:summaries"]
NATIVE_WORKER = (f"in the plugin host the unmodified package offers and answers its owner tools in a Kanban run outside the worker profile: "
                 f"Hermes does not pass {KANBAN} on to that process, and the package looks for it there")
UNSEEN = (f"in the plugin host the trial does not see {PROFILE} when it appears in Hermes's own process, so a late worker profile name "
          "withholds nothing")
KEPT = ("Hermes can go on offering the tools for up to 60 seconds after the last successful availability check, even when a new check refuses; "
        "only a direct call is refused at once")


def _plan() -> Counter[tuple[str, str]]:
    running, finished = _run_reads()
    unreadable = _unreadable_reads()
    reads = [*_status_reads(), running, *finished, *_panel_reads(), *_arena_reads(), *unreadable,
             *(replace(read, name=f"{read.name}, again") for read in unreadable)]
    both = ["discovery", "process identity", "availability checks", "a run of another process", "effects without a trace",
            "native: first read of an Arena", "control: no availability checks", *(f"{read.tool}: {read.name}" for read in reads),
            *(f"{refusal.tool}: refuses {refusal.name}" for refusal in (*STATUS_REFUSALS, *BOARD_REFUSALS)),
            *(f"{name} from the start: {what}" for name in (*SIGNALS, HOME_SIGNAL) for what in ("availability", "dispatch")),
            *(f"{name} after discovery: {what}" for name in SIGNALS for what in ("availability", "dispatch"))]
    hosted = ["a stopped plugin host", "a restarted plugin host", "Kanban run after a restart"]
    return Counter([(check.PACKAGE, "trial import"), *((mode, name) for mode in check.MODES for name in both), *(("host", name) for name in hosted)])


PLAN = _plan()


def reads(fixture: check.Fixture, processes: dict[str, Any]) -> Iterator[check.Case]:
    imported = check.case(check.PACKAGE, "trial import", "the module that declares the trial, with this Hermes", check.ADAPTER, check._imported)
    yield imported
    if imported.result != check.EXPECTED:
        return
    from tests import sdk_contract as contract  # needs the SDK

    trial = fixture.facade("trial", check.TRIAL)
    unchecked = fixture.facade("no availability checks", contract.VARIANT + contract.KEEP)
    for mode in check.MODES:
        yield from Mode(fixture, mode, trial, unchecked).cases(processes)
