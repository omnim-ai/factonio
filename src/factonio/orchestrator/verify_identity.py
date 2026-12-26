"""The effective identity of one Verify request (`verification.rounds.review_key`), from the values its Cards use, and
the active round that already does that work (`active_round`)."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Optional

from ..config.config.specialists import brief_sha256, parse_roster
from ..foundation.ports import ChangeBase
from ..foundation.store_kanban import (KANBAN_WORKSTREAM_COLUMN, CardStateUnknown, check_card_creation,
                                       sqlite_problem)
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import SPECIALIST_PHASE, VERIFY_PHASES
from ..metrics.kpi import card_expected_head
from ..repos.forge import FORGE_ERRORS, inspect_forge_change_base, repo_identity
from ..repos.git_ops import is_local_only_repo
from ..repos.round_scope import ROUND_DECISIONS, round_records
from ..trail import (decision_seq, merge_only_rows, query_decisions_in_append_order, scrub_public,
                     specialist_reruns)
from ..verification.delivery_target import VerifyRound
from ..verification.merge_only import admissions, change_key, of_change
from ..verification.panel import card_targets, parse_unit_slug
from ..verification.panel_parts.stamps import card_header_block, classify_phase, parse_panel_tag, parse_specialist_stamp
from ..verification.review_correction import REVIEWED_BASE
from ..verification.rounds import (UNREADABLE_RERUN, ReviewLane, ReviewModel, ReviewPolicy, ReviewSpecialist, ReviewTarget, RoundCard,
                                   RoundRecord, RoundSubject, RoundTarget, controlling_evidence, decide_round,
                                   rerun_round_id, review_key, review_pins, unplaced_rerun_seq)
from ..verification.specialist_rerun import live_replacement
from .common import effective_ui
from .mechanical_verify import git_ok, mv_base_ref


def commit_of(path: str, ref: str) -> Optional[str]:
    """The full commit ``ref`` names in the checkout ``path``, ``None`` when it names none there."""
    return full_sha_or_none(git_ok(path, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]))


def _stage_line(provenance: Mapping[str, Optional[str]]) -> str:
    """The header line of a bound Workstream's Verify Card: which proof its round is (`VerifyRound.provenance`)."""
    return (f"- Verification stage: `{provenance['stage']}` (scope=`{provenance['scope']}`, base commit="
            f"`{provenance['base_sha']}`, binding revision=`{provenance['binding_revision']}`, "
            f"round=`{provenance['round_id']}`)\n")


def pin_review_base(repo: Mapping[str, Any], local: Optional[dict[str, str]],
                    verify_round: Optional[VerifyRound] = None) -> Optional[dict[str, str]]:
    """``local`` plus the one base its reviewers diff against, resolved once so the key and every Card share it:
    ``review_base_ref`` (``origin/<base>`` when the checkout has that tracking ref, else, or local-only, the local base)
    and its commit ``review_base``. Never asks the remote; ``ValueError`` when the ref resolves to no commit.
    A ``verify_round`` of a bound stage keeps the local base it resolved, and its Cards name that proof. A Change (``None``) is diffed by its forge
    (`pin_change_base`)."""
    if local is None:
        return None
    path, base = str(repo["path"]), local["base_branch"]
    ref, full = f"refs/heads/{base}", f"refs/heads/{base}"
    if verify_round is not None and verify_round.stage.base_sha is not None:
        return {**local, "review_base_ref": ref, "review_base": verify_round.stage.base_sha,
                "stage_line": _stage_line(verify_round.provenance(None))}
    if not is_local_only_repo(repo):
        tracking = f"refs/remotes/origin/{base}"
        found = git_ok(path, ["for-each-ref", "--format=%(refname)", tracking])
        if found is None or tracking in found.splitlines():  # an unreadable checkout is refused below, never guessed
            ref, full = f"origin/{base}", tracking
    commit = commit_of(path, full)
    if commit is None:
        raise ValueError(f"Verify created no Cards: the review base {ref!r} does not resolve to a commit in the "
                         "registered checkout. Fetch or create that branch there, then verify again.")
    return {**local, "review_base_ref": ref, "review_base": commit}


def pin_change_base(repo: Mapping[str, Any], change: Optional[int], head_sha: Any,
                    base_branch: Optional[str]) -> Optional[ChangeBase]:
    """The commits the forge's own diff of a numbered ``change`` compares, read live as its round is created (``None``
    for a local branch, or without a full ``head_sha``: that round has no key). ``ValueError`` when the forge cannot
    name them or no longer has the change at ``head_sha`` on ``base_branch``: a local ref is never used instead."""
    head = full_sha_or_none(head_sha)
    if change is None or head is None:
        return None
    try:
        live = inspect_forge_change_base(repo, change)
    except FORGE_ERRORS as exc:
        raise ValueError(f"Verify created no Cards: the live base commit of change {change} could not be read from its "
                         f"forge ({scrub_public(str(exc))}). Restore forge access, then verify again.") from exc
    if live.head_sha != head or base_branch not in (None, live.base_branch):
        raise ValueError(f"Verify created no Cards: change {change} is now at {live.head_sha} on {live.base_branch!r}, "
                         f"not {head} on {base_branch or live.base_branch!r}. Verify its current state.")
    return live


def review_target(ctx: Mapping[str, Any], repo: Mapping[str, Any], base_branch: Optional[str],
                  change_base: Optional[ChangeBase]) -> ReviewTarget:
    """The round's target: a Change's bases are what `pin_change_base` read, a local branch's the base Mechanical
    Verification checked and the one `pin_review_base` pinned."""
    info, local, stage = ctx["target_info"], ctx["common"]["local"], ctx["verify_round"].stage
    base_commit = review_base = None
    if local is not None:
        ref = mv_base_ref({"target_mode": info["target_mode"], "base_branch": local["base_branch"]})
        base_commit, review_base = stage.base_sha or commit_of(str(repo["path"]), ref), local["review_base"]
    elif change_base is not None:
        base_branch, base_commit = change_base.base_branch, change_base.base_sha
        review_base = change_base.diff_base_sha
    return ReviewTarget(
        repository=repo_identity(repo), workstream=ctx["workstream"], unit=ctx["unit"],
        parent=ctx["impl_card_id"] or None, change=ctx["pr"], branch=info["branch"], base_branch=base_branch,
        base_commit=base_commit, review_base=review_base, head_sha=info["head_sha"],
        binding_revision=stage.binding_revision)


def review_checks(ctx: Mapping[str, Any], gate: Mapping[str, Any], mode: Optional[Mapping[str, Any]], *, rigor: str,
                  has_ui: Any) -> dict[str, Any]:
    """The `ReviewPolicy` fields that are not reviewers. No earned ``mode`` is the full review it stands for."""
    return {
        "rigor": rigor, "ci_policy": gate.get("gate_verify_on_ci"),
        "has_ui": effective_ui(gate.get("receipt") or {}, has_ui),
        "diff_mode": "full" if mode is None else mode["diff_mode"],
        "exploratory_checks": not ctx["zero_scope"] and (mode is None or mode["exploratory_checks_required"] is not False),
    }


def _model(resolved: Mapping[str, Any]) -> ReviewModel:
    return ReviewModel(resolved.get("provider"), resolved.get("model"), resolved.get("reasoning_effort"))


def review_policy(ctx: Mapping[str, Any], lanes: Sequence[Mapping[str, Any]],
                  plan: Optional[Mapping[str, Any]]) -> ReviewPolicy:
    """The policy of a round with these ``lanes`` (``code_model`` / ``behavior_model`` as resolved for their Cards,
    ``None`` for a role the lane has no Card for) and specialist ``plan``."""
    entries = [] if plan is None else plan["entries"]
    return ReviewPolicy(
        **ctx["review_checks"],
        lanes=tuple(ReviewLane(*(None if lane[k] is None else _model(lane[k]) for k in ("code_model", "behavior_model")))
                    for lane in lanes),
        specialists=tuple(ReviewSpecialist(e["reviewer"]["id"], e["reviewer"]["role"], brief_sha256(e["reviewer"]["brief"]),
                                           _model(e["model"]["resolved"])) for e in entries))


def review_key_evidence(ctx: Mapping[str, Any], policy: ReviewPolicy) -> dict[str, Any]:
    """The additive ``spawn_verify`` evidence of what the round reviewed: its opaque ``review_key`` and, readable on
    their own, the base branch and its ``review_pins`` (`rounds.review_pins`: the commits compared and the digests of
    ``ctx["review_inputs"]``); ``{}`` for an unpinned round. Only the key decides reuse."""
    target: ReviewTarget = ctx["review_target"]
    key = review_key(target, policy)
    return {} if key is None else {"review_key": key, REVIEWED_BASE: target.base_branch, "review_pins": review_pins(
        base_commit=target.base_commit, diff_base_sha=target.review_base, inputs=ctx["review_inputs"])}


def _round_card(task: Mapping[str, Any], phase: str) -> RoundCard:
    """``task``'s facts from its trusted header only, so no brief or prior finding can name another target."""
    header = card_header_block(task["body"])
    pr, local = card_targets({"phase": phase, "body": header}, [], header=header)
    target, panel, reviewer = pr or local or {}, parse_panel_tag(header), parse_specialist_stamp(header)
    return RoundCard(id=str(task["id"]), status=str(task["status"]), phase=phase, repo=target.get("repo"),
                     unit=parse_unit_slug(header), change=target.get("number"), branch=target.get("branch"),
                     base_branch=target.get("base_branch"), head_sha=card_expected_head({"body": header}),
                     panel_id=panel["panel_id"] if panel else None,
                     reviewer=reviewer["reviewer_id"] if reviewer else None)


def _verify_cards(conn: sqlite3.Connection, workstream: str) -> dict[str, RoundCard]:
    """Every Code Check, Behavior Check and specialist Card of ``workstream`` in any status, from one read."""
    try:
        rows = conn.execute(f"SELECT id, title, status, skills, body FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ?",
                            (workstream,)).fetchall()
    except sqlite3.Error as exc:
        raise CardStateUnknown(f"the board kanban.db is {sqlite_problem(exc)} ({exc})", workstream) from None
    phases = [(dict(row), classify_phase(dict(row))) for row in rows]
    return {str(task["id"]): _round_card(task, phase) for task, phase in phases
            if phase in VERIFY_PHASES or phase == SPECIALIST_PHASE}


def _specialist_reruns(workstream: str) -> list[dict[str, Any]]:
    try:
        return specialist_reruns()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the Decision Trail trail.db is {sqlite_problem(exc)} ({exc})", workstream) from None


def _recorded_rounds(workstream: str, target: ReviewTarget, reruns: Sequence[Mapping[str, Any]]) -> list[RoundRecord]:
    """The Workstream's rounds in ``target``'s Repository, as the Merge Gate reads them (`round_scope.round_records`; a
    publication link may be recorded outside the Workstream), each with its reviewers' controlling Cards."""
    try:
        rows = query_decisions_in_append_order(ROUND_DECISIONS, workstream=None)
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the Decision Trail trail.db is {sqlite_problem(exc)} ({exc})", workstream) from None
    records = round_records(rows, target.repository.path, target.repository.slug, target.change)
    by_id = {str(row["id"]): row for row in rows}
    return [_with_attempts(r, by_id[r.decision_id], reruns, target.repository.path) for r in records
            if r.workstream == workstream]


def _with_attempts(record: RoundRecord, row: Mapping[str, Any], reruns: Sequence[Mapping[str, Any]],
                   repo: str) -> RoundRecord:
    """``record`` naming each reviewer's controlling Card, and every attempt's among its Cards. A reviewer whose
    attempts contradict each other has none, so its active round is never returned as whole."""
    mine = [r for r in reruns if rerun_round_id(r) == record.decision_id]
    evidence = controlling_evidence(row, parse_roster(record.evidence.get("specialists")), mine, repo=repo)
    return replace(record, evidence=evidence, card_ids=tuple(dict.fromkeys(
        (*record.card_ids, *(str(r["card_id"]) for r in mine)))))


def active_round(ctx: Mapping[str, Any], conn: Any, policy: ReviewPolicy,
                 plan: Optional[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The recorded evidence of the active round equivalent to this request under the required policy revision of its
    specialist ``plan`` (`decide_round`), ``None`` to create one.
    Call it and create under one `kanban_spawn_lock` hold on the round's board ``conn``. The creation gate's own check
    comes first, since returning a round creates no Card that would run it. A decision the stores cannot support is
    `CardStateUnknown`. The owner's resume always creates: it replaces unfinished work."""
    if ctx.get("resume_of") is not None:
        return None
    workstream = ctx["workstream"]
    check_card_creation(conn, workstream)
    target: ReviewTarget = ctx["review_target"]
    reruns, cards = _specialist_reruns(workstream), _verify_cards(conn, workstream)
    rounds = _recorded_rounds(workstream, target, reruns)
    waiting = live_replacement(rounds, RoundSubject(RoundTarget(target.repository.slug, target.change, target.branch),
                                                    target.workstream, target.unit), target.head_sha,
                               {str(r["card_id"]): rerun_round_id(r) for r in reruns}, cards)
    if waiting is not None:
        raise CardStateUnknown(f"no Verify Card was created: {waiting}", workstream)
    decision = decide_round(target, policy, None if plan is None else plan["policy_revision"], rounds, cards)
    if decision.refusal is not None:
        raise CardStateUnknown(f"no Verify Card was created: {decision.refusal}", workstream)
    if decision.reuse is None:
        return None
    _require_known_attempts(decision.reuse, reruns, workstream)
    _require_fresh(ctx["review_target"], decision.reuse, workstream)
    return decision.reuse.evidence


def _require_known_attempts(found: RoundRecord, reruns: Sequence[Mapping[str, Any]], workstream: str) -> None:
    """Refuse to reuse a round with reviewers that a rerun naming no round follows: the Merge Gate would not accept it."""
    lost, roster = unplaced_rerun_seq(reruns, workstream), parse_roster(found.evidence.get("specialists"))
    if not lost or roster is not None and not roster["reviewers"]:
        return
    try:
        followed = (decision_seq(found.decision_id) or 0) < lost
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the Decision Trail trail.db is {sqlite_problem(exc)} ({exc})", workstream) from None
    if followed:
        raise CardStateUnknown(f"no Verify Card was created: round {found.decision_id} is active for this request but "
                               f"{UNREADABLE_RERUN}, so which of its attempts count is unknown; let its active Cards finish "
                               "or archive them, then run Verify again", workstream)


def _require_fresh(target: ReviewTarget, found: RoundRecord, workstream: str) -> None:
    """Refuse to reuse a round from before the Change's newest merge-only Build: the Merge Gate would not accept it."""
    if target.change is None:
        return
    try:
        merged = of_change(admissions(merge_only_rows()), change_key(target.repository, target.change))
        stale = bool(merged) and (decision_seq(found.decision_id) or 0) < merged[-1].seq
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the merge-only Build records cannot be read ({exc})", workstream) from None
    if stale:
        raise ValueError(f"Verify created no Cards: active round {found.decision_id} started before this Change's "
                         "merge-only Build and cannot count for its merged head. Verify that Build's new head.")
