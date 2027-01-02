"""`factonio_status` through the real Hermes Python SDK ``TestHost``, against the registered native handler.

Not named ``test_*.py``: it needs a Hermes with ``hermes_sdk`` (1.1.0), which the required CI pin lacks. Without it the
import below fails the run. Run ``python3 -B -m unittest -v tests.sdk_status``; ``-k`` takes ``session``, ``selector``,
``malformed``, ``worker`` and ``advisory``.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

from hermes_sdk import ToolError
from hermes_sdk.testing import TestHost
from hermes_sdk.tools import ArgumentError

from factonio.entrypoints.agent_tools_sdk import plugin
from factonio.foundation.vocabulary import StateUnknown
from factonio.orchestrator import verify_runs
from tests import test_status_native as native
from tests.sdk_services import trial_services
from tests.test_sdk_advisory import (  # noqa: F401  (loaded here so `-k advisory` selects them)
    TestAdvisoryCommand,
    TestOtherEvidence,
    TestReviewedBaseline,
    TestSdkFindings,
)

STATUS = "factonio_status"
DOMAIN = "factonio.orchestrator.workstream_status"
ALONE = {"ok": False, "state": "fail",
         "error": "verify_run_id is read alone: call factonio_status with no other argument."}
UNKNOWN = {"ok": False, "state": "fail", "error": verify_runs.UNKNOWN_RUN}


class _Case(unittest.TestCase):
    """The native characterization's board, Repository and stores, whose rows every test must leave alone."""

    setUp = native.TestNativeStatus.setUp
    _rows = native.TestNativeStatus._rows

    def _files(self) -> dict[str, str]:
        """Every file of the home but SQLite's transient sidecars."""
        return {str(p.relative_to(self.home)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.home.rglob("*")) if p.is_file() and p.suffix not in (".db-wal", ".db-shm")}

    def sdk(self, args: Any, session: str = "sess_a", **services: Any) -> Any:
        with TestHost(plugin, services=trial_services(session_id=session, **services)) as host:
            return host.call_tool(STATUS, args)

    def same(self, args: dict[str, Any], session: str = "sess_a") -> dict[str, Any]:
        """The SDK reply, equal to native's whole decoded reply, with neither changing a file."""
        before = self._files()
        reply = self.sdk(args, session)
        self.assertEqual(self._files(), before)
        expected = json.loads(self.handler(args, session_id=session))
        self.assertEqual(self._files(), before)
        self.assertEqual(json.dumps(reply), json.dumps(expected))  # types and key order too: 1 == True == 1.0
        return reply


class TestSessionScope(_Case):
    def test_session_reply_is_the_whole_fixed_native_reply(self) -> None:
        for args in ({}, {"all": False}, {"repo": "unknown"}):
            with self.subTest(args=args):
                reply = self.same(args)
                for host_fact in ("claude_available", "claude_bin"):
                    reply["design"].pop(host_fact, None)
                self.assertEqual(reply, native.STATUS_A)

    def test_session_scope_widens_only_by_all_or_a_named_workstream(self) -> None:
        every = ["t_b", "t_a"]
        for session, args, cards in (
                ("sess_a", {}, ["t_a"]), ("sess_b", {}, ["t_b"]), ("sess_b", {"all": False}, ["t_b"]),
                ("sess_c", {}, []), ("sess_a", {"all": True}, every), ("sess_c", {"all": True}, every),
                ("sess_a", {"workstream": "ws-b"}, ["t_b"]), ("sess_a", {"workstream": "ws-b", "all": False}, ["t_b"]),
                ("sess_a", {"workstream": "ws-b", "all": True}, ["t_b"]), ("sess_a", {"workstream": "ws-c"}, []),
                ("sess_a", {"repo": "acme-svc"}, ["t_a"]), ("sess_b", {"repo": "acme-svc", "all": False}, ["t_b"])):
            with self.subTest(session=session, args=args):
                self.assertEqual([card["id"] for card in self.same(args, session)["cards"]], cards)

    def test_session_repository_selects_only_settings(self) -> None:
        plain, chosen = self.same({}), self.same({"repo": "acme-svc"})
        self.assertEqual(chosen["models"]["build"]["model"], "gpt-x")
        self.assertEqual({**chosen, "models": None}, {**plain, "models": None})

    def test_session_blank_identity_reaches_native_as_it_is(self) -> None:
        for session in ("", "  "):
            for args in ({}, {"all": False}, {"all": True}, {"workstream": "ws-b"}):
                with self.subTest(session=session, args=args), mock.patch(DOMAIN, return_value={}) as domain:
                    self.sdk(args, session)
                    scoped = not (args.get("all") or args.get("workstream"))
                    self.assertEqual(domain.call_args.kwargs["session_id"], session if scoped else None)
                with self.subTest(session=session, args=args, reply=True):
                    self.same(args, session)
        self.assertEqual(self.same({}, "  ")["cards"], [])

    def test_session_failures_keep_the_native_envelope(self) -> None:
        for error in (StateUnknown("the board is unreadable", "ws-a"), ValueError("bad value"), RuntimeError("boom")):
            with self.subTest(error=error), mock.patch(DOMAIN, side_effect=error):
                reply = self.same({})
                self.assertEqual((reply["ok"], reply["error"]), (False, str(error)))
        with mock.patch(DOMAIN, side_effect=StateUnknown("x", "ws-a")):
            self.assertEqual(self.same({}), {"ok": False, "workstream": "ws-a", "blocked_by": "state_unknown",
                                             "error": "state_unknown: x"})


class TestRunSelector(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(verify_runs, "VERIFY_RUNS", verify_runs.VerifyRuns()))
        self.enterContext(mock.patch.object(verify_runs, "VERIFY_WAIT_S", 0.01))
        self.calls = 0

    def _started(self, outcome: Any) -> tuple[str, threading.Event]:
        """A real in-process run that ends with ``outcome`` once released."""
        released = threading.Event()
        self.addCleanup(released.set)

        def operation() -> dict[str, Any]:
            self.calls += 1
            released.wait(30)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        reply = verify_runs.VERIFY_RUNS.start(verify_runs.calling_scope(), repr(outcome), operation)
        return reply["verify_run_id"], released

    def _finish(self, released: threading.Event) -> None:
        released.set()
        for thread in threading.enumerate():
            if thread.name == verify_runs.RUN_THREAD_NAME:
                thread.join(30)

    def test_selector_alone_reads_that_run_through_its_whole_life(self) -> None:
        for outcome, finished in (
                ({"ok": True, "pr_number": 7, "lanes": [1, None]},
                 {"ok": True, "pr_number": 7, "lanes": [1, None], "state": "pass"}),
                ({"ok": False, "error": "ruff failed"}, {"ok": False, "error": "ruff failed", "state": "fail"}),
                (ValueError("no such Change"), {"ok": False, "error": "no such Change", "state": "fail"})):
            with self.subTest(outcome=outcome):
                run_id, released = self._started(outcome)
                calls = self.calls
                self.assertEqual(self.same({"verify_run_id": run_id}, "another"), verify_runs.running_reply(run_id))
                self._finish(released)
                self.assertEqual(self.same({"verify_run_id": run_id}, "another"),
                                 {**finished, "verify_run_id": run_id})
                self.assertEqual(self.calls, calls, "a read starts nothing")

    def test_selector_of_no_run_here_fails_as_native(self) -> None:
        run_id, _ = self._started({"ok": True})
        for unknown in ("vr_0", f" {run_id}", run_id.upper()):
            with self.subTest(unknown=unknown):
                self.assertEqual(self.same({"verify_run_id": unknown}), UNKNOWN)
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(self.home / "other.db")}):
            self.assertEqual(self.sdk({"verify_run_id": run_id}), UNKNOWN)

    def test_selector_beside_any_supplied_argument_fails_even_a_default(self) -> None:
        run_id, released = self._started({"ok": True})
        self._finish(released)
        for extra in ({"all": False}, {"all": True}, {"workstream": "ws-a"}, {"repo": "acme-svc"}):
            for selected in (run_id, "vr_0"):
                with self.subTest(extra=extra, selected=selected):
                    self.assertEqual(self.same({"verify_run_id": selected, **extra}), ALONE)


class TestMalformedArguments(_Case):
    def _refused(self) -> Iterator[Any]:
        for name in ("workstream", "repo", "verify_run_id"):
            yield from ({name: bad} for bad in (None, 7, 1.5, True, [], ["ws-a"], {}, "", "  ", "\t\n"))
        yield from ({"all": bad} for bad in (None, "false", "true", "", 0, 1, 0.0, [], {}))
        yield from ({name: "sess_b"} for name in ("session_id", "session", "tenant", "ctx", "plugin_ctx", "All"))
        yield from ({"verify_run_id": "vr_0", "all": None}, {"workstream": "ws-a", "extra": 1}, [], "{}", 7)

    def test_malformed_arguments_are_refused_before_any_read(self) -> None:
        with mock.patch(DOMAIN) as domain, mock.patch.object(verify_runs, "read_verify_run") as run:
            for args in self._refused():
                with self.subTest(args=args), self.assertRaises(ArgumentError):
                    self.sdk(args)
            self.assertEqual((domain.call_count, run.call_count), (0, 0))

    def test_malformed_input_is_ruled_out_by_the_declared_schema(self) -> None:
        declared, = plugin.tools
        shown, registered = declared.schema["parameters"], native._tools()[STATUS]["schema"]
        self.assertEqual((declared.name, declared.schema["description"], shown["required"], shown["additionalProperties"]),
                         (registered["name"], registered["description"], [], False))
        self.assertEqual(shown["properties"], registered["parameters"]["properties"])


class TestWorkerDenial(_Case):
    def _denied(self, env: dict[str, str], **services: Any) -> None:
        run_args = ({}, {"all": True}, {"workstream": "ws-a"}, {"verify_run_id": "vr_0"})
        with mock.patch.dict(os.environ, env), mock.patch(DOMAIN) as domain, \
                mock.patch.object(verify_runs, "read_verify_run") as run:
            with TestHost(plugin, services=trial_services(session_id="sess_a", **services)) as host:
                self.assertFalse(host.is_tool_available(STATUS))
                for args in run_args:
                    reply = host.call_tool(STATUS, args)
                    self.assertIsInstance(reply, ToolError)
                    self.assertIn("not available", reply.message)
                    self.assertEqual(dict(reply.details), {})
            self.assertEqual((domain.call_count, run.call_count), (0, 0))

    def test_worker_signals_each_hide_the_tool_and_refuse_a_direct_call(self) -> None:
        for env, services in (({"HERMES_KANBAN_TASK": "t_1"}, {}), ({"HERMES_PROFILE": "factonio"}, {}),
                              ({"HERMES_HOME": str(self.home / "profiles" / "factonio")}, {}),
                              ({}, {"profile": "factonio"}), ({}, {"process_role": "worker"})):
            with self.subTest(env=env, services=services):
                self._denied(env, **services)

    def test_worker_denial_starts_when_the_signal_appears(self) -> None:
        with TestHost(plugin, services=trial_services(session_id="sess_a")) as host:
            self.assertTrue(host.is_tool_available(STATUS))
            self.assertEqual([c["id"] for c in host.call_tool(STATUS, {})["cards"]], ["t_a"])
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_1"}):
                self.assertIsInstance(host.call_tool(STATUS, {}), ToolError)


if __name__ == "__main__":
    unittest.main()
