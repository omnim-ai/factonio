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
from concurrent.futures import ThreadPoolExecutor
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
    return {"board": {"file": "1:1", "rows": rows, "given": {"task_events": 1}, "schema": "s", "integrity": ["ok"]}, "aside": {}, "trail": {"file": "1:2", "rows": {"decisions": [{"id": "d"}]}},
            "databases": ["kanban.db"], **changes}


def _after(card: str = "a", event: int = 2, status: str = "ready") -> dict[str, Any]:
    """The same after a release."""
    look = _look()
    rows = look["board"]["rows"]
    rows["task_events"].append({"id": event, "task_id": card, "kind": "unblocked"})
    next(row for row in rows["tasks"] if row["id"] == card)["status"] = status
    return look


def _did(connection: int, *words: str, thread: int = 1) -> list[dict[str, Any]]:
    """Statements of one connection, as the witness's journal has them."""
    return [{"connection": connection, "thread": thread, "store": "<home>/kanban.db", "did": word} for word in words]


def _one(said: Any = None, thread: int = 1, opened: Any = (1,)) -> dict[str, Any]:
    return {"said": said or SAID, "thread": thread, "opened": [*opened]}


def _step(after: Any = None, said: Any = None, between: Any = None, tried: Any = host_writes.WROTE, **changes: Any) -> dict[str, Any]:
    """One watched native attempt, all on one connection."""
    reply = {"pid": 20, "attempts": [_one(said)], "clients": [], "between": between}
    return {"reply": reply, "watched": True, "pid": 20, "seen": [], "journal": _did(1, *tried), "before": _look(), "after": after or _after(), **changes}


def _asked(answer: Any, after: Any = None, tried: Any = (), seen: Any = ()) -> dict[str, Any]:
    return {**_step(after or _look(), tried=tried, seen=[*seen]), "reply": {"pid": 20, "answer": answer}}


def _expected(said: str, gained: Any = None, tried: Any = host_writes.WROTE, **more: Any) -> dict[str, Any]:
    return host_writes._attempt([said], [[[host_writes.BOARD, *tried]] if tried else []], gained, **more)


def _of(expected: dict[str, Any], card: str = "a") -> host_writes.Step:
    """A case about this Card with this outcome."""
    return host_writes.Step(["attempt", {"card": card}, ""], "native: a", "", expected)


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
        self.assertEqual(host_writes.change(_look(board=None), _look()), {"board": "created with 2 Cards", "tables": ["task_comments", "task_events", "task_runs"]})
        self.assertEqual(host_writes.change(_look(board=None), _look(board=None)), {})
        rows = {name: rows for name, rows in _look()["board"]["rows"].items() if name != "task_runs"}
        for look in (None, {}, _look(board={}), _look(board={**_look()["board"], "rows": rows}), _look(databases=None),
                     _look(board={**_look()["board"], "rows": {**_look()["board"]["rows"], "tasks": [{"status": "ready"}]}}),
                     _look(board={**_look()["board"], "rows": {**_look()["board"]["rows"], "tasks": _look()["board"]["rows"]["tasks"][:1] * 2}}),
                     _look(aside={"kanban.kept": {}}), _look(databases=[1])):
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
        sound, twice, bystander = _expected(host_writes.CONFIRMED, gained), _after(), _after()
        twice["board"]["rows"]["task_events"].append({"id": 3, "task_id": "a", "kind": "unblocked"})
        bystander["board"]["rows"]["tasks"][1]["status"] = "ready"
        self.assertEqual(result(sound, _step()), check.EXPECTED)
        for name, step in (("nothing committed", _step(_look())), ("released twice", _step(twice)), ("another Card too", _step(bystander)),
                           ("another Card instead", _step(_after("b"))), ("a process", _step(seen=["subprocess.Popen"])),
                           ("another client's release", _step(between=_after())), ("unknown", _step(said={**SAID, "state": "unknown"}))):
            with self.subTest(name):
                self.assertEqual(result(sound, step), check.UNEXPECTED)
        lost = _expected("unknown: release_unconfirmed", gained)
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
            step = {**_step(pid=runs), "reply": {**sound["reply"], "pid": runs}}
            self.assertEqual(host_writes.judged(probe, step)["said"], [host_writes.CONFIRMED])
        for name, step in (
                ("the other mode", {**sound, "pid": 10, "reply": {**sound["reply"], "pid": 10}}), ("called elsewhere", {**sound, "reply": {**sound["reply"], "pid": 10}}),
                ("opened in another thread", {**sound, "reply": {**sound["reply"], "attempts": [_one(thread=2)]}}), ("unwatched", {**sound, "watched": False}),
                ("no attempts", {**sound, "seen": None}), ("no journal", {**sound, "journal": None}),
                ("half a journal", {**sound, "journal": [*sound["journal"], {"did": "COMMIT"}]}), ("a mixed list", {**sound, "seen": ["x", {}]}), ("no first look", {**sound, "before": None}), ("no last look", {**sound, "after": None}),
                ("a failed call", {**sound, "reply": {"error": "synthetic"}}), ("half a record", {**sound, "reply": {"pid": 20}}), ("nothing", None)):
            for look in (host_writes.judged, host_writes.answered):
                with self.subTest(name, look=look.__name__), self.assertRaises(check.EvidenceError):
                    look(PROBE, step)

    def test_conditional_write_a_replacement_with_another_schema_is_no_equal_copy(self) -> None:
        """On real files: the same rows with one more, one fewer or another index."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        board = home / "kanban.db"
        with contextlib.closing(sqlite3.connect(board)) as conn, conn:
            conn.execute("CREATE TABLE tasks AS SELECT 'a' AS id, 'blocked' AS status")
            for table in host_writes.CARD_TABLES:
                conn.execute(f"CREATE TABLE {table} (id INTEGER, task_id TEXT)")
            conn.execute("CREATE INDEX by_status ON tasks(status)")
        expected = _expected("refused: board_replaced", others={"board": host_writes.COPY}, tried=host_writes.VETOED)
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
            step = _step(after, said, after, host_writes.VETOED, before=before)
            found = check.case("host", "a", "", expected, lambda step=step: host_writes.judged(PROBE, step))
            with self.subTest(replaced=replaced, statements=statements):
                self.assertEqual((after["board"]["rows"], after["board"]["file"] != before["board"]["file"]), (before["board"]["rows"], replaced))
                self.assertEqual(found.result, check.UNEXPECTED if statements else check.EXPECTED)
                self.assertEqual(found.observed["others"].get("schema"), "changed" if statements else None)

    def test_conditional_write_an_attempt_shows_apart_from_what_it_left(self) -> None:
        """A refused SDK call that wrote and rolled back is no refusal of the condition. Where nobody watched, it says so."""
        steps = {step.name: step for step in host_writes.sdk_steps()}
        refused, again = steps["sdk: with the run"], steps["sdk: control: again"]
        begun, committed = ["BEGIN", "UPDATE tasks"], ["COMMIT"]

        def found(step: Any, tried: list[str], seen: list[str]) -> check.Case:
            return check.case("in_process", step.name, "", step.expected,
                              lambda: host_writes.answered(PROBE, _asked({"error": step.expected["answer"]}, tried=tried, seen=seen)))

        read = ["BEGIN DEFERRED", "ROLLBACK"]
        for step, tried, seen, result in (
                (refused, [], [], check.EXPECTED), (refused, read, ["thread check-fn-probe"], check.EXPECTED), (refused, begun, [], check.UNEXPECTED),
                (refused, [*begun, "ROLLBACK"], [], check.UNEXPECTED), (refused, ["PRAGMA user_version"], [], check.UNEXPECTED),
                (refused, ["DROP TABLE tasks"], [], check.UNEXPECTED), (refused, ["UPDATE tasks refused"], [], check.UNEXPECTED),
                (refused, [], ["sql update tasks"], check.UNEXPECTED), (refused, [], [host_witness.UNWATCHED], check.UNEXPECTED),
                (refused, [], ["subprocess.Popen"], check.UNEXPECTED), (again, [*begun, *committed], [], check.EXPECTED),
                (again, [*begun, "UPDATE tasks", *committed], [], check.UNEXPECTED), (again, begun, [], check.UNEXPECTED), (again, [], [], check.UNEXPECTED)):
            with self.subTest(step.name, tried=tried, seen=seen):
                self.assertEqual(found(step, tried, seen).result, result)
        shown = found(again, [*begun, *committed], []).observed
        self.assertEqual((shown["tried"], shown["gained"]), ([["kanban.db", "BEGIN", "UPDATE tasks", "COMMIT"]], {}))
        unknown = _asked({"error": refused.expected["answer"]}, tried=begun)
        self.assertEqual(host_writes.unbound({"run": host_writes.answered(PROBE, unknown)}), [])
        for tried, told in (([], host_writes.UNSEEN), (begun, [["kanban.db", *begun]])):
            self.assertEqual(host_writes.answered(PROBE, _asked({"error": "x"}, tried=tried), hosted=True)["tried"], told)

    def test_conditional_write_the_unguarded_control_shows_what_it_tried(self) -> None:
        control = host_writes.native_steps()[-1]
        seen = host_writes.WROTE
        for name, tried, result in (("whole", seen, check.EXPECTED), ("not committed", seen[:3], check.UNEXPECTED), ("unseen", [], check.UNEXPECTED)):
            step = {**_step(tried=tried), "reply": {"pid": 20}}
            expected = {**control.expected, "gained": host_writes.change(_look(), _after())}
            with self.subTest(name):
                self.assertEqual(check.case("host", "a", "", expected, lambda step=step: host_writes.released(PROBE, step)).result, result)

    def test_conditional_write_the_sdk_is_out_of_the_comparison_only_while_it_refuses_the_conditions(self) -> None:
        unknown = "kanban_unblock: unknown parameter(s): x. Valid parameters: board, task_id. Nothing changed."

        def compared(**answers: Any) -> dict[str, str]:
            asked = {name: _asked({"error": unknown}) for name in host_writes.CONDITIONS} | answers
            return host_writes.not_compared({name: host_writes.answered(PROBE, step) for name, step in asked.items()})

        whole = compared()
        self.assertEqual(set(whole), {step.name.removeprefix("native: ") for step in host_writes.native_steps() if step.name} - {"native control: unguarded"})
        self.assertEqual(set(whole.values()), {"not run: no release bound to the run, expected run, wait, answer, board file"})
        self.assertNotIn("wait", compared(wait=_asked({"ok": True, "task_id": "a", "status": "ready"}))["match"])
        self.assertNotIn("wait", compared(wait=_asked({"error": unknown}, _after()))["match"])  # it says nothing changed, and something did
        self.assertNotIn("wait", compared(wait=_asked({"error": "Tool 'kanban_unblock' is not available to this call"}))["match"])
        freed = dict.fromkeys(host_writes.CONDITIONS, _asked({"ok": True, "task_id": "a", "status": "ready"}))
        self.assertEqual(set(compared(**freed).values()), {"can be run"})
        denied = {"error": "Tool 'kanban_unblock' is not available to this call"}
        for answers in (dict.fromkeys(freed, _asked(denied)), {**freed, "wait": _asked(denied)}, {**freed, "wait": _asked({"ok": False, "task_id": "a", "status": "ready"})}):
            with self.assertRaisesRegex(check.EvidenceError, "no call shows"):  # nor does it show that it takes them
                compared(**answers)

    def test_conditional_write_the_guarded_card_is_in_no_step_and_any_change_to_it_shows(self) -> None:
        self.assertNotIn(host_writes.TARGET, json.dumps([step.do for step in host_writes.sdk_steps()]))
        self.assertEqual(host_writes.untouched("a", _look(), _look()), {"changed": {}, "status": "blocked"})
        self.assertEqual(host_writes.untouched("a", _look(), _after())["changed"], {"status": ["blocked", "ready"], "events": ["unblocked"]})
        self.assertEqual(host_writes.untouched("c", _look(), _look())["status"], None)
        with self.assertRaisesRegex(check.EvidenceError, "no look"):
            host_writes.untouched("a", _look(board=None), _look())


    def test_conditional_write_nothing_else_an_attempt_did_is_left_out(self) -> None:
        """A native attempt that is refused and still tries a release elsewhere is no refusal, whoever seems to have done it."""
        refused = {"state": "refused", "reason": "run_mismatch", "landing": None, "event_id": None}
        wrong = next(step for step in host_writes.native_steps() if step.name == "native: wrong run")
        checks = _did(7, *host_writes.CHECKED[1:])
        extra = _did(8, "BEGIN", "UPDATE tasks", "ROLLBACK")

        def found(more: list[dict[str, Any]], clients: list[int], seen: list[str]) -> check.Case:
            step = _step(_look(), refused, seen=seen, journal=[*checks, *more])
            step["reply"].update(attempts=[_one(refused, opened=())], clients=clients)
            return check.case("host", "a", "", wrong.expected, lambda: host_writes.judged(PROBE, step, wrong))

        reads = [*_did(9, "BEGIN DEFERRED", "ROLLBACK"), *_did(9, "BEGIN DEFERRED", "ROLLBACK", thread=3)]
        self.assertEqual((found([], [], []).result, found(reads, [], ["thread x"]).result), (check.EXPECTED, check.EXPECTED))
        for name, given, part in (("its own", (extra, [], []), "tried"), ("denied", (_did(8, "UPDATE tasks refused"), [], []), "tried"),
                                  ("in another thread", ([{**entry, "thread": 2} for entry in extra], [], []), "unclaimed"),
                                  ("as another client", (extra, [8], []), "others tried"), ("outside the journal", ([], [], [host_witness.UNWATCHED]), "outside"),
                                  ("as the witness's old words", ([], [], ["sql BEGIN IMMEDIATE", "sql update tasks"]), "outside"),
                                  ("once more", ([*checks[:1]], [], []), "tried")):
            with self.subTest(name):
                case = found(*given)
                self.assertEqual((case.result, [key for key in wrong.expected if case.observed[key] != wrong.expected[key]]), (check.UNEXPECTED, [part]))

    def test_conditional_write_each_outcome_belongs_to_its_own_connection(self) -> None:
        refused = {"state": "refused", "reason": "not_waiting", "landing": None, "event_id": None}
        won, lost = [host_writes.ARMED, *host_writes.WROTE], [host_writes.ARMED, *host_writes.FOUND_NOTHING]
        own = [[host_writes.BOARD, *did] for did in (lost, won)]
        expected = host_writes._attempt([host_writes.CLOSED, host_writes.CONFIRMED], [own[:1], own[1:]], host_writes.change(_look(), _after()), met=host_writes.READY)

        def result(first: Any, second: Any, *order: Any, opened: tuple[Any, Any] = ((1,), (2,)), threads: tuple[int, int] = (1, 2)) -> str:
            step = _step(journal=[entry for part in order for entry in part])
            step["reply"]["attempts"] = [_one(first, threads[0], opened[0]), _one(second, threads[1], opened[1])]
            return check.case("host", "a", "", expected, lambda: host_writes.judged(PROBE, step, _of(expected))).result

        one, two = _did(1, *won), _did(2, *lost, thread=2)
        ready = (one[:1], two[:1], one[1:], two[1:])
        self.assertEqual(result(SAID, refused, *ready), check.EXPECTED)
        self.assertEqual(result(SAID, refused, two[:1], one[:1], two[1:], one[1:]), check.EXPECTED)
        self.assertEqual(result(refused, SAID, *ready), check.UNEXPECTED)  # the receipt of the one that updated nothing
        self.assertEqual(result(SAID, refused, one, two), check.UNEXPECTED)  # one had written before the other was ready
        self.assertEqual(result(SAID, refused, *ready, opened=((), (2,))), check.UNEXPECTED)
        for given in ({"opened": ((1,), (1,))}, {"opened": ((2,), (1,))}, {"opened": ((None,), (2,))}, {"opened": (("1",), (2,))}, {"threads": (1, 1)}):
            with self.subTest(given=given):
                self.assertEqual(result(SAID, refused, *ready, **given), check.NO_EVIDENCE)

    def test_conditional_write_a_writer_was_met_only_if_the_attempt_asked_while_it_held_the_board(self) -> None:
        taken, left = _did(5, "BEGIN", thread=9), _did(5, "COMMIT", thread=9)
        armed, asked, wrote = _did(1, host_writes.ARMED), _did(1, "BEGIN"), _did(1, *host_writes.WROTE[1:])

        def met(*order: list[dict[str, Any]], clients: Any = (5,)) -> str:
            return host_writes.contention([entry for part in order for entry in part], [_one()], [*clients])

        self.assertEqual(met(armed, taken, asked, left, wrote), host_writes.WAITED)
        self.assertEqual(met(armed, taken, asked, asked, left), host_writes.GAVE_UP)
        for order in ((armed, taken, left, asked, wrote), (armed, asked, taken, left, wrote), (armed, taken, asked, wrote, left), (armed, taken, left)):
            self.assertEqual(met(*order), "did not wait")
        self.assertEqual((met(armed, asked, wrote, clients=()), met(armed, taken, asked, wrote)), ("", ""))

    def test_conditional_write_a_contradictory_reply_is_no_known_outcome(self) -> None:
        refused = {"state": "refused", "reason": "x", "landing": None, "event_id": None}
        for said in ({**SAID, "state": "unknown"}, {**refused, "event_id": 2}, {**refused, "landing": "ready"}):
            self.assertTrue(host_writes.receipt(said, _look(), _after()).endswith("and yet a release"))
        for event in ({"run_id": 9}, {"payload": "{}"}, {"kind": "claimed"}):
            after = _after()
            after["board"]["rows"]["task_events"][-1].update(event)
            self.assertEqual(host_writes.receipt(SAID, _look(), after), host_writes.UNPROVED, event)
        self.assertEqual(host_writes.receipt({**SAID, "reason": "x"}, _look(), _after()), host_writes.UNPROVED)
        released = {"id": "a", "status": "ready"}
        for answer, found in (
                ({"ok": True, "task_id": "a", "status": "ready"}, released), ({"task": {"id": "a", "status": "ready"}}, released), ({"error": "x"}, "x"),
                ({"ok": False, "error": "x"}, "x"), ({"ok": False, "task_id": "a", "status": "ready"}, {**released, "ok": False}),
                ({"ok": True, "error": "x"}, {"id": None, "status": None, "error": "x"}), ({"error": "x", "task_id": "a"}, {"id": "a", "status": None, "error": "x"})):
            with self.subTest(answer=answer):
                self.assertEqual(host_writes.answered(PROBE, _asked(answer))["answer"], found)

    def test_conditional_write_a_missing_record_hides_no_measured_failure(self) -> None:
        """And without one, it is no evidence and never a success. Each part of a call is looked at by itself."""
        refused = {"state": "refused", "reason": "x", "landing": None, "event_id": None}
        other = _look()
        other["board"]["rows"]["tasks"][1]["status"] = "ready"
        attempt, asked = _of(_expected("refused: x", tried=())), _of({"answer": "x", "tried": [], "gained": {}, "outside": []})
        control = _of({"tried": [], "gained": {}, "outside": []})
        for look, of, step in ((host_writes.judged, attempt, _step(_look(), refused, tried=())), (host_writes.answered, asked, _asked({"error": "x"})),
                               (host_writes.released, control, {**_step(_look(), tried=()), "reply": {"pid": 20}})):
            def result(look: Any = look, of: Any = of, step: Any = step, **changes: Any) -> str:
                return check.case("host", "a", "", of.expected, lambda: look(PROBE, {**step, **changes}, of)).result

            missing: list[dict[str, Any]] = [{"reply": None}, {"reply": {"error": "synthetic"}}, {"watched": False}, {"pid": 30}, {"journal": [{}]}, {"journal": [1]}]
            self.assertEqual(result(), check.EXPECTED)
            for lost in missing:
                with self.subTest(look=look.__name__, lost=lost):
                    self.assertEqual((result(**lost), result(**lost, after=other)), (check.NO_EVIDENCE, check.UNEXPECTED))
            for lost in ({"before": None}, {"after": None}, {"after": {}}):
                with self.subTest(look=look.__name__, lost=lost):
                    self.assertEqual((result(**lost), result(**lost, seen=["subprocess.Popen"])), (check.NO_EVIDENCE, check.UNEXPECTED))
        disturbed = _of(_expected("refused: x", others=host_writes.change(_look(), _after()), tried=()), "a")
        for after, found in ((_after(), check.NO_EVIDENCE), (other, check.UNEXPECTED)):  # whose change it was is not known, and another Card's is wrong
            step = {**_step(after, refused, tried=()), "reply": None}
            renamed = json.loads(json.dumps(step).replace('"a"', '"<a>"').replace('"b"', '"<b>"'))
            self.assertEqual(check.case("host", "a", "", disturbed.expected, lambda step=renamed: host_writes.judged(PROBE, step, disturbed)).result, found)


class TestFixture(unittest.TestCase):
    """What a case finds, and what happens to the stores while no case looks."""

    def test_conditional_write_what_a_call_finds_is_established_and_not_assumed(self) -> None:
        kept = _look()["board"]
        copied = {**kept, "file": "1:9"}

        def stands(look: Any, block: int = 1) -> tuple[Any, ...]:
            return tuple(host_writes.stands("1:1", look, "a", block).values())

        own, copy, saved, later = host_writes.OWN, host_writes.COPY, host_writes.SAVED, host_writes.LATER
        self.assertEqual(stands(_look()), (own, {}, saved))
        self.assertEqual(stands(_look(), block=9), (own, {}, later))
        self.assertEqual(stands(_after()), (own, {}, host_writes.RELEASED))
        capability = _look()
        capability["board"]["rows"]["tasks"][0]["block_kind"] = "capability"
        self.assertEqual(stands(capability), (own, {}, later))
        self.assertEqual(stands(_look(board=None, aside={"kanban.kept": kept})), ("none", {"kanban.kept": own}, host_writes.NO_CARD))
        self.assertEqual(stands(_look(board=copied, aside={"kanban.kept": kept})), (copy, {"kanban.kept": own}, saved))
        self.assertEqual(stands(_look(aside={"kanban.copy": {**copied, "schema": "t"}}))[1], {"kanban.copy": "another board"})
        self.assertEqual(stands(_look(board={**copied, "given": {}}, aside={"kanban.kept": kept}))[0], "another board")

    def test_conditional_write_a_made_board_is_empty_only_without_any_row_and_with_the_boards_schema(self) -> None:
        kept = _look()["board"]
        empty = {**kept, "file": "1:9", "rows": {name: [] for name in kept["rows"]}, "given": {}}
        gone = _look(board=None, aside={"kanban.kept": kept})

        def made(**changes: Any) -> dict[str, Any]:
            return host_writes.change(gone, {**gone, "board": {**empty, **changes}})

        self.assertEqual(made(), {"board": "created with 0 Cards"})
        self.assertEqual(made(rows={**empty["rows"], "task_events": kept["rows"]["task_events"]})["tables"], ["task_events"])
        self.assertEqual(made(schema="t")["schema"], "another")

    def test_conditional_write_a_step_of_the_fixture_does_exactly_what_it_says(self) -> None:
        board, other = _look()["board"], _after()["board"]
        copied = {**board, "file": "1:9"}
        copy, kept, nothing = {"kanban.copy": copied}, {"kanban.kept": board}, _look(board=None, aside={"kanban.kept": board}, databases=[])
        for do, before, after in (("copy", _look(), _look(aside=copy)), ("discard", _look(aside=copy), _look()), ("remove", _look(), nothing),
                                  ("swap", _look(), _look(board=copied, aside=kept)), ("restore", _look(board=copied, aside=kept), _look()),
                                  ("restore", nothing, _look()), ("restore", _look(aside=copy), _look())):
            with self.subTest(do):
                self.assertEqual(host_writes.arranged([do], before, after), {})
                for wrong in (before, {**after, "trail": None}, {**after, "board": other}, {**after, "databases": ["x.db"]},
                              {**after, "aside": {**after["aside"], "kanban.copy": {**copied, "schema": "t"}}}):
                    if wrong != after:
                        self.assertNotEqual(host_writes.arranged([do], before, wrong), {})
        self.assertNotEqual(host_writes.arranged(["copy"], _look(), _look(aside={"kanban.copy": board})), {})  # the same file is no copy
        moved = _look()
        moved["board"]["rows"]["tasks"][0]["assignee"] = "default"
        moved["board"]["rows"]["task_events"].append({"id": 2, "task_id": "a", "kind": "assigned"})
        self.assertEqual(host_writes.arranged(["reassign", "a"], _look(), moved), {})
        self.assertNotEqual(host_writes.arranged(["reassign", "a"], _look(), _look()), {})
        self.assertNotEqual(host_writes.arranged(["reassign", "a"], _look(), _after()), {})

    def test_conditional_write_a_change_while_nobody_looks_is_not_lost(self) -> None:
        """Before, between and after the calls, and between two runs: each look must join the one before it."""
        trail, copied, sequence = _look(trail=None), _look(aside={"kanban.kept": _look()["board"]}), _look()
        sequence["board"]["given"] = {"task_events": 7}  # an event that came and went

        def life(**changes: Any) -> dict[str, Any]:
            steps = [{"pid": 1}, {"before": _look(), "after": _after()}, {"before": _after(), "after": _after()}]
            return {"start": _look(), "did": [["facts"], ["attempt"], ["ask"]], "steps": steps, "settled": _after(), **changes}

        def found(first: dict[str, Any], *more: dict[str, Any]) -> dict[str, Any]:
            lives = {str(index): (lambda each=each: each) for index, each in enumerate((first, *more))}
            return host_writes.unexplained(lives)

        after = {"start": _after(), "did": [["ask"]], "steps": [{"before": _after(), "after": _after()}], "settled": _after()}
        self.assertEqual((found(life()), found(life(), after)), ({}, {}))
        self.assertEqual([*found(life(start=_after()))], ["0: before 1 attempt"])
        self.assertEqual([*found(life(settled=_after("b")))], ["0: at the end"])
        self.assertEqual([*found(life(), {**after, "start": _look()})], ["before 1", "1: before 0 ask"])
        self.assertEqual([*found(life(), {**after, "settled": _look()})], ["1: at the end"])
        for look in (_after("b"), trail, copied, sequence):
            steps = [*life()["steps"][:2], {"before": look, "after": _after()}]
            self.assertEqual([*found(life(steps=steps))], ["0: before 2 ask"])
        self.assertEqual(host_writes.change(_look(), sequence), {"stores": "changed"})
        lost = [*life()["steps"][:2], {"before": None, "after": _after()}]
        with self.assertRaises(check.EvidenceError):
            found(life(steps=lost))
        self.assertIn("0: at the end", found(life(steps=lost, settled=_look())))

        def broken() -> dict[str, Any]:
            raise check.EvidenceError("why")

        with self.assertRaisesRegex(check.EvidenceError, "why"):
            host_writes.unexplained({"a": life, "b": broken})
        self.assertIn("a: at the end", host_writes.unexplained({"a": lambda: life(settled=_look()), "b": broken}))

    def test_conditional_write_a_call_that_breaks_is_still_watched_and_looked_at(self) -> None:
        probe = host_board.Board.__new__(host_board.Board)
        for start, stop, sound in (({"pid": 5}, {"pid": 5}, True), ({"pid": 6}, {"pid": 5}, False), ({"pid": None}, {"pid": 5}, False), ({}, {}, False)):
            for call in (lambda: "no JSON", lambda: 1 / 0, lambda: None):
                with self.subTest(start=start, stop=stop), mock.patch.object(probe, "look", create=True, side_effect=["first", "last"]), \
                        mock.patch.object(probe, "witness", side_effect=[start, {**stop, "seen": ["sql x", "os.fork"], "journal": [1]}]):
                    found = probe.watched(call)
                    self.assertEqual((found["reply"], found["watched"], found["seen"], found["journal"], found["before"], found["after"]),
                                     (None, sound, ["os.fork"], [1], "first", "last"))

    def test_conditional_write_a_record_of_any_shape_ends_only_its_own_case(self) -> None:
        for broken in (None, 1, "x", [], {}, {"reply": []}, {"reply": {"pid": []}}, {"watched": True, "pid": []}, _step(before=[1]), _step(journal=[[{}]])):
            for look in (host_writes.judged, host_writes.answered, host_writes.released):
                with self.subTest(broken=broken, look=look.__name__):
                    self.assertEqual(check.case("host", "a", "", None, lambda look=look, broken=broken: look(PROBE, broken)).result, check.NO_EVIDENCE)
        for attempts, clients in (([{"said": {"state": []}, "thread": 1, "opened": [[]]}], []), ([_one()], [{}]), ([], []), ([1], []), ([_one({"state": []})], [])):
            step = {**_step(), "reply": {"pid": 20, "attempts": attempts, "clients": clients, "between": None}}
            with self.subTest(attempts=attempts, clients=clients):
                self.assertEqual(check.case("host", "a", "", None, lambda step=step: host_writes.judged(PROBE, step)).result, check.NO_EVIDENCE)

    def test_conditional_write_neither_root_of_the_home_is_told(self) -> None:
        home = Path("/synthetic/fake/home")
        bound = host_writes.Home(mock.Mock(), "host", mock.Mock(home=home, names={}))
        self.assertEqual(bound.bound(["/synthetic/fake/other", f"{home}/other"], back=True), ["<HOME>/other", "<home>/other"])
        self.assertEqual(bound.bound(["<HOME>/other", "<home>/other"]), ["/synthetic/fake/other", f"{home}/other"])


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

    def test_conditional_write_every_statement_is_told_as_often_as_it_ran_and_without_its_values(self) -> None:
        """On a real connection, also while a fault or the examined code has an authorizer and a trace of its own there."""
        home, told = Path(self.enterContext(tempfile.TemporaryDirectory())), list[str]()
        host_witness._recording = []
        self.addCleanup(setattr, host_witness, "_recording", None)

        def opened(**kwargs: Any) -> Any:
            host_witness._record(host_witness.UNWATCHED)
            return self.enterContext(contextlib.closing(host_witness._connect(home / "a.db", **kwargs)))

        def did(work: Callable[[], Any]) -> list[str]:
            host_witness._journal.clear()
            work()
            return [entry["did"] for entry in host_witness._journal]

        conn = opened(isolation_level=None)
        self.assertEqual(did(lambda: conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, a, b)")), ["CREATE TABLE t"])
        change, many = "UPDATE t SET a = 'secret', b = 'secret'", [("secret", 1), ("secret", 1)]
        for work, words in (
                (lambda: conn.executemany("INSERT INTO t (a, b) VALUES (?, ?)", many), ["INSERT t"] * 2),
                (lambda: [conn.execute(change), conn.execute(change)], ["UPDATE t"] * 2),
                (lambda: conn.execute("CREATE TEMP TRIGGER g BEFORE UPDATE ON main.t BEGIN SELECT 1; END"), ["CREATE TEMP TRIGGER g"]),
                (lambda: [conn.execute(change), conn.execute(change)], ["UPDATE t"] * 2),
                (lambda: conn.executescript(f"BEGIN IMMEDIATE; {change}; {change}; ROLLBACK"), ["BEGIN", "UPDATE t", "UPDATE t", "ROLLBACK"]),
                (lambda: conn.execute("SELECT 'secret' FROM t").fetchall(), []), (lambda: conn.execute("PRAGMA user_version = 3"), ["PRAGMA user_version"])):
            with self.subTest(words):
                self.assertEqual(did(work), words)
        conn.set_trace_callback(told.append)
        conn.set_authorizer(lambda *asked: sqlite3.SQLITE_DENY if asked[:2] in ((sqlite3.SQLITE_INSERT, "t"), (sqlite3.SQLITE_TRANSACTION, "COMMIT")) else sqlite3.SQLITE_OK)

        def denied() -> None:
            conn.execute("BEGIN IMMEDIATE")
            for statement in ("INSERT INTO t (a) VALUES ('secret')", "COMMIT"):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"):
                    conn.execute(statement)
            conn.execute("ROLLBACK")

        self.assertEqual(did(denied), ["BEGIN", "INSERT t refused", "COMMIT refused", "ROLLBACK"])
        self.assertEqual(told, ["BEGIN IMMEDIATE", "ROLLBACK"])
        other = opened()  # Python begins its transaction
        self.assertEqual(did(lambda: [other.execute(change), other.rollback()]), ["BEGIN DEFERRED", "UPDATE t", "ROLLBACK"])
        self.assertEqual({(entry["connection"], entry["store"]) for entry in host_witness._journal}, {(other.log.number, str(home / "a.db"))})
        self.assertNotEqual(other.log.number, conn.log.number)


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
            return {**PROBE, "steps": [{"origin": "<home>/plugins/factonio/x.py"}, *(_step() for _ in steps[1:])], "did": steps, "start": _look(), "settled": _look()}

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

    def test_conditional_write_a_foreign_guard_leaves_no_native_case_measured(self) -> None:
        def run(_: Any, __: Any, ___: Path, ____: Any, steps: list[Any]) -> dict[str, Any]:
            facts = {"pid": 20, "parent_pid": 10, "qualified": True, "origin": "/other/src/x.py"}
            return {**PROBE, "steps": [facts, *(_step() for _ in steps[1:])], "did": steps, "start": _look(), "settled": _after()}

        self.assertEqual({c.result for c in self.cases("host", run) if c.name.startswith("native")}, {check.NO_EVIDENCE})

    def test_conditional_write_a_run_beside_other_plugins_is_no_evidence(self) -> None:
        loaded = {name: check.ALONE["factonio"] for name in ("factonio", check.WITNESS, "guard")}
        for plugins, pids, sound in (
                (loaded, PROBE, True), ({**loaded, "more": loaded["guard"]}, PROBE, False), ({**loaded, "guard": {**loaded["guard"], "enabled": False}}, PROBE, False),
                (loaded, {"pid": 10, "plugin_host_pid": 10}, False), (loaded, {"pid": 10, "plugin_host_pid": None}, False)):
            home = Path(self.enterContext(tempfile.TemporaryDirectory()))
            mode = host_writes.Mode(mock.Mock(), "host", Path("/trial"))
            with self.subTest(sound=sound), mock.patch.object(host_writes.Home, "run", return_value={**pids, "plugins": plugins, "steps": []}):
                expected: Any = contextlib.nullcontext() if sound else self.assertRaisesRegex(check.EvidenceError, "other plugins|not run as host")
                with expected:
                    found = mode.lived(mock.Mock(home=home, names={}, waits={}), Path("/p"), {"guard": "host_guard.py"}, [])
                    (home / "kanban.db").write_text("no database", encoding="utf-8")
                    broken = mode.lived(mock.Mock(home=home, names={}, waits={}), Path("/p"), {"guard": "host_guard.py"}, [])
                    self.assertEqual((broken["start"], broken["settled"], broken["pid"]), (None, None, 10))  # and the run still counts
                    self.assertEqual([found["start"], found["settled"]], [{"board": None, "aside": {}, "trail": None, "databases": []}] * 2)

    def test_conditional_write_a_witness_prepared_elsewhere_is_no_evidence(self) -> None:
        for prepared, hosted, sound in ((20, 20, True), (10, None, True), (10, 20, False), (30, 20, False), (20, None, False)):
            home = host_writes.Home(mock.Mock(package=Path("/p")), "host", mock.Mock(home=Path("/x/home"), names={}, settings=""))
            steps = [{"pid": prepared, "package": host_witness.NATIVE, "origin": "/x/plugins/factonio/a.py"}, None]
            probe = {"pid": 10, "plugin_host_pid": hosted, "plugins": check.ALONE, "plugin_root": "/x/plugins/factonio", "steps": steps}
            home.fixture.environment.return_value, home.fixture.probed.return_value = {}, (probe, [])
            expected: Any = contextlib.nullcontext() if sound else self.assertRaisesRegex(check.EvidenceError, "not prepared in the process")
            with self.subTest(prepared=prepared, hosted=hosted), mock.patch.object(Path, "mkdir"), expected:
                home.run(Path("/p"), [["look"]])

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
    def native(self, taken: Any = None) -> Iterator[tuple[host_board.Board, Callable[[host_writes.Step], Any]]]:
        """The probe on a real board, without a Hermes of its own, and how it takes a step beside the real witness of SQL. What was
        ``taken`` is kept with its record."""
        from hermes_cli import kanban_db_connect

        taken = [] if taken is None else taken
        with built(host_writes.NativeWaits) as board:
            home = host_writes.Home(mock.Mock(), "", board)
            probe = host_board.Board.__new__(host_board.Board)
            probe.home, probe.board, probe.trail = board.home, board.board, board.trail
            look = probe.look
            file = look()["board"]["file"]

            def dispatch(_: str, args: dict[str, Any]) -> str:
                return host_guard.handle(args)

            def witness(do: str) -> dict[str, Any]:
                seen, host_witness._recording = host_witness._recording, None
                if do == "start":
                    host_witness._start()
                return {"pid": os.getpid(), "seen": seen, "journal": [*host_witness._journal]}

            def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                host_witness._record(host_witness.UNWATCHED)  # as the audit hook does, which nothing could remove again
                return host_witness._connect(*args, **kwargs)

            def take(step: host_writes.Step) -> Any:
                name, *args = home.bound(host_writes.evidence(board.waits, step.do))
                made = home.bound(getattr(probe, name)(*args), back=True)
                taken.append((step.do, made))
                look = host_writes.released if name == "release" else host_writes.judged
                return look({"pid": os.getpid(), "plugin_host_pid": None}, made, start=lambda: host_writes.stands(
                    file, made["before"], f"<{step.card}>", board.waits[step.card]["block_event_id"])) if step.name else None

            probe.registry = mock.Mock(dispatch=dispatch)
            kanban_db_connect._INITIALIZED_PATHS.clear()  # as in a new process
            with mock.patch.object(probe, "witness", witness), mock.patch.object(sqlite3, "connect", connect), \
                    mock.patch.object(probe, "look", lambda: home.bound(look(), back=True)):
                yield probe, take

    def test_conditional_write_the_native_side_on_a_real_board(self) -> None:
        """And nothing on it changes but by a case or a step of the fixture."""
        taken: list[Any] = []
        with self.native(taken) as (probe, take):
            start = probe.look()
            for step in host_writes.native_steps():
                with self.subTest(step.name or step.do[0]):
                    self.assertEqual(take(step), step.whole if step.name else None)
            run = {"start": start, "steps": [made for _, made in taken], "did": [do for do, _ in taken], "settled": probe.look()}
        self.assertEqual(host_writes.unexplained({"the run": lambda: run}), {})

    def test_conditional_write_a_real_extra_release_on_another_connection_shows(self) -> None:
        """Native refuses, then writes and rolls back beside it, on its own thread or on another."""
        steps = {step.name: step for step in host_writes.native_steps()}
        wrong, stale = steps["native: wrong run"], steps["native: stale"]
        with self.native() as (probe, take):
            guard = host_guard._guard()
            real = guard.resume_saved_wait

            def release(card: str) -> None:
                with contextlib.closing(sqlite3.connect(probe.board, isolation_level=None)) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (card,))
                    conn.execute("ROLLBACK")

            def beside(threaded: bool) -> Callable[[Any], Any]:
                def resume(wait: Any) -> Any:
                    said = real(wait)
                    if threaded:
                        with ThreadPoolExecutor(1) as pool:
                            pool.submit(release, wait.card_id).result()
                    else:
                        release(wait.card_id)
                    return said

                return resume

            extra = [host_writes.BOARD, "BEGIN", "UPDATE tasks", "ROLLBACK"]
            for step in (wrong, stale):
                for threaded, part in ((False, "tried"), (True, "unclaimed")):
                    with self.subTest(step.name, threaded=threaded), mock.patch.object(guard, "resume_saved_wait", beside(threaded)):
                        found = take(step)
                        self.assertEqual({key for key in found if found[key] != step.whole[key]}, {part})
                        self.assertIn(extra, found[part] if threaded else found[part][0])
                self.assertEqual(take(step), step.whole)

    def test_conditional_write_a_refusal_before_a_move_leaves_the_board_and_the_later_cases(self) -> None:
        """Native refuses before Hermes opens the board, or while it arms its guard. What was to be moved is then still there."""
        moves = [scenario for scenario in host_writes.scenarios() if scenario.restore and scenario.during]
        for at, reason in (("_qualified_host", "host_unsupported"), ("_Guard.arm", "guard_unproven")):
            with self.subTest(at), self.native() as (probe, take):
                take(next(step for step in host_writes.native_steps() if step.name == "native: exact after wrong"))  # the board's first use
                guard, first = host_guard._guard(), probe.look()
                with mock.patch(f"{guard.__name__}.{at}", side_effect=guard._Refused(reason)):
                    for step in (step for scenario in moves for step in scenario.steps):
                        found = take(step)
                        if step.name:
                            self.assertEqual((found["said"], found == step.whole), ([f"refused: {reason}"], False), step.name)
                        if step.do == ["restore"]:
                            self.assertEqual(host_writes.change(first, probe.look()), {})
                            self.assertEqual([path.name for path in probe.home.glob("kanban.*") if path.suffix in (".kept", ".copy")], [])
                self.assertEqual(probe.look(), first)
                for step in moves[-1].steps:  # and once native accepts the host again, the same moves and the same wait still work
                    self.assertEqual(take(step), step.whole if step.name else None)


if __name__ == "__main__":
    unittest.main()
