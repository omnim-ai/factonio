"""The ``reads`` suite of ``tests/check_sdk_host.py`` never takes an unwatched, foreign or different call for a result (#770).

Its real host runs are opt-in and need a Hermes with the SDK. What decides about them, what watches them and the native
half of every fixed answer is tested here on any host.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from tests import check_sdk_host as check
from tests import host_probe, host_reads, host_witness
from tests import test_sdk_native_reads as pins
from tests._repo_fixtures import _tools

STATUS, PANEL, ARENA = host_reads.STATUS, host_reads.PANEL, host_reads.ARENA
ROOT = Path(__file__).resolve().parents[1]
DIGEST = hashlib.sha256(b"x").hexdigest()
WITHHELD = {"error": f"{STATUS} is not available in the factonio worker profile or a Kanban worker run."}


def _step(reply: Any = None, **changes: Any) -> dict[str, Any]:
    return {"reply": {"ok": True} if reply is None else reply, "pid": 10, "watched": True, "seen": [], "approvals": 0, "changed": [], **changes}


class TestDecisions(unittest.TestCase):
    def test_each_way_to_answer_has_its_own_name(self) -> None:
        for reply, name in (
                ({"ok": True}, "answered"), ({"ok": False, "state": "running"}, "answered"), ({"ok": False, "error": "x"}, "domain error"),
                ({"ok": 1}, "domain error"), ({"error": "x", "error_type": "invalid_arguments"}, "invalid arguments"), (WITHHELD, "withheld"),
                ({"error": f"Unknown tool: {STATUS}"}, "not registered"),
                ({"error": "[TOOL_ERROR] Tool execution failed: PluginHostUnavailable: gone"}, "transport failure"),
                ({"error": "[TOOL_ERROR] Tool execution failed: ValueError: x"}, "failed call"), ({"error": "Unknown tool: other"}, "failed call"),
                ({}, "failed call"), (None, "no reply"), ("text", "no reply")):
            with self.subTest(reply=reply):
                self.assertEqual(host_reads.outcome(STATUS, reply), name)

    def test_nothing_that_the_trial_did_is_left_out(self) -> None:
        step = _step(seen=["domain a", "sql BEGIN IMMEDIATE", "sql 19 journal_mode", "sql 19 journal_mode", "sql insert sqlite_master", "Arena listener"],
                     changed=["kanban.db:tasks"], approvals=1)
        self.assertEqual(host_reads.reached(step), ["a"])
        self.assertEqual(host_reads.effects(step), ["Arena listener", "sql 19 journal_mode", "sql BEGIN IMMEDIATE", "sql insert sqlite_master",
                                                    "changed kanban.db:tasks", "1 approvals"])
        self.assertEqual(host_reads.work(step), ["Arena listener", "sql BEGIN IMMEDIATE", "changed kanban.db:tasks", "1 approvals"])

    def test_a_call_that_nobody_watched_in_the_right_process_is_no_evidence(self) -> None:
        for hosted, runs in ((None, 10), (20, 20)):
            probe = {"pid": 10, "plugin_host_pid": hosted}
            self.assertEqual(host_reads.witnessed(probe, _step(pid=runs))["pid"], runs)
            for changes in ({"pid": 30}, {"pid": None}, {"pid": runs, "watched": False}, {"pid": runs, "seen": None}):
                with self.subTest(hosted=hosted, changes=changes), self.assertRaisesRegex(check.EvidenceError, "not watched"):
                    host_reads.witnessed(probe, _step(**changes))

    def test_replies_are_the_same_only_with_the_same_types_and_order(self) -> None:
        for native, same in (({"a": 1, "b": [1, 2]}, True), ({"b": [1, 2], "a": 1}, False), ({"a": True, "b": [1, 2]}, False),
                             ({"a": 1.0, "b": [1, 2]}, False), ({"a": 1, "b": [2, 1]}, False), ({"a": 1}, False)):
            with self.subTest(native=native):
                found = host_reads.compared(STATUS, _step({"a": 1, "b": [1, 2]}), _step(native), lambda reply: reply)
                self.assertEqual(found["native"]["reply"], "the same" if same else native)

    def test_the_reason_for_a_failed_run_counts_once(self) -> None:
        run = host_reads.Once(mock.Mock(side_effect=check.Refused("REASON")))
        found = [check.case("host", str(n), "", 1, run) for n in range(2)]
        self.assertEqual([(c.result, c.observed) for c in found], [(check.UNEXPECTED, "REASON"), (check.NO_EVIDENCE, "REASON")])
        self.assertEqual(run.make.call_count, 1)  # type: ignore[attr-defined]

    def test_a_network_refusal_names_the_process_and_no_culprit(self) -> None:
        def seen(*pids: Any, here: bool = False) -> list[str]:
            probe = {"pid": 10, "plugin_host_pid": 20, "network": ["socket.connect"] if here else []}
            return check.network_use(probe, [{"event": "loaded", "pid": 99}, *({"event": "network", "pid": pid} for pid in pids)])

        for found, expected in (
                (seen(), []), (seen(here=True), ["the Hermes process (pid 10)"]), (seen(20, 20), ["the plugin host (pid 20)"]),
                (seen(30), ["another process (pid 30)"]), (seen(None), ["a process that did not identify itself"]),
                (seen(20, here=True), ["the Hermes process (pid 10)", "the plugin host (pid 20)"])):
            self.assertEqual(found, expected)
        self.assertEqual(check.network_use({"pid": 10, "plugin_host_pid": None, "network": []}, [{"event": "network", "pid": 10}]),
                         ["the Hermes process (pid 10)"])


SCRIPT = """
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
from tests import host_witness as witness
home = Path(sys.argv[1])
os.environ.update(HERMES_HOME=str(home), HERMES_KANBAN_DB=str(home / "kanban.db"))
tools = {}
witness.register(SimpleNamespace(register_tool=lambda name, handler, **_: tools.update({name: handler})))
do = lambda name: json.loads(tools["witness"]({"do": name}))
found = {"prepare": do("prepare")}
for name in ("start", "without_trace", "stop"):
    found[name] = do(name)
do("start")
(home / "again").mkdir(); (home / "again").mkdir(exist_ok=True)
import socket
try:
    socket.create_connection(("127.0.0.1", 9))
except OSError as exc:
    found["refused"] = str(exc)
found["second"] = do("stop")
print(json.dumps(found))
"""


class TestWitness(unittest.TestCase):
    def test_an_attempt_is_told_from_a_read_and_from_the_transport(self) -> None:
        for event, args, found in (
                ("open", ("a", "r", os.O_RDONLY), None), ("open", ("a", "w", os.O_WRONLY), "open a"), ("open", ("a", None, os.O_CREAT), "open a"),
                ("os.listdir", ("a",), None), ("os.remove", ("a", -1), "os.remove"), ("os.mkdir", ("/", 511, -1), None),
                ("os.mkdir", ("/no/such/place", 511, -1), "os.mkdir"), ("subprocess.Popen", ("a",), "subprocess.Popen"),
                ("sqlite3.connect", ("a",), host_witness.UNWATCHED), ("import", ("a",), None)):
            with self.subTest(event=event, args=args):
                self.assertEqual(host_witness.attempt(event, args), found)
        for name, found in ((host_witness.TRANSPORT, None), ("factonio-verify-run", "thread factonio-verify-run")):
            self.assertEqual(host_witness.attempt("_thread.start_joinable_thread", (threading.Thread(name=name).start,)), found)
        self.assertEqual(host_witness.attempt("_thread.start_new_thread", (print,)), "thread unnamed")

    def test_it_records_what_leaves_no_trace_and_refuses_the_network(self) -> None:
        from tests._env import isolated_hermes_home
        home = self.enterContext(isolated_hermes_home())
        with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
            conn.execute("CREATE TABLE tasks (id TEXT, status TEXT)")
            conn.execute("INSERT INTO tasks VALUES ('t', 'ready')")
        before = host_probe.stored(home)
        run = subprocess.run([sys.executable, "-B", "-c", SCRIPT, str(home)], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        found = json.loads(run.stdout)
        self.assertEqual(found["prepare"]["package"], "factonio")
        seen = json.loads(json.dumps(host_reads.effects({**found["stop"], "changed": []})).replace(str(home), "<home>"))
        self.assertEqual(seen, host_reads.WITHOUT_TRACE)
        self.assertEqual(found["refused"], "this fixture has no network")
        self.assertEqual([item for item in found["second"]["seen"] if item.startswith(("os.", "socket."))], ["os.mkdir", "socket.getaddrinfo"])
        notes = [json.loads(line) for line in (home / host_witness.NOTES).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(note["event"], note["pid"]) for note in notes], [("network", found["stop"]["pid"])])
        after = host_probe.stored(home)
        self.assertEqual({name for name in after if after.get(name) != before.get(name)}, {host_witness.NOTES})


class TestProbe(unittest.TestCase):
    def test_a_call_reports_its_reply_and_every_change_around_it(self) -> None:
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "plugins").mkdir()
        (home / "kept").write_text("x", encoding="utf-8")
        (home / "broken.db").write_text("not a database", encoding="utf-8")
        with contextlib.closing(sqlite3.connect(home / "a.db")) as conn, conn:
            conn.execute("CREATE TABLE t (x)")
            conn.execute("CREATE TABLE u (x)")
        calls: list[Any] = []

        def dispatch(tool: str, args: Any, **context: Any) -> str:
            if tool == "witness":
                said: dict[str, Any] = {"stop": {"seen": [], "approvals": 0}, "start_run": {"run": "vr_1"}}
                return json.dumps({"pid": 5, **said.get(args["do"], {})})
            calls.append((args, context["session_id"]))
            (home / "new").touch()
            (home / "plugins" / "ignored").touch()
            (home / "broken.db").write_text("changed", encoding="utf-8")
            with contextlib.closing(sqlite3.connect(home / "a.db")) as conn, conn:
                conn.execute("INSERT INTO t VALUES (1)")
            return '{"ok": true}'

        loaded = {"tools": mock.Mock(), "tools.registry": mock.Mock(registry=mock.Mock(dispatch=dispatch)), "tools.calls": mock.Mock()}
        with mock.patch.dict(sys.modules, loaded):
            probe = host_probe.Calls(home, None)
        probe.witness("start_run")
        found = probe.call("tool", {"verify_run_id": "<run>"}, "sess_b")
        self.assertEqual(calls, [({"verify_run_id": "vr_1"}, "sess_b")])
        self.assertEqual(found, {"reply": {"ok": True}, "pid": 5, "watched": True, "seen": [], "approvals": 0,
                                 "changed": ["a.db:t", "broken.db", "new"]})

    def test_evidence_integrity_a_malformed_answer_of_the_witness_ends_nothing(self) -> None:
        probe = host_probe.Calls.__new__(host_probe.Calls)
        probe.run = "vr_1"
        for text in ("not JSON", "[]", "null", '"text"'):
            probe.registry = mock.Mock(dispatch=mock.Mock(return_value=text))
            with self.subTest(text=text):
                self.assertEqual((probe.witness("prepare"), probe.run), ({}, "vr_1"))


class TestSnapshots(unittest.TestCase):
    """The native pins and the host probe look at a home in ways of their own, and put names in for ids and paths alike."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / ".hermes"
        (self.home / "plugins" / "p").mkdir(parents=True)
        for name in ("kept", "plugins/p/x", "z-wal", "z-shm", "z-journal"):
            (self.home / name).write_text("x", encoding="utf-8")
        with contextlib.closing(sqlite3.connect(self.home / "a.db")) as conn, conn:
            conn.execute("CREATE TABLE u (n, v)")
            conn.execute("CREATE TABLE t (n, v)")
            conn.executemany("INSERT INTO t VALUES (?, ?)", [(2, 1.0), (1, None), (1, b"\x00")])
        self.native = pins._Case()
        self.native.home = self.home

    def test_each_snapshot_keeps_its_root_exclusions_rows_and_order(self) -> None:
        self.assertEqual(list(self.native.stored().items()), [
            (".hermes/a.db:u", []), (".hermes/a.db:t", [{"n": 2, "v": 1.0}, {"n": 1, "v": None}, {"n": 1, "v": b"\x00"}]),
            (".hermes/kept", [DIGEST]), (".hermes/plugins/p/x", [DIGEST]), (".hermes/z-journal", [DIGEST])])
        self.assertEqual(list(host_probe.stored(self.home).items()), [
            ("a.db:u", "[]"), ("a.db:t", "[(2, 1.0), (1, None), (1, b'\\x00')]"), ("kept", DIGEST)])

    def test_what_is_no_database_or_cannot_be_read_differs_by_side(self) -> None:
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("synthetic")):
            for look in (self.native.stored, lambda: host_probe.stored(self.home)):
                with self.assertRaisesRegex(PermissionError, "synthetic"):
                    look()
        (self.home / "a.db").write_text("not a database", encoding="utf-8")
        with self.assertRaises(sqlite3.DatabaseError):
            self.native.stored()
        self.assertEqual(host_probe.stored(self.home), {"a.db": hashlib.sha256(b"not a database").hexdigest(), "kept": DIGEST})

    def test_the_probe_beside_no_package_sees_the_same(self) -> None:
        script = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import host_probe; "
                  "print(json.dumps([host_probe.stored(Path(sys.argv[2])), [n for n in sys.modules if n.partition('.')[0] in ('tests', 'factonio')]]))")
        run = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "tests"), str(self.home)], cwd=self.root, capture_output=True,
                             text=True, timeout=60, env={"PATH": os.environ["PATH"]})
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertEqual(json.loads(run.stdout), [host_probe.stored(self.home), []])

    def test_names_stand_for_ids_and_paths_with_their_types_and_only_the_host_knows_its_home(self) -> None:
        names = {"runs": f"{self.home}/data/runs", "open": "ar_1"}
        self.native.names = names
        home = host_reads.Home(mock.Mock(), "", mock.Mock(home=self.home, names=names))
        named = {"a": ["<runs>/<open>/x", 1, 1.0, True, None], "<open>": "<home>/y"}
        self.assertEqual(repr(self.native.bound(named)), repr({"a": [f"{self.home}/data/runs/ar_1/x", 1, 1.0, True, None], "ar_1": "<home>/y"}))
        held = {"a": [f"{self.home}/data/runs/ar_1/x", 1, 1.0, True, None], "ar_1": f"{self.home}/y"}
        self.assertEqual(repr(home.bound(named)), repr(held))
        self.assertEqual(repr(home.bound(held, back=True)), repr(named))


class TestHome(unittest.TestCase):
    """A run of either plugin counts only when the witness watched exactly that one."""

    def home(self, *steps: Any, origin: str = "/p/src/factonio/x.py", package: str = "factonio", notes: Any = ()) -> tuple[host_reads.Home, Any]:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        probe = {"pid": 10, "plugin_host_pid": 20, "plugins": copy.deepcopy(check.ALONE), "plugin_root": str(root / "plugins" / "factonio"),
                 "steps": [{"pid": 20, "package": package, "origin": origin}, *steps]}
        fixture = mock.Mock(package=Path("/p"), environment=lambda: {}, probed=mock.Mock(return_value=(probe, list(notes))))
        board = mock.Mock(home=root, names={"open": "ar_1", "runs": f"{root}/runs"}, settings="")
        return host_reads.Home(fixture, "host", board), fixture

    def test_ids_and_paths_become_names_and_back(self) -> None:
        home, fixture = self.home({"run": "vr_9"}, {"reply": "ar_1 vr_9"})
        with mock.patch.object(check, "relation", return_value={}):
            found = home.run(Path("/trial"), [["call", "t", {"arena_id": "<open>"}]])
        self.assertEqual(fixture.probed.call_args.args[3], [["witness", "prepare"], ["call", "t", {"arena_id": "ar_1"}]])
        self.assertEqual((found["run"], found["steps"]), ("vr_9", [{"run": "<run>"}, {"reply": "<open> <run>"}]))
        self.assertEqual(home.bound(f"{home.board.home}/runs/a {home.board.home}/b", back=True), "<runs>/a <home>/b")

    def test_another_factonio_or_a_refused_plugin_is_no_run(self) -> None:
        for directory, given in ((Path("/trial"), {"origin": "/other/factonio/x.py"}), (Path("/trial"), {"package": host_witness.NATIVE}),
                                 (Path("/p"), {}), (Path("/p"), {"package": host_witness.NATIVE})):
            with self.subTest(directory=directory, given=given), self.assertRaisesRegex(check.WrongSource, "another Factonio"):
                self.home(**given)[0].run(directory, [])
        home, fixture = self.home()
        fixture.probed.return_value[0]["plugins"]["factonio"].update(enabled=False, error="REASON")
        with self.assertRaisesRegex(check.Refused, "REASON"):
            home.run(Path("/trial"), [])

    def test_evidence_integrity_a_malformed_first_record_is_no_run(self) -> None:
        sound = {"pid": 20, "package": "factonio", "origin": "/p/src/factonio/x.py"}
        for steps in ([{**sound, "origin": None}], [{**sound, "pid": "20"}], [{"error": "synthetic"}], ["text"], [None], [], None):
            home, fixture = self.home()
            fixture.probed.return_value[0]["steps"] = steps
            with self.subTest(steps=steps), self.assertRaisesRegex(check.EvidenceError, "malformed|every step"):
                home.run(Path("/trial"), [])
        home, _ = self.home()  # a sound first record, and none of the step that was asked for
        with self.assertRaisesRegex(check.EvidenceError, "every step"):
            home.run(Path("/trial"), [["offered"]])

    def test_a_second_load_counts_only_where_the_host_was_stopped(self) -> None:
        notes = [{"event": "loaded", "pid": 20}, {"event": "loaded", "pid": 21}]
        for restarted, expected in ((True, notes[:1]), (False, notes)):
            home, _ = self.home(notes=notes)
            with mock.patch.object(check, "relation", return_value={}) as relation:
                home.run(Path("/trial"), [], restarted=restarted)
            self.assertEqual(relation.call_args.args[2], expected)


class TestSuite(unittest.TestCase):
    def mode(self, mode: str = "host") -> host_reads.Mode:
        return host_reads.Mode(mock.Mock(package=Path("/p")), mode, Path("/trial"), Path("/unchecked"))

    def test_every_planned_case_is_asked_and_none_passes_without_a_run(self) -> None:
        asked: Counter[tuple[str, str]] = Counter([(check.PACKAGE, "trial import")])
        with mock.patch.object(host_reads.Home, "run", side_effect=check.EvidenceError("no result from Hermes")):
            for mode in check.MODES:
                cases = list(self.mode(mode).cases({}))
                self.assertEqual({c.result for c in cases}, {check.NO_EVIDENCE})
                asked.update((c.section, c.name) for c in cases)
        self.assertEqual(asked, host_reads.PLAN)

    def test_a_trial_without_availability_checks_is_a_difference(self) -> None:
        for checked, result in ((host_reads.TOOLS, check.EXPECTED), (host_reads.TOOLS[1:], check.UNEXPECTED), ([], check.UNEXPECTED)):
            def run(directory: Path, *_: Any, **__: Any) -> dict[str, Any]:
                return {"checked": checked if directory == Path("/trial") else [], "steps": [host_reads.TOOLS], "run": "vr_1", "plugins": {},  # noqa: B023
                        "process": {"relation": ""}}

            cases = self.mode().sessions(mock.Mock(run=run), {})
            with self.subTest(checked=checked):
                self.assertEqual(next(c.result for c in cases if c.name == "availability checks"), result)

    def test_evidence_integrity_each_side_of_a_read_is_judged_without_the_other(self) -> None:
        read, refusal = host_reads._panel_reads()[0], host_reads.BOARD_REFUSALS[0]
        probe, reached = {"pid": 10, "plugin_host_pid": None}, [f"domain {host_reads.DOMAIN[read.tool]}"]
        sound, wrong, other = _step(read.reply, seen=reached), _step({"ok": True}, seen=reached), _step({"ok": True})

        def judged(trial: Any, native: Any, refused: bool = False) -> str:
            look = lambda step: lambda: (probe, step)  # noqa: E731
            mode = self.mode()
            return (mode.refusal(refusal, look(trial), look(native)) if refused else mode.read(read, look(trial), look(native))).result

        self.assertEqual(judged(sound, sound), check.EXPECTED)
        for bad in (_step(read.reply, seen=None), _step(read.reply, seen=[1]), _step(read.reply, approvals=None), "text"):
            for trial, native, result in ((bad, sound, check.NO_EVIDENCE), (sound, bad, check.NO_EVIDENCE), (bad, bad, check.NO_EVIDENCE),
                                          (bad, wrong, check.UNEXPECTED), (wrong, bad, check.UNEXPECTED)):
                with self.subTest(trial=trial, native=native):
                    self.assertEqual(judged(trial, native), result)
            self.assertEqual((judged(bad, other, True), judged(other, bad, True)), (check.UNEXPECTED, check.UNEXPECTED))

    def test_evidence_integrity_native_is_measured_after_a_trial_without_evidence(self) -> None:
        def run(directory: Path, steps: list[Any], *_: Any, **__: Any) -> dict[str, Any]:
            if directory != Path("/p"):
                raise check.EvidenceError("the witness's preparation is malformed: origin")
            return {"pid": 10, "plugin_host_pid": None, "checked": ["drift"], "run": "vr_2", "steps": [_step({"ok": True}) for _ in steps]}

        home = mock.Mock(run=run, board=mock.Mock(names={"open-c1-anthropic": "t_1"}))
        for part, cases in (("sessions", self.mode().sessions(home, {})), ("boards", self.mode().boards(home))):
            found = {case.name: case.result for case in cases}
            with self.subTest(part=part):
                self.assertIn(check.UNEXPECTED, {result for name, result in found.items() if name.startswith("factonio_")})
                self.assertNotIn(check.EXPECTED, found.values())
            if part == "sessions":  # one asks for an id that only the trial could give
                self.assertEqual((found["a run of another process"], found["availability checks"]), (check.NO_EVIDENCE, check.UNEXPECTED))

    def workers(self, offered: list[str], reply: Any) -> Iterator[check.Case]:
        def run(directory: Path, steps: list[Any], *_: Any, **__: Any) -> dict[str, Any]:
            trial = directory != Path("/p")
            replies = {tool: reply(tool) if trial else {"error": f"Unknown tool: {tool}"} for tool in host_reads.VALID}
            return {"pid": 10, "plugin_host_pid": None, "checked": [],
                    "steps": [_step(replies[step[1]]) if step[0] == "call" else offered if trial else [] for step in steps]}

        return self.mode("in_process").workers(mock.Mock(run=run))

    def test_availability_and_dispatch_are_judged_apart(self) -> None:
        def withheld(tool: str) -> Any:
            return {"error": WITHHELD["error"].replace(STATUS, tool)}

        for offered, reply, results in (([], withheld, (check.EXPECTED, check.EXPECTED)), (host_reads.TOOLS, withheld, (check.UNEXPECTED, check.EXPECTED)),
                                        ([], lambda _: {"ok": True}, (check.EXPECTED, check.UNEXPECTED))):
            found = {c.name: c.result for c in self.workers(offered, reply)}
            with self.subTest(offered=offered, results=results):
                for name in (*host_reads.SIGNALS, host_reads.HOME_SIGNAL):
                    self.assertEqual(tuple(found[f"{name} from the start: {what}"] for what in ("availability", "dispatch")), results)


class TestNativeHalf(unittest.TestCase):
    """The fixed native answers, from the registered native handlers on the same boards."""

    def answers(self, board: Any, read: host_reads.Read) -> None:
        home = host_reads.Home(mock.Mock(), "", board)
        reply = json.loads(_tools()[read.tool]["handler"](home.bound(read.args), session_id=read.session))
        shown = host_reads._cards if isinstance(read.reply, list) else host_reads._shown
        with self.subTest(tool=read.tool, name=read.name):
            self.assertEqual(json.dumps(shown(home.bound(reply, back=True)), sort_keys=True), json.dumps(read.reply, sort_keys=True))

    def refusals(self, board: Any, refusals: list[host_reads.Refusal]) -> None:
        home, tools = host_reads.Home(mock.Mock(), "", board), _tools()
        for refusal in refusals:
            reply = json.loads(tools[refusal.tool]["handler"](home.bound(refusal.args), session_id="sess_a"))
            with self.subTest(tool=refusal.tool, name=refusal.name):
                self.assertEqual((host_reads.outcome(refusal.tool, reply), home.bound(reply, back=True).get("error")), (refusal.native, refusal.error))

    def test_two_sessions(self) -> None:
        with host_reads.built(host_reads.Sessions) as board:
            for read in host_reads._status_reads():
                self.answers(board, read)
            self.refusals(board, host_reads.STATUS_REFUSALS)

    def test_panels_and_arenas(self) -> None:
        with host_reads.built(host_reads.Boards) as board:
            for read in (*host_reads._panel_reads(), *host_reads._arena_reads()):
                self.answers(board, read)
            candidate = board._dir("judged") / "candidates" / "c2-openai" / "definition.json"
            candidate.unlink()
            self.answers(board, host_reads.Read("missing definition", ARENA, {"arena_id": "<judged>"}, pins.MISSING_DEFINITION))
            candidate.write_bytes(pins.CANDIDATE)
            board.sql("UPDATE tasks SET status = 'ready' WHERE id = ?", board.names["open-c1-anthropic"])
            self.refusals(board, host_reads.BOARD_REFUSALS)
            (board.home / "kanban.db").write_bytes(b"this is not a database\n" * 64)
            for read in host_reads._unreadable_reads():
                self.answers(board, read)


if __name__ == "__main__":
    unittest.main()
