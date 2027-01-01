"""One read of landings. A request, a queued merge and a branch cleanup are not proof of landing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from . import Event, New, PREVIOUS, attempts, histories

Row = dict[str, Any]
PriorLand = tuple[Event, Row | None]


@dataclass(frozen=True)
class Delivery:
    units: dict[str | None, Row | None]
    required: tuple[str, ...]
    waiting: bool
    changes: tuple[Row, ...] = ()
    duplicates: tuple[Row, ...] = ()


def cleanup_request(request: Event, result: Row) -> New | None:
    """Only a landing we performed can authorize releasing a branch."""
    if request.data["kind"] != "land" or result.get("external"):
        return None
    return New("action.requested", "system", {"kind": "finish_land", "slug": request.data["slug"]}, cause=PREVIOUS)


def previous(d: Row) -> PriorLand | None:
    """An exact command can resume a lost reply even after cleanup deleted the branch."""
    if not d["expected"]:
        return None
    for events in histories("action.requested").values():
        for request, end in attempts(events, "land"):
            old = request.data
            if not all(old.get(k) == d[k] for k in ("target", "change_id", "expected")):
                continue
            if any(d[k] and d[k] != old.get(k) for k in ("branch", "base", "workstream", "card_id")):
                continue
            if end is None:
                return request, None
            if end.data["outcome"] == "done" and end.data["result"].get("merged"):
                pending = next((job for job, done in attempts(events, "finish_land") if job.cause == end.id and not done), None)
                return pending or request, {**end.data["result"], **_cleanup(events).get(end.id, {})}
    return None


def _cleanup(events: list[Event], progress: dict[str, Event] | None = None) -> dict[str, Row]:
    """Show a pending release's latest warning in history, never replay it over completed cleanup."""
    results = {}
    for job, end in attempts(events, "finish_land"):
        if end:
            results[str(job.cause)] = end.data.get("result", {})
        elif progress and job.id in progress:
            results[str(job.cause)] = progress[job.id].data["progress"]
    return results


def _row(d: Row, event: Event, evidence: Row, status: str) -> Row:
    cid = evidence.get("change_id")
    label = f"Change {cid}" if isinstance(cid, str) else f"Change #{cid}"
    why = evidence.get("error") or f"{label} {status}"
    if evidence.get("is_stacked") and status == "refused" and not evidence.get("allow_stacked_merge"):
        why = f"Refused stacked {label} on {evidence.get('base_branch')!r}: merge the stack bottom-up and restack"
    if evidence.get("external"):
        why = f"{label} was already merged {'into the target branch' if isinstance(cid, str) else 'on the forge'}."
    if evidence.get("absorbed"):
        why = f"{label} absorbed: delivered by Change #{evidence['parent_change_id']}'s landing"
    return {"decision": "land_change", "id": event.id, "ts": event.at, "seq": event.seq,
            "actor": "system" if evidence.get("external") else d["surface"], "repo_slug": d["slug"],
            "workstream": d["workstream"], "phase": "merge", "card_id": d["card_id"],
            "result": status, "why": why, "is_superseded": False, "supersedes_id": None,
            "evidence_readable": True, "evidence": evidence}


def landings(repos: Iterable[str] | None = None, *, complete: bool = False) -> list[Row]:
    return landing_rows(histories("action.requested").values(), repos, complete=complete)


def landing_rows(streams: Iterable[list[Event]], repos: Iterable[str] | None = None, *, complete: bool = False) -> list[Row]:
    rows = []
    for events in streams:
        progress = {e.cause: e for e in events if e.type == "observation.recorded" and e.cause and e.data["kind"] == "waiting"}
        cleanup = _cleanup(events, progress)
        for request, end in attempts(events, "land"):
            d = request.data
            if repos is not None and d["slug"] not in repos:
                continue
            event = end or progress.get(request.id)
            if not event:
                continue
            evidence = dict(event.data["result" if end else "progress"])
            merged = end and end.data["outcome"] == "done" and evidence.get("merged") is True
            if complete and not merged:
                continue
            evidence.update(cleanup.get(event.id, {}))
            evidence.pop("gate", None)
            row_error = evidence.pop("error", None)
            evidence.update(evidence.pop("specialist_evidence", {}))
            status = "merged" if merged else "refused" if end else "queued" if evidence.get("queued") else "unconfirmed"
            row = _row(d, event, evidence, status)
            if row_error and not evidence.get("is_stacked") and not merged:
                row["why"] = row_error
            rows.append(row)
        for e in events:
            if e.type == "observation.recorded" and e.data["kind"] == "absorbed" and (repos is None or e.data["slug"] in repos):
                rows.append(_row(e.data, e, e.data["evidence"], "merged"))
    return sorted(rows, key=lambda row: row["seq"], reverse=True)
