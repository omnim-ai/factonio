"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

`unit_charges` is the one Retry charge decision over a Unit's rounds (`summarize_unit_retries` calls it once per
Unit): a repair round's successor Build is charged when a failure of its preceding round still stands at its creation.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import (
    INCONCLUSIVE_VERDICTS, PASS_VERDICTS, REJECT_VERDICTS, SPECIALIST_PHASE, norm_phase, ts_seconds as ts_seconds,
)
from .panel_parts.refs import extract_pr_ref, parse_json_dict, positive_int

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
    return norm_phase(card) == "build"


def superseded_ids(rnd: Sequence[Card]) -> frozenset[str]:
    """Ids of the round's non-Panel built-in check Cards replaced by a later non-Panel Card of the same check in the
    same round (``rnd`` in `unit_rounds` order); Panel lanes never replace or are replaced."""
    later: set[str] = set()
    out: set[str] = set()
    for card in reversed(rnd):
        phase = norm_phase(card)
        if phase in BUILTIN_CHECKS and not card.get("panel_id"):
            if phase in later:
                out.add(str(card.get("id")))
            later.add(str(phase))
    return frozenset(out)


def active_checks(rnd: Sequence[Card]) -> tuple[Card, ...]:
    """The round's governing check Cards: of each built-in check its newest Card, with every lane of its Panel when
    it is a Panel lane, and every other non-Build Card. A replaced Card or an earlier Panel's lane never governs."""
    newest = {norm_phase(c): c for c in rnd if norm_phase(c) in BUILTIN_CHECKS}
    out = []
    for card in rnd:
        top = newest.get(norm_phase(card))
        if norm_phase(card) != "build" and (top is None or card is top or (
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
#
# Owner refinement d_705c6b4dc0fc: within a round a rejection or failed receipt stands unless a later completed
# passing result for the same Build Card, recorded target (repository plus PR or local branch) and head replaces it
# before the successor Build's creation. Evidence that is missing, conflicting or cannot be bound never clears a
# failure: an over-charge in an ambiguous case is accepted (the owner releases it through the Retry-limit decision).

UNKNOWN_BUDGETS: Mapping[str, Mapping[str, Any]] = MappingProxyType({})  # a Build id index of unreadable evidence
SPAWN_VERIFY = "spawn_verify"  # the recorded Verify round (its specialist roster) among the charge evidence rows
INVALID = "\x00invalid"  # a recorded identity field that is present but malformed: never binds
Bind = tuple[Any, ...]  # (Build Card, repository, registered slug, PR number | local branch, head)


class ChargeRules(NamedTuple):
    """The canonical validators a charge applies, injected by `verification.panel` (this Pure Core imports neither):
    ``is_sha`` (`foundation.validators.is_full_sha`) and ``specialist_ok(meta, reviewer_id, head_sha)``: is ``meta``
    exactly that reviewer's well-formed result at that head (`land_gate.malformed_specialist_result`, negated)."""

    is_sha: Callable[[Any], bool]
    specialist_ok: Callable[[Mapping[str, Any], str, Any], bool]


def round_windows(starts: Sequence[Optional[float]]) -> Callable[[Optional[float]], Optional[int]]:
    """The round (index into ``starts``, each round's Build creation or ``None``) whose window holds an instant: the
    newest round with a known start no later than it, so an instant at a creation opens the new round; ``None``
    before the first known start or for an unknown instant. The one chronological placement of a receipt."""
    known = sorted((at, i) for i, at in enumerate(starts) if at is not None)
    keys, owners = [at for at, _ in known], [i for _, i in known]

    def of(at: Optional[float]) -> Optional[int]:
        slot = bisect_right(keys, at) - 1 if at is not None else -1
        return owners[slot] if slot >= 0 else None
    return of


def _finite(value: Any) -> Optional[float]:
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def at_most(at: float, cutoff: float) -> bool:
    """Was instant ``at`` possibly no later than ``cutoff``: a whole-second ``cutoff`` (Kanban stamps Card creation
    in whole seconds) holds every instant of its own second. A failure counts when it possibly preceded the cutoff."""
    return math.floor(at) <= cutoff if float(cutoff).is_integer() else at <= cutoff


def _before(at: Optional[float], cutoff: Optional[float]) -> bool:
    """Did instant ``at`` certainly precede ``cutoff`` (a pass clears a failure only then; an undated one never)."""
    return at is not None and (cutoff is None or at < cutoff)


_MODES = {"pr": "pr", "branch": "local"}  # the recorded ``target_mode`` of each kind of Change


def _clean(kind: str, value: Any, rules: ChargeRules) -> Any:
    """One recorded identity field normalized (lowercase repository and head), `INVALID` when malformed."""
    if kind == "pr":
        return value if positive_int(value) is not None else INVALID
    text = value.strip() if isinstance(value, str) else ""
    if not text or any(c.isspace() for c in text) or (kind == "head" and not rules.is_sha(value)):
        return INVALID
    return text if kind in ("branch", "mode") else text.lower()


def bind_identity(owner: Optional[str], sources: Sequence[Mapping[str, Any]], rules: ChargeRules) -> Optional[Bind]:
    """The identity a result is bound to, merged from every source that records it (``repo``, ``slug``, ``pr``,
    ``branch``, ``head``, ``mode``), else ``None``: no Build Card, a malformed or conflicting field, no repository,
    head or Change (a PR number or a local branch, never both; a recorded ``mode`` must name the one recorded)."""
    merged: dict[str, Any] = {}
    for kind, raw in (item for source in sources for item in source.items() if item[1] is not None):
        value = _clean(kind, raw, rules)
        if value is INVALID or merged.setdefault(kind, value) != value:
            return None
    change = [k for k in _MODES if k in merged]
    if not owner or len(change) != 1 or "head" not in merged or not {"repo", "slug"} & merged.keys() \
            or merged.get("mode", _MODES[change[0]]) != _MODES[change[0]]:
        return None
    return (owner, merged.get("repo"), merged.get("slug"), merged[change[0]], merged["head"])


def _target(record: Mapping[str, Any], url: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The target one record names; a branch beside a PR (its number, or a published ``url``) is that PR's own."""
    branch = record.get("branch") if record.get("pr_number") is None and url is None else None
    return {"repo": record.get("repo"), "pr": record.get("pr_number"), "branch": branch, "head": record.get("head_sha")}


def _check_bind(card: Card, run: Mapping[str, Any], owner: Optional[str], rules: ChargeRules) -> Optional[Bind]:
    """A check run bound by its Card's trusted header ``pins``, its metadata and the PR URL that names."""
    meta = parse_json_dict(run.get("metadata"))
    url = extract_pr_ref({}, [{"metadata": {k: meta[k] for k in ("published_pr", "pr_url") if k in meta}}])
    return bind_identity(owner, [card.get("pins") or {}, _target(meta, url), {"head": run.get("head_sha")},
                                 {"repo": url["repo"], "pr": url["number"]} if url else {}], rules)


def _receipt_bind(row: Mapping[str, Any], rules: ChargeRules) -> Optional[Bind]:
    """A receipt or recorded Verify round bound to the Build Card it names."""
    evidence = _receipt_evidence(row)
    return bind_identity(str(row.get("card_id") or "") or None, [
        {"slug": row.get("repo_slug"), "mode": evidence.get("target_mode")}, _target(evidence)], rules)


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


class ReceiptIndex(NamedTuple):
    """A Workstream's charge evidence rows indexed once: completed Mechanical Verification receipts per ``(workstream,
    unit)`` scope, and the recorded Verify rounds (`SPAWN_VERIFY`) in trail order."""

    scoped: Mapping[tuple[Optional[str], Optional[str]], Sequence[Mapping[str, Any]]]
    rosters: Sequence[Mapping[str, Any]] = ()

    def of(self, workstream: str, unit: Optional[str]) -> list[Mapping[str, Any]]:
        """The receipts that may belong to one Unit: its own scope's and those naming no Workstream, by time."""
        rows = [*self.scoped.get((workstream, unit), ()), *self.scoped.get((None, unit), ())]
        return sorted(rows, key=lambda r: ts_seconds(r.get("ts")) or 0.0)


def index_receipts(receipts: Any, owner_of: Mapping[str, tuple[str, Optional[str]]] = MappingProxyType({})
                   ) -> ReceiptIndex:
    """`ReceiptIndex` of trail rows (or public receipt summaries) in trail order: a live run, a row without a time or
    a status other than ``pass`` / ``fail`` never settles; a row naming a Build in ``owner_of`` (Build id ->
    ``(workstream, unit)``) scopes that Build's Unit, else its evidence's Unit (none: the implicit Unit ``None``);
    `SPAWN_VERIFY` rows are the recorded Verify rounds."""
    scoped: dict[tuple[Optional[str], Optional[str]], list[Mapping[str, Any]]] = {}
    rosters: list[Mapping[str, Any]] = []
    for row in receipts if isinstance(receipts, (list, tuple)) else ():
        if not isinstance(row, Mapping) or ts_seconds(row.get("ts")) is None:
            continue
        if row.get("decision") == SPAWN_VERIFY:
            rosters.append(row)
            continue
        evidence = _receipt_evidence(row)
        if row.get("live") is True or evidence.get("status") not in ("pass", "fail"):
            continue
        unit, workstream = evidence.get("unit"), row.get("workstream")
        key = owner_of.get(str(row.get("card_id") or "")) or (
            str(workstream) if workstream is not None else None, unit if isinstance(unit, str) else None)
        scoped.setdefault(key, []).append(row)
    return ReceiptIndex(scoped, tuple(rosters))


def _parents(card: Card) -> frozenset[str]:
    parents = card.get("parents")
    return frozenset(str(p) for p in parents) if isinstance(parents, (list, tuple)) else frozenset()


class _Result(NamedTuple):
    slot: Any  # what may replace what: a built-in check, a required reviewer, the receipts
    order: tuple[int, ...]  # recorded order, among results completed at the same instant
    card: Card  # the check Card (a later run of one Card replaces its earlier one), or the receipt itself
    failed: bool
    passed: bool
    at: Optional[float]  # completion
    bind: Optional[Bind]


def _check_results(rnd: Sequence[Card], runs: Mapping[Any, Any], start: Optional[float], cutoff: Optional[float],
                   rules: ChargeRules) -> list[_Result]:
    """Every settled run of the round's built-in and required specialist check Cards (``rnd``: its Build first): a
    failure is its reject-family `explicit_verify_verdict` (a specialist's only as its well-formed own result)."""
    build, out = str(rnd[0].get("id")), []
    for position, card in enumerate(rnd[1:]):
        phase, reviewer = card.get("phase"), card.get("reviewer")
        if phase not in BUILTIN_CHECKS and not (phase == SPECIALIST_PHASE and reviewer):
            continue
        for n, run in enumerate(settled_runs(runs.get(card.get("id")), start, cutoff)):
            verdict, meta = explicit_verify_verdict([run]), parse_json_dict(run.get("metadata"))
            valid = phase != SPECIALIST_PHASE or rules.specialist_ok(
                meta, str(reviewer), (card.get("pins") or {}).get("head") or meta.get("head_sha"))
            out.append(_Result((phase, reviewer), (position, n), card, valid and verdict in REJECT_VERDICTS,
                               valid and verdict in PASS_VERDICTS, _finite(run.get("ended_at")),
                               _check_bind(card, run, build if build in _parents(card) else None, rules)))
    return out


def _receipt_results(bucket: Sequence[Mapping[str, Any]], start: Optional[float], cutoff: Optional[float],
                     rules: ChargeRules) -> list[_Result]:
    """The round's receipts recorded inside ``[start, cutoff]`` (`at_most`), in trail order."""
    out = []
    for n, row in enumerate(bucket):
        at, status = ts_seconds(row.get("ts")), _receipt_evidence(row).get("status")
        if at is not None and (start is None or at >= start) and (cutoff is None or at_most(at, cutoff)):
            out.append(_Result("receipt", (n,), row, status == "fail", status == "pass", at, _receipt_bind(row, rules)))
    return out


def _cleared(failure: _Result, results: Sequence[_Result], rnd: Sequence[Card], cutoff: Optional[float]) -> bool:
    """Did a pass completed after ``failure`` and before ``cutoff``, bound to the very same Build Card, target and
    head, replace it: a later run of its Card, a check outside a Panel, or a whole other Panel of the round whose
    every lane passed so across two known vendors or more (one lane never decides its Panel)?"""
    if failure.bind is None or failure.at is None:
        return False
    since = (failure.at, failure.order)
    passes = [r for r in results if r.passed and r.bind == failure.bind and r.at is not None and _before(r.at, cutoff)
              and (r.at, r.order) > since]
    passed = {str(r.card.get("id")) for r in passes}

    def replaces(card: Card) -> bool:
        panel = card.get("panel_id")
        if card is failure.card or not panel:
            return True
        lanes = [c for c in rnd if c.get("panel_id") == panel]
        return panel != failure.card.get("panel_id") and passed.issuperset(str(c.get("id")) for c in lanes) \
            and len({c.get("vendor") for c in lanes} - {None}) >= 2

    return any(r.slot == failure.slot and replaces(r.card) for r in passes)


def _roster_replaced(failure: _Result, rosters: Sequence[Mapping[str, Any]], cutoff: Optional[float],
                     rules: ChargeRules) -> bool:
    """Did a fresh recorded Verify round on the same Build Card, target and head as the round that spawned the
    rejecting required specialist Card replace its roster before ``cutoff`` without requiring that reviewer?"""
    def roster(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        listed = _receipt_evidence(row).get("specialists")
        rows = listed.get("reviewers") if isinstance(listed, Mapping) else None
        return [r for r in rows if isinstance(r, Mapping)] if isinstance(rows, list) else []

    card, reviewer = failure.card.get("id"), failure.card.get("reviewer")
    own = next((r for r in rosters if any(x.get("card_id") == card for x in roster(r))), None) if reviewer else None
    if own is None or (bound := _receipt_bind(own, rules)) is None:
        return False
    since = ts_seconds(own.get("ts")) or 0.0
    return any(since < (at := ts_seconds(r.get("ts")) or 0.0) and _before(at, cutoff) and _receipt_bind(r, rules) == bound
               and not any(x.get("id") == reviewer and x.get("role") == "required" for x in roster(r)) for r in rosters)


def _receipt_buckets(builds: Sequence[Card], rows: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """Each round's receipts, each in at most one round: the countable Build its ``card_id`` names, else the round
    whose window holds its time (`round_windows`)."""
    owner = {str(b.get("id")): i for i, b in enumerate(builds)}
    window = round_windows([_finite(b.get("created_at")) for b in builds])
    out: list[list[Mapping[str, Any]]] = [[] for _ in builds]
    for row in rows:
        named = owner.get(str(row.get("card_id") or ""))
        slot = named if named is not None else window(ts_seconds(row.get("ts")))
        if slot is not None:
            out[slot].append(row)
    return out


def unit_charges(cards: Sequence[Card], runs_by_task: Mapping[Any, Any], receipts: Sequence[Mapping[str, Any]],
                 index: ReceiptIndex, rules: ChargeRules) -> tuple[list[str], frozenset[str]]:
    """``(countable Build ids in board order, charged ids)`` of one Unit's distinct counted Cards (each with its
    canonical ``phase``, ``panel_id`` and lane ``vendor``, required specialist ``reviewer`` and header ``pins``; a
    check is in the round of the Build it is linked to, else chronologically) and its own `ReceiptIndex.of` ``receipts``.

    Each Build after the first is charged exactly when, at its creation, a failure of the preceding round still
    stands: a rejecting built-in or required specialist result or a failed receipt not yet replaced by a later
    completed bound pass (`_cleared`), nor a required rejection by a fresh recorded roster (`_roster_replaced`)."""
    rounds = unit_rounds(board_order(cards))
    builds = [rnd[0] for rnd in rounds if _is_build(rnd[0])]
    buckets = _receipt_buckets(builds, receipts)
    charged: set[str] = set()
    for i, (rnd, nxt) in enumerate(zip(rounds, rounds[1:], strict=False)):
        start, cutoff = _finite(rnd[0].get("created_at")), _finite(nxt[0].get("created_at"))
        seen = [rnd[0], *(c for c in rnd[1:] if card_age_key(c) < card_age_key(nxt[0]))]  # created before it
        results = [*_check_results(seen, runs_by_task, start, cutoff, rules),
                   *_receipt_results(buckets[i], start, cutoff, rules)]
        if any(r.failed and not _cleared(r, results, seen, cutoff)
               and not _roster_replaced(r, index.rosters, cutoff, rules) for r in results):
            charged.add(str(nxt[0].get("id")))
    return [str(b.get("id")) for b in builds], frozenset(charged)
