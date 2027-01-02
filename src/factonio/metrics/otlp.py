"""Pure OTLP 1.12.0 http/json projection of committed ledger events. Metadata only.

An end owns its interval and delivery identity; a check receipt owns all its hook children.
No Card, board, clock or Trail reads. File and HTTP shells live in runtime/otlp_sinks.py.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator, Mapping, Optional, Protocol, Sequence, Union

from ..foundation.hook_accounting import hook_label
from ..foundation.validators import FULL_SHA_LOWER_PATTERN, OWNER_REPO_RE, UNIT_SLUG_RE
from ..foundation.vocabulary import (
    HOLDOUT_REDACTED,
    INCONCLUSIVE_VERDICTS,
    OTLP_EXPORT_MODES,
    PASS_VERDICTS,
    REJECT_VERDICTS,
    RIGOR_LEVELS,
    VENDOR_ALIASES,
    WITHHELD_BARRIER,
    WITHHELD_SENSITIVE,
    WORKSTREAM_MODES,
    contains_holdout_reference,
    duration_or_none,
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
    {"content-type", "content-encoding", "content-length", "host", "transfer-encoding", "idempotency-key"})
MAX_UNIX_NANO = 2**64 - 1
MAX_ENDPOINT_LEN = 2048
MAX_TEXT_LEN = 256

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
    "build": "build", "verify-code": "test", "verify-behavior": "test", "verify-formal": "test",
    "verify-specialist": "test", "verify": "test", "merge": "deploy",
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
    return ("success", None) if token in PASS_VERDICTS else ("error", "unknown")


def _repo_url(value: Any) -> Optional[str]:
    try:
        url = validate_otlp_endpoint(value)
    except ValueError:
        return None
    url = _GIT_SUFFIX_RE.sub("", url)
    return None if contains_holdout_reference(url) else url


class Record(Protocol):
    """The immutable fields of a ledger event that a trace can use."""

    @property
    def id(self) -> str: ...
    @property
    def stream(self) -> str: ...
    @property
    def type(self) -> str: ...
    @property
    def at(self) -> str: ...
    @property
    def actor(self) -> str: ...
    @property
    def cause(self) -> str | None: ...
    @property
    def data(self) -> Mapping[str, Any]: ...


_START = {"attempt.reported": "attempt.started", "check.reported": "round.opened",
          "decision.made": "decision.asked", "decision.withdrawn": "decision.asked", "action.settled": "action.requested"}


def _stamp(event: Record) -> int:
    stamp = unix_nanos(event.at)
    if stamp is None or not re.fullmatch(r"e_[0-9a-f]{12}", event.id):
        raise ValueError("Cannot export an event without a valid id and time")
    return stamp


def _event_attrs(event: Record, result: Any = None) -> Attrs:
    return _attrs(("factonio.event.id", event.id), ("factonio.actor", event.actor), ("factonio.result", result))


def _root(event: Record, at: int) -> Span:
    data = event.data
    mode = data.get("mode") if data.get("mode") in WORKSTREAM_MODES else None
    pipeline = f"factonio {mode}" if mode else "factonio"
    repo = OWNER_REPO_RE.fullmatch(data.get("repository") or "")
    attrs = _attrs(("cicd.pipeline.name", pipeline), ("cicd.pipeline.run.id", _text(event.stream)),
                   ("vcs.repository.name", _text(repo.group(2)) if repo else None),
                   ("vcs.repository.url.full", _repo_url(data.get("repo_url"))), ("factonio.workstream", _text(event.stream)),
                   ("factonio.mode", mode), ("factonio.repo", _text(repo.group(0)) if repo else None))
    return Span(trace_id_for(event.stream), span_id_for(event.stream, event.id), None, f"RUN {pipeline}",
                SPAN_KIND_SERVER, at, at, _event_attrs(event) + attrs)


def _task(name: str, run_id: str, phase: str, result: str, error: str | None, stream: str) -> Attrs:
    return _attrs(("cicd.pipeline.task.name", name), ("cicd.pipeline.task.run.id", run_id),
                  ("cicd.pipeline.task.run.result", result), ("cicd.pipeline.task.type", _TASK_TYPES.get(phase)),
                  ("error.type", error), ("factonio.workstream", _text(stream)), ("factonio.phase", phase))


def _card_id(card: Any) -> str | None:
    return _text(card) if isinstance(card, str) and re.fullmatch(r"t_[\w-]+", card) else None


def _target(unit: str | None, card: Any, change: Any, head: Any) -> Attrs:
    return _attrs(("factonio.unit", unit), ("factonio.card_id", _card_id(card)),
                  ("vcs.change.id", _change_id(change)), ("vcs.ref.head.revision", _head_sha(head)))


def _unit(value: Any) -> str | None:
    return _text(value) if isinstance(value, str) and UNIT_SLUG_RE.fullmatch(value) else None


def _model(data: Mapping[str, Any], opening: Mapping[str, Any]) -> Attrs:
    lane = data.get("lane")
    entry = data.get("entry")
    member = opening["panel_lanes"][entry] if type(entry) is int and opening.get("panel_lanes") else opening
    spec = member.get(f"{lane}_model") or {}
    model = _text(data.get("model") or spec.get("model") or opening.get("model"))
    if model and not re.fullmatch(r"[\w-][\w.:+-]*(?:/[\w-][\w.:+-]*)?", model):
        model = None
    provider = _text(data.get("provider") or spec.get("provider") or opening.get("provider") or data.get("vendor"))
    if provider and _PROVIDER_JUNK_RE.search(provider.lower()):
        provider = None
    return _attrs(("gen_ai.provider.name", _text(gen_ai_provider_name(provider, model))), ("gen_ai.request.model", model),
                  ("factonio.rigor", opening.get("rigor") if opening.get("rigor") in RIGOR_LEVELS else None))


def _work(event: Record, opening: Record, card: Any) -> Span:
    data, facts = event.data, opening.data
    unit = _unit(facts.get("unit"))
    if event.type == "attempt.reported":
        phase = "build"
        card = card or facts.get("card_id") or data.get("card_id")
        change, head = data.get("change_id"), data.get("head")
        verdict = "pass"
    else:
        lane = data["lane"].partition(":")[0]
        if lane not in ("code", "behavior", "formal", "specialist"):
            raise ValueError("Unknown review lane")
        phase = f"verify-{lane}"
        card = data.get("card_id")
        change, head = facts.get("pr_number"), facts.get("head")
        verdict = data["verdict"]
    result, error = _verdict_result(verdict)
    name = f"{phase}/{unit}" if unit else phase
    attrs = _event_attrs(event, verdict if verdict in ("pass", "reject", "inconclusive") else None)
    attrs += _target(unit, card, change, head) + _model(data, facts)
    attrs += _task(name, _card_id(card) or event.id, phase, result, error, event.stream)
    return Span(trace_id_for(event.stream), span_id_for(event.stream, event.id), None, name, SPAN_KIND_INTERNAL,
                _stamp(opening), _stamp(event), attrs, error=error is not None)


def _mv_spans(event: Record, end: int) -> list[Span]:
    data = event.data
    receipt = data["receipt"]
    start = max(0, end - _duration_ns(receipt.get("duration_s")))
    status = data["result"]
    result, error = _MV_RESULTS.get(status, ("error", "mv_error"))
    attrs = _event_attrs(event, status if status in (*_MV_RESULTS, "pending") else None)
    attrs += _target(_unit(data.get("unit")), data.get("card"), receipt.get("pr_number"), data.get("head"))
    attrs += _task("mechanical_verify", event.id, "verify", result, error, event.stream)
    parent = Span(trace_id_for(event.stream), span_id_for(event.stream, event.id), None, "mechanical_verify",
                  SPAN_KIND_INTERNAL, start, end, attrs, error=error is not None)
    spans = [parent]
    for i, hook in enumerate(receipt.get("hook_results") or ()):
        label = _text(hook_label(hook.get("name")))
        from ..foundation.private_text import HIDDEN, for_record
        if not label or for_record(label) != label or label in (HOLDOUT_REDACTED, WITHHELD_BARRIER, WITHHELD_SENSITIVE, HIDDEN):
            label = "hook"
        result, error = ("success", None) if hook.get("ok") is True else ("failure", "hook_failed")
        attrs = _task(label, f"{event.id}/{i}", "verify", result, error, event.stream)
        spans.append(Span(parent.trace_id, span_id_for(event.stream, "hook", event.id, i), parent.span_id, label,
                          SPAN_KIND_INTERNAL, start, min(end, start + _duration_ns(hook.get("duration_s"))), attrs,
                          error=error is not None))
    return spans


def _action(event: Record, opening: Record) -> Span:
    data, request = event.data, opening.data
    absorbed = event.type == "observation.recorded"
    outcome = "done" if absorbed else data["outcome"]
    result, error = {"done": ("success", None), "refused": ("failure", "refused"), "unknown": ("error", "unknown")}[outcome]
    name, phase = "factonio.action.settled", "gate"
    attrs: Attrs = ()
    if absorbed or request["kind"] == "land":
        name, phase = "factonio.decision.land_change", "merge"
        receipt = data.get("evidence" if absorbed else "result") or {}
        if absorbed or outcome == "done" and receipt.get("merged") is True:
            outcome = "merged"
        elif outcome == "done":
            outcome, result, error = "unknown", "error", "unknown"
        attrs = _target(_unit(request.get("unit")), request.get("card_id"), receipt.get("change_id", request.get("change_id")),
                        receipt.get("head_sha") or request.get("head") or request.get("expected"))
    attrs += _event_attrs(event, outcome) + _task(name, event.id, phase, result, error, event.stream)
    return Span(trace_id_for(event.stream), span_id_for(event.stream, event.id), None, name, SPAN_KIND_INTERNAL,
                _stamp(opening), _stamp(event), attrs, error=error is not None)


def _project(event: Record, opening: Record | None, card: Any) -> list[Span]:
    end = _stamp(event)
    if event.type == "request.accepted":
        return [_root(event, end)]
    if event.type == "observation.recorded":
        if event.data.get("kind") == "checks":
            return _mv_spans(event, end)
        if event.data.get("kind") == "absorbed":
            return [_action(event, event)]
    if opening and event.type in ("attempt.reported", "check.reported"):
        return [_work(event, opening, card)]
    if opening and event.type == "action.settled":
        return [_action(event, opening)]
    attrs = _event_attrs(event)
    # Notes can belong to a private stream without a public Workstream request.
    if event.type != "note.recorded":
        attrs += _attrs(("factonio.workstream", _text(event.stream)))
    return [Span(trace_id_for(event.stream), span_id_for(event.stream, event.id), None, f"factonio.{event.type}",
                 SPAN_KIND_INTERNAL, _stamp(opening) if opening else end, end, attrs)]


def event_groups(events: Sequence[Record], seen: set[str], *, after_ns: int | None = None) -> Iterator[tuple[str, list[Span]]]:
    """One stream in ledger order. Keep the start even after one lane has already been sent."""
    starts: dict[str, Record] = {}
    cards: dict[str, str] = {}
    for event in events:
        if event.type in _START.values():
            starts[event.id] = event
            continue
        opening = starts.get(event.cause or "") if event.type in _START else None
        if event.type in _START and not (event.type == "decision.made" and not event.cause):
            if not opening or opening.type != _START[event.type] or opening.stream != event.stream:
                raise ValueError("Missing or mismatched start of trace interval")
        if opening and opening.type == "action.requested" and opening.data.get("kind") == "build_card" and opening.cause:
            if event.data.get("outcome") == "done":
                cards[opening.cause] = event.data["result"]["build_card_id"]
        if event.id not in seen and (after_ns is None or _stamp(event) > after_ns):
            yield event.id, _project(event, opening, cards.get(event.cause or ""))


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
