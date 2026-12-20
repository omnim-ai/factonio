"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps. A round counts as completed only on its Card's newest
completed run (`settled_run`), and `pin_of` reduces the target claims of a Build or a Verify report (`header_claims`
and the run claims `retry_assessment` reads) to the one Change and revision they agree on, failing closed on any
conflict.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import normalize_card_phase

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


# --- Round targets: the completed run of a round and the one Change and revision it pinned ---------------------


def is_done(card: Mapping[str, Any]) -> bool:
    """Is the Card ``done`` (``cancelled``, ``archived`` or unfinished is not)?"""
    return str(card.get("status") or "").strip().lower() == "done"


def completed_round(build: Mapping[str, Any], runs: Any) -> bool:
    """Did the Build Card complete its round: ``done``, or ``archived`` after its newest run ``completed`` (archiving
    keeps that history)? A ``cancelled``, unfinished, or mid-run archived Build did not."""
    status = str(build.get("status") or "").strip().lower()
    listed = [r for r in (runs if isinstance(runs, (list, tuple)) else []) if isinstance(r, Mapping)]
    return status == "done" or status == "archived" and bool(listed) and listed[-1].get("outcome") == "completed"


def settled_run(card: Mapping[str, Any], runs: Any) -> Optional[Mapping[str, Any]]:
    """The run that completed ``card``'s round, the one positive rule for a Build and a Verify Card alike: its newest
    run, when that run ``completed`` and the Card is ``done`` or ``archived``. ``None`` for a cancelled, unfinished or
    mid-run archived Card, and for one whose newest run was cancelled, reclaimed or is a rerun: an older run never
    stands in for it."""
    status = str(card.get("status") or "").strip().lower()
    listed = [r for r in (runs if isinstance(runs, (list, tuple)) else []) if isinstance(r, Mapping)]
    return listed[-1] if status in ("done", "archived") and listed and listed[-1].get("outcome") == "completed" \
        else None


Pin = tuple[tuple[Any, ...], str]  # ((``pr``, repo, number) | (``local``, branch), full head SHA)
_PR_STAMP_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]*)`$")
_LOCAL_STAMP_RE = re.compile(r"^- Local branch target: `([^`\n]+)` \(base=`([^`\n]+)`, head=`([^`\n]+)`\)$")
_HEAD_STAMP_RE = re.compile(r"^- Expected HEAD SHA: `([^`\n]+)`$")
_REPO_STAMP_RE = re.compile(r"^- Repository: `([^`\n]+)`")
_STAMP_LABELS = ("- Pull Request:", "- Local branch target:", "- Expected HEAD SHA:", "- Repository:")


def full_sha(value: Any) -> Optional[str]:
    """``value`` lower-cased when it is a full SHA, else ``None``."""
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value) else None


def pr_claim(pr: Optional[Mapping[str, Any]]) -> Optional[tuple[Any, ...]]:
    return ("pr", str(pr["repo"]).casefold(), pr["number"]) if pr else None


def repo_claim(value: Any) -> Optional[tuple[Any, ...]]:
    return ("repo", value.casefold()) if isinstance(value, str) and value and value == value.strip() else None


def branch_claim(value: Any) -> Optional[tuple[Any, ...]]:
    ok = isinstance(value, str) and value and not any(c.isspace() or c == "`" for c in value)
    return ("branch", value) if ok else None


def header_claims(header: str) -> Optional[set[tuple[Any, ...]]]:
    """Every target claim of a Card's trusted ``header`` (`card_header_block`): each ``- Pull Request:``, ``- Local
    branch target:``, ``- Expected HEAD SHA:`` and ``- Repository:`` stamp, as ``pr`` / ``local`` / ``branch`` /
    ``head`` / ``repo`` claims; ``None`` when any of them is malformed."""
    out: set[Optional[tuple[Any, ...]]] = set()
    for line in (raw.strip() for raw in header.splitlines()):
        if not line.startswith(_STAMP_LABELS):
            continue
        pr, local = _PR_STAMP_RE.fullmatch(line), _LOCAL_STAMP_RE.fullmatch(line)
        head, repo = _HEAD_STAMP_RE.fullmatch(line), _REPO_STAMP_RE.match(line)
        if pr:
            out |= {("pr", pr[1].casefold(), int(pr[2])), repo_claim(pr[1])}
        elif local:
            out |= {("local",), branch_claim(local[1]), ("head", full_sha(local[3])) if full_sha(local[3]) else None}
        elif head:
            out.add(("head", full_sha(head[1])) if full_sha(head[1]) else None)
        else:
            out.add(repo_claim(repo[1]) if repo else None)
    return None if None in out else {k for k in out if k is not None}


def pin_of(claims: Optional[set[tuple[Any, ...]]], repo: Optional[str]) -> Optional[Pin]:
    """The one Change and revision ``claims`` name together, in Repository ``repo``: exactly one PR (and no local
    target) or exactly one local branch, exactly one head, every repository claim ``repo``; else ``None``."""
    expected = repo_claim(repo)
    if claims is None or expected is None:
        return None
    kinds: dict[str, set[tuple[Any, ...]]] = {}
    for claim in claims:
        kinds.setdefault(claim[0], set()).add(claim)
    prs, branches, heads = kinds.get("pr", set()), kinds.get("branch", set()), kinds.get("head", set())
    repos = {c[1] for c in kinds.get("repo", set()) | prs}
    if repos - {expected[1]} or len(heads) != 1 or len(branches) > 1:
        return None
    head = next(iter(heads))[1]
    if prs:
        return (next(iter(prs)), head) if len(prs) == 1 and "local" not in kinds else None
    return ((("local", next(iter(branches))[1])), head) if branches else None


def same_change(a: Pin, b: Pin) -> bool:
    """Do two Build rounds' pins name one Change: the same PR, or local continuation (two local branches)?"""
    return a[0] == b[0] if a[0][0] == "pr" else b[0][0] == "local"
