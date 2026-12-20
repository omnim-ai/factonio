"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

The Cards a recorded Verify round names (`round_card_entries`, read by Retry eligibility and pause) and the one
numbered Change a Retry's evidence must name (`numbered_change`): the round (`round_claims`), the Unit's Build and the
source Card (`card_claims`: each Card's trusted header, read with its cardinality by `header_declarations`, together
with its selected report) each state the same Repository, Workstream, Unit, Pull Request number and full head. A
missing, repeated, malformed or conflicting declaration binds nothing, and a local branch target never binds.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.validators import FULL_SHA_LOWER_PATTERN, FULL_SHA_RE
from ..foundation.vocabulary import normalize_card_phase
from .panel import extract_pr_ref, local_target_from_body, parse_json_dict, parse_unit_slug
from .panel_parts.stamps import (
    BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, REPO_LINE_RE, card_header_block,
)

Card = Mapping[str, Any]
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


def _round_index(card: Card, round_of: Mapping[str, int], builds: Sequence[Card]) -> int:
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    index = 0
    for j, build in enumerate(builds):
        if card_age_key(build) <= card_age_key(card):
            index = j
    return index


def unit_rounds(cards: Sequence[Card]) -> list[list[Card]]:
    """A unit's rounds oldest first (desktop `computeUnitRounds`): each Build card then the verify cards linked to
    it (else created after it), in `card_age_key` order; a unit without a Build is one round of all its cards."""
    ordered = sorted(cards, key=_chrono_key)
    builds = [c for c in ordered if _is_build(c)]
    if not builds:
        return [ordered] if ordered else []
    round_of = {str(c.get("id")): i for i, c in enumerate(builds)}
    rounds: list[list[Card]] = [[b] for b in builds]
    for card in ordered:
        if not _is_build(card):
            rounds[_round_index(card, round_of, builds)].append(card)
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


# --- The numbered Change a Retry's evidence names ----------------------------------------------------------------

ROUND_DECISION = "spawn_verify"
PR_LINE_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]*)`$", re.MULTILINE)
HEAD_LINE_RE = re.compile(r"^- Expected HEAD SHA: `(" + FULL_SHA_LOWER_PATTERN + r")`$", re.MULTILINE)
WORKSTREAM_LINE_RE = re.compile(r"^- Workstream: `([^`\n]+)`$", re.MULTILINE)
_ROUND_LANES = (("code", CODE_TASK_KEYS), ("behavior", BEHAVIOR_TASK_KEYS))
_VERDICTS = ("pass", "reject", "inconclusive")


def full_sha(value: Any) -> Optional[str]:
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value.lower()) else None


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, (list, tuple)) else []


def evidence_of(row: Mapping[str, Any]) -> Mapping[str, Any]:
    return row["evidence"] if isinstance(row.get("evidence"), Mapping) else {}


def round_card_entries(evidence: Mapping[str, Any]) -> list[tuple[str, Any, Optional[int]]]:
    """Every Card occurrence a ``spawn_verify`` row's ``evidence`` records, each id a non-empty string (canonical key
    first, then legacy): ``(card id, "code" | "behavior", member index)`` for each panel member's pair, then
    ``(card id, lane, None)`` for the top-level pair, then ``(card id, roster entry, None)`` per rostered specialist.
    Occurrences are kept: a high-rigor round records its first member both in ``panel_lanes`` and at the top level."""
    def pair(lane: Mapping[str, Any], member: Optional[int]) -> list[tuple[str, Any, Optional[int]]]:
        ids = [(next((lane[k] for k in keys if lane.get(k) is not None), None), name) for name, keys in _ROUND_LANES]
        return [(i, name, member) for i, name in ids if isinstance(i, str) and i]
    lanes, roster = evidence.get("panel_lanes"), evidence.get("specialists")
    reviewers = _mappings(roster.get("reviewers")) if isinstance(roster, Mapping) else []
    members = list(enumerate(lanes)) if isinstance(lanes, list) else []
    return [*(found for n, lane in members if isinstance(lane, Mapping) for found in pair(lane, n)),
            *pair(evidence, None),
            *((r["card_id"], r, None) for r in reviewers if isinstance(r.get("card_id"), str) and r["card_id"])]


INVALID: Any = object()  # a declaration that is repeated, malformed or contradicts another of the same source
_DECLARATIONS = (("repo", "- Repository:", REPO_LINE_RE), ("workstream", "- Workstream:", WORKSTREAM_LINE_RE),
                 ("pr", "- Pull Request:", PR_LINE_RE), ("head", "- Expected HEAD SHA:", HEAD_LINE_RE),
                 ("local", "- Local branch target:", None), ("unit", "- Unit:", None))


def _declared(body: Any, key: str, line: str, rx: Optional[re.Pattern[str]]) -> Any:
    if key == "local":
        local = local_target_from_body(body)
        return INVALID if local is None else ("branch", local["branch"], local["base_branch"], local["head_sha"])
    if key == "unit":
        return parse_unit_slug(body) or INVALID
    found = rx.match(line) if rx is not None else None
    if found is None:
        return INVALID
    return (found[1].lower(), int(found[2])) if key == "pr" else found[1].lower() if key == "repo" else found[1]


def header_declarations(body: Any) -> dict[str, Any]:
    """Every identity declaration of a Card's trusted header, each label's lines read together: ``None`` when absent,
    `INVALID` when repeated or malformed (an indented line too), else its value (``repo`` lowercase, ``workstream``,
    ``pr`` ``(repo, number)``, ``head``, ``local`` a branch target, ``unit``). Never the first of several."""
    lines = card_header_block(body).split("\n")
    out: dict[str, Any] = {}
    for key, label, rx in _DECLARATIONS:
        mine = [line for line in lines if line.lstrip().startswith(label)]
        out[key] = None if not mine else INVALID if len(mine) > 1 else _declared(body, key, mine[0], rx)
    return out


# One rule binds every piece of Retry evidence to one numbered Change (`numbered_change`): each source (a recorded
# round, a Card's trusted header together with its selected report) states every `NUMBERED` value itself, and all
# sources state the same ones. A local branch target anywhere is never a numbered Change (`LOCAL_TARGET`).
NUMBERED = ("repo", "workstream", "unit", "change", "head")
LOCAL_TARGET, NO_IDENTITY = "local_target", "identity"


class NumberedChange(NamedTuple):
    """Repository (lowercase), Workstream, Unit, Change number and full head every source of a binding states."""

    repo: str
    workstream: str
    unit: str
    number: int
    head: str


def _claims(pairs: Sequence[tuple[str, Any]]) -> Any:
    """``{dimension: value}`` of one source's ``(dimension, value)`` declarations (``None``: not declared); `INVALID`
    when one is `INVALID` or two of the same dimension differ."""
    out: dict[str, Any] = {}
    for dim, value in pairs:
        if value is INVALID or out.setdefault(dim, value) != value:
            return INVALID
    return out


def _report_pairs(meta: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """A report's declarations: ``repo`` (lowercase), ``workstream``, ``unit``, a Change by ``pr_number``,
    ``published_pr`` or ``pr_url`` (with that URL's Repository) and its full ``head_sha``; each named but malformed one
    `INVALID`."""
    out: list[tuple[str, Any]] = []
    for key in ("repo", "workstream", "unit"):
        value = meta.get(key)
        if value is not None:
            out.append((key, INVALID if not isinstance(value, str) else value.lower() if key == "repo" else value))
    pr = meta.get("pr_number")
    if pr is not None:
        out.append(("change", pr if type(pr) is int and pr > 0 else INVALID))
    for key in ("published_pr", "pr_url"):
        if meta.get(key) is not None:
            found = extract_pr_ref({}, [{"metadata": {key: meta[key]}}]) if isinstance(meta[key], str) else None
            out += [("change", INVALID)] if found is None else [("repo", str(found["repo"]).lower()),
                                                                 ("change", found["number"])]
    if meta.get("head_sha") is not None:
        out.append(("head", full_sha(meta["head_sha"]) or INVALID))
    return out


def card_claims(card: Optional[Mapping[str, Any]], meta: Optional[Mapping[str, Any]], *, verify: bool = True) -> Any:
    """One source of a binding, a Card with its selected report ``meta``, each part checked on its own: the trusted
    header (`header_declarations`) states the scope (its Repository, Workstream (its board's) and Unit) and, for a
    Verify Card (``verify``; a Build Card is created before its Change exists), its Pull Request and Expected HEAD SHA;
    the report states its ``repo``, Change (``pr_number``, ``published_pr`` or ``pr_url``) and full ``head_sha``. The
    header's own ``- Repository:`` line is required (its Pull Request's Repository never stands in for it).
    Anything else either declares (a Build header's Pull Request, a report ``workstream`` or ``unit``) must agree.
    `LOCAL_TARGET` when either names a local branch target (a header ``- Local branch target:``, a report ``branch``
    or ``base_branch``); `INVALID` without a Card or report, or when a part misses one of its values or holds a
    repeated, malformed or contradicting declaration (a Pull Request of another Repository too); else the merged
    `_claims`."""
    if card is None or meta is None:
        return INVALID
    found = header_declarations(card.get("body"))
    if found["local"] is not None or meta.get("branch") is not None or meta.get("base_branch") is not None:
        return LOCAL_TARGET
    pr = found["pr"]
    header = _claims([*((key, found[key]) for key in ("repo", "workstream", "unit", "head") if found[key] is not None),
                      *(() if pr is None else [("change", INVALID)] if pr is INVALID
                        else [("repo", pr[0]), ("change", pr[1])])])
    report = _claims(_report_pairs(meta))
    needed = ("repo", "unit", "change", "head") if verify else ("repo", "unit")
    if header is INVALID or report is INVALID or found["repo"] is None \
            or header.get("workstream") != card.get("workstream") or any(header.get(k) is None for k in needed) \
            or any(report.get(k) is None for k in ("repo", "change", "head")):
        return INVALID
    return _claims([*header.items(), *report.items()])


def round_claims(row: Mapping[str, Any], repo: str) -> Any:
    """One source of a binding: a ``spawn_verify`` row of Repository ``repo`` (the caller resolved its slug). Only a
    Pull Request round (``target_mode: pr`` with null ``branch`` / ``base_branch`` placeholders) names a Change:
    local mode, a branch or a lone base beside it is `LOCAL_TARGET`, another or no mode `INVALID`."""
    ev = evidence_of(row)
    if ev.get("target_mode") == "local" or ev.get("branch") is not None or ev.get("base_branch") is not None:
        return LOCAL_TARGET
    if ev.get("target_mode") != "pr":
        return INVALID
    pr, unit = ev.get("pr_number"), ev.get("unit", None)
    return _claims([("repo", repo), ("workstream", row.get("workstream")),
                    ("unit", unit if unit is None or isinstance(unit, str) else INVALID),
                    ("change", pr if type(pr) is int and pr > 0 else INVALID),
                    ("head", full_sha(ev.get("head_sha")) or INVALID)])


def report_meta(run: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """A Verify run's report when it is a completed explicit Verdict, else ``None``."""
    meta = parse_json_dict(run.get("metadata")) if run is not None else {}
    return meta if run is not None and run.get("outcome") == "completed" and meta.get("verdict") in _VERDICTS else None


def build_report(runs: Any) -> Optional[dict[str, Any]]:
    """A Build Card's selected report: its newest run when that run completed (``None`` otherwise: an earlier run never
    stands in for it)."""
    found = _mappings(runs)
    return parse_json_dict(found[-1].get("metadata")) if found and found[-1].get("outcome") == "completed" else None


def _complete(source: Any) -> bool:
    if not isinstance(source, dict):
        return False
    repo, workstream, unit, number, head = (source.get(k) for k in NUMBERED)
    return all(isinstance(v, str) and v.strip() for v in (repo, workstream, unit)) \
        and type(number) is int and number > 0 and full_sha(head) == head


def numbered_change(sources: Sequence[Any]) -> tuple[Optional[NumberedChange], Optional[str]]:
    """``(the Change, None)`` when every source (`round_claims`, `card_claims`) states every `NUMBERED` value and all
    state the same ones; else ``(None, why)``: `LOCAL_TARGET` when any names a local branch target (a numbered Change
    is required: no publication link or other source makes it one), else `NO_IDENTITY` (missing, malformed or
    conflicting). Nothing fills one source's gap from another."""
    if any(isinstance(s, str) and s == LOCAL_TARGET for s in sources):
        return None, LOCAL_TARGET
    if not sources or not all(_complete(s) for s in sources) \
            or any(s[k] != sources[0][k] for s in sources for k in NUMBERED):
        return None, NO_IDENTITY
    return NumberedChange(*(sources[0][k] for k in NUMBERED)), None
