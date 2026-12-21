"""Retry limit (Pure Core, zero I/O): the Retry allowance under the owner's recorded decision, the assessment Card's
outcome contract, its trusted header stamps and the Markdown of the assessment Card and the `## Fix Inventory`.

- **Allowance** (`retry_allowance`): with no governing decision the existing budget (`check_unit_retry_budget`)
  decides. The governing decision is the Unit's newest valid ``retry_limit_decision`` row (`governing_decision`):
  ``complete_fix`` allows exactly one Build stamped with it, ``verification_problem`` none, ``different_approach`` /
  ``spec_conflict`` none until a Card stamped ``- Amendment for decision:`` with it is ``done``, then the existing
  budget (`summarize_unit_retries` / `check_unit_retry_budget`) over only the Builds stamped with it: a fresh
  ``max_retries`` Retries after the first. A refusal that is not the owner's choice is the **limit**: the shell then
  assesses.
- **Assessment** (`assessment_handoff_failures`): exactly one outcome with a non-blank ``why`` and ``recommendation``;
  ``complete_fix`` also needs an inventory whose ``finding_ids`` cover every open-code id of the Card's own ledger
  (`ledger_open_code_ids`); any other outcome's inventory, when supplied, must be well formed. The owner's
  ``complete_fix`` needs that inventory whatever the outcome
  (`retry_choice_failures`).
- **Binding** (`decision_binding_failures`): a decision authorizes only the Repository, Workstream and Unit its
  assessment Card is stamped for, and only a choice that Card's outcome backs; checked before it is recorded and
  again whenever the Build guard reads it (`bound_decision`), so a mismatched Trail row authorizes nothing.
- **Amendments** (`amendment_refusal`): an ``approach`` / ``spec_conflict`` Define amendment needs the Unit's
  governing ``different_approach`` / ``spec_conflict`` decision, a ``scenario_fix`` an open non-code ledger finding.
  ``approach`` and ``scenario_fix`` Cards carry the `promise_digest` of the Specification's promise (Goals and
  Non-goals), which the Define handoff gate compares with the amended ``spec.md``.
- **Promise approval** (`promise_approved`): the owner's ``promise_approval`` row authorizes exactly one amendment
  Card (id, Workstream, Unit, stamped digest) to hand off a changed promise, and nothing else.
- **Stamps** are read only from `card_header_block`, so text below the header can never forge one; a header whose
  amendment stamps are duplicated or malformed fails closed (`amendment_stamps`).
- **Eligibility** (`retry_eligibility`): the one decision whether a requested Build has a reason, apart from the
  repairs it owes and from landing: open findings of either severity bound by recorded ids, through the Card's newest
  completed report run, to the newest round that verified the Unit's newest Build, every source stating one numbered
  Change at one full head on its own (`rounds.numbered_change`: never a local or mixed target), or an open Mechanical
  Verification finding; non-code, unbound or owed-only findings alone refuse.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import ASSESS_PHASE, contains_holdout_reference
from .findings_ledger import (
    GROUP_OPEN_ADVISORY, GROUP_OPEN_CODE, GROUP_OPEN_NON_CODE, LEDGER_HEADING, VERIFY_LANES, WITHHELD_BARRIER,
    ledger_groups, unit_builds,
)
from .panel import (
    check_unit_retry_budget, classify_phase_from_card, parse_json_dict, parse_unit_slug, summarize_unit_retries,
)
from .panel_parts.stamps import REPO_LINE_RE, card_header_block, parse_specialist_stamp
from .land_gate import specialist_result_valid
from .rounds import (
    INVALID, LOCAL_TARGET, NO_IDENTITY, NUMBERED, ROUND_DECISION, SCOPE, NumberedChange, Source, board_order,
    build_report, card_sources, evidence_of, numbered_change, report_meta, round_card_entries, round_claims,
)
from .use_cases import GOALS_TITLE, LINE_BREAK_RE, markdown_headings

ASSESS_SKILL = f"factonio:{ASSESS_PHASE}"
RETRY_LIMIT_DECISION = "retry_limit_decision"
OUTCOMES: tuple[str, ...] = ("complete_fix", "different_approach", "spec_conflict", "verification_problem")
AMENDMENT_CHOICES: tuple[str, ...] = ("different_approach", "spec_conflict")
AWAITING: tuple[str, ...] = ("verify", "assessment", "owner_decision", "amendment", "none")
INVENTORY_FIELDS: tuple[str, ...] = ("location", "violation", "fix")
FIX_INVENTORY_HEADING = "## Fix Inventory"
_DECISION_ID = r"d_[0-9a-f]{12}"
_RETRY_DECISION_RE = re.compile(rf"^- Retry decision: `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_AMENDMENT_RE = re.compile(rf"^- Amendment for decision: `({_DECISION_ID})`[ \t]*$", re.MULTILINE)
_ENTRY_ID_RE = re.compile(r"^- `([^`\n]+)` \(lane `", re.MULTILINE)
_WORKSTREAM_RE = re.compile(r"^- Workstream: `([^`\n]+)`[ \t]*$", re.MULTILINE)
AMENDMENT_REASONS: tuple[str, ...] = ("approach", "spec_conflict", "scenario_fix")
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


def _one(pattern: re.Pattern[str], body: Any) -> Optional[str]:
    found = pattern.findall(card_header_block(body))
    return found[0] if len(found) == 1 else None


def parse_retry_decision_stamp(body: Any) -> Optional[str]:
    """The decision id of a Build Card's one ``- Retry decision:`` header stamp, else ``None``."""
    return _one(_RETRY_DECISION_RE, body)


def parse_amendment_stamp(body: Any) -> Optional[str]:
    """The decision id of a Card's one ``- Amendment for decision:`` header stamp, else ``None``."""
    return _one(_AMENDMENT_RE, body)


def retry_decision_stamp_line(decision_id: str) -> str:
    """The ``- Retry decision:`` header line; ``ValueError`` unless it parses back to ``decision_id``."""
    line = f"- Retry decision: `{decision_id}`\n"
    if parse_retry_decision_stamp(line) != decision_id:
        raise ValueError(f"retry decision id {decision_id!r} is not a Decision Trail id")
    return line


def assessment_idempotency_key(workstream: str, unit: Optional[str], newest_build_id: str) -> str:
    """One assessment Card per budget state: the Workstream, the Unit (``-``: implicit) and its newest Build Card."""
    return f"retry-assessment:{workstream}:{unit or '-'}:{newest_build_id}"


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
    """A ``retry_limit_decision`` row of ``unit`` (``None``: the implicit Unit) with schema-1 evidence."""
    if not isinstance(row, Mapping) or row.get("decision") != RETRY_LIMIT_DECISION or _blank(row.get("id")):
        return False
    ev = row.get("evidence")
    return isinstance(ev, Mapping) and ev.get("schema") == 1 and ev.get("unit") == unit \
        and ev.get("choice") in OUTCOMES and not _blank(ev.get("assessment_card_id"))


def governing_decision(rows: Sequence[Any], unit: Optional[str]) -> Optional[dict[str, Any]]:
    """The newest valid decision of ``unit`` among ``rows`` (Decision Trail append order, oldest first)."""
    valid = [r for r in rows if valid_retry_decision(r, unit)]
    if not valid:
        return None
    row = valid[-1]
    return {"id": str(row["id"]), "choice": row["evidence"]["choice"],
            "assessment_card_id": str(row["evidence"]["assessment_card_id"]), "why": row.get("why") or ""}


def _assessment_card(tasks: Sequence[Any], card_id: str) -> Optional[Mapping[str, Any]]:
    card = next((t for t in tasks if isinstance(t, Mapping) and str(t.get("id")) == card_id), None)
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def assessment_stamps(body: Any) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """The ``(Repository, Workstream, Unit)`` an assessment Card's trusted header is stamped for."""
    return _one(REPO_LINE_RE, body), _one(_WORKSTREAM_RE, body), parse_unit_slug(body)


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
    (``slug`` and full ``repo`` name): its Repository, Workstream and Unit must be the ones its assessment Card (a Card
    of ``tasks``) is stamped for, and that Card's outcome must back its choice (`retry_choice_failures`). ``[]``: it
    binds."""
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
    return out + retry_choice_failures(assessment_metadata(runs.get(card["id"])), ledger_open_code_ids(body),
                                       ev["choice"])


def bound_decision(rows: Sequence[Any], *, repo: Mapping[str, Any], workstream: str, unit: Optional[str],
                   tasks: Sequence[Any], runs: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The `governing_decision` among only the rows bound to this Repository, Workstream and Unit
    (`decision_binding_failures`): a mismatched row authorizes nothing."""
    return governing_decision([r for r in rows if not decision_binding_failures(
        r, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs)], unit)


# --- Allowance ---------------------------------------------------------------------------------------------------


def _verdict(allowed: bool, reason: str, *, awaiting: Optional[str] = None, limit: bool = False,
             decision: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    return {"allowed": allowed, "reason": reason, "awaiting": awaiting, "limit": limit,
            "decision_id": decision["id"] if decision else None}


def _stamped(builds: Sequence[Mapping[str, Any]], decision_id: str) -> int:
    return sum(1 for b in builds if parse_retry_decision_stamp(b.get("body")) == decision_id)


def _fresh_budget(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                  decision_id: str) -> tuple[bool, str]:
    """The existing Retry accounting over only the Builds stamped with ``decision_id``: dispatcher re-runs spend it,
    proven interruptions do not."""
    if type(max_retries) is not int or max_retries <= 0:
        return False, f"max_retries {max_retries!r} is not a positive integer"
    stamped = [b for b in builds if parse_retry_decision_stamp(b.get("body")) == decision_id]
    entries = summarize_unit_retries(stamped, runs, max_retries=max_retries, implicit_unit=True)["by_unit"]
    return check_unit_retry_budget(next(iter(entries.values()), None), max_retries)


def _decision_allowance(builds: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], max_retries: Optional[int],
                        decision: Mapping[str, Any], amendment_done: bool) -> dict[str, Any]:
    choice = decision["choice"]
    if choice == "verification_problem":
        return _verdict(False, "the owner chose verification_problem: the fix is in verification, not a Build",
                        awaiting="none", decision=decision)
    if choice in AMENDMENT_CHOICES and not amendment_done:
        return _verdict(False, f"the owner chose {choice}: a Build waits for the done amendment Card stamped with "
                               f"decision {decision['id']}", awaiting="amendment", decision=decision)
    if choice == "complete_fix":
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
                    budget: tuple[bool, str], runs: Mapping[str, Any]) -> dict[str, Any]:
    """May another Build Card of the Unit be spawned? ``{allowed, reason, awaiting, limit, decision_id}``.

    ``builds`` are the Unit's Build Cards, ``runs`` the ``task_runs`` by Card id, ``decision`` its
    `governing_decision`, ``amendment_done`` whether a ``done`` Card carries that decision's amendment stamp and
    ``budget`` the `check_unit_retry_budget` result.
    ``limit`` marks a refusal the assessment flow answers; ``awaiting`` names the owner's choice that refuses.
    """
    if decision is None:
        allowed, reason = budget
        return _verdict(allowed, reason, limit=not allowed)
    return _decision_allowance(builds, runs, max_retries, decision, amendment_done)


def can_assess(newest_build: Optional[Mapping[str, Any]], *, has_evidence: bool, unfinished: Sequence[str]) -> bool:
    """Is there something to assess: the newest Build ``done`` with a completed Verdict or Mechanical Verification
    receipt of its round, and no unfinished Verify Card of the Unit?"""
    return newest_build is not None and str(newest_build.get("status") or "").strip().lower() == "done" \
        and has_evidence and not unfinished


def unbound_only_retry(unbound_ids: Sequence[str], builds: Sequence[Mapping[str, Any]], *, unfinished: Sequence[str],
                       decision: Optional[Mapping[str, Any]]) -> list[str]:
    """The open findings that would be a requested Retry's only reason, else ``[]``: a non-empty result refuses the
    Build before the Retry limit, so no Card, assessment or Retry is spent on them.

    ``unbound_ids`` are `retry_eligibility`'s ``advice_only`` and ``unbound`` (empty with any Retry reason or any
    non-code finding), ``builds`` the Unit's Build Cards oldest first. Independent reasons keep the request: an
    unfinished Verify Card (refused by its own guard), or the owner's governing ``decision`` with no Build stamped with
    it yet. A round without a governing pass is none: it never makes an unbound finding a reason.
    """
    if not unbound_ids or not builds or unfinished:
        return []
    if decision is not None and _stamped(builds, decision["id"]) == 0:
        return []
    return list(unbound_ids)


# --- Retry eligibility -------------------------------------------------------------------------------------------

UNBOUND = "unbound"
Binding = tuple[Optional[NumberedChange], Optional[str]]


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, (list, tuple)) else []


def round_cards(row: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """``(card id, lane)`` of every Card a ``spawn_verify`` row recorded (`rounds.round_card_entries`): ``code`` /
    ``behavior`` for each built-in Card, the roster entry for each specialist Card. A panel round records its first
    member's pair at the top level too: that alias of the same row counts once, and a top-level pair other than
    exactly the first member's leaves every built-in Card of the row unbindable (lane ``None``)."""
    ev, found = evidence_of(row), round_card_entries(evidence_of(row))

    def pair(member: Optional[int]) -> list[tuple[str, Any]]:
        return [(c, lane) for c, lane, m in found if m == member and isinstance(lane, str)]

    top = pair(None)
    if not isinstance(ev.get("panel_lanes"), list) or not top:
        return [(c, lane) for c, lane, _ in found]
    conflict = top != pair(0)
    return [(c, None if conflict and isinstance(lane, str) else lane) for c, lane, m in found
            if m is not None or not isinstance(lane, str)]


def _listed(meta: Mapping[str, Any], ordinal: int, specialist: bool) -> bool:
    """Finding ``ordinal`` of a report's own ``findings``: a built-in finding object, or a specialist ``reject``'s
    non-blank text beside a non-blank reason (the `land_gate` result shape)."""
    found = meta["findings"] if isinstance(meta.get("findings"), list) else []
    if not 0 < ordinal <= len(found):
        return False
    if not specialist:
        return isinstance(found[ordinal - 1], Mapping)
    return meta.get("verdict") == "reject" and not _blank(meta.get("reason")) \
        and all(isinstance(f, str) for f in found) and not _blank(found[ordinal - 1])


def _roster(row: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """A round's specialist roster when each reviewer id and Card id appears once in it, else ``None`` (ambiguous)."""
    roster = evidence_of(row).get("specialists")
    reviewers = _rows(roster.get("reviewers")) if isinstance(roster, Mapping) else []
    ids, cards = [r.get("id") for r in reviewers], [r.get("card_id") for r in reviewers if r.get("card_id")]
    return roster if isinstance(roster, Mapping) and len(set(map(str, ids))) == len(ids) \
        and len(set(map(str, cards))) == len(cards) else None


def _specialist_reject(card: Mapping[str, Any], entry: Any, roster: Optional[Mapping[str, Any]],
                       meta: Mapping[str, Any], head: str) -> bool:
    """Is ``meta`` rostered reviewer ``entry``'s own completed result at ``head`` from a Card stamped for it (stamp,
    role, policy revision, brief, reviewer, verdict, reason, findings: `land_gate.specialist_result_valid`), in an
    unambiguous roster (`_roster`)?"""
    return roster is not None and isinstance(entry, Mapping) and specialist_result_valid(
        entry, parse_specialist_stamp(card.get("body")), meta, role=entry.get("role"),
        policy_revision=roster.get("policy_revision"), head_sha=head)


def _scope(repo: Mapping[str, Any], workstream: Any, unit: Optional[str]) -> Source:
    """The request's own source: the registered Repository (and its forge, when the shell resolved it), the requested
    Workstream and Unit (an implicit Unit is no identity)."""
    forge = repo.get("forge")
    if forge is not None and (not isinstance(forge, str) or not forge.strip()):
        return INVALID, SCOPE  # an unresolvable forge names no Change
    return {"repo": str(repo["repo"]).lower(), "workstream": workstream, "unit": unit,
            **({} if forge is None else {"forge": forge})}, SCOPE


def _linked(card: Mapping[str, Any], build: str, cards: Mapping[str, Mapping[str, Any]], builds: set[str]) -> bool:
    """The board agrees: ``card``'s parents include ``build`` and are otherwise known Cards that are no Build."""
    parents = {str(p) for p in card.get("parents") or ()}
    return build in parents and all(p in cards and p not in builds for p in parents - {build})


def _binder(tasks: Sequence[Any], runs: Mapping[str, Any], rows: Sequence[Any], repo: Mapping[str, Any],
            workstream: Any, unit: Optional[str]) -> Any:
    """``bound(card_id, lane, run, ordinal, origin=False)``: ``(the numbered Change, None)`` when ``run`` of the Card
    is a report of the round that verified the Unit's newest Build (``origin``: any Build of the Unit) on one numbered
    Change, else ``(None, why)`` (`rounds.LOCAL_TARGET`, `rounds.NO_IDENTITY` or ``"unbound"``).

    The round is the one ``spawn_verify`` row of this Repository listing the Card once (`round_cards`), the newest
    recorded for its Build, in the lane (``lane`` ``None``: the specialist roster, `_specialist_reject`); the Card is
    ``done``, linked to that Build and no other (`_linked`), and ``run`` is its newest run, holding finding ``ordinal``
    (``0``: a later Card's report, its finding read from its ``prior_findings``). The request scope (`_scope`), the
    round, the Build's header and its report, and the Card's header and ``run`` each state the same Repository,
    Workstream, Unit, Change and full head on their own (`rounds.numbered_change`)."""
    unit_ids = [str(b["id"]) for b in unit_builds(tasks, unit)]
    cards = {str(t["id"]): t for t in tasks if isinstance(t, Mapping) and t.get("id") is not None}
    builds = {cid for cid, t in cards.items() if classify_phase_from_card(t) == "build"}
    rounds = [r for r in _rows(rows) if r.get("repo_slug") == repo["slug"] and r.get("decision") == ROUND_DECISION]
    scope, name = _scope(repo, workstream, unit), str(repo["repo"]).lower()

    def bound(card_id: str, lane: Optional[str], run: Optional[Mapping[str, Any]], ordinal: int = 0, *,
              origin: bool = False) -> Binding:
        found = [(n, row, how) for n, row in enumerate(rounds) for cid, how in round_cards(row) if cid == card_id]
        card, meta = cards.get(str(card_id)), report_meta(run)
        if not unit_ids or card is None or meta is None or len(found) != 1 or not _newest(runs, card_id, run):
            return None, UNBOUND
        n, row, how = found[0]
        build = str(row.get("card_id") or "")
        if (build not in unit_ids if origin else build != unit_ids[-1]) \
                or any(str(r.get("card_id") or "") == build for r in rounds[n + 1:]) \
                or str(card.get("status") or "").strip().lower() != "done" or not _linked(card, build, cards, builds) \
                or (ordinal and not _listed(meta, ordinal, lane is None)):
            return None, UNBOUND
        change, why = numbered_change([scope, (round_claims(row, name), NUMBERED),
                                       *card_sources(cards[build], build_report(runs.get(build)), build=True),
                                       *card_sources(card, meta)])
        if change is None:
            return None, why or NO_IDENTITY
        ok = how == lane if lane is not None else _specialist_reject(card, how, _roster(row), meta, change.head)
        return (change, None) if ok else (None, UNBOUND)
    return bound


def _run_of(runs: Mapping[str, Any], card_id: Any, run_id: Any) -> Optional[Mapping[str, Any]]:
    """Run ``run_id`` of Card ``card_id`` as recorded on the board (``None``: unknown)."""
    return next((r for r in _rows(runs.get(str(card_id))) if run_id is not None and str(r.get("id")) == str(run_id)),
                None)


def _newest(runs: Mapping[str, Any], card_id: Any, run: Optional[Mapping[str, Any]]) -> bool:
    """``run`` is the Card's newest recorded run: a later run, whatever its outcome, supersedes it."""
    found = _rows(runs.get(str(card_id)))
    return run is not None and bool(found) and found[-1].get("id") is not None and found[-1].get("id") == run.get("id")


def retry_eligibility(ledger: Mapping[str, Any], *, tasks: Sequence[Any], runs: Mapping[str, Any],
                      rounds: Sequence[Any], repo: Mapping[str, Any], workstream: Any, unit: Optional[str]
                      ) -> dict[str, list[str]]:
    """The one Retry-eligibility decision over a Unit's `findings_ledger.build_findings_ledger` (the Build guards and
    the Retry Card's ledger read it; landing never does). ``rounds`` are the Workstream's ``spawn_verify`` rows in
    Trail append order, ``repo`` its registry entry (``slug``, full ``repo``, resolved ``forge``), ``workstream`` and
    ``unit`` the request's.

    - ``owed``: the open code findings a Retry must repair if it proceeds (required specialists included): obligations,
      never a reason by themselves.
    - ``reasons``: the ids that justify the request: each open Verify or specialist finding of either severity bound
      by recorded ids to the round that verified the Unit's newest Build on one numbered Change at one full head
      (`_binder`, by the source run and finding ordinal the ledger selected), or a built-in one whose originating
      report is bound the same way to an earlier round of this Change and such a newest round's same-lane Verdict
      reported ``open`` in its own run; and each open Mechanical Verification finding (its own receipt, an independent
      reason). History, a pass, text, chronology, a shared head or a non-passing round alone binds nothing.
    - ``optional``: the bound open advisories (a built-in non-blocking code finding, an advisory specialist's
      ``reject`` finding), never a repair owed.
    - ``non_code_only``: without a reason, the open scenario / verification ids (refused before any assessment); with
      a reason they stay routed beside it.
    - ``advice_only`` / ``unbound``: without a reason or a non-code finding, the unbound open advisories / owed ids
      (`unbound_only_retry`).
    - ``local_target``: without a reason, the unbound ids whose evidence names a local or mixed target (a refusal
      explains that a finding drives a Retry only on a numbered Change)."""
    groups = ledger_groups(ledger)
    owed, non_code = [e["id"] for e in groups[GROUP_OPEN_CODE]], [e["id"] for e in groups[GROUP_OPEN_NON_CODE]]
    bound = _binder(tasks, runs, rounds, repo, workstream, unit)

    def refusal(entry: Mapping[str, Any]) -> Optional[str]:
        src, lane = entry["source"], entry["lane"]
        if lane == "mechanical":
            return None
        if "card_id" not in src or entry["id"] != f"{src['card_id']}#{src.get('ordinal')}":
            return UNBOUND
        builtin = lane in VERIFY_LANES
        _, why = bound(src["card_id"], lane if builtin else None, _run_of(runs, src["card_id"], src["run_id"]),
                       src["ordinal"])
        if why is None or not builtin:
            return why
        prior = [bound(str(r["card_id"]), lane, _run_of(runs, r["card_id"], r.get("run_id")))
                 for r in entry["status_reports"] if r.get("status") == "open" and r.get("relation") == "bound"]
        origin, origin_why = bound(src["card_id"], lane, _run_of(runs, src["card_id"], src["run_id"]), src["ordinal"],
                                   origin=True)
        if origin is not None and any(change is not None and change[:4] == origin[:4] for change, _ in prior):
            return None
        whys = (why, origin_why, *(w for _, w in prior))
        return LOCAL_TARGET if LOCAL_TARGET in whys else why

    refused = {e["id"]: refusal(e) for key in (GROUP_OPEN_CODE, GROUP_OPEN_ADVISORY) for e in groups[key]}
    reasons = [fid for fid, why in refused.items() if why is None]
    optional = [e["id"] for e in groups[GROUP_OPEN_ADVISORY] if refused[e["id"]] is None]
    quiet = bool(reasons) or bool(non_code)
    return {"owed": owed, "reasons": reasons, "optional": optional, "non_code_only": [] if reasons else non_code,
            "advice_only": [] if quiet else [e["id"] for e in groups[GROUP_OPEN_ADVISORY]],
            "unbound": [] if quiet else owed,
            "local_target": [] if reasons else [fid for fid, why in refused.items() if why == LOCAL_TARGET]}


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
    missing = [i for i in open_code_ids if i not in covered]
    return out + ([f"inventory finding_ids miss open-code ledger ids: {', '.join(missing)}"] if missing else [])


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


def _shown(value: Any) -> str:
    """One holdout-scrubbed line: newlines folded to spaces, holdout text withheld."""
    text = " ".join(str(value).split())
    return WITHHELD_BARRIER if contains_holdout_reference(text) else text


def render_fix_inventory(inventory: Sequence[Mapping[str, Any]], why: str) -> str:
    """The ``## Fix Inventory`` of the one Build Card a ``complete_fix`` decision allows."""
    items = [f"- `{', '.join(_shown(i) for i in item['finding_ids'])}` at {_shown(item['location'])}: "
             f"{_shown(item['violation'])}\n  - fix: {_shown(item['fix'])}" for item in inventory]
    return (f"\n{FIX_INVENTORY_HEADING}\n"
            "The owner chose `complete_fix` after the Retry-limit assessment. Fix every item below in this Change.\n"
            f"Owner's why: {_shown(why)}\n\n" + ("\n".join(items) or "none") + "\n")


def render_assessment_card(*, header: Mapping[str, Any], builds: Sequence[tuple[str, str]], ledger: str) -> str:
    """The assessment Card body: trusted header, read-only deliverable, Information Barrier, then the full ledger.

    ``header`` carries ``full_repo``, ``repo_path``, ``workstream``, ``unit_line``, ``retries_used``,
    ``max_retries``, ``spec_path`` and ``diff_command``; ``builds`` every previous Build Card ``(id, title)``.
    """
    h = header
    previous = "".join(f"- Previous Build Card: `{cid}` ({_shown(title)})\n" for cid, title in builds)
    return (
        "## Factonio Retry Assessment Card\n"
        f"- Repository: `{h['full_repo']}` (`{h['repo_path']}`)\n"
        f"- Workstream: `{h['workstream']}`\n"
        f"{h['unit_line']}"
        f"- Retry assessment: retries {h['retries_used']} of {h['max_retries']}\n"
        f"- Specification: `{h['spec_path']}`\n"
        f"- Cumulative diff of the newest Change: `{h['diff_command']}`\n"
        f"{previous}\n"
        "## Assessment\n"
        "The Unit reached its Retry limit. Decide, read-only, exactly one outcome for the owner: `complete_fix` (one "
        "more Build can fix every remaining violation), `different_approach`, `spec_conflict` or "
        "`verification_problem`. Each previous Build Card body (`hermes kanban show <id>`) is an earlier Retry brief.\n"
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
    got = (_one(_WORKSTREAM_RE, body), parse_unit_slug(body), stamps.reason if stamps else None,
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


def _decision_section(decision: Optional[Mapping[str, Any]], assessment: Mapping[str, Any]) -> str:
    if decision is None:
        return "## Owner Decision\nnone: a `scenario_fix` amendment answers the open non-code findings below.\n\n"
    return ("## Owner Decision\n"
            f"- Choice: `{decision['choice']}` (decision `{decision['id']}`)\n"
            f"- Owner's why: {_folded(decision.get('why'))}\n\n"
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
        f"{_decision_section(decision, assessment)}"
        f"## Brief\n{brief.strip()}\n"
        f"{ledger}"
    )
