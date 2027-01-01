"""Audit the event links. Notes are not evidence of an action or an answer."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from typing import Any

from .. import ledger
from ..config.config import resolve_repo_slug
from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
from ..foundation.validators import validate_default_branch, validate_full_sha, validate_repo_path
from ..foundation.vocabulary import ARTIFACT_KEYS, AUDIT_FINDING_KINDS, GATE_LOOSENING_TOKENS, norm_token_text, scrub_public, trail_phase_filter_values
from .history import Histories, Row, history_rows
from .common import facade

_MESSAGES = {
    "unsettled_action": "The action was requested but no outcome was recorded.",
    "orphan_answer": "This answer has no matching question.",
    "missing_report": "The Build Card ended without an attempt report.",
    "missing_evidence": "The decision lacks a reason or supporting evidence.",
    "weak_evidence": "The decision cites no verifiable artifact.",
    "unclosed_escalation": "No later resolution was recorded for this escalation.",
    "gate_loosening": "Check that the owner authorized this relaxation of a gate.",
    "damaged_record": "An event record is damaged.",
}


def _ended() -> set[str]:
    db = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    if db is None:
        return set()
    with closing(db):
        return {r[0] for r in db.execute("SELECT id FROM tasks WHERE status IN ('done','archived','cancelled','failed')")}


# The owner decides everything else also without being asked, for example `harness approve`, `land` or a pause.
ANSWERS = frozenset({"question", "publication", "worker_question", "merge_only", "design", "review_rejected", "retry_limit",
                     "promise_change", "plan"})


def _orphan(event: ledger.Event, questions: dict[str, ledger.Event]) -> bool:
    data = event.data
    if not event.cause:
        return data["kind"] in ANSWERS and (data["kind"], data["option"]) != ("plan", "change_plan")
    q = questions.pop(event.cause, None)
    return not q or any(q.data[k] != data[k] for k in ("kind", "digest")) or not any(
        option["id"] == data["option"] for option in q.data["options"])


def _links(histories: Histories) -> dict[str, list[str]]:
    flags: dict[str, list[str]] = {}
    candidates = {}
    for events in histories.values():
        questions: dict[str, ledger.Event] = {}
        settled = {e.cause for e in events if e.type == "action.settled"}
        reported = {e.cause for e in events if e.type == "attempt.reported"}
        missing = {e.id for e in events if e.type == "attempt.started" and e.id not in reported}
        if missing:
            candidates.update({r["id"]: r["card_id"] for r in history_rows({events[0].stream: events}) if r["id"] in missing})
        for event in events:
            if event.type == "action.requested" and event.id not in settled:
                flags[event.id] = ["unsettled_action"]
            if event.type == "decision.asked":
                questions[event.id] = event
            if event.type == "decision.withdrawn":
                questions.pop(event.cause or "", None)
            if event.type == "decision.made" and _orphan(event, questions):
                flags[event.id] = ["orphan_answer"]
    if candidates:
        ended = _ended()
        flags.update({key: ["missing_report"] for key, card in candidates.items() if card in ended})
    return flags


_NON_ENACTING_DECISIONS = {"start", "spawn_design", "spawn_implement", "spawn_build", "spawn_verify",
                           "dismiss_rejection", "undo_rejection_dismissal"}
_ARCHIVES = {"archive_workstream": ("archived",), "close_change": ("superseded", "abandoned")}
_RESOLVED = {"pass", "merged", "resolved", "adopted", "continuous", "ready", "published", "superseded", "abandoned", "archived"}
_OPEN = {"blocked", "escalated", "needs_input", "reject", "inconclusive", "conflict", "proof_failed", "fail"}


def _number(evidence: Row) -> int | None:
    for obj in (evidence, evidence.get("gate")):
        if isinstance(obj, dict):
            for k in ("change_id", "pr_number"):
                value = obj.get(k)
                if type(value) is int and value > 0:
                    return value
                if isinstance(value, str) and re.fullmatch("[0-9]{1,18}", value.strip()) and int(value):
                    return int(value)
    return None


def _passed_target(row: Row, later: Row) -> bool:
    if later["result"] not in ("pass", "merged", "published") or row["repo_slug"] != later["repo_slug"]:
        return False
    ev, other = row["evidence"], later["evidence"]
    for target in (ev, other):
        if target.get("pr_number") is not None and (type(target["pr_number"]) is not int or target.get("branch")):
            return False
    if number := _number(ev):
        return number == _number(other)
    branch = ev.get("branch") or ev.get("change_id")
    if isinstance(branch, str) and branch:
        return not _number(other) and branch == (other.get("branch") or other.get("change_id")) and (
            not ev.get("base_branch") or not other.get("base_branch") or ev["base_branch"] == other["base_branch"])
    return bool(row["card_id"] and row["card_id"] == later["card_id"])


def _closes(row: Row, later: Row) -> bool:
    if later["type"] == "note.recorded" and row["type"] != "note.recorded":
        return False
    if row["type"] == later["type"] == "check.reported" and row["evidence"].get("round_id") == later["evidence"].get("round_id"):
        return False  # A passing lane is not a resolution of another lane's rejection.
    if row["result"] == "fail":
        return _passed_target(row, later)
    card, number, other = row["card_id"], _number(row["evidence"]), later["evidence"]
    if later["decision"] in _ARCHIVES:
        cards, changes = other.get("archived_card_ids"), other.get("change_ids")
        partial = later["result"] in ("error", "refused")
        if not partial and later["result"] not in _ARCHIVES[later["decision"]]:
            return False
        if isinstance(card, str) and card.strip() and isinstance(cards, list) and card in cards:
            return True
        if partial:
            return False
        return bool(number and (number == _number(other) or isinstance(changes, list)
                                and any(type(n) is int and number == n for n in changes)))
    return not card or card == later["card_id"] or number is not None and number == _number(other)


def phase_family(phase: str | None) -> str:
    return re.split(r"[-:_./ ]", (phase or "").strip().lower(), maxsplit=1)[0]


def _loosening(row: Row) -> list[str]:
    code, result, evidence = row["decision"].strip().lower(), (row["result"] or "").strip().lower(), row["evidence"]
    check = evidence.get("gate_loosening")
    if code == "mechanical_verify" and isinstance(check, dict) and (check.get("loosened") is False or result in ("fail", "pending")):
        evidence = {k: v for k, v in evidence.items() if k != "gate_loosening"}
    if (code in _NON_ENACTING_DECISIONS or result == "refused" or code == "verify_panel_consensus" and result == "reject"
            or code == "mechanical_verify" and result in ("fail", "pending")):
        keys = {norm_token_text(k) for k, v in evidence.items() if v and str(v).strip().lower() not in ("", "0", "false", "no", "off", "none", "null")}
        return [k for k in GATE_LOOSENING_TOKENS if norm_token_text(k) in keys]
    asserted = {k: v for k, v in evidence.items() if v is not None and v is not False}
    text = norm_token_text(f"{code} {row['why']} {result} {json.dumps(asserted)}")
    return [k for k in GATE_LOOSENING_TOKENS if norm_token_text(k) in text]


def _evidence(row: Row, family: str) -> Iterable[tuple[str, Row, Row]]:
    code, ev = row["decision"], row["evidence"]
    if code not in ("bootstrap_verify", "harness_migrate", "skill_eval"):
        gaps = [] if str(row["why"] or "").strip() else ["blank why"]
        present = {k for k, v in ev.items() if v not in (None, "", [], {})}
        if not present:
            gaps.append("empty evidence")
        if gaps:
            yield "missing_evidence", row, {"gaps": gaps}
        if (family in ("verify", "escape", "retro", "merge", "publish") or "override" in code.lower()
                or "countersign" in code.lower()) and not present.intersection(ARTIFACT_KEYS):
            yield "weak_evidence", row, {}


def _unclosed(row: Row, family: str, later: list[Row]) -> bool:
    result = row["result"]
    if result in _RESOLVED or row["decision"] in _ARCHIVES and result in ("error", "refused"):
        later.append(row)
        return False
    escape = row["type"] == "request.accepted" and row["evidence"].get("escaped_from")
    return bool(result in _OPEN or family == "escape" and row["type"] in ("note.recorded", "observation.recorded")
                or escape) and not any(_closes(row, r) for r in later)


def _rejected_panel(event: ledger.Event, by_id: dict[str, ledger.Event]) -> str | None:
    if event.type == "check.reported" and event.data["verdict"] == "reject":
        opened = by_id[event.cause or ""]
        if opened.data.get("panel_id"):
            return opened.id
    return None


def _gaps(rows: list[Row], by_id: dict[str, ledger.Event]) -> Iterable[tuple[str, Row, Row]]:
    """Audit newest first, before filtering: a landing can resolve an earlier review on another Card."""
    resolutions: dict[str, list[Row]] = {}
    rejected: set[str] = set()
    for row in rows:
        code = row["decision"] or ""
        if not code or row["is_superseded"] or code == "note.recorded" or is_non_enacting_kind(code, row["evidence"]):
            continue
        family = phase_family(row["phase"])
        report = row["type"] in ("note.recorded", "observation.recorded") and code != "observation.recorded"
        if report:
            yield from _evidence(row, family)
        elif code == "publish_change" and row["result"] == "published" and (
                not _number(row["evidence"]) or not row["evidence"].get("head_sha")):
            yield "weak_evidence", row, {}
            continue
        normalized = dict(row, result=(row["result"] or "").strip().lower())
        event = by_id[row["id"]]
        if _unclosed(normalized, family, resolutions.setdefault(event.stream, [])):
            panel = _rejected_panel(event, by_id)
            if panel and panel in rejected:
                continue
            if panel:
                rejected.add(panel)
            yield "unclosed_escalation", row, {}
        if report or code in ("mechanical_verify", "land_change", "publish_change"):
            if tokens := _loosening(row):
                yield "gate_loosening", row, {"tokens": tokens}


def event_flags(histories: Histories) -> dict[str, list[str]]:
    flags = _links(histories)
    by_id = {e.id: e for events in histories.values() for e in events}
    for kind, row, _ in _gaps(history_rows(histories), by_id):
        flags.setdefault(row["id"], []).append(kind)
    return flags


def audit_trail_evidence(*, workstream: str | None = None, repo: str | None = None,
                         phase: str | None = None, card_id: str | None = None) -> Row:
    filters = dict(workstream=workstream, repo=repo, phase=phase, card_id=card_id)
    counts = dict.fromkeys(AUDIT_FINDING_KINDS, 0)
    try:
        histories = {workstream: ledger.read(workstream)} if workstream else ledger.histories(tuple(ledger.TYPES))
        flags = _links(histories)
        details = {}
        all_rows = history_rows(histories)
        by_id = {e.id: e for events in histories.values() for e in events}
        for kind, row, detail in _gaps(all_rows, by_id):
            if kind == "gate_loosening" and row["type"] == "action.settled":
                request = by_id.get(by_id[row["id"]].cause or "")
                if request and request.type == "action.requested" and request.data["kind"] == "land":
                    answer = by_id.get(request.cause or "")
                    detail["actor"] = answer.actor if answer and answer.type == "decision.made" else request.actor
            flags.setdefault(row["id"], []).append(kind)
            details[row["id"], kind] = detail
        phases = trail_phase_filter_values(phase) if phase else ()
        rows = [r for r in all_rows if (not repo or r["repo_slug"] in (repo, resolve_repo_slug(repo)))
                and (not phases or r["phase"] in phases) and (not card_id or card_id == r["card_id"])]
    except (ledger.LedgerUnavailable, ValueError, KeyError, TypeError, sqlite3.Error, OSError):
        counts["damaged_record"] = 1
        message = _MESSAGES["damaged_record"]
        return dict(ok=False, clean=False, error=message, filters=scrub_public(filters), counts=counts, inspected=0,
                    active_inspected=0, findings=[dict(kind="damaged_record", decision_id=None, message=message)])
    fields = ("ts", "workstream", "repo_slug", "phase", "card_id", "actor", "decision", "result")
    findings = []
    for row in rows:
        for kind in flags.get(row["id"], ()):
            counts[kind] += 1
            detail = details.get((row["id"], kind), {})
            findings.append(dict({k: row[k] for k in fields}, decision_id=row["id"], kind=kind, message=_MESSAGES[kind], **detail))
    return dict(ok=True, clean=not findings, inspected=len(rows), active_inspected=sum(not r["is_superseded"] for r in rows),
                filters=scrub_public(filters), findings=findings, counts=counts)


def is_non_enacting_kind(decision: Any, evidence: Any) -> bool:
    kind = evidence.get("decision_kind") if isinstance(evidence, Mapping) else None
    return kind in ("note", "correction") and str(decision or "").strip().lower() == kind


def wanted_workstreams(workstreams: Iterable[Any]) -> list[str]:
    return sorted({t for t in workstreams if isinstance(t, str) and t})


def evidence_object(raw: Any) -> Row | None:
    try:
        value = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


_PR_URL_RE = re.compile(r"\Ahttps://[a-z0-9.:-]+/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+?)/(?:pull|-/merge_requests)/([0-9]{1,18})(?![0-9])")


def merged_prs_from_trail(workstreams: Iterable[str], *, card_prs_by_workstream: Mapping[str, Iterable[tuple[str, int]]] | None = None,
                          repo_aliases: Mapping[str, str] | None = None) -> dict[str, list[Row]]:
    wanted = wanted_workstreams(workstreams)
    if not wanted:
        return {}
    rows = facade().landings(complete=True)
    if not rows and ledger.latest_id() is None:
        return {}
    aliases = {k.lower(): v for k, v in (repo_aliases or {}).items()}
    cards = {w: _card_keys((card_prs_by_workstream or {}).get(w, ())) for w in wanted}
    out: dict[str, dict[tuple[Any, ...], Row]] = {w: {} for w in wanted}
    for row in rows:
        if row["result"] != "merged" or not (entry := _merged_entry(row, aliases)):
            continue
        repo = (entry["repo"] or "").lower()
        number = entry["number"]
        slug = str(row["repo_slug"] or "").lower()
        match = repo or aliases.get(slug, slug).lower()
        key = (number is None, repo, number, entry.get("change_id"), entry.get("head_sha"), entry.get("base_branch"))
        for name in wanted:
            if name == row["workstream"] or (match, number) in cards[name]:
                out[name].setdefault(key, entry)
    return {w: _ordered_changes(entries) for w, entries in out.items()}


def _card_keys(cards: Iterable[tuple[str, int]]) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for item in cards:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str) and type(item[1]) is int:
            repo, number = item[0].strip().lower(), item[1]
            if repo and number > 0:
                keys.update(((repo, number), (repo.replace("/", "-"), number)))
    return keys


def _merged_entry(row: Row, aliases: Mapping[str, str]) -> Row | None:
    ev = row["evidence"]
    number = ev.get("change_id")
    if isinstance(number, str):
        try:
            return dict(repo=validate_repo_path(ev.get("repo")), ts=row["ts"], number=None,
                        change_id=validate_default_branch(number), head_sha=validate_full_sha(ev.get("head_sha")).lower(),
                        base_branch=validate_default_branch(ev.get("base_branch")))
        except (ValueError, TypeError):
            return None
    if type(number) is not int or number < 1:
        return None
    slug = str(row["repo_slug"] or "").strip()
    candidate = ev.get("repo") or aliases.get(slug.lower(), slug)
    if "/" not in str(candidate) and (url := _PR_URL_RE.match(str(ev.get("url")))) and int(url[2]) == number:
        candidate = aliases.get(url[1].lower(), url[1])
    try:
        repo: str | None = validate_repo_path(candidate)
    except (ValueError, TypeError):
        repo = None
    return dict(repo=repo, ts=row["ts"], number=number)


def _ordered_changes(entries: dict[tuple[Any, ...], Row]) -> list[Row]:
    known = {e["number"] for e in entries.values() if e["repo"]}
    return [e for _, e in sorted(entries.items()) if e["repo"] or e["number"] not in known]


def published_changes_from_trail(workstreams: Iterable[str]) -> dict[str, list[Row]]:
    wanted = wanted_workstreams(workstreams)
    out: dict[str, dict[tuple[str, str, str], Row]] = {w: {} for w in wanted}
    for row in facade()._publications(complete=True):
        ev = row["evidence"]
        number = ev.get("change_id")
        if type(number) is not int or number < 1:
            continue
        try:
            repo = validate_repo_path(ev.get("repo"))
            branch = validate_default_branch(ev.get("branch"))
            head = validate_full_sha(ev.get("head_sha")).lower()
        except (ValueError, TypeError):
            continue
        try:
            base: str | None = validate_default_branch(ev.get("base_branch"))
        except (TypeError, ValueError):
            base = None
        url = ev.get("url")
        match = _PR_URL_RE.match(url) if isinstance(url, str) else None
        entry = dict(repo=repo, branch=branch, head_sha=head, change_id=number, base_branch=base,
                     url=url if match and int(match.group(2)) == number else None)
        for name in [row["workstream"]] if row["workstream"] else wanted:
            if name in out:
                out[name].setdefault((repo.lower(), branch, head), entry)
    return {w: list(entries.values()) for w, entries in out.items()}
