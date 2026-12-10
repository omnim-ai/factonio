"""Pure OTLP 1.12.0 ``http/json`` encoder core for Factonio's own delivery pipeline (zero I/O, Foundation-only).

Deterministic trace / span ids, endpoint / header / settings validation, and the OTel CI/CD, VCS and GenAI semantic
convention mapping of Workstream, Card, Mechanical Verification and `trail.db` decision facts into
``ExportTraceServiceRequest`` documents. Metadata only: no decision ``why``, evidence, prompt, diff, card title / body,
header value or Information Barrier-restricted text ever reaches a span. File / HTTP / store shells live in
``runtime/``.

Export ids: root ``("workstream",)``, Card ``("card", card_id)``, MV ``("mv", decision_id)``, hook ``("hook",
decision_id, index, name)``. Live payloads are self-contained (no ``parentSpanId`` across payloads) and use the
``"live"`` id namespace, linking back to the export root / Card spans through ``links``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence, Union

from ..foundation.validators import FULL_SHA_LOWER_PATTERN, OWNER_REPO_RE
from ..foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS,
    MECHANICAL_VERIFY_DECISIONS,
    OTLP_EXPORT_MODES,
    REJECT_VERDICTS,
    RIGOR_LEVELS,
    VENDOR_ALIASES,
    WORKSTREAM_MODES,
    contains_holdout_reference,
    duration_or_none,
    is_public_hook_name,
    is_utf8_text,
)

OTLP_SPEC_VERSION = "1.12.0"
SPAN_KIND_INTERNAL = 1
SPAN_KIND_SERVER = 2
STATUS_CODE_ERROR = 2
PIPELINE_RESULTS: tuple[str, ...] = ("success", "failure", "error", "timeout", "cancellation", "skip")
LIVE_HTTP_TIMEOUT_S = 2.0
EXPORT_HTTP_TIMEOUT_S = 10.0
AUTH_HEADER_ENV_VARS: tuple[str, ...] = ("OTEL_EXPORTER_OTLP_TRACES_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS")
COMPRESSION_ENV_VARS: tuple[str, ...] = ("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION", "OTEL_EXPORTER_OTLP_COMPRESSION")
DEFAULT_TRACES_RELPATH: tuple[str, ...] = ("traces", "factory-traces.jsonl")
SERVICE_NAME = "factonio"
# Headers the HTTP sink owns: an env member naming one is dropped (key-only warning).
RESERVED_HEADERS: frozenset[str] = frozenset(
    {"content-type", "content-encoding", "content-length", "host", "transfer-encoding"})
# `live_card_run_spans` events: `kanban_task_completed`, `kanban_task_blocked`, non-clean `on_kanban_worker_exited`.
LIVE_CARD_EVENTS: tuple[str, ...] = ("completed", "blocked", "exited")
MAX_UNIX_NANO = 2**64 - 1
MAX_ENDPOINT_LEN = 2048
MAX_TEXT_LEN = 256
_ERROR_RESULTS = frozenset({"failure", "error", "timeout"})

AttrValue = Union[str, int, bool]
Attrs = tuple[tuple[str, AttrValue], ...]

_ISO_Z_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_ENDPOINT_RE = re.compile(
    rf"https?://(?:{_LABEL}(?:\.{_LABEL})*|\[(?P<ip6>[0-9A-Fa-f:.]+)\])(?::(?P<port>[0-9]{{1,5}}))?"
    r"(?P<path>(?:/(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})*)*)")
_ENDPOINT_ERROR = ("otlp_endpoint must be an http:// or https:// URL with a host, an optional port 1-65535 and a path, "
                   "and no credentials, query, fragment, whitespace or control characters")
_HEADER_KEY_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_PERCENT_RE = re.compile(rb"%([0-9A-Fa-f]{2})")
_BAD_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_TOKEN_JUNK_RE = re.compile(r"[^a-z0-9_.-]+")
_PROVIDER_JUNK_RE = re.compile(r"[^a-z0-9._-]+")
_MODEL_SPLIT_RE = re.compile(r"[/.:\s]+")
_STEM_SPLIT_RE = re.compile(r"[-_]")
_CHANGE_ID_RE = re.compile(r"[1-9][0-9]{0,18}")
_FULL_SHA_LOWER_RE = re.compile(FULL_SHA_LOWER_PATTERN)
_GIT_SUFFIX_RE = re.compile(r"(?:\.git)+\Z")

# OTel GenAI `gen_ai.provider.name` well-known values by Hermes provider id or `VENDOR_ALIASES` family.
_PROVIDER_NAMES: dict[str, str] = {
    "azure": "azure.ai.openai", "azure-openai": "azure.ai.openai", "azure-foundry": "azure.ai.inference",
    "vertex": "gcp.vertex_ai", "vertex-ai": "gcp.vertex_ai", "vertexai": "gcp.vertex_ai",
    "google-vertex": "gcp.vertex_ai", "gemini": "gcp.gemini", "google": "gcp.gemini", "bedrock": "aws.bedrock",
    "aws-bedrock": "aws.bedrock", "xai": "x_ai", "x-ai": "x_ai", "mistral": "mistral_ai", "mistralai": "mistral_ai",
}
_TASK_TYPES: dict[str, str] = {
    "build": "build", "verify-code": "test", "verify-behavior": "test", "verify-formal": "test", "merge": "deploy",
}
_MV_RESULTS: dict[str, tuple[str, Optional[str]]] = {
    "pass": ("success", None), "fail": ("failure", "mv_fail"), "skipped": ("skip", None),
}


# --- records -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SpanEvent:
    name: str
    time_ns: int
    attributes: Attrs = ()


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    name: str
    kind: int
    start_ns: int
    end_ns: int
    attributes: Attrs = ()
    events: tuple[SpanEvent, ...] = ()
    links: tuple[tuple[str, str], ...] = ()
    error: bool = False


@dataclass(frozen=True)
class DecisionFacts:
    """One `trail.db` decision's metadata; ``ts`` is ISO-8601 ``...Z`` text, ``hook_results`` the MV receipt's
    ``(name, ok, duration_s)`` tuples."""

    decision_id: str
    workstream: str
    decision: str
    ts: Any
    phase: str = ""
    result: str = ""
    card_id: str = ""
    change_id: Any = None
    head_sha: Any = None
    duration_s: Any = None
    hook_results: tuple[tuple[Any, Any, Any], ...] = ()


@dataclass(frozen=True)
class CardFacts:
    """One Factonio Kanban Card's metadata; timestamps are epoch seconds."""

    card_id: str
    workstream: str
    phase: str = ""
    status: str = ""
    verdict: str = ""
    unit: str = ""
    provider: str = ""
    model: str = ""
    rigor: str = ""
    change_id: Any = None
    head_sha: Any = None
    created_at: Any = None
    started_at: Any = None
    completed_at: Any = None
    last_run_ended_at: Any = None
    last_run_outcome: str = ""


@dataclass(frozen=True)
class WorkstreamFacts:
    workstream: str
    repo: str = ""
    mode: str = ""
    repo_url: Optional[str] = None
    cards: tuple[CardFacts, ...] = ()
    decisions: tuple[DecisionFacts, ...] = ()


# --- ids and time --------------------------------------------------------------------------------------------------


def _nonzero(digest: str) -> str:
    """``digest``, or (all-zero, never in practice) the same slice with its last hex digit set to ``1``."""
    return digest if digest.strip("0") else digest[:-1] + "1"


def _slug(workstream: Any) -> str:
    if not isinstance(workstream, str) or not workstream.strip() or not is_utf8_text(workstream):
        raise ValueError("workstream must be non-blank UTF-8 text")
    return workstream


def trace_id_for(workstream: str) -> str:
    """32 lowercase hex: the first 128 bits of SHA-256 over ``factonio.trace\\0<slug>``."""
    return _nonzero(hashlib.sha256(b"factonio.trace\x00" + _slug(workstream).encode("utf-8")).hexdigest()[:32])


def span_id_for(workstream: str, *parts: Union[str, int]) -> str:
    """16 lowercase hex: the first 64 bits of SHA-256 over ``factonio.span\\0`` + the NUL-joined slug and parts."""
    text = "\x00".join((_slug(workstream), *(str(part) for part in parts)))
    return _nonzero(hashlib.sha256(f"factonio.span\x00{text}".encode("utf-8")).hexdigest()[:16])


def _bounded(nanos: int) -> Optional[int]:
    return nanos if 0 <= nanos <= MAX_UNIX_NANO else None


def _iso_nanos(text: str) -> Optional[int]:
    if not _ISO_Z_RE.fullmatch(text):
        return None
    try:
        delta = datetime.fromisoformat(text[:-1] + "+00:00") - _EPOCH
    except ValueError:
        return None
    return _bounded((delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000)


def unix_nanos(value: Any) -> Optional[int]:
    """Epoch seconds (``int`` / finite ``float``) or ISO-8601 ``...Z`` text as integer nanoseconds (exact microsecond
    arithmetic), else ``None`` (booleans, negatives, out-of-range and anything else)."""
    if isinstance(value, str):
        return _iso_nanos(value)
    if type(value) is int:
        return _bounded(value * 1_000_000_000)
    if type(value) is float:
        try:
            return _bounded(round(value * 1_000_000) * 1_000)
        except (OverflowError, ValueError):  # inf / nan
            return None
    return None


def _duration_ns(value: Any) -> int:
    seconds = duration_or_none(value)
    return 0 if seconds is None else round(seconds * 1_000_000) * 1_000


# --- endpoint, headers, compression ---------------------------------------------------------------------------------


def _is_ipv6(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return False
    return True


def _endpoint_match(value: Any) -> re.Match[str]:
    match = _ENDPOINT_RE.fullmatch(value) if isinstance(value, str) and len(value) <= MAX_ENDPOINT_LEN else None
    if match is None or not 1 <= int(match.group("port") or 1) <= 65535:
        raise ValueError(_ENDPOINT_ERROR)
    if match.group("ip6") is not None and not _is_ipv6(match.group("ip6")):
        raise ValueError(_ENDPOINT_ERROR)
    return match


def validate_otlp_endpoint(value: Any) -> str:
    """``value`` when it is an ``http://`` / ``https://`` URL with a host, optional port 1-65535 and path; any
    user-info, query, fragment, whitespace or control character raises ``ValueError`` (never echoing ``value``)."""
    return _endpoint_match(value).group(0)


def otlp_traces_url(endpoint: Any) -> str:
    """The OTLP/HTTP traces URL: ``endpoint`` + ``/v1/traces`` unless its path already ends with it (no ``//``)."""
    match = _endpoint_match(endpoint)
    path = match.group("path").rstrip("/")
    return endpoint[:match.start("path")] + (path if path.endswith("/v1/traces") else f"{path}/v1/traces")


def _percent_decode(text: str) -> Optional[str]:
    if _BAD_PERCENT_RE.search(text):
        return None
    try:
        return _PERCENT_RE.sub(lambda m: bytes([int(m.group(1), 16)]), text.encode("utf-8")).decode("utf-8")
    except UnicodeError:
        return None


def _header_member(member: str) -> Union[tuple[str, str], str]:
    """One W3C Baggage list member as ``(key, decoded value)``, else its key-only warning."""
    key, sep, value = member.split(";", 1)[0].partition("=")
    key = key.strip(" \t")
    if not sep or not _HEADER_KEY_RE.fullmatch(key):
        return "dropped an OTLP header member with a missing or invalid key"
    if key.lower() in RESERVED_HEADERS:
        return f"dropped reserved OTLP header {key.lower()}"
    decoded = _percent_decode(value.strip(" \t"))
    if decoded is None or _CONTROL_RE.search(decoded):
        return f"dropped OTLP header {key}: invalid value"
    return key, decoded


def _header_list(value: Any) -> tuple[dict[str, tuple[str, str]], list[str]]:
    headers: dict[str, tuple[str, str]] = {}
    warnings: list[str] = []
    for member in value.split(",") if isinstance(value, str) else ():
        if not member.strip(" \t"):
            continue
        parsed = _header_member(member)
        if isinstance(parsed, str):
            warnings.append(parsed)
        else:
            headers[parsed[0].lower()] = parsed
    return headers, warnings


def parse_otlp_headers(traces_value: Any, generic_value: Any
                       ) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """``(headers, warnings)`` from the ``OTEL_EXPORTER_OTLP_TRACES_HEADERS`` / ``OTEL_EXPORTER_OTLP_HEADERS``
    values: the traces list wins per case-insensitive key; headers sorted by lowercase key; warnings name keys only."""
    generic, warnings = _header_list(generic_value)
    traces, traces_warnings = _header_list(traces_value)
    merged = {**generic, **traces}
    return tuple(merged[key] for key in sorted(merged)), tuple(dict.fromkeys(warnings + traces_warnings))


def resolve_otlp_compression(traces_value: Any, generic_value: Any) -> str:
    """``gzip`` when the first non-blank of the traces / generic compression values is ``gzip``, else ``none``."""
    for value in (traces_value, generic_value):
        if isinstance(value, str) and value.strip():
            return "gzip" if value.strip().lower() == "gzip" else "none"
    return "none"


# --- settings -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OtlpSettings:
    export: str
    export_source: str
    endpoint: Optional[str]
    traces_url: Optional[str]
    endpoint_source: str
    file_path: Optional[str]
    file_source: str
    file_enabled: bool
    http_enabled: bool
    warnings: tuple[str, ...]


def _unset(value: Any) -> bool:
    return value is None or value == ""


def _export_mode(raw: Mapping[str, Any]) -> tuple[str, str, Optional[str]]:
    value = raw.get("otlp_export")
    if _unset(value):
        return "off", "default", None
    if isinstance(value, str) and value in OTLP_EXPORT_MODES:
        return value, "global", None
    return "off", "invalid", "otlp_export is invalid; trace export is off"


def _endpoint_setting(raw: Mapping[str, Any]) -> tuple[Optional[str], Optional[str], str, Optional[str]]:
    value = raw.get("otlp_endpoint")
    if _unset(value):
        return None, None, "default", None
    try:
        return validate_otlp_endpoint(value), otlp_traces_url(value), "global", None
    except ValueError:
        return None, None, "invalid", "otlp_endpoint is invalid; HTTP trace export is disabled"


def _file_setting(raw: Mapping[str, Any], default: str) -> tuple[Optional[str], str, Optional[str]]:
    value = raw.get("otlp_file_path")
    if _unset(value):
        return default, "default", None
    if (isinstance(value, str) and is_utf8_text(value) and value.startswith("/") and not value.endswith("/")
            and not _CONTROL_RE.search(value)):
        return value, "custom", None
    return None, "invalid", "otlp_file_path is invalid; file trace export is disabled"


def resolve_otlp_settings(raw: Mapping[str, Any], *, default_file_path: str) -> OtlpSettings:
    """Effective OTLP settings from the root `config.yaml` plugin settings; every invalid value fails closed (no sink)
    with a warning that never echoes it."""
    raw = raw if isinstance(raw, Mapping) else {}
    export, export_source, export_warning = _export_mode(raw)
    endpoint, url, endpoint_source, endpoint_warning = _endpoint_setting(raw)
    path, file_source, file_warning = _file_setting(raw, default_file_path)
    wants_http = export in ("http", "both")
    missing = "otlp_export needs otlp_endpoint for HTTP trace export" if wants_http and endpoint_source == "default" \
        else None
    return OtlpSettings(
        export, export_source, endpoint, url, endpoint_source, path, file_source,
        file_enabled=export in ("file", "both") and path is not None, http_enabled=wants_http and url is not None,
        warnings=tuple(w for w in (export_warning, endpoint_warning, file_warning, missing) if w),
    )


def _sinks(settings: OtlpSettings) -> list[str]:
    return [name for name, enabled in (("file", settings.file_enabled), ("http", settings.http_enabled)) if enabled]


def telemetry_view(settings: OtlpSettings) -> dict[str, Any]:
    """The `/v2/policy` ``telemetry`` block: never a file path, an invalid endpoint's text or a header."""
    return {
        "otlp_export": {"value": settings.export if settings.export_source == "global" else None, "inherited": "off",
                        "effective": settings.export, "source": settings.export_source},
        "otlp_endpoint": {"value": settings.endpoint, "effective": settings.traces_url,
                          "source": settings.endpoint_source},
        "file_sink": settings.file_source, "sinks": _sinks(settings), "auth_header_env": list(AUTH_HEADER_ENV_VARS),
        "warnings": list(settings.warnings),
    }


def settings_payload(settings: OtlpSettings, *, header_count: int, compression: str) -> dict[str, Any]:
    """The owner-side ``hermes factonio telemetry`` body (header count only, never a header name or value)."""
    if type(header_count) is not int or header_count < 0:
        raise ValueError("header_count must be a non-negative integer")
    if compression not in ("gzip", "none"):
        raise ValueError("compression must be gzip or none")
    return {
        "otlp_export": {"value": settings.export if settings.export_source == "global" else None,
                        "effective": settings.export, "source": settings.export_source},
        "otlp_endpoint": {"value": settings.endpoint, "traces_url": settings.traces_url,
                          "source": settings.endpoint_source},
        "otlp_file": {"path": settings.file_path, "source": settings.file_source},
        "sinks": {"file": settings.file_enabled, "http": settings.http_enabled},
        "auth_header_env": list(AUTH_HEADER_ENV_VARS), "auth_headers_configured": header_count,
        "compression": compression, "warnings": list(settings.warnings), "otlp_spec_version": OTLP_SPEC_VERSION,
    }


# --- semantic conventions -------------------------------------------------------------------------------------------


def _model_vendor(model: Any) -> Optional[str]:
    for token in _MODEL_SPLIT_RE.split(model.lower()) if isinstance(model, str) else ():
        vendor = VENDOR_ALIASES.get(token) or VENDOR_ALIASES.get(_STEM_SPLIT_RE.split(token, maxsplit=1)[0])
        if vendor:
            return vendor
    return None


def gen_ai_provider_name(provider: Any, model: Any) -> Optional[str]:
    """OTel GenAI ``gen_ai.provider.name`` (never ``gen_ai.system``): the Hermes provider id mapped to its well-known
    value or kept as its lowercase ``[a-z0-9._-]`` form; without one (or ``auto``), the model family's; else ``None``."""
    key = _PROVIDER_JUNK_RE.sub("", provider.strip().lower()) if isinstance(provider, str) else ""
    family = key if key not in ("", "auto") else _model_vendor(model)
    return None if family is None else _PROVIDER_NAMES.get(family, family)


def _text(value: Any) -> Optional[str]:
    """Stripped printable UTF-8 text of at most `MAX_TEXT_LEN` chars passing the Information Barrier check."""
    if not is_utf8_text(value):
        return None
    text = value.strip()
    if not text or len(text) > MAX_TEXT_LEN or not text.isprintable() or contains_holdout_reference(text):
        return None
    return text


def _token(value: Any) -> str:
    """Lowercased, runs outside ``[a-z0-9_.-]`` -> ``_``, edge ``_`` stripped, cut to 64 chars ('' when unsafe)."""
    token = _TOKEN_JUNK_RE.sub("_", value.lower()).strip("_")[:64] if isinstance(value, str) else ""
    return "" if contains_holdout_reference(token) else token


def _attrs(*pairs: tuple[str, Optional[AttrValue]]) -> Attrs:
    return tuple((key, value) for key, value in pairs if value is not None)


def _change_id(value: Any) -> Optional[str]:
    if type(value) is int and 0 < value < 10**19:
        return str(value)
    return value if isinstance(value, str) and _CHANGE_ID_RE.fullmatch(value) else None


def _head_sha(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and _FULL_SHA_LOWER_RE.fullmatch(value) else None


def _verdict_result(verdict: Any) -> tuple[str, Optional[str]]:
    token = verdict.strip().lower() if isinstance(verdict, str) else ""
    if token in REJECT_VERDICTS:
        return "failure", "reject"
    if token in INCONCLUSIVE_VERDICTS:
        return "error", "inconclusive"
    return "success", None


def _card_result(card: CardFacts) -> tuple[Optional[str], Optional[str]]:
    """``(cicd.pipeline.task.run.result, error.type)`` of a Card; ``(None, None)`` while it is not terminal."""
    if card.status == "done":
        return _verdict_result(card.verdict)
    if card.status == "archived":
        return ("timeout", "timed_out") if card.last_run_outcome == "timed_out" else ("cancellation", None)
    return None, None


def _exit_result(outcome: Any) -> tuple[str, str]:
    token = _token(outcome) or "crashed"
    return ("timeout", token) if token == "timed_out" else ("error", token)


def _task_name(phase: Optional[str], unit: Optional[str]) -> str:
    base = phase or "card"
    return f"{base}/{unit}" if unit else base


def _card_attrs(card: CardFacts, run_id: str, result: Optional[str], error_type: Optional[str]) -> Attrs:
    phase, unit = _text(card.phase), _text(card.unit)
    return _attrs(
        ("cicd.pipeline.task.name", _task_name(phase, unit)), ("cicd.pipeline.task.run.id", run_id),
        ("cicd.pipeline.task.run.result", result), ("cicd.pipeline.task.type", _TASK_TYPES.get(phase or "")),
        ("gen_ai.provider.name", _text(gen_ai_provider_name(card.provider, card.model))),
        ("gen_ai.request.model", _text(card.model)), ("vcs.change.id", _change_id(card.change_id)),
        ("vcs.ref.head.revision", _head_sha(card.head_sha)), ("error.type", error_type),
        ("factonio.workstream", _text(card.workstream)), ("factonio.phase", phase),
        ("factonio.card_id", _text(card.card_id)), ("factonio.unit", unit),
        ("factonio.rigor", card.rigor if card.rigor in RIGOR_LEVELS else None),
    )


def _decision_event(decision: DecisionFacts, time_ns: int) -> SpanEvent:
    return SpanEvent(f"factonio.decision.{_token(decision.decision) or 'custom'}", time_ns, _attrs(
        ("factonio.decision.id", _text(decision.decision_id)), ("factonio.decision.phase", _text(decision.phase)),
        ("factonio.decision.result", _token(decision.result) or None)))


def _is_mv(decision: DecisionFacts) -> bool:
    return decision.decision in MECHANICAL_VERIFY_DECISIONS


def _decision_ns(decision: DecisionFacts) -> int:
    nanos = unix_nanos(decision.ts)
    if nanos is None:
        raise ValueError("decision ts must be ISO-8601 UTC text")
    return nanos


def _valid_decisions(decisions: Sequence[DecisionFacts], workstream: str) -> list[DecisionFacts]:
    """The Workstream's decisions with a usable id and timestamp, first row per id, ordered by ``(ts, id)``."""
    unique: dict[str, DecisionFacts] = {}
    for decision in decisions:
        if decision.workstream == workstream and _text(decision.decision_id) and unix_nanos(decision.ts) is not None:
            unique.setdefault(decision.decision_id, decision)
    return sorted(unique.values(), key=lambda d: (_decision_ns(d), d.decision_id))


# --- spans ----------------------------------------------------------------------------------------------------------


def _hook_span(decision: DecisionFacts, index: int, hook: tuple[Any, Any, Any], parent: str, bounds: tuple[int, int],
               prefix: tuple[str, ...]) -> Span:
    name, ok, duration_s = hook
    label = name if is_public_hook_name(name) and _text(name) else "hook"
    result, error_type = ("success", None) if ok is True else ("failure", "hook_failed")
    workstream = decision.workstream
    attrs = _attrs(
        ("cicd.pipeline.task.name", label), ("cicd.pipeline.task.run.id", f"{decision.decision_id}/{index}"),
        ("cicd.pipeline.task.run.result", result), ("cicd.pipeline.task.type", "test"), ("error.type", error_type),
        ("factonio.workstream", _text(workstream)), ("factonio.phase", "verify"))
    return Span(trace_id_for(workstream), span_id_for(workstream, *prefix, "hook", decision.decision_id, index, str(name)),
                parent, label, SPAN_KIND_INTERNAL, bounds[0], min(bounds[0] + _duration_ns(duration_s), bounds[1]),
                attrs, error=error_type is not None)


def _mv_spans(decision: DecisionFacts, *, prefix: tuple[str, ...], parent: Optional[str],
              events: tuple[SpanEvent, ...] = (), links: tuple[tuple[str, str], ...] = ()) -> list[Span]:
    """One Mechanical Verification span (ending at the decision ``ts``, lasting ``duration_s``) plus one child span
    per ``hook_results`` entry (starting with it, clipped to its end)."""
    workstream, end = decision.workstream, _decision_ns(decision)
    start = max(0, end - _duration_ns(decision.duration_s))
    mv_id = span_id_for(workstream, *prefix, "mv", decision.decision_id)
    result, error_type = _MV_RESULTS.get(decision.result, ("error", "mv_error"))
    attrs = _attrs(
        ("cicd.pipeline.task.name", "mechanical_verify"), ("cicd.pipeline.task.run.id", decision.decision_id),
        ("cicd.pipeline.task.run.result", result), ("cicd.pipeline.task.type", "test"),
        ("vcs.change.id", _change_id(decision.change_id)), ("vcs.ref.head.revision", _head_sha(decision.head_sha)),
        ("error.type", error_type), ("factonio.workstream", _text(workstream)), ("factonio.phase", "verify"),
        ("factonio.card_id", _text(decision.card_id)))
    mv = Span(trace_id_for(workstream), mv_id, parent, "mechanical_verify", SPAN_KIND_INTERNAL, start, end, attrs,
              events, links, error_type is not None)
    return [mv, *(_hook_span(decision, i, hook, mv_id, (start, end), prefix)
                  for i, hook in enumerate(decision.hook_results))]


def _card_bounds(card: CardFacts, extra_ns: list[int], floor: int) -> tuple[int, int]:
    """A Card span covers its creation / start up to its latest observed timestamp (``floor`` when it has none)."""
    starts = [n for n in map(unix_nanos, (card.created_at, card.started_at)) if n is not None]
    ends = [n for n in map(unix_nanos, (card.completed_at, card.last_run_ended_at)) if n is not None]
    ends += extra_ns + starts
    start = min(starts) if starts else min(ends, default=floor)
    return start, max(ends, default=start)


def _card_tree(card: CardFacts, decisions: list[DecisionFacts], root_id: str, floor: int) -> list[Span]:
    workstream = card.workstream
    card_id = span_id_for(workstream, "card", card.card_id)
    mvs = [span for d in decisions if _is_mv(d) for span in _mv_spans(d, prefix=(), parent=card_id)]
    events = tuple(_decision_event(d, _decision_ns(d)) for d in decisions)
    start, end = _card_bounds(card, [e.time_ns for e in events] + [s.end_ns for s in mvs], floor)
    result, error_type = _card_result(card)
    span = Span(trace_id_for(workstream), card_id, root_id, _task_name(_text(card.phase), _text(card.unit)),
                SPAN_KIND_INTERNAL, start, end, _card_attrs(card, card.card_id, result, error_type), events,
                error=error_type is not None)
    return [span, *mvs]


def _root_result(cards: list[CardFacts], decisions: list[DecisionFacts]) -> Optional[str]:
    names = {d.decision for d in decisions}
    if "workstream_completed" in names:
        return "success"
    if "archive_workstream" in names or (cards and all(c.status == "archived" for c in cards)):
        return "cancellation"
    results = [_card_result(c)[0] for c in cards]
    if None in results:
        return None
    return "failure" if any(r in _ERROR_RESULTS for r in results) else "success"


def _repo_url(value: Any) -> Optional[str]:
    try:
        url = validate_otlp_endpoint(value)
    except ValueError:
        return None
    url = _GIT_SUFFIX_RE.sub("", url)
    return None if contains_holdout_reference(url) else url


def _root_attrs(facts: WorkstreamFacts, pipeline: str, mode: Optional[str], result: Optional[str]) -> Attrs:
    repo = OWNER_REPO_RE.fullmatch(facts.repo) if isinstance(facts.repo, str) else None
    return _attrs(
        ("cicd.pipeline.name", pipeline), ("cicd.pipeline.run.id", _text(facts.workstream)),
        ("cicd.pipeline.result", result), ("vcs.repository.name", _text(repo.group(2)) if repo else None),
        ("vcs.repository.url.full", _repo_url(facts.repo_url)), ("factonio.workstream", _text(facts.workstream)),
        ("factonio.mode", mode), ("factonio.repo", _text(repo.group(0)) if repo else None))


def _unique_cards(cards: Sequence[CardFacts], workstream: str) -> list[CardFacts]:
    unique: dict[str, CardFacts] = {}
    for card in cards:
        if card.workstream == workstream and _text(card.card_id):
            unique.setdefault(card.card_id, card)
    return [unique[key] for key in sorted(unique)]


def project_workstream(facts: WorkstreamFacts) -> list[Span]:
    """The export tree of one Workstream: a root SERVER span, every Card a child of it, each MV decision a child of
    its Card's span (else the root) with hook children, decisions as events on their Card's span (else the root)."""
    workstream = facts.workstream
    trace, root_id = trace_id_for(workstream), span_id_for(workstream, "workstream")
    decisions, cards = _valid_decisions(facts.decisions, workstream), _unique_cards(facts.cards, workstream)
    card_ids = {card.card_id for card in cards}
    observed = [n for c in cards for n in map(unix_nanos, (c.created_at, c.started_at)) if n is not None]
    floor = min(observed + [_decision_ns(d) for d in decisions], default=0)
    children = [span for card in cards
                for span in _card_tree(card, [d for d in decisions if d.card_id == card.card_id], root_id, floor)]
    loose = [d for d in decisions if d.card_id not in card_ids]
    children += [span for d in loose if _is_mv(d) for span in _mv_spans(d, prefix=(), parent=root_id)]
    events = tuple(_decision_event(d, _decision_ns(d)) for d in loose)
    times = [s.start_ns for s in children] + [s.end_ns for s in children] + [e.time_ns for e in events]
    mode = facts.mode if facts.mode in WORKSTREAM_MODES else None
    pipeline = f"factonio {mode}" if mode else "factonio"
    root = Span(trace, root_id, None, f"RUN {pipeline}", SPAN_KIND_SERVER, min(times, default=0), max(times, default=0),
                _root_attrs(facts, pipeline, mode, _root_result(cards, decisions)), events)
    return [root, *children]


def _live_links(workstream: str, card_id: Any) -> tuple[tuple[str, str], ...]:
    trace = trace_id_for(workstream)
    root = ((trace, span_id_for(workstream, "workstream")),)
    return root + ((trace, span_id_for(workstream, "card", card_id)),) if _text(card_id) else root


def live_decision_spans(facts: DecisionFacts) -> list[Span]:
    """One self-contained live payload for a written decision: an MV span with its hook children, else one decision
    span; both carry the decision event and link to the export root (and Card) spans. ``[]`` when not exportable."""
    if _text(facts.workstream) is None or not _valid_decisions((facts,), facts.workstream):
        return []
    workstream, time_ns = facts.workstream, _decision_ns(facts)
    event, links = _decision_event(facts, time_ns), _live_links(facts.workstream, facts.card_id)
    if _is_mv(facts):
        return _mv_spans(facts, prefix=("live",), parent=None, events=(event,), links=links)
    attrs = _attrs(
        ("factonio.workstream", _text(workstream)), ("factonio.phase", _text(facts.phase)),
        ("factonio.card_id", _text(facts.card_id)), ("vcs.change.id", _change_id(facts.change_id)),
        ("vcs.ref.head.revision", _head_sha(facts.head_sha)))
    return [Span(trace_id_for(workstream), span_id_for(workstream, "live", "decision", facts.decision_id), None,
                 event.name, SPAN_KIND_INTERNAL, time_ns, time_ns, attrs, (event,), links)]


def _run_id(value: Any) -> Optional[str]:
    if type(value) is int and value >= 0:
        return str(value)
    return _text(value)


def _run_bounds(card: CardFacts, run: Mapping[str, Any]) -> Optional[tuple[int, int]]:
    starts = [n for n in map(unix_nanos, (run.get("started_at"), card.started_at, card.created_at)) if n is not None]
    ends = [n for n in map(unix_nanos, (run.get("ended_at"), card.completed_at)) if n is not None]
    if not starts:
        return None
    return starts[0], max(ends + starts[:1])


def live_card_run_spans(card: CardFacts, run: Mapping[str, Any], event: str) -> list[Span]:
    """One self-contained live card-run span for a `LIVE_CARD_EVENTS` event (``completed`` -> the Card result,
    ``exited`` -> ``error`` / ``timeout`` from the run outcome, ``blocked`` -> none). ``[]`` when not exportable."""
    run = run if isinstance(run, Mapping) else {}
    run_id, bounds = _run_id(run.get("id")), _run_bounds(card, run)
    if event not in LIVE_CARD_EVENTS or _text(card.workstream) is None or not _text(card.card_id) or run_id is None \
            or bounds is None:
        return []
    result, error_type = (_card_result(card) if event == "completed"
                          else _exit_result(run.get("outcome")) if event == "exited" else (None, None))
    workstream = card.workstream
    return [Span(trace_id_for(workstream), span_id_for(workstream, "live", "card", card.card_id, run_id, event), None,
                 _task_name(_text(card.phase), _text(card.unit)), SPAN_KIND_INTERNAL, bounds[0], bounds[1],
                 _card_attrs(card, f"{card.card_id}/{run_id}", result, error_type), (),
                 _live_links(workstream, card.card_id), error_type is not None)]


# --- encoding -------------------------------------------------------------------------------------------------------


def _any_value(value: AttrValue) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": value}


def _key_values(attrs: Attrs) -> list[dict[str, Any]]:
    return [{"key": key, "value": _any_value(value)} for key, value in attrs]


def _encode_span(span: Span) -> dict[str, Any]:
    out: dict[str, Any] = {
        "traceId": span.trace_id, "spanId": span.span_id, "name": span.name, "kind": span.kind,
        "startTimeUnixNano": str(span.start_ns), "endTimeUnixNano": str(span.end_ns),
        "attributes": _key_values(span.attributes),
        "events": [{"name": e.name, "timeUnixNano": str(e.time_ns), "attributes": _key_values(e.attributes)}
                   for e in span.events],
        "links": [{"traceId": trace, "spanId": span_id} for trace, span_id in span.links],
    }
    if span.parent_span_id:
        out["parentSpanId"] = span.parent_span_id
    if span.error:
        out["status"] = {"code": STATUS_CODE_ERROR}
    return out


def encode_export_request(spans: Sequence[Span], *, service_version: Optional[str]) -> dict[str, Any]:
    """One OTLP/JSON ``ExportTraceServiceRequest`` (``service.version`` / scope version omitted when unusable)."""
    version = _text(service_version)
    resource = _attrs(("service.name", SERVICE_NAME), ("service.version", version))
    scope = {"name": SERVICE_NAME, **({"version": version} if version else {})}
    return {"resourceSpans": [{"resource": {"attributes": _key_values(resource)},
                               "scopeSpans": [{"scope": scope, "spans": [_encode_span(s) for s in spans]}]}]}


def encode_line(request: Mapping[str, Any]) -> str:
    """The compact, key-sorted JSON text of ``request`` (no trailing newline)."""
    return json.dumps(request, separators=(",", ":"), sort_keys=True, allow_nan=False)
