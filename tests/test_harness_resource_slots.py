"""Shared host resource slots (#475): the owner's `settings.resources`, the schema-v5 ``resources`` hook claim, the
pure decision core (`resource_slots`: admission, FIFO, waits, cycles, draining labels, board) and the `resources.db`
shell (`resource_store`: inherited-lock job lifetime, recovery, forged chains). Real-process scenarios live in
`test_harness_resource_integration.py`."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness.runtime_parts import resource_slots as core  # noqa: E402
from factonio.harness.runtime_parts import resource_store as store  # noqa: E402


# A command that starts a clean-environment child which calls setsid (its own session and process group), keeping
# its inherited descriptors, prints the child's pid and exits.
DETACH = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import os, time; os.setsid(); "
          "time.sleep(120)'], env={}, close_fds=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
          "print(p.pid)")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def write_resources(home: Path, body: str) -> None:
    (home / "config.yaml").write_text("plugins:\n  entries:\n    factonio:\n      settings:\n" + body, encoding="utf-8")


class TestHostResources(unittest.TestCase):
    def test_absent_is_empty_and_values_are_parsed(self):
        from factonio.config.config import resolve_host_resources

        with isolated_hermes_home() as home:
            self.assertEqual(resolve_host_resources(), {})
            write_resources(home, "        resources:\n          browser: 1\n          port: ['10001']\n")
            self.assertEqual(resolve_host_resources(), {"browser": ("0",), "port": ("10001",)})

    def test_corrupt_config_or_bad_value_raises(self):
        from factonio.config.config import resolve_host_resources

        with isolated_hermes_home() as home:
            for body in ("        resources: 3\n", "        resources:\n          browser: 0\n"):
                write_resources(home, body)
                with self.subTest(body=body), self.assertRaises(ValueError):
                    resolve_host_resources()
            (home / "config.yaml").write_text("plugins: [\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                resolve_host_resources()

    def test_settings_write_validates_whole_and_compacts(self):
        from factonio.config.config import resource_settings_write

        self.assertEqual(resource_settings_write({"resources": {"browser": ["0"], "Port": ["10001", "10002"]},
                                                  "tab": True}),
                         {"resources": {"browser": 1, "Port": ["10001", "10002"]}, "resources_tab": True})
        self.assertEqual(resource_settings_write({"resources": {}}), {"resources": {}})
        for bad in ({"resources": {"browser": []}}, {"resources": {"bad-name": 1}}, {"resources": {"gpu": 1, "GPU": 2}},
                    {"resources": {"port": ["a,b"]}}, {"resources": ["x"]}, {"tab": 1}, {"tab": None}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                resource_settings_write(bad)


class TestHookSchema(unittest.TestCase):
    HOOK = {"name": "e2e", "kind": "custom", "command": "true", "resources": {"port": 1, "browser": 1}}

    def test_resources_are_validated_sorted_and_schema_v5_only(self):
        from factonio.harness import schema as hs

        self.assertEqual(hs.validate_hooks([self.HOOK])[0]["resources"], {"browser": 1, "port": 1})
        for bad in ({}, {"browser": 0}, {"browser": True}, {"bad-name": 1}, {"gpu": 1, "GPU": 1}, [1]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hs.validate_hooks([{**self.HOOK, "resources": bad}])
        self.assertNotIn("resources", hs.V3_ONLY_HOOK_KEYS)
        self.assertIn("resources", hs.V5_ONLY_HOOK_KEYS)
        for version in (3, 4):
            with self.subTest(version=version):
                self.assertEqual(hs.hook_report_version_errors({"schema_version": version}, [self.HOOK]),
                                 ["hooks[0].resources requires a schema_version 5 harness.json"])
        self.assertEqual(hs.hook_report_version_errors({"schema_version": 5}, [self.HOOK]), [])

    def test_a_repeated_claim_key_or_resource_name_is_refused_not_last_wins(self):
        from factonio.harness.schema_parts.batches import DuplicateHookKeyError, reject_duplicate_hook_keys

        for raw in ('{"name": "e2e", "resources": {"browser": 1}, "resources": {"browser": 2}}',
                    '{"name": "e2e", "resources": {"browser": 2, "browser": 1}}'):
            with self.subTest(raw=raw), self.assertRaises(DuplicateHookKeyError):
                json.loads(raw, object_pairs_hook=reject_duplicate_hook_keys)

    def test_a_verify_md_hook_line_may_not_declare_resources_but_prose_may_mention_them(self):
        from factonio.harness.markdown import md_v5_key_errors

        self.assertEqual(md_v5_key_errors("- **e2e** (`custom`): `npx playwright test` [resources: `browser=1`]\n"),
                         ["hook 'e2e' declares `resources`; declare resource claims in .factonio/harness.json hooks"])
        self.assertEqual(md_v5_key_errors("- **e2e** (`custom`): `run` [covers: `resources: x`]\nresources: `x`\n"), [])

    def test_an_explicit_hook_copy_must_claim_exactly_what_its_declaration_claims(self):
        from factonio.harness.runtime_parts.harness_files import selected_hooks
        from tests.test_harness_resource_integration import v5_repo

        declared = {"name": "claimed", "kind": "custom", "command": ["true"], "resources": {"browser": 2}}
        with isolated_hermes_home() as home:
            repo = v5_repo(home, [{**declared, "batch": 1}, {"name": "lint", "kind": "custom", "command": ["true"],
                                                              "batch": 2}])
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            base = {k: v for k, v in declared.items() if k != "resources"} | {"batch": 1}
            for weaker in ({}, {"resources": {"browser": 1}}, {"resources": {"browser": 2, "port": 1}}):
                with self.subTest(weaker=weaker), self.assertRaisesRegex(ValueError, "must claim exactly"):
                    selected_hooks(repo, [base | weaker], None, manifest)
            same = selected_hooks(repo, [base | {"resources": {"browser": 2}}], None, manifest)
            self.assertEqual(same[0]["resources"], {"browser": 2})
            self.assertEqual([h["name"] for h in selected_hooks(repo, None, None, None, ["claimed"])], ["claimed"])
            lint = {"name": "lint", "kind": "custom", "command": ["true"], "batch": 2}
            self.assertEqual([h["name"] for h in selected_hooks(repo, [lint, base | {"resources": {"browser": 2}}], None,
                                                                 manifest)], ["claimed", "lint"])  # manifest order
            # a renamed copy (batched or not, with or without the claim) is not a declared hook at all
            unbatched = v5_repo(home / "unbatched", [declared])
            plain = json.loads((unbatched / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            for root, extra, mf in ((repo, {"batch": 1}, manifest), (unbatched, {}, plain)):
                for claim in ({}, {"resources": {"browser": 2}}):
                    alias = {k: v for k, v in declared.items() if k != "resources"} | {"name": "alias"} | extra | claim
                    with self.subTest(root=root.name, claim=claim), \
                            self.assertRaisesRegex(ValueError, "'alias' are not declared"):
                        selected_hooks(root, [alias], None, mf)

    def test_adding_a_claim_keeps_the_approval_digest(self):
        from factonio.harness import approval as ha

        manifest = {"schema_version": 5, "hooks": [{"name": "e2e", "kind": "custom", "command": "true"}]}
        claimed = {**manifest, "hooks": [{**manifest["hooks"][0], "resources": {"browser": 1}}]}
        self.assertEqual(ha.compute_harness_command_digest(claimed)[0], ha.compute_harness_command_digest(manifest)[0])


def row(rid: int, hold: str, resource: str, *, needed: int = 1, label: Any = None, waiting: bool = False,
        within: str = "", hook: str = "h") -> dict[str, Any]:
    return {"id": rid, "hold": hold, "within": within, "resource": resource, "needed": needed, "label": label,
            "acquired_at": None if waiting else 1.0, "queued_at": 0.5, "hook": hook, "repo": "r", "card_id": None}


class TestAdmission(unittest.TestCase):
    CAPS = {"db": ("0", "1", "2", "3"), "browser": ("0",)}

    def test_a_hold_takes_every_claimed_slot_at_once_or_none(self):
        rows = [row(1, "a", "db", label="0"), row(2, "b", "db", needed=2, waiting=True),
                row(3, "b", "browser", waiting=True)]
        self.assertEqual(core.admission(rows, "b", self.CAPS).labels, {"browser": ("0",), "db": ("1", "2")})
        busy = rows + [row(4, "c", "browser", label="0")]
        decision = core.admission(busy, "b", self.CAPS)
        self.assertIsNone(decision.labels)
        self.assertEqual([core.wait_message(w) for w in decision.waits],
                         ["Waiting for browser resource: all 1 slot in use"])

    def test_fifo_head_keeps_idle_slots_and_an_infeasible_head_is_skipped(self):
        rows = [row(1, "small", "db", needed=2, label="0"), row(1, "small", "db", needed=2, label="1"),
                row(2, "big", "db", needed=3, waiting=True), row(3, "later", "db", needed=2, waiting=True)]
        self.assertEqual(core.wait_message(core.admission(rows, "big", self.CAPS).waits[0]),
                         "Waiting for db resource: 2 of 4 slots free, needs 3")
        self.assertEqual(core.wait_message(core.admission(rows, "later", self.CAPS).waits[0]),
                         "Waiting for db resource: 1 ahead in the queue")
        huge = [row(1, "huge", "db", needed=9, waiting=True), row(2, "fits", "db", waiting=True)]
        self.assertEqual(core.admission(huge, "fits", self.CAPS).labels, {"db": ("0",)})
        self.assertEqual(core.wait_message(core.admission(huge, "huge", self.CAPS).waits[0]),
                         "Waiting for db resource: needs 9 slots but this host has 4; raise settings.resources.db")

    def test_unconfigured_and_unreadable_capacity_wait_with_the_owner_fix(self):
        rows = [row(1, "a", "gpu", waiting=True)]
        self.assertEqual(core.wait_message(core.admission(rows, "a", self.CAPS).waits[0]),
                         "Waiting for gpu resource: this host doesn't configure it; add settings.resources.gpu")
        self.assertEqual(core.wait_message(core.admission(rows, "a", None).waits[0]),
                         "Waiting for gpu resource: this host's settings.resources is invalid; fix the root config.yaml")

    def test_a_removed_busy_label_still_counts_toward_the_new_limit(self):
        rows = [row(1, "a", "browser", label="0"), row(2, "b", "browser", label="1"), row(3, "c", "browser", waiting=True)]
        decision = core.admission(rows, "c", {"browser": ("0",)})
        self.assertEqual(core.wait_message(decision.waits[0]),
                         "Waiting for browser resource: 1 removed slot is still in use; it frees up as those hooks end")
        self.assertIsNone(core.admission(rows, "c", {"browser": ("0", "1")}).labels)
        self.assertEqual(core.admission(rows[1:], "c", {"browser": ("0", "1")}).labels, {"browser": ("0",)})


    def test_a_hold_waiting_for_the_host_lock_never_holds_up_the_queue_behind_it(self):
        rows = [{**row(1, "b", "browser", waiting=True), "lock_wait": 1}, row(2, "nested", "browser", waiting=True)]
        self.assertEqual(core.admission(rows, "nested", self.CAPS).labels, {"browser": ("0",)})
        rows[0]["lock_wait"] = 0
        self.assertEqual(core.wait_message(core.admission(rows, "nested", self.CAPS).waits[0]),
                         "Waiting for browser resource: 1 ahead in the queue")


class TestDeadlocks(unittest.TestCase):
    CAPS = {"browser": ("0",), "port": ("1",)}

    def test_a_hook_waiting_inside_a_hook_that_holds_its_slot_is_the_victim(self):
        rows = [row(1, "outer", "browser", label="0", hook="e2e"),
                row(2, "inner", "browser", waiting=True, within="outer", hook="nested")]
        self.assertEqual(core.deadlock_victim(rows, self.CAPS),
                         ("inner", "Shared resources would deadlock: e2e (r) holds browser and runs a hook that waits; "
                                   "nested (r) holds nothing and waits for browser. This hook gave up so the others "
                                   "can run."))

    def test_a_cycle_across_runs_names_its_newest_waiter_not_a_bystander(self):
        rows = [row(1, "p", "browser", label="0"), row(2, "q", "port", label="1"), row(3, "p", "port", waiting=True),
                row(4, "r", "browser", waiting=True, within="q"), row(5, "s", "browser", waiting=True)]
        self.assertEqual(core.deadlock_victim(rows, self.CAPS)[0], "r")

    def test_ordinary_waits_and_claims_the_owner_must_raise_are_not_cycles(self):
        for rows in ([row(1, "a", "browser", label="0"), row(2, "b", "browser", waiting=True)],
                     [row(1, "a", "browser", label="0"), row(2, "b", "gpu", waiting=True, within="a")],
                     [row(1, "a", "browser", label="0"), row(2, "b", "port", waiting=True, within="a")]):
            with self.subTest(rows=rows):
                self.assertIsNone(core.deadlock_victim(rows, self.CAPS))

    @staticmethod
    def _give_up(rows: list[dict[str, Any]], capacities: dict[str, tuple[str, ...]]) -> list[str]:
        """The victims in turn, each gone before the next is asked for, until every remaining hold can finish."""
        out: list[str] = []
        while (victim := core.deadlock_victim([r for r in rows if r["hold"] not in out], capacities)) is not None:
            out.append(victim[0])
        return out

    def test_a_hold_queued_behind_a_cycle_is_never_its_victim_even_when_it_blocks_others(self):
        rows = [row(1, "outer", "browser", label="0", hook="e2e"),
                row(2, "inner", "browser", needed=2, waiting=True, within="outer", hook="nested"),
                row(3, "both", "browser", waiting=True, hook="both"), row(4, "both", "port", waiting=True, hook="both"),
                row(5, "portOnly", "port", waiting=True, hook="port-only")]
        self.assertIsNone(core.deadlock_victim(rows, self.CAPS))  # one slot: the owner must raise it, no cycle yet
        raised = {**self.CAPS, "browser": ("0", "1")}
        victim = core.deadlock_victim(rows, raised)
        self.assertEqual(victim[0], "inner")
        self.assertIn("e2e (r) holds browser", victim[1])
        for bystander in ("both", "port-only"):  # the message names the cycle only
            self.assertNotIn(bystander, victim[1])
        self.assertEqual(self._give_up(rows, raised), ["inner"])
        without = [r for r in rows if r["hold"] != "inner"]  # control: plain contention once the cycle is gone
        self.assertIsNone(core.deadlock_victim(without, raised))
        self.assertEqual(core.admission(without, "both", raised).labels, {"browser": ("1",), "port": ("1",)})

    def test_a_nested_hold_waiting_on_someone_elses_cycle_is_spared_though_giving_up_would_free_its_outer(self):
        # `c` holds the port its nested `z` needs behind `y`: that cycle keeps `b` (and its browser slot) from ending.
        # `x`, nested in `a`, only waits for a browser slot, which it gets once the cycle is broken.
        rows = [row(1, "a", "browser", label="0"), row(2, "b", "browser", label="1"), row(3, "c", "port", label="1"),
                row(4, "y", "port", waiting=True, within="b"), row(5, "z", "port", waiting=True, within="c"),
                row(6, "x", "browser", waiting=True, within="a")]
        self.assertEqual(self._give_up(rows, {**self.CAPS, "browser": ("0", "1")}), ["z"])

    def test_two_nested_claims_that_each_block_the_outer_hook_give_up_in_turn_and_the_queued_one_is_spared(self):
        rows = [row(1, "outer", "browser", label="0"),
                *(row(i, f"n{i}", "browser", needed=2, waiting=True, within="outer") for i in (2, 3)),
                row(4, "fits", "browser", waiting=True, within="outer")]
        self.assertEqual(self._give_up(rows, {"browser": ("0", "1")}), ["n3", "n2"])


class TestOwnerEdits(unittest.TestCase):
    def test_only_busy_labels_this_edit_removes_drain(self):
        old = {"browser": ("0", "1"), "port": ("4103",)}
        rows = [row(1, "keep", "browser", label="0"), row(2, "drop", "browser", label="1"),
                row(3, "draining", "port", label="4107"), row(4, "queued", "browser", waiting=True)]
        removed = core.removed_labels(old, {"browser": ("0",), "port": ("4103",)})
        self.assertEqual(removed, {"browser": frozenset({"1"})})
        self.assertEqual(core.busy_removed(rows, removed), {"browser": ["1"]})
        self.assertEqual(core.removed_labels(old, old), {})

    def test_board_keeps_configured_order_retiring_and_removed_resources_in_use(self):
        rows = [row(2, "a", "browser", label="1"), row(1, "b", "gone", label="0"), row(5, "c", "browser", waiting=True),
                row(4, "d", "browser", waiting=True)]
        out = core.board(rows, {"browser": ("1", "0"), "idle": ("0",)})
        self.assertEqual(list(out), ["browser", "gone", "idle"])
        self.assertEqual([label for label, _ in out["browser"]["held"]], ["1"])
        self.assertEqual([r["hold"] for r in out["browser"]["queued"]], ["d", "c"])
        self.assertEqual((out["gone"]["labels"], out["gone"]["retiring"]), ([], ["0"]))


class TestStore(unittest.TestCase):
    CAPS = staticmethod(lambda: {"browser": ("0",)})

    def test_fifo_handoff_store_privacy_and_waiting_cards(self):
        with isolated_hermes_home() as home:
            first = store.Reservation({"browser": 1}, "a", "svc")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_wait"}):
                second = store.Reservation({"browser": 1}, "b", "svc")
            self.assertIsNone(first.poll(self.CAPS))
            self.assertEqual(second.poll(self.CAPS), [{"resource": "browser", "needed": 1,
                                                       "message": "Waiting for browser resource: all 1 slot in use"}])
            self.assertEqual(second.poll(self.CAPS), [])  # unchanged reason: no repeated event
            with mock.patch.object(store, "WAIT_REFRESH_S", 0.0):  # until a refresh is due: the wait is still live
                self.assertEqual([e["message"] for e in second.poll(self.CAPS)],
                                 ["Waiting for browser resource: all 1 slot in use"])
            self.assertEqual(store.waiting_card_ids(), frozenset({"t_wait"}))
            self.assertEqual(first.env(), {"FACTONIO_RESOURCE_BROWSER": "0", store.HOLD_ENV: first.hold,
                                           store.FD_ENV: f"{first._fd}:{first.hold}"})
            first.close()
            self.assertIsNone(second.poll(self.CAPS))
            self.assertEqual(store.waiting_card_ids(), frozenset())
            second.close()
            self.assertEqual(store.live_rows(), [])
            self.assertEqual(os.stat(home / "plugin-data" / "factonio" / "resources.db").st_mode & 0o777, 0o600)

    def _dump(self) -> list[tuple[Any, ...]]:
        import sqlite3

        with contextlib.closing(sqlite3.connect(store.resources_db_path())) as conn:
            return [tuple(r) for r in conn.execute("SELECT r.hold, r.hook, r.acquired_at, s.label FROM requests r "
                                                   "LEFT JOIN slots s ON s.request_id = r.id ORDER BY r.id")]

    def _set_version(self, version: int) -> None:
        import sqlite3

        with contextlib.closing(sqlite3.connect(store.resources_db_path())) as conn:
            conn.execute(f"PRAGMA user_version = {version}")

    def test_a_populated_store_of_another_version_is_never_rebuilt_under_a_live_holder(self):
        def locks() -> list[str]:
            return sorted(p.name for p in (store.plugin_dir() / "resource-holds").glob("*.lock"))

        for version in (store.SCHEMA_VERSION - 1, 0, store.SCHEMA_VERSION + 1):
            with self.subTest(version=version), isolated_hermes_home():
                first = store.Reservation({"browser": 1}, "first", "svc")
                try:
                    self.assertIsNone(first.poll(self.CAPS))
                    held, before_locks = self._dump(), locks()
                    self._set_version(version)
                    with self.assertRaisesRegex(store.ResourceStoreError, f"schema version {version} is not"):
                        store.live_rows()
                    with self.assertRaisesRegex(store.ResourceStoreError, "is unusable"):
                        store.Reservation({"browser": 1}, "second", "svc")
                    with self.assertRaisesRegex(store.ResourceStoreError, "is unusable"):
                        first.poll(self.CAPS)  # the holder's own write refuses too
                    self.assertEqual((self._dump(), locks()), (held, before_locks))  # rows and ownership untouched
                    self.assertFalse(store._job_ended(first.hold))
                finally:
                    first.close()
                self.assertEqual(self._dump(), held)  # even its release cannot erase evidence it cannot read
        with isolated_hermes_home():  # control: the current version queues the contender behind the live holder
            first = store.Reservation({"browser": 1}, "first", "svc")
            second = store.Reservation({"browser": 1}, "second", "svc")
            try:
                self.assertIsNone(first.poll(self.CAPS))
                self.assertEqual(second.poll(self.CAPS)[0]["message"], "Waiting for browser resource: all 1 slot in use")
            finally:
                second.close()
                first.close()

    def test_only_an_absent_or_blank_store_is_set_up_and_racing_first_writers_both_queue(self):
        for blank in (False, True):
            with self.subTest(blank=blank), isolated_hermes_home():
                if blank:
                    store.plugin_dir().mkdir(parents=True, exist_ok=True)
                    store.resources_db_path().write_bytes(b"")
                self.assertEqual(store.live_rows(), [])
                claims: list[store.Reservation] = []
                errors: list[BaseException] = []
                start = threading.Barrier(4)

                def claim(start: threading.Barrier = start, claims: list[store.Reservation] = claims,
                          errors: list[BaseException] = errors) -> None:
                    start.wait()
                    try:
                        claims.append(store.Reservation({"browser": 1}, "h", "svc"))
                    except Exception as exc:  # reported by the assertion below
                        errors.append(exc)

                threads = [threading.Thread(target=claim) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(30)
                try:
                    self.assertEqual((errors, len(claims), len(store.live_rows())), ([], 4, 4))
                    granted = [c for c in claims if c.poll(self.CAPS) is None]
                    self.assertEqual(len(granted), 1)
                finally:
                    for c in claims:
                        c.close()

    def _later_waits(self, later: store.Reservation) -> None:
        self.assertEqual(later.poll(self.CAPS), [{"resource": "browser", "needed": 1,
                                                  "message": "Waiting for browser resource: all 1 slot in use"}])

    def _admitted_once_gone(self, later: store.Reservation) -> None:
        deadline = time.monotonic() + 30
        while later.poll(self.CAPS) is not None:
            self.assertLess(time.monotonic(), deadline, "the label never came back")
            time.sleep(0.05)

    def test_a_child_that_calls_setsid_keeps_the_label_until_it_exits(self):
        from factonio.foundation.git_cli import run_process_captured

        with isolated_hermes_home():
            held = store.Reservation({"browser": 1}, "a", "svc")
            self.assertIsNone(held.poll(self.CAPS))
            with held.running():  # the command starts a clean-environment child in its own session and exits
                out = run_process_captured([sys.executable, "-c", DETACH], Path.cwd(), 30, {})
            child = int(out["stdout"].strip())
            try:
                held.close()  # the runner and its command are gone; the detached child is not
                later = store.Reservation({"browser": 1}, "b", "svc")
                try:
                    self._later_waits(later)
                    self.assertTrue(_alive(child))  # releasing never signals the job
                    os.kill(child, signal.SIGKILL)  # the test ends the child; the label comes back by itself
                    self._admitted_once_gone(later)
                finally:
                    later.close()
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child, signal.SIGKILL)

    def _runner(self, launch: str) -> tuple[subprocess.Popen[str], list[str]]:
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path;"
                "from factonio.foundation.git_cli import run_process_captured;"
                "from factonio.harness.runtime_parts.resource_store import Reservation;"
                "r = Reservation({'browser': 1}, 'h', 'r'); r.poll(lambda: {'browser': ('0',)});\n"
                "if sys.argv[2]:\n"
                "    with r.running(): print(run_process_captured([sys.executable, '-c', sys.argv[2]], Path.cwd(), 30,"
                " {})['stdout'].strip(), flush=True)\n"
                "print('held', flush=True); sys.stdin.read()")
        proc = subprocess.Popen([sys.executable, "-c", code, str(PLUGIN_ROOT / "src"), launch], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        assert proc.stdout is not None
        lines = [proc.stdout.readline().strip() for _ in range(2 if launch else 1)]
        self.assertEqual(lines[-1], "held")
        self.assertEqual([r["hook"] for r in store.live_rows()], ["h"])
        return proc, lines[:-1]

    @staticmethod
    def _kill(proc: subprocess.Popen[str]) -> None:
        proc.kill()
        proc.wait(30)
        for pipe in (proc.stdout, proc.stdin):
            if pipe is not None:
                pipe.close()

    def test_a_dead_runner_with_a_live_child_keeps_the_label_until_the_child_exits(self):
        with isolated_hermes_home():
            proc, (pid,) = self._runner(DETACH)
            child = int(pid)
            try:
                self._kill(proc)
                later = store.Reservation({"browser": 1}, "b", "svc")
                try:
                    self._later_waits(later)
                    self.assertEqual([r["hook"] for r in store.live_rows()], ["h", "b"])
                    os.kill(child, signal.SIGKILL)
                    self._admitted_once_gone(later)
                finally:
                    later.close()
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child, signal.SIGKILL)

    def test_a_dead_runner_without_children_frees_its_slot_and_an_unreadable_store_is_an_error(self):
        with isolated_hermes_home():
            proc, _ = self._runner("")
            self._kill(proc)
            self.assertEqual(store.live_rows(), [])
            store.resources_db_path().write_bytes(b"not a database" * 100)
            with self.assertRaises(store.ResourceStoreError):
                store.live_rows()
            with self.assertRaises(store.ResourceStoreError):
                store.Reservation({"browser": 1}, "x", "svc")

    def test_pids_process_groups_and_markers_are_irrelevant_only_the_lock_decides(self):
        with isolated_hermes_home():
            held = store.Reservation({"browser": 1}, "a", "svc")
            self.assertIsNone(held.poll(self.CAPS))
            # an unrelated live process in its own session and group that even carries the hold id: not the job
            other = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE,
                                     env={**os.environ, **held.env()}, start_new_session=True)
            try:
                held.close()
                later = store.Reservation({"browser": 1}, "b", "svc")
                try:
                    self.assertIsNone(later.poll(self.CAPS))
                    self.assertIsNone(other.poll())  # never signalled
                    holds = store.plugin_dir() / "resource-holds"
                    self.assertEqual(sorted(p.name for p in holds.iterdir()), [f"{later.hold}.lock"])  # no pid record
                finally:
                    later.close()
            finally:
                assert other.stdin is not None
                other.stdin.close()
                other.wait(30)

    @unittest.skipIf(os.geteuid() == 0, "root opens a mode-0 lock file, so its lock can always be checked")
    def test_a_lock_that_cannot_be_checked_keeps_the_label(self):
        with isolated_hermes_home():
            held = store.Reservation({"browser": 1}, "a", "svc")
            self.assertIsNone(held.poll(self.CAPS))
            lock = store.plugin_dir() / "resource-holds" / f"{held.hold}.lock"
            os.chmod(lock, 0)  # nothing can take the lock, so nothing proves the job ended
            held.close()
            later = store.Reservation({"browser": 1}, "b", "svc")
            try:
                self._later_waits(later)
                os.chmod(lock, 0o600)
                self.assertIsNone(later.poll(self.CAPS))
            finally:
                later.close()

    @staticmethod
    def _within(env: dict[str, str]) -> dict[str, int]:
        with mock.patch.dict(os.environ, env):
            return store.inherited_holds()

    def test_only_a_named_descriptor_holding_the_jobs_own_lock_carries_a_hold(self):
        with isolated_hermes_home():
            held = store.Reservation({"browser": 1}, "a", "svc")
            fd, hold = held._fd, held.hold
            assert fd is not None
            self.assertEqual(self._within(held.env()), {hold: fd})  # the runner's own locked copy
            self.assertEqual(self._within({**held.env(), store.FD_ENV: f"x:{hold},{fd}:{hold}"}), {hold: fd})
            for forged in ({store.HOLD_ENV: hold}, {store.FD_ENV: f"{fd}:{hold}"}, {store.HOLD_ENV: "forged"},
                           {store.HOLD_ENV: hold, store.FD_ENV: f"{fd}:{hold.upper()}"},
                           {store.HOLD_ENV: hold, store.FD_ENV: f"-{fd}:{hold}"},
                           {store.HOLD_ENV: hold, store.FD_ENV: f"{fd} :{hold}"}):
                self.assertEqual(self._within(forged), {}, forged)
            closed = os.open(os.devnull, os.O_RDONLY)
            os.close(closed)
            other = os.open(os.devnull, os.O_RDONLY)
            copy = os.open(store.plugin_dir() / "resource-holds" / f"{hold}.lock", os.O_RDWR)
            try:
                for wrong in (closed, other, copy):  # closed, another file, the lock file without its lock
                    self.assertEqual(self._within({store.HOLD_ENV: hold, store.FD_ENV: f"{wrong}:{hold}"}), {})
                held._unlock()  # the job ended: its lock is free, so even a descriptor on its file grants nothing
                self.assertEqual(self._within({store.HOLD_ENV: hold, store.FD_ENV: f"{copy}:{hold}"}), {})
                held.close()  # the file is gone too
                self.assertEqual(self._within({store.HOLD_ENV: hold, store.FD_ENV: f"{copy}:{hold}"}), {})
            finally:
                os.close(other)
                os.close(copy)
            later = store.Reservation({"browser": 1}, "b", "svc")
            try:
                self.assertIsNone(later.poll(self.CAPS))  # the check above took no lock of its own
            finally:
                later.close()

    def test_a_nested_chain_keeps_its_order_and_drops_only_the_entries_without_proof(self):
        with isolated_hermes_home():
            outer = store.Reservation({"browser": 1}, "outer", "svc")
            with mock.patch.dict(os.environ, outer.env()):
                inner = store.Reservation({"port": 1}, "inner", "svc")
            try:
                self.assertEqual(inner.chain, (outer.hold,))
                env = inner.env()
                self.assertEqual(env[store.HOLD_ENV], f"{outer.hold},{inner.hold}")
                self.assertEqual(self._within(env), {outer.hold: outer._fd, inner.hold: inner._fd})
                reversed_fds = {**env, store.FD_ENV: ",".join(reversed(env[store.FD_ENV].split(",")))}
                self.assertEqual(list(self._within(reversed_fds)), [outer.hold, inner.hold])  # HOLD_ENV order wins
                stray = os.open(os.devnull, os.O_RDONLY)
                try:
                    one_wrong = {**env, store.FD_ENV: f"{stray}:{outer.hold},{inner._fd}:{inner.hold}"}
                    self.assertEqual(self._within(one_wrong), {inner.hold: inner._fd})
                finally:
                    os.close(stray)
            finally:
                inner.close()
                outer.close()

    def test_commands_and_setsid_children_of_the_hold_inherit_it_and_nothing_else_does(self):
        from factonio.foundation.git_cli import run_process_captured

        # with an extra argument the check runs in a forked child that starts its own session first
        probe = ("import os, sys; sys.path.insert(0, sys.argv[1])\n"
                 "if sys.argv[2:]:\n    pid = os.fork()\n    if pid:\n        sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))\n"
                 "    os.setsid()\n"
                 "from factonio.harness.runtime_parts.resource_store import inherited_holds\n"
                 "print(','.join(inherited_holds()), flush=True)")
        src = str(PLUGIN_ROOT / "src")
        with isolated_hermes_home():
            held = store.Reservation({"browser": 1}, "a", "svc")
            env = {**os.environ, **held.env()}
            with held.running():  # a command of the hold inherits its lock, also in a new session
                for argv in ([sys.executable, "-c", probe, src], [sys.executable, "-c", probe, src, "setsid"]):
                    self.assertEqual(run_process_captured(argv, Path.cwd(), 60, env)["stdout"].strip(), held.hold)
            # the same variables without the inherited lock (forged, or a process outside the job): ignored
            out = run_process_captured([sys.executable, "-c", probe, src], Path.cwd(), 60, env)
            self.assertEqual(out["stdout"].strip(), "")
            held.close()

    def test_the_runner_hands_its_chain_down_to_unclaimed_hooks(self):
        self.assertEqual(store.hold_env({}), {})
        self.assertEqual(store.hold_env({"a" * 32: 7, "b" * 32: 9}),
                         {store.HOLD_ENV: f"{'a' * 32},{'b' * 32}", store.FD_ENV: f"7:{'a' * 32},9:{'b' * 32}"})

    def test_wait_admits_at_once_or_reports_each_new_reason_until_the_slot_frees(self):
        events: list[dict[str, Any]] = []
        with isolated_hermes_home(), mock.patch.object(store, "POLL_INTERVAL_S", 0):
            first = store.Reservation({"browser": 1}, "a", "svc")
            first.wait(events.append, self.CAPS)
            self.assertEqual((first.labels, events), ({"browser": ("0",)}, []))
            second = store.Reservation({"browser": 1}, "b", "svc")
            polls: list[int] = []

            def caps() -> dict[str, tuple[str, ...]]:
                polls.append(1)
                if len(polls) == 3:  # two polls see the same reason, then the holder ends
                    first.close()
                return {"browser": ("0",)}

            second.wait(events.append, caps)
            self.assertEqual(len(polls), 3)
            self.assertEqual(events, [{"resource": "browser", "needed": 1,
                                       "message": "Waiting for browser resource: all 1 slot in use"}])
            self.assertEqual(second.labels, {"browser": ("0",)})
            second.close()

    def test_wait_gives_up_on_a_confirmed_cycle_and_on_a_lost_queue_place(self):
        events: list[dict[str, Any]] = []
        with isolated_hermes_home(), mock.patch.object(store, "POLL_INTERVAL_S", 0):
            outer = store.Reservation({"browser": 1}, "outer", "svc")
            outer.wait(events.append, self.CAPS)
            with mock.patch.object(store, "inherited_holds", return_value={outer.hold: -1}):
                inner = store.Reservation({"browser": 1}, "inner", "svc")
            with self.assertRaises(store.ResourceDeadlock) as raised:
                inner.wait(events.append, self.CAPS)
            self.assertEqual(str(raised.exception),
                             "Shared resources would deadlock: outer (svc) holds browser and runs a hook that waits; "
                             "inner (svc) holds nothing and waits for browser. This hook gave up so the others can run.")
            self.assertEqual(len(events), 1)  # the first poll only waits; the second confirms the same cycle
            inner.close()
            outer.close()
            lost = store.Reservation({"browser": 1}, "lost", "svc")
            with store._write() as conn:
                conn.execute("DELETE FROM requests WHERE hold = ?", (lost.hold,))
            with self.assertRaisesRegex(store.ResourceStoreError, "lost this hook's queue place"):
                lost.wait(events.append, self.CAPS)
            self.assertEqual(len(events), 1)
            lost.close()

    def test_resource_env_names_only_held_allocations(self):
        self.assertEqual(store.resource_env({"port": ("10001", "10002"), "browser": ("0",)}),
                         {"FACTONIO_RESOURCE_PORT": "10001,10002", "FACTONIO_RESOURCE_BROWSER": "0"})


class TestWaveCleanup(unittest.TestCase):
    def test_parallel_failures_even_during_pool_shutdown_release_every_reservation(self):
        from factonio.foundation.ports import EnvRunnerError
        from factonio.harness.runtime_parts import hook_runs

        def caps() -> dict[str, tuple[str, ...]]:
            return {"browser": ("0", "1")}

        class Claim(store.Reservation):
            def poll(self, capacities_fn: store.CapacityFn = caps) -> Any:
                return super().poll(capacities_fn)

        claims: list[Claim] = []
        both_started, shutting_down = threading.Event(), threading.Event()
        shutdown = hook_runs._Wave._shutdown

        def announced(wave: Any, *, raise_errors: bool) -> None:
            shutting_down.set()
            shutdown(wave, raise_errors=raise_errors)

        def reserve(index: int) -> Claim:
            claims.append(Claim({"browser": 1}, str(index), "repo"))
            return claims[-1]

        def run(index: int, claim: Any) -> None:
            if index == 0:
                self.assertTrue(both_started.wait(3))
                raise EnvRunnerError("first session command failed")
            both_started.set()
            self.assertTrue(shutting_down.wait(30))  # still running when the first error shuts the pool down; then fails
            raise EnvRunnerError("second session command failed")

        with isolated_hermes_home(), mock.patch.object(hook_runs._Wave, "_shutdown", announced):
            with self.assertRaisesRegex(EnvRunnerError, "first session command failed"):
                hook_runs.admit_wave([0, 1], 2, run, reserve, lambda *_: None, lambda *_: None, 0.01, {})
            self.assertEqual([c._fd for c in claims], [None, None])  # every hold lock closed
            self.assertEqual(store.live_rows(), [])  # no held label or queue place left
            later = Claim({"browser": 2}, "later", "repo")
            try:
                self.assertIsNone(later.poll())
            finally:
                later.close()


class TestCli(unittest.TestCase):
    def test_parser_accepts_run_hooks_and_resources(self):
        import argparse
        from factonio.entrypoints.commands_harness import build_harness_parser

        p = build_harness_parser(argparse.ArgumentParser())
        self.assertEqual(p.parse_args(["run-hooks", ".", "--hook", "unit", "--hook", "e2e"]).hook_names,
                         ["unit", "e2e"])
        self.assertEqual(p.parse_args(["resources", "."]).action, "resources")


if __name__ == "__main__":
    unittest.main()
