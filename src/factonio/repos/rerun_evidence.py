"""Thin shell (read-only): what the lent stores already say against rerunning a specialist of each decided review.

`rerun_evidence` reads, in one batch over the caller's snapshots, the rows a rerun's live proof would refuse on and asks the
rules of `verification.specialist_rerun` the admission asks. It is only for the offer a read serves: an offer is never a
permission, so the forge, the checkout and the documents stay for the request itself to prove.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any, Optional, cast

from ..config.config.specialists import SpecialistReviewer, resolve_reviewer_model, reviewer_facts
from ..foundation.store_kanban import chunked_in_query
from ..trail.store import enrich
from ..verification.rerun_proof import landing_problem, published_as, published_problem, receipt_problem
from ..verification.specialist_rerun import deleted_build_problem, pins_problem, recorded_pins_of, reviewer_problem
from .roster_index import GoverningRound, repo_spellings

Row = Mapping[str, Any]
UNREADABLE = "the records a rerun must prove cannot be read"
_CLOSING_SQL = ("SELECT * FROM decisions WHERE decision = 'land_change' "
                "AND result IN ('merged', 'queued', 'published') AND repo_slug IN (?, ?, ?) ORDER BY ts DESC, rowid DESC")


def rerun_evidence(asked: Mapping[str, GoverningRound], *, trail_conn: Optional[sqlite3.Connection],
                   publications: Callable[[Iterable[str]], list[dict[str, Any]]],
                   kanban_conn: Optional[sqlite3.Connection], code_model: Callable[[str], Row]) -> dict[str, dict[str, Any]]:
    """``{key: {binding, problem, reviewers}}``: the round's `round_binding`, why none of its reviewers can be rerun
    (``None``: nothing recorded says so) and the same for each current rostered reviewer. Records that cannot be read are a
    ``problem`` of every review of this read, never a missing answer. ``code_model``: a Repository slug's resolved Code
    Check model, which an inheriting reviewer runs on."""
    if not asked:
        return {}
    bindings = {k: a.binding for k, a in asked.items()}
    try:
        if trail_conn is None or kanban_conn is None:
            raise sqlite3.OperationalError("a store is absent")
        receipts = _receipts(trail_conn, bindings.values())
        parents = {str(b["parent"]) for b in bindings.values() if b["parent"]}
        builds = {str(r[0]) for r in chunked_in_query(
            kanban_conn, "SELECT id FROM tasks WHERE id IN ({placeholders})", sorted(parents))}
        closing = {s: publications(s) + [r for r in enrich(trail_conn, trail_conn.execute(_CLOSING_SQL, s).fetchall()) if not r["is_superseded"]]
                   for s in {repo_spellings(a.entry) for a in asked.values()}}
    except (sqlite3.Error, OSError, ValueError):
        return {k: {"binding": b, "problem": UNREADABLE, "reviewers": {}} for k, b in bindings.items()}
    models: dict[str, Optional[Row]] = {}
    return {k: {"binding": bindings[k], "problem": _problem(a, bindings[k], builds, closing[repo_spellings(a.entry)], receipts),
                "reviewers": _reviewers(a, models, code_model)} for k, a in asked.items()}


def _receipts(conn: sqlite3.Connection, bindings: Iterable[Row]) -> dict[str, dict[str, Any]]:
    ids = sorted({str(b["mechanical_verify_decision_id"]) for b in bindings if b["mechanical_verify_decision_id"]})
    return {str(r["id"]): r for r in enrich(conn, chunked_in_query(
        conn, "SELECT * FROM decisions WHERE id IN ({placeholders})", ids))}


def _problem(asked: GoverningRound, binding: Row, builds: set[str], closing: Sequence[Row], receipts: Row) -> Optional[str]:
    """The first recorded reason, in the order the admission checks them; the inputs only the request can read (base
    commits, documents) are taken as recorded, so only one that was never recorded is a problem here."""
    if binding["parent"] and binding["parent"] not in builds:
        return deleted_build_problem(binding["parent"])
    change, branch, head = asked.request["change_id"], binding["target"].get("branch"), binding["head_sha"]
    landed = landing_problem([r for r in closing if r["decision"] == "land_change"],
                             [i for i in (change, branch) if i is not None], head)
    if landed is not None:
        return landed
    links = published_as([r for r in closing if r["decision"] == "publish_change"], change, head) \
        if isinstance(change, str) else []
    if links:
        return published_problem(str(change), links[0])
    recorded = recorded_pins_of(asked.row, binding)
    live = replace(recorded, head_sha=asked.request["live_head"], base_branch=asked.request["target_base"],
                   policy_revision=asked.revision)
    did = binding["mechanical_verify_decision_id"]
    return pins_problem(recorded, live) or receipt_problem(did, receipts.get(str(did)), binding)


def _reviewers(asked: GoverningRound, models: dict[str, Optional[Row]], code_model: Callable[[str], Row]) -> dict[str, Optional[str]]:
    slug = str(asked.entry.get("slug") or "")
    if slug not in models:
        try:
            models[slug] = code_model(slug)
        except (ValueError, OSError):
            models[slug] = None
    lane = models[slug]
    if lane is None:
        return {str(r["id"]): "the reviewer's current model settings cannot be read" for r in asked.roster["reviewers"]}
    current = {str(r["id"]): cast(SpecialistReviewer, r) for r in asked.reviewers}
    return {rid: reviewer_problem(r, None if (now := current.get(rid)) is None else reviewer_facts(
        now, resolve_reviewer_model(now, lane))) for r in asked.roster["reviewers"] if (rid := str(r["id"]))}
