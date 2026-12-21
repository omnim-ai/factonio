"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

The Cards a recorded Verify round names (`round_card_entries`, read by Retry eligibility and pause) and the one
numbered Change a Retry's evidence must name (`numbered_change`): every source on its own (the round, `round_claims`;
each Card's trusted header, `header_claims`, read with its cardinality by `header_declarations`; each selected report,
`report_claims`) states the values it must (`card_sources`), and all of them agree on one Repository, Workstream,
Unit, Pull Request number and full head. A missing, repeated, malformed or conflicting declaration binds nothing (no
source fills another's gap), and a local or mixed target never binds.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.validators import FULL_SHA_LOWER_PATTERN, FULL_SHA_RE
from ..foundation.vocabulary import normalize_card_phase
from .panel import extract_pr_ref, local_target_from_body, parse_json_dict, parse_unit_slug
from .panel_parts.stamps import BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, REPO_LINE_RE, card_header_block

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
# The target stamps of a Verify / specialist Card's trusted header (landing's `specialist_gate` reads them too; each
# caller keeps its own cardinality rules).
WORKSTREAM_LINE_RE = re.compile(r"^- Workstream: `([^`\n]+)`$", re.MULTILINE)
PR_LINE_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]*)`$", re.MULTILINE)
HEAD_LINE_RE = re.compile(r"^- Expected HEAD SHA: `(" + FULL_SHA_LOWER_PATTERN + r")`$", re.MULTILINE)
# Every key a round may record a lane's Card under (canonical first, then legacy ones): all must name the same Card.
_ROUND_LANES = (("code", CODE_TASK_KEYS), ("behavior", (*BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")))
CONFLICT = "conflict"  # the lane of a Card whose round names that lane's Card by keys that disagree
_VERDICTS = ("pass", "reject", "inconclusive")


def full_sha(value: Any) -> Optional[str]:
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value.lower()) else None


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, (list, tuple)) else []


def evidence_of(row: Mapping[str, Any]) -> Mapping[str, Any]:
    return row["evidence"] if isinstance(row.get("evidence"), Mapping) else {}


def round_card_entries(evidence: Mapping[str, Any]) -> list[tuple[str, Any, Optional[int]]]:
    """Every Card occurrence a ``spawn_verify`` row's ``evidence`` records, each id a non-empty string: ``(card id,
    "code" | "behavior", member index)`` for each panel member's pair, then ``(card id, lane, None)`` for the
    top-level pair, then ``(card id, roster entry, None)`` per rostered specialist. A lane whose keys (canonical and
    legacy) name different Cards lists each of them as `CONFLICT`. Occurrences are kept: a high-rigor round records its
    first member both in ``panel_lanes`` and at the top level."""
    def pair(lane: Mapping[str, Any], member: Optional[int]) -> list[tuple[str, Any, Optional[int]]]:
        out: list[tuple[str, Any, Optional[int]]] = []
        for name, keys in _ROUND_LANES:
            ids = list(dict.fromkeys(lane[k] for k in keys if isinstance(lane.get(k), str) and lane[k]))
            out += [(i, name if len(ids) == 1 else CONFLICT, member) for i in ids]
        return out
    lanes, roster = evidence.get("panel_lanes"), evidence.get("specialists")
    reviewers = _mappings(roster.get("reviewers")) if isinstance(roster, Mapping) else []
    members = list(enumerate(lanes)) if isinstance(lanes, list) else []
    return [*(found for n, lane in members if isinstance(lane, Mapping) for found in pair(lane, n)),
            *pair(evidence, None),
            *((r["card_id"], r, None) for r in reviewers if isinstance(r.get("card_id"), str) and r["card_id"])]


INVALID: Any = object()  # a declaration that is repeated, malformed or contradicts another of the same source
_DECLARATIONS = (("repo", "- Repository:", REPO_LINE_RE), ("workstream", "- Workstream:", WORKSTREAM_LINE_RE),
                 ("pr", "- Pull Request:", PR_LINE_RE), ("head", "- Expected HEAD SHA:", HEAD_LINE_RE),
                 ("local", "- Local branch target:", None), ("unpublished", "- Change:", None),
                 ("unit", "- Unit:", None))


def _declared(body: Any, key: str, line: str, rx: Optional[re.Pattern[str]]) -> Any:
    if key == "unpublished":
        return True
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
    ``pr`` ``(repo, number)``, ``head``, ``local`` a branch target, ``unpublished`` a ``- Change:`` line, ``unit``).
    Never the first of several."""
    lines = card_header_block(body).split("\n")
    out: dict[str, Any] = {}
    for key, label, rx in _DECLARATIONS:
        mine = [line for line in lines if line.lstrip().startswith(label)]
        out[key] = None if not mine else INVALID if len(mine) > 1 else _declared(body, key, mine[0], rx)
    return out


# One rule binds every piece of Retry evidence to one numbered Change (`numbered_change`): each source states every
# value it must itself (`card_sources`, `round_claims`: all of `NUMBERED`, a Build header its `SCOPE`), and every
# value any source states agrees. A local or mixed target anywhere is never a numbered Change (`LOCAL_TARGET`).
NUMBERED = ("repo", "workstream", "unit", "change", "head")
SCOPE = ("repo", "workstream", "unit")
LOCAL_TARGET, NO_IDENTITY = "local_target", "identity"
Source = tuple[Any, Sequence[str]]  # (one source's claims, the dimensions it must state itself)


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


def _text(value: Any, *, lower: bool = False) -> Any:
    """A declared name: a non-blank string without NUL (``lower``: lowercased), else `INVALID`."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return INVALID
    return value.lower() if lower else value


def _url_pairs(value: Any) -> list[tuple[str, Any]]:
    """A Change URL's Repository (lowercase), number and forge; `INVALID` unless it is exactly one PR / MR URL."""
    found = extract_pr_ref({}, [{"metadata": {"pr_url": value}}]) if isinstance(value, str) else None
    if found is None or found.get("url") != value:
        return [("change", INVALID)]
    forge = "github" if value.startswith("https://github.com/") else "gitlab"
    return [("repo", str(found["repo"]).lower()), ("change", found["number"]), ("forge", forge)]


def _target_mode(data: Mapping[str, Any], *, required: bool) -> Optional[str]:
    """`LOCAL_TARGET` when ``data`` names a local target anywhere (``target_mode: local``, a ``branch`` or a lone
    ``base_branch``; null placeholders declare nothing), `NO_IDENTITY` for another or (``required``) no mode."""
    mode = data.get("target_mode")
    if mode == "local" or data.get("branch") is not None or data.get("base_branch") is not None:
        return LOCAL_TARGET
    return None if mode == "pr" or (mode is None and not required) else NO_IDENTITY


def _declaration_pairs(data: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """The identity a report or a round's evidence declares: ``repo`` (lowercase), ``workstream``, ``unit``,
    ``forge``, a Change by ``pr_number``, ``published_pr`` or ``pr_url`` (with that URL's Repository and forge) and
    its full ``head_sha``; each named but malformed one `INVALID`."""
    out: list[tuple[str, Any]] = [(key, _text(data[key], lower=key in ("repo", "forge")))
                                  for key in ("repo", "workstream", "unit", "forge") if data.get(key) is not None]
    pr = data.get("pr_number")
    if pr is not None:
        out.append(("change", pr if type(pr) is int and pr > 0 else INVALID))
    out += [p for key in ("published_pr", "pr_url") if data.get(key) is not None for p in _url_pairs(data[key])]
    if data.get("head_sha") is not None:
        out.append(("head", full_sha(data["head_sha"]) or INVALID))
    return out


def report_claims(meta: Any) -> Any:
    """One source: a selected report's own declarations (`_declaration_pairs`); `LOCAL_TARGET` when it names a local
    or mixed target, `INVALID` without a report or with another mode."""
    if not isinstance(meta, Mapping):
        return INVALID
    mode = _target_mode(meta, required=False)
    return mode if mode == LOCAL_TARGET else INVALID if mode is not None else _claims(_declaration_pairs(meta))


def header_claims(card: Optional[Mapping[str, Any]]) -> Any:
    """One source: a Card's trusted header (`header_declarations`): its Repository, Workstream (its board's), Unit,
    Pull Request (of that Repository) and Expected HEAD SHA; `LOCAL_TARGET` with a local branch target or an
    unpublished ``- Change:`` line, `INVALID` without a Card or with a repeated, malformed or contradicting one."""
    if card is None:
        return INVALID
    found = header_declarations(card.get("body"))
    if found["local"] is not None or found["unpublished"] is not None:
        return LOCAL_TARGET
    pr = found["pr"]
    claims = _claims([*((key, found[key]) for key in ("repo", "workstream", "unit", "head") if found[key] is not None),
                      *(() if pr is None else [("change", INVALID)] if pr is INVALID
                        else [("repo", pr[0]), ("change", pr[1])])])
    # Its own `- Repository:` line is required: its Pull Request's Repository never stands in for it.
    return INVALID if claims is INVALID or found["repo"] is None or claims.get("workstream") != card.get("workstream") \
        else claims


def card_sources(card: Optional[Mapping[str, Any]], meta: Any, *, build: bool = False) -> list[Source]:
    """A Card's two sources, each checked on its own: its trusted header (a Build's states its `SCOPE`: it is written
    before its Change and head exist; a Verify Card's every `NUMBERED` value) and its selected report ``meta`` (every
    `NUMBERED` value)."""
    return [(header_claims(card), SCOPE if build else NUMBERED), (report_claims(meta), NUMBERED)]


def round_claims(row: Mapping[str, Any], repo: str) -> Any:
    """One source: a ``spawn_verify`` row of Repository ``repo`` (the caller resolved its slug) with every identity
    its evidence declares (`_declaration_pairs`: a ``repo`` or Change URL too). Only a Pull Request round
    (``target_mode: pr`` with null ``branch`` / ``base_branch`` placeholders) names a Change: local mode, a branch or
    a lone base beside it is `LOCAL_TARGET`, another or no mode `INVALID`."""
    ev = evidence_of(row)
    mode = _target_mode(ev, required=True)
    if mode is not None:
        return LOCAL_TARGET if mode == LOCAL_TARGET else INVALID
    return _claims([("repo", repo), ("workstream", _text(row.get("workstream"))), *_declaration_pairs(ev)])


def report_meta(run: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """A Verify run's report when it is a completed explicit Verdict, else ``None``."""
    meta = parse_json_dict(run.get("metadata")) if run is not None else {}
    return meta if run is not None and run.get("outcome") == "completed" and meta.get("verdict") in _VERDICTS else None


def build_report(runs: Any) -> Optional[dict[str, Any]]:
    """A Build Card's selected report: its newest run when that run completed (``None`` otherwise: an earlier run never
    stands in for it)."""
    found = _mappings(runs)
    return parse_json_dict(found[-1].get("metadata")) if found and found[-1].get("outcome") == "completed" else None


def _complete(claims: Mapping[str, Any]) -> bool:
    repo, workstream, unit, number, head = (claims.get(k) for k in NUMBERED)
    return all(isinstance(v, str) and v.strip() for v in (repo, workstream, unit)) \
        and type(number) is int and number > 0 and full_sha(head) == head


def specialist_identity(card: Mapping[str, Any], meta: Mapping[str, Any], lane: str, target: Optional[str]
                         ) -> Optional[tuple[Any, ...]]:
    """A specialist Card's own numbered target (its trusted header's Repository, Workstream, Unit and Change:
    `header_claims`) when its result is its stamped reviewer's at its stamped head, else ``None`` (it decides
    and is decided by nothing). Built-in lanes: ``None`` (their deciders are bound by `_seen`)."""
    claims = header_claims(card) if lane.startswith("specialist:") else None
    if not isinstance(claims, dict) or meta.get("reviewer_id") != lane.split(":", 1)[1] or target is None \
            or full_sha(meta.get("head_sha")) != target or claims.get("head") != target:
        return None
    key = tuple(claims.get(k) for k in ("repo", "workstream", "unit", "change"))
    return None if any(v is None for v in key) else key


def numbered_change(sources: Sequence[Source]) -> tuple[Optional[NumberedChange], Optional[str]]:
    """``(the Change, None)`` when every source (`card_sources`, `round_claims`) states each dimension it must and
    every value any source states agrees; else ``(None, why)``: `LOCAL_TARGET` when any names a local or mixed target
    (a numbered Change is required: no publication link or other source makes it one), else `NO_IDENTITY` (missing,
    malformed or conflicting). Nothing fills one source's gap from another."""
    claims = [c for c, _ in sources]
    if any(isinstance(c, str) and c == LOCAL_TARGET for c in claims):
        return None, LOCAL_TARGET
    if not sources or not all(isinstance(c, dict) for c in claims) \
            or any(c.get(k) is None for c, needed in sources for k in needed):
        return None, NO_IDENTITY
    merged = _claims([pair for c in claims for pair in c.items()])
    if merged is INVALID or not _complete(merged):
        return None, NO_IDENTITY
    return NumberedChange(*(merged[k] for k in NUMBERED)), None
