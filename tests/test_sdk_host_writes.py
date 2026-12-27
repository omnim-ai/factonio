"""The ``writes`` suite of ``tests/check_sdk_host.py`` never takes a stale, unproven or unaccounted write for a result (#770).

Its real host runs are opt-in and need a Hermes with the SDK. What decides about them, and the whole native half with its real
connections, is tested here on any host.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from tests import check_sdk_host as check
from tests import host_board, host_guard, host_rows, host_witness, host_writes
from tests.host_reads import built

PROBE = {"pid": 10, "plugin_host_pid": 20}
SAID = {"state": "released", "reason": "released", "landing": "ready", "event_id": 2}


def _look(**changes: Any) -> dict[str, Any]:
    """Two waiting Cards."""
    rows = {"tasks": [{"id": card, "status": "blocked", "block_kind": "needs_input"} for card in ("a", "b")],
            "task_events": [{"id": 1, "task_id": "a", "kind": "blocked"}], "task_runs": [{"id": 1, "task_id": "a", "status": "blocked"}],
            "task_comments": [{"id": 1, "task_id": "a", "body": "Use both."}], "task_links": []}
    return {"board": {"file": "1:1", "rows": rows, "schema": "s", "integrity": ["ok"]}, "trail": {"file": "1:2", "rows": {"decisions": [{"id": "d"}]}},
            "databases": ["kanban.db"], **changes}


def _after(card: str = "a", event: int = 2, status: str = "ready") -> dict[str, Any]:
    """The same after a release."""
    look = _look()
    rows = look["board"]["rows"]
    rows["task_events"].append({"id": event, "task_id": card, "kind": "unblocked"})
    next(row for row in rows["tasks"] if row["id"] == card)["status"] = status
    return look


def _step(after: Any = None, said: Any = None, between: Any = None, **changes: Any) -> dict[str, Any]:
    """One watched native attempt."""
    reply = {"pid": 20, "said": [said or SAID], "tried": [host_writes.WROTE], "ran_in": [20], "between": between, "waited": None}
    return {"reply": reply, "watched": True, "pid": 20, "seen": ["sql update tasks"], "before": _look(), "after": after or _after(), **changes}


def _asked(answer: Any, after: Any = None, seen: Any = ()) -> dict[str, Any]:
    return {**_step(after or _look(), seen=[*seen]), "reply": {"pid": 20, "answer": answer}}


class TestDecisions(unittest.TestCase):
    def test_conditional_write_every_difference_between_two_looks_shows(self) -> None:
        self.assertEqual(host_writes.change(_look(), _look()), {})
        freed = {"cards": {"a": {"status": ["blocked", "ready"], "events": ["unblocked"]}}}
        self.assertEqual(host_writes.change(_look(), _after()), freed)
        changes: list[tuple[Callable[[Any], Any], dict[str, Any]]] = [
            (lambda look: look["board"]["rows"]["tasks"][1].update(status="ready"), {"cards": {"b": {"status": ["blocked", "ready"]}}}),
            (lambda look: look["board"]["rows"]["tasks"][1].update(block_kind=None), {"cards": {"b": {"status": ["blocked", "blocked"], "columns": ["block_kind"]}}}),
            (lambda look: look["board"]["rows"]["tasks"].pop(), {"cards": {"b": {"status": ["blocked", None], "columns": ["block_kind", "id"]}}}),
            (lambda look: look["board"]["rows"]["task_events"].append({"id": 2, "task_id": "gone", "kind": "claimed"}), {"cards": {"gone": {"events": ["claimed"]}}}),
            (lambda look: look["board"]["rows"]["task_events"][0].update(kind="x"), {"cards": {"a": {"altered events": True}}}),
            (lambda look: look["board"]["rows"]["task_runs"][0].update(status="done"), {"cards": {"a": {"altered runs": True}}}),
            (lambda look: look["board"]["rows"]["task_comments"].clear(), {"cards": {"a": {"altered comments": True}}}),
            (lambda look: look["board"]["rows"]["task_comments"].append({"id": 2, "task_id": "a", "body": ""}), {"cards": {"a": {"comments": 1}}}),
            (lambda look: look["board"]["rows"]["task_links"].append({"parent": "a"}), {"tables": ["task_links"]}),
            (lambda look: look["board"]["rows"].update(more=[]), {"tables": ["more"]}),
            (lambda look: look["board"].update(schema="t"), {"schema": "changed"}),
            (lambda look: look["board"].update(integrity=["row 1 missing"]), {"integrity": ["row 1 missing"]}),
            (lambda look: look["board"].update(file="1:9"), {"board": host_writes.COPY}),
            (lambda look: (look["board"].update(file="1:9"), look["board"]["rows"]["tasks"].pop()), {"board": "another file with 1 Cards"}),
            (lambda look: look["board"].update(file="1:9", schema="t"), {"board": "another file with 2 Cards", "schema": "changed"}),
            (lambda look: look.update(board=None), {"board": "gone"}),
            (lambda look: look["trail"]["rows"]["decisions"].append({"id": "e"}), {"trail": "changed"}),
            (lambda look: look["databases"].append("kanban/boards/x/kanban.db"), {"databases": ["kanban/boards/x/kanban.db"]})]
        for index, (make, found) in enumerate(changes):
            look = _look()
            make(look)
            with self.subTest(index=index, found=found):
                self.assertEqual(host_writes.change(_look(), look), found)
        self.assertEqual(host_writes.change(_look(board=None), _look()), {"board": "created with 2 Cards"})
        self.assertEqual(host_writes.change(_look(board=None), _look(board=None)), {})
        rows = {name: rows for name, rows in _look()["board"]["rows"].items() if name != "task_runs"}
        for look in (None, {}, _look(board={}), _look(board={**_look()["board"], "rows": rows}), _look(databases=None)):
            for pair in ((look, _look()), (_look(), look)):
                with self.subTest(look=look), self.assertRaisesRegex(check.EvidenceError, "malformed"):
                    host_writes.change(*pair)

    def test_conditional_write_a_release_is_confirmed_only_by_its_own_event(self) -> None:
        refused = {"state": "refused", "reason": "rolled_back", "landing": None, "event_id": None}
        for name, said, after, found in (
                ("its own", SAID, _after(), host_writes.CONFIRMED), ("nothing committed", SAID, _look(), host_writes.UNPROVED),
                ("an older event", {**SAID, "event_id": 1}, _after(), host_writes.UNPROVED), ("another event", SAID, _after(event=3), host_writes.UNPROVED),
                ("another landing", SAID, _after(status="todo"), host_writes.UNPROVED), ("no board", SAID, _look(board=None), host_writes.UNPROVED),
                ("refused", refused, _after(), "refused: rolled_back"), ("unknown", {**refused, "state": "unknown", "reason": "x"}, _after(), "unknown: x")):
            with self.subTest(name):
                self.assertEqual(host_writes.receipt(said, _look(), after), found)
        for said in (None, {}, {**SAID, "event_id": "2"}, {**SAID, "event_id": True}, {**SAID, "state": None}):
            with self.subTest(said=said), self.assertRaisesRegex(check.EvidenceError, "malformed"):
                host_writes.receipt(said, _look(), _after())

    def test_conditional_write_only_the_exact_outcome_is_as_expected(self) -> None:
        """What the attempt said, tried and left must each be right. None of them stands in for another."""
        def result(expected: dict[str, Any], step: Any) -> str:
            return check.case("host", "a", "", expected, lambda: host_writes.judged(PROBE, step)).result

        gained = host_writes.change(_look(), _after())
        sound, twice, bystander = host_writes._attempt([host_writes.CONFIRMED], [host_writes.WROTE], gained), _after(), _after()
        twice["board"]["rows"]["task_events"].append({"id": 3, "task_id": "a", "kind": "unblocked"})
        bystander["board"]["rows"]["tasks"][1]["status"] = "ready"
        self.assertEqual(result(sound, _step()), check.EXPECTED)
        for name, step in (("nothing committed", _step(_look())), ("released twice", _step(twice)), ("another Card too", _step(bystander)),
                           ("another Card instead", _step(_after("b"))), ("a process", _step(seen=["subprocess.Popen"])),
                           ("another client's release", _step(between=_after())), ("unknown", _step(said={**SAID, "state": "unknown"}))):
            with self.subTest(name):
                self.assertEqual(result(sound, step), check.UNEXPECTED)
        lost = host_writes._attempt(["unknown: release_unconfirmed"], [host_writes.WROTE], gained)
        unsure = {"state": "unknown", "reason": "release_unconfirmed", "landing": None, "event_id": None}
        self.assertEqual((result(lost, _step(said=unsure)), result(lost, _step()), result(lost, _step(_look(), unsure))),
                         (check.EXPECTED, check.UNEXPECTED, check.UNEXPECTED))

    def test_conditional_write_what_another_client_did_is_not_the_attempts(self) -> None:
        refused = {"state": "refused", "reason": "not_waiting", "landing": None, "event_id": None}
        found = host_writes.judged(PROBE, _step(said=refused, between=_after()))
        self.assertEqual((found["others"], found["gained"]), (host_writes.change(_look(), _after()), {}))

    def test_conditional_write_an_attempt_elsewhere_or_unwatched_is_no_evidence(self) -> None:
        sound = _step()
        for probe, runs in ((PROBE, 20), ({"pid": 10, "plugin_host_pid": None}, 10)):
            step = {**_step(pid=runs), "reply": {**sound["reply"], "pid": runs, "ran_in": [runs]}}
            self.assertEqual(host_writes.judged(probe, step)["said"], [host_writes.CONFIRMED])
        for name, step in (
                ("the other mode", {**sound, "pid": 10, "reply": {**sound["reply"], "pid": 10}}), ("called elsewhere", {**sound, "reply": {**sound["reply"], "pid": 10}}),
                ("opened elsewhere", {**sound, "reply": {**sound["reply"], "ran_in": [20, 30]}}), ("unwatched", {**sound, "watched": False}),
                ("no attempts", {**sound, "seen": None}), ("no first look", {**sound, "before": None}), ("no last look", {**sound, "after": None}),
                ("a failed call", {**sound, "reply": {"error": "synthetic"}}), ("half a record", {**sound, "reply": {"pid": 20}}), ("nothing", None)):
            for look in (host_writes.judged, host_writes.answered):
                with self.subTest(name, look=look.__name__), self.assertRaises(check.EvidenceError):
                    look(PROBE, step)

    def test_conditional_write_a_replacement_with_another_schema_is_no_equal_copy(self) -> None:
        """On real files: the same rows with one more, one fewer or another index."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        board = home / "kanban.db"
        with contextlib.closing(sqlite3.connect(board)) as conn, conn:
            conn.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
            conn.execute("INSERT INTO tasks VALUES ('a', 'blocked')")
            for table in host_writes.CARD_TABLES:
                conn.execute(f"CREATE TABLE {table} (id INTEGER, task_id TEXT)")
            conn.execute("CREATE INDEX by_status ON tasks(status)")
        expected = next(s for s in host_writes.scenarios() if s.name == "board swapped late").first("a")
        said = {"state": "refused", "reason": "board_replaced", "landing": None, "event_id": None}
        content, added = board.read_bytes(), "CREATE INDEX more ON tasks(id)"
        for replaced, statements in ((True, ""), (True, added), (True, "DROP INDEX by_status"),
                                     (True, "DROP INDEX by_status; CREATE INDEX by_status ON tasks(id)"), (False, added)):
            board.write_bytes(content)
            before = host_rows.look(str(board), "none")
            changed = home / "copy" if replaced else board
            changed.write_bytes(content)
            with contextlib.closing(sqlite3.connect(changed)) as conn:
                conn.executescript(statements)
            changed.replace(board)
            after = host_rows.look(str(board), "none")
            step = _step(after, said, after, before=before)
            step["reply"]["tried"] = [host_writes.VETOED]
            found = check.case("host", "a", "", expected, lambda step=step: host_writes.judged(PROBE, step))
            with self.subTest(replaced=replaced, statements=statements):
                self.assertEqual((after["board"]["rows"], after["board"]["file"] != before["board"]["file"]), (before["board"]["rows"], replaced))
                self.assertEqual(found.result, check.UNEXPECTED if statements else check.EXPECTED)
                self.assertEqual(found.observed["others"].get("schema"), "changed" if statements else None)

    def test_conditional_write_an_attempt_shows_apart_from_what_it_left(self) -> None:
        """A refused SDK call that wrote and rolled back is no refusal of the condition. Where nobody watched, it says so."""
        steps = {step.name: step for step in host_writes.sdk_steps()}
        refused, again = steps["sdk: with the run"], steps["sdk: control: again"]
        begun, committed = ["sql BEGIN IMMEDIATE", "sql update tasks", "sql update tasks"], ["sql COMMIT"]

        def found(step: Any, seen: list[str]) -> check.Case:
            return check.case("in_process", step.name, "", step.expected,
                              lambda: host_writes.answered(PROBE, _asked({"error": step.expected["answer"]}, seen=seen)))

        settings = ["thread check-fn-probe", "sql 19 journal_mode"]
        for step, seen, result in ((refused, [], check.EXPECTED), (refused, settings, check.EXPECTED), (refused, begun, check.UNEXPECTED),
                                   (refused, ["sql 19 user_version"], check.UNEXPECTED), (refused, ["sql 11 tasks"], check.UNEXPECTED),
                                   (refused, [host_witness.UNWATCHED], check.UNEXPECTED), (refused, ["subprocess.Popen"], check.UNEXPECTED),
                                   (again, [*begun, *committed], check.EXPECTED), (again, begun, check.UNEXPECTED), (again, [], check.UNEXPECTED)):
            with self.subTest(step.name, seen=seen):
                self.assertEqual(found(step, seen).result, result)
        shown = found(again, [*begun, *committed]).observed
        self.assertEqual((shown["tried"], shown["gained"]), (["BEGIN", "UPDATE tasks", "COMMIT"], {}))
        unknown = _asked({"error": refused.expected["answer"]}, seen=begun)
        self.assertEqual(host_writes.unbound({"run": host_writes.answered(PROBE, unknown)}), [])
        self.assertEqual(host_writes.hosted({"tried": []}), {"tried": host_writes.UNSEEN})
        self.assertEqual(host_writes.hosted({"tried": ["BEGIN"]}), {"tried": ["BEGIN"]})

    def test_conditional_write_the_unguarded_control_shows_what_it_tried(self) -> None:
        control = host_writes.native_steps()[-1]
        seen = ["sql BEGIN IMMEDIATE", "sql update tasks", "sql insert task_events", "sql COMMIT"]
        for name, tried, result in (("whole", seen, check.EXPECTED), ("not committed", seen[:3], check.UNEXPECTED), ("unseen", [], check.UNEXPECTED)):
            step = {**_step(seen=tried), "reply": {"pid": 20}}
            expected = {**control.expected, "gained": host_writes.change(_look(), _after())}
            with self.subTest(name):
                self.assertEqual(check.case("host", "a", "", expected, lambda step=step: host_writes.released(PROBE, step)).result, result)

    def test_conditional_write_the_sdk_is_out_of_the_comparison_only_while_it_refuses_the_conditions(self) -> None:
        unknown = "kanban_unblock: unknown parameter(s): x. Valid parameters: board, task_id. Nothing changed."

        def compared(**answers: Any) -> dict[str, str]:
            asked = {name: _asked({"error": unknown}) for name in host_writes.CONDITIONS} | answers
            return host_writes.not_compared({name: host_writes.answered(PROBE, step) for name, step in asked.items()})

        whole = compared()
        self.assertEqual(set(whole), {scenario.name for scenario in host_writes.scenarios()})
        self.assertEqual(set(whole.values()), {"not run: no release bound to the run, expected run, wait, answer, board file"})
        self.assertNotIn("wait", compared(wait=_asked({"ok": True, "task_id": "a", "status": "ready"}))["match"])
        self.assertNotIn("wait", compared(wait=_asked({"error": unknown}, _after()))["match"])  # it says nothing changed, and something did
        self.assertNotIn("wait", compared(wait=_asked({"error": "Tool 'kanban_unblock' is not available to this call"}))["match"])
        freed = dict.fromkeys(host_writes.CONDITIONS, _asked({"ok": True, "task_id": "a", "status": "ready"}))
        self.assertEqual(set(compared(**freed).values()), {"can be run"})

    def test_conditional_write_the_guarded_card_is_in_no_step_and_any_change_to_it_shows(self) -> None:
        self.assertNotIn(host_writes.TARGET, json.dumps([step.do for step in host_writes.sdk_steps()]))
        self.assertEqual(host_writes.untouched("a", _look(), _look()), {"changed": {}, "status": "blocked"})
        self.assertEqual(host_writes.untouched("a", _look(), _after())["changed"], {"status": ["blocked", "ready"], "events": ["unblocked"]})
        self.assertEqual(host_writes.untouched("c", _look(), _look())["status"], None)
        with self.assertRaisesRegex(check.EvidenceError, "no look"):
            host_writes.untouched("a", _look(board=None), _look())


class TestLook(unittest.TestCase):
    def test_conditional_write_a_look_reads_and_never_makes_a_board(self) -> None:
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        board, trail = home / "kanban.db", home / "trail.db"
        with contextlib.closing(sqlite3.connect(trail)) as conn, conn:
            conn.execute("CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, why TEXT)")
            conn.execute("INSERT INTO decisions (why) VALUES ('x')")

        def look() -> Any:
            run = subprocess.run([sys.executable, "-B", str(host_board.ROWS), str(board), str(trail)], cwd=home, capture_output=True, text=True,
                                 timeout=60, env={"PATH": os.environ["PATH"]})
            self.assertEqual((run.returncode, run.stderr), (0, ""))
            found = json.loads(run.stdout)
            self.assertEqual(found, host_rows.look(str(board), str(trail)))
            return found

        first = look()
        self.assertEqual((first["board"], first["databases"], board.exists()), (None, ["trail.db"], False))
        self.assertEqual((first["trail"]["rows"], first["trail"]["integrity"]), ({"decisions": [{"id": 1, "why": "x"}]}, ["ok"]))
        board.write_bytes(trail.read_bytes())
        (home / "plugins").mkdir()
        (home / "plugins" / "other.db").touch()
        second = look()
        self.assertEqual((second["databases"], second["board"]["rows"]), (["kanban.db", "trail.db"], first["trail"]["rows"]))
        self.assertNotEqual(second["board"]["file"], second["trail"]["file"])

    def test_conditional_write_what_was_tried_is_told_without_its_values(self) -> None:
        tried: list[str] = []
        for statement in ("BEGIN IMMEDIATE", "BEGIN IMMEDIATE", "SELECT secret", "", "UPDATE tasks SET a = 'secret'", "UPDATE tasks SET a = 'secret'",
                          "-- TRIGGER x", "INSERT INTO task_events(a) VALUES ('secret')", "DELETE FROM tasks WHERE 1", "COMMIT", "BEGIN", "ROLLBACK"):
            host_guard.told(statement, tried)
        self.assertEqual(tried, ["BEGIN", "UPDATE tasks", "INSERT task_events", "DELETE tasks", "COMMIT", "BEGIN", "ROLLBACK"])


class TestSuite(unittest.TestCase):
    @staticmethod
    @contextlib.contextmanager
    def board(kind: Any) -> Iterator[Any]:
        wait = dict.fromkeys(("card_id", "run_id", "block_event_id", "comment_id", "request_id"), "synthetic")
        yield mock.Mock(waits={name: dict(wait) for name in kind.waiting}, settings=kind.settings)

    def cases(self, mode: str, run: Any) -> list[check.Case]:
        with mock.patch.object(host_writes, "built", self.board), mock.patch.object(host_writes.Mode, "lived", run):
            return list(host_writes.Mode(mock.Mock(package=Path("/p"), hermes=Path("/h")), mode, Path("/trial")).cases({}))

    def test_conditional_write_every_planned_case_is_asked_and_none_passes_without_a_run(self) -> None:
        asked: Counter[tuple[str, str]] = Counter([(check.PACKAGE, "trial import")])
        for mode in check.MODES:
            cases = self.cases(mode, mock.Mock(side_effect=check.EvidenceError("no result from Hermes")))
            self.assertEqual({c.result for c in cases}, {check.NO_EVIDENCE})
            asked.update((c.section, c.name) for c in cases)
        self.assertEqual(asked, host_writes.PLAN)
        self.assertEqual(set(host_writes.PLAN.values()), {1})

    def test_conditional_write_a_side_without_evidence_leaves_the_other_measured(self) -> None:
        def run(_: Any, __: Any, directory: Path, ___: Any, steps: list[Any]) -> dict[str, Any]:
            if directory != Path("/p"):
                raise check.EvidenceError("why")
            return {**PROBE, "steps": [_step() for _ in steps] + [_look()], "settled": _after()}

        found = {c.name: c.result for c in self.cases("host", run)}
        self.assertEqual({result for name, result in found.items() if name.startswith("sdk")}, {check.NO_EVIDENCE})
        self.assertEqual((found["native: match"], found["native: settled"], found["native: process"]), (check.UNEXPECTED, check.UNEXPECTED, check.NO_EVIDENCE))

    def test_conditional_write_only_the_plugin_hosts_sdk_calls_are_marked_as_unobserved(self) -> None:
        for mode in check.MODES:
            for case in self.cases(mode, mock.Mock(side_effect=check.EvidenceError("no result from Hermes"))):
                if isinstance(case.expected, dict) and "tried" in case.expected:
                    with self.subTest(mode=mode, name=case.name):
                        self.assertEqual(case.expected["tried"] == host_writes.UNSEEN, mode == "host" and case.name.startswith("sdk"))

    def test_conditional_write_the_guard_must_run_in_the_claimed_process_and_package(self) -> None:
        sound = {"pid": 20, "parent_pid": 10, "qualified": True, "origin": "<home>/plugins/factonio/src/x.py"}

        def result(mode: str, probe: dict[str, Any], **changes: Any) -> str:
            run = mock.Mock(return_value={**probe, "steps": [{**sound, **changes}], "settled": None})
            with mock.patch.object(host_writes, "native_steps", list), mock.patch.object(host_writes.Mode, "lived", run):
                return next(host_writes.Mode(mock.Mock(package=Path("/p")), mode, Path("/trial")).native(mock.Mock(waits={}))).result

        here = {"pid": 10, "plugin_host_pid": None}
        self.assertEqual((result("host", PROBE), result("in_process", here, pid=10)), (check.EXPECTED, check.EXPECTED))
        for given in ((("in_process", PROBE), {}), (("host", here), {"pid": 10}), (("host", PROBE), {"pid": 10}), (("host", PROBE), {"parent_pid": 1}),
                      (("host", PROBE), {"qualified": False})):
            with self.subTest(given=given):
                self.assertEqual(result(*given[0], **given[1]), check.UNEXPECTED)
        self.assertEqual(result("host", PROBE, origin="/other/src/x.py"), check.NO_EVIDENCE)

    def test_conditional_write_a_run_beside_other_plugins_is_no_evidence(self) -> None:
        loaded = {name: check.ALONE["factonio"] for name in ("factonio", check.WITNESS, "guard")}
        for plugins, sound in ((loaded, True), ({**loaded, "more": loaded["guard"]}, False), ({**loaded, "guard": {**loaded["guard"], "enabled": False}}, False)):
            home = Path(self.enterContext(tempfile.TemporaryDirectory()))
            mode = host_writes.Mode(mock.Mock(), "host", Path("/trial"))
            with self.subTest(sound=sound), mock.patch.object(host_writes.Home, "run", return_value={"plugins": plugins, "steps": []}):
                expected: Any = contextlib.nullcontext() if sound else self.assertRaisesRegex(check.EvidenceError, "other plugins")
                with expected:
                    found = mode.lived(mock.Mock(home=home, names={}, waits={}), Path("/p"), {"guard": "host_guard.py"}, [])
                    self.assertEqual(found["settled"], {"board": None, "trail": None, "databases": []})

    def test_conditional_write_one_field_of_the_evidence_is_wrong_and_the_saved_one_stays(self) -> None:
        waits = {"a": {"card_id": "t_a", "run_id": 1}, "b": {"card_id": "t_b", "run_id": 2}}
        kept = copy.deepcopy(waits)
        self.assertEqual(host_writes.evidence(waits, ["attempt", {"card": "a", "from": ["b", "run_id"]}, ""]), ["attempt", {"card_id": "t_a", "run_id": 2}, ""])
        self.assertEqual(host_writes.evidence(waits, ["release", {"card": "a", "board": "x"}]), ["release", {"card_id": "t_a", "run_id": 1, "board": "x"}])
        self.assertEqual(host_writes.evidence(waits, ["ask", "t", {"args": {}}]), ["ask", "t", {"args": {}}])
        self.assertEqual(waits, kept)


class TestNativeHalf(unittest.TestCase):
    """The fixed native outcomes, from the real guarded release, real connections and a real board on this host."""

    @contextlib.contextmanager
    def native(self) -> Iterator[tuple[host_board.Board, Callable[[host_writes.Step], Any]]]:
        """The probe on a real board, without a Hermes of its own, and how it takes a step beside the real witness of SQL."""
        with built(host_writes.NativeWaits) as board:
            home = host_writes.Home(mock.Mock(), "", board)
            probe = host_board.Board.__new__(host_board.Board)
            probe.home, probe.board, probe.trail = board.home, board.board, board.trail

            def dispatch(_: str, args: dict[str, Any]) -> str:
                return host_guard.handle(args)

            def witness(do: str) -> dict[str, Any]:
                seen, host_witness._recording = host_witness._recording, [] if do == "start" else None
                return {"pid": os.getpid(), "seen": seen}

            def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                host_witness._record(host_witness.UNWATCHED)  # as the audit hook does, which nothing could remove again
                return host_witness._connect(*args, **kwargs)

            def take(step: host_writes.Step) -> Any:
                name, *args = home.bound(host_writes.evidence(board.waits, step.do))
                made = home.bound(getattr(probe, name)(*args), back=True)
                look = host_writes.released if name == "release" else host_writes.judged
                return look({"pid": os.getpid(), "plugin_host_pid": None}, made) if step.name else None

            probe.registry = mock.Mock(dispatch=dispatch)
            with mock.patch.object(probe, "witness", witness), mock.patch.object(sqlite3, "connect", connect):
                yield probe, take

    def test_conditional_write_the_native_side_on_a_real_board(self) -> None:
        with self.native() as (_, take):
            for step in host_writes.native_steps():
                with self.subTest(step.name or step.do[0]):
                    self.assertEqual(take(step), step.expected)

    def test_conditional_write_a_refusal_before_a_move_leaves_the_board_and_the_later_cases(self) -> None:
        """Native refuses before Hermes opens the board, or while it arms its guard. What was to be moved is then still there."""
        moves = [scenario for scenario in host_writes.scenarios() if scenario.restore and scenario.during]
        for at, reason in (("_qualified_host", "host_unsupported"), ("_Guard.arm", "guard_unproven")):
            with self.subTest(at), self.native() as (probe, take):
                guard, first = host_guard._guard(), probe.look()
                with mock.patch(f"{guard.__name__}.{at}", side_effect=guard._Refused(reason)):
                    for step in (step for scenario in moves for step in scenario.steps):
                        found = take(step)
                        if step.name:
                            self.assertEqual((found["said"], found == step.expected), ([f"refused: {reason}"], False), step.name)
                        if step.do == ["restore"]:
                            self.assertEqual(host_writes.change(first, probe.look()), {})
                            self.assertEqual([path.name for path in probe.home.glob("kanban.*") if path.suffix in (".kept", ".copy")], [])
                self.assertEqual(probe.look(), first)
                for step in moves[-1].steps:  # and once native accepts the host again, the same moves and the same wait still work
                    self.assertEqual(take(step), step.expected)


if __name__ == "__main__":
    unittest.main()
