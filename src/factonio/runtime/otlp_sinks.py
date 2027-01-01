"""Best-effort live OTLP/JSON trace sinks (Domain Operations thin shell over the pure `metrics.otlp` core).

`current_settings` reads the root `config.yaml` strictly (memoized on its ``os.stat`` token; a corrupt file exports
nothing). `on_decision_written` (a `trail` written listener) and the three Kanban handlers turn one written decision /
Card run into one self-contained ``ExportTraceServiceRequest`` that `emit` appends to the JSONL file sink
(`append_line`) and / or queues for the single daemon HTTP sender (`post_request`). Nothing here ever raises into a
caller, prints to stdout, or changes a command's result: failures log one rate-limited warning on ``factonio.otlp``.
With ``otlp_export: off`` (the default) nothing is exported and no `traces/` file or directory is created.
`export_workstreams` is the read-only on-demand `trail export-otlp` shell (any ``otlp_export``); unlike the live sinks
its store, ``--out`` and ``--send`` failures raise so the CLI fails closed.
"""

from __future__ import annotations

import atexit
import fcntl
import gzip
import http.client
import json
import logging
import os
import queue
import re
import sqlite3
import stat
import tempfile
import threading
import time
import urllib.parse
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence

from ..config.config import get_repo, get_root_hermes_home_path, list_repos, read_plugin_settings_strict, \
    save_settings
from ..foundation.store_kanban import load_runs_by_task, open_kanban_ro, resolve_kanban_db_path, select_list, \
    table_columns, task_workstream
from ..foundation.validators import is_local_only_entry
from ..foundation.vocabulary import PLUGIN_ID, WORKER_PROFILE
from .summary_hooks import CLEAN_EXIT_KINDS

if TYPE_CHECKING:
    from ..metrics.otlp import CardFacts, DecisionFacts, OtlpSettings, Span, WorkstreamFacts

logger = logging.getLogger("factonio.otlp")

QUEUE_MAX = 256
WARN_INTERVAL_S = 60.0
_OPEN_FLAGS = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_UNREADABLE = "config.yaml is unreadable; trace export is off"
_VERSION_RE = re.compile(r"^version:\s*[\"']?([0-9A-Za-z.+-]+)[\"']?\s*$", re.MULTILINE)
_TASK_COLUMNS = ("id", "title", "status", "workstream", "assignee", "skills", "body", "model_override",
                 "provider_override", "created_at", "started_at", "completed_at")
_BLOCK_EVENT_KINDS = ("blocked", "dependency_wait", "block_loop_detected")

_LOCK = threading.Lock()
_MEMO: list[tuple[tuple[Any, ...], OtlpSettings]] = []
_WARNED: dict[str, float] = {}
_QUEUE: "queue.Queue[tuple[str, bytes]]" = queue.Queue(maxsize=QUEUE_MAX)
_SENDER: dict[str, Any] = {"thread": None, "atexit": False}
_VERSION: dict[str, Optional[str]] = {}


def _warn(key: str, message: str) -> None:
    """Log ``message`` on ``factonio.otlp`` at most once per `WARN_INTERVAL_S` per ``key``."""
    now = time.monotonic()
    with _LOCK:
        last = _WARNED.get(key)
        if last is not None and now - last < WARN_INTERVAL_S:
            return
        _WARNED[key] = now
    logger.warning("factonio otlp: %s", message)


# --- settings -------------------------------------------------------------------------------------------------------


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
    """A copy of ``settings`` with a leading ``~`` in ``otlp_file_path`` expanded: the shell-side expansion the pure
    absolute-only `resolve_otlp_settings` requires. Only the ``~`` prefix is rewritten (no strip, no normalization), so
    a trailing ``/`` or control character still reaches the core validator; an unresolvable ``~user`` (or NUL) stays
    raw so the core fails it closed as invalid; ``settings`` itself is never mutated."""
    raw = settings.get("otlp_file_path") if isinstance(settings, Mapping) else None
    if not (isinstance(raw, str) and raw.startswith("~")):
        return settings
    try:
        return {**settings, "otlp_file_path": os.path.expanduser(raw)}
    except (RuntimeError, ValueError):
        return settings


def _off() -> OtlpSettings:
    from ..metrics.otlp import OtlpSettings

    return OtlpSettings("off", "invalid", None, None, "default", None, "default", False, False, (_UNREADABLE,))


def _resolve(path: Path, default: str) -> OtlpSettings:
    from ..metrics.otlp import resolve_otlp_settings

    raw = read_plugin_settings_strict(path)
    return _off() if raw is None else resolve_otlp_settings(_expand_otlp_file_path(raw), default_file_path=default)


def current_settings() -> OtlpSettings:
    """Effective OTLP settings from the root `config.yaml` (memoized on its stat token); exporting is off on any
    unreadable / corrupt file or unexpected error."""
    try:
        path, default = config_path(), default_file_path()
        stat_token = _stat_token(path)
        token = (str(path), default, stat_token)
        with _LOCK:
            if stat_token is not None and _MEMO and _MEMO[0][0] == token:
                return _MEMO[0][1]
        settings = _resolve(path, default)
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
    """The `hermes factonio telemetry` body: resolved settings, header count (never a header name or value)."""
    from ..metrics.otlp import settings_payload

    headers, _ = _env_headers()
    return settings_payload(current_settings(), header_count=len(headers), compression=_env_compression())


def telemetry_updates(*, export: Optional[str] = None, endpoint: Optional[str] = None, clear_endpoint: bool = False,
                      file_path: Optional[str] = None, clear_file_path: bool = False) -> dict[str, Any]:
    """The validated `config.yaml` updates for the telemetry write flags; ``ValueError`` (never echoing an endpoint)
    when a value would resolve as invalid, the root `config.yaml` is unreadable, or nothing was requested."""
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
        validate_otlp_endpoint(updates["otlp_endpoint"])  # raises the core's value-free message
    if "otlp_file_path" in updates and resolved.file_source == "invalid":
        raise ValueError("--file-path must be an absolute file path (no trailing '/', NUL or control characters)")
    return updates


def save_telemetry(updates: Mapping[str, Any]) -> None:
    """Persist already validated `telemetry_updates` into the root `config.yaml` (owner-only callers)."""
    save_settings(updates)


# --- file sink ------------------------------------------------------------------------------------------------------


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _make_private_dirs(directory: str) -> None:
    """Create each missing component of ``directory`` top-down as ``0700`` whatever the umask; existing ancestors and
    components a concurrent writer created first are never touched (``os.makedirs`` applies ``mode`` to the leaf only).
    """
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


def append_line(path: str, line: str) -> bool:
    """Append ``line`` + ``\\n`` to ``path`` under an exclusive ``flock`` (``O_APPEND``); missing parents are created
    ``0700`` and the file ``0600``. A symlinked or non-regular final component is refused (skipped, warned), never
    written through. ``True`` when the whole line landed."""
    if "\n" in line or "\r" in line:
        _warn("file", "refused a multi-line OTLP payload")
        return False
    try:
        _make_private_dirs(os.path.dirname(path))
        fd = os.open(path, _OPEN_FLAGS, 0o600)
    except OSError as exc:
        _warn("file", f"cannot open the OTLP trace file ({type(exc).__name__}: {exc.strerror or 'error'}); skipped")
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _warn("file", "the OTLP trace file is not a regular file; skipped")
            return False
        fcntl.flock(fd, fcntl.LOCK_EX)
        _write_all(fd, (line + "\n").encode("utf-8"))
        return True
    except OSError as exc:
        _warn("file", f"cannot append to the OTLP trace file ({type(exc).__name__}); skipped")
        return False
    finally:
        os.close(fd)


# --- HTTP sink ------------------------------------------------------------------------------------------------------


def _connection(url: str, timeout: float) -> tuple[http.client.HTTPConnection, str]:
    """An unopened ``http.client`` connection to the validated ``url`` plus its request target (path only:
    `validate_otlp_endpoint` admits no user-info, query or fragment)."""
    from ..metrics.otlp import validate_otlp_endpoint

    parts = urllib.parse.urlsplit(validate_otlp_endpoint(url))
    factory = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return factory(parts.hostname or "", parts.port, timeout=timeout), parts.path or "/"


def post_request(url: str, body: bytes, *, timeout: float) -> bool:
    """POST one OTLP/JSON ``body`` to ``url`` (env auth headers, optional gzip). ``http.client`` never follows a
    redirect, so a 3xx is a failure like any non-2xx. ``True`` on a 2xx; any other outcome logs one rate-limited
    warning and returns ``False``. Header values are never kept or logged."""
    try:
        conn, target = _connection(url, timeout)
        headers, warnings = _env_headers()
        for warning in warnings:
            _warn(f"header:{warning}", warning)
        if _env_compression() == "gzip":
            body, encoding = gzip.compress(body), {"Content-Encoding": "gzip"}
        else:
            encoding = {}
        with closing(conn):
            # bytes values bypass http.client's implicit Latin-1 str encoding, which rejects non-Latin-1 UTF-8.
            wire: dict[str, str | bytes] = {name: value.encode("utf-8") for name, value in headers}
            conn.request("POST", target, body=body,
                         headers={**wire, "Content-Type": "application/json", **encoding})
            response = conn.getresponse()
            status = response.status
            response.read(65536)
    except Exception as exc:
        _warn("http", f"OTLP HTTP export failed ({type(exc).__name__})")
        return False
    if not 200 <= status < 300:
        _warn("http", f"OTLP HTTP export failed (HTTP {status})")
        return False
    return True


def _sender_loop() -> None:
    from ..metrics.otlp import LIVE_HTTP_TIMEOUT_S

    while True:
        url, body = _QUEUE.get()
        try:
            post_request(url, body, timeout=LIVE_HTTP_TIMEOUT_S)
        except Exception:  # post_request never raises; keep the sender alive regardless
            pass
        finally:
            _QUEUE.task_done()


def _ensure_sender() -> None:
    with _LOCK:
        thread = _SENDER["thread"]
        if thread is None or not thread.is_alive():
            thread = threading.Thread(target=_sender_loop, name="factonio-otlp-sender", daemon=True)
            thread.start()
            _SENDER["thread"] = thread
        if not _SENDER["atexit"]:
            atexit.register(flush)
            _SENDER["atexit"] = True


def flush(timeout: Optional[float] = None) -> bool:
    """Wait at most ``timeout`` seconds (default `LIVE_HTTP_TIMEOUT_S`) for queued HTTP payloads; ``True`` when the
    queue drained."""
    from ..metrics.otlp import LIVE_HTTP_TIMEOUT_S

    deadline = time.monotonic() + (LIVE_HTTP_TIMEOUT_S if timeout is None else timeout)
    with _QUEUE.all_tasks_done:
        while _QUEUE.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _QUEUE.all_tasks_done.wait(remaining)
    return True


def _enqueue(url: str, body: bytes) -> None:
    _ensure_sender()
    try:
        _QUEUE.put_nowait((url, body))
    except queue.Full:
        _warn("overflow", "OTLP HTTP queue is full; dropped a payload")


# --- dispatch and listeners -----------------------------------------------------------------------------------------


def service_version() -> Optional[str]:
    """`plugin.yaml` ``version`` (``None`` when unreadable), read once."""
    if "v" not in _VERSION:
        try:
            text = (Path(__file__).resolve().parents[3] / "plugin.yaml").read_text(encoding="utf-8")
            match = _VERSION_RE.search(text)
            _VERSION["v"] = match.group(1) if match else None
        except (OSError, UnicodeError):
            _VERSION["v"] = None
    return _VERSION["v"]


def _exporting(settings: OtlpSettings) -> bool:
    return settings.file_enabled or settings.http_enabled


def emit(spans: Sequence[Span], settings: Optional[OtlpSettings] = None) -> None:
    """Send one payload of ``spans`` to every enabled sink (nothing when exporting is off or ``spans`` is empty)."""
    from ..metrics.otlp import encode_export_request, encode_line

    settings = settings or current_settings()
    if not spans or not _exporting(settings):
        return
    line = encode_line(encode_export_request(spans, service_version=service_version()))
    if settings.file_enabled and settings.file_path:
        append_line(settings.file_path, line)
    if settings.http_enabled and settings.traces_url:
        _enqueue(settings.traces_url, line.encode("utf-8"))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def decision_facts(row: Mapping[str, Any]) -> DecisionFacts:
    """The metadata-only facts of one `trail.db` decision row (never its ``why`` or raw evidence)."""
    from ..metrics.otlp import DecisionFacts

    evidence = row.get("evidence")
    evidence = evidence if isinstance(evidence, Mapping) else {}
    hooks = evidence.get("hook_results")
    change = evidence["change_id"] if "change_id" in evidence else evidence.get("pr_number")
    return DecisionFacts(
        decision_id=_text(row.get("id")), workstream=_text(row.get("workstream")), decision=_text(row.get("decision")),
        ts=row.get("ts"), phase=_text(row.get("phase")), result=_text(row.get("result")),
        card_id=_text(row.get("card_id")), change_id=change, head_sha=evidence.get("head_sha"),
        duration_s=evidence.get("duration_s"),
        hook_results=tuple((h.get("name"), h.get("ok"), h.get("duration_s"))
                           for h in (hooks if isinstance(hooks, list) else []) if isinstance(h, Mapping)),
    )


def on_decision_written(row: Mapping[str, Any]) -> None:
    """`trail` written listener: one live payload per written decision of a non-blank Workstream."""
    from ..metrics.otlp import live_decision_spans

    try:
        settings = current_settings()
        if _exporting(settings) and _text(row.get("workstream")):
            emit(live_decision_spans(decision_facts(row)), settings)
    except Exception as exc:
        _warn("listener", f"live decision export skipped ({type(exc).__name__})")


def _load_card(task_id: str, board: Optional[str]) -> Optional[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]]:
    """The Card row, its runs and a run stand-in for its latest run-less block event (``{}`` when none)."""
    conn = open_kanban_ro(resolve_kanban_db_path(board))
    if conn is None:
        return None
    with closing(conn):
        cols = select_list(_TASK_COLUMNS, table_columns(conn, "tasks"))
        row = conn.execute(f"SELECT {cols} FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        block = conn.execute(
            "SELECT id, created_at FROM task_events WHERE task_id = ? AND run_id IS NULL AND kind IN "
            f"({', '.join('?' * len(_BLOCK_EVENT_KINDS))}) ORDER BY id DESC LIMIT 1",
            (task_id, *_BLOCK_EVENT_KINDS)).fetchone()
        return dict(row), load_runs_by_task(conn, [task_id]).get(task_id, []), _block_event_run(block)


def _block_event_run(event: Any) -> dict[str, Any]:
    """A deterministic run stand-in for a block with no run (Hermes blocks a ``ready`` Card without synthesizing
    one): its id is the block event's id, so each such block is its own live span."""
    if event is None:
        return {}
    return {"id": f"event-{event['id']}", "started_at": event["created_at"], "ended_at": event["created_at"],
            "status": "blocked", "outcome": "blocked"}


def card_facts(task: Mapping[str, Any], runs: list[dict[str, Any]], *,
               checks: Mapping[tuple[str, str], tuple[Any, Any]] | None = None) -> CardFacts:
    """The metadata-only facts of one Factonio Card (never its title or body text)."""
    from ..metrics.otlp import CardFacts
    from ..ledger import read
    from ..verification.panel import card_targets, classify_phase, parse_json_dict, parse_unit_slug
    from ..verification.review_record import assigned_check

    card = dict(task)
    stream, card_id = task_workstream(card), _text(card.get("id"))
    last = runs[-1] if runs else {}
    assigned = checks.get((stream, card_id)) if checks is not None else assigned_check(read(stream), card_id) if stream else None
    if assigned:
        review, check = assigned
        data = review.opened.data
        phase, verdict = f"verify-{check.lane}", check.verdict
        unit, head_sha, change = data["unit"], data["head"], data["pr_number"]
        model = check.model
    else:
        phase, verdict = classify_phase(card), None
        pr, local = card_targets(card, runs)
        head_sha = (pr or local or {}).get("head_sha") or parse_json_dict(last.get("metadata")).get("head_sha")
        change = pr.get("change_id") if pr else None
        unit, model = parse_unit_slug(card.get("body")), card.get("model_override")
    return CardFacts(
        card_id=card_id, workstream=stream, phase=phase, status=_text(card.get("status")),
        verdict=verdict or "", unit=unit or "", provider=_text(card.get("provider_override")),
        model=_text(model), change_id=change,
        head_sha=head_sha, created_at=card.get("created_at"), started_at=card.get("started_at"),
        completed_at=card.get("completed_at"), last_run_ended_at=last.get("ended_at"),
        last_run_outcome=_text(last.get("outcome")),
    )


def _run_for(runs: list[dict[str, Any]], run_id: Any) -> dict[str, Any]:
    matching = [run for run in runs if run_id is not None and run.get("id") == run_id]
    return matching[-1] if matching else (runs[-1] if runs else {})


def _card_event(kwargs: Mapping[str, Any], event: str) -> None:
    task_id = kwargs.get("task_id")
    if not isinstance(task_id, str) or not task_id or kwargs.get("assignee") != WORKER_PROFILE:
        return
    settings = current_settings()
    if not _exporting(settings):
        return
    from ..metrics.otlp import live_card_run_spans

    loaded = _load_card(task_id, kwargs.get("board"))
    if loaded is None or loaded[0].get("assignee") not in (None, WORKER_PROFILE):
        return
    task, runs, block_run = loaded
    run_id = kwargs.get("run_id")
    run = block_run if event == "blocked" and run_id is None else _run_for(runs, run_id)
    if task_workstream(task):
        emit(live_card_run_spans(card_facts(task, runs), run, event), settings)


def _guarded(kwargs: Mapping[str, Any], event: str) -> None:
    try:
        _card_event(kwargs, event)
    except Exception as exc:
        _warn("listener", f"live card export skipped ({type(exc).__name__})")


def on_otlp_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: one live card-run payload for a Factonio Card."""
    _guarded(kwargs, "completed")


def on_otlp_task_blocked(**kwargs: Any) -> None:
    """`kanban_task_blocked`: one live card-run payload for a Factonio Card."""
    _guarded(kwargs, "blocked")


def on_otlp_worker_exited(**kwargs: Any) -> None:
    """`on_kanban_worker_exited`: one live card-run payload for a non-clean Factonio worker exit."""
    if kwargs.get("exit_kind") not in CLEAN_EXIT_KINDS:
        _guarded(kwargs, "exited")


# --- on-demand export (`hermes factonio trail export-otlp`) ---------------------------------------------------------

_DECISION_SQL = ("SELECT id, ts, {ws} AS workstream, phase, card_id, decision, result, evidence_json FROM decisions "
                 "WHERE {where} ORDER BY ts, id")
_OUT_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class WorkstreamExport:
    """One Workstream's complete export tree as an encoded ``ExportTraceServiceRequest`` (``line``: no newline)."""

    workstream: str
    trace_id: str
    spans: int
    events: int
    request: dict[str, Any]
    line: str

    def summary(self) -> dict[str, Any]:
        return {"workstream": self.workstream, "trace_id": self.trace_id, "spans": self.spans, "events": self.events}


def _decision_row(row: sqlite3.Row) -> dict[str, Any]:
    try:
        evidence = json.loads(row["evidence_json"] or "{}")
    except (TypeError, ValueError):
        evidence = {}
    return {**dict(row), "evidence": evidence}


def _read_trail(workstream: Optional[str]) -> tuple[list[DecisionFacts], dict[str, str], dict[str, str]]:
    """Every non-blank-Workstream decision (or ``workstream``'s) plus each Workstream's repo slug and mode, from one
    read-only `trail.db` snapshot; a corrupt store raises (``sqlite3.Error`` / ``OSError``), never a partial read."""
    from ..trail.decisions import workstream_modes_from_trail, workstream_repos_on_conn
    from ..trail.store import query_trail_ro, read_trail_snapshot, resolve_db_path, trail_db_exists, workstream_column

    from ..ledger import checks
    runs = [decision_facts(checks.summary(e)) for e in checks.all_runs() if not workstream or e.stream == workstream]
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return runs, {}, {}
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        ws = workstream_column(conn, "decisions")
        where, params = (f"{ws} = ?", [workstream]) if workstream else (f"{ws} != ''", [])
        rows = conn.execute(_DECISION_SQL.format(ws=ws, where=where), params).fetchall()
        facts = [f for f in (decision_facts(_decision_row(r)) for r in rows) if f.workstream]
        facts.extend(runs)
        names = sorted({f.workstream for f in facts})
        repos = workstream_repos_on_conn(conn, names, any_decision=True)
        modes = workstream_modes_from_trail(names, conn=conn)
    return facts, repos, {name: str(v.get("mode") or "") for name, v in modes.items()}


def _read_kanban(workstream: Optional[str]) -> tuple[dict[str, list[CardFacts]], dict[str, list[dict[str, Any]]]]:
    """``{workstream: [CardFacts]}`` plus the raw task rows (newest first) for every Factonio Card (archived
    included) from one read-only `kanban.db` snapshot; a corrupt or non-regular store raises ``sqlite3.Error``."""
    from ..trail.store import read_trail_snapshot

    conn = open_kanban_ro(resolve_kanban_db_path(None), strict=True)
    if conn is None:
        return {}, {}
    with closing(conn), read_trail_snapshot(conn):
        cols = select_list(_TASK_COLUMNS, table_columns(conn, "tasks", strict=True))
        tasks = [dict(r) for r in conn.execute(f"SELECT {cols} FROM tasks ORDER BY id").fetchall()]
        tasks = [t for t in tasks if t.get("assignee") in (None, WORKER_PROFILE) and task_workstream(t)
                 and (workstream is None or task_workstream(t) == workstream)]
        runs = load_runs_by_task(conn, [t["id"] for t in tasks])
    cards: dict[str, list[CardFacts]] = {}
    rows: dict[str, list[dict[str, Any]]] = {}
    from .. import ledger
    from ..verification.review_record import reviews
    histories = {workstream: ledger.read(workstream)} if workstream else ledger.histories(("round.opened",))
    checks = {(ws, c.card): (r, c) for ws, events in histories.items() for history in reviews(events, whole=False).values()
              for r in history for c in r.checks}
    for task in tasks:
        ws = task_workstream(task)
        cards.setdefault(ws, []).append(card_facts(task, runs.get(task["id"], []), checks=checks))
    for task in sorted(tasks, key=lambda t: (t.get("created_at") or 0, t["id"]), reverse=True):
        rows.setdefault(task_workstream(task), []).append(task)
    return cards, rows


def _forge_url(entry: Optional[Mapping[str, Any]]) -> Optional[str]:
    from ..repos.forge import repo_forge, repo_identity

    if not entry or is_local_only_entry(entry):
        return None
    try:
        return repo_forge(entry).repo_url(repo_identity(entry))
    except (KeyError, ValueError):
        return None


def _repo_facts(name: str, tasks: Sequence[Mapping[str, Any]], slug: str,
               registry: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """A Workstream's ``owner/name`` via the shared `resolve_workstream_repo` chain (Card ``- Repository:`` stamps,
    then the trail slug, then the registered Workstream prefix) and its registered forge URL."""
    from ..metrics.card_repos import resolve_workstream_repo

    full = resolve_workstream_repo(name, tasks, slug or None, registry) or ""
    return full, (_forge_url(get_repo(full)) if full else None)


def _repo_keys(repo: str) -> set[str]:
    """Lowercase spellings ``--repo`` matches: itself plus its registry entry's slug and ``owner/name``."""
    entry = get_repo(repo)
    keys = {repo.strip().lower()}
    if entry:
        keys |= {str(entry.get("slug") or "").lower(), str(entry.get("repo") or "").lower()}
    return keys - {""}


def _export(facts: WorkstreamFacts) -> WorkstreamExport:
    from ..metrics.otlp import encode_export_request, encode_line, project_workstream, trace_id_for

    spans = project_workstream(facts)
    request = encode_export_request(spans, service_version=service_version())
    return WorkstreamExport(facts.workstream, trace_id_for(facts.workstream), len(spans),
                            sum(len(span.events) for span in spans), request, encode_line(request))


def export_workstreams(workstream: Optional[str] = None, repo: Optional[str] = None) -> list[WorkstreamExport]:
    """Read-only on-demand export: one complete tree per Workstream found in `trail.db` / `kanban.db` (``workstream``
    only, filtered by ``repo``), sorted by slug. Works whatever ``otlp_export`` is; mutates no store."""
    from ..metrics.otlp import WorkstreamFacts

    decisions, repos, modes = _read_trail(workstream)
    cards, tasks = _read_kanban(workstream)
    registry = list_repos()
    by_workstream: dict[str, list[DecisionFacts]] = {}
    for decision in decisions:
        by_workstream.setdefault(decision.workstream, []).append(decision)
    keys = _repo_keys(repo) if repo else None
    exports = []
    for name in sorted(set(by_workstream) | set(cards)):
        slug = repos.get(name, "")
        full, url = _repo_facts(name, tasks.get(name, []), slug, registry)
        if keys is not None and not ({slug.lower(), full.lower()} - {""}) & keys:
            continue
        exports.append(_export(WorkstreamFacts(name, full, modes.get(name, ""), url, tuple(cards.get(name, ())),
                                               tuple(by_workstream.get(name, ())))))
    return exports


def export_traces_url() -> str:
    """The configured traces URL for ``--send`` (whatever ``otlp_export`` is); ``ValueError`` when there is none."""
    url = current_settings().traces_url
    if not url:
        raise ValueError("no valid otlp_endpoint is configured (set one with `hermes factonio telemetry --endpoint`)")
    return url


def send_lines(url: str, lines: Sequence[str]) -> dict[str, int]:
    """POST each export line synchronously (`EXPORT_HTTP_TIMEOUT_S`, env headers, optional gzip, no redirects)."""
    from ..metrics.otlp import EXPORT_HTTP_TIMEOUT_S

    sent = sum(1 for line in lines if post_request(url, line.encode("utf-8"), timeout=EXPORT_HTTP_TIMEOUT_S))
    return {"sent": sent, "failed": len(lines) - sent}


def _out_path(raw: Any) -> str:
    """``--out`` as an absolute path: a leading ``~`` expanded exactly like `_expand_otlp_file_path` (no strip); a
    blank value, trailing ``/``, control character or unresolvable ``~user`` is refused (never echoed)."""
    if not isinstance(raw, str) or not raw.strip() or raw.endswith("/") or _OUT_CONTROL_RE.search(raw):
        raise ValueError("--out must be a file path (no trailing '/', NUL or control characters)")
    path = os.path.expanduser(raw) if raw.startswith("~") else raw
    if path.startswith("~"):
        raise ValueError("--out names an unknown user's home directory")
    return os.path.abspath(path)


def write_export_file(raw: Any, text: str) -> str:
    """Atomically replace ``--out`` with ``text`` (``0600`` temp file, fsync, ``os.replace``); the parent must exist
    and an existing directory, symlink or other non-regular target is refused, never written through."""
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
            fh.write(text.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
    return path
