"""OTLP export of committed events. Live dispatch and explicit sends share destination receipts.

The ledger is the queue. File receipts point just past the last synced line. HTTP receipts follow
collector acceptance. On a lost response the collector must deduplicate Idempotency-Key.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import http.client
import json
import logging
import os
import re
import stat
import sys
import tempfile
import threading
import time
import urllib.parse
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Generator, Iterator, Mapping, Optional, Sequence

from ..config.config import get_root_hermes_home_path, read_plugin_settings_strict, resolve_repo_slug, save_settings, settings_lock
from ..foundation.vocabulary import PLUGIN_ID

if TYPE_CHECKING:
    from ..ledger import Event
    from ..metrics.otlp import OtlpSettings

logger = logging.getLogger("factonio.otlp")
WARN_INTERVAL_S = 60.0
_UNREADABLE = "config.yaml is unreadable; trace export is off"
_VERSION_RE = re.compile(r"^version:\s*[\"']?([0-9A-Za-z.+-]+)[\"']?\s*$", re.MULTILINE)
_LOCK = threading.Lock()
_MEMO: list[tuple[tuple[Any, ...], OtlpSettings]] = []
_WARNED: dict[str, float] = {}
_SENDER: threading.Thread | None = None
_VERSION: dict[str, Optional[str]] = {}


def _warn(key: str, message: str) -> None:
    now = time.monotonic()
    with _LOCK:
        last = _WARNED.get(key)
        if last is not None and now - last < WARN_INTERVAL_S:
            return
        _WARNED[key] = now
    logger.warning("factonio otlp: %s", message)


def config_path() -> Path:
    return get_root_hermes_home_path() / "config.yaml"


def default_file_path() -> str:
    from ..metrics.otlp import DEFAULT_TRACES_RELPATH
    return str(get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / Path(*DEFAULT_TRACES_RELPATH))


def _stat_token(path: Path) -> Optional[tuple[Any, ...]]:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return ("missing",)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _expand_otlp_file_path(settings: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = settings.get("otlp_file_path")
    if isinstance(raw, str) and raw.startswith("~"):
        try:
            return {**settings, "otlp_file_path": os.path.expanduser(raw)}
        except (RuntimeError, ValueError):
            pass
    return settings


def _off() -> OtlpSettings:
    from ..metrics.otlp import OtlpSettings
    return OtlpSettings("off", "invalid", None, None, "default", None, "default", False, False, (_UNREADABLE,))


def current_settings() -> OtlpSettings:
    from ..metrics.otlp import resolve_otlp_settings
    try:
        path, default = config_path(), default_file_path()
        stat_token = _stat_token(path)
        token = (str(path), default, stat_token)
        with _LOCK:
            if stat_token is not None and _MEMO and _MEMO[0][0] == token:
                return _MEMO[0][1]
        raw = read_plugin_settings_strict(path)
        settings = _off() if raw is None else resolve_otlp_settings(_expand_otlp_file_path(raw), default_file_path=default)
        with _LOCK:
            _MEMO[:] = [(token, settings)]
        return settings
    except Exception:
        return _off()


def _env_headers() -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    from ..metrics.otlp import AUTH_HEADER_ENV_VARS, parse_otlp_headers
    return parse_otlp_headers(*(os.environ.get(name) for name in AUTH_HEADER_ENV_VARS))


def _env_compression() -> str:
    from ..metrics.otlp import COMPRESSION_ENV_VARS, resolve_otlp_compression
    return resolve_otlp_compression(*(os.environ.get(name) for name in COMPRESSION_ENV_VARS))


def telemetry_status() -> dict[str, Any]:
    from ..metrics.otlp import settings_payload
    headers, _ = _env_headers()
    return settings_payload(current_settings(), header_count=len(headers), compression=_env_compression())


def telemetry_updates(*, export: Optional[str] = None, endpoint: Optional[str] = None, clear_endpoint: bool = False,
                      file_path: Optional[str] = None, clear_file_path: bool = False) -> dict[str, Any]:
    from ..metrics.otlp import resolve_otlp_settings, validate_otlp_endpoint
    updates: dict[str, Any] = {}
    if export is not None:
        updates["otlp_export"] = export
    if endpoint is not None or clear_endpoint:
        updates["otlp_endpoint"] = "" if clear_endpoint else endpoint
    if file_path is not None or clear_file_path:
        updates["otlp_file_path"] = "" if clear_file_path else file_path
    if not updates:
        raise ValueError("no telemetry setting to change")
    raw = read_plugin_settings_strict(config_path())
    if raw is None:
        raise ValueError(f"{_UNREADABLE}; nothing written")
    resolved = resolve_otlp_settings(_expand_otlp_file_path({**raw, **updates}), default_file_path=default_file_path())
    if "otlp_export" in updates and resolved.export_source == "invalid":
        raise ValueError("--export must be one of off, file, http, both")
    if "otlp_endpoint" in updates and resolved.endpoint_source == "invalid":
        validate_otlp_endpoint(updates["otlp_endpoint"])
    if "otlp_file_path" in updates and resolved.file_source == "invalid":
        raise ValueError("--file-path must be an absolute file path (no trailing '/', NUL or control characters)")
    return updates


def save_telemetry(updates: Mapping[str, Any]) -> None:
    # Pin a host-configured start before rewriting the file, even on the first endpoint correction.
    try:
        with settings_lock():
            if updates.get("otlp_export") not in ("off", "file"):
                _http_start(current_settings())
            save_settings(updates)
            _http_start(current_settings())
    except OSError as exc:
        raise ValueError("Could not save trace settings. Check the permissions on config.yaml and the trace receipts.") from exc


def _http_start(settings: OtlpSettings) -> int | None:
    """One boundary per HTTP opt-in, shared across URLs. A host edit is observed on the first turn."""
    path = Path(default_file_path()).with_name("http.start")
    enabled = settings.export in ("http", "both")
    if settings.export_source == "invalid" or not enabled and not path.exists():
        return None
    with _locked(str(path)) as fd:
        raw = os.read(fd, 32)
        if raw and not re.fullmatch(rb"[1-9][0-9]{0,19}\n", raw):
            raise ValueError("Cannot read the start of HTTP trace export. Check the trace receipts.")
        if current_settings() != settings:
            raise OSError("Trace settings changed")
        if not enabled:
            if raw:
                os.ftruncate(fd, 0)
                os.fsync(fd)
            return None
        if raw:
            return int(raw)
        stamp = config_path().stat().st_ctime_ns
        boundary = f"{stamp}\n".encode()
        if os.write(fd, boundary) != len(boundary):
            raise OSError("Incomplete HTTP export start")
        os.fsync(fd)
        return stamp


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _make_private_dirs(directory: str) -> None:
    missing: list[str] = []
    current = os.path.abspath(directory)
    while not os.path.lexists(current) and os.path.dirname(current) != current:
        missing.append(current)
        current = os.path.dirname(current)
    for component in reversed(missing):
        try:
            os.mkdir(component, 0o700)
        except FileExistsError:
            continue
        fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)


@contextmanager
def _locked(path: str, *, wait: bool = True) -> Iterator[int]:
    _make_private_dirs(os.path.dirname(path))
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Not a regular trace file with one link")
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _connection(url: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    from ..metrics.otlp import validate_otlp_endpoint
    parts = urllib.parse.urlsplit(validate_otlp_endpoint(url))
    factory = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return factory(parts.hostname or "", parts.port, timeout=timeout), parts.path or "/"


@dataclass(frozen=True)
class _Reply:
    status: int = 0  # no response
    rejected: int = 0

    def __bool__(self) -> bool:
        return 200 <= self.status < 300

    def refusal(self, key: str) -> str:
        if self.status in _EVENT_ERRORS:
            return f"The collector refused event {key} (HTTP {self.status}). Check the collector's limits."
        if self.rejected:
            return f"The collector refused {self.rejected} spans from event {key}. Check the collector's limits."
        return ""


def _rejected(response: http.client.HTTPResponse) -> int:
    # The receipt is the status line. Even an interrupted optional body cannot undo it.
    try:
        count = json.loads(response.read(65536))["partialSuccess"]["rejectedSpans"]
        if type(count) is int or isinstance(count, str) and count.isdecimal():
            return max(0, int(count))
    except (ValueError, KeyError, TypeError, RecursionError, OSError, http.client.HTTPException):
        pass
    return 0


def _wire(body: bytes) -> bytes:
    """Project the complete request, including resource and event attributes, before compression."""
    from ..metrics.otlp import encode_line
    from ..summaries.outside import outgoing

    request = json.loads(body)
    public = outgoing(request)
    if public == request:
        return body
    if "resourceSpans" not in public:
        raise ValueError("Cannot export traces. Check the scenario directories.")
    return encode_line(public).encode()


def public_export(line: str) -> str:
    return _wire(line.encode()).decode()


def post_request(url: str, body: bytes, *, timeout: float, key: str | None = None) -> _Reply:
    """Never follow redirects or repeat accepted spans after a partial refusal."""
    try:
        from ..summaries.outside import require_public
        require_public(collector=url, receipt=key)
        body = _wire(body)
        conn, target = _connection(url, timeout)
        headers, warnings = _env_headers()
        for warning in warnings:
            _warn(f"header:{warning}", warning)
        wire: dict[str, str | bytes] = {name: value.encode("utf-8") for name, value in headers}
        if key:
            wire["Idempotency-Key"] = key
        if _env_compression() == "gzip":
            body = gzip.compress(body, mtime=0)
            wire["Content-Encoding"] = "gzip"
        with closing(conn):
            conn.request("POST", target, body=body, headers={**wire, "Content-Type": "application/json"})
            response = conn.getresponse()
            status = response.status
            if 200 <= status < 300:
                return _Reply(status, _rejected(response))
        if status in _ENDPOINT_ERRORS:
            logger.warning("The collector refused access (HTTP %d). Check its address and access settings.", status)
        elif status not in _EVENT_ERRORS:
            _warn("http", f"The trace collector returned HTTP {status}. Check the collector before retrying.")
        return _Reply(status)
    except Exception:
        _warn("http", "The trace collector did not reply. Check the connection before retrying.")
        return _Reply()


def service_version() -> Optional[str]:
    if "v" not in _VERSION:
        try:
            text = (Path(__file__).resolve().parents[3] / "plugin.yaml").read_text(encoding="utf-8")
            match = _VERSION_RE.search(text)
            _VERSION["v"] = match.group(1) if match else None
        except (OSError, UnicodeError):
            _VERSION["v"] = None
    return _VERSION["v"]


@dataclass(frozen=True)
class WorkstreamExport:
    workstream: str
    trace_id: str
    spans: int
    events: int
    request: dict[str, Any]
    line: str

    def summary(self) -> dict[str, Any]:
        return {"workstream": self.workstream, "trace_id": self.trace_id, "spans": self.spans, "events": self.events}


def _matches(name: str, history: list[Event], slug: str) -> bool:
    return name == f"repo:{slug}" or any(e.data.get("slug") == slug or
        e.type == "request.accepted" and slug in (e.data.get("repo"), e.data.get("repository")) for e in history)


def export_workstreams(workstream: Optional[str] = None, repo: Optional[str] = None) -> list[WorkstreamExport]:
    """A deterministic snapshot. A damaged stream refuses an explicit export before any output."""
    from ..metrics.kpi import event_histories
    from ..metrics.otlp import encode_export_request, encode_line, event_groups, trace_id_for
    slug = resolve_repo_slug(repo) if repo else None
    exports = []
    for name, history in sorted(event_histories(workstream).items()):
        if slug and not _matches(name, history, slug):
            continue
        groups = list(event_groups(history, set()))
        if not groups:
            continue
        spans = [span for _, group in groups for span in group]
        request = encode_export_request(spans, service_version=service_version())
        exports.append(WorkstreamExport(name, trace_id_for(name), len(spans), len(groups), request, encode_line(request)))
    return exports


def _identity(span: dict[str, Any]) -> str | None:
    for attr in span.get("attributes", ()):
        if attr["key"] == "factonio.event.id":
            key = attr["value"]["stringValue"]
            if not re.fullmatch(r"e_[0-9a-f]{12}", key):
                raise ValueError("Invalid event identity")
            return str(key)
    return None


def _items(lines: Sequence[str], seen: set[str]) -> Iterator[tuple[str, bytes]]:
    """Split snapshots only between events. Keep each receipt and its checks together."""
    from ..metrics.otlp import encode_line
    for line in lines:
        request = json.loads(line)
        scope = request["resourceSpans"][0]["scopeSpans"][0]
        groups: dict[str, list[dict[str, Any]]] = {}
        current: list[dict[str, Any]] = []
        for span in scope["spans"]:
            if identity := _identity(span):
                current = [span]
                groups[identity] = current
            elif current and span.get("parentSpanId") == current[0]["spanId"]:
                current.append(span)
            else:
                raise ValueError("A check has no matching receipt")
        for key, group in groups.items():
            if key not in seen:
                scope["spans"] = group
                yield key, encode_line(request).encode()


def _complete(fd: int, offset: int = 0, *, trace: bool = False) -> Generator[tuple[bytes, int], None, None]:
    """Repair a torn last record while holding the writer lock. Never truncate arbitrary text."""
    with os.fdopen(os.dup(fd), "rb") as reader:
        reader.seek(offset)
        for line in reader:
            if not line.endswith(b"\n"):
                if trace:
                    prefix = b'{"resourceSpans":'
                    if line.rstrip().endswith(b"}"):
                        try:
                            document = json.loads(line)
                        except ValueError:
                            pass  # A torn request can end at an inner object.
                        else:
                            if isinstance(document, dict) and "resourceSpans" in document:
                                _write_all(fd, b"\n")
                                yield line, offset + len(line) + 1
                                return
                    if not (line.startswith(prefix) or prefix.startswith(line)):
                        raise ValueError("Not an OTLP trace file")
                elif not re.fullmatch(rb"[0-9]+(?::[0-9]*)?|(?:e(?:_[0-9a-f]{0,12})?|-)(?: [0-9]*)?", line):
                    raise ValueError("Not a delivery receipt")
                os.ftruncate(fd, offset)
                break
            offset += len(line)
            yield line[:-1], offset


def _file_receipts(ack: int, trace: int) -> set[str]:
    """Index a pre-existing trace once. After a crash only the uncommitted suffix needs inspection."""
    st = os.fstat(trace)
    header = f"{st.st_dev}:{st.st_ino}".encode()
    seen: set[str] = set()
    offset = 0
    rows = _complete(ack)
    identity = next(rows, (None, 0))[0]
    if identity is not None and not re.fullmatch(rb"[0-9]+:[0-9]+", identity):
        rows.close()
        raise ValueError("Not a file receipt")
    if identity == header:
        for line, _ in rows:
            if not re.fullmatch(rb"(?:e_[0-9a-f]{12}|-) [0-9]+", line):
                raise ValueError("Invalid file receipt")
            key, position = line.decode().split()
            seen.add(key)
            offset = int(position)
    else:
        rows.close()
        offset = -1
    if offset < 0 or offset > st.st_size:
        os.ftruncate(ack, 0)
        _write_all(ack, header + b"\n")
        seen.clear()
        offset = 0
    if offset < st.st_size:
        seen.update(_recover_tail(ack, trace, offset))
    return seen


def _recover_tail(ack: int, trace: int, offset: int) -> set[str]:
    previous = offset
    recovered: set[str] = set()
    for line, end in _complete(trace, previous, trace=True):
        offset = end
        if b'"factonio.event.id"' not in line:
            continue
        for span in json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"]:
            if identity := _identity(span):
                recovered.add(identity)
    os.fsync(trace)
    # Commit the cursor last: an interruption while rebuilding must replay the whole suffix.
    for key in sorted(recovered):
        _write_all(ack, f"{key} {previous}\n".encode())
    _write_all(ack, f"- {offset}\n".encode())
    os.fsync(ack)
    return recovered


def _http_receipts(fd: int) -> set[str]:
    seen = set()
    for line, _ in _complete(fd):
        if not re.fullmatch(rb"e_[0-9a-f]{12}", line):
            raise ValueError("Invalid export receipt")
        seen.add(line.decode())
    return seen


_ENDPOINT_ERRORS = {401, 403, 404}
_EVENT_ERRORS = {400, 413, 422}


@dataclass
class _Retry:
    destination: tuple[Any, ...]
    delay: float = 0
    until: float = 0

    def failed(self, status: int) -> None:
        if status in _ENDPOINT_ERRORS:
            self.until = float("inf")
        elif not status:
            self.delay = min(60, 2 * self.delay or 2)
            self.until = time.monotonic() + self.delay


_retry = _Retry(())


def _deliver(path: str, items: Callable[[set[str]], Iterator[tuple[str, bytes]]], *,
             url: str | None = None, timeout: float = 0, retry: _Retry | None = None) -> dict[str, int]:
    sent = failed = 0
    manual = url is not None and retry is None
    with _locked(path if url else path + ".ack", wait=not manual) as ack, (nullcontext() if url else _locked(path)) as trace:
        seen = _http_receipts(ack) if trace is None else _file_receipts(ack, trace)
        pending = items(seen)
        for key, body in pending:
            if key in seen:
                continue
            refusal = ""
            if url:
                reply = post_request(url, body, timeout=timeout, key=key)
                refusal = reply.refusal(key)
                if not reply and not refusal:
                    if retry:
                        retry.failed(reply.status)
                    failed += 1 + (sum(1 for _ in pending) if manual else 0)
                    break
                if retry:
                    retry.delay = retry.until = 0
            receipt = key
            if trace is not None:
                _write_all(trace, _wire(body) + b"\n")
                os.fsync(trace)
                receipt += f" {os.fstat(trace).st_size}"
            _write_all(ack, receipt.encode() + b"\n")
            os.fsync(ack)
            seen.add(key)
            if refusal:
                logger.warning("%s This event will not be sent again.", refusal)
                failed += 1
            else:
                sent += 1
    return {"sent": sent, "failed": failed}


def _http_path(url: str) -> str:
    return str(Path(default_file_path()).with_name(hashlib.sha256(url.encode()).hexdigest() + ".ack"))


def send_lines(url: str, lines: Sequence[str]) -> dict[str, int]:
    from ..metrics.otlp import EXPORT_HTTP_TIMEOUT_S

    def selected(seen: set[str]) -> Iterator[tuple[str, bytes]]:
        batch = list(_items(lines, seen))
        if batch:
            print(f"Sending {len(batch)} trace events, including selected history.", file=sys.stderr, flush=True)
        return iter(batch)

    try:
        return _deliver(_http_path(url), selected, url=url, timeout=EXPORT_HTTP_TIMEOUT_S)
    except BlockingIOError:
        print("A trace export is already running. Retry after it finishes.", file=sys.stderr)
        return {"failed": len(lines), "sent": 0}
    except (OSError, ValueError):
        return {"failed": len(lines), "sent": 0}


_caught_up: dict[bool, tuple[Any, ...]] | None = None


def drain(*, http: bool | None = None) -> None:
    """The dispatcher runs the two destinations independently. Idle ticks need only their tips."""
    global _retry
    settings = current_settings()
    if http is not True and settings.file_enabled and settings.file_path:
        _live_delivery(settings.file_path, None, settings)
    if http is False:
        return
    try:
        version = _stat_token(config_path())
        after = _http_start(settings)
    except (OSError, ValueError):
        _warn("start", "Cannot read the start of HTTP trace export. Check the trace receipts.")
        return
    if after is not None and version and settings.http_enabled and settings.traces_url:
        url = settings.traces_url
        path = _http_path(url)
        # Never retain authentication values. An environment change can repair a refusal.
        destination = path, settings, hash(_env_headers()), _env_compression(), after
        if _retry.destination != destination:
            _retry = _Retry(destination)
        if time.monotonic() >= _retry.until:
            _live_delivery(path, url, settings, _retry, after, version)


def _live_delivery(path: str, url: str | None, settings: OtlpSettings, retry: _Retry | None = None,
                   after: int | None = None, version: tuple[Any, ...] | None = None) -> None:
    global _caught_up
    from .. import ledger
    from ..metrics.otlp import LIVE_HTTP_TIMEOUT_S

    def anchor(tip: str | None) -> tuple[Any, ...]:
        return settings, after, tip, path, _stat_token(Path(path)), None if url else _stat_token(Path(path + ".ack"))

    if _caught_up and _caught_up.get(bool(url)) == anchor(ledger.latest_id()):
        return
    damaged: set[str] = set()
    streams = ledger.histories(tuple(ledger.TYPES), damaged=damaged)
    tip = max((events[-1] for events in streams.values() if events), key=lambda e: e.seq, default=None)
    try:
        def items(seen: set[str]) -> Iterator[tuple[str, bytes]]:
            for name, events in streams.items():
                try:
                    yield from _live_items(events, seen, settings, after, version)
                except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                    damaged.add(name)

        if tip:
            result = _deliver(path, items, url=url, timeout=LIVE_HTTP_TIMEOUT_S, retry=retry)
            if not result["failed"] and not damaged:
                _caught_up = {**(_caught_up or {}), bool(url): anchor(tip.id)}
    except (ValueError, KeyError, TypeError, IndexError, OSError):
        _warn("destination", "Trace delivery stopped. Check the export settings and file permissions.")
    _warn_damaged(damaged)


def _warn_damaged(damaged: set[str]) -> None:
    if damaged:
        _warn("damaged", "Cannot export events from a damaged ledger. Check your ledger backups before restoring one.")


def _live_items(events: list[Event], seen: set[str], settings: OtlpSettings, after: int | None,
                version: tuple[Any, ...] | None) -> Iterator[tuple[str, bytes]]:
    from ..metrics.otlp import encode_export_request, encode_line, event_groups
    for key, spans in event_groups(events, seen, after_ns=after):
        if current_settings() != settings or version and _stat_token(config_path()) != version:
            raise OSError("Trace settings changed")
        request = encode_export_request(spans, service_version=service_version())
        yield key, encode_line(request).encode()


def _background(http: bool) -> None:
    try:
        drain(http=http)
    except Exception as exc:
        _warn("export", f"Export interrupted ({type(exc).__name__}); unsent events remain pending")


_file_pending = False
_file_running = False


def _write_files() -> None:
    global _file_pending, _file_running
    while True:
        _background(False)
        with _LOCK:
            if not _file_pending:
                _file_running = False
                return
            _file_pending = False


def schedule_export(**kwargs: Any) -> None:
    global _SENDER, _file_pending, _file_running
    settings = current_settings()
    # Observe a host edit even if the address isn't usable yet, or export just stopped.
    observe = settings.export in ("http", "both")
    if not observe:
        with suppress(OSError):
            observe = Path(default_file_path()).with_name("http.start").stat().st_size > 0
    with _LOCK:
        if settings.file_enabled:
            # A tick during a write may already have new events, even before the writer exits.
            _file_pending = _file_running
            if not _file_running:
                threading.Thread(target=_write_files, name="factonio-otlp-file", daemon=True).start()
                _file_running = True
        if observe and (_SENDER is None or not _SENDER.is_alive()):
            _SENDER = threading.Thread(target=_background, args=(True,), name="factonio-otlp-sender", daemon=True)
            _SENDER.start()


def export_traces_url() -> str:
    url = current_settings().traces_url
    if not url:
        raise ValueError("no valid otlp_endpoint is configured (set one with `hermes factonio telemetry --endpoint`)")
    return url


def _out_path(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip() or raw.endswith("/") or re.search(r"[\x00-\x1f\x7f]", raw):
        raise ValueError("--out must be a file path (no trailing '/', NUL or control characters)")
    path = os.path.expanduser(raw) if raw.startswith("~") else raw
    if path.startswith("~"):
        raise ValueError("--out names an unknown user's home directory")
    return os.path.abspath(path)


def write_export_file(raw: Any, text: str) -> str:
    """Replace an explicit export atomically, never following a symlink."""
    path = _out_path(raw)
    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        raise ValueError("--out parent directory does not exist")
    with suppress(FileNotFoundError):
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise ValueError("--out refuses a directory, symlink or other non-regular target")
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            for line in text.splitlines(keepends=True):
                fh.write(_wire(line.removesuffix("\n").encode("utf-8")))
                if line.endswith("\n"):
                    fh.write(b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
    return path
