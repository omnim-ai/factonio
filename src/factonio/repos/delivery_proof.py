"""Keeps in the Trail what each merged release of a registration contains, while Git still has the commits (shell over
`verification.delivery_history`). It runs before a merge on either target is itself kept, as a ``land_change`` row or a merged
gate snapshot: when it fails (``sqlite3.Error``, ``OSError``) that merge stays unrecorded too, so the next look does both."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..trail import read_gate_snapshots_for_targets
from ..trail.reserved_rows import record_containment, registration_rows
from ..verification.delivery_history import History, change_key, counts_for, history_of, landed_in, proof_evidence, published_in
from .publish_remote import contained_commits, present_commits

Row = Mapping[str, Any]


def retain_landing(entry: Row, evidence: Row) -> None:
    """Before a ``land_change`` row with ``evidence`` says merged."""
    rows = registration_rows(str(entry["slug"]))
    _retain(entry, history_of(rows, _stored_gates(entry, rows), evidence))


def retain_read(entry: Row, snapshot: Row) -> bool:
    """Before the ``snapshot`` of a merged Change is kept; whether that is a Change some Workstream delivers through a fork."""
    if not entry.get("integration_repo"):
        return False
    rows, key = registration_rows(str(entry["slug"])), change_key(snapshot)
    if not any(ev.get("target") and change_key(ev) == key for ev in published_in(rows)):
        return False
    others = [s for s in _stored_gates(entry, rows) if change_key(s) != key]
    _retain(entry, history_of(rows, [*others, snapshot]))
    return True


def _stored_gates(entry: Row, rows: Sequence[Row]) -> list[dict[str, Any]]:
    """The snapshots of the Changes that Factonio did not land itself."""
    done = {change_key(ev) for ev in landed_in(rows)}
    return read_gate_snapshots_for_targets(
        {"repo_slug": entry["slug"], **{k: ev.get(k) for k in ("change_id", "target", "target_repo")}}
        for ev in published_in(rows) if ev.get("target") and change_key(ev) not in done)


def _retain(entry: Row, history: History) -> None:
    left = history.unproven() if history.releases else []
    if not left:
        return
    here = present_commits(entry, {m.commit for m in left})
    found = contained_commits(entry, frozenset(r.head for r in history.releases), here)
    left = [m for m in left if m.commit in found]
    for release in history.releases:
        if not left:
            return
        inside = contained_commits(entry, release.head, {m.commit for m in left})
        kept = [m for m in left if m.commit in inside]
        if kept:
            record_containment(str(entry["slug"]), proof_evidence(release, kept),
                               f"Release {release.change_id} of {release.source_branch} contains {len(kept)} merge(s) of the fork")
        left = [m for m in left if m not in kept or not counts_for(release, m)]
