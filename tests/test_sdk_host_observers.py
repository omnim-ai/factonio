"""The ``observers`` suite of ``tests/check_sdk_host.py`` never takes one stage of a delivery for another (#770).

Its real host runs are opt-in and need a Hermes with the SDK. What decides about them is tested here on any host, and the
native half of every scenario is lived through here with the registered callbacks.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import Counter
from dataclasses import replace
from itertools import islice
from pathlib import Path
from typing import Any
from unittest import mock

from tests import check_sdk_host as check
from tests import host_events, host_observers, host_witness
from tests import test_insights_observation as pins
from tests.host_observers import NATIVE, TRIAL

ROOT = Path(__file__).resolve().parents[1]
HELD = {"calls": 1, "duration_sum": 2.0, "output_sum": 120, "ambiguous_output": 0, "lost": 0, "unclassified": 0, "conflicts": 0, "complete": True}


def _called(plugin: str) -> dict[str, Any]:
    return {"event": "called", "plugin": plugin}


def _step(*notes: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {"subscribed": ["before", "factonio", "later"], "notes": list(notes), "rejected": [], "directives": [], **changes}


class TestDecisions(unittest.TestCase):
    def test_only_a_block_with_a_message_is_a_veto(self) -> None:
        directives = [{"action": "block", "message": " no "}, {"action": "block", "message": " "}, {"action": "block"}, {"context": "x"},
                      {"action": "block", "message": 1}, "text", None]
        self.assertEqual(host_observers.vetoes(directives), ["no"])

    def test_each_stage_of_a_delivery_has_its_own_evidence(self) -> None:
        offered = {"event": "offered", "kind": "CallFact"}

        def outcome(side: str, *notes: dict[str, Any], **changes: Any) -> tuple[Any, ...]:
            found = host_observers.seen(_step(_called("before"), *notes, _called("later"), **changes), side)
            return found["called"], found["refused by Hermes"], found["outcome"], found["offered"]

        def said(text: str) -> dict[str, Any]:
            return {"event": "delivered", "outcome": text}

        both, all_three = ["before", "later"], ["before", "factonio", "later"]
        for side, notes, changes, expected in (
                (TRIAL, [], {}, (both, [], "not called", [])), (TRIAL, [], {"rejected": ["why"]}, (both, ["why"], "not called", [])),
                (TRIAL, [said("fork")], {}, (all_three, [], "fork", [])),
                (TRIAL, [{"event": "asked", "identity": True}, offered, said("offered")], {}, (all_three, [], "offered", ["CallFact"])),
                (NATIVE, [], {}, (both, [], "not called", [])), (NATIVE, [{"event": "asked", "identity": False}], {}, (all_three, [], "no worker identity", [])),
                (NATIVE, [{"event": "asked", "identity": True}], {}, (all_three, [], "no usable identity in the event", [])),
                (NATIVE, [{"event": "asked", "identity": True}, offered], {}, (all_three, [], "offered", ["CallFact"]))):
            with self.subTest(side=side, notes=notes, changes=changes):
                self.assertEqual(outcome(side, *notes, **changes), expected)
        for notes in ([said("offered")], [offered], [said("fork"), offered], [said("fork"), said("fork")]):  # contradictions
            with self.subTest(notes=notes), self.assertRaises(check.EvidenceError):
                outcome(TRIAL, *notes)

    def test_only_a_settled_and_whole_store_counts(self) -> None:
        sound = {"written": True, "state": "ok", "read": True, "runs": {"1": HELD}}
        self.assertEqual(host_observers.settled(sound), {"1": HELD})
        self.assertEqual(host_observers.settled({**sound, "state": "missing", "runs": {}}), {})
        for changes in ({"written": False}, {"state": "unavailable"}, {"read": False}, {"written": None}):
            with self.subTest(changes=changes), self.assertRaisesRegex(check.EvidenceError, "not settled"):
                host_observers.settled({**sound, **changes})

    def test_gains_are_per_run_and_a_run_cannot_vanish(self) -> None:
        self.assertEqual(host_observers.gained({}, {"1": HELD}), host_observers.ONE)
        self.assertEqual(host_observers.gained({"1": HELD}, {"1": HELD, "2": {**HELD, "calls": 2}}), {"2": {"calls": 2, "duration_sum": 2.0, "output_sum": 120}})
        self.assertEqual(host_observers.gained({"1": HELD}, {"1": {**HELD, "lost": 1, "complete": False}}), {"1": {"lost": 1}})
        with self.assertRaisesRegex(check.EvidenceError, "gone"):
            host_observers.gained({"1": HELD}, {})

    def test_a_missing_request_shows_although_the_store_says_complete(self) -> None:
        self.assertEqual(host_observers.reconciled(2, {"1": HELD}),
                         {"completed": 2, "calls": 1, "lost": 0, "unclassified": 0, "unreported": 1, "complete": True})
        self.assertEqual(host_observers.reconciled(2, {"1": {**HELD, "lost": 1, "complete": False}})["unreported"], 0)
        self.assertEqual(host_observers.reconciled(1, {"2": HELD}), {"completed": 1, "calls": 0, "lost": 0, "unclassified": 0, "unreported": 1, "complete": None})


def _plugin(home: Path, name: str) -> Any:
    """``host_beside.py`` as Hermes would load it from a directory of this name."""
    (home / name).mkdir()
    shutil.copy(ROOT / "tests" / "host_beside.py", home / name / "__init__.py")
    spec = importlib.util.spec_from_file_location(f"beside_{name}", home / name / "__init__.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestNativeHalf(unittest.TestCase):
    """The fixed native outcomes, from the registered native callbacks between the two neighbours, and what reads them."""

    def live(self, scenario: host_observers.Scenario) -> dict[str, Any]:
        import factonio
        from factonio.metrics import worker_observation
        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

        with contextlib.ExitStack() as stack:
            board = stack.enter_context(host_observers.worker_board())
            environment = {**pins._env(), "HERMES_HOME": str(board.home / "profiles" / "factonio"), **scenario.environment}
            environment["HERMES_HOME"] = environment["HERMES_HOME"].replace("<home>", str(board.home))
            stack.enter_context(mock.patch.dict(os.environ, {**environment, "HERMES_KANBAN_DB": str(board.home / "kanban.db")}))
            stack.enter_context(mock.patch.object(worker_observation, "OBSERVER", worker_observation.Observer()))
            stack.enter_context(mock.patch.object(worker_observation, "worker_binding", worker_observation.worker_binding))
            stack.enter_context(mock.patch.object(host_events, "_within", lambda name: (
                host_events._scrubbed() if name == "child process" else contextlib.nullcontext())))
            manager, plugins = PluginManager(), Path(stack.enter_context(tempfile.TemporaryDirectory()))
            for name in ("before", "factonio", "later"):
                context = PluginContext(PluginManifest(name=name), manager)
                if name == "factonio":
                    factonio._register_worker_observation(context)
                elif scenario.neighbours:
                    _plugin(plugins, name).register(context)
            events = host_events.Events.__new__(host_events.Events)
            events.home, events.manager, events.refusals = board.home, manager, host_events.Refusals()
            stack.enter_context(mock.patch("hermes_cli.lifecycle.invoke_hook", manager.invoke_hook))
            host_witness._observe()

            def run(_: Path, steps: list[Any], *__: Any) -> dict[str, Any]:
                done = [host_witness._settle() if step == host_observers.SETTLE else getattr(events, step[0])(*step[1:]) for step in steps]
                return {"steps": copy.deepcopy(done), "held": events.holding(*host_observers.CONTENT)}

            mode = host_observers.Mode(mock.Mock(package=Path("/p")), "in_process", {})
            with mock.patch.object(mode, "run", run):
                return mode.lived(scenario, NATIVE)

    def test_every_scenario(self) -> None:
        for scenario in host_observers.scenarios():
            found = self.live(scenario)
            for moment, seen in zip(scenario.moments, found["moments"], strict=True):
                with self.subTest(scenario=scenario.name, moment=moment.name):
                    self.assertEqual(seen["events"], [event.expected(NATIVE, scenario.neighbours) for event in moment.events])
                    self.assertEqual(seen["gained"], moment.native)
            with self.subTest(scenario=scenario.name):
                self.assertEqual(found["held"], [])
                if scenario.completed:
                    self.assertEqual(host_observers.reconciled(scenario.completed, found["runs"]), scenario.native)

    def late(self, scenario: host_observers.Scenario) -> list[dict[str, Any]]:
        """What each moment gains when the board is made and the events are sent an hour after the scenario was made."""
        real = time.time
        with mock.patch.object(time, "time", lambda: real() + 3600):
            return [moment["gained"] for moment in self.live(scenario)["moments"]]

    def test_evidence_integrity_a_late_start_keeps_a_valid_completion_in_its_run(self) -> None:
        self.assertEqual(self.late(host_observers._providers()[0]), [host_observers.ONE] * 2)

    def test_evidence_integrity_a_completion_outside_its_run_earns_nothing(self) -> None:
        for ago in (5000.0, -7200.0):  # before the run started, and still to come
            start = host_observers.CLOCK - ago
            outside = host_observers._call("a", payload={"started_at": start, "ended_at": start + 2.0})
            moments = [host_observers.Moment("outside", "", (host_observers._turn(), outside)), host_observers.Moment("inside", "", (host_observers._call("b"),))]
            with self.subTest(ago=ago):
                self.assertEqual(self.late(host_observers.Scenario("s", moments)), [{}, host_observers.ONE])


def _settled(calls: int = 0, **changes: Any) -> dict[str, Any]:
    """A settled store as the witness reports it, with this many requests of run 1."""
    run = {**HELD, "calls": calls, "duration_sum": 2.0 * calls, "output_sum": 120 * calls, "source": ["k", pins.BOARD, pins.TASK, 1], **changes}
    return {"written": True, "state": "ok" if calls else "missing", "read": True, "runs": {"k": run} if calls else {}}


class TestRecords(unittest.TestCase):
    """What one malformed record spoils, and what it leaves standing."""

    def test_evidence_integrity_a_malformed_settlement_is_no_evidence(self) -> None:
        self.assertEqual(list(host_observers.settled(_settled(1))), ["1"])
        for step in ("text", None, {}, {**_settled(), "runs": None}, {**_settled(), "runs": {"k": None}}, {**_settled(), "runs": {"k": HELD}},
                     _settled(1, source=["other", pins.BOARD, pins.TASK, 1]), _settled(1, source=["k", pins.BOARD, pins.TASK, True]),
                     _settled(1, lost="0"), _settled(1, complete=None)):
            with self.subTest(step=step), self.assertRaises(check.EvidenceError):
                host_observers.settled(step)

    def test_evidence_integrity_only_what_the_events_carried_is_claimed_absent(self) -> None:
        turn, call = host_observers._turn(), host_observers._call("a")
        self.assertEqual([host_observers.supplied([event.step]) for event in (turn, call)], [["PROMPT-TEXT-123"], list(host_observers.CONTENT)])
        carried = json.dumps([event.payload for scenario in host_observers.scenarios() for moment in scenario.moments for event in moment.events])
        for text in (pins.SECRET, "api.example.test"):  # with an address Hermes would look for prices, so none can be claimed absent
            self.assertNotIn(text, carried)
        mode = host_observers.Mode(mock.Mock(), "host", {})
        with mock.patch.object(mode, "lived", return_value={"held": [], "moments": [{"events": [], "gained": {}}]}):
            for events, result, claims in (((turn,), check.EXPECTED, "a prompt"), ((turn, call), check.EXPECTED, "a prompt, a reply, a tool argument"),
                                           ((replace(turn, payload={}),), check.NO_EVIDENCE, "")):
                *_, found = mode.scenario(host_observers.Scenario("s", [host_observers.Moment("m", "", events)]))
                self.assertEqual((found.result, found.given.rpartition(": ")[2]), (result, claims))

    def test_evidence_integrity_a_kept_text_is_found(self) -> None:
        events = host_events.Events.__new__(host_events.Events)
        events.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (events.home / "plugin-data").mkdir()
        (events.home / "plugin-data" / "leak").write_text("a PROMPT-TEXT-123", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(events.home)}):
            self.assertEqual((events.holding("PROMPT-TEXT-123"), events.holding("RESPONSE-TEXT-456")), (["leak"], []))

    def records(self, side: str) -> list[Any]:
        """What a sound run of `_providers`'s first scenario returns: the first answer, the empty store, a turn, a request, the
        store, a request that Hermes does not show the trial, the store, and the files with content."""
        def event(kind: str) -> dict[str, Any]:
            own = {"event": "delivered", "outcome": "offered"} if side == TRIAL else {"event": "asked", "identity": True}
            return _step(_called("before"), own, {"event": "offered", "kind": kind}, _called("later"))

        unseen = _step(_called("before"), _called("later"), rejected=[host_observers.NULL_PROVIDER])
        return [{"variables": host_observers.EVERY}, _settled(), event("TurnMarker"), event("CallFact"), _settled(1),
                *([unseen, _settled(1)] if side == TRIAL else [event("CallFact"), _settled(2)]), []]

    def cases(self, changes: dict[str, dict[int, Any]]) -> dict[str, check.Case]:
        """The cases of that scenario when these records of a side are others."""
        loaded = dict.fromkeys(("factonio", check.WITNESS, *host_observers.NEIGHBOURS), check.ALONE["factonio"])

        def run(directory: Path, *_: Any) -> dict[str, Any]:
            side = NATIVE if directory == Path("/p") else TRIAL
            return {"plugins": loaded, "steps": [changes.get(side, {}).get(index, record) for index, record in enumerate(self.records(side))]}

        mode = host_observers.Mode(mock.Mock(package=Path("/p")), "in_process", {"observing": Path("/trial")})
        with mock.patch.object(host_observers.Home, "run", side_effect=run):
            return {found.name.rpartition(": ")[2]: found for found in mode.scenario(host_observers._providers()[0])}

    def test_evidence_integrity_a_malformed_record_spoils_only_what_needs_it(self) -> None:
        self.assertEqual({found.result for found in self.cases({}).values()}, {check.EXPECTED})
        needed = [{"named", "null"}, {"named", "reconciled"}, {"named"}, {"named"}, {"named", "null"}, {"null"}, {"null", "reconciled"}, {"no content"}]
        for index, spoiled in enumerate(needed):
            for value in (None, "text", {}, {"error": "synthetic"}, [1]):
                for side in (TRIAL, NATIVE):
                    with self.subTest(index=index, value=value, side=side):
                        found = self.cases({side: {index: value}})
                        self.assertEqual({name: one.result for name, one in found.items()},
                                         {name: check.NO_EVIDENCE if name in spoiled else check.EXPECTED for name in found})

    def test_evidence_integrity_a_measured_mismatch_stands_beside_a_malformed_first_record(self) -> None:
        malformed, uncounted = {0: {"error": "synthetic"}}, {4: _settled(), 6: _settled()}
        for side, other in ((TRIAL, NATIVE), (NATIVE, TRIAL)):
            for changes in ({side: malformed, other: uncounted}, {side: {**malformed, **uncounted}}):
                found = self.cases(changes)
                with self.subTest(changes=changes):
                    self.assertEqual([found[name].result for name in ("named", "reconciled", "no content")], [check.UNEXPECTED, check.UNEXPECTED, check.EXPECTED])
                    self.assertIn("first answer is malformed", json.dumps(found["named"].observed))
                    self.assertEqual(check.verdict(list(found.values()), Counter((one.section, one.name) for one in found.values()), [])[0], "failed")


class TestAttribution(unittest.TestCase):
    """A run number alone does not say whose run it is."""

    def setUp(self) -> None:
        from factonio.metrics import observation_store, worker_observation

        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "observations.db"
        self.enterContext(mock.patch.object(observation_store, "observations_db_path", return_value=self.path))
        self.enterContext(mock.patch.object(worker_observation, "OBSERVER", worker_observation.Observer()))

    def store(self, key: str, card: str, *calls: str) -> dict[str, dict[str, Any]]:
        """Real observations of run 1 of this Card, and what the witness then makes of the whole store."""
        from factonio.metrics import observation, observation_store

        context = observation.RunContext(key * 64, pins.BOARD, card, 1, pins.WS, "build", host_observers.CLOCK - 1000, None)
        observation_store.record_calls(context, [pins._fact(name, host_observers.CLOCK) for name in calls], now=host_observers.CLOCK, db_path=self.path)
        return host_observers.settled(json.loads(json.dumps(host_witness._settle())))

    def test_evidence_integrity_two_cards_with_one_run_number_keep_their_own_counts(self) -> None:
        other = f"1 of t_other on {pins.BOARD}"
        first = self.store("b", "t_other", "b", "c")
        self.assertEqual({run: held["calls"] for run, held in first.items()}, {other: 2})
        self.assertEqual(host_observers.reconciled(1, first)["calls"], 0)  # nothing borrowed
        both = self.store("a", pins.TASK, "a")
        self.assertEqual({run: held["calls"] for run, held in both.items()}, {other: 2, "1": 1})
        self.assertEqual(host_observers.gained(first, both), host_observers.ONE)
        self.assertEqual(host_observers.reconciled(1, both)["calls"], 1)

    def test_evidence_integrity_runs_that_nothing_tells_apart_have_no_counts(self) -> None:
        self.store("a", pins.TASK, "a")
        with self.assertRaisesRegex(check.EvidenceError, "more than one run 1,"):  # the Card was made anew
            self.store("c", pins.TASK, "d")

    def test_evidence_integrity_a_run_exchanged_between_two_looks_gains_nothing(self) -> None:
        before = self.store("a", pins.TASK, "a")
        for file in self.path.parent.iterdir():
            file.unlink()
        after = self.store("c", pins.TASK, "a", "d")
        self.assertEqual(host_observers.gained(before, before), {})
        with self.assertRaisesRegex(check.EvidenceError, "not the ones"):
            host_observers.gained(before, after)


class TestSuite(unittest.TestCase):
    def test_every_planned_case_is_asked_and_none_passes_without_a_run(self) -> None:
        asked: Counter[tuple[str, str]] = Counter([(check.PACKAGE, "trial import")])
        facades = {name: Path(name) for name in host_observers.FACADES}
        with mock.patch.object(host_observers.Home, "run", side_effect=check.EvidenceError("no result from Hermes")):
            for mode in check.MODES:
                cases = list(host_observers.Mode(mock.Mock(package=Path("/p")), mode, facades).cases({}))
                self.assertEqual({c.result for c in cases}, {check.NO_EVIDENCE})
                asked.update((c.section, c.name) for c in cases)
        self.assertEqual(asked, host_observers.PLAN)

    def sided(self, failures: dict[str, Exception], native_calls: Any = None) -> tuple[list[check.Case], Counter[str]]:
        """The paired cases of a mode whose sides come out as expected, or fail with these reasons, and the runs of each side."""
        runs: Counter[str] = Counter()

        def ran(side: str, found: dict[str, Any]) -> dict[str, Any]:
            runs[side] += 1
            if side in failures:
                raise failures[side]
            return found

        def lived(scenario: host_observers.Scenario, side: str) -> dict[str, Any]:
            moments = [{"events": [event.expected(side, scenario.neighbours) for event in moment.events], "gained": getattr(moment, side)}
                       for moment in scenario.moments]
            return ran(side, {"moments": native_calls or moments if side == NATIVE else moments, "runs": {"1": getattr(scenario, side)}, "held": []})

        def run(directory: Path, *_: Any) -> dict[str, Any]:
            return ran(NATIVE if directory == Path("/p") else TRIAL, {"variables": host_observers.EVERY, "process": {"relation": "same process"}})

        mode = host_observers.Mode(mock.Mock(package=Path("/p")), "in_process", {"identity": Path("/trial")})
        with mock.patch.object(mode, "lived", lived), mock.patch.object(mode, "run", run):
            scenario = host_observers._providers()[0]
            cases = [*mode.scenario(scenario), *islice(mode.identity({}), 1, 2)]
        self.assertEqual([found.name.rpartition(": ")[2] for found in cases], ["named", "null", "reconciled", "no content", "worker variables"])
        return cases, runs

    def test_a_side_without_evidence_hides_nothing_of_the_other(self) -> None:
        for kind, evidence in ((check.EvidenceError, "no_result"), (check.Refused, "failed")):
            for failing in ((), (TRIAL,), (NATIVE,), (TRIAL, NATIVE)):
                cases, runs = self.sided({side: kind(f"why {side}") for side in failing})
                self.assertEqual(runs, {TRIAL: 2, NATIVE: 2})  # one life of the scenario and one look at the variables, however often read
                for found in cases:
                    with self.subTest(kind=kind.__name__, failing=failing, case=found.name):
                        reasons = {side: found.observed[side] for side in failing}
                        self.assertEqual({side: list(shown.values()) for side, shown in reasons.items()}, {side: [f"why {side}"] for side in failing})
                        self.assertEqual({**found.observed, **reasons}, {**found.expected, **reasons})
                        results = {label for shown in reasons.values() for label in shown} or {check.EXPECTED}
                        self.assertEqual(found.result, check.UNEXPECTED if check.UNEXPECTED in results else results.pop())
                        self.assertEqual(found.blocks != "", not failing and found.name.endswith(("null", "reconciled")))
                state, notes = check.verdict(cases, Counter((found.section, found.name) for found in cases), [])
                self.assertEqual((state, len(notes)), (evidence, len(cases)) if failing else ("complete", 0))

    def test_a_failed_run_does_not_show_where_its_board_was(self) -> None:
        with (host_observers.worker_board() as board, mock.patch.object(check, "execute", return_value=check.advisory.Run(
                1, "", f"FileNotFoundError: '{board.home}/{'x' * 90}' -> '{board.home}/{'x' * 90}'\n"))):
            scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
            fixture, plugin = check.Fixture(scratch, scratch, ROOT), scratch / "plugin"
            plugin.mkdir()
            with self.assertRaisesRegex(check.EvidenceError, "'<HOME>/.hermes/x+' -> '<HOME>/") as failed:
                host_observers.Home(fixture, "host", board).run(plugin, [])
        self.assertNotIn(str(board.home.parent), str(failed.exception))

    def test_a_wrong_side_fails_although_the_other_gives_no_evidence(self) -> None:
        cases, _ = self.sided({TRIAL: check.EvidenceError("why")}, native_calls=[{"events": [], "gained": {}}] * 2)
        self.assertEqual((cases[0].result, cases[0].observed), (check.UNEXPECTED, {TRIAL: {check.NO_EVIDENCE: "why"}, NATIVE: {"events": [], "gained": {}}}))

    def test_a_trial_that_does_not_import_leaves_the_native_side_to_measure(self) -> None:
        with (mock.patch.dict(sys.modules, {check.ADAPTER: None}), mock.patch.object(
                host_observers.Mode, "cases", lambda mode, _: iter([mode.case("asked", "", 1, lambda: 1)]))):
            imported, *others = host_observers.observers(mock.Mock(), {})
        self.assertEqual((imported.name, imported.result), ("trial import", check.UNEXPECTED))
        self.assertEqual([found.section for found in others], list(check.MODES))
        self.assertEqual(check.verdict([imported, *others], host_observers.PLAN, [])[0], "failed")

    def test_a_run_beside_other_plugins_or_on_a_used_store_is_no_evidence(self) -> None:
        empty = {"written": True, "state": "missing", "read": True, "runs": {}}
        loaded = {name: check.ALONE["factonio"] for name in ("factonio", check.WITNESS, "before")}
        for plugins, store, reason in ((loaded, empty, ""), ({**loaded, "more": loaded["before"]}, empty, "other plugins"),
                                       ({**loaded, "before": {**loaded["before"], "enabled": False}}, empty, "other plugins"),
                                       (loaded, {**empty, "state": "ok", "runs": {"1": HELD}}, "not empty")):
            found = {"plugins": plugins, "steps": [{"variables": []}, store, "done", ["held"]]}
            mode = host_observers.Mode(mock.Mock(), "host", {})
            with self.subTest(reason=reason), mock.patch.object(host_observers.Home, "run", return_value=found):
                expected: Any = self.assertRaisesRegex(check.EvidenceError, reason) if reason else contextlib.nullcontext()
                with expected:
                    made = mode.run(Path("/trial"), [], {"before": "host_beside.py"})
                    self.assertEqual((made["steps"], made["held"]), (["done"], ["held"]))

    def test_the_plugin_host_proves_no_worker_and_hides_no_refusal(self) -> None:
        here, there = ({scenario.name: scenario for scenario in host_observers.lives(mode)} for mode in check.MODES)
        self.assertEqual(set(here) - set(there), {host_observers.STORE_FAILS})
        self.assertEqual({gain != {} for scenario in there.values() for moment in scenario.moments for gain in (moment.trial, moment.native)}, {False})
        for name, hosted in there.items():
            for moment, original in zip(hosted.moments, here[name].moments, strict=True):
                for event, before in zip(moment.events, original.events, strict=True):
                    self.assertEqual((event.refusal, event.returned, event.native), (before.refusal, before.returned, host_observers.NO_IDENTITY))
                    self.assertNotEqual(event.trial, host_observers.OFFERED)
                self.assertEqual(bool(moment.blocks), any(event.refusal for event in moment.events))

    def test_a_refused_event_is_told_from_a_failing_callback(self) -> None:
        refusals = host_events.Refusals()
        for error in (type("UninspectableEvent", (ValueError,), {})("why"), ValueError("another")):
            refusals.handle(logging.makeLogRecord({"msg": "%s", "args": (error,)}))
        self.assertEqual(refusals.found, ["why"])

    def test_a_provider_is_installed_as_one(self) -> None:
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fixture = check.Fixture(home, home, ROOT)
        for name, source, provider in (("before", "host_beside.py", False), ("model-providers/synthetic", "host_provider.py", True)):
            fixture.beside(home, name, source)
            manifest = (home / "plugins" / name / "plugin.yaml").read_text(encoding="utf-8")
            self.assertEqual((f"name: {Path(name).name}\n" in manifest, "kind: model-provider" in manifest), (True, provider))
            self.assertEqual((home / "plugins" / name / "__init__.py").read_bytes(), (ROOT / "tests" / source).read_bytes())

    def test_the_steps_of_every_scenario_survive_as_json(self) -> None:
        for scenario in host_observers.scenarios():
            for moment in scenario.moments:
                for step in moment.steps:
                    raw = step.step if isinstance(step, host_observers.Event) else step
                    self.assertEqual(json.dumps(json.loads(json.dumps(raw))), json.dumps(raw))


if __name__ == "__main__":
    unittest.main()
