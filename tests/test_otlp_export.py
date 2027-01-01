"""Live OTLP shells (`runtime/otlp_sinks.py`): settings read, JSONL file sink, HTTP sink against a local stub collector,
ledger delivery, plugin wiring, the owner-only `hermes factonio telemetry` CLI and the on-demand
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

from factonio import ledger
from tests._repo_fixtures import seed_build, seed_checks
from factonio.adapters.reports import register_builtin_report_parsers
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.metrics import otlp as o
from factonio.runtime import otlp_sinks as sinks

register_builtin_report_parsers()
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


def _note() -> ledger.Event:
    return ledger.append(WS, lambda _: [ledger.New("note.recorded", "owner", {"text": SECRET + "\n{}"})])[0]


def _tick(home: Path, path: Path) -> None:
    _write_settings(home, otlp_export="file", otlp_file_path=str(path))
    _note()
    sinks.drain()


class TestFileSink(unittest.TestCase):
    def test_creates_private_parents_and_file_and_appends_lines(self):
        with isolated_hermes_home() as home:
            path = home / "a" / "b" / "t.jsonl"
            _tick(home, path)
            _tick(home, path)
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(len({_spans(line)[0]["spanId"] for line in lines}), 2)
            self.assertNotIn(SECRET, path.read_text())
            self.assertEqual(stat.S_IMODE(Path(f"{path}.ack").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(home / "a" / "b").st_mode) & 0o077, 0)

    def test_every_missing_parent_is_0700_under_umask_022_and_existing_ancestors_untouched(self):
        with isolated_hermes_home() as home:
            existing = home / "existing"
            old = os.umask(0o022)
            try:
                existing.mkdir()
                before_mode = stat.S_IMODE(existing.stat().st_mode)
                _tick(home, existing / "deep" / "nested" / "traces.jsonl")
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
            (home / "x.jsonl.ack").symlink_to(victim)
            for path in (link, home / "directory.jsonl", fifo, home / "x.jsonl"):
                if path.name == "directory.jsonl":
                    path.mkdir()
                sinks._WARNED.clear()
                with self.assertLogs("factonio.otlp", "WARNING"):
                    _tick(home, path)
            self.assertEqual(victim.read_text(), "keep\n")
            self.assertFalse((home / "x.jsonl").exists())

    def test_a_complete_last_request_without_newline_is_preserved(self):
        with isolated_hermes_home() as home:
            path = home / "trace.jsonl"
            old = b'{"resourceSpans":[]}'
            path.write_bytes(old)
            _tick(home, path)
            self.assertEqual(path.read_bytes().splitlines()[0], old)
            data = path.read_bytes().rstrip(b"\n")
            path.write_bytes(data)
            Path(f"{path}.ack").unlink()
            sinks.drain()
            self.assertEqual(path.read_bytes(), data + b"\n")

    def test_receipt_collision_does_not_destroy_an_unrelated_file(self):
        with isolated_hermes_home() as home:
            path = home / "trace.jsonl"
            ack = Path(f"{path}.ack")
            for contents in (b"keep", b"keep\n"):
                ack.write_bytes(contents)
                _tick(home, path)
                self.assertEqual(ack.read_bytes(), contents)
                self.assertEqual(path.read_bytes(), b"")

    def test_only_the_unreceipted_tail_is_read_after_a_crash(self):
        with isolated_hermes_home() as home:
            path = _traces(home)
            _tick(home, path)
            offset = path.stat().st_size
            second = _note()
            write = sinks._write_all

            def crash(fd: int, data: bytes) -> None:
                if data.startswith(second.id.encode()):
                    write(fd, data[:6])
                    raise OSError("torn receipt")
                write(fd, data)

            with mock.patch.object(sinks, "_write_all", crash):
                sinks.drain()
            self.assertEqual(len(_lines(home)), 2)
            sinks._caught_up = None
            with mock.patch.object(sinks, "_complete", wraps=sinks._complete) as reads:
                _note()
                sinks.drain()
                self.assertEqual([c.args[1] for c in reads.call_args_list if c.kwargs.get("trace")], [offset])
                reads.reset_mock()
                _note()
                sinks.drain()
                self.assertFalse(any(c.kwargs.get("trace") for c in reads.call_args_list))
            self.assertEqual(len({_spans(line)[0]["spanId"] for line in _lines(home)}), 4)
            self.assertEqual(len(_lines(home)), 4)
            self.assertIn(second.id, Path(f"{path}.ack").read_text())

    def test_reindex_existing_ids_and_replay_on_rotation_or_truncation(self):
        with isolated_hermes_home() as home:
            path = _traces(home)
            _tick(home, path)
            original = path.read_bytes()
            Path(f"{path}.ack").unlink()
            sinks.drain()
            self.assertEqual(path.read_bytes(), original)
            path.rename(home / "old")
            path.write_bytes(b"{}\n" * len(original))
            sinks.drain()
            self.assertEqual(path.read_bytes(), b"{}\n" * len(original) + original)
            path.write_bytes(b"")
            sinks.drain()
            self.assertEqual(path.read_bytes(), original)

    def test_concurrent_live_payloads_form_one_orphan_free_report(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")

            for _ in range(40):
                _note()
            threads = [threading.Thread(target=sinks.drain) for _ in range(4)]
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
            _note()
            sinks.drain()
            self.assertEqual(sinks.current_settings().export, "off")
            self.assertFalse((home / "plugin-data" / "factonio" / "traces").exists())
            _write_settings(home, otlp_export="bogus", otlp_file_path=str(home / "t.jsonl"))
            _note()
            sinks.drain()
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
            _note()
            sinks.drain()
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
            row = _note()
            sinks.drain()
            sinks._caught_up = None
            sinks.drain()
            lines = _lines(home)
            self.assertEqual(len(lines), 1)
            self.assertNotIn(SECRET, lines[0])
            span = _spans(lines[0])[0]
            self.assertEqual(span["spanId"], o.span_id_for(WS, row.id))
            self.assertEqual(_parse(lines[0] + "\n")["orphan_spans"], 0)

    def test_mechanical_verify_decision_emits_mv_span_with_hook_children(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            hooks = [{"name": "compileall", "kind": "static_check", "ok": True, "duration_s": 1.5},
                     {"name": "ruff", "kind": "static_check", "ok": False, "duration_s": 0.5}]
            seed_checks(WS, {"status": "fail", "hook_results": hooks, "duration_s": 3.0, "head_sha": SHA,
                             "pr_number": 7}, card_id="t_1")
            sinks.drain()
            (line,) = _lines(home)
            spans = _spans(line)
            self.assertEqual([s["name"] for s in spans], ["mechanical_verify", "compileall", "ruff"])
            self.assertTrue(all(s["parentSpanId"] == spans[0]["spanId"] for s in spans[1:]))
            attrs = {a["key"]: a["value"] for a in spans[0]["attributes"]}
            self.assertEqual((attrs["vcs.change.id"], attrs["vcs.ref.head.revision"]),
                             ({"stringValue": "7"}, {"stringValue": SHA}))
            metrics = _parse(line + "\n")
            self.assertEqual((metrics["spans"], metrics["orphan_spans"]), (3, 0))

    def test_sender_failure_leaves_the_event_pending(self):
        with isolated_hermes_home() as home:
            _write_settings(home, otlp_export="file")
            row = _note()
            sinks._WARNED.clear()
            with mock.patch.object(sinks, "drain", side_effect=RuntimeError(SECRET)), \
                    self.assertLogs("factonio.otlp", "WARNING") as logs:
                sinks._background(False)
            self.assertNotIn(SECRET, str(logs.output))
            self.assertFalse(_lines(home))
            sinks.drain()
            self.assertIn(row.id, _lines(home)[0])

    def test_register_wires_only_the_dispatch_tick(self):
        import factonio

        ctx = mock.MagicMock()
        factonio._register_otlp_hooks(ctx)
        ctx.register_hook.assert_called_once_with("on_kanban_dispatch_tick", sinks.schedule_export)


class TestHttpSink(unittest.TestCase):
    def setUp(self) -> None:
        sinks._WARNED.clear()

    def test_success_is_final_even_with_an_unusual_body(self):
        replies = [b'ok', b'OK\n', b'\x08\xff', b'[]', b'{"partialSuccess":null}', b'{"partialSuccess":{"rejectedSpans":"3"}}']
        with isolated_hermes_home() as home, _env(), mock.patch.object(sinks, "_connection") as connect:
            _write_settings(home, otlp_export="http", otlp_endpoint="http://localhost:4318")
            conn = mock.Mock()
            connect.return_value = conn, "/"
            response = conn.getresponse.return_value
            response.status = 202
            response.read.side_effect = replies * 3
            for _ in replies:
                _note()
            with self.assertLogs("factonio.otlp", "WARNING") as logs:
                for _ in range(3):
                    sinks.drain()
                self.assertEqual(_run("trail", "export-otlp", "--send")[0], 0)
            self.assertEqual(conn.request.call_count, len(replies))
            self.assertEqual(len(logs.output), 1)
            self.assertIn("3 spans", logs.output[0])

    def test_network_failure_stops_the_pass_and_waits_longer_up_to_a_minute(self):
        for failure in (TimeoutError, ConnectionRefusedError):
            with self.subTest(failure=failure), isolated_hermes_home() as home, _env(), \
                    mock.patch.object(sinks, "_connection", side_effect=failure) as connect, mock.patch.object(time, "monotonic") as clock:
                _write_settings(home, otlp_export="http", otlp_endpoint="http://localhost:4318")
                for _ in range(3):
                    _note()
                now = 100
                for count, delay in enumerate((2, 4, 8, 16, 32, 60, 60), 1):
                    clock.return_value = now
                    sinks.drain()
                    self.assertEqual(connect.call_count, count)
                    now += delay
                    clock.return_value = now - 1
                    sinks.drain()
                    self.assertEqual(connect.call_count, count)

    def test_pending_events_survive_edits_even_before_first_drain(self):
        for edit in ("unrelated", "address", "before drain", "direct yaml"):
            with self.subTest(edit=edit), isolated_hermes_home() as home, _env(), mock.patch.object(sinks, "post_request") as post:
                _note()  # history before consent
                url = "http://localhost:4318"
                if edit == "direct yaml":
                    _write_settings(home, otlp_export="http", otlp_endpoint=url)
                else:
                    self.assertEqual(_run("telemetry", "--export", "http", "--endpoint", url)[0], 0)
                pending = [_note().id for _ in range(3)]
                if edit != "before drain":
                    post.return_value = sinks._Reply(503)
                    sinks.drain()
                    post.assert_called_once()
                    post.reset_mock()
                if edit == "address":
                    self.assertEqual(_run("telemetry", "--endpoint", url + "/right")[0], 0)
                else:
                    sinks.save_settings({"initial_progress_minutes": 17})
                sinks._caught_up = None
                sinks._retry = sinks._Retry(())
                post.return_value = sinks._Reply(200)
                sinks.drain()
                sinks.drain()
                self.assertEqual([c.kwargs["key"] for c in post.call_args_list], pending)

    def test_one_refused_event_does_not_block_the_rest(self):
        for status in (400, 413, 422):
            with self.subTest(status=status), isolated_hermes_home() as home, _env(), mock.patch.object(sinks, "_connection") as connect:
                _write_settings(home, otlp_export="http", otlp_endpoint="http://localhost:4318")
                ids = [_note().id for _ in range(5)]
                conn = mock.Mock()
                connect.return_value = conn, "/"
                conn.getresponse.side_effect = [mock.Mock(status=n, **{"read.return_value": b""}) for n in (status, 200, 200, 200, 200)]
                with self.assertLogs("factonio.otlp", "WARNING") as logs:
                    sinks.drain()
                    self.assertEqual(conn.request.call_count, len(ids))
                    sinks._caught_up = None
                    sinks._retry = sinks._Retry(())
                    sinks.drain()
                    self.assertEqual(_run("trail", "export-otlp", "--send")[0], 0)
                self.assertEqual([c.kwargs["headers"]["Idempotency-Key"] for c in conn.request.call_args_list], ids)
                self.assertIn(ids[0], logs.output[0])
                self.assertIn(str(status), logs.output[0])
                self.assertEqual(len(logs.output), 1)

    def test_permanent_refusal_waits_for_settings_not_ticks(self):
        for status in (401, 403, 404):
            with self.subTest(status=status), isolated_hermes_home() as home, _env(), mock.patch.object(sinks, "_connection") as connect:
                _write_settings(home, otlp_export="http", otlp_endpoint="http://localhost:4318")
                conn = mock.Mock()
                connect.return_value = conn, "/"
                response = conn.getresponse.return_value
                response.status, response.read.return_value = status, b""
                with self.assertLogs("factonio.otlp", "WARNING") as logs:
                    for _ in range(3):
                        _note()
                        sinks.drain()
                self.assertEqual(conn.request.call_count, 1)
                self.assertEqual(len(logs.output), 1)
                self.assertIn(str(status), logs.output[0])
                response.status = 204
                with _env(OTEL_EXPORTER_OTLP_HEADERS="X-Team=new"):
                    sinks.drain()
                self.assertEqual(conn.request.call_count, 4)

    def test_blocked_http_cannot_hold_the_file_or_the_owner(self):
        from concurrent.futures import ThreadPoolExecutor
        with isolated_hermes_home() as home, _collector("hang") as server, _env(), ThreadPoolExecutor() as pool:
            _write_settings(home, otlp_export="both", otlp_endpoint=server.url)
            _note()
            sinks.schedule_export()
            sender = sinks._SENDER
            assert sender is not None
            try:
                deadline = time.monotonic() + 1
                while not server.requests and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(server.requests)
                _note()
                sinks.schedule_export()
                manual = pool.submit(_run, "trail", "export-otlp", "--send")
                while len(_lines(home)) != 2 and time.monotonic() < deadline:
                    time.sleep(.01)
                with self.subTest(sink="file"):
                    self.assertEqual(len(_lines(home)), 2)
                code, _, err = manual.result(timeout=.5)
                self.assertEqual(code, 1)
                self.assertIn("already", err)
            finally:
                server.release.set()
                sender.join(5)

    def test_live_starts_at_enable_and_explicit_send_counts_only_pending_history(self):
        with isolated_hermes_home() as home, _collector() as server, _env():
            old = _note()
            _write_settings(home, otlp_export="http", otlp_endpoint=server.url)
            new = _note()
            sinks.drain()
            self.assertEqual([h["idempotency-key"] for _, h, _ in server.requests], [new.id])
            self.assertEqual(_run("telemetry", "--export", "off")[0], 0)
            gap = _note()
            self.assertEqual(_run("telemetry", "--export", "http")[0], 0)
            sinks.drain()
            self.assertEqual(len(server.requests), 1)
            code, _, err = _run("trail", "export-otlp", "--send")
            self.assertEqual(code, 0)
            self.assertIn("Sending 2", err)
            self.assertEqual([h["idempotency-key"] for _, h, _ in server.requests], [new.id, old.id, gap.id])

    def test_trace_guide_distinguishes_recorded_and_missing_root_facts(self):
        guide = (PLUGIN_ROOT / "docs/configuration.md").read_text().split("## Trace export (OTLP)")[1].split("## Local storage")[0]
        with isolated_hermes_home():
            _request(WS, "acme-svc", "acme/svc")
            line = sinks.export_workstreams()[0].line
            for key in ("vcs.repository.url.full", "cicd.pipeline.result"):
                self.assertNotIn(key, line)
                self.assertIn(key, guide)
            self.assertNotIn("256 payloads", guide)
            self.assertNotIn("kanban_task_completed", guide)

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
            row = _note()
            sinks.schedule_export()
            self.assertLess(time.monotonic() - started, 1.0)
            sender = sinks._SENDER
            assert sender is not None
            sender.join(0.2)
            self.assertTrue(sender.is_alive())
            sender.join(5)
            self.assertFalse(sender.is_alive())
            self.assertEqual([h["idempotency-key"] for _, h, _ in server.requests], [row.id])
            self.assertFalse(_traces(home).exists())

    def test_live_http_and_file_sinks_send_the_same_payload(self):
        with isolated_hermes_home() as home, _collector() as server, _env():
            _write_settings(home, otlp_export="both", otlp_endpoint=server.url)
            _note()
            sinks.drain()
            (line,) = _lines(home)
            self.assertEqual([(p, b) for p, _, b in server.requests], [("/v1/traces", line.encode())])

    def test_manual_send_refuses_a_check_with_the_wrong_parent(self):
        with isolated_hermes_home(), mock.patch.object(sinks, "post_request") as post:
            seed_checks(WS, {"status": "pass", "duration_s": 1, "hook_results": [{"name": "x", "ok": True}]})
            export, = sinks.export_workstreams()
            spans = export.request["resourceSpans"][0]["scopeSpans"][0]["spans"]
            spans[1]["parentSpanId"] = "0" * 16
            self.assertEqual(sinks.send_lines("http://localhost:4318", [o.encode_line(export.request)]),
                             {"sent": 0, "failed": 1})
            post.assert_not_called()

    def test_timeouts_and_retry_share_the_same_delivery_key(self):
        with isolated_hermes_home() as home, mock.patch.object(sinks, "post_request", side_effect=[sinks._Reply(), sinks._Reply(200)]) as post:
            _write_settings(home, otlp_export="http", otlp_endpoint="http://localhost:4318")
            event = _note()
            sinks.drain()
            self.assertEqual(_run("trail", "export-otlp", "--send")[0], 0)
            sinks.drain()
            self.assertEqual([call.kwargs for call in post.call_args_list],
                             [{"timeout": 2.0, "key": event.id}, {"timeout": 10.0, "key": event.id}])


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


def _request(stream: str, slug: str, repo: str, **extra: str) -> None:
    data = dict(repo=slug, repository=repo, mode="feature", board="fixture", title="Token bucket", request=SECRET, **extra)
    ledger.append(stream, lambda _: [ledger.New("request.accepted", "owner", data)])


def _seed() -> None:
    from factonio.config.config import save_repos_store

    save_repos_store({"acme-svc": {"slug": "acme-svc", "repo": "acme/svc"}})
    _request(WS, "acme-svc", "acme/svc", repo_url="https://github.com/acme/svc")
    seed_build(WS, "t_1", "token-bucket", repository="acme/svc", created=1, seq=1,
               handoff={"head_sha": SHA, "pr_number": 7})
    hooks = [{"name": "compileall", "ok": True, "duration_s": 1.0}, {"name": "ruff", "ok": False, "duration_s": 0.5}]
    seed_checks(WS, {"status": "fail", "hook_results": hooks, "duration_s": 3.0, "head_sha": SHA, "pr_number": 7,
                     "diff": SECRET}, card_id="t_1", repo_slug="acme-svc")
    _request(OTHER_WS, "other/repo", "other/repo")
    ledger.append(OTHER_WS, lambda _: [ledger.New("note.recorded", "owner", {"text": SECRET})])


def _tree(home: Path) -> dict[str, tuple[int, str]]:
    """Every file under ``home`` with its size and content hash (the read-only invariant)."""
    return {str(p.relative_to(home)): (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(home.rglob("*")) if p.is_file() and not p.name.endswith(("-shm", "-wal"))}


class TestTrailExportOtlp(unittest.TestCase):
    def setUp(self) -> None:
        sinks._WARNED.clear()

    def test_stdout_export_is_a_complete_deterministic_leak_free_tree(self):
        with isolated_hermes_home() as home:
            _seed()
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
        self.assertEqual(len(by_id), 6)
        mv = next(s for s in ws_spans if s["name"] == "mechanical_verify")
        parents = {s["name"]: s.get("parentSpanId") for s in ws_spans}
        self.assertEqual(parents, {"RUN factonio feature": None, "build/token-bucket": None,
                                   "factonio.action.settled": None, "mechanical_verify": None,
                                   "compileall": mv["spanId"], "ruff": mv["spanId"]})
        for span in ws_spans[:4]:
            attrs = {a["key"]: a["value"] for a in span["attributes"]}
            self.assertEqual(span["spanId"], o.span_id_for(WS, attrs["factonio.event.id"]["stringValue"]))
        root_attrs = {a["key"]: a["value"] for a in ws_spans[0]["attributes"]}
        self.assertEqual((root_attrs["factonio.repo"], root_attrs["vcs.repository.url.full"]),
                         ({"stringValue": "acme/svc"}, {"stringValue": "https://github.com/acme/svc"}))
        other_root = {a["key"]: a["value"] for a in other_spans[0]["attributes"]}
        self.assertEqual(other_root["factonio.repo"], {"stringValue": "other/repo"})
        self.assertNotIn("vcs.repository.url.full", other_root)

    def test_json_envelope_workstream_and_repo_filters(self):
        with isolated_hermes_home() as home:
            _seed()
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

    def test_repo_filter_matches_all_ledger_streams_for_registered_name_or_slug(self):
        from factonio.config.config import save_repos_store

        with isolated_hermes_home():
            save_repos_store({"omnim-ai-factonio": {"slug": "omnim-ai-factonio", "repo": "omnim-ai/factonio"},
                              "acme-lib": {"slug": "acme-lib", "repo": "acme/lib"}})
            _request("first", "omnim-ai-factonio", "omnim-ai/factonio")
            _request("second", "omnim-ai-factonio", "omnim-ai/factonio")
            _request("lib", "acme-lib", "acme/lib")
            for repo in ("omnim-ai/factonio", "omnim-ai-factonio", "OMNIM-AI/Factonio"):
                code, out, _ = _run("--json", "trail", "export-otlp", "--repo", repo)
                self.assertEqual((repo, code, [w["workstream"] for w in json.loads(out)["workstreams"]]),
                                 (repo, 0, ["first", "second"]))
            code, out, _ = _run("--json", "trail", "export-otlp", "--repo", "acme-lib")
            self.assertEqual((code, [w["workstream"] for w in json.loads(out)["workstreams"]]), (0, ["lib"]))
            root = _spans(_run("trail", "export-otlp", "--workstream", "first")[1])[0]
            self.assertEqual({a["key"]: a["value"] for a in root["attributes"]}["factonio.repo"],
                             {"stringValue": "omnim-ai/factonio"})
            for repo in ("omnim-ai/unknown", "omnim-ai"):
                code, out, _ = _run("trail", "export-otlp", "--repo", repo, "--json")
                self.assertEqual((repo, code, json.loads(out)["ok"]), (repo, 1, False))

    def test_out_writes_atomically_private_and_refuses_unsafe_targets(self):
        with isolated_hermes_home() as home:
            _seed()
            stdout = _run("trail", "export-otlp")[1]
            target = home / "exports" / "factory.jsonl"
            target.parent.mkdir()
            old = os.umask(0o022)
            try:
                code, out, _ = _run("trail", "export-otlp", "--out", str(target))
                self.assertEqual((code, out), (0, f"Exported 2 Workstream(s) (8 spans, 6 events) to {target}.\n"))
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
            _seed()
            _write_settings(home, otlp_export="off", otlp_endpoint=server.url)
            stdout = _run("trail", "export-otlp")[1]
            code, out, err = _run("trail", "export-otlp", "--send", "--json")
            res = json.loads(out)
            self.assertEqual((code, res["ok"], res["send"]), (0, True, {"sent": 6, "failed": 0}))
            self.assertEqual([p for p, _, _ in server.requests], ["/v1/traces"] * 6)
            bodies = [gzip.decompress(b).decode() for _, _, b in server.requests]
            self.assertEqual([len(_spans(line)) for line in bodies], [1, 1, 1, 3, 1, 1])
            self.assertEqual([s for line in bodies for s in _spans(line)],
                             [s for line in stdout.splitlines() for s in _spans(line)])
            headers = server.requests[0][1]
            self.assertEqual((headers["content-encoding"], headers["content-type"]), ("gzip", "application/json"))
            self.assertEqual(headers["x-team"].encode("latin-1"), "東京".encode("utf-8"))
            self.assertEqual(headers["authorization"], f"Bearer {SECRET}")
            self.assertNotIn(SECRET, out + err)
            code, out, err = _run("trail", "export-otlp", "--send", "--workstream", WS)
            self.assertEqual((code, out, err), (0, _run("trail", "export-otlp", "--workstream", WS)[1],
                                                "Sent 0 new event(s) to the OTLP endpoint.\n"))
            self.assertFalse(_traces(home).exists())
            _write_settings(home, otlp_export="both", otlp_endpoint=server.url)
            sinks.drain()
            self.assertEqual(len(server.requests), 6)
            self.assertEqual(_lines(home), bodies)

    def test_send_failures_and_missing_endpoint_exit_1_without_leaking(self):
        env = _env(OTEL_EXPORTER_OTLP_HEADERS=f"Authorization={SECRET}")
        with isolated_hermes_home() as home, env:
            _seed()
            for mode in ("redirect", "error"):
                sinks._WARNED.clear()
                with _collector(mode) as server:
                    _write_settings(home, otlp_endpoint=server.url)
                    code, out, err = _run("trail", "export-otlp", "--send", "--json")
                    res = json.loads(out)
                    self.assertEqual((mode, code, res["ok"], res["send"]), (mode, 1, False, {"sent": 0, "failed": 6}))
                    self.assertEqual(res["error"], "6 OTLP event delivery attempt(s) failed")
                    self.assertNotIn(SECRET, out + err)
            with _collector() as server:
                url = server.url
            _write_settings(home, otlp_endpoint=url)
            target = home / "t.jsonl"
            code, out, err = _run("trail", "export-otlp", "--send", "--out", str(target))
            self.assertEqual(code, 1)
            self.assertIn("Sent 0 new event(s)", out)
            self.assertIn("6 OTLP event delivery attempt(s) failed", err)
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
            _seed()
            _write_settings(home, otlp_endpoint=server.url)
            code, out, _ = _run("trail", "export-otlp", "--send", "--json", "--out", str(home / "t.jsonl"))
            self.assertEqual(code, 1)
            self.assertIn("owner-only", json.loads(out)["error"])
            self.assertEqual(server.requests, [])
            self.assertFalse((home / "t.jsonl").exists())
            self.assertEqual(_run("trail", "export-otlp", "--json")[0], 0)

    def test_usage_errors_exit_2(self):
        with isolated_hermes_home() as home:
            _seed()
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
        with isolated_hermes_home() as home:
            _seed()
            ledger.ledger_path().write_bytes(b"not a sqlite database" * 100)
            code, out, err = _run("trail", "export-otlp", "--out", str(home / "t.jsonl"))
            self.assertEqual((code, out), (1, ""))
            self.assertTrue(err.startswith("Error: "))
            self.assertFalse((home / "t.jsonl").exists())


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
