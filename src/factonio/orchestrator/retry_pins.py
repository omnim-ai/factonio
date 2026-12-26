"""The evidence a Retry-limit decision is recorded on, and the checks its first action passes (Thin Shell).

`read_pins` gathers that evidence, pinned in the decision's own append transaction by `retry_continuation.pin_decision`: reads
only, no forge, no Git process.
`admit_first_action` is called under `kanban_spawn_lock` by both spawn paths (`build.spawn_build_guards` and
`retry_limit.spawn_amendment_locked`), so a manual request and `retry_continuation`'s drain continue the same reviewed
delivery and cannot both start. The rules are `verification.retry_wake_notice`'s.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config.config import get_root_hermes_home_path, resolve_publish_policy, spec_file_path
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.run_files import confined_document
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, board_generation, load_runs_by_task, open_board_ro, query_workstream_cards, resolve_kanban_db_path,
)
from ..foundation.vocabulary import ASSESS_PHASE, SPECIALIST_PHASE, VERIFY_PHASES, StateUnknown, WORKSTREAM_BOARD_DECISION
from ..repos.forge import FORGE_ERRORS, inspect_forge_change
from ..repos.git_ops import verify_commit
from ..trail import query_decisions_in_append_order
from ..verification.findings_ledger import newest_round_has_evidence, unit_builds, unit_receipts
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.retry_assessment import (
    assessment_metadata, decision_effect, newest_assessment, newest_run_id,
)
from ..verification.retry_wake_notice import (
    Outcome, continuation_stamp_line, continuation_step, existing_action, first_action_card, render_continuation, target_label,
)
from ..verification.review_correction import (
    BASE_DECISIONS, REVIEWED_BASE, FindingFacts, RetryRoute, ReviewTarget, continuation_route, delivered_target, recorded_base,
    round_reviewed, round_target,
)
from .common import facade
from .finding_retry import NO_ROUTE, SelectedRetry, change_publication, finding_facts
from .guards import StoreUnreadable, mechanical_receipts, pinned, resolved_mode
from .integration import bound_build_base, checkout_path, current_binding

_EVIDENCE_PHASES = frozenset({"build", ASSESS_PHASE, SPECIALIST_PHASE, *VERIFY_PHASES})
_UNREADABLE = (ValueError, OSError, sqlite3.Error, StateUnknown, RuntimeError, LookupError, TypeError)
SPAWNS = ("spawn_build", "spawn_amendment")


class FirstAction(NamedTuple):
    """The admitted first action of a pinned decision: the reviewed delivery it continues, and its header line."""

    pins: Mapping[str, Any]
    route: RetryRoute
    stamp: str
    branch_token: str


class ContinuationRefused(ValueError):
    """The first action of a pinned decision may not start; ``outcome`` says why. Nothing was created."""

    def __init__(self, outcome: Outcome) -> None:
        super().__init__(f"The recorded Retry-limit decision starts nothing: {outcome.detail}.")
        self.outcome = outcome


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _evidence(facts: FindingFacts, receipts: Sequence[Mapping[str, Any]]) -> str:
    """A fingerprint of every record the review of the Unit rests on: its Build, Verify and assessment Cards with their
    newest runs, its Verify rounds and its Mechanical Verification receipts."""
    cards = [[str(t["id"]), _digest(t.get("body")), newest_run_id(facts.runs.get(t["id"])),
              _digest([r.get("metadata") for r in (facts.runs.get(t["id"]) or [])[-1:]])]
             for t in facts.tasks if parse_unit_slug(t.get("body")) == facts.unit
             and classify_phase_from_card(t) in _EVIDENCE_PHASES]
    rounds = [str(r["id"]) for r in facts.rounds if r["evidence"].get("unit") == facts.unit]
    return _digest([cards, rounds, [str(r["id"]) for r in receipts]])


def _reviewed_delivery(facts: FindingFacts, builds: list[dict[str, Any]], receipts: Sequence[Mapping[str, Any]]
                       ) -> tuple[ReviewTarget, str]:
    """``(what the review the owner decided on covers, the id of that round or receipt)``; ``ValueError`` when no one
    record proves it. A round explicitly linked to the newest Build may have reviewed a later head of its delivery."""
    target = delivered_target(facts, builds[-1])
    row = next((r for r in reversed(facts.rounds) if r["evidence"].get("unit") == facts.unit
                and not r.get("is_superseded")), None)
    seen = None if row is None else round_target(row["evidence"])
    if row is not None and seen is not None and round_reviewed(facts, row, builds, seen) \
            and (seen == target or str(row.get("card_id") or "") == str(builds[-1]["id"])):
        return seen._replace(base_branch=seen.base_branch or row["evidence"].get(REVIEWED_BASE)), str(row["id"])
    for receipt in reversed(receipts):  # a round that Mechanical Verification alone ended
        ev = receipt["evidence"]
        if str(ev.get("head_sha")).lower() == target.head_sha and (ev.get("pr_number"), ev.get("branch")) == (
                target.pr_number, target.branch):
            return target._replace(base_branch=target.base_branch or ev.get("base_branch")), str(receipt["id"])
    raise ValueError("no recorded review covers exactly what the newest Build delivered")


def _delivery(facts: FindingFacts, builds: list[dict[str, Any]], receipts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    target, review = _reviewed_delivery(facts, builds, receipts)
    base = target.base_branch or recorded_base(
        facts, builds[-1], target, query_decisions_in_append_order(BASE_DECISIONS, workstream=None))
    if base is None:
        raise ValueError("no record states the base branch of the reviewed delivery")
    route = continuation_route(target, builds[-1].get("body"), NO_ROUTE, base=base)
    return {"target": target._replace(base_branch=base)._asdict(), "route": route._asdict(), "round": review}


def _integration(workstream: str) -> Optional[dict[str, Any]]:
    bind = current_binding(workstream)
    if bind.state == "unbound":
        return None
    if bind.state != "bound":
        raise ValueError(f"the integration branch cannot be established ({bind.reason})")
    return {"branch": bind.branch, "revision": bind.revision, "repo_slug": bind.repo_slug}


def _spec_identity(workstream: str) -> str:
    token = confined_document(get_root_hermes_home_path(), spec_file_path(workstream))[1]
    if token == "unreadable":
        raise StoreUnreadable("the Workstream's spec.md cannot be read")
    return token


def _registration(repo: Mapping[str, Any]) -> dict[str, Any]:
    return {"slug": repo["slug"], "repo": repo["repo"], "path": str(checkout_path(repo)),
            "forge": resolve_repo_forge_id(repo), "host": repo.get("host")}


def read_pins(repo: Mapping[str, Any], workstream: str, unit: Optional[str], choice: str, *,
              board: Optional[str], strict: bool = False) -> dict[str, Any]:
    """The evidence of a decision ``choice`` for ``unit`` as the stores record it now; what cannot be proven is named in
    ``gaps``, never guessed. ``strict`` raises `StoreUnreadable` for a store that cannot be read: that proves no change."""
    pins: dict[str, Any] = {"schema": 1, "workstream": workstream, "unit": unit, "choice": choice, "gaps": []}
    try:
        db = resolve_kanban_db_path(board)
        pins.update(board=board_generation(db), repo=_registration(repo))
        status, tasks, runs = query_workstream_cards(db, workstream=workstream)
        if status != "ok":
            raise StoreUnreadable(f"kanban.db is {status}")
        pins["origin"] = [str(r["id"]) for r in query_decisions_in_append_order(
            ("start_workstream", WORKSTREAM_BOARD_DECISION), workstream=workstream)]
        mode = resolved_mode(workstream, tasks, runs)
        pins.update(mode=mode, effect=decision_effect(mode, choice))
        assessment = newest_assessment(tasks, unit)
        if assessment is not None and newest_run_id(runs.get(assessment["id"])) is not None \
                and str(assessment["status"]).lower() in ("done", "archived"):
            pins["assessment"] = {"card_id": str(assessment["id"]), "run_id": newest_run_id(runs[assessment["id"]])}
        facts = finding_facts(workstream, board, repo, unit, tasks, runs)
        builds = unit_builds(facts.tasks, unit)
        if not builds:
            raise ValueError("the Unit has no Build")
        pins["build"] = {"card_id": str(builds[-1]["id"]), "run_id": newest_run_id(runs.get(builds[-1]["id"]))}
        mechanical = mechanical_receipts(workstream)
        receipts = unit_receipts(mechanical, unit)
        if not newest_round_has_evidence(facts.tasks, runs, mechanical, unit=unit):
            raise ValueError("the newest Build has no recorded review")
        pins.update(evidence=_evidence(facts, receipts), integration=_integration(workstream),
                    findings=[{k: e.get(k) for k in ("id", "kind", "lane")} for e in facts.ledger["entries"]
                              if e["status"] == "open"],
                    receipts=[str(r["id"]) for r in receipts])
        pins.update(_delivery(facts, builds, receipts))
        pins["spec"] = _spec_identity(workstream)
    except _UNREADABLE as exc:
        if strict and isinstance(exc, OSError | sqlite3.Error | StateUnknown | StoreUnreadable):
            raise StoreUnreadable(f"the evidence of the decision cannot be read now ({type(exc).__name__})") from None
        pins["gaps"].append(str(exc) or type(exc).__name__)
    return pins


# --- the first action ---------------------------------------------------------------------------------------------------


def every_card(board: Optional[str], workstream: str) -> list[dict[str, Any]]:
    """Every Card of ``workstream`` in any status and of any assignee; raises when the board cannot be read."""
    with open_board_ro(board) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT rowid AS seq, id, title, body, skills, status, created_at, idempotency_key FROM tasks "
            f"WHERE {KANBAN_WORKSTREAM_COLUMN} = ? ORDER BY created_at, rowid", (workstream,)).fetchall()]


def card_runs(board: Optional[str], card_id: str) -> list[dict[str, Any]]:
    """The Card's runs, oldest first."""
    with open_board_ro(board) as conn:
        return load_runs_by_task(conn, [card_id]).get(card_id, [])


def recorded_cards(workstream: str, decision_id: str) -> list[str]:
    """The Cards the Trail records as created under the decision."""
    rows = query_decisions_in_append_order(SPAWNS, workstream=workstream)
    return [str(r["card_id"]) for r in rows
            if decision_id in (r["evidence"].get("retry_decision_id"), r["evidence"].get("decision_id"))]


def settled_action(board: Optional[str], pins: Mapping[str, Any], decision_id: str) -> tuple[Optional[Outcome], Any]:
    """``(what an already created first action settles, its Card)``, both ``None`` when there is none."""
    cards = every_card(board, pins["workstream"])
    return existing_action(cards, pins, decision_id, recorded_cards(pins["workstream"], decision_id)), \
        first_action_card(cards, decision_id)


def require_live_delivery(repo: Mapping[str, Any], pins: Mapping[str, Any]) -> None:
    """`ContinuationRefused` when the reviewed branch or open Change is no longer at its reviewed head and base;
    ``OSError`` when that cannot be read now."""
    target = pins["target"]
    if target["pr_number"] is None:
        if verify_commit(Path(pins["repo"]["path"]), f"refs/heads/{target['branch']}") == target["head_sha"]:
            return
        raise ContinuationRefused(_moved("the reviewed local branch is missing or moved off its reviewed head"))
    try:
        live = inspect_forge_change(repo, target["pr_number"])
    except FORGE_ERRORS as exc:
        raise OSError(f"the reviewed Change cannot be read ({type(exc).__name__})") from None
    if not live.is_open:
        raise ContinuationRefused(_moved("the reviewed Change is not open"))
    if (live.head_sha.lower(), live.base_branch) != (target["head_sha"], target["base_branch"]):
        raise ContinuationRefused(_moved("the reviewed Change is no longer at its reviewed head and base"))


def _moved(detail: str) -> Outcome:
    return Outcome("stale", "delivery_moved", detail, release="Verify the delivery as it is now")


def require_current(repo: Mapping[str, Any], pins: Mapping[str, Any], *, board: Optional[str]) -> None:
    """`ContinuationRefused` unless every pinned fact still reads the same, `StoreUnreadable` when that cannot be read."""
    stale = continuation_step(pins, read_pins(repo, pins["workstream"], pins["unit"], pins["choice"], board=board,
                                              strict=True))
    if stale is not None:
        raise ContinuationRefused(stale)


def admit_first_action(repo: Mapping[str, Any], decision_id: Optional[str], *, board: Optional[str],
                       asked: RetryRoute = NO_ROUTE, automatic: bool = False) -> Optional[FirstAction]:
    """The first action of a pinned decision, once nothing was started under it, its evidence is unchanged, ``asked``
    does not contradict it and its delivery is live. ``None`` for a later Build, or for a decision without complete
    pins or a manual request on newer evidence: the existing guards alone decide those. Under `kanban_spawn_lock`."""
    item = pinned(decision_id)
    if item is None or settled_action(board, item.pins, item.decision_id)[0] is not None:
        return None
    pins = item.pins
    try:
        require_current(repo, pins, board=board)
    except ContinuationRefused:
        if automatic:
            raise
        return None
    route = RetryRoute(**pins["route"])
    wrong = [n for n, want, got in zip(RetryRoute._fields, route, asked, strict=True) if got is not None and got != want]
    if wrong:
        raise ValueError(f"{', '.join(wrong)} contradicts the delivery the owner's Retry-limit decision was made on "
                         f"({target_label(pins['repo']['repo'], pins['target'])}); omit it to continue that delivery. "
                         "Nothing was created.")
    require_live_delivery(repo, pins)
    label = target_label(pins["repo"]["repo"], pins["target"])
    return FirstAction(pins, route, continuation_stamp_line("automatic" if automatic else "manual", label),
                       item.decision_id[2:10])


def admit_amendment(repo: Mapping[str, Any], decision_id: Optional[str], *, board: Optional[str], automatic: bool
                    ) -> tuple[Optional[str], str]:
    """``(the amendment Card a pinned decision already started, archived or not; the header line of a new one)``.
    ``ValueError`` when what it started is another Card or is gone. An unpinned decision has neither."""
    item = pinned(decision_id)
    found = None if item is None else settled_action(board, item.pins, item.decision_id)[0]
    if found is not None and found.disposition != "queued":
        raise ValueError(f"{found.detail} ({found.card_id}). No amendment Card was created.")
    if found is not None:
        return found.card_id, ""
    first = admit_first_action(repo, decision_id, board=board, automatic=automatic)
    return None, first.stamp if first else ""


def assessed_repair(board: Optional[str], pins: Mapping[str, Any]) -> Any:
    """What the assessment recommends, as reported."""
    return assessment_metadata(card_runs(board, pins["assessment"]["card_id"])).get("recommendation")


def continued_build(repo: Mapping[str, Any], first: FirstAction, decision_id: str) -> SelectedRetry:
    """The parts of the Build Card that continues the reviewed delivery."""
    target = ReviewTarget(**first.pins["target"])
    pushes = resolve_publish_policy(repo=dict(repo)) != "ask"
    return SelectedRetry(first.route, "", render_continuation(first.pins, decision_id), "" if target.pr_number is None else
                         change_publication(str(repo["repo"]), target, first.route.base_branch, pushes=pushes))


def registered(pins: Mapping[str, Any]) -> dict[str, Any]:
    """The Repository the decision was made for, as it is registered now; `ContinuationRefused` when it is not."""
    repo = facade().get_repo(pins["repo"]["slug"])
    if repo is None or _registration(repo) != pins["repo"]:
        raise ContinuationRefused(Outcome("stale", "repository_changed", "the Repository's registration changed",
                                          release="review the current evidence with the owner"))
    bound_build_base(repo, pins["workstream"])  # an unusable integration branch refuses before anything is read
    return dict(repo)
