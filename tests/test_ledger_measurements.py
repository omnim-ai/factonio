"""Measurements and delivery without a Trail, board, workers or remote service."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from tests._env import BIND_FILTER, PLUGIN_ROOT, isolated_hermes_home
from tests.test_otlp_export import _collector, _env, _lines, _spans, _traces, _write_settings
from factonio import ledger
from factonio.config.config import get_repo, save_settings
from factonio.harness.prove_parts.bootstrap_steps import written_result
from factonio.ledger import store
from factonio.metrics.history import metrics_history_payload
from factonio.metrics.kpi import compute_metrics
from factonio.repos.registry import update_repo
from factonio.runtime import otlp_sinks as sinks


def note(name):
    return ledger.append(name, lambda _: [ledger.New("note.recorded", "worker", {
        "text": "test_secret_name /private/directory secret-value", "outcome": "secret-result"})])[0]


def land(name, merged=True):
    return ledger.append(name, lambda _: [
        ledger.New("action.requested", "orchestrator", dict(kind="land", slug="svc", workstream=name, surface="cli", card_id="")),
        ledger.New("action.settled", "system", {"outcome": "done" if merged else "refused",
                   "result": {"change_id": 12, "merged": merged}}, cause=ledger.PREVIOUS)])[-1]


class Measurements(unittest.TestCase):
    def test_only_confirmed_landings_and_only_facts_at_the_time(self):
        with isolated_hermes_home(fresh=True) as home:
            note("first")
            land("other", False)
            first = land("first")
            before = metrics_history_payload()["snapshots"]
            self.assertEqual([(p["id"], p["trail_decisions_total"]) for p in before], [(first.id, 5)])
            note("first")
            last = land("other")
            note("later")
            with mock.patch.object(ledger, "histories", wraps=ledger.histories) as read:
                rows = metrics_history_payload()["snapshots"]
                read.assert_called_once()
            self.assertEqual(rows[:-1], before)
            self.assertEqual((rows[-1]["id"], rows[-1]["trail_decisions_total"]), (last.id, 8))
            limited = metrics_history_payload(limit=1)
            self.assertEqual(limited["snapshots"], rows[-1:])
            self.assertEqual(limited["summary"]["snapshot_count"], 2)
            self.assertEqual(metrics_history_payload(source="retro")["snapshots"], [])
            with mock.patch.object(ledger, "histories", wraps=ledger.histories) as read:
                m = compute_metrics(home / "kanban.db", range_key="all")
                read.assert_called_once()
            self.assertEqual(m["trail"]["by_workstream"], {"first": 4, "other": 4, "later": 1})
            self.assertEqual(m["trail"]["by_phase"], {"merge": 6, "gate": 3})
            self.assertEqual(m["trail"]["decision_count"], 9)
            self.assertNotIn("test_secret_name", json.dumps([m, rows]))
            self.assertEqual(list(ledger.ledger_path().parent.glob("*.db")), [ledger.ledger_path()])

    def test_pending_delivery_is_not_a_vote_or_a_retry(self):
        with isolated_hermes_home(fresh=True) as home:
            ledger.append("pending", lambda _: [ledger.New("attempt.started", "orchestrator", dict(unit="u", number=1, charge=0)),
                ledger.New("action.requested", "orchestrator", dict(kind="build_card"), cause=ledger.PREVIOUS)])
            land("good")
            result = compute_metrics(home / "kanban.db", range_key="all")
            self.assertEqual(result["rework"]["units_total"], 0)
            self.assertEqual(result["verification"]["code"]["pass"], 0)
            self.assertEqual(result["trail"]["by_workstream"]["good"], 2)
            self.assertEqual(metrics_history_payload()["summary"]["snapshot_count"], 1)

    def test_damage_is_local_to_a_stream_and_not_silently_ignored(self):
        with isolated_hermes_home(fresh=True) as home:
            first = note("bad")
            damaged = note("bad")

            def delivered():
                return [next(a["value"]["stringValue"] for a in _spans(line)[0]["attributes"]
                             if a["key"] == "factonio.event.id") for line in _lines(home)]

            good = land("good")
            decode = store.decode

            def corrupt(row):
                if row[1] == damaged.id:
                    raise ValueError
                return decode(row)

            with mock.patch.object(store, "decode", side_effect=corrupt):
                with self.assertRaises(ledger.LedgerUnavailable):
                    ledger.histories(tuple(ledger.TYPES))
                report = compute_metrics(home / "kanban.db")
                self.assertEqual(report["unreadable_workstreams"], ["bad"])
                self.assertEqual(report["trail"]["by_workstream"], {"good": 2})
                history = metrics_history_payload()
                self.assertEqual(history["unreadable_workstreams"], ["bad"])
                self.assertEqual(history["summary"]["latest"]["id"], good.id)
                _write_settings(home, otlp_export="file")
                sinks.drain()
                self.assertEqual(delivered(), [good.id])
            sinks.drain()
            self.assertEqual(delivered(), [good.id, first.id, damaged.id])

    def test_settings_are_attributed_not_copied_and_failed_append_blocks_the_edit(self):
        with isolated_hermes_home(fresh=True):
            save_settings({"repos": {"acme-app": {"repo": "acme/app", "slug": "acme-app", "default_branch": "main"}}})
            for actor, branch in (("orchestrator", "dev"), ("cli", "private-branch"), ("cli", "private-branch")):
                update_repo("acme-app", default_branch=branch, actor=actor)
            events = ledger.read("repo:acme-app")
            self.assertEqual([e.actor for e in events], ["orchestrator", "owner"])
            self.assertEqual(events[-1].data, {"kind": "update_repo", "updated_fields": ["default_branch"]})
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("offline")), self.assertRaises(ledger.LedgerUnavailable):
                update_repo("acme-app", default_branch="main", actor="cli")
            self.assertEqual(get_repo("acme-app")["default_branch"], "private-branch")

    def test_proof_retains_counts_not_hidden_names(self):
        with isolated_hermes_home(fresh=True):
            reply = written_result(dict(existing=False, profile=dict(routes=[], cli_commands=[])), {"slug": "app"},
                                   dict(base_commit="a" * 40, stack="python", feature_map=[], hooks=[{"name": "test_secret_name"}]),
                                   None, dict(workstream="ws", card_id=None, force=False))
            event, = ledger.read("ws")
            self.assertEqual(event.id, reply["trail_decision_id"])
            self.assertEqual(event.data["hooks"], 1)
            self.assertNotIn("test_secret_name", str(event))


class Export(unittest.TestCase):
    def test_failure_then_restart_live_and_manual_share_the_same_delivery(self):
        with isolated_hermes_home(fresh=True) as home, _collector("error") as server, _env():
            _write_settings(home, otlp_export="both", otlp_endpoint=server.url)
            first = note("private-stream")
            sinks.drain()
            self.assertEqual(len(_lines(home)), 1)
            server.mode = "ok"
            second = note("private-stream")
            with _traces(home).open("ab") as fp:
                fp.write(b'{"resourceSpans":')
            for _ in range(2):
                subprocess.run([sys.executable, "-B", "-c", BIND_FILTER + "from factonio.runtime.otlp_sinks import drain; drain()"],
                               cwd=PLUGIN_ROOT / "src", check=True, timeout=15)
            export, = sinks.export_workstreams()
            self.assertEqual(sinks.send_lines(sinks.export_traces_url(), [export.line]), {"sent": 0, "failed": 0})
            self.assertEqual([headers["idempotency-key"] for _, headers, _ in server.requests], [first.id, first.id, second.id])
            self.assertEqual([body.decode() for _, _, body in server.requests[1:]], _lines(home))
            self.assertEqual([_spans(line)[0] for line in _lines(home)], _spans(export.line))
            for forbidden in ("test_secret_name", "private-stream", "secret-value", "/private/", "secret-result"):
                self.assertNotIn(forbidden, export.line)
            self.assertEqual(stat.S_IMODE(_traces(home).stat().st_mode), 0o600)

    def test_lost_ack_retries_with_same_key_and_bytes(self):
        with isolated_hermes_home(fresh=True) as home, _collector() as server, _env():
            _write_settings(home, otlp_export="http", otlp_endpoint=server.url)
            event = note("app")
            with mock.patch.object(sinks, "_write_all", side_effect=OSError), self.assertLogs("factonio.otlp", "WARNING"):
                sinks.drain()
            sinks.drain()
            with mock.patch.object(ledger, "histories", side_effect=AssertionError("idle read")):
                sinks.drain()
            self.assertEqual(len(server.requests), 2)
            self.assertEqual(server.requests[0], server.requests[1])
            self.assertEqual(server.requests[0][1]["idempotency-key"], event.id)

    def test_concurrent_drains_and_off(self):
        with isolated_hermes_home(fresh=True) as home:
            for _ in range(12):
                note("app")
            sinks.drain()
            self.assertFalse(_traces(home).exists())
            _write_settings(home, otlp_export="file")
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: sinks.drain(), range(8)))
            self.assertEqual(len(_lines(home)), 12)
            self.assertEqual(len({_spans(line)[0]["spanId"] for line in _lines(home)}), 12)
