"""The evidence a Retry-limit decision is recorded on, and the checks its first action passes (Thin Shell).

`read_pins` gathers that evidence, pinned in the decision's own append transaction by `retry_continuation.pin_decision`: reads
only, no forge, no Git process.
Two questions are kept apart, for a manual request, a replay and `retry_continuation`'s drain alike, under `kanban_spawn_lock`.
`settled_action` reads what was committed under the decision, whatever is allowed now. The board answers it: the first
action's Card commits together with a comment on the assessment Card that names it, which outlives that Card. An admission in
the Trail or a missing Card proves neither a commit nor a rollback. `admit_first_action` then says whether one may start now,
for both spawn paths (`build.spawn_build_guards` and `retry_limit.spawn_amendment_locked`): only after proven absence, on
unchanged evidence. Whatever is stale, missing or unreadable refuses; it is never an ordinary request. Its `fence` is the last
admission check, with the registration and settings locked: stored evidence first, then the live delivery, whose observation is
kept (`retry_continuations.record_admission`) before the Card commits.
The rules are `verification.retry_wake_notice`'s.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config.config import PLUGIN_ID, load_settings, repos_store_lock, resolve_publish_policy, settings_lock
from ..foundation.host_bindings import AdmittedAmendment
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, board_generation, host_add_comment, load_runs_by_task, open_board_ro, query_workstream_cards,
    read_snapshot, resolve_kanban_db_path,
)
from ..foundation.vocabulary import SPECIALIST_PHASE, VERIFY_PHASES, StateUnknown, WORKSTREAM_BOARD_DECISION
from ..repos.forge import FORGE_ERRORS, inspect_forge_change_identity
from ..repos.git_ops import verify_commit
from ..metrics.card_scope import read_retry_records
from ..trail import query_decisions_in_append_order
from ..trail.retry_continuations import newest_row, record_admission, retry_continuation
from ..verification.findings_ledger import GROUP_OPEN_CODE, ledger_groups, unit_builds, unit_receipts
from ..verification.merge_only import repair_cards
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.promise_wait import RetryFacts, retry_terms
from ..verification.retry_assessment import (
    RETRY_LIMIT_DECISION, assessment_metadata, decision_effect, governing_decision, newest_assessment, newest_run_id,
    parse_amendment_stamp, parse_retry_decision_stamp, render_decision,
)
from ..verification.retry_wake_notice import (
    FIRST_ACTION, History, LiveDelivery, Outcome, admission, allows_later_build, change_label, commit_mark, committed_action,
    continuation_stamp_line, continuation_step, delivery_change, marked_card, parse_continuation_stamp, pin_gaps,
    render_continuation, rerun_only, reviewed_gaps, target_label, unproven,
)
from ..verification.review_correction import (
    BASE_DECISIONS, REVIEWED_BASE, FindingFacts, RetryRoute, ReviewTarget, continuation_route, delivered_target, delivery_target, recorded_base,
    round_reviewed, round_target,
)
from .common import AutomaticStart, facade, publish_line
from .finding_retry import NO_ROUTE, ReviewedStart, SelectedRetry, change_publication, finding_facts
from .guards import StoreUnreadable, decision_section, mechanical_receipts, resolved_mode
from .integration import bound_build_base, checkout_path, current_binding
from .run_documents import DocumentUnreadable, spec_token

_EVIDENCE_PHASES = frozenset({"build", SPECIALIST_PHASE, *VERIFY_PHASES})
_UNREADABLE = (ValueError, OSError, sqlite3.Error, StateUnknown, RuntimeError, LookupError, TypeError)
_LOST = (OSError, sqlite3.Error, StateUnknown, StoreUnreadable)  # what proves no change, only that nothing can be read now
SPAWNS = ("spawn_build", "spawn_amendment")
LIVE_READ_S = 10.0  # one hosted identity read; the last one holds the board's write lock


class FirstAction(NamedTuple):
    """The admitted first action of a pinned decision: the reviewed delivery it continues, its header line and what binds its
    Card to that delivery until it is committed."""

    pins: Mapping[str, Any]
    route: RetryRoute
    stamp: str
    start: ReviewedStart


class ContinuationRefused(ValueError):
    """The first action of a pinned decision may not start; ``outcome`` says why. Nothing was created."""

    def __init__(self, outcome: Outcome) -> None:
        card = f" ({outcome.card_id})" if outcome.card_id else ""
        super().__init__(f"The recorded Retry-limit decision starts nothing: {outcome.detail}{card}. Next: {outcome.release}.")
        self.outcome = outcome


def evidence_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _evidence(facts: FindingFacts, receipts: Sequence[Mapping[str, Any]]) -> str:
    """A fingerprint of every record the review of the Unit rests on: its Build and Verify Cards with their newest runs, its
    Verify rounds and its Mechanical Verification receipts. The assessment is pinned apart from it."""
    cards = [[str(t["id"]), evidence_digest(t.get("body")), newest_run_id(facts.runs.get(t["id"])),
              evidence_digest([r.get("metadata") for r in (facts.runs.get(t["id"]) or [])[-1:]])]
             for t in facts.tasks if parse_unit_slug(t.get("body")) == facts.unit
             and classify_phase_from_card(t) in _EVIDENCE_PHASES]
    rounds = [str(r["id"]) for r in facts.rounds if r["evidence"].get("unit") == facts.unit]
    return evidence_digest([cards, rounds, [str(r["id"]) for r in receipts]])


def _reviewed_delivery(facts: FindingFacts, builds: list[dict[str, Any]], receipts: Sequence[Mapping[str, Any]]
                       ) -> tuple[ReviewTarget, str]:
    """``(what the review the owner decided on covers, the id of that round or receipt)``; ``ValueError`` when no one
    record proves it. A round explicitly linked to the newest Build may have reviewed a later head of its delivery; one
    that reviewed another Change, branch or base contradicts that Build, so nothing is proven."""
    target = delivered_target(facts, builds[-1])
    row = next((r for r in reversed(facts.rounds) if r["evidence"].get("unit") == facts.unit
                and not r.get("is_superseded")), None)
    seen = None if row is None else round_target(row["evidence"])
    linked = row is not None and str(row.get("card_id") or "") == str(builds[-1]["id"])
    if linked and seen is not None and ((seen.pr_number, seen.branch) != (target.pr_number, target.branch)
                                        or seen.base_branch not in (None, target.base_branch)):
        raise ValueError(f"the newest Verify round reviewed another delivery than Build {builds[-1]['id']} reports")
    if row is not None and seen is not None and round_reviewed(facts, row, builds, seen) and (seen == target or linked):
        return seen._replace(base_branch=seen.base_branch or row["evidence"].get(REVIEWED_BASE)), str(row["id"])
    for receipt in reversed(receipts):  # a round that Mechanical Verification alone ended
        ev = receipt["evidence"]
        if str(ev.get("head_sha")).lower() == target.head_sha and (ev.get("pr_number"), ev.get("branch")) == (
                target.pr_number, target.branch):
            return target._replace(base_branch=target.base_branch or ev.get("base_branch")), str(receipt["id"])
    raise ValueError("no recorded review covers exactly what the newest Build delivered")


def _delivery(facts: FindingFacts, repair_id: str, receipts: Sequence[Mapping[str, Any]],
              bound: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The reviewed delivery of the repair Build ``repair_id``, or of the newest merge-only Build that moved it on."""
    every = unit_builds(facts.tasks, facts.unit)
    first = next(n for n, b in enumerate(every) if str(b["id"]) == repair_id)
    last = next((n for n in range(len(every) - 1, first, -1) if delivery_target(facts, every[n])), first)
    builds, repair = every[:last + 1], every[first]
    target, review = _reviewed_delivery(facts, builds, receipts)
    base = target.base_branch or recorded_base(
        facts, builds[-1], target, query_decisions_in_append_order(BASE_DECISIONS, workstream=None))
    if base is None:
        raise ValueError("no record states the base branch of the reviewed delivery")
    if bound is not None and (target.branch is None or base != bound["branch"]):
        raise ValueError("the reviewed delivery was not built for the Workstream's integration branch")
    route = continuation_route(target, repair.get("body"), NO_ROUTE, base=base)
    return {"target": target._replace(base_branch=base)._asdict(), "route": route._asdict(), "round": review}


def bound_integration(workstream: str) -> Optional[dict[str, Any]]:
    """The integration branch ``workstream`` delivers to, ``None`` for none; raises when that cannot be established."""
    bind = current_binding(workstream)
    if bind.state == "unbound":
        return None
    if bind.state != "bound":
        raise StoreUnreadable(f"the integration branch cannot be established ({bind.reason})")
    return {"branch": bind.branch, "revision": bind.revision, "repo_slug": bind.repo_slug}


def _as_reviewed(card: dict[str, Any]) -> dict[str, Any]:
    """An archived Build Card as the done one it was: tidying the board changes nothing that was reviewed. Its newest run
    still has to be completed, and a newer round counts as ever."""
    archived = str(card["status"]).lower() == "archived" and classify_phase_from_card(card) == "build"
    return {**card, "status": "done"} if archived else card


def _registration(repo: Mapping[str, Any]) -> dict[str, Any]:
    return {"slug": repo["slug"], "repo": repo["repo"], "path": str(checkout_path(repo)),
            "forge": resolve_repo_forge_id(repo), "host": repo.get("host")}


def _finished_assessment(tasks: list[dict[str, Any]], unit: Optional[str], runs: Mapping[str, Any]) -> tuple[dict[str, Any], Any]:
    """The Unit's newest assessment Card and its runs."""
    card = newest_assessment(tasks, unit)
    judged = None if card is None else runs.get(card["id"])
    if card is None or newest_run_id(judged) is None or str(card["status"]).lower() not in ("done", "archived"):
        raise ValueError("the Unit has no finished assessment")
    return card, judged


def _accepted(card: Mapping[str, Any], runs: Any, run_id: Optional[int]) -> dict[str, Any]:
    """What run ``run_id`` of the assessment reported, with its Card's text as a fingerprint."""
    return {"body": evidence_digest(card.get("body")), "outcome": assessment_metadata(runs, run_id)}


def _review(repo: Mapping[str, Any], facts: FindingFacts, repairs: list[dict[str, Any]], card: Mapping[str, Any], choice: str,
            mode: Optional[str], mechanical: list[dict[str, Any]], spec: str) -> dict[str, Any]:
    """The exact round and delivery the assessment ``card`` judged, by the proof a reviewed decision needs too
    (`promise_wait.retry_terms`); ``ValueError`` when the records do not agree on one."""
    return dict(retry_terms(RetryFacts(
        repo, facts.workstream, facts.unit, repairs, facts.runs, facts.rounds, mechanical,
        query_decisions_in_append_order(BASE_DECISIONS, workstream=None), mode, 0, None, spec), card, choice)["reviewed"])


def _proof(pins: Mapping[str, Any], terms: Mapping[str, Any]) -> dict[str, Any]:
    differs = reviewed_gaps(pins, terms) if pins.get("target") else []
    if differs:
        raise ValueError("; ".join(differs))
    return {"proof": evidence_digest(terms)}


def _prove(pins: dict[str, Any], proof: Callable[[], Mapping[str, Any]], *, strict: bool) -> bool:
    """Pin what ``proof`` gives, or name why it gives nothing: a gap in one fact leaves the others on record. ``strict``: a
    store or document that cannot be read is no gap, it raises."""
    try:
        pins.update(proof())
    except _UNREADABLE as exc:
        if strict and isinstance(exc, _LOST):
            raise
        pins["gaps"].append(str(exc) or type(exc).__name__)
        return False
    return True


def read_pins(repo: Mapping[str, Any], workstream: str, unit: Optional[str], choice: str, *,
              board: Optional[str], strict: bool = False, run_id: Optional[int] = None) -> dict[str, Any]:
    """The evidence of a decision ``choice`` for ``unit`` as the stores record it now; what cannot be proven is named in
    ``gaps``, never guessed, beside every fact that can. ``run_id``: the assessment run whose outcome was accepted (its
    newest one). ``strict`` raises `StoreUnreadable` for a store that cannot be read: that proves no change."""
    pins: dict[str, Any] = {"schema": 1, "workstream": workstream, "unit": unit, "choice": choice, "gaps": []}
    try:
        db = resolve_kanban_db_path(board)
        pins.update(board=board_generation(db), repo=_registration(repo))
        status, tasks, runs = query_workstream_cards(db, workstream=workstream)
        if status != "ok":
            raise StoreUnreadable(f"kanban.db is {status}")
        tasks = [_as_reviewed(t) for t in tasks]
        pins["origin"] = [str(r["id"]) for r in query_decisions_in_append_order(
            ("start_workstream", WORKSTREAM_BOARD_DECISION), workstream=workstream)]
        mode = resolved_mode(workstream, tasks, runs)
        pins.update(mode=mode, effect=decision_effect(mode, choice))
        assessment, judged = _finished_assessment(tasks, unit, runs)
        pins["assessment"] = {"card_id": str(assessment["id"]), "run_id": newest_run_id(judged)}
        pins["accepted"] = _accepted(assessment, judged, run_id or newest_run_id(judged))
        facts = finding_facts(workstream, board, repo, unit, tasks, runs)
        records = read_retry_records()
        if records.reruns is None:
            raise StoreUnreadable("trail.db is unreadable, so merge-only Builds cannot be told apart")
        repairs = repair_cards(facts.tasks, records.merge_only)
        builds = unit_builds(repairs, unit)
        if not builds:
            raise ValueError("the Unit has no Build")
        pins["build"] = {"card_id": str(builds[-1]["id"]), "run_id": newest_run_id(runs.get(builds[-1]["id"]))}
        mechanical = mechanical_receipts(workstream)
        receipts, groups = unit_receipts(mechanical, unit), ledger_groups(facts.ledger)
        pins.update(evidence=_evidence(facts, receipts), findings=[{k: e.get(k) for k in ("id", "kind", "lane")} for e in facts.ledger["entries"]
                              if e["status"] == "open"],
                    owed=[str(e["id"]) for e in groups[GROUP_OPEN_CODE]], receipts=[str(r["id"]) for r in receipts])
        if _prove(pins, lambda: {"integration": bound_integration(workstream)}, strict=strict):
            _prove(pins, lambda: _delivery(facts, str(builds[-1]["id"]), receipts, pins["integration"]), strict=strict)
        if _prove(pins, lambda: {"spec": spec_token(workstream)}, strict=strict):
            _prove(pins, lambda: _proof(pins, _review(repo, facts, repairs, assessment, choice, mode, mechanical, pins["spec"])),
                   strict=strict)
    except _UNREADABLE as exc:
        if strict and isinstance(exc, _LOST):
            why = str(exc) if isinstance(exc, StoreUnreadable | DocumentUnreadable) else type(exc).__name__
            raise StoreUnreadable(f"the evidence of the decision cannot be read now ({why})") from None
        pins["gaps"].append(str(exc) or type(exc).__name__)
    return pins


def evidence_token(repo: Mapping[str, Any], workstream: str, unit: Optional[str], choice: str, *,
                   board: Optional[str] = None) -> str:
    """The identity of all evidence a decision ``choice`` would rest on now, for an approval that must not outlive it."""
    return evidence_digest(read_pins(repo, workstream, unit, choice, board=board))


# --- the first action ---------------------------------------------------------------------------------------------------


def _board_history(board: Optional[str], workstream: str) -> tuple[list[dict[str, Any]], list[tuple[str, str, str]]]:
    """``(every Card of ``workstream`` in any status and of any assignee, (commented Card, decision, Card) of each
    `commit_mark` there)`` in one snapshot; raises when the board cannot be read."""
    with open_board_ro(board) as conn, read_snapshot(conn):
        cards = [dict(r) for r in conn.execute(
            f"SELECT rowid AS seq, id, title, body, skills, status, created_at, idempotency_key, branch_name, session_id, "
            f"current_run_id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? ORDER BY created_at, rowid",
            (workstream,)).fetchall()]
        comments = conn.execute(
            f"SELECT c.task_id, c.body FROM task_comments c JOIN tasks t ON t.id = c.task_id WHERE t.{KANBAN_WORKSTREAM_COLUMN} = ? "
            "AND c.author = ? ORDER BY c.id", (workstream, PLUGIN_ID)).fetchall()
    return cards, [(str(r["task_id"]), *mark) for r in comments if (mark := marked_card(r["body"])) is not None]


def card_runs(board: Optional[str], card_id: str) -> list[dict[str, Any]]:
    """The Card's runs, oldest first."""
    with open_board_ro(board) as conn:
        return load_runs_by_task(conn, [card_id]).get(card_id, [])


def _spawned_under(row: Mapping[str, Any]) -> Any:
    return row["evidence"].get("retry_decision_id") or row["evidence"].get("decision_id")


def _told(pins: Mapping[str, Any], decision_id: str, policy: Any) -> list[str]:
    """What the decision's Card carries, from the recorded decision, the accepted assessment and the reviewed delivery alone:
    the decision's section and, for a Build, that delivery and how it is handed over under the publish ``policy``."""
    row = [r for r in query_decisions_in_append_order((RETRY_LIMIT_DECISION,), workstream=pins["workstream"])
           if str(r["id"]) == decision_id]
    decision = governing_decision(row, pins["unit"])
    if decision is None:
        raise StoreUnreadable("the recorded Retry-limit decision cannot be read")
    said = pins["accepted"]["outcome"]
    if FIRST_ACTION[pins["effect"]] == "amendment":
        return [render_decision(decision, said)]
    judged = [{"id": pins["assessment"]["run_id"], "metadata": said}]
    return [decision_section(decision, {decision["assessment_card_id"]: judged}, pins["mode"]),
            render_continuation(pins, decision_id), _publication(pins, policy),
            "" if pins["integration"] else publish_line(str(policy), None)]


def _publication(pins: Mapping[str, Any], policy: Any) -> str:
    target = ReviewTarget(**pins["target"])
    return "" if target.pr_number is None else change_publication(
        str(pins["repo"]["repo"]), target, pins["route"]["base_branch"], pushes=policy != "ask")


def settled_action(board: Optional[str], pins: Mapping[str, Any], decision_id: str) -> tuple[Optional[Outcome], Any]:
    """`committed_action` of the decision as the stores record it now: the one reading of it for every caller."""
    item = retry_continuation(decision_id)
    admitted = None if item is None else item.admitted
    spawned = [str(r["card_id"]) for r in query_decisions_in_append_order(SPAWNS, workstream=pins["workstream"])
               if _spawned_under(r) == decision_id]
    cards, marks = _board_history(board, pins["workstream"])
    source = None if item is None else item.assessment_card_id
    marked = [card for on, decided, card in marks if (on, decided) == (source, decision_id)]
    return committed_action(
        History(cards, marked if any(str(c["id"]) == source for c in cards) else None, spawned, admitted), pins, decision_id,
        [] if admitted is None or pin_gaps(pins) else _told(pins, decision_id, admitted.get("publish_policy")))


def live_delivery(repo: Mapping[str, Any], pins: Mapping[str, Any]) -> LiveDelivery:
    """The reviewed branch or Change as Git or the forge shows it now; ``OSError`` when that cannot be read. A Change costs
    one forge command of at most `LIVE_READ_S`. Only an unbound local base may be a remote-tracking branch."""
    target, path = pins["target"], Path(pins["repo"]["path"])
    if target["pr_number"] is None:
        base = target["base_branch"]
        refs = [f"refs/heads/{base}", *([] if pins["integration"] else [f"refs/remotes/origin/{base}"])]
        return LiveDelivery(verify_commit(path, f"refs/heads/{target['branch']}"),
                            base if any(verify_commit(path, ref) is not None for ref in refs) else None)
    try:
        live = inspect_forge_change_identity(repo, target["pr_number"], timeout=LIVE_READ_S)
    except FORGE_ERRORS as exc:
        raise OSError(f"the reviewed Change cannot be read ({type(exc).__name__})") from None
    return LiveDelivery(live.head_sha, live.base_branch, live.state)


def require_live_delivery(repo: Mapping[str, Any], pins: Mapping[str, Any]) -> None:
    """`ContinuationRefused` when the reviewed branch or open Change is no longer at its reviewed head and base;
    ``OSError`` when that cannot be read now (`live_delivery`)."""
    changed = delivery_change(pins["target"], live_delivery(repo, pins))
    if changed is not None:
        raise ContinuationRefused(_moved(changed))


def _moved(detail: str) -> Outcome:
    return Outcome("stale", "delivery_moved", detail,
                   release="put the delivery back at its reviewed head and base and request the action by hand, or Verify "
                           "it as it is now")


def require_current(repo: Mapping[str, Any], pins: Mapping[str, Any], *, board: Optional[str], by_hand: bool = False) -> bool:
    """`ContinuationRefused` unless every pinned fact still reads the same, `StoreUnreadable` when that cannot be read.
    ``True``: only the assessment ran again since a reviewed decision, which a request ``by_hand`` may still use."""
    live = read_pins(repo, pins["workstream"], pins["unit"], pins["choice"], board=board, strict=True,
                     run_id=(pins.get("assessment") or {}).get("run_id"))
    if by_hand and rerun_only(pins, live):
        return True
    stale = continuation_step(pins, live)
    if stale is not None:
        raise ContinuationRefused(stale)
    return False


def _require_route(pins: Mapping[str, Any], asked: RetryRoute) -> RetryRoute:
    """The reviewed route; ``ValueError`` when ``asked`` contradicts it."""
    route = RetryRoute(**pins["route"])
    wrong = [n for n, want, got in zip(RetryRoute._fields, route, asked, strict=True) if got is not None and got != want]
    if wrong:
        raise ValueError(f"{', '.join(wrong)} contradicts the delivery the owner's Retry-limit decision was made on "
                         f"({target_label(pins['repo']['repo'], pins['target'])}); omit it to continue that delivery. "
                         "Nothing was created.")
    return route


def settings_now(pins: Mapping[str, Any]) -> tuple[Any, ...]:
    """The Repository's whole entry and the plugin's settings: what every other admission check was judged by."""
    return facade().get_repo(pins["repo"]["slug"]), load_settings(use_root=True)


def last_look(pins: Mapping[str, Any], judged: tuple[Any, ...], *, board: Optional[str], by_hand: bool = False
              ) -> tuple[datetime, Optional[int]]:
    """``(when the reviewed delivery was last seen live, the Workstream's newest Trail row then)``: the stored evidence is
    checked first, the live delivery last. The Trail and `spec.md` are not locked meanwhile, so whatever is recorded there
    during that read starts over; so do settings other than those ``judged``."""
    def stored() -> tuple[Any, ...]:
        return settings_now(pins), newest_row(pins["workstream"]), spec_token(pins["workstream"])
    current, before = registered(pins), stored()
    require_current(current, pins, board=board, by_hand=by_hand)
    require_live_delivery(current, pins)
    observed = datetime.now(timezone.utc)
    if stored() != before or before[0] != judged:
        raise StoreUnreadable("something was recorded or a setting changed while this was checked; nothing was created. Ask again")
    return observed, before[1]


def admit_first_action(repo: Mapping[str, Any], decision_id: Optional[str], *, board: Optional[str], action: str = "build",
                       asked: RetryRoute = NO_ROUTE, start: Optional[AutomaticStart] = None) -> Optional[FirstAction]:
    """The first ``action`` of a pinned decision, once nothing was started under it, its evidence is unchanged, ``asked``
    does not contradict it and its delivery is live. ``None``, so the existing guards alone decide: a decision recorded
    without a schedule, or a later Build of one that allows several (`allows_later_build`). Everything else is
    `ContinuationRefused`, by hand too: a decision whose evidence was incomplete when it was recorded starts nothing.
    Under `kanban_spawn_lock`, after the limit guard."""
    item = None if decision_id is None else retry_continuation(decision_id)
    if item is None:
        return None
    pins, key, source = item.pins, item.decision_id, item.assessment_card_id
    found = settled_action(board, pins, key)[0]
    if action == "build" and allows_later_build(found, pins):
        return None
    refused = found or unproven(pins)
    if refused is not None:
        raise ContinuationRefused(refused)
    if FIRST_ACTION[pins["effect"]] != action:
        raise ValueError(f"the owner's Retry-limit decision {key} allows no {action} as its first action; nothing was created")
    registered(pins)
    judged = settings_now(pins)
    if judged[0] != repo:
        raise StoreUnreadable("the Repository's settings changed meanwhile; nothing was created. Ask again")
    again = require_current(repo, pins, board=board, by_hand=start is None)
    route, origin = _require_route(pins, asked), "manual" if start is None else "automatic"
    require_live_delivery(repo, pins)

    @contextmanager
    def fence() -> Iterator[Callable[[Any, str], None]]:
        """Everything above once more, as the last step of the Card's own board transaction, which board writes wait for. The
        registration and the settings stay locked until that commits. Git and the forge may move after the last look: the
        Card stays on what was observed, and that is on record before the Card commits."""
        def last(conn: Any, card_id: str) -> None:
            host_add_comment()(conn, source, PLUGIN_ID, commit_mark(key, card_id))
            observed, newest = last_look(pins, judged, board=board, by_hand=again)
            admitted = {**admission(pins, card_id, origin, resolve_publish_policy(repo=dict(repo))), "observed_at": observed.isoformat()}
            record_admission(key, admitted, pins["workstream"], newest, start and start.claimed)
        with settings_lock(), repos_store_lock():
            yield last
    return FirstAction(pins, route, continuation_stamp_line(origin, target_label(pins["repo"]["repo"], pins["target"])),
                       ReviewedStart(key[2:10], pins["target"]["head_sha"], fence, source, key))


def admit_amendment(repo: Mapping[str, Any], decision_id: Optional[str], *, board: Optional[str],
                    start: Optional[AutomaticStart] = None) -> AdmittedAmendment:
    """What the amendment of a decision continues, or the Card a pinned one already started, archived or not.
    ``ValueError`` when what it started is another Card or is gone. An unpinned decision has neither."""
    item = None if decision_id is None else retry_continuation(decision_id)
    found = None if item is None else settled_action(board, item.pins, item.decision_id)[0]
    if found is not None and found.disposition == "queued":
        return AdmittedAmendment(found.card_id)
    first = admit_first_action(repo, decision_id, board=board, action="amendment", start=start)
    return AdmittedAmendment() if first is None else AdmittedAmendment(
        None, first.stamp, first.start.fence,
        change_label(first.pins["repo"]["repo"], first.pins["target"]), first.start.source_card)


def replayed_first_action(card_id: str, workstream: str, unit: Optional[str], *, board: Optional[str], asked: RetryRoute
                          ) -> Optional[RetryRoute]:
    """The route of the Card ``card_id`` a replayed key names when it is a pinned decision's first action: it is then only
    read back, for exactly the same request. ``None`` for any other Card; ``ValueError`` when it proves no such action or
    ``asked`` or ``unit`` contradicts it. The Card's own stamp, its `commit_mark` or its spawn row names the decision."""
    cards, marks = _board_history(board, workstream)
    body = next((c["body"] for c in cards if str(c["id"]) == card_id), None)
    named = [parse_retry_decision_stamp(body), parse_amendment_stamp(body), *(d for _, d, card in marks if card == card_id),
             *(_spawned_under(r) for r in query_decisions_in_append_order(SPAWNS, workstream=workstream) if str(r["card_id"]) == card_id)]
    decision_id = next((str(d) for d in named if d), None)
    item = None if decision_id is None else retry_continuation(decision_id)
    if item is None:
        if parse_continuation_stamp(body) is not None:
            raise ValueError(f"the idempotency_key names Card {card_id}, whose Retry decision cannot be proven; nothing was created")
        return None
    found, first = settled_action(board, item.pins, item.decision_id)
    if found is None or card_id != str((first or {}).get("id")) and card_id not in [c for _, d, c in marks if d == decision_id]:
        return None
    if found.disposition != "queued":
        raise ContinuationRefused(found)
    if item.pins["unit"] != unit:
        raise ValueError(f"the idempotency_key names Card {card_id} of another Unit; nothing was created")
    return _require_route(item.pins, asked)


def continued_build(repo: Mapping[str, Any], first: FirstAction, decision_id: str, selected: Optional[SelectedRetry]) -> SelectedRetry:
    """The parts of the Build Card that continues the reviewed delivery, with those of the ``selected`` findings."""
    more = selected or SelectedRetry(first.route)
    return more._replace(route=first.route, section=render_continuation(first.pins, decision_id) + more.section,
                         publication=_publication(first.pins, resolve_publish_policy(repo=dict(repo))), reviewed=first.start)


def registered(pins: Mapping[str, Any]) -> dict[str, Any]:
    """The Repository the decision was made for, as it is registered now; `ContinuationRefused` when it is not."""
    repo = facade().get_repo(pins["repo"]["slug"])
    if repo is None or _registration(repo) != pins["repo"]:
        raise ContinuationRefused(Outcome("stale", "repository_changed", "the Repository's registration changed",
                                          release="review the current evidence with the owner"))
    bound_build_base(repo, pins["workstream"])  # an unusable integration branch refuses before anything is read
    return dict(repo)
