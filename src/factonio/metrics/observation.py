"""Worker model-call observation: pure validation, identity digests, run reduction and retention (zero I/O).

The observer hooks (`metrics/worker_observation.py`) and the `observations.db` store (`metrics/observation_store.py`)
are thin shells around these rules:

- `worker_binding` accepts only a dedicated ``factonio`` Kanban worker context; `call_fact`, `turn_marker` and
  `rotation` copy a whitelisted, validated set of scalars out of the public hook kwargs (never the kwargs object,
  prompts, responses or endpoints).
- `admission_record` and `run_context` prove the attribution against read-only board rows: the Card is assigned to
  ``factonio`` in the bound Workstream, the run belongs to it and to that profile, and the run's ``owner_admitted``
  event binds exactly this board/Card/run to the worker's primary session.
- `MainLineage` keeps (in memory only) which calls belong to that primary loop, from public hooks alone and never from
  the shape of an opaque id: a turn counts when its ``pre_llm_call`` fired in a session descending from the admitted
  one through committed ``post_compaction`` rotations. Hermes fires neither for a background-review fork (which shares
  the admitted session id) nor for a child's session, so their calls never join.
- `run_key` binds a run to its board generation (the board file's resolved path and inode) and its exact admission
  event, so ID collisions between boards or after a board replacement never join; `request_digest` keeps raw request
  and session ids out of storage.
- `fold_call` reduces calls into compact per-run sufficient statistics that outlive the 30-day per-call retention
  (`call_expired`); `loss_applies` decides which lost evidence is the run's own primary loss and `LossLedger` keeps it
  bounded and once per request, apart from unclassified coverage; `call_detail_state` never presents a partially
  expired, damaged or lossy distribution as complete.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Union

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
    """A finite real number (never a boolean or numeric string); an int beyond float range is rejected, not raised."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):  # 10**400, or an int/float subclass with a hostile __float__
        return None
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
    """A completed request that never became a stored call: its session, turn and request id (compared or digested
    only) and, when valid, its timing. It counts as loss only once `loss_applies` classifies it as the run's own."""

    session_id: str
    turn_id: Optional[str]
    request_id: Optional[str] = None
    started_at: Optional[float] = None
    ended_at: Optional[float] = None


def lost_event(kwargs: Mapping[str, Any]) -> Optional[LostEvent]:
    """An invalid ``post_api_request`` event reduced to its session, turn, request id and valid timing (so a late reply
    stays outside its run whatever else is malformed); ``None`` without a session."""
    session_id = opaque_id(kwargs.get("session_id"))
    if session_id is None:
        return None
    timing = _timing(kwargs)
    started, ended = (timing[0], timing[1]) if timing else (None, None)
    return LostEvent(session_id, opaque_id(kwargs.get("turn_id")), opaque_id(kwargs.get("api_request_id")),
                     started, ended)


@dataclass(frozen=True)
class TurnMarker:
    """A ``pre_llm_call``: the turn ``turn_id`` started in ``session_id`` (both opaque, compared only)."""

    session_id: str
    turn_id: str


@dataclass(frozen=True)
class Rotation:
    """A committed ``post_compaction`` that moved the transcript from ``old_session_id`` to ``session_id``."""

    old_session_id: str
    session_id: str


def turn_marker(kwargs: Mapping[str, Any]) -> Optional[TurnMarker]:
    session_id, turn_id = opaque_id(kwargs.get("session_id")), opaque_id(kwargs.get("turn_id"))
    return None if session_id is None or turn_id is None else TurnMarker(session_id, turn_id)


def rotation(kwargs: Mapping[str, Any]) -> Optional[Rotation]:
    """The rotation of a ``post_compaction``; ``None`` for an in-place compaction (``old_session_id`` empty)."""
    old, new = opaque_id(kwargs.get("old_session_id")), opaque_id(kwargs.get("session_id"))
    return None if old is None or new is None or old == new else Rotation(old, new)


Marker = Union[TurnMarker, Rotation]


def as_lost(payload: Union[CallFact, LostEvent]) -> LostEvent:
    """What survives of a call that could not be stored (a full queue, an unreadable board, a failed write)."""
    if isinstance(payload, LostEvent):
        return payload
    return LostEvent(payload.session_id, payload.turn_id, payload.request_id, payload.started_at, payload.ended_at)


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


def call_or_lost(kwargs: Mapping[str, Any]) -> Optional[Union[CallFact, LostEvent]]:
    """Total classification of a ``post_api_request``: its `CallFact`, else (invalid, or any validation error) its
    `LostEvent`, so a malformed primary-loop event is always loss and never silently dropped."""
    try:
        fact = call_fact(kwargs)
    except Exception:
        fact = None
    if fact is not None:
        return fact
    try:
        return lost_event(kwargs)
    except Exception:
        return None


# --- board attribution ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Admission:
    """A run's validated ``owner_admitted`` event: its row identity and payload digest enter `run_key`; the admitted
    ``session_id`` is compared in memory only, never stored."""

    event_id: int
    created_at: float
    digest: str
    session_id: str


def admission_request_id(board: str, task_id: str, run_id: int) -> str:
    return "kanban:" + json.dumps([board, task_id, run_id], separators=(",", ":"))


def admission_record(board: str, task_id: str, run_id: int, row: Optional[Mapping[str, Any]]) -> Optional[Admission]:
    """The `Admission` of an ``owner_admitted`` row (``id``, ``created_at``, ``payload``) binding exactly this
    board/Card/run to a session, or ``None`` (readers recompute `run_key` from the same row)."""
    if row is None or not isinstance(row.get("payload"), str):
        return None
    event_id, created_at, payload = _count(row.get("id")), _epoch(row.get("created_at")), row["payload"]
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not event_id or created_at is None or not isinstance(data, dict):
        return None
    session_id = opaque_id(data.get("session_id"))
    if session_id is None or data.get("request_id") != admission_request_id(board, task_id, run_id):
        return None
    return Admission(event_id, created_at, hashlib.sha256(payload.encode("utf-8")).hexdigest(), session_id)


def run_key(generation: str, board: str, task_id: str, task_created_at: Any, run_id: int, run_started_at: Any,
            admission: Admission) -> str:
    """Stable digest of one run's board lineage: the board generation (`store_kanban.board_generation`), the Card,
    the run and its admission event, so colliding IDs and timestamps on another or a replaced board never join."""
    raw = json.dumps([generation, board, task_id, task_created_at, run_id, run_started_at, admission.event_id,
                      admission.created_at, admission.digest], separators=(",", ":"))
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


def run_context(binding: WorkerBinding, task: Optional[Mapping[str, Any]], run: Optional[Mapping[str, Any]],
                admission: Optional[Admission], generation: Any) -> Optional[RunContext]:
    """The attributable `RunContext` when the board's Card, run and admission rows match ``binding`` exactly on a
    known board generation, else ``None`` (fail closed)."""
    if task is None or run is None or admission is None or not isinstance(generation, str) or not generation:
        return None
    if not _task_matches(binding, task) or not _run_matches(binding, run):
        return None
    key = run_key(generation, binding.board, binding.task_id, task["created_at"], binding.run_id, run["started_at"],
                  admission)
    ended = run.get("ended_at")
    return RunContext(key, binding.board, binding.task_id, binding.run_id, binding.workstream,
                      observed_phase(task.get("skills")), float(run["started_at"]),
                      None if ended is None else float(ended))


def _in_run(ctx: RunContext, started_at: float, ended_at: float) -> bool:
    if started_at < ctx.started_at - CLOCK_SLACK_S:
        return False
    return ctx.ended_at is None or ended_at <= ctx.ended_at + CLOCK_SLACK_S


def call_in_run(ctx: RunContext, fact: CallFact) -> bool:
    """The call lies inside its run (board clock precision only; never a fuzzy join)."""
    return _in_run(ctx, fact.started_at, fact.ended_at)


# --- primary-loop lineage ---------------------------------------------------------------------------------------

MAX_TURNS = 4096
MAX_ROTATIONS = 256


class MainLineage:
    """Which sessions and turns belong to one run's primary agent loop (process memory only, never stored).

    The root is the run's admitted session; committed compaction rotations extend it; a turn is primary when its
    ``pre_llm_call`` fired in a lineage session. Markers may arrive before the root is known. Bounded: a marker past
    `MAX_TURNS` / `MAX_ROTATIONS` is not kept and counts once as unclassified coverage (`take_overflow`: its calls can
    no longer be classified), unless the known lineage already excludes its session (a child's marker: a session joins
    the lineage only by a later rotation into it).
    """

    def __init__(self) -> None:
        self.root: Optional[str] = None
        self.turns: dict[str, str] = {}
        self.rotations: dict[str, set[str]] = {}
        self.rotation_count = 0
        self.overflow = 0

    def note(self, marker: Marker) -> None:
        if isinstance(marker, TurnMarker):
            if marker.turn_id not in self.turns and len(self.turns) >= MAX_TURNS:
                self._overflow(marker.session_id)
            else:
                self.turns.setdefault(marker.turn_id, marker.session_id)
        elif self.rotation_count >= MAX_ROTATIONS:
            self._overflow(marker.old_session_id)
        else:
            self.rotations.setdefault(marker.old_session_id, set()).add(marker.session_id)
            self.rotation_count += 1

    def _overflow(self, session_id: str) -> None:
        if self.root is None or session_id in self.sessions():
            self.overflow += 1

    def admit(self, session_id: str) -> None:
        self.root = session_id

    def sessions(self) -> set[str]:
        found: set[str] = set()
        todo = [] if self.root is None else [self.root]
        while todo:
            current = todo.pop()
            if current not in found:
                found.add(current)
                todo.extend(self.rotations.get(current, ()))
        return found

    def is_main(self, session_id: str, turn_id: Optional[str]) -> bool:
        sessions = self.sessions()
        return (session_id in sessions and turn_id is not None
                and turn_id in self.turns and self.turns[turn_id] in sessions)

    def maybe_main(self, turn_id: Optional[str]) -> bool:
        """Whether a call of ``turn_id`` can still prove primary once the root is known (its turn has a marker)."""
        return turn_id is not None and turn_id in self.turns

    def take_overflow(self) -> int:
        count, self.overflow = self.overflow, 0
        return count


def loss_applies(lineage: MainLineage, ctx: RunContext, event: LostEvent) -> bool:
    """Lost evidence is the run's own primary loss only when it was a primary-loop call (`MainLineage.is_main`) inside
    the run window, or an invalid primary event without valid timing. Unrelated work never counts."""
    if not lineage.is_main(event.session_id, event.turn_id):
        return False
    if event.started_at is None or event.ended_at is None:
        return True
    return _in_run(ctx, event.started_at, event.ended_at)


class LossLedger:
    """Lost evidence awaiting its store write: at most ``limit`` events, each kept with its own identity (never
    coarsened or merged into another). An event with a request id is kept once per request, so a repeated request
    counts once (the store also skips one it holds or later receives). Evidence that does not fit is
    ``unclassified``: incomplete coverage, never a primary-loss count."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.events: dict[str, LostEvent] = {}
        self.anonymous: list[LostEvent] = []
        self.unclassified = 0

    def __len__(self) -> int:
        return len(self.events) + len(self.anonymous)

    def __bool__(self) -> bool:
        return len(self) > 0 or self.unclassified > 0

    def add(self, event: LostEvent) -> None:
        if event.request_id is not None and event.request_id in self.events:
            return
        if len(self) >= self.limit:
            self.unclassified += 1
        elif event.request_id is None:
            self.anonymous.append(event)
        else:
            self.events[event.request_id] = event

    def merge(self, other: LossLedger) -> None:
        for event in (*other.events.values(), *other.anonymous):
            self.add(event)
        self.unclassified += other.unclassified

    def classify(self, lineage: MainLineage, ctx: RunContext) -> LossLedger:
        """The run's own part (`loss_applies`) of evidence lost before its run was proven; unrelated work drops."""
        own = LossLedger(self.limit)
        for event in (*self.events.values(), *self.anonymous):
            if loss_applies(lineage, ctx, event):
                own.add(event)
        own.unclassified += self.unclassified
        return own

    def counted(self) -> list[LostEvent]:
        """The run's own lost calls with a request id: primary loss once the store skips the ones it holds."""
        return list(self.events.values())

    def uncertain(self, now: Optional[float] = None) -> int:
        """Unclassified coverage of the run's own evidence: what did not fit, plus events without a request id
        (which a repeat could not be told apart from) that are not past retention at ``now`` (`call_expired`)."""
        return self.unclassified + sum(1 for e in self.anonymous if now is None or not call_expired(e.ended_at, now))


def call_expired(ended_at: Optional[float], now: float) -> bool:
    """Whether evidence that ended at ``ended_at`` is past retention at ``now`` (never when its end is unknown). The
    cutoff is the very ``now - RETENTION_S`` bound the store prunes and reads with, so no float rounding lets one
    side keep what the other expires."""
    return ended_at is not None and ended_at <= now - RETENTION_S


# --- per-run reduction and read validation ----------------------------------------------------------------------


@dataclass(frozen=True)
class RunSummary:
    """Compact per-run sufficient statistics (they outlive the per-call rows).

    ``duration_calls`` / ``output_calls`` count the calls carrying that measurement; ``ambiguous_output`` the calls
    whose reported zero output cannot be told from a default; ``lost`` distinct primary-loop requests completed but
    never stored (full queue, unreadable board, failed write, invalid event; `loss_applies`), so ``calls + lost`` never
    exceeds the distinct primary requests completed; ``unclassified`` evidence that could not be kept with its identity
    within the bounds (not classifiable as the run's own, or past the per-request bound so a repeat could not be told
    apart): incomplete coverage, never a primary-loss count; ``conflicts`` replays whose values disagree with the
    stored call.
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
    unclassified: int
    conflicts: int
    first_call_ended: Optional[float]
    last_call_ended: Optional[float]

    @property
    def complete(self) -> bool:
        """No detected loss, unclassified evidence or conflict: the observed calls may still not be a census."""
        return self.lost == 0 and self.unclassified == 0 and self.conflicts == 0


def empty_summary(ctx: RunContext) -> RunSummary:
    return RunSummary(ctx.key, ctx.board, ctx.task_id, ctx.run_id, ctx.workstream, ctx.phase, UNKNOWN, UNKNOWN,
                      0, 0, 0.0, 0, 0, 0, 0, 0, 0, None, None)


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
        summary.ambiguous_output + int(fact.output_ambiguous), summary.lost, summary.unclassified, summary.conflicts,
        fact.ended_at if first else min(summary.first_call_ended or fact.ended_at, fact.ended_at),
        fact.ended_at if first else max(summary.last_call_ended or fact.ended_at, fact.ended_at),
    )


def with_anomalies(summary: RunSummary, *, lost: int = 0, unclassified: int = 0, conflicts: int = 0) -> RunSummary:
    fields = {**summary.__dict__, "lost": summary.lost + lost, "unclassified": summary.unclassified + unclassified,
              "conflicts": summary.conflicts + conflicts}
    return RunSummary(**fields)


_SUMMARY_COUNTS = ("calls", "duration_calls", "output_calls", "output_sum", "ambiguous_output", "lost", "unclassified",
                   "conflicts")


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
