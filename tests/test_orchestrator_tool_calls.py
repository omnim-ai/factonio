"""First calls and corrections of `factonio_start`, `factonio_log_decision`, `factonio_spawn_build` and
`factonio_change_gate`, over the schemas and callbacks `register_tools` really registers.

``python3 -m tests.test_orchestrator_tool_calls`` prints an offline replay and then runs this module's tests. A scripted
`Caller` gets synthetic facts in the user's words and sees only text the tools show: a short catalog line, the discovered
schema, and refusals. It never sees `Task.want`, which only the grader reads. The same file runs unchanged on a base
checkout.

Limits: the catalog line is a proxy (first sentence, clipped to `CATALOG_CHARS`), not the host's own rendering. Calls go
straight to the registered callback, so a refusal by Hermes before dispatch is not observed. The caller is
deterministic: it shows what the visible text supports, not how often a model succeeds. Text read is counted in
characters; tokens are not measured.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import sqlite3
import sys
import unittest
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests import test_target_consent as bound_suite
from tests._env import isolated_hermes_home, write_spec
from tests._repo_fixtures import Gh, _tools
from tests.test_pr_gate_and_git import _stack_prs
from tests.test_workstream_modes import _register

START, LOG, BUILD, GATE = "factonio_start", "factonio_log_decision", "factonio_spawn_build", "factonio_change_gate"
TOOLS = (START, LOG, BUILD, GATE)
REPO, WS = "acme/sample", "acme-sample-exports"
SHA = "c" * 40
CATALOG_CHARS = 70
PRIVATE = "zz-private-7f3a"  # in every submitted bad value: a correction must never repeat it
GOAL = "Exports over 10,000 rows time out; they must finish within a minute."
BRIEF = "Stream the export in pages. Accept when 10,000 rows finish within a minute."
WHY = "Two of three slow exports came from the same unpaged query."


# --- worlds: isolated stores and a scripted forge, and everything a call could have changed ---------------------------


@dataclass
class World:
    tools: dict[str, dict[str, Any]]
    home: Path
    repo: str
    forge: Callable[[], int]

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return dict(json.loads(self.tools[tool]["handler"](dict(args))))

    def effects(self) -> dict[str, Any]:
        """Cards, Trail rows, metric snapshots, forge calls, owner approvals and files (without SQLite sidecars)."""
        from factonio import trail
        from factonio.entrypoints import agent_tools

        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
            cards = conn.execute("SELECT count(*) FROM tasks").fetchone()[0]
        files = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*")
                       if not p.name.endswith(("-wal", "-shm", "-journal", ".lock")))
        return {"cards": cards, "trail": len(trail.query_decisions(limit=500)),
                "snapshots": len(trail.query_metric_snapshots()), "forge": self.forge(),
                "approvals": len(agent_tools._PENDING_ESCALATIONS) + len(agent_tools._AUTHORIZED_ESCALATIONS),
                "files": files}


@contextlib.contextmanager
def _board() -> Iterator[World]:
    """A registered Repository with a real checkout and one existing Workstream."""
    gh = Gh({})
    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), mock.patch("factonio.repos._run_gh", gh):
        _register(home, REPO)
        write_spec(WS)
        yield World(_tools(), home, REPO, lambda: len(gh.calls))


@contextlib.contextmanager
def _forge() -> Iterator[World]:
    """A registered Repository whose forge has the open stack 10 <- 11 <- 12."""
    gh = Gh(_stack_prs())
    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), mock.patch("factonio.repos._run_gh", gh):
        ask_suite._register(home, REPO, checkout=False)
        yield World(_tools(), home, REPO, lambda: len(gh.calls))


@contextlib.contextmanager
def _bound() -> Iterator[World]:
    """Workstream `bound_suite.WS` delivers through an integration branch; only the two inspections are scripted."""
    seen: list[Any] = []

    def inspect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(args)
        return {"ok": True, "ready_to_merge": True}

    with bound_suite._delivery() as fx, mock.patch("factonio.repos.inspect_bound", inspect), \
            mock.patch("factonio.repos.inspect_change_gate", inspect), \
            mock.patch("factonio.repos.inspect_stack_gate", inspect):
        yield World(_tools(), Path(os.environ["HERMES_HOME"]), fx.fork.slug, lambda: len(seen))


WORLDS = {"board": _board, "forge": _forge, "bound": _bound}


# --- the caller: blind to the wanted arguments ------------------------------------------------------------------------


_STOP = frozenset("a an and as at by for from in is it its of on one or the this to with".split())


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower().replace("_", " ")) if w not in _STOP]


def _alike(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))


def _overlap(label: str, text: str) -> int:
    seen = _words(text)
    return sum(any(_alike(word, other) for other in seen) for word in _words(label))


def catalog_line(description: str) -> str:
    """Proxy of an abbreviated deferred-tool listing: the first sentence, clipped on a word boundary."""
    first = re.split(r"(?<=[.!?])\s", " ".join(description.split()), maxsplit=1)[0]
    return first if len(first) <= CATALOG_CHARS else first[:CATALOG_CHARS].rsplit(" ", 1)[0] + "…"


@dataclass
class Caller:
    """Places each fact under the argument whose name or following explanation shares words with the user's label for it.
    An argument exists for the caller only once some text it read names it. A ``hasty`` caller calls from the catalog
    line; a careful one discovers the schema first. After a refusal both read it, then discover only if facts are still
    unplaced or nothing changed."""

    tools: dict[str, dict[str, Any]]
    hasty: bool
    facts: dict[str, Any] = field(default_factory=dict)
    known: dict[str, str] = field(default_factory=dict)  # argument name -> the explanation read for it
    discoveries: int = 0
    read: int = 0
    tool: str = ""
    surface: str = ""

    def choose(self, ask: str) -> None:
        lines = {name: catalog_line(t["schema"]["description"]) for name, t in self.tools.items()}
        self.tool = max(sorted(lines), key=lambda n: (_overlap(ask, f"{n} {lines[n]}"), -len(_words(n))))
        self.surface = lines[self.tool]
        self.learn(self.surface)
        if not self.hasty:
            self.discover()

    def learn(self, text: str) -> None:
        """Recognize the tool's argument names in ``text``; each explanation runs to the next name or sentence end."""
        self.read += len(text)
        names = self.tools[self.tool]["schema"]["parameters"]["properties"]
        found = [m for m in re.finditer(r"[A-Za-z_]+", text) if m.group() in names]
        for i, m in enumerate(found):
            rest = text[m.end():found[i + 1].start() if i + 1 < len(found) else len(text)]
            self.known[m.group()] = f"{self.known.get(m.group(), '')} {re.split(r'[.;]', rest)[0]}"

    def discover(self) -> None:
        self.discoveries += 1
        schema = self.tools[self.tool]["schema"]
        self.read += len(json.dumps(schema))
        for name, prop in schema["parameters"]["properties"].items():
            self.known[name] = f"{self.known.get(name, '')} {re.split(r'[.;]', prop.get('description', ''))[0]}"

    def place(self) -> dict[str, Any]:
        """The arguments the caller can name now; it leaves out a fact it cannot place."""
        ranked = sorted(((2 * _overlap(label, name) + _overlap(label, gloss), -len(_words(name)), name, label)
                         for label in self.facts for name, gloss in self.known.items()), reverse=True)
        args: dict[str, Any] = {}
        placed: set[str] = set()
        for score, _, name, label in ranked:
            if score and name not in args and label not in placed:
                args[name] = self.facts[label]
                placed.add(label)
        return args

    def correct(self, refusal: str, refused: dict[str, Any]) -> dict[str, Any]:
        self.learn(refusal)
        args = self.place()
        if not self.discoveries and (args == refused or len(args) < len(self.facts)):
            self.discover()
            args = self.place()
        return args


# --- tasks and grading ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Task:
    """``facts`` / ``later`` are (the user's label, value); ``later`` arrives only after a refusal. ``want`` is for the
    grader. ``adds`` is what one valid call must change."""

    id: str
    world: str
    ask: str
    tool: str
    facts: dict[str, Any]
    want: dict[str, Any]
    adds: dict[str, int]
    later: dict[str, Any] = field(default_factory=dict)


_ONE_CARD = {"cards": 1, "trail": 1}
_FIRST_BUILD = {"cards": 1, "trail": 2}  # a Workstream's first Card on a board also records that board
TASKS = (
    Task("start-complete", "board", "Start a Workstream", START, {"repository": REPO, "goal": GOAL},
         {"repo": REPO, "request": GOAL}, _ONE_CARD),
    Task("start-only-an-issue-title", "board", "Start a Workstream", START,
         {"repository": REPO, "short title": "Slow exports"},
         {"repo": REPO, "title": "Slow exports", "request": GOAL}, _ONE_CARD, {"goal": GOAL}),
    Task("log-complete", "board", "Log this decision", LOG, {"decision label": "page_exports", "reason": WHY},
         {"decision": "page_exports", "why": WHY}, {"trail": 1, "snapshots": 0}),
    Task("log-retro-without-reason", "board", "Log this decision", LOG,
         {"decision label": "page_exports", "phase": "retro", "evidence": {"slow": 3}},
         {"decision": "page_exports", "phase": "retro", "evidence": {"slow": 3}, "why": WHY},
         {"trail": 1, "snapshots": 1}, {"reason": WHY}),
    Task("build-complete", "board", "Spawn a Build Card", BUILD,
         {"repository": REPO, "workstream": WS, "card title": "Page exports", "instructions": BRIEF},
         {"repo": REPO, "workstream": WS, "title": "Page exports", "body": BRIEF}, _FIRST_BUILD),
    Task("build-only-a-unit", "board", "Spawn a Build Card", BUILD,
         {"repository": REPO, "workstream": WS, "unit": "page-exports"},
         {"repo": REPO, "workstream": WS, "unit": "page-exports", "title": "Page exports", "body": BRIEF}, _FIRST_BUILD,
         {"card title": "Page exports", "instructions": BRIEF}),
    Task("gate-single", "forge", "Check the change gate", GATE, {"repository": REPO, "change": 10},
         {"repo": REPO, "change_id": 10}, {"trail": 1}),
    Task("gate-stack", "forge", "Check the change gate", GATE, {"repository": REPO, "stack of changes": [10, 11, 12]},
         {"repo": REPO, "stack_change_ids": [10, 11, 12]}, {"trail": 1}),
    Task("gate-only-a-verified-head", "forge", "Check the change gate", GATE,
         {"repository": REPO, "verified head": "1" * 40},
         {"repo": REPO, "verified_head_sha": "1" * 40, "change_id": 10}, {"trail": 1}, {"change": 10}),
    Task("gate-bound-unit", "bound", "Check the change gate", GATE,
         {"repository": "<repo>", "workstream": bound_suite.WS, "change": 7},
         {"repo": "<repo>", "workstream": bound_suite.WS, "change_id": 7, "target": "integration"}, {"forge": 1},
         {"target": "integration"}),
)


def _changed(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    return {k: after[k] if k == "files" else after[k] - before[k] for k in before if before[k] != after[k]}


@dataclass
class Trial:
    task: Task
    caller: str
    surface: str = ""
    calls: list[tuple[dict[str, Any], str]] = field(default_factory=list)  # (arguments, error or "")
    problems: list[str] = field(default_factory=list)
    first_valid: bool = False
    corrected: bool = False
    discoveries: int = 0
    read: int = 0

    @property
    def solved(self) -> bool:
        return (self.first_valid or self.corrected) and not self.problems


def replay(task: Task, hasty: bool, world: World, limit: int = 5) -> Trial:
    trial = Trial(task, "hasty" if hasty else "careful")
    fill = lambda d: {k: world.repo if v == "<repo>" else v for k, v in d.items()}  # noqa: E731
    facts, later, want = fill(task.facts), fill(task.later), fill(task.want)
    caller = Caller(world.tools, hasty, facts)
    caller.choose(task.ask)
    trial.surface = caller.surface
    args = caller.place()
    while len(trial.calls) < limit:
        before = world.effects()
        out = world.call(caller.tool, args)
        change = _changed(before, world.effects())
        error = "" if out.get("ok") else str(out.get("error"))
        trial.calls.append((args, error))
        if not error:
            right = caller.tool == task.tool and args == want
            if not right:
                trial.problems.append(f"accepted incomplete or altered arguments {sorted(args)}")
            elif any(change.get(k, 0) != n for k, n in task.adds.items()):
                trial.problems.append(f"expected one normal effect, saw {sorted(change)}")
            trial.first_valid = right and len(trial.calls) == 1
            trial.corrected = right and len(trial.calls) > 1
            break
        world.call(caller.tool, args)
        if (change := _changed(before, world.effects())):
            trial.problems.append(f"refused calls changed {sorted(change)}")
        caller.facts = facts = {**facts, **later}
        following = caller.correct(error, args)
        if following == args:
            trial.problems.append("stuck: neither the refusal nor discovery led to another call")
            break
        args = following
    trial.discoveries, trial.read = caller.discoveries, caller.read
    return trial


@dataclass(frozen=True)
class Control:
    """One fixed call. ``names``: the arguments a refusal must name (none: the call is valid). ``says``: text telling
    absence or a bad value apart. Refusals are sent twice."""

    id: str
    world: str
    tool: str
    args: dict[str, Any]
    names: tuple[str, ...] = ()
    says: str = ""


_START, _LOG = {"repo": REPO, "request": GOAL}, {"decision": "note", "why": WHY}
_BUILD = {"repo": REPO, "workstream": WS, "title": "Page exports", "body": BRIEF}
_UNIT = {"repo": "<repo>", "workstream": bound_suite.WS, "target": "integration", "change_id": 7}


def _without(args: dict[str, Any], *names: str, **over: Any) -> dict[str, Any]:
    return {**{k: v for k, v in args.items() if k not in names}, **over}


CONTROLS = (
    Control("start valid, mode omitted", "board", START, _START),
    Control("start without request", "board", START, _without(_START, "request", title=PRIVATE), ("request",), "required"),
    Control("start with nothing", "board", START, {}, ("repo", "request"), "required"),
    Control("start request is a list", "board", START, {**_START, "request": [PRIVATE]}, ("request",), "must be"),
    Control("start request and mode invalid", "board", START, {**_START, "request": " ", "mode": None},
            ("request", "mode"), "must be"),
    Control("start mode null", "board", START, {**_START, "mode": None}, ("mode",), "must be"),
    Control("start retired kind", "board", START, {"kind": "bug"}, ("kind",), "no longer accepted"),
    Control("log valid", "board", LOG, _LOG),
    Control("log retro without why", "board", LOG, {"decision": "note", "phase": "retro", "evidence": {"n": PRIVATE}},
            ("why",), "required"),
    Control("log blank why", "board", LOG, {**_LOG, "why": " \n"}, ("why",), "must be"),
    Control("log both invalid", "board", LOG, {"decision": 7, "why": {"x": PRIVATE}}, ("decision", "why"), "must be"),
    Control("log reserved decision", "board", LOG, {"decision": "land_change"}, ("decision",), "reserved"),
    Control("log caller actor", "board", LOG, {"decision": "note", "actor": "human"}, ("actor",), "must not be"),
    Control("build valid", "board", BUILD, _BUILD),
    Control("build with only a unit", "board", BUILD, _without(_BUILD, "title", "body", unit="page-exports"),
            ("title", "body"), "required"),
    Control("build body required", "board", BUILD, _without(_BUILD, "body"), ("body",), "body required"),
    Control("build null title", "board", BUILD, {**_BUILD, "title": None}, ("title",), "must be"),
    Control("build merge_only null", "board", BUILD, _without(_BUILD, "title", merge_only=None), ("merge_only",),
            "not an option"),
    Control("gate single valid", "forge", GATE, {"repo": REPO, "change_id": 10}),
    Control("gate canonical text id valid", "forge", GATE, {"repo": REPO, "change_id": "10"}),
    Control("gate stack valid", "forge", GATE, {"repo": REPO, "stack_change_ids": [11, 10, 12]}),
    Control("gate only a verified SHA", "forge", GATE, {"repo": REPO, "verified_head_sha": SHA},
            ("change_id", "stack_change_ids"), "pass"),
    Control("gate empty stack", "forge", GATE, {"repo": REPO, "stack_change_ids": []}, ("stack_change_ids",), "must be"),
    Control("gate malformed stack", "forge", GATE, {"repo": REPO, "stack_change_ids": [10, PRIVATE]},
            ("stack_change_ids",), "must be"),
    Control("gate malformed id", "forge", GATE, {"repo": REPO, "change_id": PRIVATE}, ("change_id",), "must be"),
    Control("gate null fetch", "forge", GATE, {"repo": REPO, "change_id": 10, "fetch": None}, ("fetch",), "must be"),
    Control("gate fetch and selector", "forge", GATE, {"repo": REPO, "fetch": "yes"},
            ("change_id", "stack_change_ids", "fetch"), "must be"),
    Control("gate without repo", "forge", GATE, {"change_id": 10}, ("repo",), "required"),
    Control("bound unit valid", "bound", GATE, _UNIT),
    Control("bound release valid", "bound", GATE, {**_UNIT, "target": "upstream"}),
    Control("bound stack in place of a Change", "bound", GATE, _without(_UNIT, "change_id", stack_change_ids=[7, 8]),
            ("change_id",), "one Change"),
    Control("bound without target or Change", "bound", GATE, _without(_UNIT, "change_id", "target"),
            ("target", "change_id"), "one Change"),
)


def run_control(control: Control, world: World) -> tuple[str, list[str]]:
    """``(error or "", problems)``."""
    args = {k: world.repo if v == "<repo>" else v for k, v in control.args.items()}
    before = world.effects()
    out = world.call(control.tool, args)
    error = "" if out.get("ok") else str(out.get("error"))
    problems = []
    if not control.names:
        if error:
            problems.append("a valid call was refused")
        elif not _changed(before, world.effects()):
            problems.append("a valid call did nothing")
        if control.tool == GATE and out.get("merge_restriction", {}).get("authorized") is not False:
            problems.append("a gate read did not deny consent")
        return error, problems
    again = world.call(control.tool, args)
    if not error or again.get("error") != out.get("error"):
        problems.append("not refused the same way twice")
    problems += [f"does not name {n}" for n in control.names if not re.search(rf"\b{n}\b", error)]
    if control.says not in error:
        problems.append(f"does not say {control.says!r}")
    if PRIVATE in error:
        problems.append("repeats the submitted value")
    if (change := _changed(before, world.effects())):
        problems.append(f"changed {sorted(change)}")
    return error, problems


def trials() -> list[Trial]:
    out = []
    for task in TASKS:
        for hasty in (True, False):
            with WORLDS[task.world]() as world:
                out.append(replay(task, hasty, world))
    return out


def controls() -> list[tuple[Control, str, list[str]]]:
    out = []
    for control in CONTROLS:
        with WORLDS[control.world]() as world:
            out.append((control, *run_control(control, world)))
    return out


# --- report -----------------------------------------------------------------------------------------------------------


def _short(value: Any, size: int = 230) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= size else text[:size] + "…"


def _print_trial(trial: Trial) -> None:
    verdict = "first call valid" if trial.first_valid and trial.solved else "corrected" if trial.solved else "MISS"
    print(f"\n[{trial.task.id} / {trial.caller}] {verdict}; discoveries={trial.discoveries} calls={len(trial.calls)} "
          f"chars_read={trial.read}\n  catalog: {trial.surface}")
    for args, error in trial.calls:
        print(f"  call {_short(args)}\n    -> " + (f"handler refused: {_short(error)}" if error else "ok"))
    for problem in trial.problems:
        print(f"  problem: {problem}")


def report() -> bool:
    material = hashlib.sha256(Path(__file__).read_bytes().split(b"\n# --- report ---")[0]).hexdigest()[:16]
    host = next((d.version for d in importlib.metadata.distributions(name="hermes-agent")), "unknown")
    print(f"replay material sha256={material} (cases, caller and grader); hermes-agent metadata version={host}; catalog view: proxy, first "
          f"sentence to {CATALOG_CHARS} chars\nhost refusals before dispatch: not observed (direct dispatch to the "
          "registered callbacks); tokens: not measured (characters read are)")
    done = trials()
    for trial in done:
        _print_trial(trial)
    print("\ncontrols")
    checked = controls()
    for control, error, problems in checked:
        print(f"  {'FAIL' if problems else 'pass'} {control.id}: "
              + (f"handler refused: {_short(error)}" if error else "ok") + "".join(f"\n       problem: {p}" for p in problems))
    print("\nsummary")
    for caller in ("hasty", "careful"):
        mine = [t for t in done if t.caller == caller]
        whole = [t for t in mine if not t.task.later]
        rejected = [t for t in mine if t.calls[0][1]]
        print(f"  {caller}: first calls valid {sum(t.first_valid and t.solved for t in whole)}/{len(whole)} (complete facts); "
              f"corrected after a refusal {sum(t.corrected and t.solved for t in rejected)}/{len(rejected)}; "
              f"solved {sum(t.solved for t in mine)}/{len(mine)}; invocations {sum(len(t.calls) for t in mine)}; "
              f"discoveries {sum(t.discoveries for t in mine)}; chars read {sum(t.read for t in mine)}")
    passed = Counter(not problems for _, _, problems in checked)
    print(f"  controls: {passed[True]}/{len(checked)} pass", flush=True)
    return all(t.solved for t in done) and not passed[False]


# --- tests ------------------------------------------------------------------------------------------------------------


class TestReplay(unittest.TestCase):
    def test_every_task_is_solved_and_complete_facts_make_a_valid_first_call(self) -> None:
        for trial in trials():
            with self.subTest(trial.task.id, caller=trial.caller):
                self.assertTrue(trial.solved, (trial.calls, trial.problems))
                self.assertEqual(trial.first_valid, not trial.task.later, trial.calls)

    def test_controls(self) -> None:
        for control, error, problems in controls():
            with self.subTest(control.id):
                self.assertEqual(problems, [], error)

    def test_the_caller_depends_on_the_visible_text(self) -> None:
        """With names and explanations withheld the same caller fails, so a pass is not an answer key."""
        with _board() as world:
            blank = {name: {**tool, "schema": {**tool["schema"], "description": tool["schema"]["name"].replace("_", " ")}}
                     for name, tool in world.tools.items()}
            caller = Caller(blank, True, {"repository": REPO, "goal": GOAL})
            caller.choose("Start a Workstream")
            self.assertEqual((caller.tool, caller.place()), (START, {}))


class TestRequiredText(unittest.TestCase):
    BAD = (None, "", " \t\n", 7, True, 1.5, [PRIVATE], {"x": PRIVATE})
    VALID = {START: _START, LOG: _LOG, BUILD: _BUILD}

    def test_each_required_argument_is_refused_absent_or_invalid_without_effects(self) -> None:
        with _board() as world:
            before = world.effects()
            for tool, valid in self.VALID.items():
                required = world.tools[tool]["schema"]["parameters"]["required"]
                self.assertEqual(sorted(required), sorted(valid))
                for name in required:
                    for args, says in [(_without(valid, name), f"{name} required"),
                                       *(({**valid, name: bad}, f"{name} must be a nonblank string") for bad in self.BAD)]:
                        with self.subTest(tool, name=name, args=args):
                            for _ in range(2):
                                out = world.call(tool, args)
                                self.assertIs(out["ok"], False)
                                self.assertIn(says, out["error"])
                                self.assertNotIn(PRIVATE, out["error"])
                                for other in set(required) - {name}:
                                    self.assertNotRegex(out["error"], rf"\b{other} (required|must)")
                out = world.call(tool, {})
                for name in required:
                    self.assertIn(f"{name} required", out["error"])
            self.assertEqual(world.effects(), before)
            for tool, valid in self.VALID.items():
                self.assertTrue(world.call(tool, valid)["ok"])

    def test_the_supplied_reason_and_the_runtime_actor_reach_one_retrospective_row(self) -> None:
        from factonio import trail

        with _board() as world:
            note = {"decision": "page_exports", "phase": "retro", "evidence": {"slow": 3}}
            self.assertFalse(world.call(LOG, note)["ok"])
            self.assertEqual((trail.query_decisions(), trail.query_metric_snapshots()), ([], []))
            row = world.call(LOG, {**note, "why": WHY})["decision"]
            self.assertEqual((row["why"], row["actor"], row["evidence"]), (WHY, "orchestrator", {"slow": 3}))
            self.assertEqual((len(trail.query_decisions()), len(trail.query_metric_snapshots())), (1, 1))

    def test_a_reserved_row_is_refused_as_such_even_without_a_reason(self) -> None:
        from factonio import trail

        with _board() as world:
            system = trail.log_decision("spawn_verify", why="system")["id"]
            error = world.call(LOG, {"decision": "note", "supersedes_id": system})["error"]
            self.assertIn("reserved system decision", error)
            self.assertNotIn("why", error)
            self.assertEqual(len(trail.query_decisions()), 1)

    def test_a_reserved_label_is_refused_without_repeating_it_or_asking_for_a_reason(self) -> None:
        from factonio import trail

        with _board() as world:
            system = trail.log_decision("spawn_verify", why="system")["id"]
            before = world.effects()
            stops = [({"decision": label}, "decision", label.strip())
                     for label in ("land_change", " LaNd_ChAnGe ", "\tSpawn_Build\n")]
            stops.append(({"decision": "note", "supersedes_id": f" {system} "}, "supersedes_id", system))
            for args, name, value in stops:
                for reason in ({}, {"why": None}, {"why": " "}):
                    with self.subTest(args=args, reason=reason):
                        for _ in range(2):
                            out = world.call(LOG, {**args, **reason})
                            self.assertIs(out["ok"], False)
                            self.assertRegex(out["error"], rf"^{name} .*\breserved\b")
                            self.assertNotIn(value.lower(), out["error"].lower())
                            self.assertNotIn("why", out["error"])
            near = {"decision": " LaNd_ChAnGe_note "}
            self.assertRegex(world.call(LOG, near)["error"], "^why required")
            self.assertEqual(world.effects(), before)
            self.assertTrue(world.call(LOG, {**near, "why": WHY})["ok"])
            self.assertEqual(world.effects()["trail"], before["trail"] + 1)

    def test_a_mode_with_a_control_character_starts_nothing(self) -> None:
        from factonio import trail

        with _board() as world:
            for complete in (True, False):
                args = _START if complete else _without(_START, "request")
                plain = world.call(START, {**args, "mode": PRIVATE})["error"]
                self.assertNotIn(PRIVATE, plain)
                self.assertEqual([n for n in ("request required", "mode must be") if n in plain],
                                 ["mode must be"] if complete else ["request required", "mode must be"])
                for mode in ("\tquick", "quick\n", " \r\nBug ", "\x00quick", "qu\x1bick", "quick\x1f", "quick\x7f",
                             "\x85quick", "quick\u2028"):
                    with self.subTest(mode=mode, complete=complete):
                        before = world.effects()
                        for _ in range(2):
                            self.assertEqual(world.call(START, {**args, "mode": mode}), {"ok": False, "error": plain})
                        self.assertEqual(world.effects(), before)
            for n, (given, mode) in enumerate(((" QuIcK ", "quick"), ("bug", "bug"), (None, "feature"))):
                with self.subTest(valid=given):
                    before = world.effects()["cards"]
                    out = world.call(START, {"repo": REPO, "request": f"{n} {GOAL}", **({"mode": given} if given else {})})
                    self.assertTrue(out["ok"], out)
                    self.assertEqual(world.effects()["cards"], before + 1)
                    self.assertEqual(trail.query_decisions_by_name("start_workstream")[0]["evidence"]["mode"], mode)

    def test_text_is_passed_on_unchanged(self) -> None:
        with _board() as world:
            body = f"  {BRIEF}\n"
            card = world.call(BUILD, {**_BUILD, "body": body})["task_id"]
            with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
                stored = conn.execute("SELECT body FROM tasks WHERE id = ?", (card,)).fetchone()[0]
            self.assertIn(BRIEF, stored)

    def test_a_malformed_workstream_is_named_with_the_missing_text(self) -> None:
        with _board() as world:
            before = world.effects()
            for slug in ("bad slug", f"../{PRIVATE}", "a" * 129):
                for missing in ((), ("body",), ("title", "body")):
                    with self.subTest(slug=slug, missing=missing):
                        out = world.call(BUILD, _without(_BUILD, *missing, workstream=slug))
                        self.assertEqual(out, world.call(BUILD, _without(_BUILD, *missing, workstream=slug)))
                        self.assertIn("workstream must match", out["error"])
                        self.assertEqual([n for n in ("title", "body") if f"{n} required" in out["error"]], list(missing))
                        self.assertNotIn(PRIVATE, out["error"])
            self.assertEqual(world.effects(), before)
            self.assertTrue(world.call(BUILD, _BUILD)["ok"])
            self.assertEqual(world.effects()["cards"], before["cards"] + 1)


class TestGateSelectors(unittest.TestCase):
    def test_malformed_selectors_never_reach_the_forge(self) -> None:
        cases: list[dict[str, Any]] = [
            *({"change_id": bad} for bad in ("", " ", 0, -1, True, 1.5, [PRIVATE], {"x": PRIVATE}, PRIVATE, "010")),
            *({"stack_change_ids": bad} for bad in (None, [], "10", 10, {}, [0], [True], [None], [10, PRIVATE], [1.5], [float("inf")])),
            {"change_id": None}, {"change_id": None, "stack_change_ids": None}]
        with _forge() as world:
            before = world.effects()
            for case in cases:
                with self.subTest(case):
                    out = world.call(GATE, {"repo": REPO, **case})
                    self.assertIs(out["ok"], False)
                    self.assertRegex(out["error"], "|".join(case))
                    self.assertNotIn(PRIVATE, out["error"])
                    self.assertNotIn("pr_number", out["error"])
            self.assertEqual(world.effects(), before)

    def test_an_unregistered_repository_gets_the_same_safe_corrections(self) -> None:
        with _forge() as world:
            before = world.effects()
            for args, says in (({}, "pass change_id or stack_change_ids"), ({"change_id": PRIVATE}, "change_id must be"),
                               ({"stack_change_ids": [PRIVATE]}, "stack_change_ids must be"), ({"change_id": []}, "change_id must be"),
                               ({"change_id": [], "fetch": None}, "change_id must be"), ({"change_id": 7, "fetch": None}, "fetch must be")):
                with self.subTest(args):
                    error = world.call(GATE, {"repo": "acme/unknown", **args})["error"]
                    self.assertIn(says, error)
                    self.assertEqual("fetch must be a boolean" in error, "fetch" in args)
                    self.assertNotIn(PRIVATE, error)
            self.assertEqual(world.effects(), before)

    def test_selector_precedence_is_unchanged(self) -> None:
        with _forge() as world:
            both = world.call(GATE, {"repo": REPO, "change_id": 10, "stack_change_ids": [10, 11]})
            self.assertEqual(both["order"], [10, 11])
            self.assertEqual(world.call(GATE, {"repo": REPO, "change_id": "11", "stack_change_ids": []})["pr_number"], 11)

    def _refused(self, world: World, args: dict[str, Any], says: dict[str, bool]) -> None:
        """``args`` is refused the same way twice, saying exactly the ``says`` parts marked true, never a submitted value."""
        with self.subTest(args):
            out = world.call(GATE, args)
            self.assertEqual((out["ok"], out), (False, world.call(GATE, args)))
            self.assertEqual({part: part in out["error"] for part in says}, says, out["error"])
            self.assertNotIn(PRIVATE, out["error"])
            self.assertNotIn("merge_restriction", out)

    def test_a_bound_workstream_is_told_to_remove_a_stack_with_everything_else(self) -> None:
        """Every mix of target, id and stack: one refusal names exactly what is wrong, and the call it asks for works."""
        targets = ({"target": "integration"}, {"target": "upstream"}, {}, {"target": None}, {"target": PRIVATE})
        ids = ({"change_id": 7}, {"change_id": "7"}, {}, *({"change_id": bad} for bad in (None, "", PRIVATE, [PRIVATE])))
        stacks: tuple[dict[str, Any], ...] = ({}, {"stack_change_ids": [7, 8]}, {"stack_change_ids": [PRIVATE]})
        with _bound() as world:
            before = world.effects()
            for target, change, stack in ((t, i, s) for t in targets for i in ids for s in stacks):
                args = {"repo": world.repo, "workstream": bound_suite.WS, **target, **change, **stack}
                says = {"target is integration": not target, "target must be one of": target.get("target", "upstream") not in
                        ("integration", "upstream"), "pass change_id": not change, "change_id must be":
                        bool(change) and change["change_id"] not in (7, "7"), "omit stack_change_ids": bool(stack)}
                if any(says.values()):
                    self._refused(world, args, {**says, "or stack_change_ids": False, "pass stack_change_ids": False})
            self.assertEqual(world.effects(), before)
            for target, change in ((t, i) for t in targets[:2] for i in ids[:2]):
                out = world.call(GATE, {"repo": world.repo, "workstream": bound_suite.WS, **target, **change})
                self.assertEqual((out["ok"], out["merge_restriction"]["authorized"]), (True, False))
            self.assertEqual(world.effects(), {**before, "forge": before["forge"] + 4})

    def test_an_unusable_target_or_workstream_does_not_hide_the_route(self) -> None:
        bad = {"target": PRIVATE}
        with _bound() as world:
            before, free = world.effects(), {"repo": world.repo, "workstream": bound_suite.FREE}
            self._refused(world, {**free, **bad}, {"target must be one of": True, "omit target": True,
                                                   "pass change_id or stack_change_ids": True, "not a stack": False})
            self._refused(world, {**free, **bad, "stack_change_ids": [7, 8]}, {"omit target": True, "stack_change_ids": False})
            self._refused(world, {**free, **bad, "change_id": 7, "stack_change_ids": [7, 8]},
                          {"target must be one of": True, bound_suite.WS: True, "omit stack_change_ids": True})
            for given, says in (({}, "workstream required"), ({"workstream": 7}, "workstream must be")):
                self._refused(world, {"repo": world.repo, "target": "integration", "stack_change_ids": [7, 8], **given},
                              {says: True, "pass change_id": True, "omit stack_change_ids": True})
            self.assertEqual(world.effects(), before)
            for selector in ({"change_id": 9}, {"stack_change_ids": [7, 8]}):
                self.assertIs(world.call(GATE, {**free, **selector})["merge_restriction"]["authorized"], False)

    def test_a_missing_repo_does_not_hide_what_is_wrong_on_every_forge(self) -> None:
        wrong: list[dict[str, Any]] = [{"change_id": bad} for bad in ("", " ", None, 0, True, 1.5, [], [PRIVATE], {"x": PRIVATE})]
        depends: list[dict[str, Any]] = [{"change_id": ok} for ok in (10, "10", "feat/x")]
        with _forge() as world:
            before = world.effects()
            for repo, says in (({}, "repo required"), ({"repo": " "}, "repo must be"), ({"repo": None}, "repo must be")):
                for selector in (*wrong, *depends):
                    self._refused(world, {**repo, **selector}, {says: True, "change_id must be": selector in wrong})
                self._refused(world, {**repo, "change_id": [], "stack_change_ids": [10, 11]}, {says: True, "change_id": False})
                self._refused(world, {**repo, "stack_change_ids": [PRIVATE]}, {says: True, "stack_change_ids must be": True})
                self._refused(world, {**repo, "target": PRIVATE, "change_id": [], "fetch": None},
                              {says: True, "target must be": True, "change_id must be": True, "fetch must be": True})
                self._refused(world, {**repo, "target": "integration", "change_id": "feat/x", "stack_change_ids": [10, 11]},
                              {says: True, "workstream required": True, "omit stack_change_ids": True, "change_id must be": False})
            unknown = {"repo": "acme/unknown", "target": "upstream"}
            for selector in (*wrong, *depends):
                self._refused(world, {**unknown, **selector}, {"repo is not registered": True, "change_id must be": selector in wrong})
            self._refused(world, {**unknown, "target": "integration", "stack_change_ids": [10, 11]},
                          {"repo is not registered": True, "workstream required": True, "pass change_id": True,
                           "omit stack_change_ids": True})
            self.assertEqual(world.effects(), before)
            for selector in depends[:2]:
                out = world.call(GATE, {"repo": REPO, **selector})
                self.assertEqual((out["pr_number"], out["merge_restriction"]["authorized"]), (10, False))

    def test_a_local_branch_is_still_inspected(self) -> None:
        from factonio.repos import add_repo
        from tests._repo_fixtures import _git, _git_env
        from tests.test_local_and_ghes_repos import _local_git

        with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), _git_env():
            repo = _local_git(home, branch="main")
            _git(repo, "branch", "feat/x")
            add_repo("local/app", local_path=str(repo))
            out = json.loads(_tools()[GATE]["handler"]({"repo": "local-app", "change_id": "feat/x"}))
            self.assertEqual((out.get("error"), out["merge_restriction"]["authorized"]), (None, False))


class TestVisibleHelp(unittest.TestCase):
    def test_the_catalog_line_names_every_required_argument_and_the_gate_choice(self) -> None:
        with isolated_hermes_home(), ask_suite._no_worker_env():
            tools = _tools()
        for name in TOOLS:
            schema = tools[name]["schema"]
            params = schema["parameters"]
            line = catalog_line(schema["description"])
            needed = [*params["required"], *(("change_id", "stack_change_ids") if name == GATE else ())]
            with self.subTest(name, line=line):
                self.assertFalse(line.endswith("…"), "clipped")
                for argument in needed:
                    self.assertRegex(line, rf"\b{argument}\b")
                    self.assertTrue(params["properties"][argument]["description"])

    def test_corrections_quote_the_registered_explanation(self) -> None:
        with _board() as world:
            for name in (START, LOG, BUILD):
                params = world.tools[name]["schema"]["parameters"]
                error = world.call(name, {})["error"]
                for argument in params["required"]:
                    self.assertIn(params["properties"][argument]["description"].rstrip("."), error)

    def test_a_worker_sees_the_same_two_tools_and_corrections(self) -> None:
        with isolated_hermes_home(stores=True), ask_suite._no_worker_env():
            owner = _tools()
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                worker = _tools()
                self.assertEqual(set(worker) & set(TOOLS), {LOG, GATE})
                for name in (LOG, GATE):
                    self.assertEqual(worker[name]["schema"], owner[name]["schema"])
                    self.assertEqual(worker[name]["handler"]({}), owner[name]["handler"]({}))
                row: Optional[dict[str, Any]] = json.loads(worker[LOG]["handler"](_LOG)).get("decision")
            self.assertEqual((row or {}).get("actor"), "worker")


if __name__ == "__main__":
    replayed = report()
    tests = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    raise SystemExit(0 if replayed and tests.wasSuccessful() else 1)
