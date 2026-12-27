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
import tempfile
import unittest
from collections import Counter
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
