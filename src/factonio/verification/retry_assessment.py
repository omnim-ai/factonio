"""Retry limit (Pure Core, zero I/O): the Retry allowance under the owner's recorded decision, the assessment Card's
outcome contract, its trusted header stamps and the Markdown of the assessment Card and the `## Fix Inventory`.

- **Allowance** (`retry_allowance`): with no governing decision the existing budget (`check_unit_retry_budget`)
  decides. The governing decision is the Unit's newest valid ``retry_limit_decision`` row (`governing_decision`):
  ``complete_fix`` allows exactly one Build stamped with it, ``verification_problem`` none, ``different_approach`` /
  ``spec_conflict`` none until a Card stamped ``- Amendment for decision:`` with it is ``done``, then the existing
  budget (`summarize_unit_retries` / `check_unit_retry_budget`) over only the Builds stamped with it: a fresh
  ``max_retries`` Retries after the first. A refusal that is not the owner's choice is the **limit**: the shell then
  assesses.
- **Owner-directed Builds** (`decision_effect`): in a Workstream whose resolved mode is ``quick`` (no amendable Define
  contract) ``different_approach`` / ``spec_conflict`` need no amendment: the owner's `owner_direction` directs each Build
  under the decision (`render_owner_direction`) within the same fresh budget, and each Build after the first needs a
  new Verify rejection of the newest Build stamped with it (`newest_build_rejected`). A spent budget is the limit
  with or without that rejection. Any other or unknown mode keeps the amendment.
- **Repeated blocker** (`early_wait`): an otherwise allowed Build waits for the same assessment and decision when a
  built-in lane reports one of its own blocking ``code`` findings still open on a new head of the same Change after a
  completed repair issued for that very finding run (`repeated_blockers`; recorded links only, never similar text).
  The wait outlives later evidence and archival (the Card's ``- Repeated blockers:`` stamp, added to a reused Card by
  `stamp_repeated_blockers`) and ends only with a decision on that assessment.
- **Assessment** (`assessment_handoff_failures`): exactly one outcome with a non-blank ``why`` and ``recommendation``;
  ``complete_fix`` also needs an inventory that names every `required_inventory_ids`, and so does the owner's whatever
  the outcome (`retry_choice_failures`). Any other outcome's inventory, when supplied, must be well formed.
- **Binding** (`decision_binding_failures`): a decision authorizes only the Repository, Workstream and Unit its
  assessment Card is stamped for, and only a choice that Card's outcome backs; checked before it is recorded and
  again whenever the Build guard reads it (`bound_decision`), so a mismatched Trail row authorizes nothing.
- **Amendments** (`amendment_refusal`): an ``approach`` / ``spec_conflict`` Define amendment needs the Unit's
  governing ``different_approach`` / ``spec_conflict`` decision, a ``scenario_fix`` an open non-code ledger finding.
  ``approach`` and ``scenario_fix`` Cards carry the `promise_digest` of the Specification's promise (Goals and
  Non-goals), which the Define handoff gate compares with the amended ``spec.md``.
- **Promise approval** (`promise_approved`): the owner's ``promise_approval`` row authorizes exactly one amendment
  Card (id, Workstream, Unit, stamped digest) to hand off a changed promise, and nothing else.
- **Selected findings** (`select_findings`): the Orchestrator may name current open findings as the reason for a Retry;
  each must come from the newest recorded round of the Unit's newest done Build. A selection is only a reason: the
  allowance above, mandatory corrections and every gate stay as they are.
- **Stamps** are read only from `card_header_block`, so text below the header can never forge one; a header whose
  amendment stamps are duplicated or malformed fails closed (`amendment_stamps`).
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.retry_decision import (
    INSTRUCTED_CHOICES as AMENDMENT_CHOICES, is_reviewed, owner_direction, quoted, reviewed_fields, sound_schema,
)
from ..foundation.vocabulary import (
    AMENDMENT_REASONS as AMENDMENT_REASONS, ASSESS_PHASE, REJECT_VERDICTS, RETRY_OUTCOMES as OUTCOMES,
    SPECIALIST_PHASE, VERIFY_PHASES, contains_holdout_reference,
)
from .findings_ledger import (
    GROUP_OPEN_CODE, LANE_VERDICTS, LEDGER_HEADING, VERIFY_LANES, WITHHELD_BARRIER, card_lane, finding_failures,
    ledger_groups, repair_saw, unfinished_verify_cards, unit_builds,
)
from .land_gate import SPECIALIST_VERDICTS
from .panel import card_targets, classify_phase_from_card, parse_json_dict, parse_panel_tag, parse_unit_slug
from .panel_parts.stamps import REPO_LINE_RE, SELECTED_FINDINGS_LABEL, card_header_block
from .pause import round_card_ids, round_lane_ids
from .review_correction import (
    MANDATORY_LABEL, SEED_BRANCH_RE, WORKSTREAM_RE, FindingFacts, ReviewTarget, assessment_stamps, completed_run,
    delivered_target, header_stamp as _one, lane_cards, mandatory_findings_stamp, repaired_ids, reports_target,
    round_mismatch, round_reviewed, selection_refusal, specialist_finding,
)
from .retry_charges import UNKNOWN_RETRIES, fresh_budget
from .rounds import PRIOR_SOURCES_LABEL, board_order, prior_sources_stamp, round_lanes
from .use_cases import GOALS_TITLE, LINE_BREAK_RE, confirmed_references, markdown_headings

ASSESS_SKILL = f"factonio:{ASSESS_PHASE}"
RETRY_LIMIT_DECISION = "retry_limit_decision"
# Workstream modes without an amendable Define contract: there the owner's reason directs the next Build instead.
OWNER_DIRECTED_MODES: tuple[str, ...] = ("quick",)
EFFECTS: tuple[str, ...] = ("one_build", "directed_build", "amendment", "none")
AWAITING: tuple[str, ...] = ("verify", "assessment", "owner_decision", "amendment", "none")
INVENTORY_FIELDS: tuple[str, ...] = ("location", "violation", "fix")
FIX_INVENTORY_HEADING = "## Fix Inventory"
OWNER_DIRECTION_HEADING = "## Owner Direction"
_DECISION_ID = r"d_[0-9a-f]{12}"
RETRY_DECISION_LABEL = "- Retry decision:"
_RETRY_DECISION_RE = re.compile(rf"^{RETRY_DECISION_LABEL} `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_RETRY_LABELS = (MANDATORY_LABEL, PRIOR_SOURCES_LABEL, SELECTED_FINDINGS_LABEL, RETRY_DECISION_LABEL)
_DELIVERY_RE = re.compile(r"^\s*- (?:Unit|Local branch target|Target base branch|Stack parent|Seed branch|Change|"
                          rf"{'|'.join(label[2:-1] for label in _RETRY_LABELS)})\b", re.MULTILINE)
_AMENDMENT_RE = re.compile(rf"^- Amendment for decision: `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_ENTRY_ID_RE = re.compile(r"^- `([^`\n]+)` \(lane `", re.MULTILINE)
_PREVIOUS_BUILD_RE = re.compile(r"^- Previous Build Card: `([^`\n]+)`", re.MULTILINE)
REPEATED_LABEL = "- Repeated blockers:"
_REPEATED_RE = re.compile(rf"^{REPEATED_LABEL} (`[^`\n]+`(?: `[^`\n]+`)*)[ \t]*$", re.MULTILINE)
DIGEST_REASONS: tuple[str, ...] = ("approach", "scenario_fix")
_REASON_CHOICE = {"approach": "different_approach", "spec_conflict": "spec_conflict"}
_AMENDMENT_REASON_RE = re.compile(rf"^- Amendment: `({'|'.join(AMENDMENT_REASONS)})`[ \t]*$", re.MULTILINE)
_PROMISE_DIGEST_RE = re.compile(r"^- Promise digest: `([0-9a-f]{64})`[ \t]*$", re.MULTILINE)
# Any amendment stamp line, well formed or not: a header carrying one is an amendment Card's, whatever it parses to.
_AMENDMENT_LABEL_RE = re.compile(r"^- (?:Amendment|Amendment for decision|Promise digest):", re.MULTILINE)
NON_GOALS_TITLE = "Non-goals"
PROMISE_APPROVAL_DECISION = "promise_approval"
PROMISE_APPROVAL_SURFACE = ("`hermes factonio retry-decision <repo> --workstream W [--unit U] --approve-promise "
                            "<amendment card_id> --why <text> --confirm`")


# --- Trusted header stamps ---------------------------------------------------------------------------------------


def parse_retry_decision_stamp(body: Any) -> Optional[str]:
    """The decision id of a Build Card's one ``- Retry decision:`` header stamp, else ``None``."""
    return _one(_RETRY_DECISION_RE, body)


def parse_amendment_stamp(body: Any) -> Optional[str]:
    """The decision id of a Card's one ``- Amendment for decision:`` header stamp, else ``None``."""
    return _one(_AMENDMENT_RE, body)


def retry_decision_stamp_line(decision_id: str) -> str:
    """The ``- Retry decision:`` header line; ``ValueError`` unless it parses back to ``decision_id``."""
    line = f"{RETRY_DECISION_LABEL} `{decision_id}`\n"
    if parse_retry_decision_stamp(line) != decision_id:
        raise ValueError(f"retry decision id {decision_id!r} is not a Decision Trail id")
    return line


def stamped_delivery_work(body: Any) -> bool:
    """Does the header hold a delivery stamp, even malformed, besides one exact ``none`` line per findings stamp?"""
    header = "\n" + card_header_block(body)
    for nothing_owed in (mandatory_findings_stamp(()), prior_sources_stamp({})):
        header = header.replace("\n" + nothing_owed, "\n", 1)
    return _DELIVERY_RE.search(header) is not None


def assessment_idempotency_key(workstream: str, unit: Optional[str], newest_build_id: str) -> str:
    """One assessment Card per budget state: the Workstream, the Unit (``-``: implicit) and its newest Build Card."""
    return f"retry-assessment:{workstream}:{unit or '-'}:{newest_build_id}"


def newest_assessment(tasks: Any, unit: Optional[str]) -> Optional[dict[str, Any]]:
    """The Unit's newest assessment Card (archived too) in Kanban Card order, else ``None``."""
    cards = [t for t in tasks if isinstance(t, Mapping) and classify_phase_from_card(t) == ASSESS_PHASE
             and parse_unit_slug(t.get("body")) == unit] if isinstance(tasks, (list, tuple)) else []
    ordered = board_order(cards)
    return ordered[-1] if ordered else None


def assessment_metadata(runs: Any, run_id: Optional[int] = None) -> dict[str, Any]:
    """The completion metadata of an assessment Card: its newest run's (``run_id``: that run's), ``{}`` without one."""
    rows = [r for r in runs if isinstance(r, Mapping) and run_id in (None, r.get("id"))] \
        if isinstance(runs, (list, tuple)) else []
    return parse_json_dict(rows[-1].get("metadata")) if rows else {}


def newest_run_id(runs: Any) -> Optional[int]:
    """The id of a Card's newest run (``runs`` oldest first) when it is a positive integer, else ``None``."""
    rows = [r for r in runs if isinstance(r, Mapping)] if isinstance(runs, (list, tuple)) else []
    rid = rows[-1].get("id") if rows else None
    return rid if type(rid) is int and rid > 0 else None


def change_diff_command(pr: Optional[Mapping[str, Any]], local: Optional[Mapping[str, Any]], *, forge: str,
                        repo_path: str, default_branch: str) -> str:
    """The command printing the cumulative diff of a Build Card's Change (PR / MR, else ``git diff base...head``)."""
    q = shlex.quote
    if pr is not None:
        tool = "glab mr diff" if forge == "gitlab" else "gh pr diff"
        return f"{tool} {int(pr['number'])} --repo {q(str(pr['repo']))}"
    if local is not None:
        base = str(local.get("base_branch") or default_branch)
        return f"git -C {q(repo_path)} diff {q(base)}...{q(str(local['head_sha']))}"
    return "(no Change is recorded on the newest Build Card)"


# --- Owner decisions ---------------------------------------------------------------------------------------------


def _blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def valid_retry_decision(row: Any, unit: Optional[str]) -> bool:
    """A ``retry_limit_decision`` row of ``unit`` (``None``: the implicit Unit), whole in its own schema (`sound_schema`)."""
    if not isinstance(row, Mapping) or row.get("decision") != RETRY_LIMIT_DECISION or _blank(row.get("id")):
        return False
    ev = row.get("evidence")
    return isinstance(ev, Mapping) and sound_schema(row, ev) and ev.get("unit") == unit \
        and ev.get("choice") in OUTCOMES and not _blank(ev.get("assessment_card_id"))


def governing_decision(rows: Sequence[Any], unit: Optional[str]) -> Optional[dict[str, Any]]:
    """The newest valid decision of ``unit`` among ``rows`` (Decision Trail append order, oldest first)."""
    valid = [r for r in rows if valid_retry_decision(r, unit)]
    if not valid:
        return None
    row = valid[-1]
    return {"id": str(row["id"]), "choice": row["evidence"]["choice"],
            "assessment_card_id": str(row["evidence"]["assessment_card_id"]), "why": row.get("why") or "",
            **reviewed_fields(row["evidence"])}


def decided_assessment(decision: Optional[Mapping[str, Any]], runs: Mapping[str, Any]) -> dict[str, Any]:
    """The `assessment_metadata` ``decision`` was made on: a reviewed one's pinned run, never a later one."""
    return assessment_metadata(runs.get(decision["assessment_card_id"]), decision.get("run_id")) if decision else {}


def _assessment_card(tasks: Sequence[Any], card_id: str) -> Optional[Mapping[str, Any]]:
    card = next((t for t in tasks if isinstance(t, Mapping) and str(t.get("id")) == card_id), None)
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def bound_amendments(tasks: Sequence[Any], decision: Optional[Mapping[str, Any]], workstream: str,
                     unit: Optional[str]) -> list[dict[str, Any]]:
    """The Define amendment Cards of ``tasks`` stamped for exactly ``decision``, its reason, ``workstream`` and
    ``unit`` (`amendment_binding_failures`), in Kanban Card order."""
    if decision is None:
        return []
    reason = next((r for r, c in _REASON_CHOICE.items() if c == decision["choice"]), None)
    if reason is None:
        return []
    return board_order([t for t in tasks if isinstance(t, Mapping) and not amendment_binding_failures(
        t, workstream=workstream, unit=unit, reason=reason, decision_id=decision["id"])])


def amendment_done(tasks: Sequence[Any], decision: Optional[Mapping[str, Any]], workstream: str,
                   unit: Optional[str]) -> bool:
    """Is one of ``decision``'s `bound_amendments` ``done``?"""
    return any(str(t.get("status") or "").strip().lower() == "done"
               for t in bound_amendments(tasks, decision, workstream, unit))


def decision_binding_failures(row: Any, *, repo: Mapping[str, Any], workstream: str, unit: Optional[str],
                              tasks: Sequence[Any], runs: Mapping[str, Any]) -> list[str]:
    """Why a ``retry_limit_decision`` row does not authorize Builds of ``unit`` in ``workstream`` of ``repo``
    (``slug`` and full ``repo`` name): its Repository, Workstream and Unit must be the ones its assessment Card (one of
    ``tasks``) is stamped for, and that Card's outcome must back its choice (`retry_choice_failures`)."""
    if not valid_retry_decision(row, unit):
        return [f"it is no schema-1 Retry-limit decision of {unit or 'the implicit Unit'}"]
    ev = row["evidence"]
    out = [f"its {name} {got!r} is not {want!r}" for name, got, want in (
        ("Repository", row.get("repo_slug"), repo["slug"]), ("Workstream", ev.get("workstream"), workstream)
    ) if got != want]
    card = _assessment_card(tasks, str(ev["assessment_card_id"]))
    if card is None:
        return out + [f"{ev['assessment_card_id']} is no assessment Card of Workstream {workstream}"]
    body = card.get("body")
    stamped = assessment_stamps(body)
    if stamped != (repo["repo"], workstream, unit):
        out.append(f"assessment Card {card['id']} is stamped for Repository {stamped[0]!r}, Workstream "
                   f"{stamped[1]!r}, Unit {stamped[2]!r}, not {repo['repo']!r}, {workstream!r}, {unit!r}")
    return out + retry_choice_failures(decided_assessment(governing_decision([row], unit), runs),
                                       required_inventory_ids(body), ev["choice"])


def bound_decision(rows: Sequence[Any], *, repo: Mapping[str, Any], workstream: str, unit: Optional[str],
                   tasks: Sequence[Any], runs: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The `governing_decision` among only the rows bound to this Repository, Workstream and Unit
    (`decision_binding_failures`): a mismatched row authorizes nothing."""
    return governing_decision([r for r in rows if not decision_binding_failures(
        r, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs)], unit)


def decision_effect(mode: Any, choice: Any) -> str:
    """What the owner's ``choice`` does in a Workstream of resolved ``mode`` (one of `EFFECTS`): ``one_build``
    (``complete_fix``), ``directed_build`` (an amendment choice in an `OWNER_DIRECTED_MODES` mode: the owner's why
    directs the next Build), ``amendment`` (an amendment choice in any other or unknown mode) or ``none``."""
    if choice == "complete_fix":
        return "one_build"
    if choice in AMENDMENT_CHOICES:
        return "directed_build" if mode in OWNER_DIRECTED_MODES else "amendment"
    return "none"


def owner_reason_required(mode: Any, choice: Any) -> bool:
    """Must the owner type the why of ``choice`` because it directs the next Build (``directed_build``)? Then no
    surface may record it without one, nor substitute the assessment's recommendation for it."""
    return decision_effect(mode, choice) == "directed_build"


def owner_reason_failures(mode: Any, choice: Any, why: Any) -> list[str]:
    """Why a required owner reason is missing: ``[]`` when none is required or ``why`` is a non-blank string."""
    if owner_reason_required(mode, choice) and _blank(why):
        return [f"why is required: in a {mode} Workstream the owner's {choice} reason is the direction the next Build "
                "follows (there is no Specification amendment); give a non-blank why"]
    return []


# --- Allowance ---------------------------------------------------------------------------------------------------


def _verdict(allowed: bool, reason: str, *, awaiting: Optional[str] = None, limit: bool = False,
             decision: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    return {"allowed": allowed, "reason": reason, "awaiting": awaiting, "limit": limit,
            "decision_id": decision["id"] if decision else None}


def _stamped(builds: Sequence[Mapping[str, Any]], decision_id: str) -> int:
    return sum(1 for b in builds if parse_retry_decision_stamp(b.get("body")) == decision_id)


def newest_build_rejected(builds: Sequence[Mapping[str, Any]], verdicts: Sequence[Any], unfinished: Sequence[str]
                          ) -> bool:
    """Has the Unit's newest Build a new Verify rejection: it is ``done``, no Verify Card of the Unit is unfinished,
    and one of ``verdicts`` (`findings_ledger.newest_round_verdicts`: those governing its round) rejects? A pass, an
    inconclusive Verdict alone, a receipt or an older round's rejection is not this signal."""
    return bool(builds) and str(builds[-1].get("status") or "").strip().lower() == "done" and not unfinished \
        and any(v in REJECT_VERDICTS for v in verdicts)


def _unrejected_refusal(builds: Sequence[Mapping[str, Any]], decision: Mapping[str, Any],
                        newest_rejected: bool) -> Optional[dict[str, Any]]:
    """The refusal of a ``directed_build`` decision with fresh budget left: Builds already stamped with it but the
    Unit's newest Build is not one of them with a new Verify rejection of its round."""
    choice, did = decision["choice"], decision["id"]
    if _stamped(builds, did) and not (newest_rejected and parse_retry_decision_stamp(builds[-1].get("body")) == did):
        return _verdict(False, f"the Build the owner's {choice} decision {did} directed has no new Verify rejection; "
                               "a further Build under it needs one", awaiting="verify", decision=decision)
    return None


def _decision_allowance(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                        decision: Mapping[str, Any], amendment_done: bool, mode: Any,
                        newest_rejected: bool, reruns: Optional[int]) -> dict[str, Any]:
    choice, effect = decision["choice"], decision_effect(mode, decision["choice"])
    if effect == "none":
        return _verdict(False, "the owner chose verification_problem: the fix is in verification, not a Build",
                        awaiting="none", decision=decision)
    if effect == "directed_build" and _blank(owner_direction(decision)):
        return _verdict(False, f"the owner's {choice} decision {decision['id']} records no reason to direct a Build",
                        awaiting="none", decision=decision)
    if effect == "amendment" and not amendment_done:
        return _verdict(False, f"the owner chose {choice}: a Build waits for the done amendment Card stamped with "
                               f"decision {decision['id']}", awaiting="amendment", decision=decision)
    if reruns is None:  # what is spent is unknown, so no choice of the owner grants capacity
        return _verdict(False, UNKNOWN_RETRIES, limit=True, decision=decision)
    if effect == "one_build":
        stamped = _stamped(builds, decision["id"])
        allowed, why = stamped < 1, f"{stamped} of 1"
    else:
        mine = [b for b in builds if parse_retry_decision_stamp(b.get("body")) == decision["id"]]
        allowed, why = fresh_budget(mine, runs, max_retries, reruns)
    if not allowed:  # before the rejection rule: a spent budget is assessed even when the last round rejected nothing
        return _verdict(False, f"the Builds the owner's {choice} decision {decision['id']} allows are spent ({why})",
                        limit=True, decision=decision)
    refusal = _unrejected_refusal(builds, decision, newest_rejected) if effect == "directed_build" else None
    return refusal or _verdict(True, "", decision=decision)


def retry_allowance(builds: Sequence[Mapping[str, Any]], max_retries: Optional[int],
                    decision: Optional[Mapping[str, Any]], amendment_done: bool, *,
                    budget: tuple[bool, str], runs: Mapping[str, Any], mode: Any = None,
                    newest_rejected: bool = False, reruns: Optional[int] = 0) -> dict[str, Any]:
    """May another Build Card of the Unit be spawned? ``{allowed, reason, awaiting, limit, decision_id}``.

    ``builds`` are the Unit's Build Cards, ``runs`` the ``task_runs`` by Card id, ``decision`` its
    `governing_decision`, ``amendment_done`` whether a ``done`` Card carries that decision's amendment stamp,
    ``budget`` the `check_unit_retry_budget` result, ``mode`` the Workstream's resolved mode (``None``: unknown, never
    owner-directed), ``newest_rejected`` `newest_build_rejected` and ``reruns`` `retry_charges.epoch_charges` (``None``:
    unknown, which allows nothing).
    ``limit`` marks a refusal the assessment flow answers; ``awaiting`` names the owner's choice that refuses.
    """
    if decision is None:
        allowed, reason = budget
        return _verdict(allowed, reason, limit=not allowed)
    return _decision_allowance(builds, runs, max_retries, decision, amendment_done, mode, newest_rejected, reruns)


def can_assess(newest_build: Optional[Mapping[str, Any]], *, has_evidence: bool, unfinished: Sequence[str]) -> bool:
    """Is there something to assess: the newest Build ``done`` with a completed Verdict or Mechanical Verification
    receipt of its round, and no unfinished Verify Card of the Unit?"""
    return newest_build is not None and str(newest_build.get("status") or "").strip().lower() == "done" \
        and has_evidence and not unfinished


def advisory_only_retry(advisory_ids: Sequence[str], builds: Sequence[Mapping[str, Any]], *, round_passed: bool,
                        unfinished: Sequence[str], decision: Optional[Mapping[str, Any]]) -> list[str]:
    """The open advisory ids that would be a requested Retry's only reason, else ``[]``: a non-empty result refuses
    the Build before the Retry limit, so no Card, assessment or Retry is spent on optional work.

    ``advisory_ids`` are `findings_ledger.open_advisories_only` (empty with any open repair or non-code finding),
    ``builds`` the Unit's Build Cards oldest first. Independent reasons keep the request: a newest Build round without
    a governing pass (``round_passed``: `findings_ledger.newest_round_passed`, ``False`` before any Build or Verdict),
    an unfinished Verify Card (refused by its own guard), or the owner's governing ``decision`` with no Build stamped
    with it yet.
    """
    if not advisory_ids or not round_passed or unfinished:
        return []
    if decision is not None and _stamped(builds, decision["id"]) == 0:
        return []
    return list(advisory_ids)


def assessment_awaiting(card_status: Any) -> str:
    """``owner_decision`` once the assessment Card is ``done``, else ``assessment``."""
    return "owner_decision" if str(card_status or "").strip().lower() == "done" else "assessment"


# --- Repeated blockers -------------------------------------------------------------------------------------------


def _branch_roots(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any]) -> dict[str, str]:
    """Each unpublished Build branch -> the first branch of its Change: a local Retry continues its stamped seed."""
    roots: dict[str, str] = {}
    for build in builds:
        local = card_targets({}, list(runs.get(build["id"]) or []))[1]
        if local is not None:
            source = _one(SEED_BRANCH_RE, build.get("body")) or local["branch"]
            roots[local["branch"]] = roots.get(source, source)
    return roots


def _change(cards: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], roots: Mapping[str, str], repo: str
            ) -> Optional[tuple[str, Any]]:
    """The one Change a Verify Card and its round's Build (``cards``) name, from header stamps (which win) and run
    metadata only; ``None`` when they name none or disagree."""
    found = set()
    for card in cards:
        phase = classify_phase_from_card(card)
        verify = phase != "build"
        named = {"phase": phase, "body": card_header_block(card.get("body"))} if verify else {}
        pr, local = card_targets(named, [])
        if pr is None and local is None:
            pr, local = card_targets(named, list(runs.get(card["id"]) or []))
        if pr is not None:
            found.add((str(pr["repo"]).lower(), pr["number"]))
        elif local is not None:
            found.add((str(local["repo"] or repo).lower(), roots.get(local["branch"], local["branch"])))
    return found.pop() if len(found) == 1 else None


def _rejects(report: Optional[Mapping[str, Any]]) -> bool:
    return report is not None and report["verdict"] in REJECT_VERDICTS


def repeated_blockers(ledger: Mapping[str, Any], reports: Sequence[Mapping[str, Any]],
                      builds: Sequence[Mapping[str, Any]], tasks: Sequence[Mapping[str, Any]], runs: Mapping[str, Any],
                      *, repo: str) -> list[str]:
    """The open blocking ``code`` findings of a built-in lane that the Unit's newest Build reported corrected and that
    the same lane's governing reject of that Build reports ``open``, by id, on another full head of the same Change
    than an earlier reject of it: the one that recorded the finding, or a later round's governing reject that reported
    it ``open`` (a carried finding keeps its id when a replacement Change takes over). That Build must have been
    issued for the finding's selected source run (`repair_saw`): a rerun may reuse the id for another finding.

    ``ledger`` is `findings_ledger.build_findings_ledger`'s, ``reports`` `findings_ledger.review_reports`', ``builds``
    the Unit's Build Cards oldest first and ``repo`` the full name an unpublished target without one belongs to. Any
    missing, ambiguous or conflicting link is no repeat.
    """
    if not builds or str(builds[-1].get("status") or "").strip().lower() != "done":
        return []
    cards, by_card = {str(t["id"]): t for t in tasks}, {r["card_id"]: r for r in reports}
    repaired, roots = repaired_ids(builds[-1], runs), _branch_roots(builds, runs)
    rejects = {r["card_id"] for n in range(1, len(builds) + 1) for r, lanes in round_lanes(reports, n)
               if r["lane"] in lanes and _rejects(r)}

    def moved(first: Mapping[str, Any], last: Mapping[str, Any]) -> bool:
        change = _change([cards[first["card_id"]], builds[first["round"] - 1]], runs, roots, repo)
        return None not in (change, first["head_sha"], last["head_sha"]) and first["head_sha"] != last["head_sha"] \
            and change == _change([cards[last["card_id"]], builds[-1]], runs, roots, repo)

    def repeats(entry: Mapping[str, Any]) -> bool:
        if not repair_saw(builds[-1], runs.get(builds[-1]["id"]) or [], by_card[entry["source"]["card_id"]], entry["id"]):
            return False
        seen = [r for r in entry["status_reports"]
                if r["status"] == "open" and r["relation"] == "bound" and r["card_id"] in rejects]
        earlier = [{**entry, "card_id": entry["source"]["card_id"]}, *(r for r in seen if r["round"] < len(builds))]
        return any(moved(first, last) for last in seen if last["round"] == len(builds) for first in earlier)

    return [e["id"] for e in ledger_groups(ledger)[GROUP_OPEN_CODE]
            if e["lane"] in VERIFY_LANES and e["id"] in repaired
            and _rejects(by_card.get(e["source"]["card_id"])) and repeats(e)]


def repeat_reason(repeats: Sequence[str]) -> str:
    """Why a Build waits on ``repeats`` below the limit (``""``: it does not); finding ids only."""
    return f"a completed repair left the same blocking findings open ({', '.join(repeats)}); this is no exhausted " \
           "limit, but no further automatic Retry runs" if repeats else ""


def parse_repeated_blockers(body: Any) -> list[str]:
    """The finding ids of an assessment Card's one ``- Repeated blockers:`` header stamp, else ``[]``."""
    return (_one(_REPEATED_RE, body) or "").replace("`", "").split()


def stamp_repeated_blockers(body: Any, repeats: Sequence[str]) -> str:
    """The assessment Card ``body`` with its ``- Repeated blockers:`` stamp: unchanged when it has one, else ``repeats``
    under its first heading; ``ValueError`` unless the added stamp parses back."""
    text = str(body or "")
    if parse_repeated_blockers(text):
        return text
    heading, _, rest = text.partition("\n")
    stamped = f"{heading}\n{REPEATED_LABEL} {' '.join(f'`{i}`' for i in repeats)}\n{rest}"
    if parse_repeated_blockers(stamped) != list(repeats):
        raise ValueError("the assessment Card's header cannot record the repeated blockers a Build waits on")
    return stamped


def assesses_build(card: Optional[Mapping[str, Any]], build_id: str) -> bool:
    """Is ``build_id`` the newest Build the assessment Card's trusted header was created for?"""
    return card is not None and _PREVIOUS_BUILD_RE.findall(card_header_block(card.get("body")))[-1:] == [build_id]


def build_assessment(tasks: Any, unit: Optional[str], build_id: str) -> Optional[dict[str, Any]]:
    """The Unit's newest assessment Card, archived too, when it was created for ``build_id``, else ``None``."""
    card = newest_assessment(tasks, unit)
    return card if assesses_build(card, build_id) else None


def early_wait(tasks: Sequence[Any], unit: Optional[str], build_id: str, decision: Optional[Mapping[str, Any]],
               repeats: Sequence[str]) -> list[str]:
    """The repeated blockers another Build must wait on below the Retry limit (``[]``: none).

    A governing ``decision`` on the assessment of the newest Build ``build_id`` ends the wait and has its own effect;
    one on an older Build's assessment does not. Until then the ids that Build's assessment (`build_assessment`) is
    stamped with keep it, whatever is reported later; without such a stamp, the ``repeats`` confirmed now.
    """
    if decision is not None and assesses_build(_assessment_card(tasks, decision["assessment_card_id"]), build_id):
        return []
    card = build_assessment(tasks, unit, build_id)
    return parse_repeated_blockers(card["body"] if card else None) or list(repeats)


# --- Assessment outcome ------------------------------------------------------------------------------------------


def ledger_open_code_ids(body: Any) -> list[str]:
    """The finding ids listed under the ``Open: fix in this Change`` group of the body's generated ledger."""
    text = body.replace("\r\n", "\n") if isinstance(body, str) else ""
    _, _, ledger = text.partition(f"\n{LEDGER_HEADING}\n")
    _, _, rest = f"\n{ledger}".partition(f"\n### {GROUP_OPEN_CODE}\n")
    section = rest.split("\n### ", 1)[0].split("\n## ", 1)[0]
    return _ENTRY_ID_RE.findall(section)


def required_inventory_ids(body: Any) -> list[str]:
    """What a ``complete_fix`` inventory of this assessment Card must cover: open code findings, then a confirmed failure."""
    return [*ledger_open_code_ids(body), *confirmed_references(body)]


def _item_failures(n: int, item: Any) -> list[str]:
    if not isinstance(item, Mapping):
        return [f"inventory[{n}] must be an object with finding_ids, location, violation and fix"]
    ids = item.get("finding_ids")
    out = [] if isinstance(ids, list) and ids and not any(_blank(i) for i in ids) else \
        [f"inventory[{n}].finding_ids must be a non-empty list of finding ids"]
    return out + [f"inventory[{n}].{key} must be a non-blank string" for key in INVENTORY_FIELDS if _blank(item.get(key))]


def _inventory_failures(inventory: Any, required_ids: Sequence[str]) -> list[str]:
    if not isinstance(inventory, list) or not inventory:
        return ["complete_fix needs a non-empty inventory of every remaining violation"]
    out = [f for n, item in enumerate(inventory) for f in _item_failures(n, item)]
    covered = {i for item in inventory if isinstance(item, Mapping) and isinstance(item.get("finding_ids"), list)
               for i in item["finding_ids"] if isinstance(i, str)}
    missing = [i for i in required_ids if i not in covered]
    return out + ([f"inventory finding_ids miss required ids: {', '.join(missing)}"] if missing else [])


def assessment_handoff_failures(metadata: Any, required_ids: Sequence[str]) -> list[str]:
    """Why an assessment Card's completion ``metadata`` is not a valid outcome (``[]`` when it is). Any other
    outcome's optional ``inventory``, when supplied (not ``None``), must be a list of well-formed items; what it
    covers only gates a ``complete_fix`` choice (`retry_choice_failures`)."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    outcome = meta.get("outcome")
    if outcome not in OUTCOMES:
        return [f"metadata.outcome must be exactly one of {', '.join(OUTCOMES)}"]
    out = [f"metadata.{key} must be a non-blank string" for key in ("why", "recommendation") if _blank(meta.get(key))]
    inventory = meta.get("inventory")
    if outcome == "complete_fix":
        out += _inventory_failures(inventory, required_ids)
    elif inventory is not None:
        out += [f for n, item in enumerate(inventory) for f in _item_failures(n, item)] \
            if isinstance(inventory, list) else ["metadata.inventory must be a list of inventory items"]
    return out


def retry_choice_failures(metadata: Any, required_ids: Sequence[str], choice: str) -> list[str]:
    """Why the owner cannot record ``choice`` on an assessment with this completion ``metadata`` (``[]``: can):
    a valid outcome, and for ``complete_fix`` the complete inventory whatever outcome the assessment recommended."""
    out = assessment_handoff_failures(metadata, required_ids)
    meta = metadata if isinstance(metadata, Mapping) else {}
    if choice == "complete_fix" and meta.get("outcome") != "complete_fix":
        out += _inventory_failures(meta.get("inventory"), required_ids)
    return out


# --- Rendering ---------------------------------------------------------------------------------------------------


def _shown(value: Any) -> str:
    """One holdout-scrubbed line: newlines folded to spaces, holdout text withheld."""
    text = " ".join(str(value).split())
    return WITHHELD_BARRIER if contains_holdout_reference(text) else text


def render_fix_inventory(inventory: Sequence[Mapping[str, Any]], decision: Mapping[str, Any]) -> str:
    """The ``## Fix Inventory`` of the one Build Card a ``complete_fix`` decision allows. A reviewed decision's
    reason directs nothing, so it stays on the Trail."""
    items = [f"- `{', '.join(_shown(i) for i in item['finding_ids'])}` at {_shown(item['location'])}: "
             f"{_shown(item['violation'])}\n  - fix: {_shown(item['fix'])}" for item in inventory]
    return (f"\n{FIX_INVENTORY_HEADING}\n"
            "The owner chose `complete_fix` after the Retry-limit assessment. Fix every item below in this Change.\n"
            + ("" if is_reviewed(decision) else f"Owner's why: {_shown(decision['why'])}\n") + "\n" + ("\n".join(items) or "none") + "\n")


def render_owner_direction(decision: Mapping[str, Any], recommendation: Any) -> str:
    """The ``## Owner Direction`` of each Build a ``directed_build`` decision allows: a reviewed decision's quoted
    instructions, else the owner's why (folded, holdout-scrubbed prose below the trusted header, never a stamp), binds;
    the assessment's recommendation is context only."""
    rec = recommendation if isinstance(recommendation, str) and recommendation.strip() else "none"
    return (f"\n{OWNER_DIRECTION_HEADING}\n"
            f"The owner chose `{decision['choice']}` (decision `{decision['id']}`) at the Retry limit. This Workstream "
            "has no Specification amendment: the owner's direction below binds this Build and wins over the "
            "assessment's recommendation wherever they differ.\n"
            + (f"They win over the brief above too.\nOwner's instructions:\n{quoted(decision['instructions'])}\n\n"
               if is_reviewed(decision) else f"Owner's direction: {_shown(decision['why'])}\n") +
            f"Assessment recommendation (context only): {_shown(rec)}\n")


def _choices_rule(mode: Any) -> str:
    if decision_effect(mode, "different_approach") != "directed_build":
        return ""
    return (f" This `{mode}` Workstream has no Specification to amend: under `different_approach` or `spec_conflict` "
            "the owner's typed reason directs the next Build.")


def render_assessment_card(*, header: Mapping[str, Any], builds: Sequence[tuple[str, str]], ledger: str) -> str:
    """The assessment Card body: trusted header, read-only deliverable, Information Barrier, then the full ledger.

    ``header`` carries ``full_repo``, ``repo_path``, ``workstream``, ``unit_line``, ``retries_used``,
    ``max_retries``, ``spec_path``, ``diff_command`` and optionally the Workstream's ``mode`` and the ``repeated``
    blocker ids that stopped it below the limit; ``builds`` every previous Build Card ``(id, title)``.
    """
    h = header
    repeated = " ".join(f"`{i}`" for i in h.get("repeated") or ())
    why = (f"A completed repair left the same blocking findings open ({repeated}), so no further automatic Retry runs."
           if repeated else "The Unit reached its Retry limit.")
    stamp = f"{REPEATED_LABEL} {repeated}\n" if repeated else ""
    previous = "".join(f"- Previous Build Card: `{cid}` ({_shown(title)})\n" for cid, title in builds)
    return (
        "## Factonio Retry Assessment Card\n"
        f"- Repository: `{h['full_repo']}` (`{h['repo_path']}`)\n"
        f"- Workstream: `{h['workstream']}`\n"
        f"{h['unit_line']}"
        f"- Retry assessment: retries {h['retries_used']} of {h['max_retries']}\n"
        f"{stamp}"
        f"- Specification: `{h['spec_path']}`\n"
        f"- Cumulative diff of the newest Change: `{h['diff_command']}`\n"
        f"{previous}\n"
        "## Assessment\n"
        f"{why} Decide, read-only, exactly one outcome for the owner: `complete_fix` (one "
        "more Build can fix every remaining violation), `different_approach`, `spec_conflict` or "
        f"`verification_problem`.{_choices_rule(h.get('mode'))} Each previous Build Card body (`hermes kanban show "
        "<id>`) is an earlier Retry brief.\n"
        "Complete with metadata `outcome`, a non-blank `why` with its evidence, a one-paragraph `recommendation` the "
        "orchestrator puts to the owner once, and for `complete_fix` an `inventory` of every remaining violation, "
        "each `{finding_ids, location, violation, fix}`, whose `finding_ids` cover every open-code id of the ledger "
        "below.\n\n"
        "## Information Barrier\n"
        "Read only the repository, the Specification, the diff and the previous Build Cards. Do not search for or read "
        "any `holdout/` files. Change nothing: no commit, push, Change, Card or Decision Trail row.\n"
        f"{ledger}"
    )


# --- Define amendments -------------------------------------------------------------------------------------------


def parse_amendment_reason(body: Any) -> Optional[str]:
    """The reason of a Card's one ``- Amendment:`` header stamp, else ``None``."""
    return _one(_AMENDMENT_REASON_RE, body)


def parse_promise_digest(body: Any) -> Optional[str]:
    """The sha256 of a Card's one ``- Promise digest:`` header stamp, else ``None``."""
    return _one(_PROMISE_DIGEST_RE, body)


class AmendmentStamps(NamedTuple):
    reason: str
    decision_id: Optional[str]
    digest: Optional[str]


def amendment_stamps(body: Any) -> tuple[bool, Optional[AmendmentStamps]]:
    """``(stamped, stamps)``: ``stamped`` when the trusted header carries any amendment stamp line; ``stamps`` only
    when those lines are exactly one well-formed set (each label once, the reason with exactly the decision and the
    digest it needs), else ``None``: a duplicated, malformed or inconsistent set fails closed."""
    found = len(_AMENDMENT_LABEL_RE.findall(card_header_block(body)))
    if not found:
        return False, None
    reason = parse_amendment_reason(body)
    stamps = AmendmentStamps(reason or "", parse_amendment_stamp(body), parse_promise_digest(body))
    present = (stamps.decision_id is not None, stamps.digest is not None)
    if reason is None or found != 1 + sum(present) or present != (reason in _REASON_CHOICE, reason in DIGEST_REASONS):
        return True, None
    return True, stamps


def amendment_stamp_lines(reason: str, decision_id: Optional[str], digest: Optional[str]) -> str:
    """The amendment header lines; ``ValueError`` unless they parse back (`amendment_stamps`) as exactly the reason
    with the decision (``approach`` / ``spec_conflict``) and the digest (``approach`` / ``scenario_fix``) it needs."""
    lines = (f"- Amendment: `{reason}`\n" + (f"- Amendment for decision: `{decision_id}`\n" if decision_id else "")
             + (f"- Promise digest: `{digest}`\n" if digest else ""))
    parsed = amendment_stamps(lines)
    if parsed != (True, (reason, decision_id, digest)):
        raise ValueError(f"amendment stamps for {reason!r} do not parse back: {parsed!r}")
    return lines


def amendment_idempotency_key(workstream: str, unit: Optional[str], decision_id: Optional[str],
                              client_key: Optional[str] = None) -> Optional[str]:
    """The replay key of an amendment Card, always scoped to its Workstream and Unit (``-``: implicit): one Card per
    owner decision, or per ``client_key`` of a ``scenario_fix`` (``None`` without either: no replay)."""
    scope = f"spawn-amendment:{workstream}:{unit or '-'}"
    if decision_id is not None:
        return f"{scope}:{decision_id}"
    return None if client_key is None else f"{scope}:scenario_fix:{client_key}"


def amendment_binding_failures(card: Optional[Mapping[str, Any]], *, workstream: str, unit: Optional[str],
                               reason: str, decision_id: Optional[str]) -> list[str]:
    """Why ``card`` is not the Define amendment Card of ``reason`` (and ``decision_id``) for ``unit`` in
    ``workstream``: its trusted header must be stamped for exactly them (``[]``: it binds)."""
    if card is None:
        return [f"no Card of Workstream {workstream}"]
    body = card.get("body")
    out = [] if classify_phase_from_card(card) == "define" else [f"{card.get('id')} is no Define Card"]
    stamps = amendment_stamps(body)[1]
    got = (_one(WORKSTREAM_RE, body), parse_unit_slug(body), stamps.reason if stamps else None,
           stamps.decision_id if stamps else None)
    if got != (workstream, unit, reason, decision_id):
        out.append(f"{card.get('id')} is stamped for Workstream {got[0]!r}, Unit {got[1]!r}, amendment {got[2]!r} "
                   f"and decision {got[3]!r}, not {workstream!r}, {unit!r}, {reason!r}, {decision_id!r}")
    return out


def amendment_refusal(reason: Any, decision: Optional[Mapping[str, Any]], open_non_code_ids: Sequence[str]
                      ) -> Optional[str]:
    """Why a Define amendment of ``reason`` cannot be spawned (``None``: it can). ``decision`` is the Unit's governing
    decision (`bound_decision`), ``open_non_code_ids`` the open ``scenario`` / ``verification`` ids of its ledger."""
    if reason not in AMENDMENT_REASONS:
        return f"reason must be exactly one of {', '.join(AMENDMENT_REASONS)}"
    if reason == "scenario_fix":
        return None if open_non_code_ids else \
            "scenario_fix needs at least one open non-code (scenario or verification) finding in the Unit's ledger"
    want, got = _REASON_CHOICE[reason], decision["choice"] if decision else None
    if got != want:
        return f"{reason} needs the Unit's governing Retry-limit decision to be {want}, not {got or 'none'}"
    return None


def _promise_section(lines: Sequence[str], headings: Sequence[Any], title: str) -> list[str]:
    """The first level-2 ``title`` section (heading included, up to the next level-1 or level-2 heading), each line
    without trailing whitespace and trailing blank lines dropped."""
    first = next((i for i, h in enumerate(headings) if h.level == 2 and h.title == title), None)
    if first is None:
        return []
    end = next((h.start for h in headings[first + 1:] if h.level <= 2), len(lines))
    out = [line.rstrip() for line in lines[headings[first].start:end]]
    while out and not out[-1]:
        out.pop()
    return out


def promise_digest(spec_text: str) -> Optional[str]:
    """The sha256 of the promise in ``spec.md``: its first ``## Goals and acceptance criteria`` and ``## Non-goals``
    sections (CommonMark headings), trailing whitespace on each line ignored. ``None`` without a Goals section; raises
    `ImportError` without markdown-it-py, so the caller refuses instead of guessing."""
    headings = markdown_headings(spec_text)
    lines = LINE_BREAK_RE.split(spec_text)
    goals = _promise_section(lines, headings, GOALS_TITLE)
    if not goals:
        return None
    payload = json.dumps([goals, _promise_section(lines, headings, NON_GOALS_TITLE)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def promise_approval_failures(card: Optional[Mapping[str, Any]], *, repo_full: str, workstream: str,
                              unit: Optional[str]) -> list[str]:
    """Why the owner cannot approve a promise change for ``card`` (``[]``: they can): it must be a not yet ``done``
    Define amendment Card of ``repo_full`` / ``workstream`` / ``unit`` whose well-formed stamps carry a promise
    digest (a ``spec_conflict`` amendment needs no approval)."""
    if card is None:
        return [f"no Card of Workstream {workstream}"]
    stamps = amendment_stamps(card.get("body"))[1]
    if stamps is None or stamps.digest is None:
        return [f"{card.get('id')} is no amendment Card with one well-formed promise digest stamp"]
    out = amendment_binding_failures(card, workstream=workstream, unit=unit, reason=stamps.reason,
                                     decision_id=stamps.decision_id)
    if _one(REPO_LINE_RE, card.get("body")) != repo_full:
        out.append(f"{card.get('id')} is not stamped for Repository {repo_full!r}")
    if str(card.get("status") or "").strip().lower() in ("done", "archived"):
        out.append(f"{card.get('id')} has already handed off (status {card.get('status')!r})")
    return out


def promise_approved(rows: Sequence[Any], *, card_id: str, workstream: str, unit: Optional[str],
                     digest: Optional[str]) -> bool:
    """Does an owner ``promise_approval`` row bind to exactly this amendment Card: its id, Workstream, Unit and the
    promise digest it is stamped with?"""
    want = {"schema": 1, "amendment_card_id": card_id, "workstream": workstream, "unit": unit, "promise_digest": digest}
    return digest is not None and any(
        isinstance(r, Mapping) and r.get("decision") == PROMISE_APPROVAL_DECISION and r.get("card_id") == card_id
        and isinstance(r.get("evidence"), Mapping) and {k: r["evidence"].get(k) for k in want} == want for r in rows)


def promise_changed_failures(stamped: bool, stamps: Optional[AmendmentStamps], spec_text: Optional[str], *,
                             approved: bool) -> list[str]:
    """The Define handoff's amendment lines (`amendment_stamps`): ``amendment_stamps_invalid`` for a stamped Card
    whose stamps fail closed, ``promise_changed`` when a digest-stamped Card hands off a ``spec.md`` whose promise
    differs or cannot be compared, unless the owner ``approved`` this Card's promise change; ``[]`` otherwise."""
    if not stamped:
        return []
    if stamps is None:
        return ["amendment_stamps_invalid: the Card header's `- Amendment:`, `- Amendment for decision:` or "
                "`- Promise digest:` stamps are duplicated, malformed or inconsistent, so the promise cannot be checked. "
                "Call kanban_block with kind \"needs_input\"; this Card cannot hand off."]
    if spec_text is None or stamps.digest is None or approved:
        return []
    try:
        kept = promise_digest(spec_text) == stamps.digest
    except ImportError:  # fail closed: without the CommonMark parser the promise cannot be compared
        kept = False
    return [] if kept else [
        "promise_changed: spec.md's `## Goals and acceptance criteria` or `## Non-goals` differ from the promise this "
        "amendment Card was stamped with (or cannot be compared). Changing promised behaviour needs the owner's "
        "promise approval for this Card: restore them, or call kanban_block with kind \"needs_input\" asking the "
        f"owner to approve it with {PROMISE_APPROVAL_SURFACE}."]


def _folded(value: Any) -> str:
    return " ".join(str(value or "").split())


def _promise_rule(reason: str, reviewed: bool) -> str:
    if reason == "spec_conflict":
        return ("The owner approved a change to the promised behaviour (`spec_conflict`): change the Goals and "
                f"Non-goals only as far as the owner's {'instructions require' if reviewed else 'why requires'}.")
    return ("Promised behaviour stays unchanged: `kanban_complete` is refused with `promise_changed` unless the "
            "`## Goals and acceptance criteria` and `## Non-goals` of spec.md keep the promise digest above. When the "
            "promise must change, call `kanban_block` with kind `needs_input`: the owner approves it for this Card "
            f"only with {PROMISE_APPROVAL_SURFACE}.")


def _continuation(reason: str) -> str:
    if reason == "scenario_fix":
        return "A `scenario_fix` amendment unlocks no Build; no new Workstream."
    return "Build continues on the Current Change; no new Workstream."


def render_decision(decision: Optional[Mapping[str, Any]], assessment: Mapping[str, Any]) -> str:
    if decision is None:
        return "## Owner Decision\nnone: a `scenario_fix` amendment answers the open non-code findings below.\n\n"
    return ("## Owner Decision\n"
            f"- Choice: `{decision['choice']}` (decision `{decision['id']}`)\n"
            + ("- Owner's instructions, which bind this amendment and win over the Brief wherever they differ:\n\n"
               f"{quoted(decision['instructions'])}\n\n" if is_reviewed(decision) else
               f"- Owner's why: {_folded(decision.get('why'))}\n\n") +
            "## Retry-limit Assessment\n"
            f"- Assessment Card: `{decision['assessment_card_id']}`\n"
            f"- Outcome: `{_folded(assessment.get('outcome'))}`\n"
            f"- Why: {_folded(assessment.get('why'))}\n"
            f"- Recommendation: {_folded(assessment.get('recommendation'))}\n\n")


def render_amendment_card(*, header: Mapping[str, Any], decision: Optional[Mapping[str, Any]],
                          assessment: Mapping[str, Any], brief: str, ledger: str) -> str:
    """The amendment Define Card body: trusted header (outputs, stamps, current Change), the deliverable, the owner's
    decision with its assessment, the brief, then the full ledger.

    ``header`` carries ``full_repo``, ``repo_path``, ``workstream``, ``mode``, ``unit_line``, ``spec_path``,
    ``acceptance_path``, ``scenario_dir``, ``reason``, ``stamps`` (`amendment_stamp_lines`), ``change`` and any ``contract_rule``.
    """
    h = header
    return (
        f"## Factonio Define Card (amendment: {h['reason']})\n"
        f"- Repository: `{h['full_repo']}` (`{h['repo_path']}`)\n"
        f"- Workstream: `{h['workstream']}`\n"
        f"- Workstream Mode: `{h['mode']}`\n- Mode: `{h['mode']}`\n"
        f"{h['unit_line']}"
        f"- Specification output path: `{h['spec_path']}`\n"
        f"- Acceptance Contract output path: `{h['acceptance_path']}`\n"
        f"- Hidden Holdout directory: `{h['scenario_dir']}`\n"
        f"{h['stamps']}"
        f"- Current Change: {_folded(h['change'])}\n\n"
        "## Amendment\n"
        "Follow the Amendment section of `factonio:define`: amend the existing Specification, Acceptance Contract and "
        "this Unit's hidden scenarios (paths above) together so they stay consistent with each other, and keep every "
        f"other Unit's content. Read the Repository in this Card's own worktree. {_promise_rule(h['reason'], is_reviewed(decision))} {_continuation(h['reason'])} {h.get('contract_rule', '')}"
        "Complete as §4, with `planned_units` counting the whole Task DAG.\n\n"
        f"{render_decision(decision, assessment)}"
        f"## Brief\n{brief.strip()}\n"
        f"{ledger}"
    )


# --- Selected findings: a Retry the Orchestrator requests for named findings ---------------------------------------


def _current_delivery(facts: FindingFacts) -> tuple[Mapping[str, Any], Mapping[str, Any], ReviewTarget]:
    """``(newest Build, its governing round's row, their one target)``; ``ValueError`` when the Unit's newest Build
    is not done, delivered no exact target, or is not what the newest recorded round reviewed."""
    builds = unit_builds(facts.tasks, facts.unit)
    if not builds:
        raise selection_refusal("the Unit has no Build to continue")
    build = builds[-1]
    if not completed_run(facts.runs, build)[0]:
        raise selection_refusal(f"the Unit's newest Build {build['id']} is not done; an earlier Build's review is superseded")
    target = delivered_target(facts, build)
    row = next((r for r in reversed(facts.rounds) if r["evidence"].get("unit") == facts.unit
                and not r.get("is_superseded")), None)
    if row is None:
        raise selection_refusal(f"no recorded Verify round of the Unit covers Build {build['id']}; run Verify first")
    if not round_reviewed(facts, row, builds, target):
        raise selection_refusal(round_mismatch(facts, row, builds, target))
    return build, row, target


def _reviewed(facts: FindingFacts, card_id: str, build: Mapping[str, Any], target: ReviewTarget) -> bool:
    """Is ``card_id`` a Card of exactly this Build's round: it `reports_target`, one active round names it, it is
    linked to no other Build and is newer than this one?"""
    order = [str(t["id"]) for t in board_order(facts.tasks)]
    card = next((t for t in facts.tasks if str(t["id"]) == card_id), None)
    rostering = [r for r in facts.rounds if not r.get("is_superseded") and card_id in round_lane_ids(r["evidence"])]
    others = {str(t["id"]) for t in facts.tasks if classify_phase_from_card(t) == "build"} - {str(build["id"])}
    return card is not None and reports_target(facts, card, target) and len(rostering) == 1 \
        and not others & {str(p) for p in card.get("parents") or ()} \
        and order.index(card_id) > order.index(str(build["id"]))


def _lane_reported(facts: FindingFacts, card_id: str, lane: str, row: Mapping[str, Any]) -> bool:
    """Did built-in Card ``card_id`` report a Verdict of its own ``lane`` (and Panel)?"""
    card = next(t for t in facts.tasks if str(t["id"]) == card_id)
    _, meta = completed_run(facts.runs, card)
    panel = parse_panel_tag(card.get("body")) or {}
    return card_lane(card) == lane and panel.get("panel_id") == row["evidence"].get("panel_id") \
        and meta.get("verdict") in LANE_VERDICTS[lane]


def _unrecorded_reviews(facts: FindingFacts, build: Mapping[str, Any]) -> list[str]:
    """The Unit's Verify Cards newer than ``build`` that no recorded round names: which review is current is unknown."""
    order = board_order(facts.tasks)
    newer = order[[str(t["id"]) for t in order].index(str(build["id"])) + 1:]
    named = {i for r in facts.rounds for i in round_lane_ids(r["evidence"])}
    return [str(t["id"]) for t in newer if parse_unit_slug(t.get("body")) == facts.unit
            and classify_phase_from_card(t) in (*VERIFY_PHASES, SPECIALIST_PHASE)
            and str(t.get("status") or "").strip().lower() not in ("archived", "cancelled") and str(t["id"]) not in named]


def round_reviews(facts: FindingFacts, build: Mapping[str, Any], row: Mapping[str, Any], target: ReviewTarget
                  ) -> tuple[dict[str, str], dict[str, Any]]:
    """``(built-in lanes, rostered reviewers)`` by Card id of ``row``'s round, once every built-in lane and required
    reviewer finished on ``target`` (an unselected advisory is never waited on)."""
    needed, roster = round_card_ids(row["evidence"]), facts.reviewers.get(str(row["id"]))
    if needed is None or roster is None:
        raise selection_refusal("the newest Verify round's record is incomplete or malformed; run a fresh Verify")
    lanes, reviewers = lane_cards(row["evidence"]), {str(r["card_id"]): r for r in roster if r["card_id"]}
    open_cards = unfinished_verify_cards(facts.tasks, facts.unit) or _unrecorded_reviews(facts, build)
    bad = open_cards or [i for i in needed if not _reviewed(facts, i, build, target) or not (
        _lane_reported(facts, i, lanes[i], row) if i in lanes else reviewers[i]["state"] in SPECIALIST_VERDICTS)]
    if bad:
        raise selection_refusal(f"required review {', '.join(bad)} is unfinished or not bound to Build {build['id']}'s round; "
                          "finish it or run a fresh Verify")
    return lanes, reviewers


def _code_finding(facts: FindingFacts, fid: str, lane: str, item: Any) -> dict[str, Any]:
    entry = next((e for e in facts.ledger["entries"] if e["id"] == fid), None)
    kind = item.get("kind") if isinstance(item, Mapping) else None
    if kind in ("scenario", "verification"):
        raise selection_refusal(f"{fid} is a {kind} finding; it needs a scenario or verification fix and re-Verify, not a Build")
    if entry is None or entry["status"] != "open" or kind != "code" or finding_failures(lane, 1, item):
        raise selection_refusal(f"{fid} is not an open, valid `code` finding of its {lane} lane")
    return {"id": fid, "by": f"lane `{lane}`", "evidence": {"severity": entry["severity"], **entry["evidence"]}}


def select_findings(facts: FindingFacts, ids: Sequence[str]) -> tuple[ReviewTarget, Mapping[str, Any], list[dict[str, Any]]]:
    """``(reviewed target, the Build that delivered it, the selected findings)`` when every id of ``ids`` is current
    open evidence a Build can repair, else ``ValueError`` for the whole selection.

    Only the Unit's newest done Build and the newest recorded round of exactly its target count: an open ``code``
    finding of a built-in lane (either severity) or a finding of any specialist's ``reject``. This permits a Retry;
    it makes nothing mandatory and changes no Verdict, gate or allowance."""
    build, row, target = _current_delivery(facts)
    lanes, reviewers = round_reviews(facts, build, row, target)
    cards = {str(t["id"]): t for t in facts.tasks}
    out = []
    for fid in ids:
        card_id, _, ordinal = fid.partition("#")
        if card_id not in lanes and (card_id not in reviewers or not _reviewed(facts, card_id, build, target)):
            raise selection_refusal(f"{fid} is not from the current Verify round of Build {build['id']}, or its Card reports "
                                    "another target")
        run, meta = completed_run(facts.runs, cards[card_id])
        recorded = meta.get("findings")
        found: list[Any] = recorded if isinstance(recorded, list) else []
        if int(ordinal) > len(found):
            raise selection_refusal(f"{fid} is past the findings Card {card_id} currently records")
        item = found[int(ordinal) - 1]
        finding = _code_finding(facts, fid, lanes[card_id], item) if card_id in lanes else \
            specialist_finding(facts, fid, reviewers[card_id], item)
        out.append({**finding, "card_id": card_id, "run_id": run.get("id")})
    return target, build, out
