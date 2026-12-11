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


def _card(card_id: str = "t_1", **kw: Any) -> o.CardFacts:
    return o.CardFacts(card_id, kw.pop("workstream", WS), **kw)


def _decision(decision_id: str = "d_1", decision: str = "spawn_build", ts: Any = "2026-12-10T07:15:03Z",
              **kw: Any) -> o.DecisionFacts:
    return o.DecisionFacts(decision_id, kw.pop("workstream", WS), decision, ts, **kw)


def _ws(*, cards: tuple[o.CardFacts, ...] = (), decisions: tuple[o.DecisionFacts, ...] = (), **kw: Any
        ) -> list[o.Span]:
    return o.project_workstream(o.WorkstreamFacts(WS, cards=cards, decisions=decisions, **kw))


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
        for record in (o.SpanEvent("e", 0), o.Span("a", "b", None, "n", 1, 0, 0), _decision(), _card(),
                       o.WorkstreamFacts(WS), settings):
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
        for name in ("Content-Type", "content-encoding", "Content-Length", "HOST", "Transfer-Encoding"):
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
        cards = (
            _card("t_1", phase="build", status="done", unit="otlp-core", provider="anthropic", model="claude-opus",
                  rigor="high", change_id=12, head_sha=SHA, created_at=T0, completed_at=T0 + 100),
            _card("t_2", phase="verify-code", status="done", verdict="reject", created_at=T0 + 50),
        )
        decisions = (
            _decision("d_1", "spawn_build", "2026-12-10T07:15:30Z", phase="build", result="ok", card_id="t_1"),
            _decision("d_2", "mechanical_verify", "2026-12-10T07:16:00Z", phase="verify", result="fail",
                      card_id="t_1", duration_s=30.5, head_sha=SHA, change_id=12,
                      hook_results=(("ruff", True, 1.5), ("mypy", False, 100.0), ("../x", True, None))),
            _decision("d_3", "start_workstream", "2026-12-10T07:14:00Z", phase="define"),
        )
        return _ws(cards=cards, decisions=decisions, repo="omnim-ai/factonio", mode="feature",
                   repo_url="https://github.com/omnim-ai/factonio.git")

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
        self.assertEqual((root.name, root.kind, root.span_id), ("RUN factonio feature", 2, o.span_id_for(WS, "workstream")))
        self.assertEqual(_attrs(root), {
            "cicd.pipeline.name": "factonio feature", "cicd.pipeline.run.id": WS, "cicd.pipeline.result": "failure",
            "vcs.repository.name": "factonio", "vcs.repository.url.full": "https://github.com/omnim-ai/factonio",
            "factonio.workstream": WS, "factonio.mode": "feature", "factonio.repo": "omnim-ai/factonio"})
        self.assertEqual([e.name for e in root.events], ["factonio.decision.start_workstream"])
        self.assertEqual((root.start_ns, root.end_ns), (o.unix_nanos("2026-12-10T07:14:00Z"), (T0 + 100) * 10**9))
        self.assertFalse(root.error)

    def test_card_spans(self):
        spans = {s.span_id: s for s in self._fixture()}
        build = spans[o.span_id_for(WS, "card", "t_1")]
        self.assertEqual((build.name, build.kind, build.parent_span_id), ("build/otlp-core", 1,
                                                                          o.span_id_for(WS, "workstream")))
        self.assertEqual(_attrs(build), {
            "cicd.pipeline.task.name": "build/otlp-core", "cicd.pipeline.task.run.id": "t_1",
            "cicd.pipeline.task.run.result": "success", "cicd.pipeline.task.type": "build",
            "gen_ai.provider.name": "anthropic", "gen_ai.request.model": "claude-opus", "vcs.change.id": "12",
            "vcs.ref.head.revision": SHA, "factonio.workstream": WS, "factonio.phase": "build",
            "factonio.card_id": "t_1", "factonio.unit": "otlp-core", "factonio.rigor": "high"})
        self.assertEqual([e.name for e in build.events], ["factonio.decision.spawn_build",
                                                          "factonio.decision.mechanical_verify"])
        self.assertEqual(dict(build.events[0].attributes), {"factonio.decision.id": "d_1",
                                                            "factonio.decision.phase": "build",
                                                            "factonio.decision.result": "ok"})
        self.assertEqual((build.start_ns, build.end_ns), (T0 * 10**9, (T0 + 100) * 10**9))
        verify = spans[o.span_id_for(WS, "card", "t_2")]
        self.assertEqual((_attrs(verify)["cicd.pipeline.task.run.result"], _attrs(verify)["error.type"], verify.error),
                         ("failure", "reject", True))
        self.assertEqual(_attrs(verify)["cicd.pipeline.task.type"], "test")
        self.assertNotIn("gen_ai.provider.name", _attrs(verify))

    def test_mechanical_verify_and_hook_spans(self):
        spans = {s.span_id: s for s in self._fixture()}
        mv = spans[o.span_id_for(WS, "mv", "d_2")]
        end = o.unix_nanos("2026-12-10T07:16:00Z")
        assert end is not None
        self.assertEqual((mv.parent_span_id, mv.start_ns, mv.end_ns, mv.error),
                         (o.span_id_for(WS, "card", "t_1"), end - 30_500_000_000, end, True))
        self.assertEqual(_attrs(mv), {
            "cicd.pipeline.task.name": "mechanical_verify", "cicd.pipeline.task.run.id": "d_2",
            "cicd.pipeline.task.run.result": "failure", "cicd.pipeline.task.type": "test", "vcs.change.id": "12",
            "vcs.ref.head.revision": SHA, "error.type": "mv_fail", "factonio.workstream": WS,
            "factonio.phase": "verify", "factonio.card_id": "t_1"})
        ruff = spans[o.span_id_for(WS, "hook", "d_2", 0, "ruff")]
        mypy = spans[o.span_id_for(WS, "hook", "d_2", 1, "mypy")]
        anon = spans[o.span_id_for(WS, "hook", "d_2", 2, "../x")]
        self.assertEqual((ruff.parent_span_id, ruff.start_ns, ruff.end_ns, ruff.error),
                         (mv.span_id, mv.start_ns, mv.start_ns + 1_500_000_000, False))
        self.assertEqual((mypy.end_ns, mypy.error, _attrs(mypy)["error.type"]), (end, True, "hook_failed"))
        self.assertEqual((anon.name, anon.start_ns, anon.end_ns), ("hook", mv.start_ns, mv.start_ns))
        self.assertEqual(_attrs(ruff), {
            "cicd.pipeline.task.name": "ruff", "cicd.pipeline.task.run.id": "d_2/0",
            "cicd.pipeline.task.run.result": "success", "cicd.pipeline.task.type": "test",
            "factonio.workstream": WS, "factonio.phase": "verify"})

    def test_mv_result_mapping_and_clamping(self):
        cases = {"pass": ("success", None), "fail": ("failure", "mv_fail"), "skipped": ("skip", None),
                 "pending": ("error", "mv_error"), "": ("error", "mv_error")}
        for result, (mapped, error_type) in cases.items():
            with self.subTest(result=result):
                mv = _ws(decisions=(_decision("d_9", "deterministic_verify", "1970-01-01T00:00:01Z", result=result,
                                              duration_s=5),))[1]
                self.assertEqual((_attrs(mv)["cicd.pipeline.task.run.result"], _attrs(mv).get("error.type"),
                                  mv.error, mv.start_ns, mv.end_ns, mv.parent_span_id),
                                 (mapped, error_type, error_type is not None, 0, 10**9, o.span_id_for(WS, "workstream")))

    def test_card_results(self):
        cases = [({"status": "done"}, "success", None), ({"status": "done", "verdict": " Pass "}, "success", None),
                 ({"status": "done", "verdict": "Changes_Requested"}, "failure", "reject"),
                 ({"status": "done", "verdict": "inconclusive"}, "error", "inconclusive"),
                 ({"status": "archived", "last_run_outcome": "timed_out"}, "timeout", "timed_out"),
                 ({"status": "archived", "last_run_outcome": "crashed"}, "cancellation", None),
                 ({"status": "running"}, None, None), ({"status": "blocked"}, None, None)]
        for kw, result, error_type in cases:
            with self.subTest(kw=kw):
                card = _ws(cards=(_card(created_at=T0, **kw),))[1]
                self.assertEqual((_attrs(card).get("cicd.pipeline.task.run.result"), _attrs(card).get("error.type"),
                                  card.error), (result, error_type, error_type is not None))

    def test_root_results(self):
        done, running = _card("t_1", status="done"), _card("t_2", status="running")
        archived, failed = _card("t_3", status="archived"), _card("t_4", status="done", verdict="reject")
        timeout = _card("t_5", status="archived", last_run_outcome="timed_out")
        completed, archive = _decision("d_c", "workstream_completed"), _decision("d_a", "archive_workstream")
        cases = [((done, running), (completed,), "success"), ((done, running), (archive,), "cancellation"),
                 ((archived, timeout), (), "cancellation"), ((done, running), (), None), ((done, failed), (), "failure"),
                 ((done, timeout), (), "failure"), ((done, archived), (), "success"), ((), (), "success")]
        for cards, decisions, result in cases:
            with self.subTest(cards=[c.card_id for c in cards], decisions=[d.decision for d in decisions]):
                root = _ws(cards=cards, decisions=decisions)[0]
                self.assertEqual(_attrs(root).get("cicd.pipeline.result"), result)

    def test_task_types_rigor_and_change_facts(self):
        for phase, task_type in (("build", "build"), ("verify-code", "test"), ("verify-behavior", "test"),
                                 ("verify-formal", "test"), ("merge", "deploy"), ("define", None), ("", None)):
            with self.subTest(phase=phase):
                card = _ws(cards=(_card(phase=phase, created_at=T0),))[1]
                self.assertEqual(_attrs(card).get("cicd.pipeline.task.type"), task_type)
                self.assertEqual(card.name, phase or "card")
        good = {12: "12", "7": "7", 10**19 - 1: str(10**19 - 1)}
        for value in (0, -1, True, "012", "x", 10**19, 1.0, None, *good):
            with self.subTest(change_id=value):
                card = _ws(cards=(_card(change_id=value, created_at=T0),))[1]
                self.assertEqual(_attrs(card).get("vcs.change.id"), good.get(value))
        for sha, kept in ((SHA, True), ("c" * 64, True), (SHA.upper(), False), (SHA[:39], False), (None, False)):
            card = _ws(cards=(_card(head_sha=sha, created_at=T0),))[1]
            self.assertEqual("vcs.ref.head.revision" in _attrs(card), kept, sha)
        for rigor, kept in (("high", True), ("standard", True), ("HIGH", False), ("", False)):
            card = _ws(cards=(_card(rigor=rigor, created_at=T0),))[1]
            self.assertEqual("factonio.rigor" in _attrs(card), kept, rigor)

    def test_privacy_omits_barrier_text_and_never_uses_gen_ai_system(self):
        card = _card(phase="build", unit="holdout-peek", model="see holdout/x", provider="hold_out", created_at=T0)
        decision = _decision(decision="read_holdouts", result="holdout/a", phase="holdout/b", card_id="t_1")
        line = _line(_ws(cards=(card,), decisions=(decision,)))
        self.assertNotIn("hold", line.lower())
        self.assertNotIn("gen_ai.system", line)
        spans = _ws(cards=(card,), decisions=(decision,))
        self.assertEqual(spans[1].name, "build")
        self.assertEqual(spans[1].events[0].name, "factonio.decision.custom")
        long_text = _card(model="m" * 257, unit=" \x07bell ", created_at=T0)
        attrs = _attrs(_ws(cards=(long_text,))[1])
        self.assertNotIn("gen_ai.request.model", attrs)
        self.assertNotIn("factonio.unit", attrs)
        self.assertEqual(_attrs(_ws(cards=(_card(model="m" * 256, created_at=T0),))[1])["gen_ai.request.model"],
                         "m" * 256)

    def test_decision_event_names_and_filtering(self):
        decisions = (_decision("d_b", "Land Change!!", "2026-12-10T07:15:03Z", result="  OK:Merged "),
                     _decision("d_a", "", "2026-12-10T07:15:03Z"), _decision("d_c", "x" * 80, "2026-12-10T07:15:01Z"),
                     _decision("d_b", "dup", "2026-12-10T07:15:00Z"), _decision("d_z", "other", workstream="ws-x"),
                     _decision("d_y", "bad_ts", ts="2026-12-10"), _decision(" ", "blank_id"))
        root = _ws(decisions=decisions)[0]
        self.assertEqual([e.name for e in root.events],
                         ["factonio.decision." + "x" * 64, "factonio.decision.custom", "factonio.decision.land_change"])
        self.assertEqual(dict(root.events[2].attributes), {"factonio.decision.id": "d_b",
                                                           "factonio.decision.result": "ok_merged"})
        self.assertEqual(o._token("__a b__"), "a_b")
        with self.assertRaises(ValueError):
            o._decision_ns(_decision(ts="bad"))

    def test_cards_are_unique_sorted_and_bounded(self):
        cards = (_card("t_b", created_at=T0 + 10, started_at=T0 + 5), _card("t_a", completed_at=T0 + 20),
                 _card("t_b", created_at=0), _card("t_x", workstream="other"), _card(" "), _card("t_c"))
        decisions = (_decision("d_1", ts="2026-12-10T07:15:33Z", card_id="t_a"),)
        spans = _ws(cards=cards, decisions=decisions)
        self.assertEqual([_attrs(s)["factonio.card_id"] for s in spans[1:]], ["t_a", "t_b", "t_c"])
        self.assertEqual([(s.start_ns, s.end_ns) for s in spans],
                         [((T0 + 5) * 10**9, (T0 + 30) * 10**9), ((T0 + 20) * 10**9, (T0 + 30) * 10**9),
                          ((T0 + 5) * 10**9, (T0 + 10) * 10**9), ((T0 + 5) * 10**9, (T0 + 5) * 10**9)])
        lone = _ws(cards=(_card("t_1"),))
        self.assertEqual([(s.start_ns, s.end_ns) for s in lone], [(0, 0), (0, 0)])

    def test_root_repository_facts(self):
        cases = [({"repo_url": "https://h/o/r.git.git"}, "https://h/o/r"), ({"repo_url": "https://u:p@h/o/r"}, None),
                 ({"repo_url": None}, None), ({"repo_url": "file:///x"}, None)]
        for kw, url in cases:
            self.assertEqual(_attrs(_ws(**kw)[0]).get("vcs.repository.url.full"), url)
        root = _attrs(_ws(repo="not a repo", mode="weird")[0])
        self.assertEqual((root["cicd.pipeline.name"], root.get("factonio.mode"), root.get("factonio.repo"),
                          root.get("vcs.repository.name")), ("factonio", None, None, None))
        self.assertEqual(_ws(mode="bug")[0].name, "RUN factonio bug")
        with self.assertRaises(ValueError):
            o.project_workstream(o.WorkstreamFacts(""))

    def test_root_repository_facts_pass_the_information_barrier(self):
        cases = [("holdout/r", "https://h/holdout/r.git", (None, "r", None)),
                 ("o/holdout", "https://h/o/holdout", (None, None, None)),
                 ("o/r", "https://h/o/r.git", ("o/r", "r", "https://h/o/r"))]
        for repo, url, expected in cases:
            with self.subTest(repo=repo):
                spans = _ws(repo=repo, repo_url=url)
                root = _attrs(spans[0])
                self.assertEqual(tuple(root.get(k) for k in ("factonio.repo", "vcs.repository.name",
                                                             "vcs.repository.url.full")), expected)
                self.assertFalse(contains_holdout_reference(_line(spans)))


class TestLiveProjection(unittest.TestCase):
    def test_live_decision_span_links_to_export_ids(self):
        spans = o.live_decision_spans(_decision("d_1", "land_change", phase="merge", result="merged", card_id="t_1",
                                                change_id=5, head_sha=SHA))
        self.assertEqual(len(spans), 1)
        span = spans[0]
        trace = o.trace_id_for(WS)
        self.assertEqual((span.span_id, span.parent_span_id, span.name, span.start_ns, span.end_ns),
                         (o.span_id_for(WS, "live", "decision", "d_1"), None, "factonio.decision.land_change",
                          o.unix_nanos("2026-12-10T07:15:03Z"), o.unix_nanos("2026-12-10T07:15:03Z")))
        self.assertEqual(span.links, ((trace, o.span_id_for(WS, "workstream")), (trace, o.span_id_for(WS, "card", "t_1"))))
        self.assertEqual(_attrs(span), {"factonio.workstream": WS, "factonio.phase": "merge", "factonio.card_id": "t_1",
                                        "vcs.change.id": "5", "vcs.ref.head.revision": SHA})
        self.assertEqual([e.name for e in span.events], ["factonio.decision.land_change"])
        loose = o.live_decision_spans(_decision("d_2"))[0]
        self.assertEqual(loose.links, ((trace, o.span_id_for(WS, "workstream")),))

    def test_live_mv_payload_holds_mv_and_hook_children(self):
        spans = o.live_decision_spans(_decision("d_2", "mechanical_verify", result="pass", duration_s=2,
                                                hook_results=(("ruff", True, 1),)))
        mv, hook = spans
        self.assertEqual((mv.span_id, mv.parent_span_id, hook.parent_span_id, hook.span_id),
                         (o.span_id_for(WS, "live", "mv", "d_2"), None, mv.span_id,
                          o.span_id_for(WS, "live", "hook", "d_2", 0, "ruff")))
        self.assertEqual([e.name for e in mv.events], ["factonio.decision.mechanical_verify"])
        self.assertEqual(_parse(_line(spans))["orphan_spans"], 0)

    def test_unexportable_decisions_emit_nothing(self):
        for d in (_decision(workstream=""), _decision(workstream="  "), _decision(ts="bad"), _decision(" ")):
            self.assertEqual(o.live_decision_spans(d), [])

    def test_live_card_runs(self):
        card = _card("t_1", phase="build", status="done", created_at=T0, started_at=T0 + 1)
        run = {"id": 7, "started_at": T0 + 2, "ended_at": T0 + 9, "outcome": "crashed"}
        cases = [("completed", run, "success", None), ("blocked", run, None, None),
                 ("exited", run, "error", "crashed"), ("exited", {**run, "outcome": "timed_out"}, "timeout", "timed_out"),
                 ("exited", {**run, "outcome": None}, "error", "crashed")]
        for event, r, result, error_type in cases:
            with self.subTest(event=event, outcome=r["outcome"]):
                (span,) = o.live_card_run_spans(card, r, event)
                attrs = _attrs(span)
                self.assertEqual((attrs.get("cicd.pipeline.task.run.result"), attrs.get("error.type"), span.error),
                                 (result, error_type, error_type is not None))
                self.assertEqual((span.span_id, span.parent_span_id, attrs["cicd.pipeline.task.run.id"]),
                                 (o.span_id_for(WS, "live", "card", "t_1", "7", event), None, "t_1/7"))
                self.assertEqual((span.start_ns, span.end_ns), ((T0 + 2) * 10**9, (T0 + 9) * 10**9))
                self.assertEqual(span.links[1], (o.trace_id_for(WS), o.span_id_for(WS, "card", "t_1")))

    def test_live_card_run_bounds_and_refusals(self):
        card = _card("t_1", created_at=T0, completed_at=T0 + 4)
        (span,) = o.live_card_run_spans(card, {"id": 0}, "completed")
        self.assertEqual((span.start_ns, span.end_ns), (T0 * 10**9, (T0 + 4) * 10**9))
        (late,) = o.live_card_run_spans(card, {"id": "r1", "started_at": T0 + 9}, "blocked")
        self.assertEqual((late.start_ns, late.end_ns), ((T0 + 9) * 10**9, (T0 + 9) * 10**9))
        for c, run, event in ((card, {"id": 1}, "finished"), (card, {"id": -1}, "completed"),
                              (card, {"id": True}, "completed"), (card, {}, "completed"),
                              (card, None, "completed"), (_card("t_1"), {"id": 1}, "completed"),
                              (_card(" ", created_at=T0), {"id": 1}, "completed"),
                              (_card(workstream=" ", created_at=T0), {"id": 1}, "completed")):
            with self.subTest(run=run, event=event):
                self.assertEqual(o.live_card_run_spans(c, run, event), [])

    def test_live_file_and_export_parse_together(self):
        card = _card("t_1", phase="build", status="done", created_at=T0, completed_at=T0 + 9)
        decisions = (_decision("d_1", "spawn_build", card_id="t_1"),
                     _decision("d_2", "mechanical_verify", result="fail", card_id="t_1",
                               hook_results=(("ruff", False, 1),)))
        lines = [_line(o.live_decision_spans(d)) for d in decisions]
        lines.append(_line(o.live_card_run_spans(card, {"id": 1, "started_at": T0}, "completed")))
        lines.append(_line(_ws(cards=(card,), decisions=decisions)))
        metrics = _parse(*lines)
        self.assertEqual((metrics["spans"], metrics["orphan_spans"], metrics["traces"]), (8, 0, 1))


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
        line = _line(_ws(cards=(_card(created_at=T0, completed_at=T0 + 1.25),),
                         decisions=(_decision(card_id="t_1"),)))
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
        self.assertEqual([a["factonio.phase"] for a in attrs], ["workstream", "define", "build", "verify", "land_gate"])
        self.assertEqual({a["factonio.workstream"] for a in attrs}, {"factonio-self-trace"})
        self.assertEqual([s["status"] for s in spans], [{"code": 1}] * 5)
        self.assertEqual([e["name"] for e in spans[-1]["events"]], ["factonio.decision.land_change"])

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
