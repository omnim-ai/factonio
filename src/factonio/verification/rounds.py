"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

`unit_charges` is the one Retry charge decision over a Unit's indexed rounds (`summarize_unit_retries` calls it once
per Unit): each repair round's successor Build is charged at most once, from the evidence settled at its creation.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS, REJECT_VERDICTS, SPECIALIST_PHASE, VERIFY_PHASES, normalize_card_phase,
    ts_seconds as ts_seconds,
)
from .panel_parts.refs import parse_json_dict, positive_int

Card = Mapping[str, Any]
BUILTIN_CHECKS: tuple[str, ...] = ("verify-code", "verify-behavior")
PRIOR_SOURCES_LABEL = "- Prior finding sources:"
_SOURCE_RE = re.compile(r"`([td]_[A-Za-z0-9_]+#[1-9][0-9]*)`=(?:`([0-9]+)`|none)@(?:`([0-9a-f]+)`|none)")


def _num_or_zero(value: Any) -> float:
    return float(value) if type(value) in (int, float) and value == value else 0.0


def card_age_key(card: Card) -> tuple[float, float]:
    """Kanban creation order: ``created_at``, then the board's insertion order (``seq``, the ``tasks`` rowid every
    Factonio board read selects) for a same-second tie; a card without ``seq`` sorts after those with one."""
    seq = card.get("seq")
    return (_num_or_zero(card.get("created_at")), float(seq) if type(seq) is int else math.inf)


def board_order(cards: Sequence[Card]) -> list[dict[str, Any]]:
    """``cards`` oldest first, each re-stamped ``seq`` with its position: by `card_age_key` when every card carries
    its rowid, else by ``created_at`` keeping the input (board read) order for ties. The one Card-age ordering."""
    exact = all(type(c.get("seq")) is int for c in cards)
    ordered = sorted(enumerate(cards), key=lambda p: (card_age_key(p[1]) if exact
                                                       else (_num_or_zero(p[1].get("created_at")), p[0])))
    return [{**card, "seq": position} for position, (_, card) in enumerate(ordered)]


def _chrono_key(card: Card) -> tuple[float, float, str]:
    return (*card_age_key(card), str(card.get("id")))


def _is_build(card: Card) -> bool:
    try:
        return normalize_card_phase(card.get("phase")) == "build"
    except ValueError:
        return False


def _phase(card: Card) -> Any:
    """``card["phase"]`` folded onto its canonical key (the raw value when it is no phase)."""
    try:
        return normalize_card_phase(card.get("phase"))
    except ValueError:
        return card.get("phase")


def superseded_ids(rnd: Sequence[Card]) -> frozenset[str]:
    """Ids of the round's non-Panel built-in check Cards replaced by a later non-Panel Card of the same check in the
    same round (``rnd`` in `unit_rounds` order); Panel lanes never replace or are replaced."""
    later: set[str] = set()
    out: set[str] = set()
    for card in reversed(rnd):
        phase = _phase(card)
        if phase in BUILTIN_CHECKS and not card.get("panel_id"):
            if phase in later:
                out.add(str(card.get("id")))
            later.add(str(phase))
    return frozenset(out)


def active_checks(rnd: Sequence[Card]) -> tuple[Card, ...]:
    """The round's governing check Cards: of each built-in check its newest Card, with every lane of its Panel when
    it is a Panel lane, and every other non-Build Card. A replaced Card or an earlier Panel's lane never governs."""
    newest = {_phase(c): c for c in rnd if _phase(c) in BUILTIN_CHECKS}
    out = []
    for card in rnd:
        top = newest.get(_phase(card))
        if _phase(card) != "build" and (top is None or card is top or (
                bool(top.get("panel_id")) and card.get("panel_id") == top.get("panel_id"))):
            out.append(card)
    return tuple(out)


def _round_index(card: Card, round_of: Mapping[str, int], ages: Sequence[tuple[float, float]]) -> int:
    """The round of a non-Build ``card``: its newest linked Build's, else the newest Build created no later than it
    (``ages``: the Builds' ascending `card_age_key`s; a Card older than every Build joins the first round)."""
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    return max(0, bisect_right(ages, card_age_key(card)) - 1)


def unit_rounds(cards: Sequence[Card]) -> list[list[Card]]:
    """A unit's rounds oldest first (desktop `computeUnitRounds`): each Build card then the verify cards linked to
    it (else created after it), in `card_age_key` order; a unit without a Build is one round of all its cards."""
    ordered = sorted(cards, key=_chrono_key)
    builds = [c for c in ordered if _is_build(c)]
    if not builds:
        return [ordered] if ordered else []
    round_of = {str(c.get("id")): i for i, c in enumerate(builds)}
    ages = [card_age_key(b) for b in builds]
    rounds: list[list[Card]] = [[b] for b in builds]
    for card in ordered:
        if not _is_build(card):
            rounds[_round_index(card, round_of, ages)].append(card)
    return rounds


def _instant(value: Any) -> Any:
    """A board run id or timestamp (an int or finite float); anything else is unknown (``None``)."""
    return value if type(value) is int or (type(value) is float and math.isfinite(value)) else None


def run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]], reader: Mapping[str, Any],
             govern: Callable[[Sequence[Mapping[str, Any]]], Optional[Mapping[str, Any]]]
             ) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card ``reader`` (its ``created_at`` and its own run's ``id``) read when it
    was created, from the board's run ids and timestamps alone: ``("bound", None)``, the ``selected`` run (in force
    now), when there is no ``other`` run or ``selected`` ended before ``reader`` was created; ``("earlier", run)``
    when ``reader``'s run started first or ``reader`` was created before ``selected`` ended, with the run ``govern``
    (the Card's live run selection) picks from the ``others`` that ended before ``reader`` was created (without their
    timestamps: the only one that started before ``reader``'s run; ``None``: unknown, also when any of ``others``
    has a missing or tied end, or without timestamps no usable id); else ``("unknown", None)`` (missing or tied
    timestamps). A Card stamped at its read never gets here (`stamped_run_seen`)."""
    if not others:
        return "bound", None
    made, own, sel = _instant(reader.get("created_at")), _instant(reader.get("id")), _instant(selected.get("id"))
    if own is None or sel is None or own >= sel:
        end = _instant(selected.get("ended_at"))
        if made is None or end is None or end == made:
            return "unknown", None
        if end < made:
            return "bound", None
    ends = [_instant(r.get("ended_at")) for r in others]
    if made is not None and any(at is not None for at in ends):
        seen = [r for r, at in zip(others, ends, strict=True) if at is not None and at < made]
        return "earlier", None if not seen or any(at is None or at == made for at in ends) else govern(seen)
    if any(_instant(r.get("id")) is None for r in others):  # a run that cannot be ordered: which one is unknown
        return "earlier", None
    seen = [r for r in others if own is not None and r["id"] < own]
    return "earlier", govern(seen) if len(seen) == 1 else None


def prior_sources_stamp(sources: Mapping[str, tuple[Any, Any]]) -> str:
    """The Card header line binding each prior finding id it lists to ``(run id, head)`` of the source run its text
    was read from, in the same read (``none``: a run id that is not digits, a head that is not lowercase hex; a head
    binds only when it equals that run's validated full head, `stamped_run_seen`)."""
    def token(value: Any, pattern: str) -> str:
        return f"`{value}`" if isinstance(value, str) and re.fullmatch(pattern, value) else "none"
    tokens = " ".join(f"`{fid}`={token(run, '[0-9]+')}@{token(head, '[0-9a-f]+')}"
                      for fid, (run, head) in sources.items())
    return f"{PRIOR_SOURCES_LABEL} {tokens or 'none'}\n"


def parse_prior_sources(header: str) -> Optional[dict[str, tuple[Optional[str], Optional[str]]]]:
    """``{id: (run id, head)}`` from the one `PRIOR_SOURCES_LABEL` line of a Card ``header`` (``{}`` for ``none``);
    ``None`` without one (a Card created before it). A repeated or malformed line or id raises ``ValueError``."""
    lines = [line.strip() for line in header.splitlines() if line.strip().startswith(PRIOR_SOURCES_LABEL)]
    if not lines:
        return None
    rest = lines[0][len(PRIOR_SOURCES_LABEL):].strip()
    found = list(_SOURCE_RE.finditer(rest))
    if len(lines) > 1 or len({m[1] for m in found}) != len(found) \
            or (rest != "none" and (not found or " ".join(m[0] for m in found) != rest)):
        raise ValueError("the Card's Prior finding sources stamp is malformed")
    return {m[1]: (m[2], m[3]) for m in found}


def stamped_run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]],
                     stamped: Optional[tuple[Optional[str], Optional[str]]],
                     head_of: Callable[[Mapping[str, Any]], Optional[str]]) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card read, by the ``(run id, head)`` its header ``stamped`` for the finding:
    ``("bound", None)`` when that names ``selected`` at its head (`head_of`), ``("earlier", run)`` one of ``others`` at
    its head, else ``("unknown", None)`` (no, malformed or mismatched stamp: never the timestamps' guess)."""
    run_id, head = stamped or (None, None)
    for relation, run in (("bound", selected), *(("earlier", r) for r in others)):
        if run_id is not None and str(run.get("id")) == run_id and head_of(run) == head:
            return relation, None if relation == "bound" else run
    return "unknown", None


# --- Verdicts -------------------------------------------------------------------------------------------------


def metadata_verdict(runs: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The newest run's own ``metadata.verdict`` (``inconclusive`` folded), else ``None``."""
    last = runs[-1] if runs else {}
    raw = last.get("metadata")
    if isinstance(raw, str) and '"verdict"' not in raw and "\\u" not in raw:  # no `verdict` key decodes from it
        return None
    verdict = str(parse_json_dict(raw).get("verdict") or "").strip().lower()
    if verdict in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return verdict or None


def explicit_verify_verdict(runs: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Explicit verify verdict: `metadata.verdict`, else a fail-closed run outcome, else `None`.

    Never infers `pass`; high-rigor panel lanes use this directly so a done card without a
    recorded verdict stays pending and cannot unlock a merge.
    """
    verdict = metadata_verdict(runs)
    if verdict:
        return verdict
    outcome = str((runs[-1] if runs else {}).get("outcome") or "").strip().lower()
    if outcome == "changes_requested":
        return "reject"
    if outcome in INCONCLUSIVE_VERDICTS:
        return "inconclusive"
    return None


# --- Retry round charges (`summarize_unit_retries`) -----------------------------------------------------------

TARGET_FIELDS = ("repo", "pr", "branch", "base", "head")
Target = Mapping[str, Any]  # the `TARGET_FIELDS` a run or receipt recorded (an absent field: not recorded)
UNKNOWN_BUDGETS: Mapping[str, Mapping[str, Any]] = MappingProxyType({})  # a Build id index of unreadable evidence


class ChargeRules(NamedTuple):
    """The canonical validators a charge applies, injected by `verification.panel` (this Pure Core imports neither):
    ``is_sha`` (`foundation.validators.is_full_sha`) and ``specialist_ok(meta, reviewer_id, head_sha)``: is ``meta``
    exactly that reviewer's well-formed result at that head (`land_gate.malformed_specialist_result`, negated)."""

    is_sha: Callable[[Any], bool]
    specialist_ok: Callable[[Mapping[str, Any], str, Any], bool]


def _text(value: Any) -> Optional[str]:
    return value.strip() if isinstance(value, str) and value.strip() else None


def recorded_target(fields: Mapping[str, Any], rules: ChargeRules) -> dict[str, Any]:
    """The Change identity a run's metadata or a receipt's evidence records: lowercase ``repo`` (``repo`` else
    ``repo_slug``), ``pr`` number, ``branch``, ``base`` branch and lowercase full ``head`` (``rules.is_sha``);
    malformed fields are not recorded."""
    repo, head = _text(fields.get("repo")) or _text(fields.get("repo_slug")), _text(fields.get("head_sha"))
    found = {"repo": repo.lower() if repo else None, "pr": positive_int(fields.get("pr_number")),
             "branch": _text(fields.get("branch")), "base": _text(fields.get("base_branch")),
             "head": head.lower() if head and rules.is_sha(head) else None}
    return {k: v for k, v in found.items() if v is not None}


def run_target(run: Mapping[str, Any], rules: ChargeRules) -> dict[str, Any]:
    """`recorded_target` of a run: its metadata, its served ``head_sha`` (the board read's extracted head) first."""
    meta = parse_json_dict(run.get("metadata"))
    return recorded_target({**meta, "head_sha": run.get("head_sha") or meta.get("head_sha")}, rules)


def conflicts(a: Target, b: Target) -> bool:
    """Do two recorded targets name different Changes or revisions (a field both record differs)?"""
    return any(k in a and k in b and a[k] != b[k] for k in TARGET_FIELDS)


def _finite(value: Any) -> Optional[float]:
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def at_most(at: float, cutoff: float) -> bool:
    """Was instant ``at`` no later than ``cutoff`` at the cutoff's precision: a whole-second ``cutoff`` (Kanban stamps
    Card creation in whole seconds) holds every instant of its own second."""
    return math.floor(at) <= cutoff if float(cutoff).is_integer() else at <= cutoff


def settled_runs(runs: Any, start: Optional[float], cutoff: Optional[float]) -> list[Mapping[str, Any]]:
    """``runs`` (oldest first) completed inside ``[start, cutoff]`` (`at_most`): a run whose ``ended_at`` is recorded
    as ``None`` is still live and never settled; a legacy run without an ``ended_at`` field is settled, undated."""
    out = []
    for run in runs if isinstance(runs, (list, tuple)) else ():
        if not isinstance(run, Mapping):
            continue
        end = _finite(run.get("ended_at"))
        if "ended_at" in run and end is None:
            continue
        if end is None or ((start is None or end >= start) and (cutoff is None or at_most(end, cutoff))):
            out.append(run)
    return out


def _receipt_evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    """A trail row's ``evidence``, else the row itself (a public receipt summary)."""
    evidence = row.get("evidence")
    return evidence if isinstance(evidence, Mapping) else row


def _row_id(row: Mapping[str, Any]) -> Optional[str]:
    rid = row.get("id") if row.get("id") is not None else row.get("decision_id")
    return str(rid) if rid is not None else None


class ReceiptIndex(NamedTuple):
    """A Workstream's Mechanical Verification receipts indexed once: completed ones per ``(workstream, unit)`` scope
    in recorded-time order, and when each receipt id was first superseded."""

    scoped: Mapping[tuple[Optional[str], Optional[str]], Sequence[Mapping[str, Any]]]
    superseded_at: Mapping[str, float]

    def of(self, workstream: str, unit: Optional[str]) -> list[Mapping[str, Any]]:
        """The receipts that may belong to one Unit: its own scope's and those naming no Workstream, by time."""
        rows = [*self.scoped.get((workstream, unit), ()), *self.scoped.get((None, unit), ())]
        return sorted(rows, key=lambda r: ts_seconds(r.get("ts")) or 0.0)

    def superseded(self, row: Mapping[str, Any], cutoff: Optional[float]) -> bool:
        """Had a recorded replacement superseded ``row`` by ``cutoff`` (never later: no refund, no new charge)?"""
        at = self.superseded_at.get(_row_id(row) or "")
        return at is not None and (cutoff is None or at_most(at, cutoff))


def index_receipts(receipts: Any) -> ReceiptIndex:
    """`ReceiptIndex` of trail rows (or public receipt summaries) in any order: a live run, a row without a time or
    a status other than ``pass`` / ``fail`` never settles; a row whose evidence names no Unit scopes the implicit
    Unit (``None``) only. Supersession edges (``supersedes_id``) are read from every timed row."""
    scoped: dict[tuple[Optional[str], Optional[str]], list[Mapping[str, Any]]] = {}
    superseded_at: dict[str, float] = {}
    for row in receipts if isinstance(receipts, (list, tuple)) else ():
        at = ts_seconds(row.get("ts")) if isinstance(row, Mapping) else None
        if at is None or not isinstance(row, Mapping):
            continue
        old = row.get("supersedes_id")
        if old is not None and (str(old) not in superseded_at or at < superseded_at[str(old)]):
            superseded_at[str(old)] = at
        evidence = _receipt_evidence(row)
        if row.get("live") is True or evidence.get("status") not in ("pass", "fail"):
            continue
        unit, workstream = evidence.get("unit"), row.get("workstream")
        key = (str(workstream) if workstream is not None else None, unit if isinstance(unit, str) else None)
        scoped.setdefault(key, []).append(row)
    return ReceiptIndex(scoped, superseded_at)


def _parents(card: Card) -> frozenset[str]:
    parents = card.get("parents")
    return frozenset(str(p) for p in parents) if isinstance(parents, (list, tuple)) else frozenset()


def _in_round(card: Card, build: Card, successor: Card) -> bool:
    """Was a round's ``card`` part of its Build's round when ``successor`` was created: created before it (board
    order) and linked to the Build or created after it (never an older unlinked Card)."""
    return card_age_key(card) < card_age_key(successor) and (
        str(build.get("id")) in _parents(card) or card_age_key(card) > card_age_key(build))


class _Transition(NamedTuple):
    build: Card  # the preceding round's Build
    start: Optional[float]  # its creation
    cutoff: Optional[float]  # the successor's creation: evidence settled later is unseen
    target: Target  # the preceding Build's governing recorded target at the cutoff
    rules: ChargeRules


def _governing_target(build: Card, runs: Mapping[Any, Any], cutoff: Optional[float], rules: ChargeRules
                      ) -> dict[str, Any]:
    """The target of the Build's newest run settled by ``cutoff`` that records one, else ``{}`` (unknown)."""
    for run in reversed(settled_runs(runs.get(build.get("id")), None, cutoff)):
        target = run_target(run, rules)
        if target:
            return target
    return {}


def _bound_checks(rnd: Sequence[Card], successor: Card, step: _Transition, runs: Mapping[Any, Any]
                  ) -> list[tuple[Card, list[Mapping[str, Any]]]]:
    """The round's check Cards in board order with their runs settled at the cutoff, bound to the Build's target: a
    Card outside the round at the cutoff or whose governing run names another target is dropped before any
    selection, so it never displaces a compatible one."""
    out = []
    for card in rnd[1:]:
        if not _in_round(card, step.build, successor):
            continue
        settled = settled_runs(runs.get(card.get("id")), step.start, step.cutoff)
        if not (settled and conflicts(run_target(settled[-1], step.rules), step.target)):
            out.append((card, settled))
    return out


def _rejects(card: Card, settled: Sequence[Mapping[str, Any]], step: _Transition) -> bool:
    """Does the governing (newest settled) run reject: a reject-family `explicit_verify_verdict`, and for a required
    specialist only its well-formed own result at the Build's governing head (``rules.specialist_ok``)."""
    if explicit_verify_verdict(settled[-1:]) not in REJECT_VERDICTS:
        return False
    if card.get("phase") != SPECIALIST_PHASE:
        return True
    meta = parse_json_dict(settled[-1].get("metadata"))
    return step.rules.specialist_ok(meta, str(card["reviewer"]), step.target.get("head"))


def _checks_reject(bound: Sequence[tuple[Card, list[Mapping[str, Any]]]], step: _Transition) -> bool:
    """Any governing check rejects: of each built-in check its newest bound Card (every lane of its Panel), and of
    each required specialist reviewer its newest bound Card; advisory and other Cards never govern."""
    settled = {id(card): runs for card, runs in bound}
    builtin = [c for c in active_checks([c for c, _ in bound]) if c.get("phase") in VERIFY_PHASES]
    reviewers = {str(c["reviewer"]): c for c, _ in bound if c.get("phase") == SPECIALIST_PHASE and c.get("reviewer")}
    return any(_rejects(c, settled[id(c)], step) for c in [*builtin, *reviewers.values()])


def _receipt_bucket(builds: Sequence[Card], rows: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """Each round's receipts, each assigned to exactly one round: the countable Build its ``card_id`` names, else the
    round whose Build was the newest created at or before it (a receipt at a creation starts the new round's
    bucket); one recorded before every Build belongs to none."""
    owner = {str(b.get("id")): i for i, b in enumerate(builds)}
    known = [(at, i) for i, b in enumerate(builds) if (at := _finite(b.get("created_at"))) is not None]
    starts = [at for at, _ in known]
    out: list[list[Mapping[str, Any]]] = [[] for _ in builds]
    for row in rows:
        at, named = ts_seconds(row.get("ts")), owner.get(str(row.get("card_id") or ""))
        slot = bisect_right(starts, at) - 1 if at is not None and named is None else -1
        if named is not None or slot >= 0:
            out[named if named is not None else known[slot][1]].append(row)
    return out


def _receipt_fails(bucket: Sequence[Mapping[str, Any]], step: _Transition, index: ReceiptIndex) -> bool:
    """Is the round's governing receipt at the cutoff a failure: its newest completed receipt recorded by then, not
    yet superseded then, naming no other target and bound to the Build by its governing head or its Card id."""
    latest: Optional[Mapping[str, Any]] = None
    for row in bucket:
        at, evidence = ts_seconds(row.get("ts")), _receipt_evidence(row)
        target = recorded_target({**evidence, "repo_slug": evidence.get("repo_slug") or row.get("repo_slug")},
                                 step.rules)
        bound = (target.get("head") is not None and target.get("head") == step.target.get("head")) \
            or str(row.get("card_id") or "") == str(step.build.get("id"))
        if at is not None and (step.cutoff is None or at_most(at, step.cutoff)) and bound \
                and not conflicts(target, step.target) and not index.superseded(row, step.cutoff):
            latest = evidence
    return latest is not None and latest.get("status") == "fail"


def unit_charges(cards: Sequence[Card], runs_by_task: Mapping[Any, Any], receipts: Sequence[Mapping[str, Any]],
                 index: ReceiptIndex, rules: ChargeRules) -> tuple[list[str], frozenset[str]]:
    """``(countable Build ids in board order, charged ids)`` of one Unit's distinct counted Cards (each with its
    canonical ``phase``, ``panel_id`` and required specialist ``reviewer``) and its `ReceiptIndex.of` ``receipts``,
    under the injected ``rules``.

    Each Build after the first is charged exactly when its preceding round, as settled at the Build's creation,
    held a rejecting governing check (`_checks_reject`) or a failed governing receipt (`_receipt_fails`). Every
    later or unrelated result, a replaced check, a pass, a pending or inconclusive one never charges."""
    rounds = unit_rounds(board_order(cards))
    builds = [rnd[0] for rnd in rounds if _is_build(rnd[0])]
    buckets = _receipt_bucket(builds, receipts)
    charged: set[str] = set()
    for i, (rnd, nxt) in enumerate(zip(rounds, rounds[1:], strict=False)):
        cutoff = _finite(nxt[0].get("created_at"))
        step = _Transition(rnd[0], _finite(rnd[0].get("created_at")), cutoff,
                           _governing_target(rnd[0], runs_by_task, cutoff, rules), rules)
        if _checks_reject(_bound_checks(rnd, nxt[0], step, runs_by_task), step) \
                or _receipt_fails(buckets[i], step, index):
            charged.add(str(nxt[0].get("id")))
    return [str(b.get("id")) for b in builds], frozenset(charged)
