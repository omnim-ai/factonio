"""Pure `metrics/otlp.py` OTLP 1.12.0 encoder core: ids, time, endpoint / header / settings validation, semconv
mapping, export and live projections, and round trips through the built-in `otel_traces` Report Parser."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
import unittest
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports import register_builtin_report_parsers
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.foundation.vocabulary import OTLP_EXPORT_MODES, contains_holdout_reference
from factonio.metrics import otlp as o

register_builtin_report_parsers()
SHA = "ab" * 20
WS = "omnim-ai-factonio-ws-10"
T0 = 1_796_886_903


def _parse(*lines: str) -> dict[str, Any]:
    summary = REPORT_PARSER_REGISTRY.get("otel_traces").parse(("\n".join(lines) + "\n").encode())
    return dict(summary.metrics)


def _line(spans: list[o.Span], version: Any = "1.2.3") -> str:
    return o.encode_line(o.encode_export_request(spans, service_version=version))


def _attrs(span: o.Span) -> dict[str, Any]:
    return dict(span.attributes)


def _event(n: int, event_type: str, cause=None, **data: Any):
    from factonio.ledger import Event
    return Event(n, f"e_{n:012x}", WS, n, event_type, 1, f"2026-12-10T07:15:{n + 3:02d}.000001Z", "system",
                 cause.id if cause else None, None, data)


def _spans(*events, seen=()) -> list[o.Span]:
    return [s for _, group in o.event_groups(events, set(seen)) for s in group]


class TestConstantsAndIds(unittest.TestCase):
    def test_public_constants(self):
        self.assertEqual((o.OTLP_SPEC_VERSION, o.SPAN_KIND_INTERNAL, o.SPAN_KIND_SERVER, o.STATUS_CODE_ERROR),
                         ("1.12.0", 1, 2, 2))
        self.assertEqual(o.PIPELINE_RESULTS, ("success", "failure", "error", "timeout", "cancellation", "skip"))
        self.assertEqual((o.LIVE_HTTP_TIMEOUT_S, o.EXPORT_HTTP_TIMEOUT_S), (2.0, 10.0))
        self.assertEqual(o.AUTH_HEADER_ENV_VARS, ("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS"))
        self.assertEqual(o.COMPRESSION_ENV_VARS,
                         ("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION", "OTEL_EXPORTER_OTLP_COMPRESSION"))
        self.assertEqual(o.DEFAULT_TRACES_RELPATH, ("traces", "factory-traces.jsonl"))
        self.assertEqual(OTLP_EXPORT_MODES, ("off", "file", "http", "both"))

    def test_ids_are_the_documented_sha256_slices(self):
        self.assertEqual(o.trace_id_for(WS), hashlib.sha256(b"factonio.trace\x00" + WS.encode()).hexdigest()[:32])
        expected = hashlib.sha256(f"factonio.span\x00{WS}\x00hook\x00d_1\x003\x00ruff".encode()).hexdigest()[:16]
        self.assertEqual(o.span_id_for(WS, "hook", "d_1", 3, "ruff"), expected)
        self.assertEqual(o.span_id_for(WS), hashlib.sha256(f"factonio.span\x00{WS}".encode()).hexdigest()[:16])
        self.assertRegex(o.trace_id_for("é"), r"\A[0-9a-f]{32}\Z")

    def test_ids_are_deterministic_and_namespaced(self):
        self.assertEqual(o.trace_id_for(WS), o.trace_id_for(WS))
        self.assertNotEqual(o.trace_id_for(WS), o.trace_id_for(WS + "x"))
        ids = {o.span_id_for(WS, *p) for p in (("workstream",), ("card", "d_1"), ("mv", "d_1"),
                                               ("live", "mv", "d_1"), ("live", "decision", "d_1"))}
        self.assertEqual(len(ids), 5)
        self.assertNotEqual(o.span_id_for(WS, "a", "bc"), o.span_id_for(WS, "ab", "c"))

    def test_an_all_zero_slice_gets_its_last_digit_set(self):
        self.assertEqual(o._nonzero("0000"), "0001")
        self.assertEqual(o._nonzero("00a0"), "00a0")
        self.assertEqual(o._nonzero("1000"), "1000")

    def test_ids_reject_blank_or_non_text_workstreams(self):
        for bad in (None, "", "  ", 5, "\ud800"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    o.trace_id_for(bad)
                with self.assertRaises(ValueError):
                    o.span_id_for(bad, "x")


    def test_records_are_frozen(self):
        settings = o.resolve_otlp_settings({}, default_file_path="/x")
        for record in (o.SpanEvent("e", 0), o.Span("a", "b", None, "n", 1, 0, 0), settings):
            with self.subTest(record=type(record).__name__):
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(record, dataclasses.fields(record)[0].name, "x")


class TestUnixNanos(unittest.TestCase):
    def test_epoch_seconds(self):
        self.assertEqual(o.unix_nanos(0), 0)
        self.assertEqual(o.unix_nanos(1), 1_000_000_000)
        self.assertEqual(o.unix_nanos(1.5), 1_500_000_000)
        self.assertEqual(o.unix_nanos(1_796_886_903.123456), 1_796_886_903_123_456_000)
        for bad in (-1, -0.5, True, False, float("nan"), float("inf"), float("-inf"), 2**64, None, [1], b"1"):
            with self.subTest(bad=bad):
                self.assertIsNone(o.unix_nanos(bad))

    def test_iso_z_text(self):
        self.assertEqual(o.unix_nanos("1970-01-01T00:00:00Z"), 0)
        self.assertEqual(o.unix_nanos("1970-01-01T00:00:01.5Z"), 1_500_000_000)
        self.assertEqual(o.unix_nanos("1970-01-02T00:00:01.000002Z"), 86_401_000_002_000)
        self.assertEqual(o.unix_nanos("2026-12-10T07:15:03.123456Z"), 1_796_886_903_123_456_000)
        for bad in ("2026-12-10T07:15:03", "2026-12-10T07:15:03+00:00", "2026-13-01T00:00:00Z",
                    "1969-12-31T23:59:59Z", "2026-12-10T07:15:03.1234567Z", "２０２６-12-10T07:15:03Z",
                    " 2026-12-10T07:15:03Z", "2026-12-10 07:15:03Z", "", "x"):
            with self.subTest(bad=bad):
                self.assertIsNone(o.unix_nanos(bad))

    def test_bounds_and_durations(self):
        self.assertEqual(o._bounded(o.MAX_UNIX_NANO), 2**64 - 1)
        self.assertIsNone(o._bounded(2**64))
        self.assertEqual(o._bounded(0), 0)
        self.assertIsNone(o._bounded(-1))
        self.assertEqual(o._duration_ns(1.5), 1_500_000_000)
        self.assertEqual(o._duration_ns(2), 2_000_000_000)
        for bad in (None, -1, "3", True, float("nan")):
            self.assertEqual(o._duration_ns(bad), 0)


class TestEndpoint(unittest.TestCase):
    VALID = ("http://localhost:4318", "https://collector.example.com/otlp", "http://127.0.0.1:1",
             "http://[::1]:65535/x", "https://h/p%20q", "http://a-b.c/", "https://h:443/a/b;c=d@e",
             "http://[::1]:4318", "https://[2001:db8::1]/v1/traces", "http://[::ffff:1.2.3.4]")
    INVALID = ("ftp://h", "http://", "http://user:pass@h", "http://user@h/x", "http://h?x=1", "http://h/#f",
               "http://h /x", "http://h\n", "http://h/\x00", "http://h:0", "http://h:65536", "http://h:", "HTTP://h",
               "http://-h", "http://h/%zz", "https://h/\u00e9", " http://h", "//h", "http:/h", "http://h:123456",
               "http://[1]:4318", "http://[:::]:4318", "http://[::1::2]", "http://[]", "http://[gggg::1]",
               "http://[::1%eth0]", "http://[1.2.3.4]", "http://[::1]:0")

    def test_valid_endpoints_round_trip(self):
        for value in self.VALID:
            with self.subTest(value=value):
                self.assertEqual(o.validate_otlp_endpoint(value), value)

    def test_invalid_endpoints_never_echo_the_value(self):
        for value in (*self.INVALID, None, 4318, ["http://h"]):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as ctx:
                    o.validate_otlp_endpoint(value)
                self.assertEqual(str(ctx.exception), o._ENDPOINT_ERROR)

    def test_length_cap(self):
        base = "http://h/"
        self.assertEqual(o.validate_otlp_endpoint(base + "a" * (o.MAX_ENDPOINT_LEN - len(base))).__len__(), 2048)
        with self.assertRaises(ValueError):
            o.validate_otlp_endpoint(base + "a" * (o.MAX_ENDPOINT_LEN - len(base) + 1))

    def test_traces_url(self):
        cases = {
            "http://h:4318": "http://h:4318/v1/traces", "http://h/": "http://h/v1/traces",
            "http://h/v1/traces": "http://h/v1/traces", "http://h/v1/traces/": "http://h/v1/traces",
            "https://h/otlp": "https://h/otlp/v1/traces", "http://v1/traces": "http://v1/traces/v1/traces",
            "http://h//": "http://h/v1/traces",
        }
        for endpoint, url in cases.items():
            with self.subTest(endpoint=endpoint):
                self.assertEqual(o.otlp_traces_url(endpoint), url)
        with self.assertRaises(ValueError):
            o.otlp_traces_url("http://u:p@h")


class TestHeaders(unittest.TestCase):
    def test_baggage_members_merge_with_traces_winning(self):
        headers, warnings = o.parse_otlp_headers("Authorization=t", "authorization=g,x-tenant=1")
        self.assertEqual(headers, (("Authorization", "t"), ("x-tenant", "1")))
        self.assertEqual(warnings, ())
        self.assertEqual(o.parse_otlp_headers(None, "B=1,a=2")[0], (("a", "2"), ("B", "1")))
        self.assertEqual(o.parse_otlp_headers("k=1,k=2", None)[0], (("k", "2"),))
        self.assertEqual(o.parse_otlp_headers(None, None), ((), ()))
        self.assertEqual(o.parse_otlp_headers(5, ["k=v"]), ((), ()))

    def test_trimming_properties_and_percent_decoding(self):
        headers, warnings = o.parse_otlp_headers(" k = v ;prop=1, ,,e=,u=a%20b%C3%A9=x", None)
        self.assertEqual(headers, (("e", ""), ("k", "v"), ("u", "a bé=x")))
        self.assertEqual(warnings, ())
        self.assertEqual(o.parse_otlp_headers("\tk\t=\tv\t", None)[0], (("k", "v"),))

    def test_injection_and_bad_values_are_dropped_with_key_only_warnings(self):
        for value in ("a%0d%0aX-Evil: 1", "a\r\nX: 1", "a\x00b", "a\tb", "%zz", "%4", "%ff", "a\x85b", "a\x7f"):
            with self.subTest(value=value):
                headers, warnings = o.parse_otlp_headers(f"key={value},ok=1", None)
                self.assertEqual(headers, (("ok", "1"),))
                self.assertEqual(warnings, ("dropped OTLP header key: invalid value",))

    def test_invalid_keys_and_reserved_headers(self):
        headers, warnings = o.parse_otlp_headers("bad key=s3cret,=s3cret,noequals,k\x00=s3cret,ok=1", None)
        self.assertEqual(headers, (("ok", "1"),))
        self.assertEqual(warnings, ("dropped an OTLP header member with a missing or invalid key",))
        self.assertNotIn("s3cret", json.dumps(warnings))
        for name in ("Content-Type", "content-encoding", "Content-Length", "HOST", "Transfer-Encoding", "Idempotency-Key"):
            with self.subTest(name=name):
                headers, warnings = o.parse_otlp_headers(None, f"{name}=x")
                self.assertEqual((headers, warnings), ((), (f"dropped reserved OTLP header {name.lower()}",)))

    def test_compression(self):
        cases = [(("gzip", None), "gzip"), ((" GZIP ", None), "gzip"), (("none", "gzip"), "none"),
                 (("", "gzip"), "gzip"), (("  ", "gzip"), "gzip"), ((None, None), "none"),
                 (("deflate", None), "none"), ((1, "gzip"), "gzip"), ((None, "x"), "none")]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(o.resolve_otlp_compression(*args), expected)


class TestSettings(unittest.TestCase):
    DEFAULT = "/home/u/.hermes/plugin-data/factonio/traces/factory-traces.jsonl"

    def _resolve(self, **raw: Any) -> o.OtlpSettings:
        return o.resolve_otlp_settings(raw, default_file_path=self.DEFAULT)

    def test_defaults_are_off(self):
        for raw in ({}, {"otlp_export": None, "otlp_endpoint": "", "otlp_file_path": None}, {"otlp_export": ""}):
            s = o.resolve_otlp_settings(raw, default_file_path=self.DEFAULT)
            self.assertEqual(s, o.OtlpSettings("off", "default", None, None, "default", self.DEFAULT, "default",
                                               False, False, ()))
        self.assertEqual(o.resolve_otlp_settings(None, default_file_path="/x"),
                         o.OtlpSettings("off", "default", None, None, "default", "/x", "default", False, False, ()))

    def test_modes_enable_their_sinks(self):
        ep = "http://localhost:4318"
        expected = {"off": (False, False), "file": (True, False), "http": (False, True), "both": (True, True)}
        for mode, sinks in expected.items():
            with self.subTest(mode=mode):
                s = self._resolve(otlp_export=mode, otlp_endpoint=ep)
                self.assertEqual((s.export, s.export_source, s.file_enabled, s.http_enabled), (mode, "global", *sinks))
                self.assertEqual((s.endpoint, s.traces_url, s.endpoint_source, s.warnings),
                                 (ep, ep + "/v1/traces", "global", ()))

    def test_invalid_values_fail_closed_without_echo(self):
        s = self._resolve(otlp_export="ON", otlp_endpoint="http://u:s3cret@h", otlp_file_path="rel.jsonl")
        self.assertEqual((s.export, s.export_source, s.endpoint, s.traces_url, s.endpoint_source),
                         ("off", "invalid", None, None, "invalid"))
        self.assertEqual((s.file_path, s.file_source, s.file_enabled, s.http_enabled), (None, "invalid", False, False))
        self.assertEqual(s.warnings, ("otlp_export is invalid; trace export is off",
                                      "otlp_endpoint is invalid; HTTP trace export is disabled",
                                      "otlp_file_path is invalid; file trace export is disabled"))
        self.assertNotIn("s3cret", json.dumps(o.telemetry_view(s)))
        both = self._resolve(otlp_export="both", otlp_endpoint=5, otlp_file_path="/x/")
        self.assertEqual((both.file_enabled, both.http_enabled, len(both.warnings)), (False, False, 2))
        for mode in (True, 1, ["file"], "File"):
            self.assertEqual(self._resolve(otlp_export=mode).export_source, "invalid")

    def test_malformed_bracketed_hosts_fail_closed(self):
        for endpoint in ("http://[1]:4318", "http://[:::]:4318", "http://[::1::2]", "http://[gggg::1]"):
            with self.subTest(endpoint=endpoint):
                s = self._resolve(otlp_export="http", otlp_endpoint=endpoint)
                self.assertEqual((s.endpoint, s.traces_url, s.endpoint_source, s.http_enabled, s.warnings),
                                 (None, None, "invalid", False,
                                  ("otlp_endpoint is invalid; HTTP trace export is disabled",)))
        s = self._resolve(otlp_export="http", otlp_endpoint="http://[::1]:4318")
        self.assertEqual((s.traces_url, s.endpoint_source, s.http_enabled),
                         ("http://[::1]:4318/v1/traces", "global", True))

    def test_http_without_endpoint_warns(self):
        for mode in ("http", "both"):
            s = self._resolve(otlp_export=mode)
            self.assertEqual((s.http_enabled, s.warnings),
                             (False, ("otlp_export needs otlp_endpoint for HTTP trace export",)))
        self.assertEqual(self._resolve(otlp_export="file").warnings, ())

    def test_file_paths(self):
        self.assertEqual(self._resolve(otlp_export="file", otlp_file_path="/var/t.jsonl").file_path, "/var/t.jsonl")
        self.assertEqual(self._resolve(otlp_file_path="/var/t.jsonl").file_source, "custom")
        for bad in ("t.jsonl", "/dir/", "/a\x00b", "/a\nb", 5, "\ud800", "~/t.jsonl"):
            with self.subTest(bad=bad):
                s = self._resolve(otlp_export="file", otlp_file_path=bad)
                self.assertEqual((s.file_path, s.file_source, s.file_enabled), (None, "invalid", False))

    def test_telemetry_view_and_settings_payload(self):
        s = self._resolve(otlp_export="both", otlp_endpoint="https://c.example/otlp")
        self.assertEqual(o.telemetry_view(s), {
            "otlp_export": {"value": "both", "inherited": "off", "effective": "both", "source": "global"},
            "otlp_endpoint": {"value": "https://c.example/otlp", "effective": "https://c.example/otlp/v1/traces",
                              "source": "global"},
            "file_sink": "default", "sinks": ["file", "http"],
            "auth_header_env": ["OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS"], "warnings": [],
        })
        self.assertNotIn(self.DEFAULT, json.dumps(o.telemetry_view(s)))
        self.assertIsNone(o.telemetry_view(self._resolve())["otlp_export"]["value"])
        self.assertIsNone(o.telemetry_view(self._resolve(otlp_export="bad"))["otlp_export"]["value"])
        self.assertEqual(o.settings_payload(s, header_count=2, compression="gzip"), {
            "otlp_export": {"value": "both", "effective": "both", "source": "global"},
            "otlp_endpoint": {"value": "https://c.example/otlp", "traces_url": "https://c.example/otlp/v1/traces",
                              "source": "global"},
            "otlp_file": {"path": self.DEFAULT, "source": "default"}, "sinks": {"file": True, "http": True},
            "auth_header_env": list(o.AUTH_HEADER_ENV_VARS), "auth_headers_configured": 2, "compression": "gzip",
            "warnings": [], "otlp_spec_version": "1.12.0",
        })
        self.assertEqual(o.settings_payload(s, header_count=0, compression="none")["auth_headers_configured"], 0)
        bad = o.settings_payload(self._resolve(otlp_export="bad", otlp_endpoint="http://u:p@h"), header_count=0,
                                 compression="none")
        self.assertEqual((bad["otlp_export"], bad["otlp_endpoint"], bad["sinks"]),
                         ({"value": None, "effective": "off", "source": "invalid"},
                          {"value": None, "traces_url": None, "source": "invalid"}, {"file": False, "http": False}))
        self.assertEqual(o.settings_payload(self._resolve(), header_count=0, compression="none")["otlp_export"],
                         {"value": None, "effective": "off", "source": "default"})
        for kw in ({"header_count": -1, "compression": "none"}, {"header_count": True, "compression": "none"},
                   {"header_count": "1", "compression": "none"}, {"header_count": 1, "compression": "br"}):
            with self.subTest(kw=kw):
                with self.assertRaises(ValueError):
                    o.settings_payload(s, **kw)


class TestGenAiProvider(unittest.TestCase):
    def test_provider_ids(self):
        cases = {
            "anthropic": "anthropic", "openai": "openai", "azure": "azure.ai.openai", "azure-openai": "azure.ai.openai",
            "azure-foundry": "azure.ai.inference", "vertex": "gcp.vertex_ai", "vertex-ai": "gcp.vertex_ai",
            "vertexai": "gcp.vertex_ai", "google-vertex": "gcp.vertex_ai", "gemini": "gcp.gemini",
            "google": "gcp.gemini", "bedrock": "aws.bedrock", "aws-bedrock": "aws.bedrock", "xai": "x_ai",
            "x-ai": "x_ai", "mistral": "mistral_ai", "mistralai": "mistral_ai", "deepseek": "deepseek",
            "cohere": "cohere", "groq": "groq", "perplexity": "perplexity", "openrouter": "openrouter",
            "nous": "nous", " Anthropic ": "anthropic", "My Router!": "myrouter",
        }
        for provider, name in cases.items():
            with self.subTest(provider=provider):
                self.assertEqual(o.gen_ai_provider_name(provider, "gpt-4o"), name)

    def test_model_family_fallback(self):
        cases = {"claude-opus-5": "anthropic", "gpt-4o": "openai", "o3-mini": "openai",
                 "gemini-2.5-pro": "gcp.gemini", "anthropic/claude-x": "anthropic", "us.anthropic.claude": "anthropic",
                 "mistral-large": "mistral_ai", "grok-4": "x_ai", "llama_3": "meta", "unknown-model": None,
                 "": None}
        for model, name in cases.items():
            for provider in (None, "", "auto", "!!!", 7):
                with self.subTest(model=model, provider=provider):
                    self.assertEqual(o.gen_ai_provider_name(provider, model), name)
        self.assertIsNone(o.gen_ai_provider_name(None, None))
        self.assertIsNone(o.gen_ai_provider_name(None, 5))


class TestExportProjection(unittest.TestCase):
    def _fixture(self) -> list[o.Span]:
        root = _event(0, "request.accepted", mode="feature", repository="omnim-ai/factonio",
                      repo_url="https://github.com/omnim-ai/factonio.git")
        start = _event(1, "attempt.started", unit="otlp-core", card_id="t_1", model="claude-opus", provider="anthropic", rigor="high")
        report = _event(2, "attempt.reported", start, head=SHA, change_id=12)
        opened = _event(3, "round.opened", head=SHA, unit="otlp-core", pr_number=12)
        check = _event(4, "check.reported", opened, lane="code", verdict="reject", card_id="t_2")
        run = _event(5, "observation.recorded", kind="checks", card="t_1", unit="otlp-core", head=SHA, result="fail",
                     receipt=dict(pr_number=12, duration_s=30.5, hook_results=[dict(name="ruff", ok=True, duration_s=1.5),
                         dict(name="mypy", ok=False, duration_s=100), dict(name="../x", ok=True)]))
        return _spans(root, start, report, opened, check, run)

    def test_tree_parses_with_no_orphans_and_counts_errors(self):
        spans = self._fixture()
        self.assertEqual(_parse(_line(spans))["orphan_spans"], 0)
        self.assertEqual({k: _parse(_line(spans))[k] for k in ("spans", "traces", "error_spans")},
                         {"spans": 7, "traces": 1, "error_spans": 3})
        root, *children = spans
        self.assertIsNone(root.parent_span_id)
        self.assertEqual({s.trace_id for s in spans}, {o.trace_id_for(WS)})
        self.assertEqual(len({s.span_id for s in spans}), 7)
        self.assertEqual(_line(spans), _line(self._fixture()))

    def test_root_span(self):
        root = self._fixture()[0]
        self.assertEqual((root.name, root.kind, root.span_id), ("RUN factonio feature", 2, o.span_id_for(WS, "e_000000000000")))
        self.assertEqual(_attrs(root), {
            "cicd.pipeline.name": "factonio feature", "cicd.pipeline.run.id": WS,
            "vcs.repository.name": "factonio", "vcs.repository.url.full": "https://github.com/omnim-ai/factonio",
            "factonio.workstream": WS, "factonio.mode": "feature", "factonio.repo": "omnim-ai/factonio",
            "factonio.event.id": "e_000000000000", "factonio.actor": "system"})
        self.assertEqual((root.start_ns, root.end_ns), (T0 * 10**9 + 1000,) * 2)
        self.assertFalse(root.error)

    def test_card_spans(self):
        _, build, verify, *_ = self._fixture()
        self.assertEqual((build.name, build.kind, build.parent_span_id), ("build/otlp-core", 1, None))
        self.assertEqual(_attrs(build), {
            "cicd.pipeline.task.name": "build/otlp-core", "cicd.pipeline.task.run.id": "t_1",
            "cicd.pipeline.task.run.result": "success", "cicd.pipeline.task.type": "build",
            "gen_ai.provider.name": "anthropic", "gen_ai.request.model": "claude-opus", "vcs.change.id": "12",
            "vcs.ref.head.revision": SHA, "factonio.workstream": WS, "factonio.phase": "build",
            "factonio.card_id": "t_1", "factonio.unit": "otlp-core", "factonio.rigor": "high",
            "factonio.event.id": "e_000000000002", "factonio.actor": "system", "factonio.result": "pass"})
        self.assertEqual((build.start_ns, build.end_ns), ((T0 + 1) * 10**9 + 1000, (T0 + 2) * 10**9 + 1000))
        self.assertEqual((_attrs(verify)["cicd.pipeline.task.run.result"], _attrs(verify)["error.type"], verify.error),
                         ("failure", "reject", True))
        self.assertEqual(_attrs(verify)["cicd.pipeline.task.type"], "test")
        self.assertNotIn("gen_ai.provider.name", _attrs(verify))

    def test_mechanical_verify_and_hook_spans(self):
        mv, ruff, mypy, anon = self._fixture()[3:]
        end = (T0 + 5) * 10**9 + 1000
        self.assertEqual((mv.parent_span_id, mv.start_ns, mv.end_ns, mv.error), (None, end - 30_500_000_000, end, True))
        self.assertEqual(_attrs(mv), {
            "cicd.pipeline.task.name": "mechanical_verify", "cicd.pipeline.task.run.id": "e_000000000005",
            "cicd.pipeline.task.run.result": "failure", "cicd.pipeline.task.type": "test", "vcs.change.id": "12",
            "vcs.ref.head.revision": SHA, "error.type": "mv_fail", "factonio.workstream": WS,
            "factonio.phase": "verify", "factonio.card_id": "t_1", "factonio.unit": "otlp-core",
            "factonio.event.id": "e_000000000005", "factonio.actor": "system", "factonio.result": "fail"})
        self.assertEqual((ruff.parent_span_id, ruff.start_ns, ruff.end_ns, ruff.error),
                         (mv.span_id, mv.start_ns, mv.start_ns + 1_500_000_000, False))
        self.assertEqual((mypy.end_ns, mypy.error, _attrs(mypy)["error.type"]), (end, True, "hook_failed"))
        self.assertEqual((anon.name, anon.start_ns, anon.end_ns), ("hook", mv.start_ns, mv.start_ns))
        self.assertEqual(_attrs(ruff), {
            "cicd.pipeline.task.name": "ruff", "cicd.pipeline.task.run.id": "e_000000000005/0",
            "cicd.pipeline.task.run.result": "success", "cicd.pipeline.task.type": "test",
            "factonio.workstream": WS, "factonio.phase": "verify"})

    def test_mv_result_mapping_and_clamping(self):
        cases = {"pass": ("success", None), "fail": ("failure", "mv_fail"), "skipped": ("skip", None),
                 "pending": ("error", "mv_error"), "": ("error", "mv_error")}
        for result, (mapped, error_type) in cases.items():
            with self.subTest(result=result):
                run = _event(1, "observation.recorded", kind="checks", result=result, receipt=dict(duration_s=5))
                mv, = _spans(dataclasses.replace(run, at="1970-01-01T00:00:01Z"))
                self.assertEqual((_attrs(mv)["cicd.pipeline.task.run.result"], _attrs(mv).get("error.type"),
                                  mv.error, mv.start_ns, mv.end_ns, mv.parent_span_id),
                                 (mapped, error_type, error_type is not None, 0, 10**9, None))

    def test_card_results(self):
        for verdict, result, error in ((" Pass ", "success", None), ("Changes_Requested", "failure", "reject"),
                                       ("inconclusive", "error", "inconclusive"), ("", "error", "unknown")):
            opened = _event(1, "round.opened")
            card, = _spans(opened, _event(2, "check.reported", opened, lane="behavior", verdict=verdict))
            self.assertEqual((_attrs(card)["cicd.pipeline.task.run.result"], _attrs(card).get("error.type"),
                              card.error), (result, error, error is not None))

    def test_task_types_rigor_and_change_facts(self):
        for lane in ("code", "behavior", "formal", "specialist:privacy"):
            opened = _event(1, "round.opened")
            card, = _spans(opened, _event(2, "check.reported", opened, lane=lane, verdict="pass"))
            self.assertEqual((_attrs(card)["cicd.pipeline.task.type"], card.name), ("test", "verify-" + lane.split(":")[0]))
        start = _event(1, "attempt.started")
        good = {12: "12", "7": "7", 10**19 - 1: str(10**19 - 1)}
        for value in (0, -1, True, "012", "x", 10**19, 1.0, None, *good):
            with self.subTest(change_id=value):
                card, = _spans(start, _event(2, "attempt.reported", start, change_id=value))
                self.assertEqual(_attrs(card).get("vcs.change.id"), good.get(value))
        for sha, kept in ((SHA, True), ("c" * 64, True), (SHA.upper(), False), (SHA[:39], False), (None, False)):
            card, = _spans(start, _event(2, "attempt.reported", start, head=sha))
            self.assertEqual("vcs.ref.head.revision" in _attrs(card), kept, sha)
        for rigor, kept in (("high", True), ("standard", True), ("HIGH", False), ("", False)):
            start = _event(1, "attempt.started", rigor=rigor)
            card, = _spans(start, _event(2, "attempt.reported", start))
            self.assertEqual("factonio.rigor" in _attrs(card), kept, rigor)

    def test_privacy_omits_barrier_text_and_never_uses_gen_ai_system(self):
        for model, unit in (("see holdout/x", "holdout/peek"), ("m" * 257, " \x07bell "), ("/home/user", "/private/key")):
            start = _event(1, "attempt.started", model=model, unit=unit, provider="hold_out/provider")
            spans = _spans(start, _event(2, "attempt.reported", start, why="holdout", card_id="/private/card"))
            self.assertEqual(spans[0].name, "build")
            for value in ("hold", "gen_ai.", "factonio.unit", "/private/", "/home/"):
                self.assertNotIn(value, _line(spans).lower())
        start = _event(1, "attempt.started", model="m" * 256)
        card, = _spans(start, _event(2, "attempt.reported", start))
        self.assertEqual(_attrs(card)["gen_ai.request.model"], "m" * 256)

    def test_decisions_and_actions_use_the_named_start_not_the_latest(self):
        ask = _event(1, "decision.asked", question="private")
        other = _event(2, "decision.asked")
        request = _event(3, "action.requested", kind="notify")
        self.assertEqual(_spans(ask, other, request), [])
        events = [ask, other, request, _event(4, "action.requested", kind="notify"),
                  _event(5, "decision.made", ask, note="private"), _event(6, "decision.withdrawn", other),
                  _event(7, "action.settled", request, outcome="unknown"), _event(8, "decision.made"),
                  _event(9, "note.recorded", ask, text="private")]
        spans = _spans(*events)
        self.assertEqual([(s.start_ns, s.end_ns) for s in spans], [(o.unix_nanos(events[a].at), o.unix_nanos(events[b].at))
                         for a, b in ((0, 4), (1, 5), (2, 6), (7, 7), (8, 8))])
        self.assertTrue(spans[2].error)
        self.assertEqual(_attrs(spans[2])["error.type"], "unknown")
        self.assertNotIn("private", _line(spans))

    def test_report_uses_exact_roster_after_other_lanes_were_sent(self):
        first = _event(1, "round.opened", unit="one", head=SHA, pr_number=7,
                       panel_lanes=[{}, {"code_model": {"provider": "vertex"}}])
        other = _event(2, "round.opened", unit="two")
        sent = _event(3, "check.reported", first, lane="behavior", verdict="pass")
        code = _event(4, "check.reported", first, lane="code", entry=1, verdict="pass", vendor="google", model="gemini-2")
        spec = _event(5, "check.reported", first, lane="specialist:secret", verdict="reject", vendor="azure", model="gpt-4o")
        spans = _spans(first, other, sent, code, spec, seen=(sent.id,))
        self.assertEqual([s.name for s in spans], ["verify-code/one", "verify-specialist/one"])
        self.assertEqual([_attrs(s)["gen_ai.provider.name"] for s in spans], ["gcp.vertex_ai", "azure.ai.openai"])
        self.assertEqual([_attrs(s)["gen_ai.request.model"] for s in spans], ["gemini-2", "gpt-4o"])
        self.assertTrue(all(s.start_ns == o.unix_nanos(first.at) and _attrs(s)["vcs.change.id"] == "7" and
                            _attrs(s)["vcs.ref.head.revision"] == SHA for s in spans))
        self.assertNotIn("secret", _line(spans))

    def test_root_repository_facts(self):
        cases = [({"repo_url": "https://h/o/r.git.git"}, "https://h/o/r"), ({"repo_url": "https://u:p@h/o/r"}, None),
                 ({"repo_url": None}, None), ({"repo_url": "file:///x"}, None)]
        for kw, url in cases:
            self.assertEqual(_attrs(_spans(_event(1, "request.accepted", **kw))[0]).get("vcs.repository.url.full"), url)
        root = _attrs(_spans(_event(1, "request.accepted", repository="not a repo", mode="weird"))[0])
        self.assertEqual((root["cicd.pipeline.name"], root.get("factonio.mode"), root.get("factonio.repo"),
                          root.get("vcs.repository.name")), ("factonio", None, None, None))
        self.assertEqual(_spans(_event(1, "request.accepted", mode="bug"))[0].name, "RUN factonio bug")
        with self.assertRaises(ValueError):
            _spans(dataclasses.replace(_event(1, "request.accepted"), stream=""))

    def test_root_repository_facts_pass_the_information_barrier(self):
        cases = [("holdout/r", "https://h/holdout/r.git", (None, "r", None)),
                 ("o/holdout", "https://h/o/holdout", ("o/holdout", "holdout", "https://h/o/holdout")),
                 ("o/r", "https://h/o/r.git", ("o/r", "r", "https://h/o/r"))]
        for repo, url, expected in cases:
            with self.subTest(repo=repo):
                spans = _spans(_event(1, "request.accepted", repository=repo, repo_url=url))
                root = _attrs(spans[0])
                self.assertEqual(tuple(root.get(k) for k in ("factonio.repo", "vcs.repository.name",
                                                             "vcs.repository.url.full")), expected)
                self.assertFalse(contains_holdout_reference(_line(spans)))


    def test_landing_needs_confirmation(self):
        start = _event(1, "action.requested", kind="land", card_id="t_1", change_id=5, head=SHA)
        for outcome, merged, result in (("done", True, "merged"), ("done", False, "unknown"), ("refused", False, "refused")):
            end = _event(4, "action.settled", start, outcome=outcome, result=dict(merged=merged))
            span, = _spans(start, end)
            self.assertEqual((span.name, span.start_ns, span.end_ns, span.error), ("factonio.decision.land_change",
                             o.unix_nanos(start.at), o.unix_nanos(end.at), not merged))
            self.assertEqual([_attrs(span)[k] for k in ("factonio.phase", "factonio.card_id", "vcs.change.id",
                             "vcs.ref.head.revision", "factonio.result")], ["merge", "t_1", "5", SHA, result])
        span, = _spans(_event(4, "observation.recorded", kind="absorbed", evidence=dict(change_id=8, head_sha=SHA)))
        self.assertEqual((_attrs(span)["factonio.result"], _attrs(span)["vcs.change.id"]), ("merged", "8"))

    def test_invalid_envelopes_and_mismatched_starts_are_refused(self):
        start = _event(1, "attempt.started")
        end = _event(2, "attempt.reported", start)
        for events in ((end,), (start, dataclasses.replace(end, stream="another")), (start, dataclasses.replace(end, at="bad")),
                       (start, dataclasses.replace(end, id="bad")), (start, dataclasses.replace(end, type="check.reported"))):
            with self.assertRaises(ValueError):
                _spans(*events)

    def test_hidden_hooks_keep_distinct_ids_not_names(self):
        run = _event(1, "observation.recorded", kind="checks", result="pass", receipt=dict(duration_s=2,
                     hook_results=[dict(name=n, ok=True, duration_s=1) for n in ("holdout", "holdout/case", "[redacted]", "/home/x")]))
        spans = _spans(run)
        self.assertEqual([s.name for s in spans], ["mechanical_verify", "holdout", "hook", "hook", "hook"])
        self.assertEqual(len({s.span_id for s in spans}), 5)
        self.assertEqual(_parse(_line(spans))["orphan_spans"], 0)
        for private in ("holdout/case", "/home/x", "[redacted]"):
            self.assertNotIn(private, _line(spans))


class TestEncoding(unittest.TestCase):
    def test_request_shape(self):
        root = o.Span("a" * 32, "b" * 16, None, "root", 2, 5, 9, (("s", "x"), ("i", 3), ("b", True), ("f", False)),
                      (o.SpanEvent("ev", 7, (("k", 0),)),), (("c" * 32, "d" * 16),))
        child = o.Span("a" * 32, "e" * 16, "b" * 16, "child", 1, 6, 6, error=True)
        request = o.encode_export_request([root, child], service_version="0.9.0")
        self.assertEqual(request["resourceSpans"][0]["resource"], {"attributes": [
            {"key": "service.name", "value": {"stringValue": "factonio"}},
            {"key": "service.version", "value": {"stringValue": "0.9.0"}}]})
        scope = request["resourceSpans"][0]["scopeSpans"][0]
        self.assertEqual(scope["scope"], {"name": "factonio", "version": "0.9.0"})
        self.assertEqual(scope["spans"][0], {
            "traceId": "a" * 32, "spanId": "b" * 16, "name": "root", "kind": 2, "startTimeUnixNano": "5",
            "endTimeUnixNano": "9", "attributes": [
                {"key": "s", "value": {"stringValue": "x"}}, {"key": "i", "value": {"intValue": "3"}},
                {"key": "b", "value": {"boolValue": True}}, {"key": "f", "value": {"boolValue": False}}],
            "events": [{"name": "ev", "timeUnixNano": "7", "attributes": [{"key": "k", "value": {"intValue": "0"}}]}],
            "links": [{"traceId": "c" * 32, "spanId": "d" * 16}]})
        self.assertEqual((scope["spans"][1]["parentSpanId"], scope["spans"][1]["status"]), ("b" * 16, {"code": 2}))
        self.assertNotIn("status", scope["spans"][0])
        for version in (None, "", "  ", 3, "see holdout/x"):
            bare = o.encode_export_request([], service_version=version)["resourceSpans"][0]
            self.assertEqual((bare["resource"]["attributes"], bare["scopeSpans"][0]["scope"]),
                             ([{"key": "service.name", "value": {"stringValue": "factonio"}}], {"name": "factonio"}))

    def test_encode_line_is_compact_sorted_and_strict(self):
        self.assertEqual(o.encode_line({"b": 1, "a": [1, {"d": 2, "c": "é"}]}), '{"a":[1,{"c":"\\u00e9","d":2}],"b":1}')
        with self.assertRaises(ValueError):
            o.encode_line({"x": float("nan")})

    def test_export_timestamps_are_decimal_strings(self):
        line = _line([o.Span("a" * 32, "b" * 16, None, "n", 1, 5, 9, events=(o.SpanEvent("e", 7),))])
        doc = json.loads(line)
        for span in doc["resourceSpans"][0]["scopeSpans"][0]["spans"]:
            self.assertRegex(span["startTimeUnixNano"], r"\A[0-9]+\Z")
            self.assertGreaterEqual(int(span["endTimeUnixNano"]), int(span["startTimeUnixNano"]))
            for event in span["events"]:
                self.assertIsInstance(event["timeUnixNano"], str)
        self.assertFalse(line.endswith("\n"))


class TestSelfTraceEmitter(unittest.TestCase):
    """`tools/emit_self_traces.py`: the real span builders over a synthetic lifecycle, gated like an `o11y_check`."""

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("_emit_self_traces", PLUGIN_ROOT / "tools" / "emit_self_traces.py")
        assert spec is not None and spec.loader is not None
        cls.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.tool)

    def _emit(self, out: Any) -> tuple[int, dict[str, Any]]:
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = self.tool.main(["--out", str(out), "--json"])
        return code, json.loads(stdout.getvalue())

    def test_emitted_document_passes_the_otel_traces_report_gate(self):
        import tempfile
        from pathlib import Path

        from factonio.foundation.registries import validate_report_config
        from factonio.harness.reports import evaluate_report

        with tempfile.TemporaryDirectory(prefix="factonio-self-trace-") as tmp:
            out = Path(tmp) / "nested" / "dir" / "traces.json"
            code, receipt = self._emit(out)
            data = out.read_bytes()
            self.assertEqual((code, self._emit(out)[0], out.read_bytes()), (0, 0, data), "deterministic rewrite")
            self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["traces.json"], "no temp leftovers")
        self.assertEqual((receipt["ok"], receipt["spans"], receipt["error_spans"], receipt["missing_attributes"]),
                         (True, 5, 0, {}))
        config = validate_report_config({"parser": "otel_traces", "path": "traces.json",
                                         "required_attributes": ["factonio.phase", "service.name"]},
                                        hook_kind="o11y_check")
        summary = REPORT_PARSER_REGISTRY.get("otel_traces").parse(data)
        gate = evaluate_report(config, summary)
        self.assertEqual((gate["ok"], gate["violations"], gate["finding_count"]), (True, [], 0), gate)
        self.assertEqual((summary.metrics["spans"], summary.metrics["error_spans"], summary.metrics["orphan_spans"]),
                         (5, 0, 0))
        doc = json.loads(data)
        self.assertEqual(data.decode(), o.encode_line(doc) + "\n")
        resource = doc["resourceSpans"][0]
        self.assertEqual(resource["resource"]["attributes"], [{"key": "service.name", "value": {"stringValue": "factonio"}}])
        spans = resource["scopeSpans"][0]["spans"]
        attrs = [{a["key"]: a["value"]["stringValue"] for a in s["attributes"] if "stringValue" in a["value"]}
                 for s in spans]
        self.assertEqual([a["factonio.phase"] for a in attrs], ["workstream", "define", "build", "verify-code", "merge"])
        self.assertEqual({a["factonio.workstream"] for a in attrs}, {"factonio-self-trace"})
        self.assertEqual([s["status"] for s in spans], [{"code": 1}] * 5)
        self.assertEqual((spans[-1]["name"], attrs[-1]["factonio.result"]), ("factonio.decision.land_change", "merged"))

    def test_symlinked_or_non_regular_out_is_refused(self):
        import os
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="factonio-self-trace-") as tmp:
            target = Path(tmp) / "target.json"
            target.write_text("keep", encoding="utf-8")
            os.symlink(target, Path(tmp) / "link.json")
            for out in (Path(tmp) / "link.json", Path(tmp)):
                code, receipt = self._emit(out)
                self.assertEqual((code, receipt["ok"]), (2, False), out)
                self.assertIn("exists and is a symlink or not a regular file", receipt["error"])
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()
