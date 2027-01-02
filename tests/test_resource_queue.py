"""Host resource pools (`harness.resource_queue`) and their shared slots (`harness.runtime_parts.resource_slots`)."""

from __future__ import annotations

import fcntl
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

from factonio.harness import resource_policy as rp
from factonio.harness import resource_queue as rq
from factonio.harness.resource_queue import ResourceError, ResourceRequest, Ticket, Waiter
from factonio.harness.runtime_parts import resource_slots as rs
from factonio.harness.schema_parts.resource_request import parse_request


class TestQueueCore(unittest.TestCase):
    """Pure decisions; the `mutation-core` hook reruns this class once per mutant."""

    def test_policy_request_accepts_only_exact_names_and_counts(self) -> None:
        for name, slots in (("a", 1), ("fixed_port", 4096), ("b" * 48, 2), ("a0_", 1)):
            self.assertEqual(ResourceRequest(name, slots).slots, slots)
        for bad in ("", " ", "A", "0a", "_a", "a-b", "a ", "a\n", "a\0", "é", "b" * 49, None, 1, b"a", ["a"]):
            with self.subTest(name=bad), self.assertRaisesRegex(ResourceError, "resource name must match"):
                ResourceRequest(bad, 1)  # type: ignore[arg-type]
        for count in (0, -1, 4097, True, 1.0, "1", None, float("nan"), float("inf")):
            with self.subTest(slots=count), self.assertRaisesRegex(ResourceError, "from 1 through 4096"):
                ResourceRequest("a", count)  # type: ignore[arg-type]

    def test_policy_request_declaration_has_exactly_its_two_fields(self) -> None:
        self.assertEqual(parse_request({"slots": 2, "name": "a"}), ResourceRequest("a", 2))
        for bad in (None, ["name", "slots"], "a", {}, {"name": "a"}, {"name": "a", "slots": 1, "capacity": 2}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ResourceError, "exactly `name` and `slots`"):
                parse_request(bad)

    def test_policy_document_is_strict(self) -> None:
        self.assertEqual(rq.parse_policy(b'{"browser":2,"fixed_port":1,"big":4096}'),
                         {"browser": 2, "fixed_port": 1, "big": 4096})
        self.assertEqual(rq.parse_policy(b"{}"), {})
        for raw in (b"", b"[]", b"null", b"2", b"{", b'{"a":1,"a":1}', b'{"a":0}', b'{"a":4097}', b'{"a":true}',
                    b'{"a":1.0}', b'{"a":"1"}', b'{"a":null}', b'{"a":NaN}', b'{"A":1}', b'{"a":1,"b c":1}',
                    b'{"a":{"capacity":1}}', b"\xff", b"\xef\xbb\xbf{}", b"[" * 100_000, b'{"a":' + b"9" * 5000 + b"}"):
            with self.subTest(raw=raw[:30]), self.assertRaises(ResourceError):
                rq.parse_policy(raw)

    def test_policy_refuses_unknown_and_impossible_requests(self) -> None:
        self.assertEqual(rq.required_capacity({"browser": 2}, ResourceRequest("browser", 2)), 2)
        with self.assertRaisesRegex(ResourceError, "not defined"):
            rq.required_capacity({"browser": 2}, ResourceRequest("gpu", 1))
        with self.assertRaisesRegex(ResourceError, "3 slots requested but this host provides 2"):
            rq.required_capacity({"browser": 2}, ResourceRequest("browser", 3))

    def test_fifo_large_head_holds_back_a_smaller_request_that_would_fit(self) -> None:
        state = rq.pool_state("browser", 4, [Ticket(1, 2, (0, 1)), Ticket(4, 3), Ticket(5, 1)])
        self.assertEqual((state.in_use, state.head_grant), (2, ()))
        self.assertEqual(state.waiting, (Waiter(4, 3, "capacity"), Waiter(5, 1, "fifo")))

    def test_every_admitted_request_is_listed_with_its_slots_in_admission_order(self) -> None:
        tickets = [Ticket(1, 1, (4,)), Ticket(2, 2, (0, 1)), Ticket(6, 1, (2,)), Ticket(7, 2)]
        self.assertEqual(rq.pool_state("browser", 5, tickets).holders, (1, 2, 1))
        self.assertEqual(rq.pool_state("browser", 5, tickets[3:]).holders, ())

    def test_fifo_head_takes_the_lowest_free_slots(self) -> None:
        state = rq.pool_state("browser", 5, [Ticket(1, 1, (1,)), Ticket(2, 1, (3,)), Ticket(3, 2), Ticket(4, 1)])
        self.assertEqual(state.head_grant, (0, 2))
        self.assertEqual(state.waiting, (Waiter(3, 2, "ready"), Waiter(4, 1, "fifo")))
        self.assertEqual(rq.pool_state("browser", 2, [Ticket(1, 2)]).head_grant, (0, 1))
        idle = rq.pool_state("browser", 2, [])
        self.assertEqual((idle.in_use, idle.waiting, idle.head_grant), (0, (), ()))

    def test_inconsistent_tickets_are_refused(self) -> None:
        cases = {
            "granted twice": [Ticket(1, 1, (0,)), Ticket(2, 2, (0, 1))],
            "granted twice ": [Ticket(1, 2, (1, 1))],
            "malformed": [Ticket(1, 2, (0,))],
            "malformed ": [Ticket(1, 1, (-1,))],
            "malformed  ": [Ticket(1, 1, (True,))],
            "lowered below slots": [Ticket(1, 1, (2,))],
            "lowered below a waiting": [Ticket(1, 3)],
            "out of order": [Ticket(1, 1), Ticket(2, 1, (0,))],
        }
        for text, tickets in cases.items():
            with self.subTest(text), self.assertRaisesRegex(ResourceError, text.strip()):
                rq.pool_state("browser", 2, tickets)

    def test_ticket_records_round_trip_and_reject_other_shapes(self) -> None:
        for ticket in (Ticket(7, 2), Ticket(7, 2, (0, 3))):
            self.assertEqual(rq.decode_ticket(7, rq.encode_ticket(ticket)), ticket)
        for record in ({}, {"slots": 1}, {"slots": 0, "granted": []}, {"slots": 1, "granted": None},
                       {"slots": 1, "granted": [], "x": 1}):
            with self.subTest(record=record), self.assertRaisesRegex(ResourceError, "malformed"):
                rq.decode_ticket(1, json.dumps(record).encode())

    def test_policy_snapshot_lists_every_pool_by_name(self) -> None:
        states = rq.pool_states({"b": 1, "a": 2}, {"b": [Ticket(1, 1, (0,))]})
        self.assertEqual([(s.name, s.capacity, s.in_use) for s in states], [("a", 2, 0), ("b", 1, 1)])
        self.assertEqual(rq.pool_states(None, {"b": []}), ())
        for policy in (None, {"a": 1}):
            with self.assertRaisesRegex(ResourceError, "no longer defines"):
                rq.pool_states(policy, {"b": [Ticket(1, 1)]})

    def test_fifo_and_slot_conservation_over_random_sequences(self) -> None:
        rng = random.Random(475)
        for _ in range(60):
            capacity, seq = rng.randint(1, 6), 0
            live: list[Ticket] = []
            admitted: list[int] = []
            for _ in range(40):
                if live and rng.random() < 0.45:
                    live.remove(rng.choice(live))  # a release, a withdrawal or a death
                else:
                    seq += 1
                    live.append(Ticket(seq, rng.randint(1, capacity)))
                while (state := rq.pool_state("p", capacity, live)).head_grant:
                    head = next(i for i, t in enumerate(live) if not t.granted)
                    live[head] = Ticket(live[head].seq, live[head].slots, state.head_grant)
                    admitted.append(live[head].seq)
                used = [n for t in live for n in t.granted]
                self.assertEqual((len(used), len(set(used))), (state.in_use, state.in_use))
                self.assertTrue(set(used) <= set(range(capacity)))
                if state.waiting:
                    self.assertGreater(state.waiting[0].slots, capacity - state.in_use)
            self.assertEqual(admitted, sorted(admitted))


class TestReplacementCore(unittest.TestCase):
    """Pure decisions on replacing the pools; the `mutation-core` hook reruns this class once per mutant."""

    KEY = b"k" * 32
    POOLS = {"browser": 4, "gpu": 1}

    def body(self, *rows: Any, **fields: Any) -> dict[str, Any]:
        return {"revision": "r", "resources": list(rows), "confirmed": False, **fields}

    def request(self, pools: dict[str, int], preview: Any = None, revision: Any = None) -> rp.Replacement:
        return rp.Replacement(revision or rp.revision_of(self.POOLS), pools, preview)

    def check(self, request: rp.Replacement, tickets: Any = None, current: Any = POOLS, key: bytes = KEY) -> None:
        rp.check_replacement(request, current, tickets or {}, key)

    def test_the_revision_names_the_configured_list_only(self) -> None:
        self.assertEqual(rp.revision_of({"a": 1, "b": 2}), rp.revision_of({"b": 2, "a": 1}))
        self.assertEqual(rp.revision_of(None), rp.revision_of({}))
        self.assertEqual(len({rp.revision_of(p) for p in ({}, {"a": 1}, {"a": 2}, {"b": 1}, {"a": 1, "b": 1})}), 5)
        self.assertEqual(rp.encode_policy({"b": 2, "a": 1}), b'{"a":1,"b":2}')

    def test_both_steps_parse_to_the_exact_pools(self) -> None:
        rows = ({"name": "gpu", "capacity": 4096}, {"capacity": 1, "name": "a" * 48})
        self.assertEqual(rp.parse_replacement(self.body(*rows), 1000), rp.Replacement("r", {"gpu": 4096, "a" * 48: 1}, None))
        self.assertEqual(rp.parse_replacement(self.body(confirmed=True, preview="p"), 2), rp.Replacement("r", {}, "p"))

    def test_malformed_requests_name_the_row_and_field_and_never_the_value(self) -> None:
        ok = {"name": "gpu", "capacity": 1}
        whole = [None, [], "x", b"{}", {}, self.body(confirmed=1), self.body(confirmed="false"), self.body(confirmed=None)]
        exact = [self.body(extra=1), self.body(preview="p"), self.body(preview=None), self.body(confirmed=True),
                 {"resources": [], "confirmed": False}, {"revision": "r", "confirmed": False}]
        cases: list[tuple[str, Any]] = [
            *(("whose confirmed is true or false", b) for b in whole), *(("send exactly revision", b) for b in exact),
            *(("^revision must be", self.body(revision=v)) for v in ("", " ", None, 1)),
            *(("^preview must be", self.body(confirmed=True, preview=v)) for v in ("", " ", None, True)),
            *(("^resources must be a list", self.body(resources=v)) for v in (None, {}, "s3cret")),
            *((r"^resources\[1\] must have exactly name and capacity", self.body(ok, v))
              for v in (None, [], {"name": "s3cret"}, {**ok, "s3cret": 1})),
            *((r"^resources\[1\]\.name is invalid", self.body(ok, {"name": v, "capacity": 1}))
              for v in ("", "S3cret", "s3cret ", "s3cret\n", "s3cret\0", "s3cret-x", "a" * 49, "é", None, 1, ["a"])),
            *((r"^resources\[1\]\.capacity is invalid", self.body(ok, {"name": "a", "capacity": v}))
              for v in (0, -1, 4097, True, 1.0, "1", None, float("nan"), float("inf"), 10**400)),
            (r"^resources\[1\]\.name repeats", self.body(ok, ok)),
            (r"^resources\[1\]\.name is invalid", self.body(ok, {"name": "holdout/x", "capacity": 1})),
        ]
        for message, body in cases:
            with self.subTest(message, body=repr(body)[:60]), self.assertRaisesRegex(rp.InvalidReplacement, message) as caught:
                rp.parse_replacement(body, 1000)
            self.assertNotIn("s3cret", str(caught.exception))

    def test_a_list_the_reader_could_not_load_is_refused_at_its_exact_stored_size(self) -> None:
        body, size = self.body({"name": "a", "capacity": 1}), len(b'{"a":1}')
        self.assertEqual(rp.parse_replacement(body, size).pools, {"a": 1})
        with self.assertRaisesRegex(rp.InvalidReplacement, "too large"):
            rp.parse_replacement(body, size - 1)

    def test_only_the_proof_of_these_pools_over_this_revision_confirms(self) -> None:
        proposed = {"browser": 2}
        proof = rp.preview_proof(self.KEY, self.request(proposed))
        self.check(self.request(proposed))
        self.check(self.request(proposed, proof))
        for label, request in {
                "other pools": self.request({"browser": 3}, proof), "invented": self.request(proposed, "0" * 64),
                "not ascii": self.request(proposed, "\ud800é"),
                "other base": self.request(proposed, rp.preview_proof(self.KEY, self.request(proposed, revision="r")))}.items():
            with self.subTest(label), self.assertRaisesRegex(rp.ReplacementConflict, "preview does not match"):
                self.check(request)
        with self.assertRaisesRegex(rp.ReplacementConflict, "preview does not match"):
            self.check(self.request(proposed, proof), key=b"other")

    def test_a_stale_revision_conflicts_at_both_steps(self) -> None:
        stale = self.request({}, revision=rp.revision_of({"browser": 4}))
        proven = rp.Replacement(stale.revision, {}, rp.preview_proof(self.KEY, stale))
        for request in (stale, proven, self.request({}, revision="\ud800")):
            with self.assertRaisesRegex(rp.ReplacementConflict, "changed since"):
                self.check(request)
        self.check(self.request({"a": 1}, revision=rp.revision_of({})), current=None)

    def test_a_pool_with_live_requests_is_never_lowered_or_removed(self) -> None:
        for ticket in (Ticket(1, 1, (0,)), Ticket(1, 1)):
            live = {"browser": [ticket], "gpu": []}
            for pools in ({"gpu": 1}, {"browser": 3, "gpu": 1}):
                with self.subTest(ticket=ticket, pools=pools), self.assertRaisesRegex(
                        rp.ReplacementConflict, "Pool browser has active or waiting"):
                    self.check(self.request(pools), live)
            for allowed in ({"browser": 4}, {"browser": 5, "gpu": 2}, {"browser": 4, "new": 1}):
                self.check(self.request(allowed), live)

    def test_unusable_state_is_not_a_conflict(self) -> None:
        with self.assertRaisesRegex(ResourceError, "no longer defines"):
            self.check(self.request({}), {"lost": [Ticket(1, 1)]})
        with self.assertRaisesRegex(ResourceError, "reserved word"):
            self.check(self.request({}), current={"a": 1, "holdout/x": 1})
        with self.assertRaises(rp.ReplacementConflict):
            self.check(self.request({}), current={"a": 1, "holdout": 1})


BOUND = 30.0  # seconds a child may take to report or stop, or to be reaped in cleanup

CLIENT = """import sys
from factonio.harness.resource_queue import ResourceRequest
from factonio.harness.runtime_parts.resource_slots import POLL_SECONDS, enqueue
import time
lease = enqueue(ResourceRequest(sys.argv[1], int(sys.argv[2])))
print("queued", flush=True)
while not lease.poll():
    time.sleep(POLL_SECONDS)
print(*lease.granted, flush=True)
sys.stdin.read()
"""

# A live request that never polls, so no signal can find it holding the queue lock.
PARKED = """import sys
from factonio.harness.resource_queue import ResourceRequest
from factonio.harness.runtime_parts.resource_slots import enqueue
lease = enqueue(ResourceRequest(sys.argv[1], int(sys.argv[2])))
print("queued", flush=True)
sys.stdin.read()
"""

RACER = """import os, sys
from pathlib import Path
from factonio.harness.resource_queue import ResourceRequest
from factonio.harness.runtime_parts.resource_slots import resource_slots
held = Path(sys.argv[1])
for i in range(int(sys.argv[2])):
    with resource_slots(ResourceRequest("browser", 1 + i % 2)) as lease:
        for n in lease.granted:
            os.close(os.open(held / str(n), os.O_CREAT | os.O_EXCL))
        for n in lease.granted:
            (held / str(n)).unlink()
print("done")
"""


class TestHostSlots(unittest.TestCase):
    """Real files, locks and processes under one disposable root home."""

    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home())
        self.data = self.home / "plugin-data" / "factonio"
        self.data.mkdir(parents=True, exist_ok=True)
        self.policy(browser=2, fixed_port=1)

    def policy(self, **pools: int) -> Path:
        path = self.data / "resources.json"
        path.write_text(json.dumps(pools), encoding="utf-8")
        path.chmod(0o600)
        return path

    def enqueue(self, slots: int, name: str = "browser") -> rs.ResourceLease:
        lease = rs.enqueue(ResourceRequest(name, slots))
        self.addCleanup(lease.close)
        return lease

    def spawn(self, script: str, *argv: str, home: Path | None = None) -> subprocess.Popen[str]:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT / "src"), *filter(None, sys.path)]),
               "HERMES_HOME": str(home or self.home)}
        proc = subprocess.Popen([sys.executable, "-c", script, *argv], env=env, text=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE)
        self.addCleanup(proc.communicate, timeout=BOUND)
        self.addCleanup(proc.kill)
        return proc

    @contextmanager
    def killed_when_late(self, proc: subprocess.Popen[str]) -> Iterator[None]:
        """Bound a blocking wait on ``proc``: its death ends the wait."""
        timer = threading.Timer(BOUND, proc.kill)
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    def line(self, proc: subprocess.Popen[str]) -> str:
        assert proc.stdout is not None
        with self.killed_when_late(proc):
            text = proc.stdout.readline()
        if not text.endswith("\n"):
            self.fail(f"child ended without a full line: {text!r}, exit {proc.wait(30)}")
        return text.strip()

    def suspend(self, proc: subprocess.Popen[str]) -> None:
        """Stop ``proc`` and return only once the kernel reports it stopped."""
        os.kill(proc.pid, signal.SIGSTOP)
        with self.killed_when_late(proc):
            _, status = os.waitpid(proc.pid, os.WUNTRACED)
        if not os.WIFSTOPPED(status):
            proc.returncode = os.waitstatus_to_exitcode(status)  # reaped here, so Popen cannot learn it
            self.fail(f"child ended instead of stopping: exit {proc.returncode}")
        self.assertEqual(os.WSTOPSIG(status), signal.SIGSTOP)

    def pool(self, name: str = "browser") -> rq.PoolState:
        return next(s for s in rs.read_pools() if s.name == name)

    def test_fifo_grants_in_enqueue_order_whoever_polls_first(self) -> None:
        self.policy(browser=4)
        first, big, small = self.enqueue(2), self.enqueue(3), self.enqueue(1)
        self.assertEqual((small.poll(), big.poll(), first.poll()), ((), (), (0, 1)))
        self.assertEqual((small.poll(), big.poll()), ((), ()))
        self.assertEqual([(w.slots, w.reason) for w in self.pool().waiting], [(3, "capacity"), (1, "fifo")])
        first.close()
        self.assertEqual((small.poll(), big.poll(), small.poll()), ((), (0, 1, 2), (3,)))

    def test_fifo_race_between_processes_never_shares_a_slot(self) -> None:
        held = self.home / "held"
        held.mkdir()
        self.policy(browser=3)
        racers = [self.spawn(RACER, str(held), "8") for _ in range(5)]
        for proc in racers:
            self.assertEqual((proc.communicate(timeout=120)[0].strip(), proc.returncode), ("done", 0))
        self.assertEqual((self.pool().in_use, self.pool().waiting), (0, ()))

    def test_isolation_worker_profiles_share_the_root_and_roots_are_independent(self) -> None:
        profile = self.home / "profiles" / "worker"
        profile.mkdir(parents=True)
        self.assertEqual(self.enqueue(1).poll(), (0,))
        worker = self.spawn(CLIENT, "browser", "1", home=profile)
        self.assertEqual((self.line(worker), self.line(worker)), ("queued", "1"))
        self.assertEqual((self.pool().in_use, self.enqueue(1).poll()), (2, ()))
        with isolated_hermes_home() as other:
            (other / "plugin-data" / "factonio").mkdir(parents=True, exist_ok=True)
            (other / "plugin-data" / "factonio" / "resources.json").write_text('{"browser":1}')
            self.assertEqual(self.enqueue(1).poll(), (0,))

    def test_isolation_a_saturated_pool_does_not_delay_another(self) -> None:
        self.assertEqual(self.enqueue(1, "fixed_port").poll(), (0,))
        self.assertEqual((self.enqueue(1, "fixed_port").poll(), self.enqueue(1).poll()), ((), (0,)))

    def test_isolation_damage_to_one_pool_leaves_another_working(self) -> None:
        self.assertEqual(self.enqueue(1).poll(), (0,))
        (self.data / "resource-queue" / "browser.1").write_text("{}")
        self.assertEqual(self.enqueue(1, "fixed_port").poll(), (0,))
        for call in (rs.read_pools, lambda: self.enqueue(1)):
            with self.assertRaisesRegex(ResourceError, "malformed"):
                call()

    def test_withdrawal_of_a_killed_waiter_and_holder_unblocks_the_queue(self) -> None:
        holder = self.spawn(CLIENT, "browser", "1")
        self.assertEqual((self.line(holder), self.line(holder)), ("queued", "0"))
        waiter = self.spawn(PARKED, "browser", "2")
        self.assertEqual(self.line(waiter), "queued")
        small = self.enqueue(1)
        self.assertEqual(small.poll(), ())
        self.suspend(waiter)  # slow is not dead
        self.assertEqual(small.poll(), ())
        waiter.kill()
        waiter.wait(30)
        self.assertEqual(small.poll(), (1,))
        last = self.enqueue(1)
        self.assertEqual(last.poll(), ())
        holder.kill()
        holder.wait(30)
        self.assertEqual(last.poll(), (0,))

    def failed_withdrawal(self, waiter_bound: float = BOUND) -> tuple[str, list[int | None]]:
        """Run the test above expecting one failure: its text and each child's exit code, once all are reaped."""
        case = TestHostSlots("test_withdrawal_of_a_killed_waiter_and_holder_unblocks_the_queue")
        spawn, children = case.spawn, []

        def tracked(*args: Any) -> subprocess.Popen[str]:
            children.append(spawn(*args))
            if len(children) == 2:
                globals()["BOUND"] = waiter_bound
            return children[-1]

        result = unittest.TestResult()
        with mock.patch.dict(globals()), mock.patch.object(case, "spawn", tracked):
            case.run(result)
        self.assertEqual((len(result.failures), result.errors), (1, []))
        for proc in children:
            with self.assertRaises(ChildProcessError):  # neither running, stopped nor a zombie
                os.waitpid(proc.pid, os.WNOHANG | os.WUNTRACED)
        return result.failures[0][1], [proc.returncode for proc in children]

    def test_a_failed_handshake_is_reported_and_leaves_no_child(self) -> None:
        killed = -signal.SIGKILL
        for script, bound, message, code in (
                ("raise SystemExit(3)", BOUND, "without a full line: '', exit 3", 3),
                ("import sys; print('ready', flush=True); sys.stdin.read()", BOUND, "'ready' != 'queued'", killed),
                ("import sys; print('queued', end='', flush=True); sys.stdin.read()", 1.0, "without a full line", killed),
                ("import sys; sys.stdin.read()", 0.1, "without a full line: '', exit -9", killed)):
            with self.subTest(script), mock.patch.dict(globals(), PARKED=script):
                failure, codes = self.failed_withdrawal(bound)
                self.assertIn(message, failure)
                self.assertEqual(codes, [killed, code])

    def test_a_failure_after_suspension_is_reported_and_leaves_no_child(self) -> None:
        with mock.patch.object(rs.ResourceLease, "poll", side_effect=[(), (9,)]) as poll:
            failure, codes = self.failed_withdrawal()
        self.assertIn("Tuples differ: (9,) != ()", failure)
        self.assertEqual((poll.call_count, codes), (2, [-signal.SIGKILL] * 2))

    def test_a_child_that_exits_is_not_taken_for_a_stopped_one(self) -> None:
        proc = self.spawn("raise SystemExit(3)")
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        with self.assertRaisesRegex(AssertionError, "instead of stopping: exit 3"):
            self.suspend(proc)

    def test_withdrawal_on_an_exception_while_waiting(self) -> None:
        self.assertEqual(self.enqueue(2).poll(), (0, 1))
        with mock.patch.object(rs.time, "sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            with rs.resource_slots(ResourceRequest("browser", 1)):
                self.fail("admitted into a full pool")
        self.assertEqual(self.pool().waiting, ())

    def test_withdrawal_drops_a_waiter_but_a_grant_lasts_while_a_duplicate_is_open(self) -> None:
        held, waiting = self.enqueue(2), self.enqueue(1)
        self.assertEqual((held.poll(), waiting.poll()), ((0, 1), ()))
        assert held.fd is not None and waiting.fd is not None
        copies = [os.dup(held.fd), os.dup(waiting.fd)]
        self.addCleanup(os.close, copies[1])
        held.close()
        waiting.close()
        self.assertEqual((self.pool().in_use, self.pool().waiting), (2, ()))
        os.close(copies[0])
        self.assertEqual(self.pool().in_use, 0)
        with self.assertRaisesRegex(ResourceError, "already released"):
            held.poll()

    def test_blocking_wait_is_admitted_after_release_without_blocking_other_changes(self) -> None:
        first = self.enqueue(2)
        first.poll()
        got: list[tuple[int, ...]] = []

        def wait() -> None:
            with rs.resource_slots(ResourceRequest("browser", 2)) as lease:
                got.append(lease.granted)

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        while not self.pool().waiting and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual((got, len(self.pool().waiting)), ([], 1))
        first.close()
        thread.join(30)
        self.assertEqual((got, self.pool().in_use), ([(0, 1)], 0))

    def test_policy_refusals_queue_nothing(self) -> None:
        path = self.data / "resources.json"
        for text in ("{", '{"browser":2,"browser":3}', '{"browser":true}', '{"fixed_port":1}', '{"browser":1}',
                     " " * (rs.MAX_STATE_BYTES + 1)):
            path.write_text(text)
            with self.subTest(text=text[:30]), self.assertRaises(ResourceError):
                self.enqueue(2)
        path.unlink()
        with self.assertRaisesRegex(ResourceError, "no resource policy"):
            self.enqueue(1)
        self.assertEqual(rs.read_pools(), ())
        self.assertFalse((self.data / "resource-queue").exists())

    def test_policy_replaced_while_a_request_waits_for_the_lock_queues_nothing(self) -> None:
        self.enqueue(1).close()
        queue, reached, outcome = self.data / "resource-queue", threading.Event(), []
        locked = rs._queue

        def announced(data: int, *, write: bool) -> Any:
            reached.set()
            return locked(data, write=write)

        def enter(slots: int) -> None:
            try:
                outcome.append(rs.enqueue(ResourceRequest("browser", slots)))
            except ResourceError as exc:
                outcome.append(str(exc))

        for pools, needle in (({"fixed_port": 1}, "not defined"), ({"browser": 1}, "2 slots requested")):
            self.policy(browser=2)
            reached.clear()
            fd = os.open(queue, os.O_RDONLY)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.subTest(needle), mock.patch.object(rs, "_queue", announced):
                thread = threading.Thread(target=enter, args=(2,))
                thread.start()
                self.assertTrue(reached.wait(30))
                self.policy(**pools)
                fcntl.flock(fd, fcntl.LOCK_UN)
                thread.join(30)
                self.assertIn(needle, str(outcome.pop()))
                self.assertEqual([p.name for p in queue.iterdir() if p.name != "browser.1"], [])
                self.assertEqual([s.waiting for s in rs.read_pools()], [()])

    def test_reading_while_the_first_request_arrives_never_mixes_two_instants(self) -> None:
        read, leases = rs._read_policy, []

        def arrives(data: int) -> Any:
            if not leases:
                leases.append(None)  # the nested reads below are the request's own
                leases.append(self.enqueue(1))
                self.policy(browser=3)
            return read(data)

        with mock.patch.object(rs, "_read_policy", arrives):
            pools = rs.read_pools()
        self.assertEqual([(s.capacity, len(s.waiting)) for s in pools], [(3, 1)])

    def test_policy_file_must_be_private_to_the_owner(self) -> None:
        path = self.data / "resources.json"
        real = self.home / "real.json"
        real.write_text('{"browser":2}')

        def replace(make: Any) -> None:
            path.unlink()
            make()

        unsafe = {"symlink": lambda: path.symlink_to(real), "hard link": lambda: os.link(real, path),
                  "fifo": lambda: os.mkfifo(path, 0o600), "group writable": lambda: self.policy(browser=2).chmod(0o620)}
        for label, make in unsafe.items():
            replace(make)
            for call in (lambda: self.enqueue(1), rs.read_pools):
                with self.subTest(label), self.assertRaises(ResourceError) as caught:
                    call()
                self.assertNotIn(str(self.home), str(caught.exception))
        replace(lambda: self.policy(browser=2).chmod(0o644))
        self.assertEqual(self.enqueue(1).poll(), (0,))

    def test_policy_change_never_renumbers_live_grants(self) -> None:
        low, high, waiting = self.enqueue(1), self.enqueue(1), self.enqueue(1)
        self.assertEqual((low.poll(), high.poll(), waiting.poll()), ((0,), (1,), ()))
        self.policy(browser=1)
        with self.assertRaisesRegex(ResourceError, "lowered below slots still in use"):
            waiting.poll()
        self.policy(fixed_port=1)
        with self.assertRaisesRegex(ResourceError, "no longer defines"):
            rs.read_pools()
        self.policy(browser=3)
        self.assertEqual((self.enqueue(1).poll(), high.granted), ((2,), (1,)))
        high.close()
        self.policy(browser=1)
        with self.assertRaisesRegex(ResourceError, "lowered below slots"):
            self.enqueue(1)

    def test_unsafe_scheduling_state_is_refused(self) -> None:
        self.assertEqual(self.enqueue(1).poll(), (0,))
        queue = self.data / "resource-queue"
        self.assertEqual((queue.stat().st_mode & 0o777, (queue / "browser.1").stat().st_mode & 0o777), (0o700, 0o600))
        outside = self.home / "outside"
        outside.write_text("keep")
        stray = queue / "browser.9"
        for label, make in {"symlink": lambda: stray.symlink_to(outside), "directory": stray.mkdir,
                            "shared": lambda: (stray.touch(), stray.chmod(0o644))}.items():
            make()
            for call in (lambda: self.enqueue(1), rs.read_pools):
                with self.subTest(label), self.assertRaises(ResourceError):
                    call()
            stray.rmdir() if label == "directory" else stray.unlink()
        (queue / "notes").touch()
        with self.assertRaisesRegex(ResourceError, "unexpected entry"):
            self.enqueue(1)
        (queue / "notes").unlink()
        queue.chmod(0o755)
        with self.assertRaisesRegex(ResourceError, "unsafe owner, type or permissions"):
            self.enqueue(1)
        queue.chmod(0o700)
        self.assertEqual((outside.read_text(), self.enqueue(1).poll()), ("keep", (1,)))

    def test_a_request_whose_state_was_replaced_is_refused(self) -> None:
        lease = self.enqueue(1)
        (self.data / "resource-queue").rename(self.home / "old")
        self.assertEqual(self.enqueue(1).poll(), (0,))
        with self.assertRaisesRegex(ResourceError, "lost this request"):
            lease.poll()
        self.assertIsNone(lease.fd)

    def test_reading_changes_nothing(self) -> None:
        self.assertEqual([(s.name, s.in_use) for s in rs.read_pools()], [("browser", 0), ("fixed_port", 0)])
        self.assertFalse((self.data / "resource-queue").exists())
        self.enqueue(1).close()
        waiting = self.enqueue(1)
        queue = self.data / "resource-queue"
        before = {p.name: (p.stat().st_ino, p.read_bytes()) for p in queue.iterdir()}
        self.assertEqual(self.pool(), self.pool())
        self.assertEqual([w.reason for w in self.pool().waiting], ["ready"])
        self.assertEqual({p.name: (p.stat().st_ino, p.read_bytes()) for p in queue.iterdir()}, before)
        self.assertEqual(waiting.poll(), (0,))


if __name__ == "__main__":
    unittest.main()
