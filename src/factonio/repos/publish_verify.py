"""Fail-closed Verify / Panel state of a Change (read-only ``kanban.db`` + ``trail.db``): the verdicts of the round
governing the landing's Unit (`round_scope.read_landing_round`) bound to the live head, owner countersign acceptance and local-branch verification outcomes."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..metrics import card_targets, classify_phase
from ..foundation.store_kanban import (
    query_local_verify_cards,
    resolve_kanban_db_path,
    task_workstream,
)
from ..trail import get_decision, journey_acceptances, query_decisions_by_name_safe
from ..trail.countersign import (
    COUNTERSIGN_VERDICTS,
    countersign_covers,
    find_countersigns,
    latest_mechanical_verify_receipts,
    mechanical_verify_rows,
)
from ..foundation.validators import is_full_sha
from .absorption import exact_verified_head
from .forge import entry_checkout
from .round_scope import CardRuns as CardRuns
from .round_scope import LandingRound, landing_claim, read_landing_round
from ..verification.merge_only import freshness_problem
from ..verification.panel import (
    explicit_verify_verdict,
    load_panel_lanes,
    local_branch_verification_status,
    parse_json_dict,
    panel_roster,
    parse_panel_tag,
    recorded_lane_ids,
    recorded_panel_roster,
    summarize_panel,
    valid_mechanical_checks_receipt,
    verdict_bucket,
)
from ..verification.formal import validate_mechanical_verify_receipt
from ..harness.journey_receipt import (
    acceptance_receipt_errors, claims_acceptance, is_journey_receipt, journey_receipt_errors, receipt_base_ref,
)
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    INACTIVE_CARD_STATUSES,
    StateUnknown,
    canonical_or_legacy,
)
from .git_ops import remote_branch_commit, verify_commit, verify_patch_continuity
from .mechanical_checks import mechanical_checks_stand_in
from .merge_freshness import fresh_verify_facts, owes_fresh_verify
from .verify_stage import current_stage, stage_rigor
from ..verification.delivery_target import VerifyStage, proof_problem, route_problem
from ..verification.deferred_criteria import LAND_STORES, store_loss_refusal
from ..verification.land_gate import VerifyOutcome, held_refusal
from ..verification.rounds import SubjectClaim


TaskRuns = Sequence[tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]]


def _card_pr_matches(task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], repo: str, number: int) -> bool:
    try:
        pr, _local = card_targets(dict(task), [dict(r) for r in runs])
    except (TypeError, ValueError):
        return False  # malformed run metadata names no PR
    return pr is not None and bool(pr) and str(pr.get("repo") or "").lower() == repo and pr.get("number") == number


def _created_at(task: Mapping[str, Any]) -> float:
    ts = task.get("created_at")
    return float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts == ts else 0.0


def _newest_card_id(tasks: Sequence[Mapping[str, Any]]) -> Optional[str]:
    if not tasks:
        return None
    newest = max(tasks, key=lambda t: (_created_at(t), str(t.get("id") or "")))
    return str(newest.get("id") or "") or None


def infer_merge_trail_context(repo: str, pr_number: int, task_runs: TaskRuns) -> tuple[Optional[str], Optional[str]]:
    """Pure: ``(workstream, card_id)`` of the Kanban cards targeting ``repo#pr_number``.

    Fails closed to ``(None, None)`` unless exactly one distinct non-empty workstream matches. ``card_id``
    is the newest matching ``implement`` card, else the newest matching card (``created_at``, then id).
    """
    if not isinstance(repo, str) or not repo.strip() or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return None, None
    if pr_number < 1:
        return None, None
    target = repo.strip().lower()
    matches = [
        t for t, runs in task_runs
        if isinstance(t.get("workstream"), str) and t["workstream"].strip() and _card_pr_matches(t, runs, target, pr_number)
    ]
    workstreams = {task_workstream(t) for t in matches}
    if len(workstreams) != 1:
        return None, None
    impls = [t for t in matches if classify_phase(dict(t)) == "build"]
    return workstreams.pop(), _newest_card_id(impls) or _newest_card_id(matches)

# --- fail-closed Verify / Panel state for a PR (read-only kanban.db + trail.db) --------------------------------

_LANE_KEYS = {"code": ("verify_code_task_id", "verify_diff_task_id"),
              "behavior": ("verify_behavior_task_id", "verify_blackbox_task_id")}


def _card_verdict_refusal(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[str]:
    verdict = verdict_bucket(explicit_verify_verdict(runs))
    if task.get("status") == "done" and verdict == "pass":
        return None
    return f"Verify card {task.get('id')} is {task.get('status') or 'unknown'} with verdict {verdict or 'none'}"


def _panel_outcome(panel_id: str, evidence: Mapping[str, Any]) -> VerifyOutcome:
    """Fail-closed consensus over the roster of the active ``spawn_verify`` row itself (never re-queried); only a
    whole roster (`panel_roster`) whose every lane is done can be a countersignable ``reject`` / ``inconclusive``."""
    lanes = load_panel_lanes(resolve_kanban_db_path(), panel_ids=[panel_id]).get(panel_id, [])
    roster = panel_roster(evidence)
    if not roster.lane_ids:
        return VerifyOutcome(f"Verification panel {panel_id} has no recorded lane roster; consensus cannot be proven",
                             panel_round="none")
    summary = summarize_panel(panel_id, lanes, roster=roster)
    consensus = summary.get("consensus")
    if consensus == "pass" and summary.get("merge_allowed") is True:
        return VerifyOutcome(None, panel_round="pass")
    refusal = f"Verification panel {panel_id} consensus is {consensus}: {summary.get('reason')}"
    if consensus not in COUNTERSIGN_VERDICTS or roster.problem is not None or summary.get("missing_lane_ids") \
            or summary.get("completed_count") != summary.get("lane_count"):
        return VerifyOutcome(refusal, panel_round=str(consensus))
    workstreams = sorted({str(lane["workstream"]) for lane in lanes if lane.get("workstream")})
    return VerifyOutcome(refusal, panel_id=panel_id, panel_consensus=str(consensus), workstreams=tuple(workstreams),
                         panel_round=str(consensus))


def _failing_bucket(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[str]:
    """``reject`` / ``inconclusive`` for a ``done`` card with that explicit verdict, else ``None``."""
    bucket = verdict_bucket(explicit_verify_verdict(runs))
    return bucket if task.get("status") == "done" and bucket in COUNTERSIGN_VERDICTS else None


def _standard_round_outcome(evidence: Mapping[str, Any], cards: CardRuns) -> VerifyOutcome:
    """Every card the governing standard round spawned is ``done`` with an explicit ``pass`` (Behavior Check only when
    a Mechanical Checks receipt did not replace it); the first refusal in lane order decides the message, and the
    round is countersignable only when every non-passing lane is a done ``reject`` / ``inconclusive``."""
    by_id = {str(t["id"]): (t, runs) for t, runs in cards}
    lanes = ["code"] if evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY else ["code", "behavior"]
    refusals: list[str] = []
    verdicts: dict[str, str] = {}
    workstreams: set[str] = set()
    for lane in lanes:
        task_id = next((evidence[k] for k in _LANE_KEYS[lane] if evidence.get(k)), None)
        if task_id is None or str(task_id) not in by_id:
            refusals.append(f"Verification is incomplete: the {lane} check card {task_id or '(none)'} was not found")
            continue
        task, runs = by_id[str(task_id)]
        refusal = _card_verdict_refusal(task, runs)
        bucket = _failing_bucket(task, runs) if refusal is not None else None
        if bucket is not None:
            verdicts[str(task_id)] = bucket
            workstreams.add(task_workstream(task))
        refusals.extend([refusal] if refusal is not None else [])
    if not refusals:
        return VerifyOutcome(None)
    if len(verdicts) != len(refusals):
        return VerifyOutcome(refusals[0])
    if lanes == ["code"] and not _replaces_behavior_check(evidence):
        return VerifyOutcome(f"{refusals[0]}; the Mechanical Checks receipt replacing its Behavior Check is missing, "
                             "malformed or not passing")
    return VerifyOutcome(refusals[0], verdicts=verdicts, workstreams=tuple(sorted(workstreams - {""})))


def _replaces_behavior_check(ev: Mapping[str, Any]) -> bool:
    """Whether a ``mechanical_only`` round's evidence names no Behavior Check card and carries a passing
    `valid_mechanical_checks_receipt` (canonical ``mechanical_checks_receipt``, else legacy ``layer_a_receipt``)."""
    return (_first_id(ev, (*_LANE_KEYS["behavior"], "behavior_card_id", "blackbox_card_id")) is None
            and valid_mechanical_checks_receipt(canonical_or_legacy(ev, "mechanical_checks_receipt", "layer_a_receipt")))


_LEGACY_REQUIRED_PHASES = (("verify-code", "Code Check"), ("verify-behavior", "Behavior Check"))


def _newest_per_phase_refusal(cards: CardRuns) -> Optional[str]:
    """Legacy (no ``spawn_verify`` roster): both a Code Check and a Behavior Check are required, and the newest card
    of each must be ``done`` with an explicit ``pass``. Every card tied at a phase's newest ``created_at`` must pass:
    random task ids never order cards created in the same second."""
    for phase, label in _LEGACY_REQUIRED_PHASES:
        phase_cards = [c for c in cards if classify_phase(c[0]) == phase]
        if not phase_cards:
            return f"Verification is incomplete: no {label} card was found for this PR"
        newest_at = max(_created_at(task) for task, _ in phase_cards)
        for task, runs in sorted(phase_cards, key=lambda c: str(c[0].get("id") or "")):
            refusal = _card_verdict_refusal(task, runs) if _created_at(task) == newest_at else None
            if refusal is not None:
                return refusal
    return None


def _card_panel_ids(cards: CardRuns) -> list[str]:
    """Sorted Verification panel ids stamped on ``cards`` (`parse_panel_tag`)."""
    return sorted({str(tag["panel_id"]) for t, _ in cards if (tag := parse_panel_tag(t.get("body"))) is not None})


HeadBinding = Callable[[Any], Optional[str]]


def _verified_head_refusal(
    recorded: Any, *, live_head: Optional[str], allow_patch_continuity: bool, cwd: Optional[Path],
    base_branch: Optional[str], pinned: bool = False,
) -> Optional[str]:
    """Why a Verify verdict recorded for head ``recorded`` cannot vouch for the live PR head (``None`` when it can,
    or when nothing is recorded unless ``pinned``). A different head passes only with ``allow_patch_continuity`` and a
    local `git patch-id --stable` proof that it carries the identical verified patch."""
    if not isinstance(recorded, str) or not recorded.strip() or not live_head:
        return "the verdict records no head; an exact-head proof needs one" if pinned else None
    verified, live = recorded.strip().lower(), str(live_head).lower()
    if not is_full_sha(verified) or not is_full_sha(live):
        return "the verdict head or the live PR head is not a full commit SHA; re-verify"
    if verified == live:
        return None
    mismatch = f"the verdict was recorded for head {verified} but the live PR head is {live}"
    if not allow_patch_continuity:
        return f"{mismatch}; re-verify, or pass allow_patch_continuity=True for a mechanical rebase"
    if cwd is None:
        return f"{mismatch}; patch continuity needs a registered local checkout"
    base_ref = f"origin/{base_branch}" if base_branch else None
    continuity = verify_patch_continuity(cwd, verified, live, base_ref=base_ref)
    if continuity.get("continuous") is True:
        return None
    return f"{mismatch}; patch continuity not proven: {continuity.get('reason') or continuity.get('error')}"


def _run_head_sha(runs: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Full ``head_sha`` of the latest run, the one ``explicit_verify_verdict`` reads (never an earlier run's)."""
    meta = runs[-1].get("metadata") if runs else None
    try:
        meta = json.loads(meta) if isinstance(meta, str) else meta
    except ValueError:
        return None
    sha = meta.get("head_sha") if isinstance(meta, dict) else None
    return str(sha) if is_full_sha(sha) else None


# shortcut: mirrors the private, formal-pinned `verification._card_header_block` (pinned by a parity test);
# export a public helper from verification.py at its next formal sync and import that instead.
_SECTION_HEADING_RE = re.compile(r"^[ \t]*##(?:[ \t]|$)", re.MULTILINE)
_UNTRUSTED_HEADING_RE = re.compile(
    r"[ \t]*##[ \t]+(?:Request|Unit|Brief|Description|Problem|Instructions|Prior Institutional Memory)", re.IGNORECASE
)
_EXPECTED_HEAD_LABEL = "- Expected HEAD SHA:"


def card_header(body: Any) -> str:
    """The orchestrator-written card header: everything before the first ``##`` heading after the leading one
    (``""`` for non-strings or a body opening with a free-text heading)."""
    if not isinstance(body, str):
        return ""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    if _UNTRUSTED_HEADING_RE.match(text):
        return ""
    cut = next((m.start() for m in _SECTION_HEADING_RE.finditer(text) if m.start() > 0), len(text))
    return text[:cut]


def _header_expected_head(body: Any) -> tuple[bool, Optional[str]]:
    """``(stamped, sha)`` from the trusted header's ``- Expected HEAD SHA:`` lines only: ``(False, None)`` when
    there are none, the one lowercased full SHA they all name, else ``(True, None)`` (malformed or conflicting)."""
    values = [line.strip()[len(_EXPECTED_HEAD_LABEL):].strip() for line in card_header(body).splitlines()
              if line.strip().startswith(_EXPECTED_HEAD_LABEL)]
    if not values:
        return False, None
    shas = {v[1:-1].lower() if len(v) > 2 and v[0] == v[-1] == "`" else v.lower() for v in values}
    sha = shas.pop() if len(shas) == 1 else None
    return True, sha if is_full_sha(sha) else None


def _legacy_card_head_refusal(
    task: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], bind: HeadBinding,
) -> Optional[str]:
    """A header ``- Expected HEAD SHA:`` stamp binds the card (malformed or conflicting stamps refuse); an
    unstamped card binds its latest run's ``head_sha``, and one recording neither stays accepted."""
    stamped, head = _header_expected_head(task.get("body"))
    if stamped and head is None:
        return f"Verify card {task.get('id')}: ambiguous or malformed Expected HEAD SHA stamp in card header"
    refusal = bind(head if stamped else _run_head_sha(runs))
    return f"Verify card {task.get('id')}: {refusal}" if refusal is not None else None


def _legacy_head_refusal(cards: CardRuns, bind: HeadBinding) -> Optional[str]:
    """Each phase's newest legacy Code / Behavior Check that records a head must vouch for the live PR head."""
    for phase, _label in _LEGACY_REQUIRED_PHASES:
        phase_cards = [c for c in cards if classify_phase(c[0]) == phase]
        newest_at = max((_created_at(task) for task, _ in phase_cards), default=None)
        for task, runs in phase_cards:
            refusal = _legacy_card_head_refusal(task, runs, bind) if _created_at(task) == newest_at else None
            if refusal is not None:
                return refusal
    return None


def _recorded_head(value: Any) -> Optional[str]:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _active_round_outcome(row: Mapping[str, Any], cards: CardRuns, bind: HeadBinding) -> VerifyOutcome:
    evidence = row["evidence"]
    panel_id = evidence.get("panel_id")
    verdict = _panel_outcome(str(panel_id), evidence) if panel_id else _standard_round_outcome(evidence, cards)
    if verdict.refusal is not None:
        return replace(verdict, round_head_sha=_recorded_head(evidence.get("head_sha")))
    head = bind(evidence.get("head_sha"))
    return replace(verdict, refusal=f"Verification round: {head}" if head is not None else None)


def round_refusal(row: Mapping[str, Any], cards: CardRuns, head: str) -> Optional[str]:
    """Why the recorded round ``row`` alone does not pass exactly ``head``; ``cards`` holds at least its Cards."""
    bind = head_binding(head, allow_patch_continuity=False, cwd=None, base_branch=None, pinned=True)
    return _active_round_outcome(row, cards, bind).refusal


def head_binding(
    live_head: Optional[str], *, allow_patch_continuity: bool, cwd: Optional[Path], base_branch: Optional[str],
    pinned: bool = False,
) -> HeadBinding:
    def bind(recorded: Any) -> Optional[str]:
        return _verified_head_refusal(recorded, live_head=live_head, allow_patch_continuity=allow_patch_continuity,
                                      cwd=cwd, base_branch=base_branch, pinned=pinned)
    return bind


def verify_state_refusal(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None, claim: Optional[SubjectClaim] = None,
) -> Optional[str]:
    """`verify_state_outcome`'s ``refusal`` alone."""
    return verify_state_outcome(full_repo, pr_number, head_sha=head_sha, allow_patch_continuity=allow_patch_continuity,
                                cwd=cwd, base_branch=base_branch, claim=claim).refusal


def _stale_merge(full_repo: str, pr_number: int, found: LandingRound, live_head: Optional[str]) -> Optional[str]:
    """Why the governing round is not the fresh Verify a merge-only Build of this Change requires, else ``None``."""
    try:
        facts = fresh_verify_facts(full_repo, pr_number, found)
    except ValueError:
        return "the merge-only Build records of this Change could not be read; refusing to merge"
    return None if facts is None else freshness_problem(facts, None if live_head is None else live_head.lower())


def patch_pass_carries(full_repo: str, change_id: int) -> bool:
    """Whether patch continuity may carry a pass of this Change to another head at all: never after a merge-only Build."""
    return not owes_fresh_verify(full_repo, change_id)


def verify_state_outcome(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None,
    claim: Optional[SubjectClaim] = None, found: Optional[LandingRound] = None, pinned: bool = False,
) -> VerifyOutcome:
    """Why existing Verify / Panel state for ``full_repo#pr_number`` forbids a merge, or ``None`` when there is none
    or it passes. Cards and rounds are matched by the PR identity, then narrowed to the one Unit ``claim`` names or the
    evidence proves (`round_scope.read_landing_round`): several possible Units, or a claim the evidence contradicts,
    refuse, so a caller can never hide state. Any active Verification card not proven another Unit's is pending; the
    Unit's last appended active ``spawn_verify`` round decides (a panel by fail-closed consensus over its recorded
    roster, a standard pair by each card's explicit verdict), never an older one. Without a recorded round, panel-stamped cards refuse (no roster proves consensus) and unpaneled legacy cards need the newest
    Code Check and Behavior Check (whatever their status) to be ``done`` passes; no matching cards at all is an
    ``untracked`` outcome (no refusal, nothing verified). A verdict that records a head SHA (the round's ``head_sha``, a legacy card's stamp or run metadata) must
    match the live ``head_sha`` unless ``allow_patch_continuity`` proves a mechanical rebase in ``cwd``. Unreadable
    state refuses. Strictly read-only. Only the governing round's rejected / inconclusive verdict or consensus
    carries a countersignable failing set (`VerifyOutcome`); every other refusal carries none. ``found`` is the
    `LandingRound` the caller already read (``None``: read it here). ``pinned`` also refuses a deciding
    verdict or round that records no head (positive exact-head proof, `absorption.exact_verified_head`). After a
    merge-only Build only a fresh round of its merged head can pass (`verification.merge_only.freshness_problem`)."""
    if found is None:
        found = read_landing_round(full_repo, {"pr_number": pr_number}, claim)
    if not found.readable:
        return VerifyOutcome(_UNREADABLE)
    if found.refusal is not None and found.subject is None:
        return VerifyOutcome(found.refusal)
    bind = head_binding(head_sha, allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=base_branch,
                        pinned=pinned or found.needs_head)
    outcome = _unit_outcome(found, full_repo, pr_number, bind, head_sha=head_sha, base_branch=base_branch)
    stale = _stale_merge(full_repo, pr_number, found, head_sha)
    if stale is not None:  # a missing fresh Verify is no Verdict: no failing set, so no countersign covers it
        return VerifyOutcome("; ".join(w for w in (stale, found.refusal, outcome.refusal) if w))
    if found.refusal is not None:  # another Workstream's review: its own refusal is named, its pass never used
        return VerifyOutcome("; ".join(w for w in (found.refusal, outcome.refusal) if w))
    return outcome


_UNREADABLE = "Verification state for this PR could not be read; refusing to merge"
_RETIRED = "every recorded Verify round of this Unit is superseded; run Verify again"


def _round_problem(found: LandingRound) -> Optional[str]:
    """Why the governing round cannot be judged at all (`LandingRound.problem`), or a local-first round's Cards are gone."""
    if found.problem is not None or found.row is None or not found.linked:
        return found.problem
    return store_loss_refusal(dict.fromkeys(LAND_STORES), tracked=True, on_board=found.on_board,
                              named=frozenset(_round_card_ids(found.row["evidence"])))


def _unit_outcome(found: LandingRound, full_repo: str, pr_number: int, bind: HeadBinding, *, head_sha: Optional[str],
                  base_branch: Optional[str]) -> VerifyOutcome:
    """`verify_state_outcome` of the one Unit ``found`` proves."""
    mine, row = found.cards, found.row
    active = sorted(str(t["id"]) for t, _ in mine if t.get("status") not in INACTIVE_CARD_STATUSES)
    if active:
        return VerifyOutcome(f"Verification is pending: card(s) {', '.join(active)} are still active")
    problem = _round_problem(found)
    if problem is not None:
        return VerifyOutcome(problem)
    if row is not None:
        outcome = _active_round_outcome(row, mine, bind)
        refs = _receipt_refs(row["evidence"], [r for t, r in mine if str(t["id"]) in _round_card_ids(row["evidence"])])
        return replace(_mechanical_verify_hold(outcome, full_repo, pr_number, live_head=head_sha,
                                               base_branch=base_branch, refs=refs,
                                               workstreams=(str(row.get("workstream") or ""), *outcome.workstreams)),
                       round_id=str(row["id"]))
    if found.subject is None:
        return VerifyOutcome(None, untracked=True)
    return VerifyOutcome(_unrostered_refusal(found, bind))


def _unrostered_refusal(found: LandingRound, bind: HeadBinding) -> Optional[str]:
    """A reviewed Unit without an active round: only Cards from before rosters were recorded can still pass."""
    panels = _card_panel_ids(found.cards)
    if panels:
        return (f"Verification panel(s) {', '.join(panels)} have no active spawn_verify roster for this "
                "PR; consensus cannot be proven")
    if found.retired:
        return _RETIRED
    return _newest_per_phase_refusal(found.cards) or _legacy_head_refusal(found.cards, bind)


def exact_head_proof(full_repo: str, change_id: Any, outcome: VerifyOutcome, *, head_sha: Any,
                     base_branch: Optional[str], countersigned: bool, allow_patch_continuity: bool,
                     claim: Optional[SubjectClaim] = None) -> Optional[str]:
    """The landed head a parent's Verify positively proves, for absorption only: ``head_sha`` when the gate's
    ``outcome`` is a clean exact pass there and a re-read requiring every deciding Verdict, or the round, to name
    exactly that head (`verify_state_outcome` ``pinned``), from the same round of the same ``claim``, passes too; else ``None``. A legacy Verdict
    that recorded no head still lands its Change but proves no head."""
    proven = exact_verified_head(outcome, countersigned=countersigned, head_sha=head_sha,
                                 allow_patch_continuity=allow_patch_continuity)
    if proven is None or isinstance(change_id, bool) or not isinstance(change_id, int):
        return None
    pinned = verify_state_outcome(full_repo, change_id, head_sha=proven, base_branch=base_branch, claim=claim, pinned=True)
    if pinned.round_id != outcome.round_id:
        return None
    return exact_verified_head(pinned, countersigned=False, head_sha=proven, allow_patch_continuity=False)


_RECEIPT_REF_KEYS = ("mechanical_verify_decision_id", "phase_3a_decision_id", "mechanical_verify_receipt")


def _round_card_ids(evidence: Mapping[str, Any]) -> set[str]:
    """Every Code / Behavior Check card id a round's evidence names (standard lanes and panel roster)."""
    keys = (*_LANE_KEYS["code"], *_LANE_KEYS["behavior"])
    return {str(evidence[k]) for k in keys if evidence.get(k) is not None} | set(recorded_lane_ids(evidence))


def _receipt_refs(evidence: Mapping[str, Any], card_runs: Sequence[list[dict[str, Any]]]) -> list[str]:
    """Every Mechanical Verification receipt id a round references: on its own evidence or on its cards' latest run
    metadata (an embedded receipt object is not a reference; any other non-null value is, so a malformed one fails)."""
    sources = [evidence, *(parse_json_dict(runs[-1].get("metadata")) for runs in card_runs if runs)]
    return sorted({str(src[k]) for src in sources for k in _RECEIPT_REF_KEYS
                   if src.get(k) is not None and not isinstance(src[k], Mapping)})


def _receipt_integrity(full_repo: str, change_id: Any, heads: Sequence[str], base_branch: Optional[str],
                       refs: Sequence[str], workstreams: Sequence[str],
                       stage: Optional[VerifyStage] = None) -> Optional[str]:
    """Why the Mechanical Verification receipts a round references (or any receipt row of its Workstreams or repo)
    forbid a countersign: unreadable `trail.db` or evidence, or a referenced receipt that is missing, superseded or
    not a passing receipt for this exact target at one of ``heads`` (and, with a ``stage``, of exactly that proof);
    ``None`` otherwise."""
    found = mechanical_verify_rows(refs, repo=full_repo, workstreams=workstreams)
    if found is None:
        return "the Mechanical Verification receipts could not be read"
    referenced, unreadable = found
    if unreadable:
        return f"Mechanical Verification receipt(s) {', '.join(sorted(unreadable))} have unreadable evidence"
    target: dict[str, Any] = {"branch": change_id} if isinstance(change_id, str) else {"pr_number": change_id}
    mode = "local" if isinstance(change_id, str) else "pr"
    for ref in refs:
        row = referenced.get(ref)
        if row is None or row["evidence"] is None or row.get("is_superseded") is not False or not any(
                validate_mechanical_verify_receipt(row["evidence"], target_mode=mode, head_sha=head,
                                                   base_branch=base_branch, **target)[0] for head in heads) \
                or stage is not None and proof_problem(row["evidence"], stage) is not None:
            return "a Mechanical Verification receipt the round references is missing, superseded or not passing"
    return None


def failing_receipt(full_repo: str, change_id: Any, head: str, base_branch: Optional[str],
                    own: Optional[tuple[str, Any, VerifyStage]] = None) -> Optional[str]:
    """Why the latest Mechanical Verification receipts of (repo, Change) at ``head`` (one per workstream and unit)
    forbid a countersign: unreadable, superseded, or not a passing receipt for exactly that target; ``None`` when
    every one passes or there is none. ``own`` (a bound round's Workstream, Unit and stage) judges only the latest
    receipt of that scope."""
    target: dict[str, Any] = {"branch": change_id} if isinstance(change_id, str) else {"pr_number": change_id}
    try:
        rows = latest_mechanical_verify_receipts(
            full_repo, change_id, head, only=None if own is None else lambda ev: route_problem(ev, own[2]) is None)
    except ValueError:
        rows = None
    if rows is None:
        return f"the Mechanical Verification receipts at {head} could not be read"
    if own is not None:
        rows = [r for r in rows if (r.get("workstream"), r["evidence"].get("unit")) == own[:2]]
    for row in rows:
        if row.get("is_superseded") is not False or not validate_mechanical_verify_receipt(
                row["evidence"], target_mode="local" if isinstance(change_id, str) else "pr", head_sha=head,
                base_branch=base_branch, **target)[0]:
            return f"the latest Mechanical Verification receipt {row['id']} at {head} does not pass"
    return None


def _mechanical_verify_hold(
    outcome: VerifyOutcome, full_repo: str, change_id: Any, *, live_head: Optional[str], base_branch: Optional[str],
    refs: Sequence[str] = (), workstreams: Sequence[str] = (),
) -> VerifyOutcome:
    """``outcome`` without its failing set (and with a ``hold``) when a Mechanical Verification receipt the round
    references (``refs``) or any receipt of its ``workstreams`` / repo is unusable (`_receipt_integrity`), or a latest
    exact-target receipt at the live or the round's head fails: a countersign never covers a Mechanical Verification
    failure."""
    if not outcome.countersignable:
        return outcome
    heads = [str(h).lower() for h in dict.fromkeys(h for h in (live_head, outcome.round_head_sha) if is_full_sha(h))]
    integrity = _receipt_integrity(full_repo, change_id, heads, base_branch, refs, workstreams)
    for why in (integrity, *(failing_receipt(full_repo, change_id, head, base_branch) for head in heads)):
        if why is not None:
            return VerifyOutcome(outcome.refusal, hold=f"A countersign never covers a Mechanical Verification "
                                 f"failure: {why}", round_head_sha=outcome.round_head_sha,
                                 panel_round=outcome.panel_round)
    return outcome



def countersign_acceptance(
    outcome: VerifyOutcome, *, full_repo: str, change_id: Any, live_head: Optional[str], bind: HeadBinding,
) -> Optional[str]:
    """The id of the newest unsuperseded owner ``countersign_rejection`` covering ``outcome``'s failing set, pinned
    to the round's head and to ``live_head`` (or, through ``bind``, to a head proven rebase-equivalent to it);
    ``None`` when there is none, the outcome is not countersignable or `trail.db` is unreadable (fail closed)."""
    if not outcome.countersignable or not is_full_sha(live_head):
        return None
    try:
        rows = find_countersigns(full_repo, change_id) or []
    except ValueError:
        return None
    for row in rows:
        head = row["evidence"].get("head_sha")
        if outcome.round_head_sha is not None and _recorded_head(head) != outcome.round_head_sha:
            continue
        if countersign_covers(row, repo=full_repo, change_id=change_id, head_sha=head,
                              failing_card_ids=outcome.failing_card_ids, panel_id=outcome.panel_id) \
                and bind(head) is None:
            return str(row["id"])
    return None


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _current_base_commit(local: bool, base_branch: Optional[str], cwd: Optional[Path]) -> Optional[str]:
    """The base commit a journey receipt must match at landing: a local branch's ``refs/heads/<base>``, else the
    forge's ``<base>`` read live from ``origin`` (never the possibly unfetched ``origin/<base>``); ``None`` fails
    closed."""
    if cwd is None or not base_branch:
        return None
    try:
        return verify_commit(cwd, receipt_base_ref("local", base_branch)) if local \
            else remote_branch_commit(cwd, "origin", base_branch)
    except (OSError, subprocess.SubprocessError):
        return None


def journey_receipt_refusal(full_repo: str, change_id: Any, heads: Sequence[Any], base_branch: Optional[str],
                            cwd: Optional[Path], *, base_sha: Optional[str] = None,
                            merged_on: Optional[date] = None) -> Optional[str]:
    """Why the latest journey Mechanical Verification receipt of (repo, Change) at one of ``heads`` forbids landing
    today (``merged_on``: the UTC day of a merge that already happened, for its ceilings) against the current base commit
    (``base_sha`` when the caller read it, else `_current_base_commit` from ``cwd``) (`journey_receipt_errors`: stale, malformed
    or failed journey evidence, or an unresolvable base); unreadable receipts refuse. A newer receipt without journey
    fields (a CI-blocked rerun) never hides it. A receipt recording an owner-accepted journey loosening lands only
    while that acceptance is still active for its head and bound to the current base (`acceptance_receipt_errors`).
    ``None`` when every such receipt is fresh or none carries journey evidence (legacy receipts are never judged)."""
    journey: list[dict[str, Any]] = []
    for head in dict.fromkeys(str(h).lower() for h in heads if is_full_sha(h)):
        try:
            rows = latest_mechanical_verify_receipts(
                full_repo, change_id, head, only=lambda ev: is_journey_receipt(ev) or claims_acceptance(ev))
        except ValueError:
            rows = None
        if rows is None:
            return f"the Mechanical Verification receipts at {head} could not be read"
        journey += rows
    if not journey:
        return None
    base = base_sha or _current_base_commit(isinstance(change_id, str), base_branch, cwd)
    for row in journey:
        ev = row["evidence"]
        errors = journey_receipt_errors(ev, as_of=utc_today(), base_sha=base, merged_on=merged_on) + acceptance_receipt_errors(
            ev, journey_acceptances(full_repo, ev.get("head_sha")) if claims_acceptance(ev) else [], base)
        if errors:
            return f"Mechanical Verification receipt {row['id']} cannot land: {errors[0]}"
    return None


def verify_gate(
    full_repo: str, change_id: int, *, live_head: str, allow_patch_continuity: bool, cwd: Optional[Path],
    base_branch: Optional[str], claim: Optional[SubjectClaim] = None,
) -> tuple[Optional[str], VerifyOutcome]:
    """``(countersign id, outcome)`` of a numbered Change's Verify gate at ``live_head`` for the Unit ``claim`` names: the outcome's refusal stands
    unless an owner countersign (its id) covers exactly its rejected / inconclusive failing set. A stale journey
    receipt at the live head or the governing round's head (`journey_receipt_refusal`) refuses first; no countersign
    covers it."""
    found = read_landing_round(full_repo, {"pr_number": change_id}, claim)  # one read: the journey check and the verdict
    round_head = found.row["evidence"].get("head_sha") if found.row is not None else None
    journey = journey_receipt_refusal(full_repo, change_id, [live_head, round_head], base_branch, cwd)
    if journey is not None:
        return None, VerifyOutcome(journey)
    bind = head_binding(live_head, allow_patch_continuity=allow_patch_continuity, cwd=cwd, base_branch=base_branch)
    outcome = verify_state_outcome(full_repo, change_id, head_sha=live_head, allow_patch_continuity=allow_patch_continuity,
                                   cwd=cwd, base_branch=base_branch, found=found)
    if outcome.refusal is None:
        return None, outcome
    return countersign_acceptance(outcome, full_repo=full_repo, change_id=change_id, live_head=live_head,
                                  bind=bind), outcome

def local_verification_refusal(
    full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
    exclude: Collection[str] = (),
) -> tuple[Optional[str], dict[str, Any]]:
    """``(why the exact (repo, branch, head_sha) is not locally verified against target_base or None, status)``."""
    status = local_branch_verification_status(
        resolve_kanban_db_path(), repo=full_repo, branch=branch, head_sha=sha, workstream=workstream,
        exclude=exclude,
    )
    if status.get("verified") is not True:
        return f"Not locally verified at {sha}: {status.get('reason')}", status
    if target_base != status.get("base_branch"):
        return f"base_branch {target_base!r} differs from the verified base {status.get('base_branch')!r}", status
    return None, status


def _local_failing_outcome(refusal: str, status: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]],
                           mechanical_checks_pass: Callable[[set[str]], bool]) -> VerifyOutcome:
    """The countersignable failing set of a local branch's refused verification: a standard round whose cards are all
    ``done`` passes or ``reject`` / ``inconclusive`` (the ``blockers``) with a Code Check and either a Behavior Check
    card or passing Mechanical Checks standing in for it (``mechanical_checks_pass`` over the Code Check card ids), or
    a panel whose rostered consensus is ``reject`` / ``inconclusive`` with every lane done; anything else carries none."""
    lanes = [lane for lane in status.get("lanes") or [] if isinstance(lane, Mapping)]
    by_id = {str(t.get("id")): t for t in tasks}
    if status.get("consensus") not in COUNTERSIGN_VERDICTS or not lanes or any(
            lane.get("status") != "done" for lane in lanes):
        return VerifyOutcome(refusal)
    if status.get("mode") == "panel":
        return _local_panel_outcome(refusal, status, lanes, by_id)
    standard = [lane for lane in lanes if not lane.get("panel_id")]
    buckets = {str(lane["task_id"]): verdict_bucket(lane.get("verdict")) for lane in standard}
    code_ids = {str(lane["task_id"]) for lane in standard if lane.get("phase") == "verify-code"}
    behavior = any(lane.get("phase") == "verify-behavior" for lane in standard)
    if not code_ids or any(b not in ("pass", *COUNTERSIGN_VERDICTS) for b in buckets.values()) \
            or not (behavior or mechanical_checks_pass(code_ids)):
        return VerifyOutcome(refusal)
    failing = {card: str(b) for card, b in buckets.items() if b in COUNTERSIGN_VERDICTS}
    return VerifyOutcome(refusal, verdicts=failing, workstreams=_card_workstreams(by_id, list(failing)))


def _local_panel_outcome(refusal: str, status: Mapping[str, Any], lanes: list[Mapping[str, Any]],
                         by_id: Mapping[str, Mapping[str, Any]]) -> VerifyOutcome:
    panel_id = str(status.get("panel_id") or "")
    members = [str(lane["task_id"]) for lane in lanes if panel_id and lane.get("panel_id") == panel_id]
    workstreams = _card_workstreams(by_id, members)
    roster = recorded_panel_roster(panel_id, [{"workstream": ws} for ws in workstreams]) if members else None
    if roster is None or roster.problem is not None or not set(roster.lane_ids) <= set(members):
        return VerifyOutcome(refusal)  # an unknown or broken roster or a missing lane never proves the consensus
    return VerifyOutcome(refusal, panel_id=panel_id, panel_consensus=str(status["consensus"]), workstreams=workstreams,
                         panel_round=str(status["consensus"]))


def _card_workstreams(by_id: Mapping[str, Mapping[str, Any]], card_ids: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({task_workstream(by_id[c]) for c in card_ids if c in by_id} - {""}))


def _first_id(evidence: Mapping[str, Any], keys: Sequence[str]) -> Optional[str]:
    return next((str(evidence[k]) for k in keys if evidence.get(k) is not None), None)


def _local_mechanical_checks_pass(code_ids: set[str], *, branch: str, base_branch: Optional[str], sha: str,
                                 workstream: Optional[str]) -> bool:
    """`mechanical_checks_stand_in` over the unsuperseded rounds; an unreadable `trail.db` is ``False`` (fail closed)."""
    rows = query_decisions_by_name_safe("spawn_verify", workstream=workstream or None, phase="verify",
                                        include_superseded=False)
    return mechanical_checks_stand_in(rows or [], code_ids, branch=branch, base_branch=base_branch, sha=sha)


def local_verify_outcome(
    full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
    claim: Optional[SubjectClaim] = None, *, moved_base: bool = False,
) -> VerifyOutcome:
    """`local_verification_refusal` of the one Unit ``claim`` (default: ``workstream`` alone) names, as a `VerifyOutcome`
    (round head ``sha``) with its countersignable failing set, held by a failing latest exact-target Mechanical
    Verification receipt. The Unit's governing round decides, in append order: a governing Panel is the only Panel
    judged, and no older pass or older failing set stands in for that round (`_local_round_problem`). An older standard
    rejection at ``sha`` still blocks beside it, unless it judged another integration binding or base commit. The round
    must also be the proof the Workstream's integration binding asks for now (`_stage_problem`); with ``moved_base`` a fork
    Unit's round counts for the base commit it recorded, wherever the base is now."""
    found = read_landing_round(full_repo, {"branch": branch}, claim or landing_claim(workstream))
    if not found.readable:
        return VerifyOutcome("Verification state for this branch could not be read; refusing to land")
    if found.subject is None and found.refusal is not None:
        return VerifyOutcome(found.refusal)
    if found.subject is not None and found.refusal is None:
        workstream = found.subject.workstream or None
    refusal, status = local_verification_refusal(full_repo, branch, sha, target_base, workstream,
                                                 found.foreign | found.replaced | found.outdated)
    if found.refusal is not None:
        return VerifyOutcome("; ".join(w for w in (found.refusal, refusal) if w))
    outcome = _local_status_outcome(full_repo, branch, sha, target_base, workstream, refusal, status, found.row)
    problem = None
    if refusal is None or outcome.countersignable:
        problem = _local_round_problem(found, sha, target_base, outcome) \
            or _stage_problem(full_repo, branch, sha, target_base, workstream, found, moved_base=moved_base)
    return outcome if problem is None else VerifyOutcome(f"Not locally verified at {sha}: {problem}",
                                                         round_id=outcome.round_id)


def unit_proof(full_repo: str, branch: str, sha: str, base: str, workstream: str, *, moved_base: bool = False
               ) -> tuple[Optional[str], dict[str, Any]]:
    """``(why not, what proves it)``: the round that passes ``branch`` at ``sha`` as the proof the integration binding of
    ``workstream`` asks for now (`local_verify_outcome`): against the current commit of the local ``base``, or with
    ``moved_base`` against the one the round recorded."""
    outcome = local_verify_outcome(full_repo, branch, sha, base, workstream, moved_base=moved_base)
    row = get_decision(outcome.round_id) if outcome.refusal is None and outcome.round_id else None
    if row is None:
        return outcome.refusal or f"Not locally verified at {sha}: no Verify round is recorded for it", {}
    return None, round_proof(row)


def round_proof(row: Mapping[str, Any]) -> dict[str, Any]:
    """What a delivery records of the ``spawn_verify`` ``row`` that proves it."""
    return {"verified": True, "round_id": str(row["id"]),
            **{k: row["evidence"].get(k) for k in ("stage", "unit", "base_branch", "base_sha", "binding_revision",
                                                   "mechanical_verify_decision_id")}}


def local_verify_gate(full_repo: str, branch: str, sha: str, base: Optional[str], workstream: Optional[str],
                      card_id: Optional[str] = None) -> tuple[Optional[str], VerifyOutcome]:
    """``(countersign id, outcome)`` of a local branch's verification at exactly ``sha`` against ``base``, refused
    first (no countersign covers it) by a stale journey receipt at ``sha`` (`journey_receipt_refusal`)."""
    journey = journey_receipt_refusal(full_repo, branch, [sha], base, entry_checkout(get_repo(full_repo)))
    if journey is not None:
        return None, VerifyOutcome(journey)
    outcome = local_verify_outcome(full_repo, branch, sha, base, workstream, landing_claim(workstream, card_id))
    if outcome.refusal is None:
        return None, outcome
    bind = head_binding(sha, allow_patch_continuity=False, cwd=None, base_branch=base)
    return countersign_acceptance(outcome, full_repo=full_repo, change_id=branch, live_head=sha, bind=bind), outcome


def local_gate_refusal(full_repo: str, branch: str, sha: str, base: Optional[str], workstream: Optional[str],
                       card_id: Optional[str]) -> Optional[str]:
    accepted, outcome = local_verify_gate(full_repo, branch, sha, base, workstream, card_id)
    return None if accepted else held_refusal(outcome)


def _local_round_problem(found: LandingRound, sha: str, target_base: Optional[str],
                         judged: VerifyOutcome) -> Optional[str]:
    """Why a local branch's governing round forbids using ``judged``, the outcome of the branch's Cards at ``sha``: the
    round is unknown, incomplete or for another head or base, whatever its verdict, or it is a completed rejection whose
    failing set ``judged`` does not name (Cards are read by creation time, which a clock step can reverse)."""
    problem = _round_problem(found)
    if problem is not None or found.row is None:
        return problem or (_RETIRED if found.retired else None)
    base = found.row["evidence"].get("base_branch")
    if base not in (None, target_base):
        return f"the Verify round {found.row['id']} reviewed base {base!r}, not {target_base!r}"
    bind = head_binding(sha, allow_patch_continuity=False, cwd=None, base_branch=target_base, pinned=found.needs_head)
    outcome = _active_round_outcome(found.row, found.cards, bind)
    if not outcome.countersignable:
        evidence = found.row["evidence"]
        if outcome.refusal is None and evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY \
                and not _replaces_behavior_check(evidence):
            return f"the Mechanical Checks receipt of Verify round {found.row['id']} is missing, malformed or not passing"
        return outcome.refusal
    head = bind(found.row["evidence"].get("head_sha"))  # that status reads only Cards at ``sha``, so it would miss this
    if head is not None:
        return f"Verification round: {head}"
    named = judged.panel_id == outcome.panel_id and outcome.verdicts.keys() <= judged.verdicts.keys()
    return None if named else outcome.refusal


def _stage_problem(full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
                   found: LandingRound, *, moved_base: bool = False) -> Optional[str]:
    """Why the governing round is not the proof its Workstream's integration binding asks for now: another stage, binding
    revision or base commit, or a binding that cannot be established. A bound stage needs a recorded round (`bound_round_problem`)."""
    entry = get_repo(full_repo)
    if entry is None or workstream is None:
        return None  # only a registered Repository's Workstream can be bound
    evidence = {} if found.row is None else found.row["evidence"]
    try:
        stage = current_stage(entry, workstream, {"branch": branch, "base_branch": str(target_base)},
                              None if found.subject is None else found.subject.unit)
    except (StateUnknown, sqlite3.Error, OSError, ValueError, subprocess.SubprocessError) as exc:
        return str(exc)
    if found.row is None and stage.bound:
        return "no Verify round is recorded for it"
    if moved_base and stage.stage == "unit" and is_full_sha(evidence.get("base_sha")):
        stage = replace(stage, base_sha=evidence["base_sha"])
    why = proof_problem(evidence, stage)
    if why is not None:
        return f"Verify round {found.row['id'] if found.row else '(none)'} does not count: {why}; run Verify again"
    return bound_round_problem(entry, branch, sha, workstream, evidence, stage) if stage.bound else None


def rigor_problem(entry: Mapping[str, Any], evidence: Mapping[str, Any]) -> Optional[str]:
    """Why a round of a bound Workstream is below the Repository's rigor."""
    needed = stage_rigor(VerifyStage("combined"), str(entry["slug"]), None)
    return "the Repository requires a high-rigor Panel round" if needed == "high" and evidence.get("rigor") != "high" else None


def bound_round_problem(entry: Mapping[str, Any], branch: str, sha: str, workstream: str, evidence: Mapping[str, Any],
                        stage: VerifyStage) -> Optional[str]:
    """Why a bound round lacks the Repository's rigor or its own current, passing Mechanical Verification receipt."""
    low = rigor_problem(entry, evidence)
    if low is not None:
        return low
    receipt, repo = evidence.get("mechanical_verify_decision_id"), str(entry["repo"])
    if not receipt:
        return "its round records no Mechanical Verification receipt"
    return _receipt_integrity(repo, branch, [sha], stage.base_branch, [str(receipt)], [workstream], stage) \
        or failing_receipt(repo, branch, sha, stage.base_branch, (workstream, evidence.get("unit"), stage))


def _local_status_outcome(
    full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
    refusal: Optional[str], status: Mapping[str, Any], row: Optional[Mapping[str, Any]],
) -> VerifyOutcome:
    """The `VerifyOutcome` of a local branch's verification ``status``, on its governing round ``row``."""
    round_id = None if row is None else str(row["id"])
    if refusal is None:
        return VerifyOutcome(None, round_id=round_id)
    if target_base != status.get("base_branch"):
        return VerifyOutcome(refusal)
    _, tasks, runs = query_local_verify_cards(resolve_kanban_db_path(), branch=branch, workstream=workstream)

    def mechanical(code_ids: set[str]) -> bool:
        return _local_mechanical_checks_pass(code_ids, branch=branch, base_branch=target_base, sha=sha,
                                            workstream=workstream)

    outcome = replace(_local_failing_outcome(refusal, status, tasks, mechanical), round_head_sha=sha)
    refs = _receipt_refs({} if row is None else row["evidence"], [runs.get(card, []) for card in sorted(_lane_ids(status))])
    return replace(_mechanical_verify_hold(outcome, full_repo, branch, live_head=sha, base_branch=target_base,
                                           refs=refs, workstreams=(workstream or "", *outcome.workstreams)),
                   round_id=round_id)


def _lane_ids(status: Mapping[str, Any]) -> set[str]:
    return {str(lane.get("task_id")) for lane in status.get("lanes") or [] if isinstance(lane, Mapping)}


def _local_round_row(lane_ids: set[str], *, branch: str, workstream: Optional[str]) -> Optional[Mapping[str, Any]]:
    """The newest unsuperseded ``spawn_verify`` row of ``branch`` naming one of ``lane_ids`` (``None`` when there is
    none; an unreadable `trail.db` is caught by `_receipt_integrity` and reads as no round)."""
    rows = query_decisions_by_name_safe("spawn_verify", workstream=workstream or None, phase="verify",
                                        include_superseded=False)
    for row in rows or []:
        ev = row.get("evidence")
        if isinstance(ev, Mapping) and ev.get("branch") == branch and _round_card_ids(ev) & lane_ids:
            return row
    return None


def local_round_id(status: Mapping[str, Any], *, branch: str, workstream: Optional[str]) -> Optional[str]:
    """The ``spawn_verify`` round whose Cards a local verification ``status`` judged (``None``: none)."""
    row = _local_round_row(_lane_ids(status), branch=branch, workstream=workstream)
    return None if row is None else str(row["id"])
