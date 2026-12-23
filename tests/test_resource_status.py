"""`hermes factonio resources`: live pools and waiters, read without changing the queue."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import harness_cli

from factonio.harness.resource_queue import ResourceRequest, Ticket
from factonio.harness.runtime_parts import resource_slots
from factonio.harness.runtime_parts.resource_slots import ResourceLease, enqueue

CLI = (sys.executable, "-m", "hermes_cli.main", "factonio", "resources", "--json")


def _waiting(*waiters: tuple[int, str]) -> list[dict[str, Any]]:
    return [{"slots": slots, "reason": reason} for slots, reason in waiters]


class TestResourceStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home())
        self.data = self.home / "plugin-data" / "factonio"
        self.data.mkdir(parents=True, exist_ok=True)

    def policy(self, text: str) -> Path:
        path = self.data / "resources.json"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def enqueue(self, slots: int, name: str = "browser") -> ResourceLease:
        lease = enqueue(ResourceRequest(name, slots))
        self.addCleanup(lease.close)
        return lease

    def rows(self) -> list[dict[str, Any]]:
        code, out, err = harness_cli()("resources", "--json")
        self.assertEqual((code, err), (0, ""))
        res = json.loads(out)
        self.assertEqual((set(res), res["ok"]), ({"ok", "resources"}, True))
        rows: list[dict[str, Any]] = res["resources"]
        return rows

    def state(self) -> dict[str, tuple[int, int, bytes]]:
        return {str(p.relative_to(self.data)): (p.stat().st_ino, p.stat().st_mtime_ns,
                                                p.read_bytes() if p.is_file() else b"")
                for p in self.data.rglob("*")}

    def test_waiting_requests_show_their_order_and_reason_without_changing_the_queue(self) -> None:
        self.policy('{"fixed_port":1,"browser":4}')
        holder, big, small = self.enqueue(2), self.enqueue(3), self.enqueue(1)
        self.assertEqual((holder.poll(), big.poll(), small.poll()), ((0, 1), (), ()))
        before = self.state()
        port = {"name": "fixed_port", "capacity": 1, "in_use": 0, "waiting": []}
        for _ in range(2):
            self.assertEqual(self.rows(), [
                {"name": "browser", "capacity": 4, "in_use": 2, "waiting": _waiting((3, "capacity"), (1, "fifo"))},
                port])
        self.assertEqual(harness_cli()("resources"), (0, (
            "browser: 2 of 4 slots in use, 2 waiting\n"
            "  1. 3 slots: capacity (not enough free slots)\n"
            "  2. 1 slot: fifo (behind an older request)\n"
            "fixed_port: 0 of 1 slot in use, 0 waiting\n"), ""))
        self.assertEqual(self.state(), before)

        big.close()  # withdrawn: the smaller request is next and fits, but a read never admits it
        for _ in range(2):
            self.assertEqual(self.rows()[0]["waiting"], _waiting((1, "ready")))
        self.assertIn("  1. 1 slot: ready (eligible to start)\n", harness_cli()("resources")[1])
        self.assertEqual(small.poll(), (2,))
        self.assertEqual(self.rows(), [{"name": "browser", "capacity": 4, "in_use": 3, "waiting": []}, port])

    def rows_during(self, leases: list[ResourceLease], releases: dict[tuple[int, int], tuple[int, int]]) -> Any:
        """The browser row read while the nth probe of ticket ``seq`` is followed by two releases, in order."""
        probe, probes = resource_slots._probe, dict.fromkeys(range(1, len(leases) + 1), 0)

        def interleaved(queue: int, name: str, seq: int, reap: bool) -> Optional[Ticket]:
            ticket = probe(queue, name, seq, reap)
            probes[seq] += 1
            for released in releases.get((seq, probes[seq]), ()):
                leases[released - 1].close()
            return ticket

        with patch.object(resource_slots, "_probe", interleaved):
            return self.rows()[0]

    def test_jobs_finishing_during_the_read_never_show_an_occupancy_that_never_existed(self) -> None:
        for slots, releases, occupancies in (
            ((1, 2), {(1, 1): (1, 2)}, (3, 2, 0)),
            ((1, 2, 4, 8), {(1, 1): (1, 2), (3, 2): (3, 4)}, (15, 14, 12, 8, 0)),  # the repeated read changes too
        ):
            with self.subTest(slots=slots):
                self.policy(json.dumps({"browser": sum(slots) + 1}))
                leases = [self.enqueue(n) for n in slots]
                self.assertTrue(all(lease.poll() for lease in leases))
                self.assertEqual(self.rows()[0]["in_use"], occupancies[0])
                row = self.rows_during(leases, releases)
                self.assertIn(row["in_use"], occupancies)
                self.assertEqual(row["waiting"], [])
                self.assertEqual(self.rows()[0]["in_use"], 0)

    def test_waiting_requests_and_holders_come_from_the_same_moment(self) -> None:
        self.policy('{"browser":4}')
        leases = [self.enqueue(n) for n in (4, 3, 1)]
        self.assertEqual([lease.poll() for lease in leases], [(0, 1, 2, 3), (), ()])
        row = self.rows_during(leases, {(1, 1): (1, 2)})  # the holder finishes, then the first waiter withdraws
        self.assertIn((row["in_use"], row["waiting"]), (
            (4, _waiting((3, "capacity"), (1, "fifo"))), (0, _waiting((3, "ready"), (1, "fifo"))),
            (0, _waiting((1, "ready")))))

    def test_waiting_list_is_never_clipped(self) -> None:
        self.policy('{"browser":1}')
        self.enqueue(1).poll()
        for _ in range(60):
            self.enqueue(1)
        self.assertEqual(self.rows()[0]["waiting"], _waiting((1, "capacity"), *[(1, "fifo")] * 59))
        self.assertEqual(len(harness_cli()("resources")[1].splitlines()), 61)

    def test_waiting_is_visible_to_a_worker_profile_through_the_real_command(self) -> None:
        with tempfile.TemporaryDirectory(prefix="factonio-cli-", ignore_cleanup_errors=True) as tmp:
            profile = Path(tmp) / "profiles" / "factonio"
            (profile / "plugins").mkdir(parents=True)
            (profile / "plugins" / "factonio").symlink_to(PLUGIN_ROOT)
            (profile / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG, encoding="utf-8")
            os.environ["HERMES_HOME"] = tmp  # restored by isolated_hermes_home
            self.data = Path(tmp) / "plugin-data" / "factonio"
            self.data.mkdir(parents=True)
            self.policy('{"browser":2}')
            self.assertEqual(self.enqueue(2).poll(), (0, 1))
            self.enqueue(1)
            env = {**os.environ, "HERMES_HOME": str(profile), "HERMES_KANBAN_TASK": "t_probe",
                   "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(CLI, env=env, capture_output=True, text=True, timeout=300, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"ok": True, "resources": [
                {"name": "browser", "capacity": 2, "in_use": 2, "waiting": _waiting((1, "capacity"))}]})

    def test_no_configuration_is_an_empty_list_and_creates_nothing(self) -> None:
        before = self.state()
        self.assertEqual(self.rows(), [])
        self.assertEqual(harness_cli()("resources"), (0, "No resource pools are configured on this host.\n", ""))
        self.assertEqual(self.state(), before)

    def assert_unavailable(self, error: str) -> None:
        code, out, err = harness_cli()("resources", "--json")
        res = json.loads(out)
        self.assertEqual((code, err, set(res), res["ok"]), (1, "", {"ok", "error"}, False))
        self.assertRegex(res["error"], error)
        self.assertEqual(harness_cli()("resources"), (1, "", f"Error: {res['error']}\n"))
        for private in (str(self.home), "s3cret", "resource-queue", "browser.1"):
            self.assertNotIn(private, res["error"])

    def test_unavailable_configuration_is_an_error_not_an_idle_host(self) -> None:
        for text in ('{"browser":2,"browser":3}', '{"browser":"s3cret"}', '{"s3cret/x":1}', "s3cret"):
            with self.subTest(text=text):
                self.policy(text)
                self.assert_unavailable("host resource policy")
        path = self.policy('{"browser":2}')
        path.rename(self.home / "s3cret.json")
        path.symlink_to(self.home / "s3cret.json")
        self.assert_unavailable("host resource state is unavailable")

    def test_unavailable_queue_state_is_an_error_not_an_idle_host(self) -> None:
        self.policy('{"browser":2,"fixed_port":1}')
        self.assertEqual(self.enqueue(1).poll(), (0,))
        queue = self.data / "resource-queue"
        queue.chmod(0o755)
        self.assert_unavailable("unsafe owner, type or permissions")
        queue.chmod(0o700)
        self.policy('{"fixed_port":1}')
        self.assert_unavailable("no longer defines")
        self.policy('{"browser":2,"fixed_port":1}')
        (queue / "browser.1").write_text('{"command":"s3cret"}', encoding="utf-8")
        self.assert_unavailable("malformed")


if __name__ == "__main__":
    unittest.main()
