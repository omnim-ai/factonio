"""Keeps in the Trail what each merged release of a registration contains, while Git still has the commits (shell over
`verification.delivery_history`). Both context managers do so before their body keeps the merge itself, as a ``land_change`` row
or a merged gate snapshot: when that fails (``sqlite3.Error``, ``OSError``) the merge stays unrecorded too, so the next look does
both."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Mapping, Sequence

from ..trail import read_gate_snapshots_for_targets
from ..trail.reserved_rows import deliveries_held, record_containment, registration_rows
from ..verification.delivery_history import History, change_key, counts_for, history_of, landed_in, proof_evidence, published_in
from .publish_remote import contained_commits, present_commits

Row = Mapping[str, Any]


@contextmanager
def retain_landing(entry: Row, evidence: Row) -> Iterator[None]:
    """Around the ``land_change`` row with ``evidence`` that says merged."""
    with deliveries_held():
        rows = registration_rows(str(entry["slug"]))
        _retain(entry, history_of(rows, _stored_gates(entry, rows), evidence))
        yield


@contextmanager
def retain_read(entry: Row, snapshot: Row) -> Iterator[None]:
    """Around the write of the ``snapshot`` of a merged Change. Nothing for one that no Workstream delivers through a fork."""
    key = change_key(snapshot)
    if not entry.get("integration_repo") or not any(
            ev.get("target") and change_key(ev) == key for ev in published_in(registration_rows(str(entry["slug"])))):
        yield
        return
    with deliveries_held():
        rows = registration_rows(str(entry["slug"]))
        others = [s for s in _stored_gates(entry, rows) if change_key(s) != key]
        _retain(entry, history_of(rows, [*others, snapshot]))
        yield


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
