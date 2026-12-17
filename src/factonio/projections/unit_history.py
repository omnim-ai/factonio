"""`/v2` Unit retry and rerun history (pure, zero I/O): each Card's ``superseded`` and ``earlier_runs``, each round's
``mechanical`` receipt history and the Unit's ``retry_summary`` (`UnitSummaryV2` / `RoundV2` / `CardV2`).

Nothing is re-decided here: the Build Retry budget is `verification.panel.summarize_unit_retries`, rounds are
`unit_rounds`, receipt scope, status and live precedence are `holds.unit_checks` (whose receipt governs the current
round only when attributable to it, `current_checks`), the current round's stages are `stage_flow` and specialist
results are the served `specialist_review`. This module only folds those decisions into display history.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import duration_or_none
from ..metrics.workstream_summary import chrono_key, norm_phase, ts_seconds, verdict_tone
from ..metrics.workstream_summary.core import num_or_zero
from ..metrics.workstream_summary.holds import receipt_status, unit_checks, unit_receipts
from ..verification.panel import summarize_unit_retries
from .workstream_units import CARD_STAGE, CHECK_STAGE, QUEUED, Card, fold_verify, mv_receipt, round_verdicts

Run = Mapping[str, Any]  # one kanban run of a Card: ``started_at``, ``ended_at``, ``outcome`` (+ budget evidence)
Runs = Mapping[str, Sequence[Run]]  # card id -> its runs, oldest first

BUILTIN_CHECKS: tuple[str, ...] = ("verify-code", "verify-behavior")
# Served ``(label, tone)`` of an earlier run by its recorded kanban outcome (never its error text).
RUN_WORDS: dict[str, tuple[str, str]] = {
    "completed": ("Done", "ok"), "blocked": ("Blocked", "bad"), "crashed": ("Crashed", "bad"),
    "timed_out": ("Timed out", "bad"), "spawn_failed": ("Failed to start", "bad"), "gave_up": ("Gave up", "bad"),
    "reclaimed": ("Interrupted", "warn"), "rate_limited": ("Rate limited", "warn"),
    "review_requested": ("Review", "info"), "changes_requested": ("Changes requested", "warn"),
    "dependency_wait": ("Waiting", "muted"),
}
RUN_ENDED: tuple[str, str] = ("Ended", "muted")  # an unknown or unrecorded outcome
_FORMAL = frozenset({"pass", "fail", "skipped"})
# Round mark of one required reviewer state (any other state fails closed); unavailable evidence never reads as pass.
_REVIEWER_MARKS = {"pass": None, "pending": "running", "reject": "fail", "crashed": "fail", "malformed": "fail",
                   "inconclusive": "warn", "stale": "warn", "missing": "warn", "not_started": "warn"}
_CLEARED_REVIEWS = frozenset({"pass", "countersigned", "not_applicable"})


def _epoch(value: Any) -> Optional[float]:
    return float(value) if type(value) in (int, float) and 0 < value < 1e11 else None


def run_seconds(run: Run) -> Optional[int]:
    """The floored execution span of one ended run; ``None`` for an open, reversed or malformed span."""
    started, ended = _epoch(run.get("started_at")), _epoch(run.get("ended_at"))
    return int(ended - started) if started is not None and ended is not None and ended >= started else None


def earlier_runs(runs: Sequence[Run], status: Any) -> list[dict[str, Any]]:
    """Every execution before a Card's current one, oldest first: all runs of a queued Card (`QUEUED`, its next run
    has not started), else all but its newest."""
    prior = list(runs) if status in QUEUED else list(runs)[:-1]
    out = []
    for run in prior:
        label, tone = RUN_WORDS.get(str(run.get("outcome")), RUN_ENDED)
        out.append({"label": label, "tone": tone, "active_seconds": run_seconds(run)})
    return out


def superseded_ids(rnd: Sequence[Card]) -> frozenset[str]:
    """Ids of the round's non-Panel built-in check Cards replaced by a later non-Panel Card of the same check in the
    same round (``rnd`` oldest first, as `unit_rounds` orders it); Panel lanes never replace or are replaced."""
    later: set[str] = set()
    out: set[str] = set()
    for card in reversed(rnd):
        phase = norm_phase(card)
        if phase in BUILTIN_CHECKS and not card.get("panel_id"):
            if phase in later:
                out.add(str(card.get("id")))
            later.add(str(phase))
    return frozenset(out)


# --- Mechanical Verification receipts per round -----------------------------------------------------------------


def mechanical_run(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """One `MechanicalRunV2`: the receipt's state (`holds.receipt_status`), its required Harness hooks (never Formal
    or CI), its Formal outcome (``None``: not run) and recorded wall time (``None`` while live or unknown)."""
    hooks = receipt.get("hooks")
    harness = [h for h in (hooks if isinstance(hooks, (list, tuple)) else ())
               if isinstance(h, Mapping) and h.get("optional") is not True and h.get("kind") != "formal_spec"]
    formal = receipt.get("formal_spec")
    return {"state": CHECK_STAGE.get(receipt_status(receipt), "pending"),
            "harness_passed": sum(1 for h in harness if h.get("status") == "pass"), "harness_total": len(harness),
            "formal": formal if formal in _FORMAL else None,
            "duration_seconds": None if receipt.get("live") is True else duration_or_none(receipt.get("duration_s"))}


def card_heads(cards: Sequence[Card]) -> frozenset[str]:
    """Every full head SHA the cards' ``pr`` / ``local_target`` record (lowercase)."""
    heads = set()
    for card in cards:
        for target in (card.get("pr"), card.get("local_target")):
            sha = target.get("head_sha") if isinstance(target, Mapping) else None
            if isinstance(sha, str) and FULL_SHA_RE.fullmatch(sha.lower()):
                heads.add(sha.lower())
    return frozenset(heads)


def _round_starts(rounds: Sequence[Sequence[Card]]) -> list[float]:
    """Each round's Build creation time (its window opens there and closes at the next Build); a Unit without a
    Build is one round open from the start."""
    return [num_or_zero(rnd[0].get("created_at")) if rnd and norm_phase(rnd[0]) == "build" else -math.inf
            for rnd in rounds]


def _round_of(receipt: Mapping[str, Any], starts: Sequence[float]) -> Optional[int]:
    """The round whose Build window holds the receipt's time; ``None`` without a time or before every Build."""
    at = ts_seconds(receipt.get("ts"))
    return max((i for i, start in enumerate(starts) if at is not None and start <= at), default=None)


def _fits(receipt: Mapping[str, Any], heads: frozenset[str]) -> bool:
    """At one of the round's recorded heads; any head only while the round records none."""
    return not heads or str(receipt.get("head_sha") or "").lower() in heads


def _attributed(unit: Mapping[str, Any], rounds: Sequence[Sequence[Card]], receipts: Sequence[Mapping[str, Any]]
                ) -> list[list[Mapping[str, Any]]]:
    """The Unit's recorded receipts (oldest first) per round: scoped to its repository and target, inside the
    round's Build window and, when the round's Cards record heads, at one of them. Anything else is unattributed."""
    starts, heads = _round_starts(rounds), [card_heads(rnd) for rnd in rounds]
    out: list[list[Mapping[str, Any]]] = [[] for _ in rounds]
    for receipt in unit_receipts(unit.get("check_scope") or {}, receipts):
        index = _round_of(receipt, starts)
        if receipt.get("live") is not True and index is not None and _fits(receipt, heads[index]):
            out[index].append(receipt)
    return out


def current_checks(unit: Mapping[str, Any], rounds: Sequence[Sequence[Card]],
                   receipts: Sequence[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The Unit's `unit_checks` when its receipt (live run included) is attributable to the current round under the
    `_attributed` scope, Build window and head rules, else decided from that round's newest attributed recorded
    receipt; ``None`` without one (unmatched or ambiguous evidence is absent, never borrowed from another revision)."""
    if not rounds:
        return None
    scope, receipt, last = unit.get("check_scope") or {}, mv_receipt(unit), len(rounds) - 1
    if unit["checks"] and unit_receipts(scope, [receipt]) and _round_of(receipt, _round_starts(rounds)) == last \
            and _fits(receipt, card_heads(rounds[last])):
        return dict(unit["checks"])
    attributed = _attributed(unit, rounds, receipts)[last]
    return unit_checks({**scope, "cards": unit["cards"]}, attributed[-1:]) if attributed else None


def round_mechanical(unit: Mapping[str, Any], rounds: Sequence[Sequence[Card]],
                     receipts: Sequence[Mapping[str, Any]]) -> list[Optional[dict[str, Any]]]:
    """Each round's `MechanicalRoundV2`: its governing receipt (the current round's is exactly the `current_checks`
    receipt, live run included; an earlier round's its newest attributed one) with the attributed receipts it
    replaced, oldest first; ``None`` without attributable evidence."""
    found, current = _attributed(unit, rounds, receipts), current_checks(unit, rounds, receipts)
    out: list[Optional[dict[str, Any]]] = []
    for index, attributed in enumerate(found):
        last = index == len(found) - 1
        governing = (current["receipt"] if current else None) if last else (attributed[-1] if attributed else None)
        if governing is None:
            out.append(None)
            continue
        earlier = [r for r in attributed if r is not governing
                   and (governing.get("decision_id") is None or r.get("decision_id") != governing.get("decision_id"))]
        out.append({**mechanical_run(governing), "earlier_runs": [mechanical_run(r) for r in earlier]})
    return out


# --- per-round marks and the retry summary ----------------------------------------------------------------------


def fold_marks(states: Sequence[Optional[str]]) -> str:
    """One governing mark of a round's stage states: ``running`` while any runs, then ``fail`` > ``warn``; ``pass``
    only when every present state passed or was skipped and one passed; otherwise ``pending`` (missing evidence
    never reads as success)."""
    present = [s for s in states if s is not None]
    for state in ("running", "fail", "warn"):
        if state in present:
            return state
    return "pass" if "pass" in present and set(present) <= {"pass", "skipped"} else "pending"


def verify_state(rnd: Sequence[Card], superseded: frozenset[str]) -> str:
    """AI Verification of one settled earlier round from its governing (unsuperseded) check Cards, fail closed per
    phase (`round_verdicts`)."""
    verify = [c for c in rnd if norm_phase(c) != "build" and str(c.get("id")) not in superseded]
    if not verify:
        return "pending"
    tones = {verdict_tone(v) for v in round_verdicts(verify, rnd).values()}
    status = fold_verify(verify, tones)
    return "pending" if status == "pass" and tones != {"pass"} else status  # a settled pass needs a passing verdict


def _review_mark(reviewers: Any, state: Any = None) -> Optional[str]:
    """The required reviewers' fold (``running`` > ``fail`` > ``warn``; ``None`` once all passed or none is
    required); a served current decision (``state``) that is not cleared never reads as passed."""
    marks = [_REVIEWER_MARKS.get(str(r.get("state")), "fail") for r in reviewers or ()
             if isinstance(r, Mapping) and r.get("role") == "required"]
    mark = next((s for s in ("running", "fail", "warn") if s in marks), None)
    return mark or (None if state is None or state in _CLEARED_REVIEWS else "warn")


def specialist_marks(review: Optional[Mapping[str, Any]], rounds: Sequence[Sequence[Card]]) -> list[Optional[str]]:
    """Per Build round, the required specialist result of the newest specialist round reviewing one of its heads
    (``running`` / ``fail`` / ``warn``: every non-passing required state counts; a countersigned current review never
    reads ``fail``); ``None`` otherwise. The served current decision correlates by the head it is pinned to (else its
    round's) and, pinned to no head while not cleared, governs the current round. Advisory reviewers never count."""
    out: list[Optional[str]] = [None] * len(rounds)
    if not review or not rounds:
        return out
    heads = [card_heads(rnd) for rnd in rounds]
    pin = review.get("head_sha") or (review.get("round") or {}).get("head_sha")
    reviewed = [(pin, _review_mark(review.get("reviewers"), review.get("state")), review.get("state") == "countersigned")]
    reviewed += [(h.get("head_sha"), _review_mark(h.get("reviewers")), False)
                 for h in review.get("history") or () if isinstance(h, Mapping)]
    done: set[int] = set()
    for position, (sha, mark, countersigned) in enumerate(reviewed):
        head = str(sha or "").lower()
        index = next((i for i in range(len(rounds) - 1, -1, -1) if head and head in heads[i]), None)
        if index is None and position == 0 and not head and mark is not None:
            index = len(rounds) - 1  # an unpinned, uncleared current decision still holds the current round
        if index is None or index in done:
            continue
        done.add(index)
        out[index] = "warn" if countersigned and mark == "fail" else mark
    return out


def round_marks(rounds: Sequence[Sequence[Card]], flow: Sequence[Mapping[str, Any]],
                mechanical: Sequence[Optional[Mapping[str, Any]]], review: Optional[Mapping[str, Any]],
                superseded: Sequence[frozenset[str]]) -> list[str]:
    """One governing mark per Build round, oldest first: the current round folds its served Build, Mechanical and AI
    Verification stages (`stage_flow`), an earlier round its own Build Card, governing receipt and check Cards;
    each with its required specialist result (`specialist_marks`)."""
    specialist = specialist_marks(review, rounds)
    out = []
    for index, rnd in enumerate(rounds):
        if index == len(rounds) - 1:
            states: list[Optional[str]] = [str(s["status"]) for s in flow[:3]]
        else:
            build = rnd[0] if rnd and norm_phase(rnd[0]) == "build" else None
            mech = mechanical[index]
            states = [CARD_STAGE.get(str(build.get("status")), "pending") if build is not None else None,
                      str(mech["state"]) if mech else "pending", verify_state(rnd, superseded[index])]
        out.append(fold_marks([*states, specialist[index]]))
    return out


def retry_used(rounds: Sequence[Sequence[Card]], runs: Runs, stamped: Mapping[Any, Mapping[str, Any]]) -> int:
    """Build retries the Unit consumed (`summarize_unit_retries`), bound by its newest Build Card's membership: the
    workstream's stamped Unit holding it (``stamped``: its ``by_unit``), else the implicit Unit of this Unit's own
    unstamped Builds; ``0`` without a Build."""
    builds = [rnd[0] for rnd in rounds if rnd and norm_phase(rnd[0]) == "build"]
    if not builds:
        return 0
    newest = str(builds[-1].get("id"))
    entry = next((e for e in stamped.values() if newest in e["card_ids"]), None)
    if entry is None:
        claimed = {i for e in stamped.values() for i in e["card_ids"]}
        own = [b for b in builds if str(b.get("id")) not in claimed]
        entry = next((e for e in summarize_unit_retries(own, runs, implicit_unit=True)["by_unit"].values()
                      if newest in e["card_ids"]), None)
    return int(entry["retries"]) if entry is not None else 0


Target = tuple[str, Any]  # (target_mode, pr_number | branch) of a receipt or a Unit's check scope


def _target(mode: Any, pr_number: Any, branch: Any) -> Optional[Target]:
    return ("pr", pr_number) if mode == "pr" else ("local", branch) if mode == "local" else None


class Shared(NamedTuple):
    """What every Unit of one projection reads, indexed once: the workstream's stamped Build Units
    (`summarize_unit_retries` ``by_unit``) and its receipts by target (a Unit reads only its own target's)."""

    stamped: Mapping[Any, Mapping[str, Any]]
    receipts: Mapping[Target, Sequence[Mapping[str, Any]]]


def shared(cards: Sequence[Card], runs: Runs, receipts: Sequence[Mapping[str, Any]]) -> Shared:
    by_target: dict[Target, list[Mapping[str, Any]]] = {}
    for receipt in receipts:
        key = _target(receipt.get("target_mode"), receipt.get("pr_number"), receipt.get("branch"))
        if key is not None:
            by_target.setdefault(key, []).append(receipt)
    return Shared(summarize_unit_retries(sorted(cards, key=chrono_key), runs)["by_unit"], by_target)


def unit_receipt_history(unit: Mapping[str, Any], index: Shared) -> Sequence[Mapping[str, Any]]:
    """The recorded receipts of the Unit's check target (`holds.unit_receipts` then also scopes the repository)."""
    scope = unit.get("check_scope") or {}
    key = _target(scope.get("kind"), scope.get("number"), scope.get("branch"))
    return index.receipts.get(key, ()) if key is not None else ()


class UnitHistory(NamedTuple):
    cards: list[list[dict[str, Any]]]  # per round, per card (round order): ``{superseded, earlier_runs}``
    mechanical: list[Optional[dict[str, Any]]]  # per round: `round_mechanical`
    retry_summary: Optional[dict[str, Any]]


def unit_history(unit: Mapping[str, Any], rounds: Sequence[Sequence[Card]], flow: Sequence[Mapping[str, Any]], *,
                 runs: Runs, index: Shared, max_retries: Any, review: Optional[Mapping[str, Any]]) -> UnitHistory:
    """The Unit's display history. ``retry_summary`` is ``None`` when it used no Build retry and replaced nothing;
    ``reruns`` counts exactly the earlier runs of its Build Cards, the replaced receipts and the superseded built-in
    check Cards over every round (never Panel lanes, specialists or new rounds); ``limit`` is the effective
    ``max_retries`` (``None`` when unknown), never a round count."""
    superseded = [superseded_ids(rnd) for rnd in rounds]
    prior = [[earlier_runs(runs.get(str(c.get("id")), ()), c.get("status")) for c in rnd] for rnd in rounds]
    cards = [[{"superseded": str(c.get("id")) in gone, "earlier_runs": before} for c, before in zip(rnd, row, strict=True)]
             for rnd, row, gone in zip(rounds, prior, superseded, strict=True)]
    mechanical = round_mechanical(unit, rounds, unit_receipt_history(unit, index))
    reruns = (sum(len(before) for rnd, row in zip(rounds, prior, strict=True)
                  for c, before in zip(rnd, row, strict=True) if norm_phase(c) == "build")
              + sum(len(m["earlier_runs"]) for m in mechanical if m) + sum(len(gone) for gone in superseded))
    used = retry_used(rounds, runs, index.stamped)
    summary = None if used == 0 and reruns == 0 else {
        "used": used, "limit": max_retries if type(max_retries) is int and max_retries >= 0 else None,
        "rounds": round_marks(rounds, flow, mechanical, review, superseded), "reruns": reruns}
    return UnitHistory(cards, mechanical, summary)
