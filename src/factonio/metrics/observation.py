"""Worker model-call observation: pure validation, identity digests, run reduction and retention (zero I/O).

The `post_api_request` observer (`metrics/worker_observation.py`) and the `observations.db` store
(`metrics/observation_store.py`) are thin shells around these rules:

- `worker_binding` accepts only a dedicated ``factonio`` Kanban worker context; `call_fact` copies a whitelisted,
  validated set of scalars out of the hook kwargs (never the kwargs object, prompts, responses or endpoints).
- `run_context` proves the attribution against read-only board rows: the Card is assigned to ``factonio`` in the bound
  Workstream, the run belongs to it and to that profile, and the run's ``owner_admitted`` event binds exactly this
  board/Card/run to the calling session (`session_admitted`), so child, auxiliary or unrelated sessions never join.
- `run_key` binds a run to its board lineage (board, Card creation and run start), so ID collisions between boards or
  after a board replacement never join; `request_digest` keeps raw request and session ids out of storage.
- `fold_call` reduces calls into compact per-run sufficient statistics that outlive the 30-day per-call retention
  (`call_expired`); `call_detail_state` never presents a partially expired or damaged distribution as complete.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from ..foundation.vocabulary import WORKER_PROFILE, contains_holdout_reference
from ..verification.panel import classify_phase, parse_json_list

RETENTION_DAYS = 30
RETENTION_S = RETENTION_DAYS * 86_400
CLOCK_SLACK_S = 1.0  # Kanban run timestamps are whole epoch seconds
MAX_CALL_SECONDS = 86_400.0
MAX_OUTPUT_TOKENS = 10_000_000
MIN_EPOCH_S, MAX_EPOCH_S = 946_684_800.0, 4_102_444_800.0  # 2000-01-01 .. 2100-01-01 UTC
MAX_SAFE_INT = 2**53 - 1
MAX_OPAQUE_ID = 512
UNKNOWN, MIXED = "unknown", "mixed"
FORMAL_SKILL, FORMAL_PHASE = "factonio:verify-formal", "verify-formal"
KANBAN_SOURCE = "kanban"

_IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+@-]{0,79}(?:/[A-Za-z0-9][A-Za-z0-9_.:+@-]{0,79})?")
_SECRET_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:sk|pk|rk)[-_]|gh[pousr]_|github_pat_|xox[abposr]-|glpat-|AKIA|AIza|eyJ|"
    r"(?i:bearer|secret|token|passw|api[-_]?key)|[A-Za-z0-9]{32,}")


def safe_ident(value: Any) -> Optional[str]:
    """``value`` when it is a bounded public identifier (letters, digits, ``_.-``; no path, URL or control text)."""
    if not isinstance(value, str) or not _IDENT_RE.fullmatch(value) or ".." in value:
        return None
    return None if contains_holdout_reference(value) else value


def opaque_id(value: Any) -> Optional[str]:
    """A request or session id that is only compared or digested, never stored: a printable string of 1..512
    characters (Hermes composes request ids from the session, task and turn)."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_OPAQUE_ID or not value.isprintable():
        return None
    return value


def safe_label(value: Any) -> Optional[str]:
    """A provider or model label: bounded, at most one ``/`` segment separator, never a path, URL, secret-like or
    Information Barrier string; ``None`` otherwise (never coerced)."""
    if not isinstance(value, str) or not _LABEL_RE.fullmatch(value) or ".." in value:
        return None
    if _SECRET_RE.search(value) or contains_holdout_reference(value):
        return None
    return value


def _positive_int_text(value: Any) -> Optional[int]:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or value.startswith("0"):
        return None
    number = int(value)
    return number if number <= MAX_SAFE_INT else None


def _real(value: Any) -> Optional[float]:
    """A finite real number (never a boolean or numeric string)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _epoch(value: Any) -> Optional[float]:
    number = _real(value)
    return number if number is not None and MIN_EPOCH_S <= number <= MAX_EPOCH_S else None


def _count(value: Any, limit: int = MAX_SAFE_INT) -> Optional[int]:
    """A non-negative integral count (never a boolean, float or string)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        return None
    return value


# --- worker binding and call facts ------------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerBinding:
    """The exact board, Card, run and Workstream a ``factonio`` Kanban worker process is bound to."""

    board: str
    task_id: str
    run_id: int
    workstream: str


def worker_binding(env: Mapping[str, str], ctx_profile: Optional[str],
                   env_workstream: Optional[str]) -> Optional[WorkerBinding]:
    """The process's `WorkerBinding`, or ``None`` outside a dedicated ``factonio`` Kanban worker (``env_workstream``
    is the worker's Workstream as `store_kanban.resolve_env_workstream` reads it)."""
    if env.get("HERMES_PROFILE") != WORKER_PROFILE or ctx_profile not in (None, WORKER_PROFILE):
        return None
    if env.get("HERMES_SESSION_SOURCE") != KANBAN_SOURCE:
        return None
    board = safe_ident(env.get("HERMES_KANBAN_BOARD"))
    task_id = safe_ident(env.get("HERMES_KANBAN_TASK"))
    workstream = safe_ident(env_workstream)
    run_id = _positive_int_text(env.get("HERMES_KANBAN_RUN_ID"))
    if board is None or task_id is None or workstream is None or run_id is None:
        return None
    return WorkerBinding(board, task_id, run_id, workstream)


@dataclass(frozen=True)
class CallFact:
    """One completed model request, whitelisted: ``request_id`` and ``session_id`` stay in process memory (digested
    or compared, never stored)."""

    request_id: str
    session_id: str
    started_at: float
    ended_at: float
    duration: float
    output_tokens: Optional[int]
    output_ambiguous: bool
    provider: str
    model: str
    turn_id: Optional[str] = None


@dataclass(frozen=True)
class LostEvent:
    """An invalid event: only its session and turn are kept, so it counts as loss once attributed to the run."""

    session_id: str
    turn_id: Optional[str]


def lost_event(kwargs: Mapping[str, Any]) -> Optional[LostEvent]:
    session_id = opaque_id(kwargs.get("session_id"))
    return None if session_id is None else LostEvent(session_id, opaque_id(kwargs.get("turn_id")))


def _timing(kwargs: Mapping[str, Any]) -> Optional[tuple[float, float, float]]:
    started, ended, duration = (_epoch(kwargs.get("started_at")), _epoch(kwargs.get("ended_at")),
                                _real(kwargs.get("api_duration")))
    if started is None or ended is None or duration is None or not 0.0 <= duration <= MAX_CALL_SECONDS:
        return None
    if ended < started or abs((ended - started) - duration) > 1e-3:
        return None
    return started, ended, duration


_ABSENT = object()


def _output(usage: Any) -> Optional[tuple[Optional[int], bool]]:
    """``(output_tokens, ambiguous)``: absent usage is unknown (never zero); a reported zero is ambiguous (a
    normalization default is indistinguishable from a measured zero); anything malformed rejects the event."""
    if usage is None:
        return None, False
    if not isinstance(usage, Mapping):
        return None
    raw = usage.get("output_tokens", _ABSENT)
    if raw is _ABSENT or raw is None:
        return None, False
    tokens = _count(raw, MAX_OUTPUT_TOKENS)
    if tokens is None:
        return None
    return (None, True) if tokens == 0 else (tokens, False)


def call_fact(kwargs: Mapping[str, Any]) -> Optional[CallFact]:
    """The validated `CallFact` of a ``post_api_request`` payload, or ``None`` for an invalid event."""
    request_id, session_id = opaque_id(kwargs.get("api_request_id")), opaque_id(kwargs.get("session_id"))
    timing, output = _timing(kwargs), _output(kwargs.get("usage"))
    if request_id is None or session_id is None or timing is None or output is None:
        return None
    provider = safe_label(kwargs.get("provider")) or UNKNOWN
    model = safe_label(kwargs.get("model")) or UNKNOWN
    return CallFact(request_id, session_id, *timing, output[0], output[1], provider, model,
                    opaque_id(kwargs.get("turn_id")))


# --- board attribution ------------------------------------------------------------------------------------------


def run_key(board: str, task_id: str, task_created_at: Any, run_id: int, run_started_at: Any) -> str:
    """Stable digest of one run's board lineage (readers recompute it from the same board rows)."""
    raw = json.dumps([board, task_id, task_created_at, run_id, run_started_at], separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def request_digest(key: str, request_id: str) -> str:
    return hashlib.sha256(f"{key}\0{request_id}".encode("utf-8")).hexdigest()


def observed_phase(skills: Any) -> str:
    """The Card's Phase from its skills alone (historical aliases included; never a title fallback)."""
    if FORMAL_SKILL in {s.lower() for s in parse_json_list(skills)}:
        return FORMAL_PHASE
    return classify_phase({"skills": skills, "title": ""})


@dataclass(frozen=True)
class RunContext:
    key: str
    board: str
    task_id: str
    run_id: int
    workstream: str
    phase: str
    started_at: float
    ended_at: Optional[float]


def _task_matches(binding: WorkerBinding, task: Mapping[str, Any]) -> bool:
    return (task.get("id") == binding.task_id and task.get("assignee") == WORKER_PROFILE
            and task.get("workstream") == binding.workstream and _epoch(task.get("created_at")) is not None)


def _run_window_valid(run: Mapping[str, Any]) -> bool:
    started = _epoch(run.get("started_at"))
    if started is None or run.get("ended_at") is None:
        return started is not None
    ended = _epoch(run.get("ended_at"))
    return ended is not None and ended >= started


def _run_matches(binding: WorkerBinding, run: Mapping[str, Any]) -> bool:
    return (_count(run.get("id")) == binding.run_id and run.get("task_id") == binding.task_id
            and run.get("profile") == WORKER_PROFILE and _run_window_valid(run))


def run_context(binding: WorkerBinding, task: Optional[Mapping[str, Any]],
                run: Optional[Mapping[str, Any]]) -> Optional[RunContext]:
    """The attributable `RunContext` when the board's Card and run rows match ``binding`` exactly, else ``None``."""
    if task is None or run is None or not _task_matches(binding, task) or not _run_matches(binding, run):
        return None
    key = run_key(binding.board, binding.task_id, task["created_at"], binding.run_id, run["started_at"])
    ended = run.get("ended_at")
    return RunContext(key, binding.board, binding.task_id, binding.run_id, binding.workstream,
                      observed_phase(task.get("skills")), float(run["started_at"]),
                      None if ended is None else float(ended))


def admission_request_id(binding: WorkerBinding) -> str:
    return "kanban:" + json.dumps([binding.board, binding.task_id, binding.run_id], separators=(",", ":"))


def session_admitted(binding: WorkerBinding, payload: Any, session_id: str, turn_id: Optional[str] = None) -> bool:
    """The run's ``owner_admitted`` payload binds exactly this board/Card/run to the call's session: its
    ``session_id`` is the admitted one, or its turn began in the admitted session (``<session>:`` turn ids survive
    a mid-turn compression rotating the session id; a child or unrelated agent's turn starts in its own session)."""
    try:
        data = json.loads(payload) if isinstance(payload, str) else None
    except (ValueError, RecursionError):
        return False
    if not isinstance(data, dict) or data.get("request_id") != admission_request_id(binding):
        return False
    admitted = data.get("session_id")
    if not isinstance(admitted, str) or not admitted:
        return False
    return session_id == admitted or (turn_id is not None and turn_id.startswith(admitted + ":"))


def call_in_run(ctx: RunContext, fact: CallFact) -> bool:
    """The call lies inside its run (board clock precision only; never a fuzzy join)."""
    if fact.started_at < ctx.started_at - CLOCK_SLACK_S:
        return False
    return ctx.ended_at is None or fact.ended_at <= ctx.ended_at + CLOCK_SLACK_S


def call_expired(ended_at: float, now: float) -> bool:
    return now - ended_at >= RETENTION_S


# --- per-run reduction and read validation ----------------------------------------------------------------------


@dataclass(frozen=True)
class RunSummary:
    """Compact per-run sufficient statistics (they outlive the per-call rows).

    ``duration_calls`` / ``output_calls`` count the calls carrying that measurement; ``ambiguous_output`` the calls
    whose reported zero output cannot be told from a default; ``lost`` detectable evidence loss (full queue, failed
    write, invalid event of the bound session); ``conflicts`` replays whose values disagree with the stored call.
    """

    key: str
    board: str
    task_id: str
    run_id: int
    workstream: str
    phase: str
    route: str
    model: str
    calls: int
    duration_calls: int
    duration_sum: float
    output_calls: int
    output_sum: int
    ambiguous_output: int
    lost: int
    conflicts: int
    first_call_ended: Optional[float]
    last_call_ended: Optional[float]

    @property
    def complete(self) -> bool:
        """No detected loss or conflict: the observed calls may still not be a census of the run."""
        return self.lost == 0 and self.conflicts == 0


def empty_summary(ctx: RunContext) -> RunSummary:
    return RunSummary(ctx.key, ctx.board, ctx.task_id, ctx.run_id, ctx.workstream, ctx.phase, UNKNOWN, UNKNOWN,
                      0, 0, 0.0, 0, 0, 0, 0, 0, None, None)


def _merge_label(current: str, new: str, first: bool) -> str:
    return new if first or current == new else MIXED


def fold_call(summary: RunSummary, fact: CallFact) -> RunSummary:
    """``summary`` with one newly stored distinct call added."""
    first = summary.calls == 0
    measured = fact.output_tokens is not None
    return RunSummary(
        summary.key, summary.board, summary.task_id, summary.run_id, summary.workstream, summary.phase,
        _merge_label(summary.route, fact.provider, first), _merge_label(summary.model, fact.model, first),
        summary.calls + 1, summary.duration_calls + 1, summary.duration_sum + fact.duration,
        summary.output_calls + int(measured), summary.output_sum + (fact.output_tokens or 0),
        summary.ambiguous_output + int(fact.output_ambiguous), summary.lost, summary.conflicts,
        fact.ended_at if first else min(summary.first_call_ended or fact.ended_at, fact.ended_at),
        fact.ended_at if first else max(summary.last_call_ended or fact.ended_at, fact.ended_at),
    )


def with_anomalies(summary: RunSummary, *, lost: int = 0, conflicts: int = 0) -> RunSummary:
    fields = {**summary.__dict__, "lost": summary.lost + lost, "conflicts": summary.conflicts + conflicts}
    return RunSummary(**fields)


_SUMMARY_COUNTS = ("calls", "duration_calls", "output_calls", "output_sum", "ambiguous_output", "lost", "conflicts")


def _summary_counts_valid(row: Mapping[str, Any]) -> bool:
    if any(_count(row.get(k)) is None for k in _SUMMARY_COUNTS):
        return False
    calls = row["calls"]
    return (row["duration_calls"] <= calls and row["output_calls"] + row["ambiguous_output"] <= calls
            and (row["output_calls"] > 0 or row["output_sum"] == 0))


def _summary_times_valid(row: Mapping[str, Any]) -> bool:
    first, last = row.get("first_call_ended"), row.get("last_call_ended")
    if row["calls"] == 0:
        return first is None and last is None
    first_ok, last_ok = _epoch(first), _epoch(last)
    return first_ok is not None and last_ok is not None and first_ok <= last_ok


def _summary_labels_valid(row: Mapping[str, Any]) -> bool:
    idents = (row.get(k) for k in ("key", "board", "task_id", "workstream", "phase"))
    labels = (row.get(k) for k in ("route", "model"))
    return all(safe_ident(v) is not None for v in idents) and all(safe_label(v) is not None for v in labels)


def valid_summary(row: Mapping[str, Any]) -> Optional[RunSummary]:
    """A stored run summary revalidated on read, or ``None`` when any field is malformed (never coerced)."""
    try:
        duration_sum = _real(row.get("duration_sum"))
        if (duration_sum is None or duration_sum < 0 or _count(row.get("run_id")) in (None, 0)
                or not _summary_labels_valid(row) or not _summary_counts_valid(row) or not _summary_times_valid(row)):
            return None
        return RunSummary(**{f: row[f] for f in RunSummary.__dataclass_fields__})
    except (KeyError, TypeError):
        return None


@dataclass(frozen=True)
class CallRow:
    """One retained call: measured duration and reported output (``None`` when unreported or ambiguous)."""

    ended_at: float
    duration: float
    output_tokens: Optional[int]
    provider: str
    model: str


def valid_call(row: Mapping[str, Any]) -> Optional[CallRow]:
    ended, duration = _epoch(row.get("ended_at")), _real(row.get("duration"))
    output = row.get("output_tokens")
    if ended is None or duration is None or not 0.0 <= duration <= MAX_CALL_SECONDS:
        return None
    if output is not None and _count(output, MAX_OUTPUT_TOKENS) in (None, 0):
        return None
    provider, model = safe_label(row.get("provider")), safe_label(row.get("model"))
    if provider is None or model is None:
        return None
    return CallRow(ended, duration, output, provider, model)


def call_detail_state(summary: Optional[RunSummary], retained: int, now: float) -> str:
    """``unavailable`` (no summary), ``empty`` (no calls observed), ``expired`` (every call past retention),
    ``partial`` (some calls expired, damaged or lost) or ``ok``."""
    if summary is None:
        return "unavailable"
    if summary.calls == 0:
        return "empty"
    if summary.last_call_ended is not None and call_expired(summary.last_call_ended, now):
        return "expired"
    if retained != summary.calls or not summary.complete:
        return "partial"
    return "ok"
