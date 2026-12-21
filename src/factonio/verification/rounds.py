"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.

The Cards a recorded Verify round names (`round_card_entries`, read by Retry eligibility and pause) and the one
numbered Change a Retry's evidence must name (`numbered_change`): every source on its own (the request's registered
Repository, forge and host, `_scope`; the round, `round_claims`; each Card's trusted header, `header_claims`, read with
its cardinality by `header_declarations`; each selected report, `report_claims`) states the values it must
(`card_sources`), and all of them agree on one Repository, Workstream, Unit, Pull Request number and full head. A
missing, repeated, malformed or conflicting declaration binds nothing (no source fills another's gap), and a local or
mixed target never binds. `binder` binds one report to its recorded round, Build and roster: the one rule for Retry
reasons and specialist status. `numbered_header` is the Build header's stamps at its numbered handoff.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..config.config.specialists import parse_roster
from ..foundation.validators import FULL_SHA_LOWER_PATTERN, FULL_SHA_RE
from ..foundation.vocabulary import normalize_card_phase
from .land_gate import specialist_result_valid
from .panel import classify_phase_from_card, local_target_from_body, parse_json_dict, parse_unit_slug
from .panel_parts.stamps import (
    BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, REPO_LINE_RE, card_header_block, parse_specialist_stamp,
)

Card = Mapping[str, Any]
PRIOR_SOURCES_LABEL = "- Prior finding sources:"
PRIOR_FINDINGS_LABEL = "- Prior findings:"
FINDING_KINDS = ("code", "scenario", "verification")
SEVERITIES = ("blocking", "non-blocking")
FINDING_ID_PATTERN = r"[td]_[A-Za-z0-9_]+#[1-9][0-9]*"
_PRIOR_STAMP_RE = re.compile(rf"`({FINDING_ID_PATTERN})`=({'|'.join(FINDING_KINDS)})/({'|'.join(SEVERITIES)})")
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


def prior_findings_stamp(entries: Sequence[Mapping[str, Any]]) -> str:
    """The Card header stamp the Verify handoff gate reads: every listed id with its kind and severity, or
    ``none``."""
    tokens = " ".join(f"`{e['id']}`={e['kind']}/{e['severity']}" for e in entries)
    return f"{PRIOR_FINDINGS_LABEL} {tokens or 'none'}\n"


def parse_prior_findings_stamp(body: Any) -> Optional[dict[str, tuple[str, str]]]:
    """``{finding id: (kind, severity)}`` from the Card header's one ``- Prior findings:`` stamp (``{}`` for
    ``none``); ``None`` without a stamp. A repeated or malformed stamp raises ``ValueError`` (the gate fails
    closed)."""
    stamps = [line.strip() for line in card_header_block(body).splitlines()
              if line.strip().startswith(PRIOR_FINDINGS_LABEL)]
    if not stamps:
        return None
    rest = stamps[0][len(PRIOR_FINDINGS_LABEL):].strip()
    found = _PRIOR_STAMP_RE.findall(rest)
    if len(stamps) > 1 or (rest != "none" and (not found or " ".join(f"`{i}`={k}/{s}" for i, k, s in found) != rest)) \
            or len({i for i, _, _ in found}) != len(found):
        raise ValueError("the Card's Prior findings stamp is malformed")
    return {i: (k, s) for i, k, s in found}


def parse_prior_sources_stamp(body: Any) -> Optional[dict[str, tuple[Optional[str], Optional[str]]]]:
    """The Card header's `prior_sources_stamp` (`parse_prior_sources`): ``None`` without one."""
    return parse_prior_sources(card_header_block(body))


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


FINDING_STATUSES = ("fixed", "open")


def card_prior_stamps(card: Mapping[str, Any]) -> tuple[Any, Any]:
    """A Card's trusted ``(Prior findings, Prior finding sources)`` stamps as parsed (``None`` without one, `INVALID`
    when repeated or malformed)."""
    def read(parse: Callable[[Any], Any]) -> Any:
        try:
            return parse(card.get("body"))
        except ValueError:
            return INVALID
    return read(parse_prior_findings_stamp), read(parse_prior_sources_stamp)


def prior_stamp_contract(entries: Optional[Sequence[Mapping[str, Any]]]) -> tuple[str, tuple[Any, Any]]:
    """``(header lines, parsed stamps)`` for a Verify / specialist Card listing prior ``entries`` (each ``id``,
    ``kind``, ``severity``, ``head_sha`` and its ``source`` ``run_id``; ``None``: no prior stamps): the
    `prior_findings_stamp` and `prior_sources_stamp` lines, and the `card_prior_stamps` its generated body must read
    back as before any Card exists. The one generator of both stamps."""
    if entries is None:
        return "", (None, None)
    sources = {e["id"]: (e["source"].get("run_id"), e["head_sha"]) for e in entries}
    lines = prior_findings_stamp(entries) + prior_sources_stamp(sources)
    return lines, ({e["id"]: (e["kind"], e["severity"]) for e in entries}, parse_prior_sources(prior_sources_stamp(sources)))


def bound_prior_status(stamps: tuple[Any, Any], meta: Any, finding_id: str, stamp: tuple[str, str],
                       source: tuple[Any, Any], change: Any, origin: Any) -> Optional[str]:
    """The per-id status (``open`` / ``fixed``) a later report validly records for ``finding_id``, else ``None``: the
    report is bound to the same numbered Change as the finding's own (``change`` and ``origin``, each at its own
    head), its Card's trusted ``stamps`` (`card_prior_stamps`) list exactly this id as ``stamp`` (kind, severity)
    read from ``source`` (its run id and head), and the report records it once with a known status and non-blank
    evidence. A missing, malformed, ``none``, other-id or stale stamp supports nothing. The one per-id status rule of
    specialist status (`findings_ledger`) and the prior-open Retry reason (`retry_assessment`)."""
    prior, sources = stamps
    if change is None or origin is None or tuple(change)[:4] != tuple(origin)[:4] or not isinstance(prior, dict) \
            or not isinstance(sources, dict) or prior.get(finding_id) != stamp or sources.get(finding_id) != source:
        return None
    return valid_prior_status(meta, finding_id)


def valid_prior_status(meta: Any, finding_id: str) -> Optional[str]:
    """The one ``prior_findings`` status (``fixed`` / ``open``) report ``meta`` records for ``finding_id`` with
    non-blank evidence, else ``None``: a missing, repeated, unknown or unevidenced claim is no status (no vote)."""
    mine = [i for i in _mappings(meta.get("prior_findings")) if i.get("id") == finding_id] \
        if isinstance(meta, Mapping) else []
    one = mine[0] if len(mine) == 1 else {}
    return str(one["status"]) if one.get("status") in FINDING_STATUSES and not _blank(one.get("evidence")) else None


def card_target_head(body: Any) -> Optional[str]:
    """The full head SHA a Verify Card was created to verify: its header's ``- Local branch target:`` head, else its
    one ``- Expected HEAD SHA:`` stamp; missing, malformed or conflicting stamps -> ``None``."""
    local = local_target_from_body(body)
    if local is not None:
        return full_sha(local["head_sha"])
    values = {line.strip()[len(_EXPECTED_HEAD_LABEL):].strip() for line in card_header_block(body).splitlines()
              if line.strip().startswith(_EXPECTED_HEAD_LABEL)}
    value = values.pop() if len(values) == 1 else ""
    return full_sha(value[1:-1]) if value[:1] == value[-1:] == "`" else None


# --- The numbered Change a Retry's evidence names ----------------------------------------------------------------

ROUND_DECISION = "spawn_verify"
# The built-in lane of a Verify Card's own phase (`classify_phase_from_card`).
LANE_OF_PHASE = {"verify-code": "code", "verify-behavior": "behavior"}
# The target stamps of a Verify / specialist Card's trusted header (landing's `specialist_gate` reads them too; each
# caller keeps its own cardinality rules).
WORKSTREAM_LINE_RE = re.compile(r"^- Workstream: `([^`\n]+)`$", re.MULTILINE)
PR_LINE_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]*)`$", re.MULTILINE)
HEAD_LINE_RE = re.compile(r"^- Expected HEAD SHA: `(" + FULL_SHA_LOWER_PATTERN + r")`$", re.MULTILINE)
# Every key a round may record a lane's Card under (canonical first, then legacy ones): all must name the same Card.
_ROUND_LANES = (("code", CODE_TASK_KEYS), ("behavior", (*BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")))
CONFLICT = "conflict"  # the lane of a Card whose round names that lane's Card by keys that disagree
_VERDICTS = ("pass", "reject", "inconclusive")
# Exactly one Change URL: a GitHub pull request (``/pull/``, an ``owner/repo`` path) or a GitLab merge request
# (``/-/merge_requests/``) on its lowercase host (optionally ``:port``), the forge's default host or a self-hosted one.
_EXPECTED_HEAD_LABEL = "- Expected HEAD SHA:"
_CHANGE_URL_RE = re.compile(r"https://(?P<host>[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[1-9][0-9]{0,4})?)/"
                            r"(?P<path>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+?)/(?:(?P<pull>pull)|-/merge_requests)/"
                            r"(?P<number>[1-9][0-9]{0,17})")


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


def numbered_header(body: Any, repo: str, number: int, head: str) -> Optional[str]:
    """``body`` with its trusted header stating Change ``repo#number`` at full ``head`` (the numbered Build handoff,
    `orchestrator.build.stamp_build_target`): unchanged when it already states exactly these, ``None`` (nothing to
    write) when it states another, a repeated or malformed one, or a local target, or has no header. Every other line
    is kept."""
    found, sha = header_declarations(body), full_sha(head)
    header = card_header_block(body) if isinstance(body, str) and "\r" not in body else ""
    want = {"pr": (repo.lower(), number), "head": sha}
    if not header or sha is None or type(number) is not int or number < 1 \
            or found["local"] is not None or found["unpublished"] is not None \
            or any(found[k] not in (None, v) for k, v in want.items()):
        return None
    stamps = "".join(line for key, line in (("pr", f"- Pull Request: `{repo}#{number}`\n"),
                                            ("head", f"- Expected HEAD SHA: `{sha}`\n")) if found[key] is None)
    kept = header.rstrip("\n")
    stamped = f"{kept}\n{stamps.rstrip(chr(10))}{header[len(kept):]}{str(body)[len(header):]}" if stamps else body
    return stamped if all(header_declarations(stamped)[k] == v for k, v in want.items()) else None


_HANDOFF_DIMENSIONS = ("repo", "workstream", "unit", "change", "head", "forge", "host")


def build_handoff_conflict(card: Mapping[str, Any], report: Any, want: Mapping[str, Any]) -> Optional[str]:
    """The first dimension in which Build ``card``'s trusted header (its Unit stamp, Repository, Pull Request and
    Expected HEAD SHA) or its selected ``report`` (`build_report`) names another target than the numbered handoff
    ``want`` (``repo`` lowercase with its ``aliases``, ``workstream``, ``unit``, ``change``, ``head`` and the
    registered ``forge`` and effective ``host`` a Change URL must name, ``None`` or absent: not known yet; ``unit``
    ``None``: a Verify naming no Unit), else ``None`` (also for a Card that is no Build). A
    Build of another Unit than the one named conflicts, and so does a repeated or malformed Repository, Pull Request
    or Expected HEAD SHA stamp (its numbered handoff could never be stamped or bound); a value it does not state is no
    claim here, nor a malformed report value (Retry binding refuses those itself)."""
    body = card.get("body")
    if classify_phase_from_card(card) != "build":
        return None
    if want["unit"] is not None and parse_unit_slug(body) != want["unit"]:
        return "unit"
    found = header_declarations(body)
    invalid = next((dim for dim, key in (("repo", "repo"), ("change", "pr"), ("head", "head")) if found[key] is INVALID),
                   None)
    if invalid is not None:
        return invalid
    pairs = [*((("repo", found["pr"][0]), ("change", found["pr"][1])) if isinstance(found["pr"], tuple) else ()),
             *((dim, found[key]) for dim, key in (("repo", "repo"), ("head", "head")) if isinstance(found[key], str)),
             *(_declaration_pairs(report) if isinstance(report, Mapping) else ())]
    for dim, value in pairs:
        claimed = want["repo"] if dim == "repo" and value in want["aliases"] else value
        if dim in _HANDOFF_DIMENSIONS and claimed is not INVALID and want.get(dim) is not None \
                and claimed != want[dim]:
            return dim
    return None


# One rule binds every piece of Retry evidence to one numbered Change (`numbered_change`): each source states every
# value it must itself (`card_sources`, `round_claims`: all of `NUMBERED`; the request its `SCOPE`), and every value
# any source states agrees. A local or mixed target anywhere is never a numbered Change (`LOCAL_TARGET`).
NUMBERED = ("repo", "workstream", "unit", "change", "head")
SCOPE = ("repo", "workstream", "unit", "forge", "host")
LOCAL_TARGET, NO_IDENTITY, UNBOUND, UNRECORDED = "local_target", "identity", "unbound", "unrecorded"
Source = tuple[Any, Sequence[str]]  # (one source's claims, the dimensions it must state itself)


class NumberedChange(NamedTuple):
    """Repository (lowercase), Workstream, Unit, Change number and full head every source of a binding states."""

    repo: str
    workstream: str
    unit: str
    number: int
    head: str


Binding = tuple[Optional[NumberedChange], Optional[str]]


Names = Optional[Mapping[str, str]]  # lowercase registered unambiguous alias -> the Repository's full name


def _claims(pairs: Sequence[tuple[str, Any]], names: Names = None) -> Any:
    """``{dimension: value}`` of one source's ``(dimension, value)`` declarations (``None``: not declared), each
    Repository named by an alias in ``names`` read as its full name first; `INVALID` when one is `INVALID` or two of
    the same dimension differ."""
    out: dict[str, Any] = {}
    for dim, value in pairs:
        if dim == "repo" and isinstance(value, str) and names:
            value = names.get(value, value)
        if value is INVALID or out.setdefault(dim, value) != value:
            return INVALID
    return out


def _text(value: Any, *, lower: bool = False) -> Any:
    """A declared name: a non-blank string without NUL (``lower``: lowercased), else `INVALID`."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return INVALID
    return value.lower() if lower else value


def _url_pairs(value: Any) -> list[tuple[str, Any]]:
    """A Change URL's Repository (lowercase), number, forge and host; `INVALID` unless it is exactly one."""
    found = _CHANGE_URL_RE.fullmatch(value) if isinstance(value, str) else None
    if found is None or (found["pull"] is not None and found["path"].count("/") != 1):
        return [("change", INVALID)]
    return [("repo", found["path"].lower()), ("change", int(found["number"])),
            ("forge", "github" if found["pull"] is not None else "gitlab"), ("host", found["host"])]


def _target_mode(data: Mapping[str, Any], *, required: bool) -> Optional[str]:
    """`LOCAL_TARGET` when ``data`` names a local target anywhere (``target_mode: local``, a ``branch`` or a lone
    ``base_branch``; null placeholders declare nothing), `NO_IDENTITY` for another or (``required``) no mode."""
    mode = data.get("target_mode")
    if mode == "local" or data.get("branch") is not None or data.get("base_branch") is not None:
        return LOCAL_TARGET
    return None if mode == "pr" or (mode is None and not required) else NO_IDENTITY


# Every key a report or round may number its Change by (`foundation.ports`: ``change_id`` a positive int on numbered
# forges); each one stated must name the same Change.
CHANGE_NUMBER_KEYS = ("pr_number", "change_id", "mr_number")


def _declaration_pairs(data: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """The identity a report or a round's evidence declares: ``repo``, ``forge`` and ``host`` (lowercase),
    ``workstream``, ``unit``, a Change by `CHANGE_NUMBER_KEYS`, ``published_pr`` or ``pr_url`` (with that URL's
    Repository, forge and host) and its full ``head_sha``; each named but malformed one `INVALID`."""
    out: list[tuple[str, Any]] = [(key, _text(data[key], lower=key in ("repo", "forge", "host")))
                                  for key in ("repo", "workstream", "unit", "forge", "host") if data.get(key) is not None]
    out += [("change", n if type(n) is int and n > 0 else INVALID)
            for n in (data.get(key) for key in CHANGE_NUMBER_KEYS) if n is not None]
    out += [p for key in ("published_pr", "pr_url") if data.get(key) is not None for p in _url_pairs(data[key])]
    if data.get("head_sha") is not None:
        out.append(("head", full_sha(data["head_sha"]) or INVALID))
    return out


def report_claims(meta: Any, names: Names = None) -> Any:
    """One source: a selected report's own declarations (`_declaration_pairs`, `_claims` with ``names``);
    `LOCAL_TARGET` when it names a local or mixed target, `INVALID` without a report or with another mode."""
    if not isinstance(meta, Mapping):
        return INVALID
    mode = _target_mode(meta, required=False)
    return mode if mode == LOCAL_TARGET else INVALID if mode is not None else _claims(_declaration_pairs(meta), names)


def header_claims(card: Optional[Mapping[str, Any]], names: Names = None) -> Any:
    """One source: a Card's trusted header (`header_declarations`, `_claims` with ``names``): its Repository,
    Workstream (its board's), Unit, Pull Request (of that Repository) and Expected HEAD SHA; `LOCAL_TARGET` with a local branch target or an
    unpublished ``- Change:`` line, `INVALID` without a Card or with a repeated, malformed or contradicting one."""
    if card is None:
        return INVALID
    found = header_declarations(card.get("body"))
    if found["local"] is not None or found["unpublished"] is not None:
        return LOCAL_TARGET
    pr = found["pr"]
    claims = _claims([*((key, found[key]) for key in ("repo", "workstream", "unit", "head") if found[key] is not None),
                      *(() if pr is None else [("change", INVALID)] if pr is INVALID
                        else [("repo", pr[0]), ("change", pr[1])])], names)
    # Its own `- Repository:` line is required: its Pull Request's Repository never stands in for it.
    return INVALID if claims is INVALID or found["repo"] is None or claims.get("workstream") != card.get("workstream") \
        else claims


def card_sources(card: Optional[Mapping[str, Any]], meta: Any, names: Names = None) -> list[Source]:
    """A Card's two sources, each checked on its own for every `NUMBERED` value: its trusted header (a Build's stamped
    at its numbered handoff, `numbered_header`: a legacy one without them binds nothing) and its selected report."""
    return [(header_claims(card, names), NUMBERED), (report_claims(meta, names), NUMBERED)]


def round_claims(row: Mapping[str, Any], repo: str, names: Names = None) -> Any:
    """One source: a ``spawn_verify`` row of Repository ``repo`` (the caller resolved its slug) with every identity
    its evidence declares (`_declaration_pairs`: a ``repo`` or Change URL too; `_claims` with ``names``). Only a Pull Request round
    (``target_mode: pr`` with null ``branch`` / ``base_branch`` placeholders) names a Change: local mode, a branch or
    a lone base beside it is `LOCAL_TARGET`, another or no mode `INVALID`."""
    ev = evidence_of(row)
    mode = _target_mode(ev, required=True)
    if mode is not None:
        return LOCAL_TARGET if mode == LOCAL_TARGET else INVALID
    return _claims([("repo", repo), ("workstream", _text(row.get("workstream"))), *_declaration_pairs(ev)], names)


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


def numbered_change(sources: Sequence[Source]) -> Binding:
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


def votes_with(binding: Binding, origin: Binding) -> bool:
    """May a report `binder` (``origin=True``) binds as ``binding`` decide a built-in finding whose own report it binds
    as ``origin``? One bound to the same numbered Change; for a local target's finding, one the binder checked as
    fully (its round, Build and run) on a local target too; for a legacy finding no recorded round lists
    (`UNRECORDED`), any (the legacy rules); for a recorded finding bound to nothing (incomplete or invalid evidence, a
    Build header missing its stamps), none: that gap never selects an unvalidated status voter."""
    if origin[0] is not None:
        return binding[0] is not None and tuple(binding[0])[:4] == tuple(origin[0])[:4]
    return origin[1] == UNRECORDED or (origin[1] == LOCAL_TARGET and binding[1] == LOCAL_TARGET)


# --- Binding a report to its recorded round (`binder`) -----------------------------------------------------------


class Evidence(NamedTuple):
    """What a Retry decision reads, gathered by the shell: the Workstream's Cards (board order) and runs, its
    ``spawn_verify`` rows in Trail append order, the registry entry (``slug``, full ``repo``, resolved ``forge`` and
    effective ``host``, ``aliases``: the slug when it resolves to no other entry) and the request's Workstream and
    Unit."""

    tasks: Sequence[Any]
    runs: Mapping[str, Any]
    rounds: Sequence[Any]
    repo: Mapping[str, Any]
    workstream: Any
    unit: Optional[str]


def round_cards(row: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """``(card id, lane)`` of every Card a ``spawn_verify`` row recorded (`round_card_entries`): ``code`` /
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


def _blank(value: Any) -> bool:
    return not isinstance(value, str) or not value.strip()


def _listed(meta: Mapping[str, Any], ordinal: int, specialist: bool) -> bool:
    """Finding ``ordinal`` of a ``reject`` report's own ``findings``: a built-in finding object recording its ``kind``
    and ``severity`` explicitly beside a non-blank ``rule`` or ``issue`` (an empty or legacy object is no finding), or
    a specialist's non-blank text beside a non-blank reason (the `land_gate` result shape)."""
    found = meta["findings"] if isinstance(meta.get("findings"), list) else []
    if meta.get("verdict") != "reject" or not 0 < ordinal <= len(found):
        return False
    item = found[ordinal - 1]
    if not specialist:
        return isinstance(item, Mapping) and item.get("kind") in FINDING_KINDS and item.get("severity") in SEVERITIES \
            and not (_blank(item.get("rule")) and _blank(item.get("issue")))
    return specialist_text(meta, ordinal)


def specialist_text(meta: Mapping[str, Any], ordinal: int) -> bool:
    """Is finding ``ordinal`` of specialist report ``meta`` non-blank text beside a non-blank reason, every finding
    text (the `land_gate` result shape)? A report recording any finding as a structure is malformed: no finding of it
    is evidence (`_listed`), nor a correction the ledger owes (`findings_ledger`: optional advice)."""
    found = meta["findings"] if isinstance(meta.get("findings"), list) else []
    return 0 < ordinal <= len(found) and not _blank(meta.get("reason")) \
        and all(isinstance(f, str) for f in found) and not _blank(found[ordinal - 1])


def _roster(row: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """A round's recorded specialist roster when `config.specialists.parse_roster` accepts it (the integer schema 1, a
    64-hex ``policy_revision``, ``null`` only without a required reviewer, well-formed reviewers with unique ids) and
    each Card id appears once in it, else ``None``: an unsupported or malformed roster neither clears a correction
    nor authorizes a Retry."""
    roster = evidence_of(row).get("specialists")
    parsed = parse_roster(roster) if isinstance(roster, Mapping) else None
    cards = [str(r["card_id"]) for r in parsed["reviewers"] if r.get("card_id")] if parsed else []
    return parsed if parsed is not None and len(set(cards)) == len(cards) else None


def _specialist_result(card: Mapping[str, Any], entry: Any, roster: Optional[Mapping[str, Any]],
                       meta: Mapping[str, Any], head: str, required: bool) -> bool:
    """Is ``meta`` rostered reviewer ``entry``'s own completed result at ``head`` from a Card stamped for it (stamp,
    role, policy revision, brief, reviewer, verdict, reason, findings: `land_gate.specialist_result_valid`), in an
    unambiguous roster (`_roster`), the reviewer ``required`` there (else either role)?"""
    role = entry.get("role") if isinstance(entry, Mapping) else None
    return roster is not None and role in (("required",) if required else ("required", "advisory")) \
        and specialist_result_valid(entry, parse_specialist_stamp(card.get("body")), meta, role=role,
                                    policy_revision=roster.get("policy_revision"), head_sha=head)


def _scope(repo: Mapping[str, Any], workstream: Any, unit: Optional[str]) -> Source:
    """The request's own source: the registered Repository with its resolved forge and effective host (a Change URL
    on another forge or host never names it), the requested Workstream and Unit (an implicit Unit is no identity)."""
    forge, host = repo.get("forge"), repo.get("host")
    return {"repo": str(repo["repo"]).lower(), "workstream": workstream, "unit": unit,
            "forge": forge if isinstance(forge, str) and forge.strip() else None,
            "host": host if isinstance(host, str) and host.strip() else None}, SCOPE


def _linked(card: Mapping[str, Any], build: str, cards: Mapping[str, Mapping[str, Any]], builds: set[str]) -> bool:
    """The board agrees: ``card``'s parents include ``build`` and are otherwise known Cards that are no Build."""
    parents = {str(p) for p in card.get("parents") or ()}
    return build in parents and all(p in cards and p not in builds for p in parents - {build})


def run_of(runs: Mapping[str, Any], card_id: Any, run_id: Any) -> Optional[Mapping[str, Any]]:
    """Run ``run_id`` of Card ``card_id`` as recorded on the board (``None``: unknown)."""
    return next((r for r in _mappings(runs.get(str(card_id))) if run_id is not None and str(r.get("id")) == str(run_id)),
                None)


def _newest(runs: Mapping[str, Any], card_id: Any, run: Optional[Mapping[str, Any]]) -> bool:
    """``run`` is the Card's newest recorded run: a later run, whatever its outcome, supersedes it."""
    found = _mappings(runs.get(str(card_id)))
    return run is not None and bool(found) and found[-1].get("id") is not None and found[-1].get("id") == run.get("id")


def binder(ev: Evidence) -> Callable[..., Binding]:
    """``bound(card_id, lane, run, ordinal=0, *, origin=False, required=True)``: ``(the numbered Change, None)`` when
    ``run`` of the Card is a report of the round that verified the Unit's newest Build (``origin``: any Build of the
    Unit) on one numbered Change, else ``(None, why)`` (`LOCAL_TARGET`, `NO_IDENTITY`, `UNBOUND`, or `UNRECORDED`
    when no recorded round of any Repository lists the Card: a legacy Card that predates them). The one binding
    rule of Retry reasons (`retry_assessment.retry_eligibility`) and specialist status (`findings_ledger`).

    The round is the one ``spawn_verify`` row of this Repository listing the Card once (`round_cards`), the newest
    recorded for its Build (``origin``: any, a re-Verify of the same Build keeps an earlier round's finding), in the
    lane (``lane`` ``None``: the specialist roster, `_specialist_result`, a
    ``required`` reviewer's); the Card is ``done``, linked to that Build and no other (`_linked`), and ``run`` is its
    newest run, holding finding ``ordinal`` (``0``: none named). The request scope (`_scope`), the round, the Build's
    header and its report, and the Card's header and ``run`` each state the same Repository, Workstream, Unit, Change
    and full head on their own (`numbered_change`)."""
    tasks = [t for t in _mappings(ev.tasks) if t.get("id") is not None]
    unit_ids = [str(b["id"]) for b in board_order([t for t in tasks if parse_unit_slug(t.get("body")) == ev.unit
                                                   and classify_phase_from_card(t) == "build"])]
    cards = {str(t["id"]): t for t in tasks}
    builds = {cid for cid, t in cards.items() if classify_phase_from_card(t) == "build"}
    recorded = [r for r in _mappings(ev.rounds) if r.get("decision") == ROUND_DECISION]
    listed = {cid for r in recorded for cid, _ in round_cards(r)}
    rows = [r for r in recorded if r.get("repo_slug") == ev.repo["slug"]]
    scope, name = _scope(ev.repo, ev.workstream, ev.unit), str(ev.repo["repo"]).lower()
    # A registered unambiguous alias (the slug) names the Repository in every declaration of every source, before
    # any two declarations of one source are compared; any other value is kept and must agree.
    names = {a.lower(): name for a in ev.repo.get("aliases") or () if isinstance(a, str) and a.strip()}

    def bound(card_id: str, lane: Optional[str], run: Optional[Mapping[str, Any]], ordinal: int = 0, *,
              origin: bool = False, required: bool = True) -> Binding:
        found = [(n, row, how) for n, row in enumerate(rows) for cid, how in round_cards(row) if cid == card_id]
        card, meta = cards.get(str(card_id)), report_meta(run)
        if card_id not in listed:
            return None, UNRECORDED
        if not unit_ids or card is None or meta is None or len(found) != 1 or not _newest(ev.runs, card_id, run):
            return None, UNBOUND
        n, row, how = found[0]
        build = str(row.get("card_id") or "")
        if (build not in unit_ids if origin else build != unit_ids[-1]
                or any(str(r.get("card_id") or "") == build for r in rows[n + 1:])) \
                or str(card.get("status") or "").strip().lower() != "done" or not _linked(card, build, cards, builds) \
                or (ordinal and not _listed(meta, ordinal, lane is None)) or (lane is not None and how != lane) \
                or (isinstance(how, str) and LANE_OF_PHASE.get(classify_phase_from_card(card)) != how):
            return None, UNBOUND  # another lane's Card never explains this one's refusal (no `LOCAL_TARGET`)
        change, why = numbered_change([scope, (round_claims(row, name, names), NUMBERED),
                                       *card_sources(cards[build], build_report(ev.runs.get(build)), names),
                                       *card_sources(card, meta, names)])
        if change is None:
            return None, why or NO_IDENTITY
        ok = lane is not None or _specialist_result(card, how, _roster(row), meta, change.head, required)
        return (change, None) if ok else (None, UNBOUND)
    return bound
