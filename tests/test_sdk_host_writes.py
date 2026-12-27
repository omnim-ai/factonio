"""The ``writes`` suite of ``tests/check_sdk_host.py`` never takes a stale, unproven or unaccounted write for a result (#770).

Its real host runs are opt-in and need a Hermes with the SDK. What decides about them, and the whole native half with its real
connections, is tested here on any host. Only synthetic tables are written with SQL. A board changes by Hermes's public operations.
"""

from __future__ import annotations

import contextlib
import copy
import itertools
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
from tests.host_writes import BEGIN, BOARD

PROBE = {"pid": 10, "plugin_host_pid": 20}
SAID = {"state": "released", "reason": "released", "landing": "ready", "event_id": 2}
REFUSED = {"state": "refused", "reason": "run_mismatch", "landing": None, "event_id": None}
WAIT = {"block_event_id": 1, "run_id": 1, "comment_id": 1, "request_id": "d"}
CANARY = "canary-7f3 /synthetic/canary"


def _look(**changes: Any) -> dict[str, Any]:
    """Two waiting Cards."""
    rows = {"tasks": [{"id": card, "status": "blocked", "block_kind": "needs_input"} for card in ("<a>", "<b>")],
            "task_events": [{"id": 1, "task_id": "<a>", "kind": "blocked", "run_id": 1}], "task_runs": [{"id": 1, "task_id": "<a>", "status": "blocked"}],
            "task_comments": [{"id": 1, "task_id": "<a>", "body": "Use both."}], "task_links": []}
    return {"board": {"file": "1:1", "rows": rows, "given": {"task_events": 1}, "schema": "s", "integrity": ["ok"]}, "journal": "wal", "aside": {},
            "trail": {"file": "1:2", "rows": {"decisions": [{"id": "d"}]}}, "databases": [BOARD], **changes}


def _after(card: str = "<a>", event: int = 2, status: str = "ready", **fields: Any) -> dict[str, Any]:
    """The same after a release."""
    look = _look()
    rows = look["board"]["rows"]
    rows["task_events"].append({"id": event, "task_id": card, "kind": "unblocked", "run_id": None, **fields})
    look["board"]["given"]["task_events"] = event
    next(row for row in rows["tasks"] if row["id"] == card)["status"] = status
    return look


FREED = {"cards": {"<a>": {"status": ["blocked", "ready"], "events": ["unblocked"]}}}


def _did(connection: int, *words: str, thread: int = 1, at: int = 1, store: str = "<home>/kanban.db") -> list[dict[str, Any]]:
    """Calls on one connection, one after another, as the witness's journal has them."""
    return [{"connection": connection, "thread": thread, "store": store, "did": word.removesuffix(" failed"), "failed": "Error" * word.endswith(" failed"),
             "start": at + 2 * index, "end": at + 2 * index + 1} for index, word in enumerate(words)]


def _asked(answer: Any, after: Any = None, tried: Any = (), **changes: Any) -> dict[str, Any]:
    """One watched call of an SDK tool."""
    return {"reply": {"pid": 20, "answer": answer}, "watched": True, "pid": 20, "seen": [], "journal": _did(1, *tried), "before": _look(), "after": after or _look(), **changes}


def _case(expected: Any, observe: Callable[[], Any]) -> check.Case:
    return check.case("host", "a", "", expected, observe)


def _changed(record: Any, *path: Any, to: Any) -> Any:
    """A copy with one other value."""
    record = copy.deepcopy(record)
    at = record
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = to
    return record


class TestDecisions(unittest.TestCase):
    def test_conditional_write_every_difference_between_two_looks_shows(self) -> None:
        """By itself, and beside a release that is expected."""
        self.assertEqual((host_writes.change(_look(), _look()), host_writes.change(_look(), _after())), ({}, FREED))
        changes: list[tuple[Callable[[Any], Any], dict[str, Any]]] = [
            (lambda look: look["board"]["rows"]["tasks"][1].update(status="ready"), {"cards": {"<b>": {"status": ["blocked", "ready"]}}}),
            (lambda look: look["board"]["rows"]["tasks"][1].update(block_kind=None), {"cards": {"<b>": {"status": ["blocked", "blocked"], "columns": ["block_kind"]}}}),
            (lambda look: look["board"]["rows"]["tasks"].pop(), {"cards": {"<b>": {"status": ["blocked", None], "columns": ["block_kind", "id"]}}}),
            (lambda look: look["board"]["rows"]["task_events"][0].update(kind="x"), {"cards": {"<a>": {"altered events": True}}}),
            (lambda look: look["board"]["rows"]["task_runs"][0].update(status="done"), {"cards": {"<a>": {"altered runs": True}}}),
            (lambda look: look["board"]["rows"]["task_comments"].clear(), {"cards": {"<a>": {"altered comments": True}}}),
            (lambda look: look["board"]["given"].update(task_comments=1), {"counts of ids": ["task_comments"]}),
            (lambda look: look["board"]["given"].update(other=1), {"counts of ids": ["other"]}),
            (lambda look: look["board"]["rows"]["task_links"].append({"parent": "<a>"}), {"tables": ["task_links"]}),
            (lambda look: look["board"]["rows"].update(more=[]), {"tables": ["more"]}),
            (lambda look: look["board"].update(schema="t"), {"schema": "changed"}), (lambda look: look.update(journal="delete"), {"journal mode": "changed"}),
            (lambda look: look["board"].update(integrity=[CANARY]), {"integrity": "not ok"}),
            (lambda look: look["trail"]["rows"]["decisions"].append({"id": "e"}), {"trail": "changed"}),
            (lambda look: look["databases"].append("x/kanban.db"), {"databases": ["another database"]}),
            (lambda look: look["aside"].update({"kanban.kept": {**_look()["board"], "schema": "x"}}), {"aside": {"kanban.kept": "another board"}})]
        for index, (make, found) in enumerate(changes):
            for before in (_look(), _after()):
                look = copy.deepcopy(before)
                make(look)
                with self.subTest(index=index, found=found):
                    self.assertEqual(host_writes.change(before, look), found)
            with self.subTest(index=index, beside=True):
                both = host_writes.change(_look(), look)
                self.assertTrue(both != FREED and {*found} <= {*both} and "<a>" in both["cards"])
        new = _look()["board"]
        for board, found in (({**new, "file": "1:9"}, {"board": host_writes.COPY}), ({**new, "file": "1:9", "given": {}}, {"board": "another file with 2 Cards"}),
                             ({**new, "file": "1:9", "schema": "t"}, {"board": "another file with 2 Cards", "schema": "changed"}), (None, {"board": "gone"})):
            shown = host_writes.change(_look(), _look(board=board))
            self.assertEqual({key: shown.get(key) for key in found}, found)
        comment = _look()
        comment["board"]["rows"]["task_comments"].append({"id": 2, "task_id": "<a>", "body": ""})
        comment["board"]["given"]["task_comments"] = 2
        self.assertEqual(host_writes.change(_changed(_look(), "board", "given", "task_comments", to=1), comment), {"cards": {"<a>": {"comments": 1}}})
        for fields, event in (({"run_id": 999}, "unblocked of a run that is not its own"), ({"payload": "{}"}, "unblocked with a payload"), ({"kind": CANARY}, "another event"),
                              ({"kind": "claimed", "run_id": 9}, "claimed of a run that is not its own"), ({"kind": "claimed", "run_id": 1}, "claimed")):
            self.assertEqual(host_writes.change(_look(), _after(**fields))["cards"]["<a>"]["events"], [event])

    def test_conditional_write_a_malformed_look_is_no_evidence(self) -> None:
        board = _look()["board"]
        for look in (None, {}, _look(board={}), _look(databases=None), _look(databases=[1]), _look(aside={"kanban.kept": {}}), _look(more=1), _look(board={**board, "more": 1}),
                     _look(board={**board, "given": {"tasks": "1"}}), _look(board={**board, "rows": {**board["rows"], "tasks": [{"status": "ready"}]}}),
                     _look(board={**board, "rows": {name: rows for name, rows in board["rows"].items() if name != "task_runs"}}),
                     _look(board={**board, "rows": {**board["rows"], "tasks": board["rows"]["tasks"][:1] * 2}})):
            for pair in ((look, _look()), (_look(), look)):
                with self.subTest(look=look), self.assertRaisesRegex(check.EvidenceError, "malformed"):
                    host_writes.change(*pair)

    def test_conditional_write_a_release_is_confirmed_only_by_its_own_event(self) -> None:
        told = {**REFUSED, "state": "unknown", "reason": "release_unconfirmed"}
        for name, said, after, found in (
                ("its own", SAID, _after(), host_writes.CONFIRMED), ("nothing committed", SAID, _look(), host_writes.UNPROVED),
                ("an older event", {**SAID, "event_id": 1}, _after(), host_writes.UNPROVED), ("another event", SAID, _after(event=3), host_writes.UNPROVED),
                ("another landing", SAID, _after(status="todo"), host_writes.UNPROVED), ("no board", SAID, _look(board=None), host_writes.UNPROVED),
                ("of a run", SAID, _after(run_id=9), host_writes.UNPROVED), ("with a payload", SAID, _after(payload="{}"), host_writes.UNPROVED),
                ("of another kind", SAID, _after(kind="claimed"), host_writes.UNPROVED), ("another reason", {**SAID, "reason": "x"}, _after(), host_writes.UNPROVED),
                ("refused", REFUSED, _after(), "refused: run_mismatch"), ("unknown", told, _after(), "unknown: release_unconfirmed"),
                ("unreviewed", {**told, "state": CANARY, "reason": CANARY}, _after(), "another state: another reason"),
                ("contradictory", {**told, "event_id": 2}, _after(), "unknown: release_unconfirmed, and yet a release"),
                ("also so", {**REFUSED, "landing": "ready"}, _after(), "refused: run_mismatch, and yet a release")):
            with self.subTest(name):
                self.assertEqual(host_writes.receipt(said, _look, after), found)
        for said in (None, {}, {**SAID, "event_id": "2"}, {**SAID, "event_id": True}, {**SAID, "state": None}):
            with self.subTest(said=said), self.assertRaisesRegex(check.EvidenceError, "malformed"):
                host_writes.receipt(said, _look, _after())

    def test_conditional_write_an_attempt_shows_apart_from_what_it_left(self) -> None:
        """A refused SDK call that wrote and rolled back is no refusal of the condition. Where nobody watched, it says so."""
        steps = {step.name: step for step in host_writes.sdk_steps()}
        refused, again = steps["sdk: with the run"], steps["sdk: control: again"]
        begun, committed = [BEGIN, "UPDATE tasks"], ["COMMIT"]

        def found(step: Any, tried: list[str], seen: list[str]) -> check.Case:
            return _case(step.expected, lambda: host_writes.answered(PROBE, _asked({"error": step.expected["answer"]}, tried=tried, seen=seen)))

        for step, tried, seen, result in (
                (refused, [], [], check.EXPECTED), (refused, ["BEGIN", "", "ROLLBACK"], ["thread check-fn-probe"], check.EXPECTED), (refused, begun, [], check.UNEXPECTED),
                (refused, [*begun, "ROLLBACK"], [], check.UNEXPECTED), (refused, ["PRAGMA user_version"], [], check.UNEXPECTED),
                (refused, ["DROP TABLE tasks"], [], check.UNEXPECTED), (refused, ["UPDATE tasks refused"], [], check.UNEXPECTED),
                (refused, [], ["sql update tasks"], check.UNEXPECTED), (refused, [], [host_witness.UNWATCHED], check.UNEXPECTED),
                (refused, [], ["subprocess.Popen"], check.UNEXPECTED), (again, [*begun, *committed], [], check.EXPECTED),
                (again, [*begun, "UPDATE tasks", *committed], [], check.UNEXPECTED), (again, begun, [], check.UNEXPECTED), (again, [], [], check.UNEXPECTED)):
            with self.subTest(step.name, tried=tried, seen=seen):
                self.assertEqual(found(step, tried, seen).result, result)
        for tried, told in (([], host_writes.UNSEEN), (begun, host_writes._on(BOARD, *begun))):
            self.assertEqual(host_writes.answered(PROBE, _asked({"error": "x"}, tried=tried), hosted=True)["tried"], told)

    def test_conditional_write_the_sdk_is_out_of_the_comparison_only_while_it_refuses_the_conditions(self) -> None:
        """By name, with nothing done, and while the same path works. That it takes one is never read from an answer."""
        def compared(works: bool = True, **answers: Any) -> dict[str, str]:
            asked = {name: _asked({"error": host_writes.UNKNOWN.format(argument)}) for name, argument in host_writes.CONDITIONS.items()} | answers
            return host_writes.not_compared({name: host_writes.answered(PROBE, step) for name, step in asked.items()}, {"same path": works})

        whole = compared()
        self.assertEqual(set(whole), {step.name.removeprefix("native: ") for step in host_writes.native_steps() if step.name} - {"native control: unguarded"})
        self.assertEqual(set(whole.values()), {"not run: no release bound to the run, expected run, wait, answer, board file"})
        ready, refused = {"ok": True, "task_id": "<a>", "status": "ready"}, {"error": host_writes.UNKNOWN.format("event_id")}
        for name, step in (("accepted", _asked(ready, _after())), ("accepted, unchanged", _asked(ready)), ("another Card", _asked({**ready, "task_id": "<b>"})),
                           ("contradictory", _asked({**ready, "error": True})), ("refused, and yet changed", _asked(refused, _after())),
                           ("refused, and yet tried", _asked(refused, tried=["UPDATE tasks", "ROLLBACK"]))):
            with self.subTest(name):
                self.assertEqual(compared(wait=step)["match"], "to be reviewed: a call with the wait was not refused")
        for name, error, kind in (("denied", host_writes.UNAVAILABLE, "1 denied, 0 broken"), ("broken", "x", "0 denied, 1 broken"),
                                  ("the wrong parameter", host_writes.UNKNOWN.format("run_id"), "0 denied, 1 broken")):
            with self.subTest(name), self.assertRaisesRegex(check.EvidenceError, f"no call shows .* the wait: {kind}"):
                compared(wait=_asked({"error": error}))
        with self.assertRaisesRegex(check.EvidenceError, "the same path did not work"):
            compared(works=False)

    def test_conditional_write_an_answer_shows_only_what_was_reviewed(self) -> None:
        released, unknown = {"id": "<a>", "status": "ready"}, "an error that was not reviewed"
        for given, found in (
                ({"ok": True, "task_id": "<a>", "status": "ready"}, released), ({"task": released}, released), ({"error": host_writes.UNAVAILABLE}, host_writes.UNAVAILABLE),
                ({"ok": False, "error": CANARY}, unknown), ({"ok": False, "task_id": "<a>", "status": "ready"}, {**released, "ok": False}),
                ({"ok": True, "error": True}, {"id": None, "status": None, "error": unknown}), ({**released, "error": True}, {**released, "error": unknown}),
                ({"error": {"nested": CANARY}}, unknown), ({"task": {"id": CANARY, "status": CANARY}}, {"id": "another Card", "status": "another status"})):
            with self.subTest(given=given):
                self.assertEqual(host_writes.answered(PROBE, _asked(given))["answer"], found)

    def test_conditional_write_the_guarded_card_is_in_no_step_and_any_change_to_it_shows(self) -> None:
        self.assertNotIn(host_writes.TARGET, json.dumps([step.do for step in host_writes.sdk_steps()]))
        mode, board = host_writes.Mode(mock.Mock(), "host", Path("/trial")), mock.Mock(waits={host_writes.TARGET: WAIT})

        def target(first: Any, last: Any) -> dict[str, Any]:
            return mode.target(json.loads(json.dumps({"start": first, "settled": last}).replace("<a>", "<target>")), board)

        saved, bare = host_writes.SAVED, _look(trail=None)
        self.assertEqual(target(_look(), _look()), {"changed": {}, "wait": [saved, saved]})
        self.assertEqual(target(_look(), _after()), {"changed": FREED["cards"]["<a>"], "wait": [saved, host_writes.RELEASED]})
        self.assertNotIn(saved, target(bare, bare)["wait"])

    def test_conditional_write_a_missing_record_of_an_sdk_call_hides_no_measured_failure(self) -> None:
        """And without one it is no evidence, never a success."""
        expected = {"answer": host_writes.UNAVAILABLE, "tried": [], "gained": {}, "outside": []}
        step, of = _asked({"error": host_writes.UNAVAILABLE}), host_writes.Step([], "", "", expected)
        with mock.patch.object(host_writes.Step, "whole", expected):
            def result(**changes: Any) -> str:
                return _case(expected, lambda: host_writes.answered(PROBE, {**step, **changes}, of)).result

            self.assertEqual(result(), check.EXPECTED)
            for lost in ({"reply": None}, {"reply": {"error": "x"}}, {"reply": {"pid": 10, "answer": {}}}, {"watched": False}, {"pid": 30}, {"journal": [1]}, {"seen": ["x", {}]}, {"before": None}, {"after": {}}):
                self.assertEqual(result(**lost), check.NO_EVIDENCE, lost)
                for wrong in ({"after": _after("<b>")}, {"after": _look(trail=None)}, {"seen": ["subprocess.Popen"]}, {"journal": _did(1, "UPDATE tasks", "ROLLBACK")}):
                    if not {*wrong} & {*lost} and ({"before", "after"} & {*lost, *wrong} != {"before", "after"}) and not ({"watched", "pid"} & {*lost} and "after" not in wrong):
                        self.assertEqual(result(**lost, **wrong), check.UNEXPECTED, (lost, wrong))

    def test_conditional_write_no_unreviewed_text_reaches_a_report(self) -> None:
        """Wherever a record, a reply, an exception or a row may carry what someone wrote, or a path."""
        rows, attempt = _after(kind=CANARY, status=CANARY), {"said": {**REFUSED, "reason": CANARY}, "thread": 1, "opened": [1]}
        rows["board"]["rows"]["tasks"].append({"id": CANARY, "status": CANARY})
        replies: list[Any] = [{"pid": 20, "attempts": [attempt], "clients": [], "between": rows}, {"error": CANARY}, {"pid": 20, "attempts": [{"said": CANARY}], "clients": [CANARY], "between": None}]
        steps = [*(_asked({}, rows, reply=reply) for reply in replies), _asked({}, seen=[f"sql BEGIN IMMEDIATE /* {CANARY} */"]), _asked({}, journal=_did(1, "UPDATE tasks", store=f"/{CANARY}")),
                 *(_asked(given) for given in ({"error": CANARY}, {"error": [CANARY]}, {"ok": CANARY, "task_id": CANARY, "status": CANARY}, {"task": {"id": {"x": CANARY}}}))]
        looks = (host_writes.judged, host_writes.answered, host_writes.released)
        cases = [_case(None, lambda look=look, step=step: look(PROBE, step)) for look, step in itertools.product(looks, steps)]
        self.assertNotIn("canary", json.dumps([[c.observed for c in cases], check.verdict(cases, Counter(), [])[1]]))
        here = {name: f"/synthetic/{name}/root" for name in ("HOME", "HERMES_HOME")}
        broken = mock.Mock(side_effect=ImportError(f"fixture missing {here['HOME']} {here['HERMES_HOME']}/x Use both."))
        with mock.patch.dict(os.environ, here), mock.patch("builtins.__import__", broken), self.assertRaises(check.Refused) as refused:
            check._imported()
        self.assertEqual(str(refused.exception), "ImportError: fixture missing <HOME> <HERMES_HOME>/x <answer>")
        bound, paths = host_writes.Home(mock.Mock(), "host", mock.Mock(home=Path("/synthetic/fake/home"), names={})), ["/synthetic/fake/other", "/synthetic/fake/home/other"]
        self.assertEqual((bound.bound(paths, back=True), bound.bound(["<HOME>/other", "<home>/other"])), (["<HOME>/other", "<home>/other"], paths))


class TestFixture(unittest.TestCase):
    """What a case finds, and what happens to the stores while no case looks."""

    def test_conditional_write_what_a_call_finds_is_established_and_not_assumed(self) -> None:
        kept = _look()["board"]
        copied = {**kept, "file": "1:9"}

        def stands(look: Any, **wait: Any) -> tuple[Any, ...]:
            return tuple(host_writes.stands("1:1", look, "<a>", {**WAIT, **wait}).values())

        own, equal, saved, later = host_writes.OWN, host_writes.COPY, host_writes.SAVED, host_writes.LATER
        self.assertEqual((stands(_look()), stands(_after())), ((own, {}, saved), (own, {}, host_writes.RELEASED)))
        replaced = _after(kind="blocked", status="blocked")
        self.assertEqual(stands(replaced), (own, {}, later))
        capability = _changed(_look(), "board", "rows", "tasks", 0, "block_kind", to="capability")
        self.assertEqual(stands(capability)[2], "none, blocked")  # no later wait without a later block
        for change in ({"block_event_id": 9}, {"run_id": 9}, {"comment_id": 9}, {"request_id": "x"}):
            self.assertIn("its saved evidence is not there", stands(replaced, **change)[2])
        for table in host_writes.CARD_TABLES:
            self.assertIn("its saved evidence is not there", stands(_changed(_look(), "board", "rows", table, to=[]))[2])
        self.assertIn("its saved evidence is not there", stands(_look(trail=None))[2])
        self.assertEqual(stands(_look(board=None, aside={"kanban.kept": kept})), ("none", {"kanban.kept": own}, host_writes.NO_CARD))
        self.assertEqual(stands(_look(board=copied, aside={"kanban.kept": kept})), (equal, {"kanban.kept": own}, saved))
        self.assertEqual(stands(_look(aside={"kanban.copy": {**copied, "schema": "t"}}))[1], {"kanban.copy": "another board"})
        self.assertEqual(stands(_look(board={**copied, "given": {}}, aside={"kanban.kept": kept}))[0], "another board")

    def test_conditional_write_a_change_while_nobody_looks_is_not_lost(self) -> None:
        """Before, between and after the calls, and between two runs: each look must join the one before it."""
        def life(at: tuple[Any, ...] = (), to: Any = None, start: Any = None) -> Callable[[], Any]:
            first, last = start or _look(), _after()
            steps = [{"pid": 1}, {"before": first, "after": last}, {"before": last, "after": last}, last]
            run = {"start": first, "did": [["facts"], ["attempt"], ["ask"]], "steps": steps, "settled": last}
            return lambda: _changed(run, *at, to=to) if at else run

        def found(*lives: Any) -> list[str]:
            return [*host_writes.unexplained({str(index): each for index, each in enumerate(lives)})]

        def broken() -> dict[str, Any]:
            raise check.EvidenceError("why")

        next_one, other = life(start=_after()), _after("<b>")
        self.assertEqual((found(life()), found(life(), next_one)), ([], []))
        self.assertEqual((found(life(("start",), _after())), found(life(("settled",), other))), (["0: before 1 attempt"], ["0: at the end"]))
        self.assertEqual(found(life(), life()), ["before 1"])
        for look in (other, {**_after(), "trail": None}, {**_after(), "aside": {"kanban.kept": _look()["board"]}}, _changed(_after(), "board", "given", "task_events", to=7)):
            self.assertEqual(found(life(("steps", 2, "before"), look)), ["0: before 2 ask"])
            self.assertEqual(found(life(("steps", 3), look)), ["0: after the last step", "0: at the end"])  # and had gone when all had ended
        for lost in (life(("steps", 2, "before"), None), life(("steps", 3), None), broken):
            with self.assertRaises(check.EvidenceError):
                found(lost)
            self.assertIn("0: at the end", found(life(("settled",), other), lost))
        self.assertIn("0: steps", found(life(("did",), [["facts"], ["attempt"]])))

    def test_conditional_write_a_call_that_breaks_is_still_watched_and_looked_at(self) -> None:
        """Whichever of the start, the call, the stop and the looks fails, the others are made and told."""
        probe = host_board.Board.__new__(host_board.Board)
        stop, told = {"pid": 5, "seen": ["os.fork"], "journal": [1]}, (["os.fork"], [1])
        for start, stopped, sound, shown in (({"pid": 5}, stop, True, told), ({"pid": 6}, stop, False, told), ({"pid": None}, stop, False, told), ({}, {}, False, (None, None)),
                                             (OSError(), stop, False, told), ({"pid": 5}, RuntimeError(), False, (None, None))):
            for call in (lambda: "no JSON", lambda: 1 / 0, lambda: None, mock.Mock(side_effect=OSError())):
                with self.subTest(start=start, stop=stopped), mock.patch.object(probe, "look", create=True, side_effect=["first", "last"]), \
                        mock.patch.object(probe, "witness", side_effect=[start, stopped]):
                    found = probe.watched(call)
                    self.assertEqual([found[name] for name in ("reply", "watched", "seen", "journal", "before", "after")], [None, sound, *shown, "first", "last"])
        probe.board = probe.trail = Path("/synthetic")
        with mock.patch.object(subprocess, "run", side_effect=OSError()):
            self.assertEqual((probe.look(), probe.facts("x", {}), probe.contract(), probe.reassign("x")), (None, None, None, {"before": None, "after": None}))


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

    def followed(self, **kwargs: Any) -> tuple[Any, Callable[[Callable[[], Any]], list[str]]]:
        """A followed connection to a synthetic database, and what the journal says of some work."""
        if not hasattr(self, "file"):
            self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "a.db"
            self.addCleanup(setattr, host_witness, "_journal", None)
        host_witness._journal = []

        def did(work: Callable[[], Any]) -> list[str]:
            host_witness._journal = []
            with contextlib.suppress(sqlite3.Error):
                work()
            return [f"{told['did']}{' failed' if told['failed'] else ''}" for told in map(host_witness._told, host_witness._journal) if told["did"]]

        return self.enterContext(contextlib.closing(host_witness._follow(self.file, **kwargs))), did

    def test_conditional_write_each_call_is_told_once_with_what_it_asked_for_and_never_a_value(self) -> None:
        """And after each comes a read, in which nothing of it may show."""
        conn, did = self.followed(isolation_level=None)
        other, _ = self.followed()  # Python begins its transactions
        change = "UPDATE t SET b = 'secret', c = 'secret'"

        for work, words in (
                (lambda: conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, a UNIQUE, b, c)"), ["CREATE TABLE t"]),
                (lambda: conn.execute("CREATE INDEX IF NOT EXISTS i ON t(c)"), ["CREATE INDEX i"]), (lambda: conn.execute("CREATE INDEX IF NOT EXISTS i ON t(c)"), []),
                (lambda: conn.execute("INSERT INTO t (a, b) VALUES ('secret', 1)"), ["INSERT t"]),
                (lambda: conn.execute("INSERT INTO t (a, b) VALUES ('secret', 1)"), ["INSERT t failed"]), (lambda: conn.execute("UPDATE t SET a = ?", ()), ["UPDATE t failed"]),
                (lambda: [conn.execute(change), conn.execute(change)], ["UPDATE t"] * 2),
                (lambda: conn.execute("CREATE TEMP TRIGGER g BEFORE UPDATE ON main.t BEGIN SELECT 1; END"), ["CREATE TEMP TRIGGER g"]),
                (lambda: conn.execute(change), ["UPDATE t"]), (lambda: [other.execute("CREATE TABLE z (x)"), conn.execute(change)], ["CREATE TABLE z", "UPDATE t"]),  # prepared twice
                (lambda: conn.executemany("INSERT INTO t (b) VALUES (?)", [("secret",)] * 2), ["executemany: INSERT t"]),
                (lambda: conn.executescript(f"BEGIN IMMEDIATE; {change}; {change}; ROLLBACK"), ["BEGIN in another form, UPDATE t x2, ROLLBACK"]),
                (lambda: conn.execute("PRAGMA page_size"), []), (lambda: conn.execute("PRAGMA page_size = 8192"), ["PRAGMA page_size"]),
                (lambda: conn.execute("PRAGMA schema_version"), []), (lambda: conn.execute("PRAGMA schema_version = 88"), ["PRAGMA schema_version"]),
                (lambda: conn.execute("PRAGMA synchronous = FULL"), []), (lambda: conn.execute("PRAGMA wal_checkpoint"), ["PRAGMA wal_checkpoint"]),
                (lambda: [conn.execute("BEGIN"), conn.execute("ROLLBACK")], ["BEGIN", "ROLLBACK"]),
                (lambda: [conn.execute("BEGIN /* secret */ IMMEDIATE"), conn.rollback()], ["BEGIN in another form", "ROLLBACK"]),
                (lambda: [other.execute(change), other.rollback()], ["UPDATE t, BEGIN in another form", "ROLLBACK"]),
                (lambda: [sqlite3.Cursor(conn).execute("DELETE FROM z")], ["outside a call: DELETE z"]),
                (lambda: conn.blobopen("t", "b", 1).close(), ["blobopen: "])):
            with self.subTest(words):
                self.assertEqual((did(work), did(lambda: conn.execute("SELECT 'secret' FROM t").fetchall())), (words, []))
        self.assertTrue(did(lambda: conn.execute("VACUUM"))[0])  # in whatever steps, it is no read
        self.assertNotIn("secret", str(did(lambda: conn.execute(change))))
        assert host_witness._journal is not None
        self.assertEqual({(entry["connection"], entry["store"]) for entry in host_witness._journal}, {(conn.log.number, str(self.file))})
        self.assertNotEqual(other.log.number, conn.log.number)

    def test_conditional_write_no_callback_of_the_examined_code_hides_or_changes_a_call(self) -> None:
        conn, did = self.followed(isolation_level=None)
        conn.execute("CREATE TABLE t (a)")
        told, asked = list[str](), list[Any]()
        broken = mock.Mock(side_effect=OSError("synthetic"))
        denied = lambda *ask: sqlite3.SQLITE_DENY if ask[:2] in ((sqlite3.SQLITE_INSERT, "t"), (sqlite3.SQLITE_TRANSACTION, "COMMIT")) else asked.append(ask) or 0  # noqa: E731
        for authorizer, trace, words in ((None, told.append, ["BEGIN IMMEDIATE", "INSERT t", "COMMIT"]), (None, broken, ["BEGIN IMMEDIATE", "INSERT t", "COMMIT"]),
                                         (denied, told.append, ["BEGIN IMMEDIATE", "INSERT t refused", "COMMIT refused", "ROLLBACK"]),
                                         (broken, broken, ["BEGIN IMMEDIATE refused", "INSERT t refused", "COMMIT refused"])):
            def work() -> None:
                for statement in ("BEGIN IMMEDIATE", "INSERT INTO t VALUES (1)", "COMMIT"):
                    with contextlib.suppress(sqlite3.DatabaseError):
                        conn.execute(statement)
                if conn.in_transaction:
                    conn.execute("ROLLBACK")

            conn.set_authorizer(authorizer)
            conn.set_trace_callback(trace)
            with self.subTest(words=words):
                self.assertEqual([word.removesuffix(" failed") for word in did(work)], words)
        conn.set_authorizer(None)
        self.assertEqual((told, conn.execute("SELECT count(*) FROM t").fetchone()), (["BEGIN IMMEDIATE", "INSERT INTO t VALUES (1)", "COMMIT", "BEGIN IMMEDIATE", "ROLLBACK"], (2,)))
        self.assertTrue(asked and all(len(ask) == 5 for ask in asked))


class TestSuite(unittest.TestCase):
    @staticmethod
    @contextlib.contextmanager
    def board(kind: Any) -> Iterator[Any]:
        wait = dict.fromkeys(("card_id", "run_id", "block_event_id", "comment_id", "request_id"), "synthetic")
        yield mock.Mock(waits={name: dict(wait) for name in kind.waiting}, settings=kind.settings)

    def cases(self, mode: str, run: Any, board: Any = None) -> list[check.Case]:
        with mock.patch.object(host_writes, "built", board or self.board), mock.patch.object(host_writes.Mode, "lived", run):
            return list(host_writes.Mode(mock.Mock(package=Path("/p"), hermes=Path("/h")), mode, Path("/trial")).cases({}))

    def test_conditional_write_every_planned_case_is_asked_and_none_passes_without_a_run(self) -> None:
        asked: Counter[tuple[str, str]] = Counter([(check.PACKAGE, "trial import")])
        for mode in check.MODES:
            cases = self.cases(mode, mock.Mock(side_effect=check.EvidenceError("no result from Hermes")))
            self.assertEqual({c.result for c in cases}, {check.NO_EVIDENCE})
            asked.update((c.section, c.name) for c in cases)
            unseen = {c.name for c in cases if isinstance(c.expected, dict) and c.expected.get("tried") == host_writes.UNSEEN}  # only the plugin host's SDK calls
            self.assertEqual(unseen, {c.name for c in cases if mode == "host" and c.name.startswith("sdk") and isinstance(c.expected, dict) and "tried" in c.expected})
        self.assertEqual(asked, host_writes.PLAN)
        self.assertEqual(set(host_writes.PLAN.values()), {1})

    def test_conditional_write_a_side_without_evidence_leaves_the_other_measured(self) -> None:
        """Because its board could not be set up, its run broke or was refused, or its guard is not the installed package's own."""
        def run(origin: str, broken: Any = None) -> Any:
            def lived(_: Any, __: Any, directory: Path, ___: Any, steps: list[Any]) -> dict[str, Any]:
                if broken and (directory == Path("/p")) == (broken[0] == "native"):
                    raise broken[1]
                facts = {"pid": 20, "parent_pid": 10, "qualified": True, "services": [], "session": [], "tools": [], "role": "cli", "card": None, "origin": origin if directory == Path("/p") else "/h/x.py"}
                return {**PROBE, "process": {"relation": "?"}, "steps": [facts, *(_asked({}) for _ in steps)], "did": steps, "start": _look(), "settled": _look()}

            return lived

        @contextlib.contextmanager
        def unbuilt(kind: Any) -> Iterator[Any]:
            if kind is host_writes.NativeWaits:
                raise RuntimeError(CANARY)
            with self.board(kind) as made:
                yield made

        own = "<home>/plugins/factonio/x.py"
        for name, board, lived, side, why in (
                ("refused", self.board, run(own, ("sdk", check.EvidenceError("why"))), "sdk", "why"), ("broken", self.board, run(own, ("sdk", OSError(CANARY))), "sdk", "the run broke: OSError"),
                ("no board", unbuilt, run(own), "native", "the run broke: RuntimeError"), ("another guard", self.board, run("/other/src/x.py"), "native", "wrong source: the guard is not the installed package's own")):
            cases = self.cases("host", lived, board)
            with self.subTest(name):
                self.assertEqual({(c.result, c.observed) for c in cases if c.name.startswith(side)}, {(check.NO_EVIDENCE, why)})
                self.assertEqual(next(c.result for c in cases if c.name == ("native: settled" if side == "sdk" else "sdk: guarded target")), check.UNEXPECTED)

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
                    self.assertEqual([found["start"], found["settled"]], [{"board": None, "journal": None, "aside": {}, "trail": None, "databases": []}] * 2)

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
    def native(self, taken: Any = None, **given: Any) -> Iterator[tuple[host_board.Board, Callable[[host_writes.Step], Any]]]:
        """The probe on a real board, without a Hermes of its own, and how it takes a step beside the real witness. What was ``taken`` is
        kept with its record. ``given`` are other arguments for each attempt."""
        from hermes_cli import kanban_db_connect

        taken = [] if taken is None else taken
        with built(host_writes.NativeWaits) as board:
            home = host_writes.Home(mock.Mock(), "", board)
            probe = host_board.Board.__new__(host_board.Board)
            probe.home, probe.board, probe.trail, probe.run = board.home, board.board, board.trail, ""
            look = probe.look
            file = look()["board"]["file"]

            def dispatch(tool: str, args: dict[str, Any]) -> str:
                return {"guard": host_guard, "witness": host_witness}[tool].handle({**args, **(given if args["do"] == "attempt" else {})})  # type: ignore[attr-defined]

            def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
                host_witness._record(host_witness.UNWATCHED)  # as the audit hook does, which nothing could remove again
                return host_witness._connect(*args, **kwargs)

            def judge(step: host_writes.Step, made: Any) -> Any:
                look = host_writes.released if step.do[0] == "release" else host_writes.judged
                return look({"pid": os.getpid(), "plugin_host_pid": None}, made, step, lambda: host_writes.stands(file, made["before"], f"<{step.card}>", board.waits[step.card]))

            def take(step: host_writes.Step) -> Any:
                name, *args = home.bound(host_writes.evidence(board.waits, step.do))
                made = home.bound(getattr(probe, name)(*args), back=True)
                taken.append((step, made))
                return judge(step, made) if step.name else None

            self.judge = judge
            probe.registry = mock.Mock(dispatch=dispatch)
            kanban_db_connect._INITIALIZED_PATHS.clear()  # as in a new process
            with mock.patch.object(sqlite3, "connect", connect), mock.patch.object(probe, "look", lambda: home.bound(look(), back=True)):
                yield probe, take

    def test_conditional_write_the_native_side_on_a_real_board(self) -> None:
        """And nothing on it changes but by a case or a step of the fixture. Then one thing at a time is wrong in these real records."""
        taken: list[Any] = []
        with self.native(taken) as (probe, take):
            start = probe.look()
            for step in host_writes.native_steps():
                with self.subTest(step.name or step.do[0]):
                    self.assertEqual(take(step), step.whole if step.name else None)
            run = {"start": start, "steps": [*(made for _, made in taken), probe.look()], "did": [step.do for step, _ in taken], "settled": probe.look()}
            self.assertEqual(host_writes.unexplained({"the run": lambda: run}), {})
            self.taken = {step.name.removeprefix("native: "): (step, made) for step, made in taken}
            self.wrong()
            self.lost()
            for index, step in enumerate(host_writes.native_steps()):  # and each step of the fixture does exactly what it says
                if step.do[0] in host_writes.FIXTURE:
                    made = run["steps"][index]
                    for change in ({"after": made["before"]}, {"after": {**made["after"], "trail": None}}, {"after": {**made["after"], "board": self.taken["match"][1]["before"]["board"]}},
                                   {"after": {**made["after"], "aside": {"kanban.kept": self.taken["match"][1]["before"]["board"]}}}):
                        self.assertNotEqual(host_writes.arranged(step.do, made["before"], {**made, **change}["after"]), {}, step.do)

    def result(self, name: str, made: Any) -> str:
        step = self.taken[name][0]
        return _case(step.whole, lambda: self.judge(step, made)).result

    def wrong(self) -> None:
        """What an attempt said, tried and left must each be right, and belong to it. None of them stands in for another."""
        match, commit, crowd, writer, run, gone, late, control = (self.taken[name][1] for name in (
            "match", "no commit", "crowd", "writer", "wrong run", "board removed", "board swapped late", "native control: unguarded"))
        after = match["after"]["board"]
        bare, twice, bystander = (copy.deepcopy(match) for _ in range(3))
        for look, table in itertools.product(("before", "after"), ("task_events", "task_runs", "task_comments")):
            rows = bare[look]["board"]["rows"]
            rows[table] = [row for row in rows[table] if row["task_id"] != "<match>" or row.get("kind") == "unblocked"]
        twice["after"]["board"]["rows"]["task_events"].append({**after["rows"]["task_events"][-1], "id": after["given"]["task_events"] + 1})
        twice["after"]["board"]["given"]["task_events"] += 1
        next(row for row in bystander["after"]["board"]["rows"]["tasks"] if row["id"] == "<other>")["status"] = "ready"

        def entry(made: Any, did: str, own: bool = True) -> tuple[str, int]:
            """Where the journal has this call, on the connection that Hermes opened for the attempt or another."""
            opened = [number for attempt in made["reply"].get("attempts", []) for number in attempt["opened"]]
            return "journal", next(index for index, each in enumerate(made["journal"]) if each["did"] == did and (each["connection"] in opened) == own)

        trail = "journal", next(index for index, each in enumerate(commit["journal"]) if each["did"] == BEGIN and each["store"].endswith("trail.db"))
        said, end = [attempt["said"] for attempt in crowd["reply"]["attempts"]], 10**9
        held = {**writer["journal"][entry(writer, "COMMIT", own=False)[1]]}
        extra = {name: [*run["journal"], *_did(end, BEGIN, "UPDATE tasks", "ROLLBACK", thread=thread, at=end)] for name, thread in (("own", run["reply"]["attempts"][0]["thread"]), ("other", 1))}
        for name, what, made in (
                ("match", "nothing committed", {**match, "after": match["before"]}), ("match", "released twice", twice), ("match", "another Card too", bystander),
                ("match", "a process", {**match, "seen": ["subprocess.Popen"]}), ("match", "outside the journal", {**match, "seen": [host_witness.UNWATCHED]}),
                ("match", "in the older record", {**match, "seen": ["sql update tasks"]}), ("match", "another client's release", _changed(match, "reply", "between", to=match["after"])),
                ("match", "unknown", _changed(match, "reply", "attempts", 0, "said", "state", to="unknown")), ("match", "no saved evidence", bare),
                ("match", "no Trail", {**match, **{look: {**match[look], "trail": None} for look in ("before", "after")}}),
                ("match", "a comment that came and went", _changed(match, "after", "board", "given", "task_comments", to=after["given"]["task_comments"] + 1)),
                ("match", "an event of another run", _changed(match, "after", "board", "rows", "task_events", -1, "run_id", to=999)),
                ("no commit", "no opened connection", _changed(commit, "reply", "attempts", 0, "opened", to=[])),
                ("no commit", "another one", _changed(commit, "reply", "attempts", 0, "opened", to=[end])),
                ("no commit", "the Trail after the release", _changed(commit, *trail, to={**commit["journal"][trail[1]], "start": end, "end": end + 1})),
                ("no commit", "no refused commit", _changed(commit, *entry(commit, "COMMIT refused"), "did", to="")),
                ("crowd", "each other's receipts", {**crowd, "reply": {**crowd["reply"], "attempts": [{**attempt, "said": other} for attempt, other in zip(crowd["reply"]["attempts"], said[1:] + said[:1], strict=True)]}}),
                ("crowd", "one before all were ready", _changed(crowd, *entry(crowd, host_writes.ARMED), "end", to=end)),
                ("writer", "asked before it was held", _changed(writer, *entry(writer, BEGIN), "start", to=0)), ("writer", "had not to wait", _changed(writer, *entry(writer, BEGIN), "end", to=held["start"] - 1)),
                ("writer", "failed", _changed(writer, *entry(writer, BEGIN), "failed", to="OperationalError")), ("writer", "no other client", _changed(writer, "reply", "clients", to=[])),
                *(("board removed", f"a made board with {field}", _changed(gone, "after", "board", *field, to=to)) for field, to in (
                    (("rows", "task_events"), after["rows"]["task_events"]), (("rows", "tasks"), after["rows"]["tasks"]), (("schema",), "t"), (("given",), {"task_events": 1}))),
                ("board swapped late", "a copy with another schema", _changed(_changed(late, "after", "board", "schema", to="t"), "reply", "between", "board", "schema", to="t")),
                ("native control: unguarded", "nothing tried", {**control, "journal": []}), ("native control: unguarded", "no commit", _changed(control, *entry(control, "COMMIT", own=False), "did", to="")),
                ("wrong run", "an extra release", {**run, "journal": extra["own"]}), ("wrong run", "in another thread", {**run, "journal": extra["other"]}),
                ("wrong run", "as another client", {**run, "journal": extra["other"], "reply": {**run["reply"], "clients": [end]}})):
            with self.subTest(name, what=what):
                self.assertEqual(self.result(name, made), check.UNEXPECTED)

    def lost(self) -> None:
        """A missing or malformed record is no evidence, and hides nothing that was measured to be wrong."""
        for name in ("match", "wrong run", "released by another", "native control: unguarded"):
            made = self.taken[name][1]
            attempts, entries = made["reply"].get("attempts", [{}]), made["journal"]
            replies: list[Any] = [None, {"error": "synthetic"}, {**made["reply"], "pid": 1}]
            if name == "match":
                own = next(index for index, entry in enumerate(entries) if entry["did"] == "UPDATE tasks")
                replies += [{"pid": made["pid"]}, *({**made["reply"], "attempts": value} for value in ([], [1], attempts * 2, [{**attempts[0], "opened": ["1"]}], [{**attempts[0], "said": {"state": []}}]))]
                replies += [{**made["reply"], "clients": [{}]}, {**made["reply"], "between": {"failed": "OperationalError"}}]
                for broken in ({"journal": _changed(entries, own, "store", to="<home>/kanban.copy")}, {"journal": _changed(entries, own, "thread", to=1)}, {"journal": _changed(entries, own, "end", to=None)}):
                    self.assertEqual(self.result(name, {**made, **broken}), check.NO_EVIDENCE, broken.keys())
            missing: list[Any] = [*({"reply": reply} for reply in replies), {"watched": False}, {"pid": 1}, {"journal": None}, {"journal": [1]}, {"journal": [{}]}, {"seen": None}, {"seen": [{}]}, {"before": None}, {"before": [1]}, {"after": {}}]
            for change in missing:
                with self.subTest(name, change=str(change)[:80]):
                    self.assertEqual(self.result(name, {**made, **change}), check.NO_EVIDENCE)
                    after = [{**made["after"], "trail": None}, _changed(made["after"], "board", "schema", to="t")]
                    wrong = [{"after": look} for look in after] if not {"before", "after"} & {*change} else []
                    wrong += [{"journal": [*entries, *_did(10**9, "UPDATE tasks", "ROLLBACK", at=10**9)]}, {"seen": ["subprocess.Popen"]}] if {"reply", "before", "after"} & {*change} else []
                    for each in wrong:
                        self.assertEqual(self.result(name, {**made, **each, **change}), check.UNEXPECTED)
        for broken in (None, 1, "x", [], {}):
            self.assertEqual(self.result("match", broken), check.NO_EVIDENCE)

    def test_conditional_write_a_real_extra_release_on_another_connection_shows(self) -> None:
        """Native refuses, then Hermes's own release runs beside it and cannot commit, on this thread or another, and also while a trace or an
        authorizer of the examined code raises."""
        from hermes_cli import kanban_db, kanban_db_connect

        steps = {step.name: step for step in host_writes.native_steps()}
        rolled_back, refused = [BEGIN, "UPDATE tasks", "INSERT task_events", "COMMIT refused", "ROLLBACK"], [BEGIN, "UPDATE tasks refused", "ROLLBACK"]
        broken = mock.Mock(side_effect=OSError("synthetic"))
        with self.native() as (probe, take):
            guard = host_guard._guard()
            real = guard.resume_saved_wait
            take(steps["native: match"])  # the board's first use

            def release(card: str, trace: bool, authorizer: bool) -> None:
                with kanban_db_connect.connect_closing(db_path=probe.board) as conn:
                    host_guard._deny(sqlite3.SQLITE_TRANSACTION, "COMMIT")(conn)
                    if trace:
                        conn.set_trace_callback(broken)
                    if authorizer:
                        conn.set_authorizer(lambda *ask: broken() if ask[0] == sqlite3.SQLITE_UPDATE else sqlite3.SQLITE_OK)
                    with self.assertRaisesRegex(sqlite3.DatabaseError, "not authorized"):
                        kanban_db.unblock_task(conn, card)

            for name in ("native: wrong run", "native: stale"):
                step = steps[name]
                for threaded, trace, authorizer in ((False, False, False), (True, False, False), (False, True, False), (False, False, True), (True, True, True)):
                    def resume(wait: Any, threaded: bool = threaded, how: Any = (trace, authorizer)) -> Any:
                        said = real(wait)
                        with ThreadPoolExecutor(1) as pool:
                            pool.submit(release, wait.card_id, *how).result() if threaded else release(wait.card_id, *how)
                        return said

                    with self.subTest(name, threaded=threaded, trace=trace, authorizer=authorizer), mock.patch.object(guard, "resume_saved_wait", resume):
                        found, did = take(step), refused if authorizer else rolled_back
                        self.assertEqual({key for key in found if found[key] != step.whole[key]}, {"all tried"} if threaded else {"tried", "all tried"})
                        self.assertEqual(found["all tried"], host_writes.total([*host_writes.CHECKED, *host_writes._on(BOARD, *did)]))
                self.assertEqual(take(step), step.whole)

    def test_conditional_write_a_look_that_fails_inside_an_attempt_does_not_change_it(self) -> None:
        """What each attempt said and left is as with the look, and so is the next one. Only what needed that look has no evidence."""
        during = [scenario for scenario in host_writes.scenarios() if scenario.first(scenario.card)["others"] or "writer" in scenario.name]
        steps = [next(step for step in host_writes.native_steps() if step.name == "native: exact after wrong"), *(step for scenario in during for step in scenario.steps)]
        with self.native(rows="/synthetic/missing.py") as (_, take):
            for step in steps:
                with self.subTest(step.name or step.do[0]):
                    if not step.name or step.name.endswith("again") and step.name != "native: asked again" or step is steps[0]:
                        self.assertEqual(take(step), step.whole if step.name else None)
                        continue
                    with self.assertRaisesRegex(check.EvidenceError, "the look at the stores during the attempt failed"):
                        take(step)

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
