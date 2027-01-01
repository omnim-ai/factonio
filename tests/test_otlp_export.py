"""Live OTLP shells (`runtime/otlp_sinks.py`): settings read, JSONL file sink, HTTP sink against a local stub collector,
trail / Kanban listeners, plugin wiring, the owner-only `hermes factonio telemetry` CLI and the read-only on-demand
`hermes factonio trail export-otlp` (stdout / `--out` / `--send` / `--json`)."""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import logging
import os
import stat
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import trail
from factonio.adapters.reports import register_builtin_report_parsers
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.metrics import otlp as o
from factonio.runtime import otlp_sinks as sinks

register_builtin_report_parsers()
trail.add_written_listener(sinks.on_decision_written)
WS = "acme-svc-ws"
SHA = "ab" * 20
SECRET = "s3cr3t-token-value"


def _parse(text: str) -> dict[str, Any]:
    return dict(REPORT_PARSER_REGISTRY.get("otel_traces").parse(text.encode()).metrics)


def _spans(line: str) -> list[dict[str, Any]]:
    return json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _write_settings(home: Path, **settings: str) -> None:
    body = "".join(f"        {k}: {json.dumps(v)}\n" for k, v in settings.items())
    (home / "config.yaml").write_text(f"plugins:\n  entries:\n    factonio:\n      settings:\n{body}", encoding="utf-8")


def _traces(home: Path) -> Path:
    return home / "plugin-data" / "factonio" / "traces" / "factory-traces.jsonl"


def _lines(home: Path) -> list[str]:
    path = _traces(home)
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


class _Collector:
    """A local stub OTLP/HTTP collector: records requests; ``mode`` picks the response."""

    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.requests: list[tuple[str, dict[str, str], bytes]] = []
        self.release = threading.Event()
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server API
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                collector.requests.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                if collector.mode == "hang":
                    collector.release.wait(10)
                    return
                status = {"ok": 200, "redirect": 302, "error": 500}[collector.mode]
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", f"{collector.url}/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - http.server API
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@contextlib.contextmanager
def _collector(mode: str = "ok") -> Iterator[_Collector]:
    server = _Collector(mode)
    try:
        yield server
    finally:
        server.close()


@contextlib.contextmanager
def _env(**values: Optional[str]) -> Iterator[None]:
    keys = (*o.AUTH_HEADER_ENV_VARS, *o.COMPRESSION_ENV_VARS)
    with mock.patch.dict(os.environ, {k: v for k, v in values.items() if v is not None}):
        for key in keys:
            if values.get(key) is None:
                os.environ.pop(key, None)
        yield


def _decision(**kw: Any) -> dict[str, Any]:
    row = {"id": "d_abc", "ts": "2026-12-10T08:00:00.000000Z", "workstream": WS, "decision": "spawn_build",
           "phase": "build", "result": "", "card_id": "t_1", "why": "secret why", "evidence": {}}
    return {**row, **kw}


class TestFileSink(unittest.TestCase):
    def test_creates_private_parents_and_file_and_appends_lines(self):
        with isolated_hermes_home() as home:
            path = str(home / "a" / "b" / "t.jsonl")
            self.assertTrue(sinks.append_line(path, '{"x":1}'))
            self.assertTrue(sinks.append_line(path, '{"x":2}'))
            self.assertEqual(Path(path).read_text(), '{"x":1}\n{"x":2}\n')
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(home / "a" / "b").st_mode) & 0o077, 0)

    def test_every_missing_parent_is_0700_under_umask_022_and_existing_ancestors_untouched(self):
        with isolated_hermes_home() as home:
            existing = home / "existing"
            old = os.umask(0o022)
            try:
                existing.mkdir()
                before_mode = stat.S_IMODE(existing.stat().st_mode)
                self.assertTrue(sinks.append_line(str(existing / "deep" / "nested" / "traces.jsonl"), "{}"))
            finally:
                os.umask(old)
            modes = {p: stat.S_IMODE(os.stat(existing / p).st_mode)
                     for p in ("deep", "deep/nested", "deep/nested/traces.jsonl")}
            self.assertEqual(modes, {"deep": 0o700, "deep/nested": 0o700, "deep/nested/traces.jsonl": 0o600})
            self.assertEqual((before_mode, stat.S_IMODE(existing.stat().st_mode)), (0o755, 0o755))

    def test_refuses_symlink_non_regular_and_multiline_targets(self):
        with isolated_hermes_home() as home:
            victim = home / "victim.txt"
            victim.write_text("keep\n")
            link = home / "link.jsonl"
            link.symlink_to(victim)
            fifo = home / "fifo.jsonl"
            os.mkfifo(fifo)
            with self.assertLogs("factonio.otlp", "WARNING"):
                self.assertFalse(sinks.append_line(str(link), "{}"))
            sinks._WARNED.clear()
            self.assertFalse(sinks.append_line(str(home), "{}"))
            self.assertFalse(sinks.append_line(str(fifo), "{}"))
            self.assertFalse(sinks.append_line(str(home / "x.jsonl"), "{}\n{}"))
            self.assertEqual(victim.read_text(), "keep\n")
            self.assertFalse((home / "x.jsonl").exists())

    def test_concurrent_live_payloads_form_one_orphan_free_report(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")

            def emit(n: int) -> None:
                sinks.on_decision_written(_decision(id=f"d_{n:04d}", card_id=f"t_{n % 3}"))

            threads = [threading.Thread(target=emit, args=(n,)) for n in range(40)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            lines = _lines(home)
            self.assertEqual(len(lines), 40)
            metrics = _parse("\n".join(lines) + "\n")
            self.assertEqual((metrics["spans"], metrics["orphan_spans"]), (40, 0))
            self.assertEqual(stat.S_IMODE(os.stat(_traces(home)).st_mode), 0o600)


class TestSettingsAndListeners(unittest.TestCase):
    def test_off_by_default_creates_no_traces_dir(self):
        with isolated_hermes_home() as home:
            trail.log_decision("note", workstream=WS, why="w")
            sinks.on_otlp_task_completed(task_id="t_x", assignee="factonio")
            self.assertEqual(sinks.current_settings().export, "off")
            self.assertFalse((home / "plugin-data" / "factonio" / "traces").exists())
            _write_settings(home, otlp_export="bogus", otlp_file_path=str(home / "t.jsonl"))
            trail.log_decision("note", workstream=WS, why="w")
            self.assertFalse((home / "t.jsonl").exists())

    def test_corrupt_config_is_off_and_settings_follow_rewrites(self):
        with isolated_hermes_home() as home:
            (home / "config.yaml").write_text("plugins: [unclosed\n", encoding="utf-8")
            settings = sinks.current_settings()
            self.assertEqual((settings.export, settings.file_enabled, settings.http_enabled), ("off", False, False))
            self.assertIn("config.yaml is unreadable; trace export is off", settings.warnings)
            _write_settings(home, otlp_export="file")
            self.assertTrue(sinks.current_settings().file_enabled)
            self.assertEqual(sinks.current_settings().file_path, str(_traces(home)))

    def test_stored_tilde_file_path_expands_under_home_and_unknown_user_fails_closed(self):
        with isolated_hermes_home() as home, mock.patch.dict(os.environ, {"HOME": str(home)}):
            _write_settings(home, otlp_export="file", otlp_file_path="~/traces/factory.jsonl")
            settings = sinks.current_settings()
            target = home / "traces" / "factory.jsonl"
            self.assertEqual((settings.file_enabled, settings.file_path, settings.file_source),
                             (True, str(target), "custom"))
            trail.log_decision("note", workstream=WS, why="w")
            self.assertEqual(len(target.read_text(encoding="utf-8").splitlines()), 1)
            raw = {"otlp_file_path": "~/t.jsonl"}
            self.assertEqual(sinks._expand_otlp_file_path(raw)["otlp_file_path"], str(home / "t.jsonl"))
            self.assertEqual(raw, {"otlp_file_path": "~/t.jsonl"})
            _write_settings(home, otlp_export="file", otlp_file_path="~nonexistentuser_factonio/t.jsonl")
            settings = sinks.current_settings()
            self.assertEqual((settings.file_enabled, settings.file_source), (False, "invalid"))
            for bad in ("~/new-directory/", "~/control\n", "~/control\r", "~/control\t", "~/bad\x00.jsonl"):
                _write_settings(home, otlp_export="file", otlp_file_path=bad)
                settings = sinks.current_settings()
                self.assertEqual((bad, settings.file_enabled, settings.file_source), (bad, False, "invalid"))
            self.assertFalse((home / "new-directory").exists())

    def test_written_decisions_emit_once_and_replays_never_double_emit(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            row = trail.log_decision("spawn_build", workstream=WS, card_id="t_1", why=SECRET,
                                     idempotency_key="k-1", evidence={"note": SECRET})
            _, replayed = trail.log_decision_idempotent("spawn_build", workstream=WS, card_id="t_1", why=SECRET,
                                                        idempotency_key="k-1", evidence={"note": SECRET})
            self.assertTrue(replayed)
            trail.log_decision("note", why="no workstream")
            lines = _lines(home)
            self.assertEqual(len(lines), 1)
            self.assertNotIn(SECRET, lines[0])
            span = _spans(lines[0])[0]
            self.assertEqual(span["spanId"], o.span_id_for(WS, "live", "decision", row["id"]))
            self.assertEqual(_parse(lines[0] + "\n")["orphan_spans"], 0)

    def test_mechanical_verify_decision_emits_mv_span_with_hook_children(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            hooks = [{"name": "compileall", "kind": "static_check", "ok": True, "duration_s": 1.5},
                     {"name": "ruff", "kind": "static_check", "ok": False, "duration_s": 0.5}]
            from factonio.orchestrator.mechanical_verify import mv_log
            mv_log({"workstream": WS, "local": False, "pr": 7, "unit": None, "slug": "acme-sample"},
                   {"status": "fail", "hook_results": hooks, "duration_s": 3.0, "head_sha": SHA, "pr_number": 7},
                   impl_card_id="t_1", actor="system")
            (line,) = _lines(home)
            spans = _spans(line)
            self.assertEqual([s["name"] for s in spans], ["mechanical_verify", "compileall", "ruff"])
            self.assertTrue(all(s["parentSpanId"] == spans[0]["spanId"] for s in spans[1:]))
            attrs = {a["key"]: a["value"] for a in spans[0]["attributes"]}
            self.assertEqual((attrs["vcs.change.id"], attrs["vcs.ref.head.revision"]),
                             ({"stringValue": "7"}, {"stringValue": SHA}))
            metrics = _parse(line + "\n")
            self.assertEqual((metrics["spans"], metrics["orphan_spans"]), (3, 0))

    def test_listener_failures_never_break_the_trail(self):
        def boom(row: dict[str, Any]) -> None:
            raise RuntimeError("listener exploded")

        with isolated_hermes_home():
            trail.add_written_listener(boom)
            try:
                with mock.patch.object(sinks, "emit", side_effect=RuntimeError("x")):
                    row = trail.log_decision("note", workstream=WS, why="w")
            finally:
                trail.decisions._WRITTEN_LISTENERS.remove(boom)
            self.assertTrue(row["id"].startswith("d_"))

    def test_register_wires_trail_listener_and_kanban_hooks(self):
        import factonio

        ctx = mock.MagicMock()
        factonio._register_otlp_hooks(ctx)
        registered = {c.args[0]: c.args[1] for c in ctx.register_hook.call_args_list}
        self.assertEqual(registered, {"kanban_task_completed": sinks.on_otlp_task_completed,
                                      "kanban_task_blocked": sinks.on_otlp_task_blocked,
                                      "on_kanban_worker_exited": sinks.on_otlp_worker_exited})
        self.assertIn(sinks.on_decision_written, trail.decisions._WRITTEN_LISTENERS)


def _card(*, assignee: str = "factonio", claim: bool = True) -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        tid = kb.create_task(conn, title="[build] Token bucket", body="- Unit: `token-bucket`\nsecret body",
                             assignee=assignee, created_by="factonio", tenant=WS, skills=["factonio:build"])
        if claim:
            assert kb.claim_task(conn, tid) is not None
    return tid


class TestKanbanListeners(unittest.TestCase):
    def test_card_events_emit_one_payload_for_factonio_cards_only(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            tid, other = _card(), _card(assignee="default")
            sinks.on_otlp_task_completed(task_id=tid, assignee="factonio", run_id=None)
            sinks.on_otlp_task_blocked(task_id=other, assignee="default")
            sinks.on_otlp_worker_exited(task_id=tid, assignee="factonio", exit_kind="clean_exit")
            sinks.on_otlp_task_blocked(task_id="t_missing", assignee="factonio")
            sinks.on_otlp_worker_exited(task_id=tid, assignee="factonio", exit_kind="crashed")
            lines = _lines(home)
            self.assertEqual(len(lines), 2)
            first, second = (_spans(line)[0] for line in lines)
            self.assertEqual(first["name"], "build/token-bucket")
            self.assertEqual(second["status"], {"code": o.STATUS_CODE_ERROR})
            self.assertNotIn("Token bucket", "".join(lines))
            self.assertEqual(_parse("\n".join(lines) + "\n")["orphan_spans"], 0)

    def test_blocking_a_ready_card_without_a_run_emits_one_span_per_block(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            tid = _card(claim=False)
            for n in range(2):  # the re-block after an unblock is a distinct event (it routes to triage)
                with connect_closing() as conn:
                    self.assertTrue(not n or kb.unblock_task(conn, tid))
                    self.assertTrue(kb.block_task(conn, tid))
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (tid,))
                                     .fetchone()[0], 0)
                    event_id = conn.execute("SELECT MAX(id) FROM task_events WHERE task_id = ?",
                                            (tid,)).fetchone()[0]
                sinks.on_otlp_task_blocked(task_id=tid, assignee="factonio", run_id=None, board=None)
                (span,) = _spans(_lines(home)[-1])
                self.assertEqual(span["spanId"], o.span_id_for(WS, "live", "card", tid, f"event-{event_id}", "blocked"))
                attrs = {a["key"]: a["value"] for a in span["attributes"]}
                self.assertEqual(attrs["cicd.pipeline.task.run.id"], {"stringValue": f"{tid}/event-{event_id}"})
            metrics = _parse("\n".join(_lines(home)) + "\n")
            self.assertEqual((metrics["spans"], metrics["orphan_spans"]), (2, 0))

    def test_kanban_handlers_swallow_every_error(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            with mock.patch.object(sinks, "_load_card", side_effect=RuntimeError("db gone")):
                self.assertIsNone(sinks.on_otlp_task_completed(task_id="t_1", assignee="factonio"))
            self.assertIsNone(sinks.on_otlp_task_blocked(task_id=None, assignee="factonio"))


class TestHttpSink(unittest.TestCase):
    def setUp(self) -> None:
        sinks._WARNED.clear()

    def test_posts_json_with_env_headers_and_precedence(self):
        traces = f"Authorization=Bearer%20{SECRET},X-Team=traces,content-type=text/plain"
        with _collector() as server, _env(OTEL_EXPORTER_OTLP_TRACES_HEADERS=traces,
                                          OTEL_EXPORTER_OTLP_HEADERS="x-team=generic,X-Org=acme"), \
                self.assertLogs("factonio.otlp", "WARNING") as logs:
            self.assertTrue(sinks.post_request(f"{server.url}/v1/traces", b'{"a":1}', timeout=2))
            path, headers, body = server.requests[0]
        self.assertEqual((path, body), ("/v1/traces", b'{"a":1}'))
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual((headers["authorization"], headers["x-team"], headers["x-org"]),
                         (f"Bearer {SECRET}", "traces", "acme"))
        self.assertNotIn("content-encoding", headers)
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_non_ascii_header_values_reach_the_collector_as_exact_utf8_bytes(self):
        env = _env(OTEL_EXPORTER_OTLP_TRACES_HEADERS="X-Team=%E6%9D%B1%E4%BA%AC,X-Note=caf%C3%A9")
        with _collector() as server, env:
            self.assertTrue(sinks.post_request(server.url, b"{}", timeout=2))
            _, headers, _ = server.requests[0]
        # http.server decodes header bytes as Latin-1, so re-encoding recovers the exact wire bytes.
        self.assertEqual(headers["x-team"].encode("latin-1"), "東京".encode("utf-8"))
        self.assertEqual(headers["x-note"].encode("latin-1"), "café".encode("utf-8"))

    def test_gzip_compression(self):
        with _collector() as server, _env(OTEL_EXPORTER_OTLP_COMPRESSION="gzip"):
            self.assertTrue(sinks.post_request(server.url, b'{"a":1}', timeout=2))
            _, headers, body = server.requests[0]
        self.assertEqual(headers["content-encoding"], "gzip")
        self.assertEqual(gzip.decompress(body), b'{"a":1}')

    def test_redirects_errors_refusals_and_bad_urls_fail_without_raising(self):
        with _collector("redirect") as server, _env(), self.assertLogs("factonio.otlp", "WARNING"):
            self.assertFalse(sinks.post_request(f"{server.url}/v1/traces", b"{}", timeout=2))
            self.assertEqual([p for p, _, _ in server.requests], ["/v1/traces"])
        sinks._WARNED.clear()
        with _collector("error") as server, _env():
            self.assertFalse(sinks.post_request(server.url, b"{}", timeout=2))
        with _collector() as server:
            url = server.url
        for bad in (url, "file:///etc/passwd", f"http://user:{SECRET}@127.0.0.1/"):
            self.assertFalse(sinks.post_request(bad, b"{}", timeout=1))

    def test_hanging_collector_never_blocks_or_fails_a_command(self):
        with isolated_hermes_home() as home, _collector("hang") as server, _env():
            _write_settings(home, otlp_export="http", otlp_endpoint=server.url)
            started = time.monotonic()
            row = trail.log_decision("note", workstream=WS, why="w")
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertTrue(row["id"])
            self.assertFalse(sinks.flush(timeout=0.2))
            self.assertTrue(sinks.flush(timeout=5))
            self.assertFalse((home / "plugin-data" / "factonio" / "traces").exists())

    def test_live_http_and_file_sinks_send_the_same_payload(self):
        with isolated_hermes_home() as home, _collector() as server, _env():
            _write_settings(home, otlp_export="both", otlp_endpoint=server.url)
            trail.log_decision("note", workstream=WS, why="w")
            self.assertTrue(sinks.flush(timeout=5))
            (line,) = _lines(home)
            self.assertEqual([(p, b) for p, _, b in server.requests], [("/v1/traces", line.encode())])

    def test_queue_overflow_drops_payloads(self):
        with mock.patch.object(sinks, "_QUEUE") as q, mock.patch.object(sinks, "_ensure_sender"), \
                self.assertLogs("factonio.otlp", "WARNING") as logs:
            import queue

            q.put_nowait.side_effect = queue.Full
            sinks._enqueue("http://127.0.0.1:1/v1/traces", b"{}")
        self.assertIn("dropped a payload", logs.output[0])


class TestTelemetryCli(unittest.TestCase):
    @staticmethod
    def _run(*argv: str) -> tuple[int, str, str]:
        from factonio.entrypoints.commands import handle_cli, setup_parser

        parser = argparse.ArgumentParser(prog="hermes factonio")
        setup_parser(parser)
        out, err, code = io.StringIO(), io.StringIO(), 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                handle_cli(parser.parse_args(list(argv)), PLUGIN_ROOT)
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    def test_read_only_status_defaults(self):
        with isolated_hermes_home() as home, _env(OTEL_EXPORTER_OTLP_HEADERS=f"a={SECRET},b=2"):
            code, out, _ = self._run("telemetry", "--json")
            res = json.loads(out)
            self.assertEqual(set(res), {"ok", "updated", "otlp_export", "otlp_endpoint", "otlp_file", "sinks",
                                        "auth_header_env", "auth_headers_configured", "compression", "warnings",
                                        "otlp_spec_version"})
            self.assertEqual((code, res["ok"], res["otlp_export"], res["sinks"]),
                             (0, True, {"value": None, "effective": "off", "source": "default"},
                              {"file": False, "http": False}))
            self.assertEqual((res["otlp_endpoint"], res["otlp_file"], res["auth_headers_configured"], res["updated"]),
                             ({"value": None, "traces_url": None, "source": "default"},
                              {"path": str(_traces(home)), "source": "default"}, 2, []))
            self.assertNotIn(SECRET, out)
            code, out, _ = self._run("telemetry")
            self.assertEqual(code, 0)
            self.assertIn("OTLP trace export: off (default)", out)
            self.assertFalse((home / "config.yaml").exists())

    def test_owner_writes_and_clears_every_setting(self):
        with isolated_hermes_home() as home, _env():
            target = str(home / "custom" / "t.jsonl")
            code, out, _ = self._run("telemetry", "--export", "both", "--endpoint", "https://otel.example:4318/base",
                                     "--file-path", target, "--json")
            res = json.loads(out)
            self.assertEqual((code, res["updated"]), (0, ["otlp_endpoint", "otlp_export", "otlp_file_path"]))
            self.assertEqual((res["otlp_export"], res["otlp_endpoint"], res["otlp_file"], res["sinks"]),
                             ({"value": "both", "effective": "both", "source": "global"},
                              {"value": "https://otel.example:4318/base",
                               "traces_url": "https://otel.example:4318/base/v1/traces", "source": "global"},
                              {"path": target, "source": "custom"}, {"file": True, "http": True}))
            code, out, _ = self._run("--json", "telemetry", "--clear-endpoint", "--clear-file-path")
            res = json.loads(out)
            self.assertEqual((code, res["otlp_endpoint"]["source"], res["otlp_file"]["source"], res["sinks"]),
                             (0, "default", "default", {"file": True, "http": False}))
            self.assertIn("otlp_export needs otlp_endpoint for HTTP trace export", res["warnings"])
            code, out, _ = self._run("telemetry", "--export", "off")
            self.assertEqual(code, 0)
            self.assertIn("Updated otlp_export", out)
            self.assertEqual(sinks.current_settings().export, "off")

    def test_quoted_tilde_file_path_validates_under_home_and_unknown_user_is_refused(self):
        with isolated_hermes_home() as home, _env(HOME=str(home)):
            code, out, _ = self._run("telemetry", "--export", "file", "--file-path", "~/traces/cli.jsonl", "--json")
            res = json.loads(out)
            self.assertEqual((code, res["updated"], res["otlp_file"], res["sinks"]["file"]),
                             (0, ["otlp_export", "otlp_file_path"],
                              {"path": str(home / "traces" / "cli.jsonl"), "source": "custom"}, True))
            before = (home / "config.yaml").read_bytes()
            for bad in ("~nonexistentuser_factonio/t.jsonl", "~/new-directory/", "~/control\n", "~/control\r",
                        "~/control\t"):
                code, out, _ = self._run("telemetry", "--file-path", bad, "--json")
                self.assertEqual((bad, code, json.loads(out)["ok"]), (bad, 1, False))
                self.assertEqual((home / "config.yaml").read_bytes(), before)
            self.assertFalse((home / "new-directory").exists())

    def test_invalid_values_exit_1_and_write_nothing(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            before = (home / "config.yaml").read_bytes()
            for argv in (("--endpoint", f"https://user:{SECRET}@otel.example"), ("--export", "verbose"),
                         ("--file-path", "relative/t.jsonl"), ("--endpoint", f"http://h/?{SECRET}")):
                code, out, _ = self._run("telemetry", *argv, "--json")
                self.assertEqual((code, json.loads(out)["ok"]), (1, False), argv)
                self.assertNotIn(SECRET, out)
            self.assertEqual((home / "config.yaml").read_bytes(), before)
            (home / "config.yaml").write_text("plugins: [unclosed\n", encoding="utf-8")
            code, _, err = self._run("telemetry", "--export", "file")
            self.assertEqual(code, 1)
            self.assertIn("unreadable", err)

    def test_worker_context_refuses_writes_before_validation_but_allows_reads(self):
        from factonio.entrypoints import commands

        with isolated_hermes_home() as home, mock.patch.object(commands, "in_worker_context", return_value=True):
            for argv in (("--endpoint", f"https://user:{SECRET}@x"), ("--export", "file"), ("--clear-file-path",)):
                code, out, _ = self._run("telemetry", *argv, "--json")
                self.assertEqual(code, 1, argv)
                self.assertIn("owner-only", json.loads(out)["error"])
                self.assertNotIn(SECRET, out)
            self.assertFalse((home / "config.yaml").exists())
            code, out, _ = self._run("telemetry", "--json")
            self.assertEqual((code, json.loads(out)["otlp_export"]["effective"]), (0, "off"))


def _run(*argv: str) -> tuple[int, str, str]:
    return TestTelemetryCli._run(*argv)


OTHER_WS = "zeta-ws"


def _seed(home: Path) -> dict[str, str]:
    """Two Workstreams: WS on registered `acme/svc` (a done Build Card with an MV decision and hooks, an archived
    verify Card, a loose decision) and OTHER_WS on unregistered `other/repo`; plus a blank-Workstream decision."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.config.config import save_repos_store

    save_repos_store({"acme-svc": {"slug": "acme-svc", "repo": "acme/svc"}})
    trail.log_decision("start_workstream", workstream=WS, repo_slug="acme-svc", evidence={"mode": "feature"},
                       why=SECRET)
    trail.log_decision("start_workstream", workstream=OTHER_WS, repo_slug="other/repo", why="w")
    with connect_closing() as conn:
        build = kb.create_task(conn, title="[build] Token bucket", body=f"- Unit: `token-bucket`\n{SECRET}",
                               assignee="factonio", created_by="factonio", tenant=WS, skills=["factonio:build"])
        verify = kb.create_task(conn, title="[verify:code] Token bucket", body=SECRET, assignee="factonio",
                                created_by="factonio", tenant=WS, skills=["factonio:verify-code"])
        kb.create_task(conn, title="[build] other", body="x", assignee="default", created_by="x", tenant=WS)
        kb.create_task(conn, title="[build] Z", body="- Unit: `z`", assignee="factonio", created_by="factonio",
                       tenant=OTHER_WS, skills=["factonio:build"])
        assert kb.claim_task(conn, build) is not None
        assert kb.complete_task(conn, build, summary=SECRET)
        assert kb.archive_task(conn, verify)
    trail.log_decision("spawn_build", workstream=WS, card_id=build, why=SECRET, evidence={"prompt": SECRET})
    hooks = [{"name": "compileall", "ok": True, "duration_s": 1.0}, {"name": "ruff", "ok": False, "duration_s": 0.5}]
    from tests._repo_fixtures import seed_checks
    seed_checks(WS, {"status": "fail", "hook_results": hooks, "duration_s": 3.0, "head_sha": SHA, "pr_number": 7,
                     "diff": SECRET}, card_id=build)
    trail.log_decision("note", workstream=WS, why=SECRET)
    trail.log_decision("note", why="blank workstream")
    return {"build": build, "verify": verify}


def _tree(home: Path) -> dict[str, tuple[int, str]]:
    """Every file under ``home`` with its size and content hash (the read-only invariant)."""
    return {str(p.relative_to(home)): (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(home.rglob("*")) if p.is_file() and not p.name.endswith(("-shm", "-wal"))}


class TestTrailExportOtlp(unittest.TestCase):
    def setUp(self) -> None:
        sinks._WARNED.clear()

    def test_stdout_export_is_a_complete_deterministic_leak_free_tree(self):
        with isolated_hermes_home() as home:
            cards = _seed(home)
            before = _tree(home)
            code, out, err = _run("trail", "export-otlp")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(_run("trail", "export-otlp")[1], out)
            self.assertEqual(_tree(home), before)
            self.assertFalse((home / "config.yaml").exists())
            self.assertFalse((home / "plugin-data" / "factonio" / "traces").exists())
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        metrics = _parse(out)
        self.assertEqual((metrics["spans"], metrics["orphan_spans"]), (8, 0))
        for needle in (SECRET, "Token bucket", "blank workstream", "prompt", "diff"):
            self.assertNotIn(needle, out)
        ws_spans, other_spans = (_spans(line) for line in lines)
        self.assertEqual({s["traceId"] for s in ws_spans}, {o.trace_id_for(WS)})
        self.assertEqual({s["traceId"] for s in other_spans}, {o.trace_id_for(OTHER_WS)})
        by_id = {s["spanId"]: s for s in ws_spans}
        root, build, verify = (o.span_id_for(WS, "workstream"), o.span_id_for(WS, "card", cards["build"]),
                               o.span_id_for(WS, "card", cards["verify"]))
        parents = {s["name"]: s.get("parentSpanId") for s in ws_spans}
        self.assertEqual(parents, {"RUN factonio feature": None, "build/token-bucket": root, "verify-code": root,
                                   "mechanical_verify": build, "compileall": parents["compileall"],
                                   "ruff": parents["ruff"]})
        mv = next(s for s in ws_spans if s["name"] == "mechanical_verify")
        self.assertEqual((parents["compileall"], parents["ruff"]), (mv["spanId"], mv["spanId"]))
        mv_run = {a["key"]: a["value"] for a in mv["attributes"]}["cicd.pipeline.task.run.id"]["stringValue"]
        self.assertEqual((len(by_id), by_id[verify]["name"], mv["spanId"]),
                         (6, "verify-code", o.span_id_for(WS, "mv", mv_run)))
        root_attrs = {a["key"]: a["value"] for a in by_id[root]["attributes"]}
        self.assertEqual((root_attrs["factonio.repo"], root_attrs["vcs.repository.url.full"]),
                         ({"stringValue": "acme/svc"}, {"stringValue": "https://github.com/acme/svc"}))
        self.assertEqual([e["name"] for e in by_id[build]["events"]],
                         ["factonio.decision.spawn_build", "factonio.decision.mechanical_verify"])
        self.assertEqual([e["name"] for e in by_id[root]["events"]],
                         ["factonio.decision.start_workstream", "factonio.decision.note"])
        other_root = {a["key"]: a["value"] for a in other_spans[0]["attributes"]}
        self.assertEqual(other_root["factonio.repo"], {"stringValue": "other/repo"})
        self.assertNotIn("vcs.repository.url.full", other_root)

    def test_json_envelope_workstream_and_repo_filters(self):
        with isolated_hermes_home() as home:
            _seed(home)
            _write_settings(home, otlp_export="off")
            code, out, _ = _run("trail", "export-otlp", "--workstream", WS, "--json")
            res = json.loads(out)
            self.assertEqual(code, 0)
            self.assertEqual(set(res), {"ok", "workstreams", "spans", "events", "out", "send", "requests"})
            self.assertEqual(res["workstreams"], [{"workstream": WS, "trace_id": o.trace_id_for(WS), "spans": 6,
                                                   "events": 4}])
            self.assertEqual((res["ok"], res["spans"], res["events"], res["out"], res["send"]),
                             (True, 6, 4, None, None))
            stdout = _run("trail", "export-otlp", "--workstream", WS)[1]
            self.assertEqual(res["requests"], [json.loads(stdout)])
            for repo, expected in (("acme/svc", [WS]), ("ACME-SVC", [WS]), ("other/repo", [OTHER_WS])):
                code, out, _ = _run("--json", "trail", "export-otlp", "--repo", repo)
                self.assertEqual((repo, code, [w["workstream"] for w in json.loads(out)["workstreams"]]),
                                 (repo, 0, expected))
            for argv in (("--repo", "acme/unknown"), ("--workstream", "missing-ws"),
                         ("--workstream", OTHER_WS, "--repo", "acme/svc")):
                code, out, _ = _run("trail", "export-otlp", *argv, "--json")
                self.assertEqual((argv, code, json.loads(out)["ok"]), (argv, 1, False))
        with isolated_hermes_home():
            code, _, err = _run("trail", "export-otlp")
            self.assertEqual(code, 1)
            self.assertIn("no matching Workstream", err)

    def test_repo_filter_matches_trail_only_and_card_only_workstreams(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.config.config import save_repos_store

        with isolated_hermes_home():
            save_repos_store({"omnim-ai-factonio": {"slug": "omnim-ai-factonio", "repo": "omnim-ai/factonio"},
                              "acme-lib": {"slug": "acme-lib", "repo": "acme/lib"}})
            trail.log_decision("note", workstream="trail-only-ws", repo_slug="omnim-ai-factonio", why="w")
            trail.log_decision("note", workstream="lib-trail-ws", repo_slug="acme-lib", why="w")
            with connect_closing() as conn:
                kb.create_task(conn, title="[build] c", body="- Repository: `omnim-ai/factonio`\n- Unit: `c`",
                               assignee="factonio", created_by="factonio", tenant="card-only-ws",
                               skills=["factonio:build"])
            for repo in ("omnim-ai/factonio", "omnim-ai-factonio", "OMNIM-AI/Factonio"):
                code, out, _ = _run("--json", "trail", "export-otlp", "--repo", repo)
                self.assertEqual((repo, code, [w["workstream"] for w in json.loads(out)["workstreams"]]),
                                 (repo, 0, ["card-only-ws", "trail-only-ws"]))
            code, out, _ = _run("--json", "trail", "export-otlp", "--repo", "acme-lib")
            self.assertEqual((code, [w["workstream"] for w in json.loads(out)["workstreams"]]), (0, ["lib-trail-ws"]))
            root = _spans(_run("trail", "export-otlp", "--workstream", "trail-only-ws")[1])[0]
            self.assertEqual({a["key"]: a["value"] for a in root["attributes"]}["factonio.repo"],
                             {"stringValue": "omnim-ai/factonio"})
            for repo in ("omnim-ai/unknown", "omnim-ai"):
                code, out, _ = _run("trail", "export-otlp", "--repo", repo, "--json")
                self.assertEqual((repo, code, json.loads(out)["ok"]), (repo, 1, False))

    def test_out_writes_atomically_private_and_refuses_unsafe_targets(self):
        with isolated_hermes_home() as home:
            _seed(home)
            stdout = _run("trail", "export-otlp")[1]
            target = home / "exports" / "factory.jsonl"
            target.parent.mkdir()
            old = os.umask(0o022)
            try:
                code, out, _ = _run("trail", "export-otlp", "--out", str(target))
                self.assertEqual((code, out), (0, f"Exported 2 Workstream(s) (8 spans, 5 events) to {target}.\n"))
                self.assertEqual(target.read_text(encoding="utf-8"), stdout)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                target.write_text("stale\n")
                os.chmod(target, 0o600)
                code, out, _ = _run("trail", "export-otlp", "--out", str(target), "--json")
            finally:
                os.umask(old)
            res = json.loads(out)
            self.assertEqual((code, res["out"], res["requests"]), (0, str(target), None))
            self.assertEqual(target.read_text(encoding="utf-8"), stdout)
            code, _, _ = _run("trail", "export-otlp", "--out", "~/home.jsonl")
            self.assertEqual((code, (home.parent / "home.jsonl").read_text(encoding="utf-8")), (0, stdout))
            victim = home / "victim.txt"
            victim.write_text("keep\n")
            (home / "link.jsonl").symlink_to(victim)
            bad = (str(home / "link.jsonl"), str(home / "exports"), str(home / "missing" / "t.jsonl"),
                   str(home / "exports") + "/", str(home / "ctl\n.jsonl"), str(home / "nul\x00.jsonl"),
                   "~nonexistentuser_factonio/t.jsonl", " ")
            for raw in bad:
                code, out, _ = _run("trail", "export-otlp", "--out", raw, "--json")
                self.assertEqual((raw, code, json.loads(out)["ok"]), (raw, 1, False))
            self.assertEqual(victim.read_text(), "keep\n")
            self.assertTrue((home / "link.jsonl").is_symlink())
            self.assertFalse((home / "missing").exists())
            self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["factory.jsonl"])

    def test_send_posts_each_line_with_headers_and_gzip_even_when_export_is_off(self):
        env = _env(OTEL_EXPORTER_OTLP_TRACES_HEADERS=f"Authorization=Bearer%20{SECRET},X-Team=%E6%9D%B1%E4%BA%AC",
                   OTEL_EXPORTER_OTLP_TRACES_COMPRESSION="gzip")
        with isolated_hermes_home() as home, _collector() as server, env:
            _seed(home)
            _write_settings(home, otlp_export="off", otlp_endpoint=server.url)
            stdout = _run("trail", "export-otlp")[1]
            code, out, err = _run("trail", "export-otlp", "--send", "--json")
            res = json.loads(out)
            self.assertEqual((code, res["ok"], res["send"]), (0, True, {"sent": 2, "failed": 0}))
            self.assertEqual([(p, gzip.decompress(b)) for p, _, b in server.requests],
                             [("/v1/traces", line.encode()) for line in stdout.splitlines()])
            headers = server.requests[0][1]
            self.assertEqual((headers["content-encoding"], headers["content-type"]), ("gzip", "application/json"))
            self.assertEqual(headers["x-team"].encode("latin-1"), "東京".encode("utf-8"))
            self.assertEqual(headers["authorization"], f"Bearer {SECRET}")
            self.assertNotIn(SECRET, out + err)
            code, out, err = _run("trail", "export-otlp", "--send", "--workstream", WS)
            self.assertEqual((code, out, err), (0, _run("trail", "export-otlp", "--workstream", WS)[1],
                                                "Sent 1 of 1 request(s) to the OTLP endpoint.\n"))
            self.assertFalse((home / "plugin-data" / "factonio" / "traces").exists())

    def test_send_failures_and_missing_endpoint_exit_1_without_leaking(self):
        env = _env(OTEL_EXPORTER_OTLP_HEADERS=f"Authorization={SECRET}")
        with isolated_hermes_home() as home, env:
            _seed(home)
            for mode in ("redirect", "error"):
                sinks._WARNED.clear()
                with _collector(mode) as server:
                    _write_settings(home, otlp_endpoint=server.url)
                    code, out, err = _run("trail", "export-otlp", "--send", "--json")
                    res = json.loads(out)
                    self.assertEqual((mode, code, res["ok"], res["send"]), (mode, 1, False, {"sent": 0, "failed": 2}))
                    self.assertEqual(res["error"], "2 of 2 OTLP request(s) failed")
                    self.assertNotIn(SECRET, out + err)
            with _collector() as server:
                url = server.url
            _write_settings(home, otlp_endpoint=url)
            target = home / "t.jsonl"
            code, out, err = _run("trail", "export-otlp", "--send", "--out", str(target))
            self.assertEqual(code, 1)
            self.assertIn("Sent 0 of 2 request(s)", out)
            self.assertIn("2 of 2 OTLP request(s) failed", err)
            for settings in ({}, {"otlp_endpoint": f"https://user:{SECRET}@otel.example"}):
                with _collector() as server:
                    _write_settings(home, otlp_export="both", **settings)
                    code, out, _ = _run("trail", "export-otlp", "--send", "--json", "--out", str(home / "n.jsonl"))
                    self.assertEqual((code, server.requests), (1, []))
                self.assertIn("no valid otlp_endpoint", json.loads(out)["error"])
                self.assertNotIn(SECRET, out)
            self.assertFalse((home / "n.jsonl").exists())

    def test_send_is_owner_only_and_refused_before_anything_is_sent(self):
        from factonio.entrypoints import commands

        with isolated_hermes_home() as home, _collector() as server, \
                mock.patch.object(commands, "in_worker_context", return_value=True):
            _seed(home)
            _write_settings(home, otlp_endpoint=server.url)
            code, out, _ = _run("trail", "export-otlp", "--send", "--json", "--out", str(home / "t.jsonl"))
            self.assertEqual(code, 1)
            self.assertIn("owner-only", json.loads(out)["error"])
            self.assertEqual(server.requests, [])
            self.assertFalse((home / "t.jsonl").exists())
            self.assertEqual(_run("trail", "export-otlp", "--json")[0], 0)

    def test_usage_errors_exit_2(self):
        with isolated_hermes_home() as home:
            _seed(home)
            for argv in (("--out", str(home / "t.jsonl")), ("--send",)):
                code, _, err = _run("trail", *argv)
                self.assertEqual((argv, code), (argv, 2))
                self.assertIn("require `hermes factonio trail export-otlp`", err)
            for argv in (("--audit",), ("--recall",), ("--query", "q"), ("--phase", "build"), ("--card", "t_1"),
                         ("--limit", "5"), ("--limit", "0"), ("--limit", "0", "--out", str(home / "t.jsonl")),
                         ("--markdown",)):
                code, out, _ = _run("trail", "export-otlp", *argv, "--json")
                self.assertEqual((argv, code, json.loads(out)["ok"]), (argv, 2, False))
                self.assertIn(argv[0], json.loads(out)["error"])
            code, out, _ = _run("trail", "export", "--json")
            self.assertEqual((code, json.loads(out)["error"]), (2, "invalid trail action (choose from export-otlp)"))
            self.assertFalse((home / "t.jsonl").exists())
            self.assertEqual(_run("trail", "--json")[0], 0)

    def test_cli_guide_trail_row_lists_the_export_action(self):
        guide = (PLUGIN_ROOT / "docs" / "cli-and-tools.md").read_text(encoding="utf-8")
        (row,) = [ln for ln in guide.splitlines() if ln.startswith("| `hermes factonio trail ")]
        self.assertIn("`hermes factonio trail [export-otlp] ", row)

    def test_corrupt_stores_fail_closed_with_no_partial_export(self):
        for store in ("trail", "kanban"):
            with isolated_hermes_home() as home:
                _seed(home)
                path = home / ("plugin-data/factonio/trail.db" if store == "trail" else "kanban.db")
                for suffix in ("-wal", "-shm"):
                    Path(f"{path}{suffix}").unlink(missing_ok=True)
                path.write_bytes(b"not a sqlite database" * 100)
                code, out, err = _run("trail", "export-otlp", "--out", str(home / "t.jsonl"))
                self.assertEqual((store, code, out), (store, 1, ""))
                self.assertTrue(err.startswith("Error: "))
                self.assertFalse((home / "t.jsonl").exists())


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
