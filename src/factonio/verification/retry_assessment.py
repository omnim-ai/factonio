"""Retry limit (Pure Core, zero I/O): the Retry allowance under the owner's recorded decision, the assessment Card's
outcome contract, its trusted header stamps and the Markdown of the assessment Card and the `## Fix Inventory`.

- **Allowance** (`retry_allowance`): with no governing decision the existing budget (`check_unit_retry_budget`)
  decides. The governing decision is the Unit's newest valid ``retry_limit_decision`` row (`recurrence.governing_terms`):
  ``complete_fix`` allows exactly one Build stamped with it, ``verification_problem`` none, ``different_approach`` /
  ``spec_conflict`` none until a Card stamped ``- Amendment for decision:`` with it is ``done``, then the existing
  budget (`summarize_unit_retries` / `check_unit_retry_budget`) over only the Builds stamped with it: a fresh
  ``max_retries`` Retries after the first. A refusal that is not the owner's choice is the **limit**: the shell then
  assesses.
- **Owner-directed Builds** (`decision_effect`): in a Workstream whose resolved mode is ``quick`` (no amendable Define
  contract) ``different_approach`` / ``spec_conflict`` need no amendment: the owner's non-blank why directs each Build
  under the decision (`render_owner_direction`) within the same fresh budget, and each Build after the first needs a
  new Verify rejection of the newest Build stamped with it (`recurrence.newest_build_rejected`). Any other or
  unknown mode keeps the amendment, and so does a decision approved for one (`decision_mode`).
- **Assessment** (`assessment_handoff_failures`): exactly one outcome with a non-blank ``why`` and ``recommendation``;
  ``complete_fix`` also needs an inventory whose ``finding_ids`` cover every open-code id of the Card's own ledger
  (`ledger_open_code_ids`); any other outcome's inventory, when supplied, must be well formed. The owner's
  ``complete_fix`` needs that inventory whatever the outcome (`retry_choice_failures`).
- **Binding** (`decision_binding_failures`): a decision authorizes only the Repository, Workstream and Unit its
  assessment Card is stamped for, and only a choice its outcome backs. A `DECISION_SCHEMA` decision also pins the
  assessed run and result (`result_digest`), its effect and every other term (`approval_digest`): only that completed
  result is ever validated, rendered or spent (`decided_result`).
- **Assessment episode** (`current_assessment`, `creation_agrees`): the newest Build's assessment is a fact, never a
  search result: a keyed Card stamped for another scope or contradicting its append-only creation record, or a key no
  Card holds while the Trail records one, is unknown, never absence. A `TRIGGER_STAMP` Card also owes a diagnosis,
  checked at its handoff, at every read and when the owner's decision is recorded or used
  (`assessment_result_failures`). Its stop counts are the recorded ones (`stop_counts`). `recurrence.retry_authority`
  decides what an episode, a decision and the governing evidence allow together.
- **Amendments** (`amendment_refusal`): an ``approach`` / ``spec_conflict`` Define amendment needs the Unit's
  governing ``different_approach`` / ``spec_conflict`` decision, a ``scenario_fix`` an open non-code ledger finding.
  ``approach`` and ``scenario_fix`` Cards carry the `promise_digest` of the Specification's promise (Goals and
  Non-goals), which the Define handoff gate compares with the amended ``spec.md``.
- **Promise approval** (`promise_approved`): the owner's ``promise_approval`` row authorizes exactly one amendment
  Card (id, Workstream, Unit, stamped digest) to hand off a changed promise, and nothing else.
- **Stamps** are read only from `card_header_block`, so text below the header can never forge one; a header whose
  amendment stamps are duplicated or malformed fails closed (`amendment_stamps`).
"""

from __future__ import annotations

import re
from typing import Any, Collection, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import (
    AMENDMENT_REASONS, ASSESS_PHASE, RETRY_OUTCOMES as OUTCOMES, barrier_text, names_any,
)
from .findings_ledger import GROUP_OPEN_CODE, LEDGER_HEADING
from .panel import (
    check_unit_retry_budget, classify_phase_from_card, parse_json_dict, parse_unit_slug, summarize_unit_retries,
)
from .panel_parts.stamps import REPO_LINE_RE, card_header_block
from . import rounds
from .review_correction import (
    FIX_INVENTORY_HEADING as FIX_INVENTORY_HEADING, owner_line, render_fix_inventory as render_fix_inventory, shown_line, undeliverable_terms,
    unsafe_term_failures,
)
from .rounds import GOVERNING_LABEL, board_order, completed_round, sealed_digest
from .use_cases import GOALS_TITLE, LINE_BREAK_RE, markdown_headings

ASSESS_SKILL = f"factonio:{ASSESS_PHASE}"
RETRY_LIMIT_DECISION = "retry_limit_decision"
# 2 pins the assessed run and result (`_pin_failures`); 1 is the original contract, read as it always was.
DECISION_SCHEMA, DECISION_SCHEMAS = 2, (1, 2)
_ORIGINAL_TERMS = {"schema", "workstream", "unit", "assessment_card_id", "choice", "retries_used", "max_retries"}
AMENDMENT_CHOICES: tuple[str, ...] = ("different_approach", "spec_conflict")
# Workstream modes without an amendable Define contract: there the owner's reason directs the next Build instead.
OWNER_DIRECTED_MODES: tuple[str, ...] = ("quick",)
EFFECTS: tuple[str, ...] = ("one_build", "directed_build", "amendment", "none")
AWAITING: tuple[str, ...] = ("verify", "assessment", "owner_decision", "amendment", "none")
INVENTORY_FIELDS: tuple[str, ...] = ("location", "violation", "fix")
OWNER_DIRECTION_HEADING = "## Owner Direction"
_DECISION_ID = r"d_[0-9a-f]{12}"
_RETRY_DECISION_RE = re.compile(rf"^- Retry decision: `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_AMENDMENT_RE = re.compile(rf"^- Amendment for decision: `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_ENTRY_ID_RE = re.compile(r"^- `([^`\n]+)` \(lane `", re.MULTILINE)
DIAGNOSES: tuple[str, ...] = ("overlooked_sibling", "regression", "incomplete_correction", "unclear_contract")
RECURRENCE_FIELDS: tuple[str, ...] = ("recurrence", "disproof")
_RESULT_FIELDS = ("outcome", "why", "recommendation", "inventory", "diagnosis", *RECURRENCE_FIELDS)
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
    return one_stamp(_RETRY_DECISION_RE, body)


def parse_amendment_stamp(body: Any) -> Optional[str]:
    """The decision id of a Card's one ``- Amendment for decision:`` header stamp, else ``None``."""
    return one_stamp(_AMENDMENT_RE, body)


def retry_decision_stamp_line(decision_id: str) -> str:
    """The ``- Retry decision:`` header line; ``ValueError`` unless it parses back to ``decision_id``."""
    line = f"- Retry decision: `{decision_id}`\n"
    if parse_retry_decision_stamp(line) != decision_id:
        raise ValueError(f"retry decision id {decision_id!r} is not a Decision Trail id")
    return line


def newest_assessment(tasks: Any, unit: Optional[str]) -> Optional[dict[str, Any]]:
    """The Unit's newest assessment Card (archived too) in Kanban Card order, else ``None``."""
    cards = [t for t in tasks if isinstance(t, Mapping) and classify_phase_from_card(t) == ASSESS_PHASE
             and parse_unit_slug(t.get("body")) == unit] if isinstance(tasks, (list, tuple)) else []
    ordered = board_order(cards)
    return ordered[-1] if ordered else None


def assessment_metadata(runs: Any) -> dict[str, Any]:
    """The completion metadata of an assessment Card: its newest run's, ``{}`` without runs."""
    rows = [r for r in runs if isinstance(r, Mapping)] if isinstance(runs, (list, tuple)) else []
    return parse_json_dict(rows[-1].get("metadata")) if rows else {}


def completed_result(runs: Any) -> dict[str, Any]:
    """`assessment_metadata` when the newest run ``completed``, else ``{}``: any other run recorded no result."""
    rows = [r for r in runs if isinstance(r, Mapping)] if isinstance(runs, (list, tuple)) else []
    return assessment_metadata(rows[-1:]) if rows and rows[-1].get("outcome") == "completed" else {}


def newest_run_id(runs: Any) -> Optional[int]:
    """The id of a Card's newest run (``runs`` oldest first) when it is a positive integer, else ``None``."""
    rows = [r for r in runs if isinstance(r, Mapping)] if isinstance(runs, (list, tuple)) else []
    rid = rows[-1].get("id") if rows else None
    return rid if type(rid) is int and rid > 0 else None


# --- Owner decisions ---------------------------------------------------------------------------------------------


def _blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def valid_retry_decision(row: Any, unit: Optional[str]) -> bool:
    """A ``retry_limit_decision`` row of ``unit`` (``None``: the implicit Unit) with `DECISION_SCHEMAS` evidence."""
    if not isinstance(row, Mapping) or row.get("decision") != RETRY_LIMIT_DECISION or _blank(row.get("id")):
        return False
    ev = row.get("evidence")
    return isinstance(ev, Mapping) and decision_schema(ev) in DECISION_SCHEMAS and ev.get("unit") == unit \
        and ev.get("choice") in OUTCOMES and not _blank(ev.get("assessment_card_id"))


def decision_schema(ev: Mapping[str, Any]) -> Optional[int]:
    return ev["schema"] if type(ev.get("schema")) is int else None


def decision_terms(row: Mapping[str, Any]) -> dict[str, Any]:
    ev = row["evidence"] if isinstance(row.get("evidence"), Mapping) else {}
    return {"id": str(row["id"]), "choice": ev.get("choice"), "why": row.get("why") or "", "effect": ev.get("effect"),
            "mode": ev.get("mode"), "why_source": ev.get("why_source"),
            "assessment_card_id": str(ev.get("assessment_card_id") or row.get("card_id"))}


def assessment_card(tasks: Sequence[Any], card_id: str) -> Optional[Mapping[str, Any]]:
    card = next((t for t in tasks if isinstance(t, Mapping) and str(t.get("id")) == card_id), None)
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def bound_amendments(tasks: Sequence[Any], decision: Optional[Mapping[str, Any]], workstream: str,
                     unit: Optional[str], repo: Optional[str] = None) -> list[dict[str, Any]]:
    """The Define amendment Cards of ``tasks`` stamped for exactly ``decision``, its reason, ``workstream``, ``unit``
    and no other Repository than ``repo`` (`amendment_binding_failures`), in Kanban Card order."""
    if decision is None:
        return []
    reason = next((r for r, c in _REASON_CHOICE.items() if c == decision["choice"]), None)
    if reason is None:
        return []
    return board_order([t for t in tasks if isinstance(t, Mapping) and not amendment_binding_failures(
        t, workstream=workstream, unit=unit, reason=reason, decision_id=decision["id"], repo=repo)])


def amendment_done(tasks: Sequence[Any], decision: Optional[Mapping[str, Any]], workstream: str,
                   unit: Optional[str], runs: Mapping[str, Any], repo: Optional[str] = None) -> bool:
    """Did one of ``decision``'s `bound_amendments` complete (`completed_round`)?"""
    return any(completed_round(t, runs.get(str(t["id"])))
               for t in bound_amendments(tasks, decision, workstream, unit, repo))


def result_digest(metadata: Any, body: Any) -> str:
    """The sha256 of the result an assessment run recorded under its Card's contract: outcome, texts, exact inventory
    and diagnosis with the ids that inventory owes. Any change to one of them is another result."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    terms = [{k: meta.get(k) for k in _RESULT_FIELDS}, ledger_open_code_ids(body), requires_diagnosis(body)]
    return sealed_digest(terms)


def decided_result(ev: Mapping[str, Any], runs: Any) -> dict[str, Any]:
    """The completion metadata a decision's evidence ``ev`` approved among its Card's ``runs``: exactly the pinned
    ``assessment_run_id``'s (``{}``: gone, undecodable or not completed), or the newest run's under the original
    contract, which recorded no run."""
    if decision_schema(ev) != DECISION_SCHEMA:
        return assessment_metadata(runs)
    listed = runs if isinstance(runs, (list, tuple)) else ()
    return completed_result([r for r in listed if isinstance(r, Mapping) and _is_run(r.get("id"))
                                and r["id"] == ev.get("assessment_run_id")][:1])


def _is_run(value: Any) -> bool:
    return type(value) is int and value > 0


def approval_digest(row: Mapping[str, Any]) -> str:
    """The sha256 of everything a `DECISION_SCHEMA` row states: scope, Card, owner, why and evidence (but itself)."""
    ev = {k: v for k, v in row["evidence"].items() if k != "approval_sha256"}
    terms = [ev, *(row.get(k) for k in ("decision", "repo_slug", "card_id", "actor", "why"))]
    return sealed_digest(terms)


def _pin_failures(ev: Mapping[str, Any], result: Mapping[str, Any], body: Any) -> list[str]:
    """Why a `DECISION_SCHEMA` decision does not pin the ``result`` it approved (``[]``: it does, or an original one)."""
    if decision_schema(ev) != DECISION_SCHEMA:  # the original contract had no other terms: this one was downgraded
        return ["it carries terms its schema does not have"] if set(ev) - _ORIGINAL_TERMS or requires_diagnosis(body) \
            else []
    if not _is_run(ev.get("assessment_run_id")) or _blank(ev.get("result_sha256")):
        return ["it does not record the assessed run and result it approved"]
    return [] if ev["result_sha256"] == result_digest(result, body) else \
        [f"run {ev['assessment_run_id']} no longer holds the result the owner approved"]


def decision_binding_failures(row: Any, *, repo: Mapping[str, Any], workstream: str, unit: Optional[str],
                              tasks: Sequence[Any], runs: Mapping[str, Any]) -> list[str]:
    """Why a ``retry_limit_decision`` row does not authorize Builds of ``unit`` in ``workstream`` of ``repo``
    (``slug`` and full ``repo`` name): its Repository, Workstream and Unit must be the ones its assessment Card (a Card
    of ``tasks``) is stamped for, and the result it approved must still be the approved one and back its choice
    (`decided_result`, `_pin_failures`, `retry_choice_failures`). ``[]``: it binds."""
    if not valid_retry_decision(row, unit):
        return [f"it is no schema-1 or schema-2 Retry-limit decision of {unit or 'the implicit Unit'}"]
    ev = row["evidence"]
    out = [f"its {name} {got!r} is not {want!r}" for name, got, want in (
        ("Repository", row.get("repo_slug"), repo["slug"]), ("Workstream", ev.get("workstream"), workstream)
    ) if got != want]
    card = assessment_card(tasks, str(ev["assessment_card_id"]))
    if card is None:
        return out + [f"{ev['assessment_card_id']} is no assessment Card of Workstream {workstream}"]
    body = card.get("body")
    stamped = assessment_stamps(body)
    if stamped != (repo["repo"], workstream, unit):
        out.append(f"assessment Card {card['id']} is stamped for Repository {stamped[0]!r}, Workstream "
                   f"{stamped[1]!r}, Unit {stamped[2]!r}, not {repo['repo']!r}, {workstream!r}, {unit!r}")
    result = decided_result(ev, runs.get(card["id"]))
    return out + _pin_failures(ev, result, body) + assessment_result_failures(result, body, ev["choice"])


def decision_effect(mode: Any, choice: Any) -> str:
    """What the owner's ``choice`` does in a Workstream of resolved ``mode`` (one of `EFFECTS`): ``one_build``
    (``complete_fix``), ``directed_build`` (an amendment choice in an `OWNER_DIRECTED_MODES` mode: the owner's why
    directs the next Build), ``amendment`` (an amendment choice in any other or unknown mode) or ``none``."""
    if choice == "complete_fix":
        return "one_build"
    if choice in AMENDMENT_CHOICES:
        return "directed_build" if mode in OWNER_DIRECTED_MODES else "amendment"
    return "none"


def decision_mode(mode: Any, decision: Optional[Mapping[str, Any]]) -> Any:
    """The ``mode`` ``decision`` is read in: unknown once approved for another effect than directing Builds, so a later
    ``quick`` mode never turns its why into an owner direction."""
    return mode if decision is None or decision.get("effect") in (None, "directed_build") else None


def owner_reason_required(mode: Any, choice: Any) -> bool:
    """Must the owner type the why of ``choice``, which directs the next Build? Then no recommendation stands in for it."""
    return decision_effect(mode, choice) == "directed_build"


def owner_reason_failures(mode: Any, choice: Any, why: Any) -> list[str]:
    """Why a required owner reason is missing: ``[]`` when none is required or ``why`` is a non-blank string."""
    if owner_reason_required(mode, choice) and _blank(why):
        return [f"why is required: in a {mode} Workstream the owner's {choice} reason is the direction the next Build "
                "follows (there is no Specification amendment); give a non-blank why"]
    return []


def decision_why(mode: Any, choice: str, typed: Optional[str], result: Mapping[str, Any], card_id: str,
                 dashboard: bool) -> Optional[str]:
    """The why to record: the owner's ``typed`` one, or on the ``dashboard`` the assessed ``result``'s recommendation
    where the choice directs no Build; ``ValueError`` when the needed one is missing or an unneeded one is given."""
    missing = owner_reason_failures(mode, choice, typed)
    if missing:
        raise ValueError(f"{missing[0]}; nothing was recorded")
    if not dashboard or owner_reason_required(mode, choice):
        return typed
    if typed is not None:
        raise ValueError(f"why is not accepted for {choice} here: the assessment's recommendation is recorded as "
                         "the why")
    recommendation = result.get("recommendation")
    if not isinstance(recommendation, str) or not recommendation.strip():
        raise ValueError(f"assessment Card {card_id} holds no recommendation to record as the why")
    return barrier_text(recommendation.strip())


# --- Allowance ---------------------------------------------------------------------------------------------------


def _verdict(allowed: bool, reason: str, *, awaiting: Optional[str] = None, limit: bool = False,
             decision: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    return {"allowed": allowed, "reason": reason, "awaiting": awaiting, "limit": limit,
            "decision_id": decision["id"] if decision else None}


def _stamped(builds: Sequence[Mapping[str, Any]], decision_id: str) -> int:
    return sum(1 for b in builds if parse_retry_decision_stamp(b.get("body")) == decision_id)


def _fresh_entry(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                 decision_id: str) -> Optional[Mapping[str, Any]]:
    """The existing Retry accounting over only the Builds stamped with ``decision_id``: dispatcher re-runs spend it,
    proven interruptions do not. ``None`` before the first."""
    stamped = [b for b in builds if parse_retry_decision_stamp(b.get("body")) == decision_id]
    entries = summarize_unit_retries(stamped, runs, max_retries=max_retries, implicit_unit=True)["by_unit"]
    return next(iter(entries.values()), None)


def _fresh_budget(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                  decision_id: str) -> tuple[bool, str]:
    if type(max_retries) is not int or max_retries <= 0:
        return False, f"max_retries {max_retries!r} is not a positive integer"
    return check_unit_retry_budget(_fresh_entry(builds, runs, max_retries, decision_id), max_retries)


def active_allowance(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                     decision: Optional[Mapping[str, Any]], verdict: Mapping[str, Any], mode: Any, lifetime: int
                     ) -> tuple[int, Optional[int]]:
    """``(used, limit)`` of the allowance the next Build draws on, never the Unit's ``lifetime`` Retries once a
    decision grants its own: ``complete_fix`` one Build (one more Retry), a fresh budget the Retries after its first
    stamped Build. Without a decision, or while one grants nothing yet, the ordinary budget."""
    if decision is None or verdict["awaiting"] in ("none", "amendment"):
        return lifetime, max_retries
    if decision_effect(mode, decision["choice"]) == "one_build":
        return _stamped(builds, decision["id"]), 1
    return int((_fresh_entry(builds, runs, max_retries, decision["id"]) or {}).get("retries") or 0), max_retries


def next_build_budget(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                      decision: Mapping[str, Any], mode: Any, lifetime: int) -> str:
    """How a Build under ``decision`` counts in its ledger: in that decision's own allowance, its ``lifetime`` Retry apart."""
    did, total = decision["id"], f"Retry {lifetime} over the Unit's lifetime"
    if decision_effect(mode, decision["choice"]) == "one_build":
        return f"the one Build decision {did} allows ({total})"
    used = int((_fresh_entry(builds, runs, max_retries, did) or {}).get("executions") or 0)
    return (f"Build {used + 1} under decision {did}: {used} of {rounds.retries(max_retries)} used, "
            f"{max((max_retries or 0) - used, 0)} remaining ({total})")


def _directed_refusal(builds: Sequence[Mapping[str, Any]], decision: Mapping[str, Any],
                      newest_rejected: bool) -> Optional[dict[str, Any]]:
    """The refusal of a ``directed_build`` decision before its budget: no usable owner reason, or Builds already
    stamped with it but the Unit's newest Build is not one of them with a new Verify rejection of its round."""
    choice, did = decision["choice"], decision["id"]
    if _blank(decision.get("why")):
        return _verdict(False, f"the owner's {choice} decision {did} records no reason to direct a Build",
                        awaiting="none", decision=decision)
    if _stamped(builds, did) and not (newest_rejected and parse_retry_decision_stamp(builds[-1].get("body")) == did):
        return _verdict(False, f"the Build the owner's {choice} decision {did} directed has no new Verify rejection; "
                               "a further Build under it needs one", awaiting="verify", decision=decision)
    return None


def _decision_allowance(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                        decision: Mapping[str, Any], amendment_done: bool, mode: Any,
                        newest_rejected: bool) -> dict[str, Any]:
    choice, effect = decision["choice"], decision_effect(mode, decision["choice"])
    if effect == "none":
        return _verdict(False, "the owner chose verification_problem: the fix is in verification, not a Build",
                        awaiting="none", decision=decision)
    if effect == "directed_build":
        refusal = _directed_refusal(builds, decision, newest_rejected)
        if refusal is not None:
            return refusal
    elif effect == "amendment" and not amendment_done:
        return _verdict(False, f"the owner chose {choice}: a Build waits for the done amendment Card stamped with "
                               f"decision {decision['id']}", awaiting="amendment", decision=decision)
    if effect == "one_build":
        stamped = _stamped(builds, decision["id"])
        allowed, why = stamped < 1, f"{stamped} of 1"
    else:
        allowed, why = _fresh_budget(builds, runs, max_retries, decision["id"])
    if allowed:
        return _verdict(True, "", decision=decision)
    return _verdict(False, f"the Builds the owner's {choice} decision {decision['id']} allows are spent ({why})",
                    limit=True, decision=decision)


def retry_allowance(builds: Sequence[Mapping[str, Any]], max_retries: Optional[int],
                    decision: Optional[Mapping[str, Any]], amendment_done: bool, *,
                    budget: tuple[bool, str], runs: Mapping[str, Any], mode: Any = None,
                    newest_rejected: bool = False) -> dict[str, Any]:
    """May another Build Card of the Unit be spawned? ``{allowed, reason, awaiting, limit, decision_id}``.

    ``builds`` are the Unit's Build Cards, ``runs`` the ``task_runs`` by Card id, ``decision`` its
    `recurrence.governing_terms`, ``amendment_done`` whether a ``done`` Card carries that decision's amendment stamp,
    ``budget`` the `check_unit_retry_budget` result, ``mode`` the Workstream's resolved mode (``None``: unknown, never
    owner-directed; `decision_mode`) and ``newest_rejected`` `recurrence.newest_build_rejected`.
    ``limit`` marks a refusal the assessment flow answers; ``awaiting`` names the owner's choice that refuses.
    """
    if decision is None:
        allowed, reason = budget
        return _verdict(allowed, reason, limit=not allowed)
    return _decision_allowance(builds, runs, max_retries, decision, amendment_done, mode, newest_rejected)


def can_assess(newest_build: Optional[Mapping[str, Any]], *, runs: Any, has_evidence: bool,
               unfinished: Sequence[str]) -> bool:
    """Is there something to assess: the newest Build a `completed_round` (its ``runs``) with a completed Verdict or
    Mechanical Verification receipt of its round, and no unfinished Verify Card of the Unit?"""
    return newest_build is not None and completed_round(newest_build, runs) and has_evidence and not unfinished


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


# --- Assessment outcome ------------------------------------------------------------------------------------------


def ledger_open_code_ids(body: Any) -> list[str]:
    """The finding ids listed under the ``Open: fix in this Change`` group of the body's generated ledger."""
    text = body.replace("\r\n", "\n") if isinstance(body, str) else ""
    _, _, ledger = text.partition(f"\n{LEDGER_HEADING}\n")
    _, _, rest = f"\n{ledger}".partition(f"\n### {GROUP_OPEN_CODE}\n")
    section = rest.split("\n### ", 1)[0].split("\n## ", 1)[0]
    return _ENTRY_ID_RE.findall(section)


def _item_failures(n: int, item: Any) -> list[str]:
    if not isinstance(item, Mapping):
        return [f"inventory[{n}] must be an object with finding_ids, location, violation and fix"]
    ids = item.get("finding_ids")
    out = [] if isinstance(ids, list) and ids and not any(_blank(i) for i in ids) else \
        [f"inventory[{n}].finding_ids must be a non-empty list of finding ids"]
    return out + [f"inventory[{n}].{key} must be a non-blank string" for key in INVENTORY_FIELDS if _blank(item.get(key))]


def _inventory_failures(inventory: Any, open_code_ids: Sequence[str]) -> list[str]:
    if not isinstance(inventory, list) or not inventory:
        return ["complete_fix needs a non-empty inventory of every remaining violation"]
    out = [f for n, item in enumerate(inventory) for f in _item_failures(n, item)]
    covered = {i for item in inventory if isinstance(item, Mapping) and isinstance(item.get("finding_ids"), list)
               for i in item["finding_ids"] if isinstance(i, str)}
    missing = ", ".join(i for i in open_code_ids if i not in covered)
    return out + ([f"inventory finding_ids miss open-code ledger ids: {missing}"] if missing else [])


def assessment_handoff_failures(metadata: Any, open_code_ids: Sequence[str]) -> list[str]:
    """Why an assessment Card's completion ``metadata`` is not a valid outcome (``[]`` when it is). Any other
    outcome's optional ``inventory``, when supplied (not ``None``), must be a list of well-formed items; its ledger
    coverage only gates a ``complete_fix`` choice (`retry_choice_failures`)."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    outcome = meta.get("outcome")
    if outcome not in OUTCOMES:
        return [f"metadata.outcome must be exactly one of {', '.join(OUTCOMES)}"]
    out = [f"metadata.{key} must be a non-blank string" for key in ("why", "recommendation") if _blank(meta.get(key))]
    inventory = meta.get("inventory")
    if outcome == "complete_fix":
        out += _inventory_failures(inventory, open_code_ids)
    elif inventory is not None:
        out += [f for n, item in enumerate(inventory) for f in _item_failures(n, item)] \
            if isinstance(inventory, list) else ["metadata.inventory must be a list of inventory items"]
    return out


def retry_choice_failures(metadata: Any, open_code_ids: Sequence[str], choice: str) -> list[str]:
    """Why the owner cannot record ``choice`` on an assessment with this completion ``metadata`` (``[]``: can):
    a valid outcome, and for ``complete_fix`` the complete inventory whatever outcome the assessment recommended."""
    out = assessment_handoff_failures(metadata, open_code_ids)
    meta = metadata if isinstance(metadata, Mapping) else {}
    if choice == "complete_fix" and meta.get("outcome") != "complete_fix":
        out += _inventory_failures(meta.get("inventory"), open_code_ids)
    return out


# --- Rendering ---------------------------------------------------------------------------------------------------


def _opened(decision: Mapping[str, Any]) -> str:
    return "after a repeated defect, before the Retry limit" if decision.get("trigger") == REPEATED_DEFECT \
        else "at the Retry limit"


def render_owner_direction(decision: Mapping[str, Any], recommendation: Any, hidden: Optional[Collection[str]] = ()) -> str:
    """The ``## Owner Direction`` of each Build a ``directed_build`` decision allows: the owner's why (folded,
    holdout-scrubbed prose below the trusted header, never a stamp) binds; the assessment's recommendation is context
    only."""
    rec = recommendation if isinstance(recommendation, str) and recommendation.strip() else "none"
    return (f"\n{OWNER_DIRECTION_HEADING}\n"
            f"The owner chose `{decision['choice']}` (decision `{decision['id']}`) {_opened(decision)}. This Workstream "
            "has no Specification amendment: the owner's direction below binds this Build and wins over the "
            "assessment's recommendation wherever they differ.\n"
            f"Owner's direction: {owner_line(decision['why'], hidden)}\n"
            f"Assessment recommendation (context only): {shown_line(rec, hidden)}\n")


def _choices_rule(mode: Any) -> str:
    if decision_effect(mode, "different_approach") != "directed_build":
        return ""
    return (f" This `{mode}` Workstream has no Specification to amend: under `different_approach` or `spec_conflict` "
            "the owner's typed reason directs the next Build.")


def render_assessment_card(*, header: Mapping[str, Any], builds: Sequence[tuple[str, str]], ledger: str,
                           repeated: bool = False, governing: Optional[Sequence[Any]] = None) -> str:
    """The assessment Card body: trusted header, read-only deliverable, Information Barrier, then the full ledger.
    ``header`` carries ``full_repo``, ``repo_path``, ``workstream``, ``unit_line``, ``retries_used``, ``max_retries``, ``spec_path``, ``diff_command`` and optionally the Workstream's ``mode``; ``builds`` every previous
    Build Card ``(id, title)``. ``repeated`` stamps an early assessment of a repeated defect (`TRIGGER_STAMP`), whose
    ``ledger`` ends with its ``## Recurring Defect`` section. ``governing`` are the runs its creation record lists
    (`rounds.opened_on`).
    """
    h = header
    previous = "".join(f"- Previous Build Card: `{cid}` ({owner_line(title)})\n" for cid, title in builds)
    reached = ("A repeated blocking defect stopped the Unit's next repair before its Retry limit (`## Recurring "
               "Defect` below)." if repeated else "The Unit reached its Retry limit.")
    return (
        "## Factonio Retry Assessment Card\n"
        f"- Repository: `{h['full_repo']}` (`{h['repo_path']}`)\n"
        f"- Workstream: `{h['workstream']}`\n"
        f"{h['unit_line']}"
        f"{TRIGGER_STAMP + chr(10) if repeated else ''}"
        f"{'' if governing is None else f'{GOVERNING_LABEL} `{sealed_digest(governing)}`' + chr(10)}"
        f"- Retry assessment: retries {h['retries_used']} of {h['max_retries']}\n"
        f"- Specification: `{h['spec_path']}`\n"
        f"- Cumulative diff of the newest Change: `{h['diff_command']}`\n"
        f"{previous}\n"
        "## Assessment\n"
        f"{reached} Decide, read-only, exactly one outcome for the owner: `complete_fix` (one "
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


# --- The assessment episode: its Card, trigger and stop counts against the append-only creation record -------------


REPEATED_DEFECT, RETRY_LIMIT = "repeated_defect", "retry_limit"
_TRIGGER_LABEL = "- Assessment trigger:"
TRIGGER_STAMP = f"{_TRIGGER_LABEL} `{REPEATED_DEFECT}`"
REPEATED_TITLE = "[assess] Repeated defect:"  # how an early assessment Card's title starts
WORKSTREAM_RE = re.compile(r"^- Workstream: `([^`\n]+)`[ \t]*$", re.MULTILINE)


def one_stamp(pattern: re.Pattern[str], body: Any) -> Optional[str]:
    found = pattern.findall(card_header_block(body))
    return found[0] if len(found) == 1 else None


def assessment_idempotency_key(workstream: str, unit: Optional[str], newest_build_id: str) -> str:
    """One assessment Card per budget state: the Workstream, the Unit (``-``: implicit) and its newest Build Card."""
    return f"retry-assessment:{workstream}:{unit or '-'}:{newest_build_id}"


def assessment_stamps(body: Any) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """The ``(Repository, Workstream, Unit)`` an assessment Card's trusted header is stamped for."""
    return one_stamp(REPO_LINE_RE, body), one_stamp(WORKSTREAM_RE, body), parse_unit_slug(body)


def keyed_card(tasks: Sequence[Mapping[str, Any]], keys: Mapping[str, Any], key: str) -> Optional[Mapping[str, Any]]:
    """The newest Card of the snapshot ``tasks`` (archived too) whose idempotency key (``keys``: Card id -> key) is
    ``key``, else ``None``. Unlike Hermes's replay rule, archiving a Card never makes its key absent."""
    hits = board_order([t for t in tasks if keys.get(str(t.get("id"))) == key])
    return hits[-1] if hits else None


def scoped_assessment(card: Optional[Mapping[str, Any]], *, repo: Optional[str], workstream: str,
                      unit: Optional[str]) -> Optional[Mapping[str, Any]]:
    """``card`` (the newest Build's `keyed_card` assessment Card, archived too: archiving answers nothing) when it is
    an assessment Card stamped for exactly Repository ``repo``, ``workstream`` and ``unit``, else ``None``."""
    if card is None or classify_phase_from_card(card) != ASSESS_PHASE:
        return None
    return card if assessment_stamps(card.get("body")) == (repo, workstream, unit) else None


SPAWN_ASSESSMENT = "spawn_assessment"  # the Decision Trail transition recording each assessment Card's key


def recorded_assessments(rows: Sequence[Any], key: str) -> list[str]:
    """The Card ids the Decision Trail's `SPAWN_ASSESSMENT` ``rows`` record as spawned under assessment key ``key``:
    the durable trace that the episode exists; rows of any other key are unrelated history."""
    return [str(r.get("card_id")) for r in rows if isinstance(r, Mapping) and r.get("decision") == SPAWN_ASSESSMENT
            and isinstance(r.get("evidence"), Mapping) and r["evidence"].get("idempotency_key") == key]


def own_records(card_id: str, spawns: Sequence[Any]) -> list[Mapping[str, Any]]:
    """The creation records of assessment Card ``card_id`` among ``spawns``."""
    return [r for r in spawns if isinstance(r, Mapping) and r.get("decision") == SPAWN_ASSESSMENT
            and str(r.get("card_id")) == card_id]


def _stamped_trigger(body: Any) -> Optional[str]:
    """The trigger the trusted header states: `REPEATED_DEFECT` for exactly one `TRIGGER_STAMP`, `RETRY_LIMIT` without
    any trigger line, ``None`` for a malformed, unknown or repeated one."""
    lines = rounds.header_lines(card_header_block(body), _TRIGGER_LABEL)
    return RETRY_LIMIT if not lines else REPEATED_DEFECT if lines == [TRIGGER_STAMP] else None


def newer_contract(card: Mapping[str, Any], rows: Sequence[Any]) -> bool:
    """Was assessment ``card`` opened under the contract that records its whole creation and its completion
    (`rounds.ASSESSMENT_CONTRACT`)? Any trace of it left on the Card, in its creation records or its completion records
    among the Trail ``rows`` says so: losing the others damages a newer Card and never makes it an original one."""
    header, cid = card_header_block(card.get("body")), str(card.get("id"))
    stated = [r["evidence"] for r in own_records(cid, rows) if isinstance(r.get("evidence"), Mapping)]
    return rounds.governed(header) or bool(rounds.header_lines(header, _TRIGGER_LABEL)) \
        or str(card.get("title") or "").startswith(REPEATED_TITLE) \
        or any(key in e for e in stated for key in (*rounds.CREATION_TERMS, "repeats")) \
        or bool(rounds.completions_of(cid, rows))


def assessment_problem(card: Mapping[str, Any], run_id: Any, result_sha256: Any, rows: Sequence[Any]) -> str:
    """`rounds.completion_problem` of run ``run_id`` of a `newer_contract` assessment ``card`` against the Trail
    ``rows``; an original one, whose completion nothing recorded, stands on its own run (``""``)."""
    cid = str(card.get("id"))
    return rounds.completion_problem(cid, run_id, result_sha256, own_records(cid, rows), rows) \
        if newer_contract(card, rows) else ""


def withheld_terms(card: Mapping[str, Any], rows: Sequence[Any], choice: Any, result: Mapping[str, Any], why: Any,
                   hidden: Collection[str]) -> list[str]:
    """`undeliverable_terms` of ``choice`` on assessment ``card``; an original one (not `newer_contract`) keeps the
    validation it had, but no reason naming a ``hidden`` name is recorded for it either."""
    if newer_contract(card, rows):
        return undeliverable_terms(choice, result, why, ledger_open_code_ids(card.get("body")), hidden)
    return ["why"] if names_any(str(why), hidden) else []


def _recorded_trigger(row: Mapping[str, Any], body: Any, repo_slug: Optional[str], newer: bool) -> Optional[str]:
    """The original trigger a `SPAWN_ASSESSMENT` ``row`` records; ``None`` when its evidence cannot be read, names
    another Repository, Workstream, Unit or Build than its own key and the Card's header or, on a `newer_contract` Card,
    lacks one of the terms that contract always recorded. A record from before early assessments states no trigger
    (`RETRY_LIMIT`)."""
    evidence = row.get("evidence")
    if not isinstance(evidence, Mapping) or row.get("repo_slug") != repo_slug:
        return None
    _, workstream, unit = assessment_stamps(body)
    if evidence.get("unit") != unit or evidence.get("idempotency_key") != assessment_idempotency_key(
            str(workstream), unit, str(evidence.get("newest_build_id"))):
        return None
    if not newer:
        return RETRY_LIMIT
    if any(key not in evidence for key in rounds.CREATION_TERMS) or evidence["contract"] != rounds.ASSESSMENT_CONTRACT \
            or row.get("result", "spawned") != "spawned":
        return None  # part of what it was opened on is lost: unknown, never an original record
    if not rounds.opened_on(card_header_block(body), evidence["governing"], required=True) or evidence["mandatory"] != ledger_open_code_ids(body):
        return None  # not the runs its Card was created with, or not the findings its inventory owes
    return evidence["trigger"] if evidence["trigger"] == (REPEATED_DEFECT if evidence.get("repeats") else RETRY_LIMIT) else None


def creation_agrees(card: Mapping[str, Any], spawns: Sequence[Any], *, repo_slug: Optional[str],
                    key: Optional[str] = None) -> bool:
    """Do assessment Card ``card``'s trusted header and its append-only creation records among ``spawns`` (the
    Workstream's `SPAWN_ASSESSMENT` rows) state the same scope, Build and trigger, and, given the ``key`` the Card
    holds, that key? ``False``: which episode it answers is unknown, so it is neither a repeated-defect nor an ordinary
    assessment. A Card from before governing evidence was recorded stands on its own header without a record, unless
    its key was recorded for another Card. A `newer_contract` one always had it: what it was opened on is lost, and
    today's evidence never replaces that. A header that names an
    identity twice agrees with nothing."""
    body, cid, stamped = card.get("body"), str(card.get("id")), _stamped_trigger(card.get("body"))
    own, newer = own_records(cid, spawns), newer_contract(card, spawns)
    if stamped is None or not rounds.one_identity(card_header_block(body)):
        return False
    if not own:
        return not newer and not (key and recorded_assessments(spawns, key))
    return all(_recorded_trigger(r, body, repo_slug, newer) == stamped and key in (None, r["evidence"]["idempotency_key"])
               for r in own)


def current_assessment(card: Optional[Mapping[str, Any]], *, key: str, spawns: Sequence[Any],
                       repo: Mapping[str, Any], workstream: str, unit: Optional[str]
                       ) -> tuple[Optional[Mapping[str, Any]], bool]:
    """``(current, known)`` of the newest Build: ``current`` its `scoped_assessment` of the Card ``card`` holding its
    assessment ``key`` (`keyed_card`); ``known`` ``False`` when that cannot be established: that Card is no assessment
    Card stamped for this scope or contradicts its creation record (`creation_agrees`; never adopted as current, never
    absence), or no Card holds the key while ``spawns`` record an assessment spawned under it (a lost Card or key).
    ``repo``: the registered Repository's ``slug`` and full ``repo`` name."""
    if card is None:
        return None, not recorded_assessments(spawns, key)
    current = scoped_assessment(card, repo=repo.get("repo"), workstream=workstream, unit=unit)
    if current is None or not creation_agrees(current, spawns, repo_slug=repo.get("slug"), key=key):
        return None, False
    return current, True


def requires_diagnosis(body: Any) -> bool:
    """Was the assessment Card created for a repeated defect (exactly `TRIGGER_STAMP` in its header)?"""
    return TRIGGER_STAMP in rounds.header_lines(card_header_block(body), _TRIGGER_LABEL)


def assessment_trigger(body: Any) -> str:
    """The trigger an existing assessment Card was created for, from its stamped contract: `REPEATED_DEFECT` (it owes
    a diagnosis) or `RETRY_LIMIT`. A reused Card keeps it whatever the Retry limit is now."""
    return REPEATED_DEFECT if requires_diagnosis(body) else RETRY_LIMIT


def counts_agree(body: Any, records: Sequence[Mapping[str, Any]]) -> bool:
    """`rounds.counts_agree` of an assessment Card's ``body``."""
    return rounds.counts_agree(card_header_block(body), records)


def stop_counts(body: Any, records: Sequence[Mapping[str, Any]] = ()) -> tuple[Optional[int], Optional[int]]:
    """`rounds.stop_counts` of an assessment Card's ``body``."""
    return rounds.stop_counts(card_header_block(body), records)


# --- Assessment of a repeat --------------------------------------------------------------------------------------


def recurrence_handoff_failures(metadata: Any) -> list[str]:
    """Why a repeated-defect assessment's completion ``metadata`` lacks its diagnosis (``[]``: it has one)."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    out = [] if meta.get("diagnosis") in DIAGNOSES else [f"metadata.diagnosis must be one of {', '.join(DIAGNOSES)}"]
    return out + [f"metadata.{key} must be a non-blank string" for key in RECURRENCE_FIELDS if _blank(meta.get(key))]


def assessment_result_failures(metadata: Any, body: Any, choice: Optional[str] = None) -> list[str]:
    """Why an assessment Card (``body``: its stamped contract) holds no usable result in ``metadata``, or none that
    backs the owner's ``choice`` (``[]``: it does): its outcome (`assessment_handoff_failures` or, given ``choice``,
    `retry_choice_failures`), on a `rounds.governed` Card no unsafe reference in the repair it proposes
    (`unsafe_term_failures`) and, on a repeated-defect Card, its diagnosis. One check for the handoff, every read,
    the owner's decision and each later use of that decision."""
    ids, header = ledger_open_code_ids(body), card_header_block(body)
    out = retry_choice_failures(metadata, ids, choice) if choice is not None else assessment_handoff_failures(metadata,
                                                                                                             ids)
    if isinstance(metadata, Mapping) and (rounds.governed(header) or requires_diagnosis(body)):
        out += unsafe_term_failures(metadata)
    return out + (recurrence_handoff_failures(metadata) if requires_diagnosis(body) else [])


# --- Define amendments -------------------------------------------------------------------------------------------


def parse_amendment_reason(body: Any) -> Optional[str]:
    """The reason of a Card's one ``- Amendment:`` header stamp, else ``None``."""
    return one_stamp(_AMENDMENT_REASON_RE, body)


def parse_promise_digest(body: Any) -> Optional[str]:
    """The sha256 of a Card's one ``- Promise digest:`` header stamp, else ``None``."""
    return one_stamp(_PROMISE_DIGEST_RE, body)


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
                               reason: str, decision_id: Optional[str], repo: Optional[str] = None) -> list[str]:
    """Why ``card`` is not the Define amendment Card of ``reason`` (and ``decision_id``) for ``unit`` in
    ``workstream``: its trusted header must be stamped for exactly them (``[]``: it binds), and a Repository it names
    must be ``repo`` (``None``: not checked). A line naming one of them is a claim however it is written, never absent."""
    if card is None:
        return [f"no Card of Workstream {workstream}"]
    body = card.get("body")
    out = [] if classify_phase_from_card(card) == "define" else [f"{card.get('id')} is no Define Card"]
    stamps = amendment_stamps(body)[1]
    got = (one_stamp(WORKSTREAM_RE, body), parse_unit_slug(body), stamps.reason if stamps else None,
           stamps.decision_id if stamps else None)
    if got != (workstream, unit, reason, decision_id):
        out.append(f"{card.get('id')} is stamped for Workstream {got[0]!r}, Unit {got[1]!r}, amendment {got[2]!r} "
                   f"and decision {got[3]!r}, not {workstream!r}, {unit!r}, {reason!r}, {decision_id!r}")
    named = rounds.named_identities(card_header_block(body))
    if len(named) != len(set(named)) or unit is None and "unit" in named:
        out.append(f"{card.get('id')} names a Repository, Workstream, Unit, amendment or decision it is not for")
    if repo is not None and "repository" in named and one_stamp(REPO_LINE_RE, body) != repo:
        out.append(f"{card.get('id')} is not stamped for Repository {repo!r}")
    return out


def amendment_refusal(reason: Any, decision: Optional[Mapping[str, Any]], open_non_code_ids: Sequence[str]
                      ) -> Optional[str]:
    """Why a Define amendment of ``reason`` cannot be spawned (``None``: it can). ``decision`` is the Unit's governing
    decision (`recurrence.governing_terms`), ``open_non_code_ids`` the open ``scenario`` / ``verification`` ids of its ledger."""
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
    return sealed_digest([goals, _promise_section(lines, headings, NON_GOALS_TITLE)])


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
    if one_stamp(REPO_LINE_RE, card.get("body")) != repo_full:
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


def _promise_rule(reason: str) -> str:
    if reason == "spec_conflict":
        return ("The owner approved a change to the promised behaviour (`spec_conflict`): change the Goals and "
                "Non-goals only as far as the owner's why requires.")
    return ("Promised behaviour stays unchanged: `kanban_complete` is refused with `promise_changed` unless the "
            "`## Goals and acceptance criteria` and `## Non-goals` of spec.md keep the promise digest above. When the "
            "promise must change, call `kanban_block` with kind `needs_input`: the owner approves it for this Card "
            f"only with {PROMISE_APPROVAL_SURFACE}.")


def _continuation(reason: str) -> str:
    if reason == "scenario_fix":
        return "A `scenario_fix` amendment unlocks no Build; no new Workstream."
    return "Build continues on the Current Change; no new Workstream."


def _decision_section(decision: Optional[Mapping[str, Any]], assessment: Mapping[str, Any],
                      hidden: Optional[Collection[str]]) -> str:
    if decision is None:
        return "## Owner Decision\nnone: a `scenario_fix` amendment answers the open non-code findings below.\n\n"
    why = (shown_line if decision.get("why_source") == "assessment" else owner_line)(decision.get("why") or "", hidden)
    return ("## Owner Decision\n"
            f"- Choice: `{decision['choice']}` (decision `{decision['id']}`)\n"
            f"- Owner's why: {why}\n- Decided: {_opened(decision)}\n\n"
            "## Retry-limit Assessment\n"
            f"- Assessment Card: `{decision['assessment_card_id']}`\n"
            f"- Outcome: `{_folded(assessment.get('outcome'))}`\n"
            f"- Why: {shown_line(assessment.get('why') or '', hidden)}\n"
            f"- Recommendation: {shown_line(assessment.get('recommendation') or '', hidden)}\n\n")


def render_amendment_card(*, header: Mapping[str, Any], decision: Optional[Mapping[str, Any]],
                          assessment: Mapping[str, Any], brief: str, ledger: str,
                          hidden: Optional[Collection[str]] = ()) -> str:
    """The amendment Define Card body: trusted header (outputs, stamps, current Change), the deliverable, the owner's
    decision with its assessment, the brief, then the full ledger.
    ``header`` carries ``full_repo``, ``repo_path``, ``workstream``, ``mode``, ``unit_line``, ``spec_path``,
    ``acceptance_path``, ``scenario_dir``, ``reason``, ``stamps`` (`amendment_stamp_lines`) and ``change``.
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
        f"other Unit's content. {_promise_rule(h['reason'])} {_continuation(h['reason'])} "
        "Complete as §4, with `planned_units` counting the whole Task DAG.\n\n"
        f"{_decision_section(decision, assessment, hidden)}"
        f"## Brief\n{brief.strip()}\n"
        f"{ledger}"
    )
