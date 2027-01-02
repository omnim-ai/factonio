"""Append notes and present the event history to the CLI and dashboard."""

from __future__ import annotations

import copy
import hashlib
import re
import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .. import ledger
from ..config.config import resolve_repo_slug
from ..config.config.settings import digest_matches, private_digest
from ..foundation.private_text import for_record
from ..foundation.validators import decision_request_fingerprint, normalize_repo, validate_idempotency_key
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
    MECHANICAL_VERIFY_DECISIONS, MERGE_ONLY_REQUEST, TRAIL_SIGNALS, WORKSTREAM_BOARD_DECISION,
    contains_holdout_reference, json_value, trail_phase_filter_values,
)
from ..ledger.plans import origin_of
from .audit import (event_flags, merged_prs_from_trail as merged_prs_from_trail,
                    published_changes_from_trail as published_changes_from_trail, wanted_workstreams)
from .history import SAID, Histories, Row, history_rows
from ..foundation.validators import is_full_sha
from .live_progress import gate_target, public_gate, repo_key
from .common import facade

DEFAULT_LIMIT = 100
MAX_LIMIT = 1000


def clamp_limit(limit: Any) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, value))


logger = logging.getLogger("factonio.trail")
MAX_QUERY_CHARS = 200
RESERVED_SYSTEM_DECISIONS = frozenset({
    *ledger.TYPES, *MECHANICAL_VERIFY_DECISIONS, "phase_3a", "spawn_verify", "verify_panel", "verify_panel_consensus",
    "land_change", "publish_change", "change_gate", "restack_change", "rebase_change", "close_change",
    "merge_pr", "publish_pr", "pr_gate", "restack_pr", "close_pr", "harness_approval", "update_specialist_policy",
    "pause_workstream", "resume_workstream", "close_workstream", "archive_workstream", "start_workstream",
    "escaped_regression", "spawn_implement", "spawn_build", "spawn_design", "skip_design", "spawn_arena",
    "spawn_arena_judge", "evaluate_arena", "harness_audit", "harness_migrate", "bootstrap_verify", "update_repo",
    "issue_intake_triage", "issue_intake_verify_fix", "skill_eval", "spawn_assessment", "role_drift",
    "intervention_request", "blocker_recheck", WORKSTREAM_BOARD_DECISION, "decision_host_probe",
    "decision_host_reservation", "decision_host_choice", "decision_host_continuation", MERGE_ONLY_REQUEST,
})


def validate_user_decision(decision: str) -> str:
    if not isinstance(decision, str) or not decision.strip():
        raise ValueError("decision must be a non-empty string")
    if decision.strip().lower() in RESERVED_SYSTEM_DECISIONS:
        raise ValueError(f"decision {decision.strip()!r} is reserved for Factonio's own system transitions")
    return decision


class IdempotencyConflictError(ValueError):
    """The key belongs to a different request."""


class DecisionNotFoundError(LookupError, ValueError):
    """The note being corrected does not exist in this stream."""


def note_key_used(digest: str) -> bool:
    return ledger.key_used("note:" + digest)


def new_decision_id() -> str:
    return f"d_{uuid.uuid4().hex[:12]}"


WrittenListener = Callable[[Row], None]
_WRITTEN_LISTENERS: list[WrittenListener] = []


def add_written_listener(listener: WrittenListener) -> None:
    if listener not in _WRITTEN_LISTENERS:
        _WRITTEN_LISTENERS.append(listener)


def notify_written(row: Mapping[str, Any]) -> None:
    for listener in tuple(_WRITTEN_LISTENERS):
        try:
            listener(copy.deepcopy(dict(row)))
        except Exception:
            logger.debug("A history listener failed", exc_info=True)


Lookup = Callable[[list[Row]], str | None]


def _target(events: list[ledger.Event], kind: str, decision: str, card_id: str | None,
            sup: str | None, existing: Lookup | None, chain: Lookup | None) -> tuple[str | None, Row | None]:
    if chain or existing:
        rows = [r for r in history_rows({"stream": events}) if r["type"] == "observation.recorded"]
        if existing and (old := existing(rows)):
            return None, next(r for r in rows if r["id"] == old)
        if chain:
            sup = chain([r for r in rows if r["decision"] == decision and r["card_id"] == card_id and not r["is_superseded"]])
    if sup:
        target = next((e for e in events if e.id == sup), None)
        if not target:
            raise DecisionNotFoundError("supersedes_id does not reference an existing note in this history")
        if target.type != kind or kind == "observation.recorded" and target.data.get("code") != decision:
            raise ValueError("Only notes can be corrected; system events are reserved.")
    return sup, None


def _validate(decision: str, reject_reserved: bool, evidence: Any, workstream: str | None, repo: str,
              row_id: str | None) -> str:
    if row_id is not None and (not isinstance(row_id, str) or not re.fullmatch("e_[0-9a-f]{12}", row_id)):
        raise ValueError("row_id must be an event id")
    if not isinstance(decision, str) or not decision.strip():
        raise ValueError("decision must be a non-empty string")
    if reject_reserved:
        validate_user_decision(decision)
    if evidence is not None and not isinstance(evidence, Mapping):
        raise ValueError("evidence must be a JSON object")
    if contains_holdout_reference(workstream or repo):
        raise ValueError("Invalid history name.")
    if workstream:
        return workstream
    if "/" in repo:
        repo = normalize_repo(repo)[1]
    return f"repo:{repo}" if repo else "factory"


def _recorded_evidence(decision: str, evidence: Row) -> Row:
    if decision == "role_drift" and isinstance(evidence.get("checkouts"), list):
        return dict(evidence, checkouts=[_checkout_reference(c) for c in evidence["checkouts"]])
    return evidence


def _checkout_reference(checkout: Any) -> Row:
    """Allow a re-check against listed worktrees without retaining the host path."""
    item = dict(checkout) if isinstance(checkout, Mapping) else {}
    path = item.pop("path", None)
    item["checkout_id"] = hashlib.sha256(path.encode()).hexdigest() if isinstance(path, str) else None
    return item


def _prior_note(events: list[ledger.Event], key: str, key_mark: str) -> ledger.Event | None:
    # A replaced home key must not turn a replay into a new submission.
    encodings = {"note:" + private_digest(key), "note:" + hashlib.sha256(key.encode()).hexdigest()}
    for event in events:
        if not event.key or not event.key.startswith("note:"):
            continue
        if event.data.get("note_key_mark", key_mark) != key_mark:
            raise IdempotencyConflictError("Cannot verify earlier note keys. Restore the original digest key.")
        if event.key in encodings:
            return event
    return None


def log_decision_once(decision: str, *, workstream: str | None = None, repo_slug: str | None = None,
                      actor: str | None = None, why: str | None = None, evidence: Mapping[str, Any] | None = None,
                      phase: str | None = None, card_id: str | None = None, result: str | None = None,
                      supersedes_id: str | None = None, idempotency_key: str | None = None,
                      reject_reserved: bool = False, existing: Callable[[list[Row]], str | None] | None = None,
                      chain: Callable[[list[Row]], str | None] | None = None, request_evidence: Mapping[str, Any] | None = None,
                      late: Callable[[], Mapping[str, Any]] | None = None, row_id: str | None = None) -> tuple[Row, str]:
    repo = resolve_repo_slug(repo_slug)
    stream = _validate(decision, reject_reserved, evidence, workstream, repo, row_id)
    decision = decision.strip()
    observation = decision in RESERVED_SYSTEM_DECISIONS or decision == "verification_fix"  # the one a guard reads
    kind = "observation.recorded" if observation else "note.recorded"
    who = "owner" if actor in ("cli", "human", "owner") else actor if actor in ("system", "orchestrator") else "worker"
    key = None
    if idempotency_key is not None:
        key = validate_idempotency_key(idempotency_key)
        asked: dict[str, Any] = dict(decision=decision, actor=str(actor or who), phase=phase, why=why, workstream=workstream, repo_slug=repo,
                                     card_id=card_id, result=result, supersedes_id=supersedes_id,
                                     evidence=dict(evidence or {}) if request_evidence is None else dict(request_evidence))
    status = "written"
    found: Row = {}

    def build(events: list[ledger.Event]) -> list[ledger.New]:
        nonlocal status, found
        key_mark = private_digest("note key") if key else ""
        if key and (prior := _prior_note(events, key, key_mark)):
            if not digest_matches(prior.data.get("request_hash"), asked, plain=decision_request_fingerprint(**asked)):
                raise IdempotencyConflictError("idempotency_key was already used for a different request.")
            status = "replayed"
            found = next(r for r in history_rows({stream: events}) if r["id"] == prior.id)
            return []
        sup, old = _target(events, kind, decision, card_id, supersedes_id, existing, chain)
        if old:
            status, found = "existing", old
            return []
        fields = late() if late else {}
        data: Row = dict(code=decision, repo=fields.get("repo_slug", repo), phase=phase, card_id=card_id, text=why or "",
                    result=result, evidence=fields.get("evidence", dict(evidence or {})), correction=bool(sup))
        data["evidence"] = json_value(_recorded_evidence(decision, data["evidence"]))
        if observation:
            data["kind"] = decision if decision in SAID else "transition"
        if key:
            data["note_key_mark"] = key_mark
            data["request_hash"] = private_digest(asked)
        if decision == "intervention_request":
            data["request_mark"] = private_digest(data["evidence"])
        return [ledger.New(kind, str(who), data, cause=sup, key="note:" + private_digest(key) if key else None, identity=row_id)]

    written = _append_note(stream, workstream, build)
    if written:
        found = history_rows({stream: written})[0]
        notify_written(found)
    return found, status


def _append_note(stream: str, workstream: str | None,
                 build: Callable[[list[ledger.Event]], list[ledger.New]]) -> list[ledger.Event]:
    try:
        return ledger.append(stream, build)
    except ledger.LedgerUnavailable as exc:
        exc.workstream = workstream
        raise
    except ledger.KeyReused as exc:
        raise IdempotencyConflictError("idempotency_key was already used for a different request.") from exc


def log_decision_idempotent(decision: str, **kwargs: Any) -> tuple[Row, bool]:
    row, status = log_decision_once(decision, **kwargs)
    return row, status == "replayed"


def log_decision(decision: str, **kwargs: Any) -> Row:
    return log_decision_once(decision, **kwargs)[0]


def log_decision_superseding(decision: str, **kwargs: Any) -> Row:
    return log_decision_once(decision, **kwargs)[0]


def record_transition(decision: str, **kwargs: Any) -> Row | None:
    try:
        return log_decision(decision, **kwargs)
    except (ValueError, ledger.LedgerUnavailable, OSError):
        logger.warning("Could not record an observation", exc_info=True)
        return None


def _matches(needle: str, value: Any) -> bool:
    if isinstance(value, dict):
        return any(_matches(needle, k) or _matches(needle, v) for k, v in value.items())
    if isinstance(value, list):
        return any(_matches(needle, v) for v in value)
    return value is not None and needle in str(value).casefold()


def _routine(row: Row) -> bool:
    return (row["decision"] in ("change_gate", "bootstrap_verify") and row["actor"] != "owner" and not row["supersedes_id"]
            and row["phase"] not in ("escape", "retro")
            and row["result"] not in ("proof_failed", "product_regression", "error", "refused", "escalated"))


def _rows(*, workstream: str | None = None, repo: str | None = None, phase: str | None = None,
          actor: str | None = None, card_id: str | None = None, q: str | None = None, signal: str | None = None,
          include_superseded: bool | None = None, since: str | None = None, extra_workstream_names: dict[str, str] | None = None) -> list[Row]:
    if signal is not None and signal not in TRAIL_SIGNALS:
        raise ValueError("Unknown signal")
    if q is not None and (not isinstance(q, str) or len(q) > MAX_QUERY_CHARS):
        raise ValueError(f"q must be at most {MAX_QUERY_CHARS} characters")
    if actor is not None and not isinstance(actor, str) or include_superseded is not None and not isinstance(include_superseded, bool):
        raise ValueError("Invalid actor or include_superseded filter")
    needle = (q or "").strip().casefold()
    histories = {workstream: ledger.read(workstream)} if workstream else ledger.histories(tuple(ledger.TYPES))
    flags = event_flags(histories) if signal == "attention" else {}
    phases = trail_phase_filter_values(phase) if phase else ()
    scope = dict(card_id=card_id, actor="owner" if actor == "human" else actor)
    names = {k: v for k, v in extra_workstream_names.items() if isinstance(k, str) and isinstance(v, str)
             and not contains_holdout_reference(v)} if isinstance(extra_workstream_names, dict) else {}
    names.update({stream: for_record(origin.data["title"]) for stream, events in histories.items()
                  if (origin := origin_of(events))})
    repos = {repo, resolve_repo_slug(repo)} if repo else set()
    out = []
    for row in history_rows(histories):
        if phases and row["phase"] not in phases or repos and row["repo_slug"] not in repos or any(v and row[k] != v for k, v in scope.items()):
            continue
        if include_superseded is False and row["is_superseded"] or since and row["ts"] < since:
            continue
        if signal in ("key", "attention") and _routine(row):
            continue
        if signal == "attention" and row["id"] not in flags and row["phase"] not in ("escape", "watchdog") and row["result"] not in (
                "reject", "blocked", "escalated", "needs_input", "inconclusive", "conflict", "proof_failed", "refused", "error",
                "stalled", "dead_worker", "stop_the_line", "product_regression", "changes_requested", "fix_incomplete", "fail"):
            continue
        if needle and not any(_matches(needle, row[k]) for k in ("workstream", "repo_slug", "phase", "card_id", "actor", "decision",
                                                               "label", "why", "result", "evidence")) and not _matches(
                needle, names.get(row["workstream"])):
            continue
        out.append(row)
    return out


def query_decisions(*, limit: int = DEFAULT_LIMIT, **filters: Any) -> list[Row]:
    return _rows(**filters)[:clamp_limit(limit)]


def query_decisions_by_name(decision: str, **filters: Any) -> list[Row]:
    if not isinstance(decision, str) or not decision.strip():
        raise ValueError("decision must be a non-empty string")
    return [r for r in _rows(**filters) if r["decision"] == decision]


def query_decisions_safe(*, query_fn: Callable[..., list[Row]] | None = None, **filters: Any) -> list[Row] | None:
    try:
        return (query_fn or query_decisions)(**filters)
    except (ValueError, ledger.LedgerUnavailable, OSError):
        return None


def query_decisions_by_name_safe(decision: str, **filters: Any) -> list[Row] | None:
    try:
        return query_decisions_by_name(decision, **filters)
    except (ValueError, ledger.LedgerUnavailable, OSError):
        return None


def query_decisions_in_append_order(decisions: tuple[str, ...], *, workstream: str | None) -> list[Row]:
    return [r for r in reversed(_rows(workstream=workstream)) if r["decision"] in decisions and r["type"] != "note.recorded"]


def get_decision(decision_id: str) -> Row | None:
    return next((r for r in history_rows(ledger.containing(decision_id)) if r["id"] == decision_id), None)


def _summary(rows: list[Row]) -> Row:
    superseded = sum(r["is_superseded"] for r in rows)
    counts = {"by_" + k: dict(Counter(r[k] or "unknown" for r in rows)) for k in ("actor", "workstream", "phase")}
    return dict(counts, total=len(rows), active=len(rows)-superseded, superseded=superseded, latest_ts=max((r["ts"] for r in rows), default=None))


def summarize_trail(**filters: Any) -> Row:
    return _summary(_rows(**filters))


def trail_payload(*, limit: int = DEFAULT_LIMIT, **filters: Any) -> Row:
    rows = _rows(**filters)
    scope = {k: filters.get(k) for k in ("workstream", "repo", "phase", "card_id")}
    scope.update({k: filters[k] for k in ("actor", "q", "signal", "include_superseded") if filters.get(k) is not None})
    scope["limit"] = clamp_limit(limit)
    return dict(decisions=rows[:scope["limit"]], summary=_summary(rows), filters=for_record(scope))


def _origins(workstreams: Iterable[str]) -> dict[str, Row]:
    wanted = set(workstreams)
    return {name: origin.data for name, events in ledger.histories("request.accepted").items()
            if name in wanted and (origin := origin_of(events))}


def workstream_modes_from_trail(workstreams: Iterable[str]) -> dict[str, Row]:
    return {n: dict(mode=d["mode"], read_only=bool(d.get("read_only")) or d["mode"] == "investigate")
            for n, d in _origins(workstreams).items() if d.get("mode")}


def workstream_repos_from_trail(workstreams: Iterable[str]) -> dict[str, str]:
    return {n: for_record(d["repo"]) for n, d in _origins(workstreams).items() if d.get("repo")}


def governing_decisions_from_trail(workstreams: Iterable[str]) -> dict[str, list[Row] | None]:
    from ..ledger.reviews import review_rows
    wanted = wanted_workstreams(workstreams)
    try:
        rows = [r for r in facade()._publications(complete=True) if r["workstream"] in wanted]
        rows.extend(review_rows(specialists=False, streams=wanted, receipts=rows))
        rows.extend(r for r in facade().landings(complete=True) if r["workstream"] in wanted)
    except ledger.LedgerUnavailable:
        return dict.fromkeys(wanted)
    out: dict[str, list[Row]] = {t: [] for t in wanted}
    for row in sorted(rows, key=lambda r: r["ts"], reverse=True):
        if row["workstream"] in out:
            out[row["workstream"]].append(for_record(row))
    return dict(out)


def _fast_receipts(events: list[ledger.Event]) -> dict[tuple[Any, ...], set[tuple[str, str]]]:
    done = {e.cause for e in events if e.type == "action.settled" and e.data.get("outcome") == "done"}
    sent = {e.cause for e in events if e.id in done and e.data.get("kind") == "review_cards"}
    pins: dict[tuple[Any, ...], set[tuple[str, str]]] = {}
    for e in events:
        d = e.data
        if e.id not in sent or e.type != "round.opened" or d.get("blackbox_mode") != BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY:
            continue
        key = (repo_key(d.get("slug")), gate_target(d))
        receipt, head = d.get("mechanical_verify_decision_id"), d.get("head_sha")
        if isinstance(receipt, str) and receipt:
            pins.setdefault(key, set()).add(("id", receipt))
        elif receipt is None and isinstance(head, str) and is_full_sha(head) and head.lower() == str(d.get("head")).lower():
            pins.setdefault(key, set()).add(("sha", head.lower()))
    return pins


def check_summaries(workstreams: Iterable[str], *, histories: Histories,
                    keep: Callable[[str, Mapping[str, Any], Any], bool] | None = None) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = {}
    for name in wanted_workstreams(workstreams):
        if contains_holdout_reference(name):
            continue
        events = histories.get(name, [])
        fast = _fast_receipts(events)
        seen = set()
        out[name] = []
        for run in reversed(facade()._check_runs(events)):
            row = facade()._check_summary(run)
            ev = row["evidence"]
            key = (repo_key(row["repo_slug"]), gate_target(ev))
            if not keep and key in seen:
                continue
            gate = public_gate(row, ev)
            if not gate or keep and not keep(name, ev, row["ts"]):
                continue
            seen.add(key)
            pins = fast.get(key, set())
            if gate[1]["status"] == "pass" and (("id", row["id"]) in pins or ("sha", ev["head_sha"].lower()) in pins):
                gate[1]["blackbox_mode"] = BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY
            out[name].append(gate[1])
        if keep:
            out[name].reverse()
    return out
