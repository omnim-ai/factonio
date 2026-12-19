"""Pure Core: Workstream pause state, the owner's resume plan, the forge operations a pause reports and whether a
worker's command writes to a forge (zero I/O).

The Decision Trail is the authority: a Workstream is paused while its newest ``pause_workstream`` /
``resume_workstream`` row is a pause, or a resume whose pause still has an open hold Card (`pause_state`).
`resume_plan` decides, from facts the shell gathered just now,
what a resume releases, invalidates, unblocks and starts, and refuses (``state_unknown``) whenever a fact it needs is
missing; nothing here reads a stored plan. The shell is `orchestrator.pause` / `orchestrator.pause_actions`.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Collection, Iterable, Mapping, Optional, Sequence
from urllib.parse import urlencode

from ..foundation.validators import is_full_sha
from .findings_ledger import card_target_head
from .panel import local_target_from_body, parse_unit_slug
from .panel_parts.stamps import (
    BEHAVIOR_TASK_KEYS,
    CODE_TASK_KEYS,
    card_header_block,
    classify_phase,
    has_pr_metadata,
    parse_json_list,
    parse_panel_tag,
    parse_specialist_stamp,
)
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    scrub_public,
    PAUSE_HOLD_KEY_PREFIX,
    PAUSE_WORKSTREAM_DECISION,
    RESUME_WORKSTREAM_DECISION,
    SPECIALIST_PHASE,
    VERIFY_PHASES,
    WORKSTREAM_PAUSE_DECISIONS,
)

# A worker that must stop at a published Change blocks with this reason prefix; resume unblocks exactly those.
PAUSE_BLOCK_PREFIX = "workstream_paused:"
# Verify Cards: Code Check, Behavior Check, Panel lanes, specialist reviewers and Formal Check. Resume archives every
# unfinished one created before it and starts fresh rounds instead; it never releases, unblocks or reuses one.
VERIFY_CARD_PHASES: frozenset[str] = frozenset({*VERIFY_PHASES, SPECIALIST_PHASE, "verify-formal"})
# Trail decisions that sent something to a forge, with the results that mean it was sent.
FORGE_DECISIONS: Mapping[str, frozenset[str]] = {
    "publish_change": frozenset({"published"}),
    "land_change": frozenset({"merged", "queued"}),
    "restack_change": frozenset({"continuous", "reverify_required"}),
}
TERMINAL_STATUSES = frozenset({"done", "archived"})
# The result the owner's resume completes a pause's hold Card with: only such a hold marks that resume finished.
HOLD_RELEASED_RESULT = "resumed"
# The result of the one ``resume_workstream`` row, written first as intent (owner decision d_0c058598037f): only the
# row plus a hold Card completed with `HOLD_RELEASED_RESULT` is a finished resume.
RESUMING_RESULT = "resuming"
FORMAL_SKILL, FORMAL_TITLE = "factonio:verify-formal", "[verify:formal]"


def card_phase(task: Mapping[str, Any]) -> str:
    """`classify_phase`, plus the Formal Check (skill ``factonio:verify-formal`` or a ``[verify:formal]`` title), which
    the panel classifier leaves ``other``: resume archives a Formal Check like every other Verify Card."""
    phase = classify_phase(dict(task))
    if phase != "other":
        return phase
    formal = FORMAL_SKILL in {s.lower() for s in parse_json_list(task.get("skills"))}
    return "verify-formal" if formal or str(task.get("title") or "").lower().startswith(FORMAL_TITLE) else phase


def invalidated_reason(pause_id: Any) -> str:
    """Why resume archived an unfinished Verify Card (recorded on the Card and listed under ``invalidated``)."""
    return (f"Resume of pause {pause_id} archives every unfinished Verification Card created before it and starts "
            "a fresh full round for each Unit that is due.")


def resumed_pause_id(row: Mapping[str, Any]) -> Optional[str]:
    """The pause decision id a ``resume_workstream`` row resumed (``None`` for any other row)."""
    raw = row.get("evidence")
    pause = raw.get("pause_decision_id") if isinstance(raw, Mapping) else None
    return pause if row.get("decision") == RESUME_WORKSTREAM_DECISION and isinstance(pause, str) and pause else None


def pause_state(rows: Sequence[Mapping[str, Any]], open_hold_pauses: Collection[str] = (),
                released_pauses: Collection[str] = ()) -> dict[str, Any]:
    """``{paused, decision}`` from one Workstream's Trail rows, newest first: the first pause / resume row decides;
    other decisions are ignored. ``decision`` is that row (``None`` when the Workstream was never paused).

    Resume commits its row before it creates or releases anything and completes the pause's hold Card last (with
    `HOLD_RELEASED_RESULT`), so a resume row whose pause has no hold Card completed that way (``released_pauses``),
    or still has an open one (``open_hold_pauses``), is a resume that has not finished: the Workstream stays paused,
    with ``resuming`` naming that pause id, until the owner's next resume finishes it. A hold someone archived or
    completed by hand, or a missing one, never reads as a finished resume."""
    for row in rows:
        name = row.get("decision")
        if name in WORKSTREAM_PAUSE_DECISIONS:
            resumed = resumed_pause_id(row)
            if resumed is not None and (resumed in open_hold_pauses or resumed not in released_pauses):
                return {"paused": True, "decision": row, "resuming": resumed}
            return {"paused": name == PAUSE_WORKSTREAM_DECISION, "decision": row}
    return {"paused": False, "decision": None}


def is_hold(task: Mapping[str, Any]) -> bool:
    """Whether ``task`` is a pause's hold Card (unassigned, keyed `PAUSE_HOLD_KEY_PREFIX`)."""
    return str(task.get("idempotency_key") or "").startswith(PAUSE_HOLD_KEY_PREFIX) and not task.get("assignee")


def hold_pause(task: Mapping[str, Any]) -> str:
    """The pause decision id a hold Card's key (the prefix, the id, maybe ``:<n>``) names."""
    return str(task["idempotency_key"])[len(PAUSE_HOLD_KEY_PREFIX):].split(":", 1)[0]


def open_holds(tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(t["id"]) for t in tasks if is_hold(t) and t["status"] not in TERMINAL_STATUSES]


def open_hold_pauses(tasks: Iterable[Mapping[str, Any]]) -> set[str]:
    """The pause decision id of every open hold Card."""
    return {hold_pause(t) for t in tasks if is_hold(t) and t["status"] not in TERMINAL_STATUSES}


def released_pauses(holds: Iterable[Mapping[str, Any]]) -> set[str]:
    """The pause decision id of every hold Card the owner's resume completed (``done`` with `HOLD_RELEASED_RESULT`,
    archived later or not). A hold archived or completed any other way, or a missing one, releases no resume."""
    return {hold_pause(h) for h in holds if is_hold(h) and h["result"] == HOLD_RELEASED_RESULT and h["completed_at"]}


def settled_state(workstream: str, row: Optional[Mapping[str, Any]], holds: tuple[Collection[str], Collection[str]],
                  pause_of: Callable[[str], Optional[Mapping[str, Any]]], open_hold_ids: Sequence[str]
                  ) -> dict[str, Any]:
    """The shell's state read (`orchestrator.pause.read_state`) over the facts it read: the newest pause / resume
    ``row``, its pause's ``holds`` (``(open, released)`` pause ids), the Trail row of a pause by id (``pause_of``)
    and the Workstream's open hold Cards. ``{paused, decision}`` (plus ``resuming``: that resume row, while a resume
    that recorded its row has not finished), or ``{unknown: why}`` when the state cannot be established."""
    state = pause_state([row] if row is not None else [], *holds)
    if state.get("resuming") and row is not None:
        resumed = str(state["resuming"])
        pause = pause_of(resumed)
        if pause is None or pause["decision"] != PAUSE_WORKSTREAM_DECISION:
            return {"unknown": f"the resume {row['id']} of workstream {workstream!r} names pause {resumed}, which "
                               "the Decision Trail does not hold"}
        return {"paused": True, "decision": pause, "resuming": row}
    if not state["paused"] and open_hold_ids:
        return {"unknown": f"workstream {workstream!r} has an open pause hold Card but the Decision Trail records no "
                           "pause for it"}
    return state


def listed_state(workstream: str, row: Optional[Mapping[str, Any]], known: bool, own: Sequence[Mapping[str, Any]],
                 held_on: Optional[Sequence[Mapping[str, Any]]], pause_of: Callable[[str], Optional[Mapping[str, Any]]]
                 ) -> Optional[bool]:
    """`orchestrator.pause.governed_pause_snapshot`'s answer from a `/v2` list page's batched rows: ``row`` the newest
    pause / resume row, ``known`` whether the Trail has any row of the Workstream, ``own`` its hold Cards on the board
    read, ``held_on`` those on the board its pause recorded (``None`` when unreadable: a resume's holds and a pause's
    summary are read there) and ``pause_of`` a Trail row by id. ``True`` paused (a resume whose hold is still open
    included), ``False`` not, ``None`` unknown (Cards but no Trail row, or `settled_state` cannot establish it)."""
    resumed = row is not None and bool(resumed_pause_id(row))
    if not known or (resumed and held_on is None):
        return None
    holds = (open_hold_pauses(held_on or ()), released_pauses(held_on or ())) if resumed else (set(), set())
    state = settled_state(workstream, row, holds, pause_of, open_holds(own))
    if "unknown" in state or (state["paused"] and held_on is None):
        return None
    return bool(state["paused"])


def pause_refusal(workstream: str, decision_id: Any, action: str) -> str:
    """The refusal every gated action returns while ``workstream`` is paused (names the pause decision)."""
    return (f"Workstream {workstream!r} is paused (decision {decision_id}): {action} is refused until the owner "
            f"runs `hermes factonio resume {workstream}`.")


def _required_reviewer_ids(evidence: Mapping[str, Any]) -> list[Any]:
    """The Card id of every ``required`` reviewer on the round's recorded specialist roster (``None`` for one never
    created); a roster that is present but unreadable yields ``[None]``."""
    roster = evidence.get("specialists")
    if roster is None:
        return []
    reviewers = roster.get("reviewers") if isinstance(roster, Mapping) else None
    if not isinstance(reviewers, list) or not all(isinstance(r, Mapping) for r in reviewers):
        return [None]
    return [r.get("card_id") for r in reviewers if r.get("role") == "required"]


def _first_id(mapping: Mapping[str, Any], keys: Sequence[str]) -> Any:
    """The first present id among ``keys`` (canonical first, then legacy)."""
    return next((mapping[k] for k in keys if mapping.get(k) is not None), None)


def _lane_ids(evidence: Mapping[str, Any]) -> Optional[list[Any]]:
    """The built-in lane Card ids of a ``spawn_verify`` row (canonical or legacy keys), ``None`` when its roster is
    malformed: a high-rigor round needs at least two Panel lanes, each a mapping."""
    lanes = evidence.get("panel_lanes")
    if lanes is not None or evidence.get("rigor") == "high":
        if not isinstance(lanes, list) or len(lanes) < 2 or not all(isinstance(lane, Mapping) for lane in lanes):
            return None
        return [i for lane in lanes for i in (_first_id(lane, CODE_TASK_KEYS), _first_id(lane, BEHAVIOR_TASK_KEYS))]
    ids = [_first_id(evidence, CODE_TASK_KEYS)]
    if evidence.get("blackbox_mode") not in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY:
        ids.append(_first_id(evidence, BEHAVIOR_TASK_KEYS))
    return ids


def round_card_ids(evidence: Mapping[str, Any]) -> Optional[list[str]]:
    """Every Card a recorded Verification round (``spawn_verify`` evidence) requires: the Code Check, the Behavior
    Check unless a Mechanical Checks receipt replaced it, both Cards of every Panel lane, and every required reviewer
    on its specialist roster, read from the canonical or the legacy keys; ``None`` when one is missing, the roster is
    malformed or two lanes name the same Card (a partial round never counts as started)."""
    lanes = _lane_ids(evidence)
    ids = None if lanes is None else [*lanes, *_required_reviewer_ids(evidence)]
    if ids is None or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        return None
    return [str(i) for i in ids]


def round_lane_ids(evidence: Mapping[str, Any]) -> list[str]:
    """Every Card id a ``spawn_verify`` row names, whole or partial (lanes and reviewers): what a superseded round
    leaves on the board."""
    lanes = evidence.get("panel_lanes")
    found = [_first_id(lane, keys) for lane in lanes if isinstance(lane, Mapping)
             for keys in (CODE_TASK_KEYS, BEHAVIOR_TASK_KEYS)] if isinstance(lanes, list) else []
    found += [_first_id(evidence, CODE_TASK_KEYS), _first_id(evidence, BEHAVIOR_TASK_KEYS)]
    roster = evidence.get("specialists")
    reviewers = roster.get("reviewers") if isinstance(roster, Mapping) else None
    found += [r.get("card_id") for r in reviewers if isinstance(r, Mapping)] if isinstance(reviewers, list) else []
    return list(dict.fromkeys(str(i) for i in found if isinstance(i, str) and i))


def _head(value: Any) -> Optional[str]:
    return value.lower() if is_full_sha(value) else None


def _target(fact: Mapping[str, Any]) -> Optional[tuple[str, Any]]:
    number = fact.get("pr_number")
    if isinstance(number, int) and not isinstance(number, bool):
        return ("pr", number)
    branch = fact.get("branch")
    return ("branch", branch) if isinstance(branch, str) and branch else None


def _repo(fact: Mapping[str, Any]) -> Optional[str]:
    repo = fact.get("repo")
    return repo.lower() if isinstance(repo, str) else None


def verification_key(fact: Mapping[str, Any], head: Any) -> Optional[tuple[Any, ...]]:
    """The identity a Verification round is matched on: ``(repo, target kind, target, unit, head)``, ``None``
    without a full head or a target. Workstream is implicit: callers only compare facts of one Workstream."""
    sha, target = _head(head), _target(fact)
    if sha is None or target is None:
        return None
    return (_repo(fact), *target, fact.get("unit"), sha)


# --- reusing an active Verify round (#583) -------------------------------------------------------------------------
# Version of the `round_identity` digest a ``spawn_verify`` row records: a new identity fact means a new version, and
# a row of another version is compared like an unkeyed one (never as a wildcard). v2 adds the pinned base revision,
# the specialist policy revision and each reviewer's model selection.
ROUND_IDENTITY_VERSION = 2
ROUND_IDENTITY_FIELD = "round_identity"
JOURNEY_BASE_KEY = "journey_base_sha"
_UNPINNABLE = "unpinnable"


def pinned_base_sha(receipt: Any) -> Optional[str]:
    """The base revision the governing Mechanical Verification ``receipt`` pins (its journey evidence's
    ``journey_base_sha``, lower-cased), ``None`` when it pins none; a malformed pin is returned as a non-SHA marker,
    so `round_identity` has no identity for it."""
    if not isinstance(receipt, Mapping) or JOURNEY_BASE_KEY not in receipt:
        return None
    return _head(receipt[JOURNEY_BASE_KEY]) or _UNPINNABLE


def round_identity(facts: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The identity a ``spawn_verify`` row records, ``{version, key, base_branch, base_sha}``: ``key`` is a versioned
    SHA-256 of the resolved request ``facts`` (Repository, Workstream, Unit, target, base branch and any pinned base
    revision ``base_sha``, head and the effective review plan), so equivalent spellings and defaults match and any
    real difference does not. ``None`` without a full head, a target or a base, or with a malformed ``base_sha``:
    missing data never matches anything."""
    head, base = _head(facts.get("head_sha")), _text(facts.get("base_branch"))
    target, raw_pin = _target(facts), facts.get("base_sha")
    pin = None if raw_pin is None else _head(raw_pin)
    if head is None or base is None or target is None or (raw_pin is not None and pin is None):
        return None
    canonical = {**facts, "repo": _repo(facts), "head_sha": head, "base_branch": base, "base_sha": pin,
                 "target": list(target)}
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"version": ROUND_IDENTITY_VERSION, "key": f"v{ROUND_IDENTITY_VERSION}:{digest}", "base_branch": base,
            "base_sha": pin}


def _row_key(evidence: Mapping[str, Any]) -> Optional[str]:
    """The row's identity key of this `ROUND_IDENTITY_VERSION`, else ``None`` (unkeyed or another version)."""
    identity = evidence.get(ROUND_IDENTITY_FIELD)
    if not isinstance(identity, Mapping) or identity.get("version") != ROUND_IDENTITY_VERSION:
        return None
    key = identity.get("key")
    return key if isinstance(key, str) and key.startswith(f"v{ROUND_IDENTITY_VERSION}:") else None


def _round_state(evidence: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]], workstream: str) -> str:
    """``uncommitted`` (none of its Cards exists: its board write never committed), ``contradictory`` (only some
    exist, or one belongs to another Workstream), ``retired`` (all done or archived) or ``live``."""
    ids = round_lane_ids(evidence)
    present = [cards[i] for i in ids if i in cards]
    if not present:
        return "uncommitted"
    if len(present) != len(ids) or any(c.get("workstream") != workstream for c in present):
        return "contradictory"
    return "retired" if all(c.get("status") in TERMINAL_STATUSES for c in present) else "live"


def _roster_problem(evidence: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why a live round's recorded roster cannot be returned as one proven round (``None`` when it can): every
    built-in lane, a panel id at high rigor, every reviewer a Card or an explicit ``not_started`` with its error,
    distinct ids, and no required Card archived."""
    lanes = _lane_ids(evidence)
    if lanes is None or not all(isinstance(i, str) and i for i in lanes):
        return "its built-in lanes are incomplete"
    if evidence.get("rigor") == "high" and not _text(evidence.get("panel_id")):
        return "its panel id is missing"
    roster = evidence.get("specialists")
    reviewers = roster.get("reviewers") if isinstance(roster, Mapping) else [] if roster is None else None
    if not isinstance(reviewers, list) or not all(isinstance(r, Mapping) for r in reviewers):
        return "its specialist roster is malformed"
    if any(r.get("card_id") is None and not _text(r.get("start_error")) for r in reviewers):
        return "a specialist reviewer has neither a Card nor a start error"
    named = [r.get("card_id") for r in reviewers if r.get("card_id") is not None]
    if not all(isinstance(i, str) and i for i in named) or len(set(lanes + named)) != len(lanes + named):
        return "its Card ids are malformed or repeated"
    required = lanes + [r["card_id"] for r in reviewers if r.get("role") == "required" and r.get("card_id")]
    if any(cards[i].get("status") == "archived" for i in required):
        return "a required Card was archived while the round is unfinished"
    return None


def _expected_cards(evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Card id -> the ``phase``, ``panel_id`` and ``specialist`` stamp each Card of a well-formed recorded round
    (`_roster_problem` found none) must carry: its lane's check, the round's panel id on a Panel lane (none
    elsewhere) and a reviewer's id, role, policy revision and brief digest."""
    lanes = evidence.get("panel_lanes")
    panel_id = _text(evidence.get("panel_id")) if isinstance(lanes, list) else None
    expected: dict[str, dict[str, Any]] = {}
    for lane in lanes if isinstance(lanes, list) else [evidence]:
        for keys, phase in ((CODE_TASK_KEYS, "verify-code"), (BEHAVIOR_TASK_KEYS, "verify-behavior")):
            card = _first_id(lane, keys)
            if card is not None:
                expected[str(card)] = {"phase": phase, "panel_id": panel_id, "specialist": None}
    raw = evidence.get("specialists")
    roster: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    for r in roster.get("reviewers") or ():
        if r.get("card_id"):
            expected[str(r["card_id"])] = {"phase": SPECIALIST_PHASE, "panel_id": None, "specialist": {
                "reviewer_id": r.get("id"), "role": r.get("role"), "policy_revision": roster.get("policy_revision"),
                "brief_sha256": r.get("brief_sha256")}}
    return expected


_PR_LINE_RE = re.compile(r"^- Pull Request: `([^`\n]+)`[ \t]*$", re.MULTILINE)


def card_facts(task: Mapping[str, Any], parents: Iterable[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """The facts `round_decision` checks of one board Card (``id``, ``status``, ``workstream``, ``title``,
    ``skills``, ``body``) and its ``parents`` (each ``id``, ``idempotency_key``, ``assignee``), read only from what
    the orchestrator wrote: status and Workstream, its phase (`card_phase`), the trusted header's Unit,
    ``- Pull Request:`` reference, local target, pinned head (`card_target_head`), panel id, specialist stamp and its
    parents other than a pause hold Card (the owner's resume holds its round there)."""
    body = task.get("body")
    refs = _PR_LINE_RE.findall(card_header_block(body))
    local, panel = local_target_from_body(body), parse_panel_tag(body)
    return {"status": task.get("status"), "workstream": task.get("workstream"), "phase": card_phase(task),
            "unit": parse_unit_slug(body), "head_sha": card_target_head(body),
            "pr_ref": refs[0] if len(refs) == 1 else None,
            "local": None if local is None else {"branch": local["branch"], "base_branch": local["base_branch"]},
            "panel_id": None if panel is None else panel["panel_id"], "specialist": parse_specialist_stamp(body),
            "parents": sorted({str(p["id"]) for p in parents if not is_hold(p)})}


def _card_target(card: Mapping[str, Any]) -> Optional[tuple[Any, ...]]:
    local = card.get("local")
    if isinstance(local, Mapping):
        return ("branch", local.get("branch"), local.get("base_branch"))
    ref = card.get("pr_ref")
    return ("pr", ref.lower()) if isinstance(ref, str) and ref else None


def _request_target(request: Mapping[str, Any]) -> Optional[tuple[Any, ...]]:
    number, repo = request.get("pr_number"), _repo(request)
    if isinstance(number, int) and not isinstance(number, bool):
        return ("pr", f"{repo}#{number}") if repo else None
    return ("branch", request.get("branch"), _text(request.get("base_branch")))


def _card_problem(card_id: str, card: Mapping[str, Any], want: Mapping[str, Any], request: Mapping[str, Any],
                  owner: Optional[str]) -> Optional[str]:
    """Why a named Card's own trusted facts (`card_facts`) contradict the round it is recorded in, or ``None``:
    its check, Unit, target, pinned head, panel binding, reviewer binding and Build."""
    checks = (
        (card.get("phase") == want["phase"], f"is not a {want['phase']} Card"),
        (card.get("unit") == request.get("unit"), "is stamped for another Unit"),
        (card.get("head_sha") is not None and card.get("head_sha") == _head(request.get("head_sha")),
         "is not pinned to this head"),
        (_card_target(card) is not None and _card_target(card) == _request_target(request),
         "names another target"),
        (card.get("panel_id") == want["panel_id"], "carries another panel binding"),
        (card.get("specialist") == want["specialist"], "carries another reviewer binding"),
        (list(card.get("parents") or ()) == ([owner] if owner else []), "has other parents than the round's Build"),
    )
    problem = next((why for ok, why in checks if not ok), None)
    return None if problem is None else f"Card {card_id} {problem}"


def _cards_problem(row: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]],
                   request: Mapping[str, Any]) -> Optional[str]:
    """The first contradiction between a well-formed live round and the actual facts of a Card it names."""
    owner = _text(row.get("card_id"))
    for card_id, want in _expected_cards(row["evidence"]).items():
        problem = _card_problem(card_id, cards[card_id], want, request, owner)
        if problem is not None:
            return problem
    return None


def _orphans(request: Mapping[str, Any], rows: Sequence[Mapping[str, Any]],
             live_cards: Sequence[Mapping[str, Any]]) -> list[str]:
    """Live built-in or specialist Verify Cards (``live_cards``: ``id``, ``phase``, ``unit``, ``body``) stamped with
    the requested Unit and head that no ``spawn_verify`` row names: a round whose record is missing."""
    named = {i for row in rows if isinstance(row.get("evidence"), Mapping) for i in round_lane_ids(row["evidence"])}
    head = _head(request.get("head_sha"))
    return [str(c["id"]) for c in live_cards
            if c.get("phase") in (*VERIFY_PHASES, SPECIALIST_PHASE) and str(c["id"]) not in named
            and c.get("unit") == request.get("unit") and head is not None and head in str(c.get("body") or "").lower()]


def _row_verdict(row: Mapping[str, Any], key: str, legacy: Optional[tuple[Any, ...]],
                 cards: Mapping[str, Mapping[str, Any]], request: Mapping[str, Any]) -> tuple[bool, Optional[str]]:
    """``(active match, refusal reason)`` of one ``spawn_verify`` row: an unsuperseded row with the request's key, or
    one unkeyed (or of another identity version) at its target, Unit and head, whose roster is unfinished."""
    evidence = row.get("evidence")
    if row.get("is_superseded") or not isinstance(evidence, Mapping):
        return False, None
    row_key = _row_key(evidence)
    if row_key != key and (row_key is not None or verification_key(evidence, evidence.get("head_sha")) != legacy):
        return False, None
    state = _round_state(evidence, cards, str(request.get("workstream")))
    if state in ("retired", "uncommitted"):
        return False, None
    if state == "contradictory":
        return True, "its Cards are missing or belong elsewhere"
    if row_key is None:
        return True, "it records no round identity of this version to compare"
    return True, _roster_problem(evidence, cards) or _cards_problem(row, cards, request)


def round_decision(request: Mapping[str, Any], rows: Sequence[Mapping[str, Any]],
                   cards: Mapping[str, Mapping[str, Any]], live_cards: Sequence[Mapping[str, Any]] = ()
                   ) -> dict[str, Any]:
    """Whether a Verify ``request`` creates a fresh round, reuses an active one or refuses, from facts read under the
    board's creation lock: ``request`` (``repo``, ``workstream``, ``unit``, ``pr_number`` / ``branch``,
    ``base_branch``, ``head_sha``, ``build`` and its `round_identity` or ``None``), the Workstream's ``spawn_verify``
    ``rows`` in append order, the actual facts of every Card those rows name (``cards``: id -> `card_facts`;
    archived and completed included, absent when missing) and the Workstream's unarchived Verify Cards (`_orphans`).

    ``{"action": "reuse", "row": row}`` for the one unsuperseded row with the same identity key whose roster is
    still unfinished (any Card neither done nor archived) and proven whole, each Card bound to this round's check,
    Unit, target, head, panel, reviewer and Build; ``{"action": "create"}`` when no such round exists (retired,
    uncommitted, unrelated or unkeyed history never locks); ``{"action": "refuse", "why"}`` when it cannot be
    decided safely: two active matches, a contradictory or malformed matching roster, a Card whose own facts
    contradict it, a live unkeyed (or older-version) round at the same target, Unit and head, an orphaned matching
    Card, or a round of another Build."""
    identity = request.get("identity")
    key = identity.get("key") if isinstance(identity, Mapping) else None
    if key is None:
        return {"action": "create"}
    legacy = verification_key({k: request.get(k) for k in ("pr_number", "branch", "unit")}, request.get("head_sha"))
    verdicts = [(row, *_row_verdict(row, key, legacy, cards, request)) for row in rows]
    for row, _, problem in verdicts:
        if problem is not None:
            return {"action": "refuse", "why": f"the active Verify round {row.get('id')} at this head cannot be "
                                               f"reused safely: {problem}"}
    active = [row for row, hit, _ in verdicts if hit]
    if len(active) > 1:
        return {"action": "refuse", "why": "more than one active Verify round matches this request: "
                                           + ", ".join(str(r.get("id")) for r in active)}
    orphans = _orphans(request, rows, live_cards)
    if orphans:
        return {"action": "refuse", "why": f"unfinished Verify Cards at this Unit and head have no round record: "
                                           f"{', '.join(orphans)}"}
    if not active:
        return {"action": "create"}
    build, owner = request.get("build"), active[0].get("card_id") or None
    if build and build != owner:
        return {"action": "refuse", "why": f"the active Verify round {active[0].get('id')} at this head belongs to "
                                           f"Build {owner or '(none)'}, not {build}"}
    return {"action": "reuse", "row": active[0]}


# --- Verify runs (#580) ---------------------------------------------------------------------------------------------
# A Verify run is one attempt of `spawn_verification_pair` behind an opaque ``run_id``. Its state is decided from the
# recorded run, whether its executor still holds the run's ownership lock, and the evidence its outcome names, never
# from elapsed time: ``running`` only while the executor is alive and nothing is recorded, ``pass`` only for a recorded
# successful outcome whose Mechanical Verification receipt, round record and Cards all exist, else ``fail`` with safe
# ``public_errors``. The shell is `orchestrator.verify_run`.
RUN_STATES = ("running", "pass", "fail")
_RUN_ID = re.compile(r"vr_[0-9a-f]{20}")
# The public projection of a recorded outcome: what `factonio_spawn_verify` already returns, without private paths,
# receipt bodies or raw check data.
RUN_PUBLIC_FIELDS = (
    "workstream", "repo", "pr_number", "branch", "base_branch", "head_sha", "unit", "rigor", "mechanical_only",
    "mechanical_verify_status", "mechanical_verify_decision_id", "mechanical_verify_reasons", "mechanical_verify",
    "blocked_by", "error", "spawned_cards", "verify_code_task_id", "verify_behavior_task_id", "blackbox_card_id",
    "blackbox_mode", "panel", "specialists", "specialist_cards", "round_reused",
)
UNKNOWN_RUN = "no Verify run with this id is recorded on this board"
STOPPED_RUN = "the Verify run stopped before recording an outcome; it did not pass"


def parse_run_id(value: Any) -> Optional[str]:
    """``value`` when it is an issued run id (``vr_`` + 20 lowercase hex digits), else ``None``."""
    return value if isinstance(value, str) and _RUN_ID.fullmatch(value) else None


def run_identity(facts: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The identity equivalent requests share before Mechanical Verification: #583's `round_identity` of the raw
    request ``facts`` in its own ``verify_run`` scope (``None`` without a full head, a target or a base, so an
    unpinned request never joins another)."""
    return round_identity({**facts, "scope": "verify_run"})


def run_joinable(record: Any, key: Optional[str], *, owner_alive: bool) -> bool:
    """Whether a request with identity ``key`` joins the recorded run: same key, no outcome yet, executor alive."""
    return (key is not None and isinstance(record, Mapping) and record.get("identity_key") == key
            and record.get("outcome") is None and owner_alive)


def _run_strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str) and v] if isinstance(value, list) else []


def outcome_card_ids(result: Mapping[str, Any]) -> list[str]:
    """Every Card a recorded outcome names: built-in lanes first, then specialist reviewers."""
    return _run_strings(result.get("spawned_cards")) + _run_strings(result.get("specialist_cards"))


def run_mechanical_status(result: Mapping[str, Any]) -> Any:
    """The outcome's ``mechanical_verify_status``: a blocked or ``mechanical_only`` result carries its gate's own
    ``status`` beside the gate's receipt instead."""
    if "mechanical_verify_status" in result:
        return result["mechanical_verify_status"]
    return result.get("status") if "mechanical_verify_receipt" in result else None


def _run_evidence_problems(result: Mapping[str, Any], evidence: Mapping[str, Any]) -> list[str]:
    """Why a recorded successful outcome is not proven by the stores (empty when it is). ``evidence``: ``receipt``
    (the ``mechanical_verify`` row the outcome names, or ``None``), ``round_recorded`` (a ``spawn_verify`` row names
    its Code Check Card) and ``cards`` (the named Card ids present on the board)."""
    if evidence.get("unreadable"):
        return ["the recorded Verify outcome cannot be checked: its Decision Trail or board is unreadable"]
    problems = []
    status, decision = run_mechanical_status(result), result.get("mechanical_verify_decision_id")
    receipt = evidence.get("receipt")
    if decision:
        row: Mapping[str, Any] = receipt if isinstance(receipt, Mapping) else {}
        raw = row.get("evidence")
        row_evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        if row.get("decision") != "mechanical_verify" or row.get("result") != status:
            problems.append("its Mechanical Verification receipt is missing or disagrees")
        elif result.get("head_sha") and row_evidence.get("head_sha") != result.get("head_sha"):
            problems.append("its Mechanical Verification receipt is pinned to another head")
    elif status == "pass":
        problems.append("its Mechanical Verification pass names no receipt")
    present = set(_run_strings(evidence.get("cards")))
    missing = [i for i in outcome_card_ids(result) if i not in present]
    if missing:
        problems.append(f"its Cards are missing from the board: {', '.join(missing)}")
    if result.get("mechanical_only") is not True:
        if not _run_strings(result.get("spawned_cards")):
            problems.append("it records no review Cards")
        elif evidence.get("round_recorded") is not True:
            problems.append("its round has no spawn_verify record")
    return [f"the recorded Verify outcome is not proven: {p}" for p in problems]


def _run_failure(result: Mapping[str, Any], problems: list[str]) -> list[str]:
    for candidate in (result.get("public_errors"), problems, result.get("mechanical_verify_reasons"),
                      [result.get("error")]):
        errors = _run_strings(candidate)
        if errors:
            return [str(scrub_public(e)) for e in errors]
    return ["the Verify run did not pass"]


def run_state(run_id: str, record: Any, *, owner_alive: bool, evidence: Mapping[str, Any]) -> dict[str, Any]:
    """The public state of run ``run_id``: ``{ok, state, run_id}`` plus, once an outcome is recorded, its
    `RUN_PUBLIC_FIELDS`; ``fail`` always carries nonempty ``public_errors``. ``record`` is the stored run (``None`` when
    absent or unreadable), ``owner_alive`` whether its executor still holds the run's ownership lock, ``evidence``
    the facts `_run_evidence_problems` checks (read only for a successful outcome)."""
    if not isinstance(record, Mapping) or record.get("run_id") != run_id:
        return {"ok": False, "state": "fail", "run_id": run_id, "public_errors": [UNKNOWN_RUN]}
    outcome = record.get("outcome")
    if outcome is None:
        if owner_alive:
            return {"ok": False, "state": "running", "run_id": run_id}
        return {"ok": False, "state": "fail", "run_id": run_id, "public_errors": [STOPPED_RUN]}
    result = outcome.get("result") if isinstance(outcome, Mapping) else None
    if not isinstance(result, Mapping):
        return {"ok": False, "state": "fail", "run_id": run_id, "public_errors": [UNKNOWN_RUN]}
    fields = scrub_public({**{k: result[k] for k in RUN_PUBLIC_FIELDS if k in result},
                           "mechanical_verify_status": run_mechanical_status(result)})
    problems = _run_evidence_problems(result, evidence) if result.get("ok") is True else []
    if result.get("ok") is True and not problems:
        return {**fields, "ok": True, "state": "pass", "run_id": run_id}
    return {**fields, "ok": False, "state": "fail", "run_id": run_id, "public_errors": _run_failure(result, problems)}


def _text(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def build_target(pr: Optional[Mapping[str, Any]], local: Optional[Mapping[str, Any]], handoff: Mapping[str, Any]
                 ) -> dict[str, Any]:
    """The target a done Build is verified at, ``{branch, pr_number, base_branch, repo, head_sha}``, from structured
    facts first: ``local`` (its stamped or handoff local target, with its base) and ``pr`` (`card_targets`), except
    that a branch its newest handoff names without Change metadata outranks a Change reference `card_targets` only
    read from free text (an issue in the title is no Change). ``head_sha`` is ``None`` when none was recorded."""
    branch = _text(handoff.get("branch"))
    if local is None and branch is not None and not has_pr_metadata(handoff):
        pr, local = None, {"branch": branch, "base_branch": _text(handoff.get("base_branch")), "head_sha": None}
    repo = _text((local or pr or {}).get("repo")) or _text(handoff.get("repo"))
    if local is not None:
        return {"branch": local.get("branch"), "pr_number": None, "base_branch": local.get("base_branch"),
                "repo": repo, "head_sha": _head(local.get("head_sha"))}
    if pr is not None:
        return {"branch": None, "pr_number": pr.get("number"), "base_branch": None, "repo": repo,
                "head_sha": _head(handoff.get("head_sha"))}
    return {"branch": None, "pr_number": None, "base_branch": None, "repo": repo, "head_sha": None}


def newest_builds(builds: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The newest Build Card of each Unit (``builds`` in creation order), when it is ``done``: only those can owe
    Verification (a newer Build that is queued, running or held owes none yet)."""
    newest: dict[Any, Mapping[str, Any]] = {}
    for build in builds:
        newest[build.get("unit")] = build
    return [b for b in newest.values() if b.get("status") == "done"]


def _same_change(row: Mapping[str, Any], build: Mapping[str, Any]) -> bool:
    return _target(row) == _target(build) and _repo(row) == _repo(build)


def is_landed(build: Mapping[str, Any], landed: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a ``land_change`` row with result ``merged`` (``landed``: ``repo``, ``branch`` / ``pr_number``) names
    the Build's target."""
    return _target(build) is not None and any(_same_change(row, build) for row in landed)


def recorded_head(build: Mapping[str, Any], restacks: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The head the Build recorded: the ``new_head_sha`` of the newest restack of its Change recorded after it finished
    (``restacks``: ``repo``, ``pr_number``, ``head_sha``, ``ts``), else the full ``head_sha`` of its handoff."""
    finished = str(build.get("completed_at") or "")
    later = [r for r in restacks if _head(r.get("head_sha")) and str(r.get("ts") or "") >= finished]
    newest = max((r for r in later if _same_change(r, build)), key=lambda r: str(r.get("ts")), default=None)
    pr = build.get("pr_number") is not None
    return _head(newest["head_sha"]) if pr and newest is not None else _head(build.get("recorded_head"))


def needs_live_head(build: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """Whether resume may read the Build's live branch: only a Build that recorded no head and has no land record."""
    return (recorded_head(build, facts.get("restacks") or ()) is None
            and not is_landed(build, facts.get("landed") or ()))


def _due_verdict(build: Mapping[str, Any], facts: Mapping[str, Any], completed: frozenset[tuple[Any, ...]],
                 failed: frozenset[tuple[Any, ...]]) -> tuple[str, Optional[str]]:
    """``(start | skip | failed | unknown, head or reason)`` for the newest done Build of one Unit; a Build whose
    target (branch or Change) is unknown cannot be verified, so it refuses rather than being skipped."""
    if _target(build) is None:
        return "unknown", (f"build {build.get('card_id')} recorded no target (branch or Change) to verify; record "
                           "its target, then resume again")
    if is_landed(build, facts.get("landed") or ()):
        return "skip", None
    head = recorded_head(build, facts.get("restacks") or ()) or _head(build.get("live_head"))
    if head is None:
        return "unknown", (f"build {build.get('card_id')} recorded no head and its branch cannot be resolved; "
                           "restore the branch, then resume again")
    key = verification_key(build, head)
    if key in completed:
        return "skip", None
    return ("failed", head) if key in failed else ("start", head)


def _round_keys(facts: Mapping[str, Any]) -> frozenset[tuple[Any, ...]]:
    keys = (verification_key(v, v.get("head_sha")) for v in facts.get("completed") or ())
    return frozenset(k for k in keys if k is not None)


def mv_failed_keys(results: Sequence[Mapping[str, Any]]) -> frozenset[tuple[Any, ...]]:
    """The `verification_key` of every target, head and Unit whose newest Mechanical Verification result
    (``results`` oldest first: ``repo``, ``branch`` / ``pr_number``, ``unit``, ``head_sha``, ``result``) is ``fail``:
    a later pass or pending result at the same identity supersedes an earlier failure."""
    newest: dict[tuple[Any, ...], Any] = {}
    for result in results:
        key = verification_key(result, result.get("head_sha"))
        if key is not None:
            newest[key] = result.get("result")
    return frozenset(k for k, outcome in newest.items() if outcome == "fail")


def _plan_builds(facts: Mapping[str, Any], plan: dict[str, Any]) -> None:
    completed = _round_keys(facts)
    failed = mv_failed_keys(facts.get("mv_results") or ())
    for build in facts.get("builds") or ():
        verdict, value = _due_verdict(build, facts, completed, failed)
        if verdict == "unknown":
            plan["unknown"].append(value)
        elif verdict == "failed":
            plan["failed"].append(build["card_id"])
            plan["next_steps"].append(f"Mechanical Verification failed for build {build['card_id']} at its head; "
                                      "fix it before Verification can start.")
        elif verdict == "start":
            plan["start"].append({"card_id": build["card_id"], "repo": build.get("repo"), "branch": build.get("branch"),
                                  "pr_number": build.get("pr_number"), "head_sha": value,
                                  "base_branch": build.get("base_branch"), "unit": build.get("unit")})


def _superseded(facts: Mapping[str, Any], plan: Mapping[str, Any]) -> list[dict[str, str]]:
    """The ``done`` Cards of every recorded round, whole or partial, at the identity of a Unit that is due now: the
    fresh round replaces them, so they are archived (their history stays), and no lane keeps two unarchived Cards
    for one Unit and head."""
    due = {verification_key(s, s["head_sha"]) for s in plan["start"]}
    done = set(facts.get("done_verify") or ())
    out = []
    for row in facts.get("rounds") or ():
        if verification_key(row, row.get("head_sha")) in due:
            out += [{"card_id": c, "reason": SUPERSEDED_REASON} for c in row.get("card_ids") or () if c in done]
    return list({o["card_id"]: o for o in out}.values())


NO_LONGER_DUE = "Its Build is no longer due (a newer Build, a land record or a completed round settled it)."
SUPERSEDED_REASON = ("Resume starts a fresh full Verification round for this Card's Unit and head; this Card belongs "
                     "to an earlier round that never completed.")


def resume_plan(facts: Mapping[str, Any]) -> dict[str, Any]:
    """The resume decision over ``facts`` gathered now; ``state_unknown`` (with ``unknown`` reasons) refuses it.

    ``facts``: ``pause_id``; ``verify_cards`` (ids of every unfinished Verify Card) and ``own`` (those this resume
    run created, never archived); ``verify_blocked`` (``card_id``, ``block_reason`` of the blocked ones); ``held``
    (ids of held non-Verification Cards); ``blocked`` (``card_id``, ``block_reason`` of blocked non-Verification
    Cards); ``builds`` (`newest_builds` with ``card_id``, ``repo``, ``branch`` / ``pr_number``, ``base_branch``,
    ``unit``, ``recorded_head``, ``completed_at`` and, only when `needs_live_head`, ``live_head``); ``completed``
    (``repo``, target, ``unit``, ``head_sha`` of each round whose `round_card_ids` are all ``done``); ``rounds``
    (every recorded round's identity and ``card_ids``) with ``done_verify`` (ids of the ``done`` Verify Cards);
    ``landed``; ``restacks``; ``mv_results`` (every Mechanical Verification result, oldest first, `mv_failed_keys`);
    ``pending_decisions``. A Unit is due at its recorded head unless it landed or a completed round exists there.
    ``failed`` lists the Builds whose newest Mechanical Verification result at that identity is a failure. Resume approves nothing: pending decisions are only reported.
    """
    own, reason = set(facts.get("own") or ()), invalidated_reason(facts.get("pause_id"))
    stopped = [c["card_id"] for c in facts.get("blocked") or ()
               if str(c.get("block_reason") or "").startswith(PAUSE_BLOCK_PREFIX)]
    plan: dict[str, Any] = {
        "invalidated": [{"card_id": c, "reason": reason} for c in facts.get("verify_cards") or () if c not in own],
        "released": list(facts.get("held") or ()), "start": [], "failed": [], "unknown": [], "next_steps": [],
        "unblock": stopped}
    _plan_builds(facts, plan)
    plan["invalidated"] += _superseded(facts, plan)
    archived = {i["card_id"] for i in plan["invalidated"]}
    plan["next_steps"] += [f"Verify Card {c['card_id']} was blocked waiting for the owner ({c['block_reason']}); "
                           "resume archived it, and its Unit's fresh round replaces that request."
                           for c in facts.get("verify_blocked") or () if c["card_id"] in archived
                           and c.get("block_reason") and not str(c["block_reason"]).startswith(PAUSE_BLOCK_PREFIX)]
    plan["pending_decisions"] = _pending(facts.get("pending_decisions"), plan)
    plan["state_unknown"] = bool(plan["unknown"])
    return plan


def pending_step(pending: int) -> Optional[str]:
    """The ``next_steps`` line for ``pending`` waiting owner decisions (``None`` when there are none)."""
    return f"{pending} owner decision(s) are still waiting; resuming approved none of them." if pending else None


def counted(plans: Sequence[Mapping[str, Any]], pending: Optional[int]) -> dict[str, Any]:
    """``pending_decisions`` and ``next_steps`` from ``pending`` read now (``None``: unknown, no line), the other
    steps of ``plans`` kept; an earlier plan's count is never reported."""
    stale = {pending_step(p["pending_decisions"]) for p in plans}
    steps = list(dict.fromkeys(s for p in plans for s in p["next_steps"] if s not in stale))
    step = pending_step(pending) if pending else None
    return {"pending_decisions": pending, "next_steps": [*steps, *([step] if step else [])]}


def _pending(pending: Any, plan: dict[str, Any]) -> int:
    """The pending owner decisions to report (an unknown count refuses the resume); resume approves none."""
    if type(pending) is not int or pending < 0:
        plan["unknown"].append("the pending owner decisions cannot be counted")
        return 0
    step = pending_step(pending)
    if step:
        plan["next_steps"].append(step)
    return pending


def forge_window_start(resumes: Sequence[Mapping[str, Any]], active_pause: Optional[str]) -> str:
    """Where the sent-forge window of a pause starts (ISO-8601; ``""``: the Workstream's whole history): the newest
    finished resume. Only the row plus a completed hold is a finished resume, so while pause ``active_pause`` is in
    force (`pause_state`, which reads the holds) its own ``resume_workstream`` row is intent and ends nothing."""
    return max((str(r.get("ts") or "") for r in resumes
                if active_pause is None or resumed_pause_id(r) != str(active_pause)), default="")


def forge_operations(rows: Sequence[Mapping[str, Any]], since: str) -> list[dict[str, Any]]:
    """Forge writes the Trail recorded at or after ``since`` (ISO-8601; ``""``: all), newest first, as
    ``{card_id, kind, url, head_sha}``; refused or failed attempts and dry runs sent nothing and are skipped."""
    out = []
    for row in sorted(rows, key=lambda r: str(r.get("ts") or ""), reverse=True):
        sent = FORGE_DECISIONS.get(str(row.get("decision") or ""))
        if sent is None or row.get("result") not in sent or str(row.get("ts") or "") < since:
            continue
        raw = row.get("evidence")
        evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        if evidence.get("dry_run") not in (None, False):
            continue  # a dry run sent nothing
        head = evidence.get("head_sha") or evidence.get("new_head_sha")
        out.append({"card_id": row.get("card_id") or None, "kind": row["decision"],
                    "url": evidence.get("url") if isinstance(evidence.get("url"), str) else None,
                    "head_sha": _head(head)})
    return out


_GIT_PUSH_RE = re.compile(r"\bgit\b[\s\S]*?\b(?:push|send-pack)\b", re.IGNORECASE)
_FORGE_CLI_RE = re.compile(r"\b(gh|glab)\b", re.IGNORECASE)
_SUBCOMMANDS_RE = re.compile(r"""[\s"',\[]*([a-z][\w-]*)[\s"',]+([a-z][\w-]*)""", re.IGNORECASE)


def forge_write_intent(text: str, read_only: Mapping[str, Collection[tuple[str, str]]]) -> bool:
    """Whether a shell command or code string may write to a forge: ``git`` with a later ``push`` / ``send-pack``, or
    a ``gh`` / ``glab`` call whose next two words are not a pair ``read_only`` lists for that CLI (the adapter passes
    `evals.barrier_argv.FORGE_CLI_READ_ONLY`). Raw-text, word-boundary matching, so quoting, argv lists and shell
    operators hide nothing; it over-blocks by design."""
    if _GIT_PUSH_RE.search(text):
        return True
    for match in _FORGE_CLI_RE.finditer(text):
        sub = _SUBCOMMANDS_RE.match(text, match.end())
        pair = (sub.group(1).lower(), sub.group(2).lower()) if sub else None
        if pair not in read_only.get(match.group(1).lower(), ()):
            return True
    return False


def build_handoff(handoffs: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """The newest of a Build's run handoffs (oldest first) that names a branch, a Change or a head."""
    return next((m for m in reversed(handoffs) if m.get("branch") or m.get("head_sha") or m.get("pr_number")), {})


def round_ids_of(res: Mapping[str, Any]) -> Optional[list[str]]:
    """Every Card the round a successful `spawn_verification_pair` reports requires (`round_card_ids`)."""
    panel = res.get("panel")
    lanes = {"panel_lanes": panel.get("lanes"), "rigor": "high"} if isinstance(panel, Mapping) else {}
    return round_card_ids({**res, **lanes})


def missing_reviewers(res: Mapping[str, Any]) -> list[str]:
    raw = res.get("specialists")
    roster: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return [f"{r.get('id')} ({r.get('start_error') or 'not created'})" for r in roster.get("reviewers") or []
            if isinstance(r, Mapping) and r.get("role") == "required" and not r.get("card_id")]


def incomplete_result(result: Mapping[str, Any], incomplete: list[str], *, store: bool = False) -> dict[str, Any]:
    """``resume_incomplete``: still paused (the hold stays open), every Card this run created held; ``blocked_by:
    state_unknown`` when a store failed."""
    workstream = result["workstream"]
    return {"ok": False, "paused": True, "already_resumed": False, "resume_incomplete": True,
            "incomplete": incomplete, "released": [], "unblocked": [], **result,
            **({"blocked_by": "state_unknown"} if store else {}),
            "error": f"Resume incomplete; the workstream stays paused: {'; '.join(incomplete)}. Run "
                     f"`hermes factonio resume {workstream}` again."}


def unknown_result(result: Mapping[str, Any], why: str) -> dict[str, Any]:
    """The hold completion failed and its durable state cannot be read: neither paused nor resumed is promised."""
    workstream = result["workstream"]
    return {"ok": False, "paused": None, "already_resumed": False, "resume_incomplete": True, "incomplete": [why],
            "released": [], "unblocked": [], **result, "blocked_by": "state_unknown",
            "error": f"Resume outcome unknown: {why}. Run `hermes factonio status --workstream {workstream}`, then "
                     f"`hermes factonio resume {workstream}` again if it still reads paused."}


__all__ = [
    "FORGE_DECISIONS", "HOLD_RELEASED_RESULT", "NO_LONGER_DUE", "PAUSE_BLOCK_PREFIX", "PAUSE_WORKSTREAM_DECISION",
    "RESUME_WORKSTREAM_DECISION", "RESUMING_RESULT", "SUPERSEDED_REASON", "TERMINAL_STATUSES", "VERIFY_CARD_PHASES", "build_handoff", "build_target", "card_phase", "forge_window_start",
    "forge_operations", "forge_write_intent", "hold_pause", "incomplete_result", "is_hold", "open_hold_pauses", "open_holds",
    "released_pauses", "settled_state", "invalidated_reason", "missing_reviewers", "unknown_result",
    "round_ids_of", "is_landed", "mv_failed_keys", "needs_live_head", "newest_builds", "pause_refusal",
    "pause_state", "pending_step", "counted", "recorded_head", "resume_plan", "resumed_pause_id", "round_card_ids",
    "round_lane_ids", "verification_key", "ROUND_IDENTITY_FIELD", "round_decision", "round_identity",
    "card_facts", "pinned_base_sha",
    "RUN_PUBLIC_FIELDS", "RUN_STATES", "STOPPED_RUN", "UNKNOWN_RUN", "outcome_card_ids", "parse_run_id",
    "run_identity", "run_joinable", "run_mechanical_status", "run_state",
]


def review_href(workstream: str) -> str:
    """The Desktop route of a Workstream's full review: its Ledger, filtered to the Workstream."""
    return "/factonio?" + urlencode({"tab": "ledger", "workstream": workstream})
