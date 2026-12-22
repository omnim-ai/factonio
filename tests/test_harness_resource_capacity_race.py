"""Slot grants against the owner's real capacity save (#475): `Reservation.poll` and `save_resources` serialize on the
settings lock, so a grant is always decided on the capacity in force when it commits. Each order is forced with events
at the read and the write, never by timing: a bounded wait only gives an uncoordinated writer or poller the chance to
overtake."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_harness_resource_slots import write_resources

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config import config  # noqa: E402
from factonio.harness.runtime_parts import resource_store as store  # noqa: E402
from factonio.projections.repos import ResourcesConflictError, save_resources  # noqa: E402

OVERTAKE_S = 1.0  # how long a step that must be blocked gets to prove it is not
THREE = "        resources:\n          browser: 3\n          port: 1\n"
TO_ONE = {"browser": 1, "port": 1}
# A claimant in another process: queues, says so, polls once and prints the labels it got (or why it waits).
CLAIMANT = """import json, sys
from factonio.harness.runtime_parts import resource_store as store
claim = store.Reservation(json.loads(sys.argv[1]), "large", "other")
print("queued", flush=True)
events = claim.poll()
print(json.dumps([claim.labels, events]), flush=True)
sys.stdin.readline()
claim.close()
"""


def message(events: Optional[list[dict[str, Any]]]) -> Optional[str]:
    return events[0]["message"] if events else None


def browser_item(saved: dict[str, Any]) -> dict[str, Any]:
    return next(i for i in saved["resources"]["items"] if i["name"] == "browser")


def confirmed(resources: dict[str, Any]) -> dict[str, Any]:
    """The owner's confirmed write of ``resources``, previewed over the list in force now."""
    preview = save_resources({"resources": resources, "confirmed": False})
    return {"resources": resources, "revision": preview["confirm"]["revision"], "confirmed": True}


class TestGrantsAgainstCapacitySaves(unittest.TestCase):
    def test_a_poll_that_already_read_three_slots_never_takes_removed_ones_after_the_save(self):
        with isolated_hermes_home() as home:
            write_resources(home, THREE)
            large = store.Reservation({"browser": 2}, "earlier-large", "svc")
            small = store.Reservation({"browser": 1}, "later-small", "svc")
            self.assertEqual(message(small.poll()), "Waiting for browser resource: 1 ahead in the queue")  # healthy FIFO
            read, resume, saved = threading.Event(), threading.Event(), threading.Event()
            to_one = confirmed(TO_ONE)
            answer: list[dict[str, Any]] = []

            def paused_read() -> dict[str, tuple[str, ...]]:
                capacities = config.resolve_host_resources()
                read.set()
                self.assertTrue(resume.wait(30))
                return capacities

            def save() -> None:
                answer.append(save_resources(to_one))
                saved.set()

            polling = threading.Thread(target=large.poll, args=(paused_read,), daemon=True)
            saving = threading.Thread(target=save, daemon=True)
            polling.start()
            self.assertTrue(read.wait(30))
            saving.start()
            overtook = saved.wait(OVERTAKE_S)
            if overtook:  # uncoordinated: the reported history, where the later claim fits the reduced capacity
                small.poll()
            resume.set()
            for thread in (polling, saving):
                thread.join(30)
                self.assertFalse(thread.is_alive())
            try:
                self.assertEqual((overtook, large.labels), (False, {"browser": ("0", "1")}))  # granted before the save
                item = browser_item(answer[0])  # so the save's own answer already counts the grant as draining
                self.assertEqual((item["slots"], item["in_use"], item["retiring"]), (["0"], 2, ["1"]))
                self.assertEqual(message(small.poll()), "Waiting for browser resource: 1 removed slot is still in use; "
                                                        "it frees up as those hooks end")
                large.close()
                self.assertIsNone(small.poll())
                self.assertEqual(small.labels, {"browser": ("0",)})
            finally:
                large.close()
                small.close()

    def test_a_poll_from_another_process_during_the_save_waits_for_it_and_takes_nothing(self):
        with isolated_hermes_home() as home:
            write_resources(home, THREE)
            writing, go = threading.Event(), threading.Event()
            answer: list[dict[str, Any]] = []
            real = config.save_settings
            to_one = confirmed(TO_ONE)

            def paused_write(*args: Any, **kwargs: Any) -> Any:
                writing.set()
                self.assertTrue(go.wait(30))
                return real(*args, **kwargs)

            proc = None
            with mock.patch.object(config, "save_settings", paused_write):
                saving = threading.Thread(target=lambda: answer.append(save_resources(to_one)), daemon=True)
                saving.start()
                try:
                    self.assertTrue(writing.wait(30))
                    proc = subprocess.Popen([sys.executable, "-c", CLAIMANT, json.dumps({"browser": 2, "port": 1})],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                            env={**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")})
                    assert proc.stdout is not None and proc.stdin is not None
                    self.assertEqual(proc.stdout.readline().strip(), "queued")
                    lines: list[str] = []
                    reader = threading.Thread(target=lambda: lines.append(proc.stdout.readline()), daemon=True)
                    reader.start()
                    reader.join(OVERTAKE_S)
                    self.assertEqual(lines, [])  # no decision while capacity is being replaced
                    go.set()
                    saving.join(30)
                    reader.join(30)
                    labels, events = json.loads(lines[0])
                    self.assertEqual((labels, message(events)),
                                     ({}, "Waiting for browser resource: needs 2 slots but this host has 1; raise "
                                          "settings.resources.browser"))
                    self.assertEqual((answer[0]["ok"], browser_item(answer[0])["in_use"]), (True, 0))
                    later = store.Reservation({"browser": 1, "port": 1}, "later", "svc")  # nothing was kept, not even port
                    self.assertIsNone(later.poll())
                    self.assertEqual(later.labels, {"browser": ("0",), "port": ("0",)})
                    later.close()
                finally:
                    go.set()
                    saving.join(30)
                    if proc is not None:
                        proc.communicate("\n", timeout=30)

    def test_raising_capacity_again_hands_the_waiting_claim_its_slots(self):
        with isolated_hermes_home() as home:
            write_resources(home, THREE)
            save_resources(confirmed(TO_ONE))
            large = store.Reservation({"browser": 2}, "large", "svc")
            try:
                self.assertIn("needs 2 slots but this host has 1", str(message(large.poll())))
                save_resources(confirmed({"browser": 2}))
                self.assertIsNone(large.poll())
                self.assertEqual(large.labels, {"browser": ("0", "1")})
            finally:
                large.close()

    def test_a_settings_lock_that_cannot_be_taken_is_a_store_error_and_grants_nothing(self):
        with isolated_hermes_home() as home:
            write_resources(home, THREE)
            claim = store.Reservation({"browser": 1}, "claim", "svc")
            lock = Path(home) / "config.yaml.lock"
            lock.mkdir()
            try:
                with self.assertRaisesRegex(store.ResourceStoreError, "cannot lock the host settings"):
                    claim.poll()
                self.assertEqual(([r["label"] for r in store.live_rows()], claim.labels), ([None], {}))
                lock.rmdir()
                self.assertIsNone(claim.poll())  # control: the same claim once the lock works
            finally:
                claim.close()


class TestConfirmedSavesAgainstEachOther(unittest.TestCase):
    def test_a_save_waiting_for_the_lock_checks_the_list_the_other_save_left_and_conflicts(self):
        for more in ({}, {"tab": True}):
            with self.subTest(more=more), isolated_hermes_home() as home:
                self._second_save_conflicts(home, more)

    def _second_save_conflicts(self, home: Path, more: dict[str, Any]) -> None:
        write_resources(home, THREE)
        first, second = confirmed({"browser": 3, "port": 1, "gpu": 1}), {**confirmed(TO_ONE), **more}  # one preview each, same list
        writing, waiting, go = threading.Event(), threading.Event(), threading.Event()
        outcome: list[Any] = []
        real_save, real_lock = config.save_settings, config.settings_lock

        def paused_write(*args: Any, **kwargs: Any) -> Any:
            writing.set()
            self.assertTrue(go.wait(30))
            return real_save(*args, **kwargs)

        def announced_lock(*args: Any) -> Any:
            if threading.current_thread() is late:
                waiting.set()
            return real_lock(*args)

        def save_second() -> None:
            try:
                outcome.append(save_resources(second))
            except ResourcesConflictError as exc:
                outcome.append(exc)

        early = threading.Thread(target=save_resources, args=(first,), daemon=True)
        late = threading.Thread(target=save_second, daemon=True)
        with mock.patch.object(config, "save_settings", paused_write), \
                mock.patch.object(config, "settings_lock", announced_lock):
            early.start()
            self.assertTrue(writing.wait(30))  # checked and about to write, inside the lock
            late.start()
            self.assertTrue(waiting.wait(30))
            go.set()
            for thread in (early, late):
                thread.join(30)
                self.assertFalse(thread.is_alive())
        self.assertIsInstance(outcome[0], ResourcesConflictError)
        settings = config.read_plugin_settings_strict() or {}
        self.assertEqual((settings["resources"], settings.get("resources_tab")), ({"browser": 3, "port": 1, "gpu": 1}, None))


if __name__ == "__main__":
    unittest.main()
