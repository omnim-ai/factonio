"""Whether the owner dismissed one rejected review round (pure, zero I/O): the one decision the `/v2` projections and
`POST /v2/inbox/{item_id}/rejection` share (#639).

A dismissal is bound to a canonical target: Workstream, Unit, registered Repository, typed Change, full head, rejection
kind and the governing round with its exact failing set (Cards with the runs that decided them and their Verdicts; for
specialists also every required attempt once one was replaced). A fresh rejection is another target, so it asks again;
one whose deciding run is unknown has no target, so no dismissal hides it. `resolve` applies it after
everything that already settles a rejection (closure, supersession, an unconfirmed or closed Change, a pending Retry):
only an otherwise actionable rejection can be dismissed or restored. It moves the prompt, never a gate: countersigning,
publishing and landing read none of this.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import quote

from ..foundation.vocabulary import DECIDING_RUNS, HOLDOUT_REDACTED
from ..metrics.workstream_summary import change_lifecycle, norm_phase
from ..metrics.workstream_summary.core import unit_slug
from ..trail.rejection_dismissals import ACTOR, DECISIONS, DISMISS_DECISION, PHASE
from ..verification.decision_host import Terms, intent_digest, terms_digest
from ..verification.panel import verdict_bucket
from . import actions, taxonomy
from .served import served_text
from .workstream_units import WorkstreamFacts

SCHEMA_VERSION = 1
AUDIENCE = "dashboard"  # the only surface whose owner input this choice accepts (`verification.decision_host`)
COUNTERSIGN_KINDS: Mapping[str, str] = {"review_rejection": "countersign",
                                        "specialist_rejection": "countersign_specialists"}
LABELS: Mapping[str, str] = {"dismiss": "Don't accept this round", "undo": "Undo dismissal"}
CONSEQUENCES: Mapping[str, str] = {
    "dismiss": "Dismissal only removes this from Needs you. It does not accept the round, unlock landing or start a "
               "Retry.",
    "undo": "Returns this round to Needs you and restores Countersign. It does not accept the round, unlock landing or "
            "start a Retry.",
}
NOT_ACCEPTED = "Not accepted. Landing remains blocked."
DISMISSED_REASON = "You dismissed this round. Undo the dismissal to countersign it."
_PHASE_LABELS: Mapping[str, str] = dict(taxonomy.CARD_PHASES_LABELS)
_VERDICT_WORDS: Mapping[str, str] = {"reject": "Rejected", "inconclusive": "Inconclusive", "pass": "Passed"}
_BINDING_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
Row = Mapping[str, Any]


def is_binding(value: Any) -> bool:
    """Whether ``value`` has the shape of a served ``version`` or ``intent`` (opaque and URL-safe)."""
    return isinstance(value, str) and _BINDING_RE.fullmatch(value) is not None


# --- what one rejection is (its target and its displayed terms) ----------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Rejection:
    target: Mapping[str, Any]
    review: str  # the review's served name
    round_index: Optional[int]
    failures: Sequence[tuple[str, Optional[str]]]  # each failing check, lane or reviewer with its Verdict, and its Card


def _decided(card: Row, facts: WorkstreamFacts) -> dict[str, Any]:
    """A failing Card with the run that decided it: a rerun of the same Card is a fresh result."""
    return {"card_id": str(card.get("id")), "run_id": _run_id(card.get("id"), facts), "verdict": card.get("verdict")}


def _run_id(card_id: Any, facts: WorkstreamFacts) -> Any:
    runs = facts.runs.get(str(card_id)) or ()
    return runs[-1].get("id") if runs else None


def _failure(name: Any, verdict: Any, card_id: Any, roots: Sequence[str]) -> tuple[str, str]:
    word = _VERDICT_WORDS.get(str(verdict), taxonomy.humanize(str(verdict or "no verdict")))
    return f"{_text(name, roots)} · {word}", _text(card_id, roots)


def _text(value: Any, roots: Sequence[str]) -> str:
    """One served line; a withheld value reads as the redaction marker, never as absent."""
    return served_text(str(value), roots=roots) or HOLDOUT_REDACTED


def _checks(unit: Row, sign: Row, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]]) -> Optional[_Rejection]:
    """The built-in checks' rejection its ``countersign`` action pins; ``None`` when a pinned Card is not here or the
    run that decided a failing one is unknown."""
    pins, by_id = sign["pins"], {str(c.get("id")): c for c in unit["cards"]}
    panel = pins.get("panel_id")
    lanes = [c for c in unit["cards"] if panel is not None and c.get("panel_id") == panel]
    if any(cid not in by_id for cid in pins["verify_card_ids"]) or (panel is not None and not lanes):
        return None
    failing = [by_id[cid] for cid in pins["verify_card_ids"]]
    against = [c for c in lanes if verdict_bucket(c.get("verdict")) in ("reject", "inconclusive")]
    if any(_run_id(c.get("id"), facts) is None for c in (*failing, *against)):
        return None
    ids = {str(c.get("id")) for c in (*failing, *lanes)}
    index = max((i for i, rnd in enumerate(rounds, 1) if any(str(c.get("id")) in ids for c in rnd)), default=None)
    names = {str(c.get("id")): _PHASE_LABELS.get(str(norm_phase(c)), "Check") for c in (*failing, *lanes)}
    failures: list[tuple[str, Optional[str]]] = [
        _failure(names[str(c.get("id"))], c.get("verdict"), c.get("id"), facts.host_roots) for c in failing]
    failures += [_failure(f"{names[str(c.get('id'))]} ({c.get('panel_vendor') or 'panel lane'})", c.get("verdict"),
                          c.get("id"), facts.host_roots) for c in against]
    review = f"AI review panel {_text(panel, facts.host_roots)}" if panel is not None else \
        " and ".join(sorted(set(names.values())))
    failures = failures or [(f"{review} · Inconclusive", None)]  # every lane passed, yet the panel did not (one vendor)
    return _Rejection({"round": {
        "cards": sorted((_decided(c, facts) for c in failing), key=lambda c: c["card_id"]), "panel_id": panel,
        "lanes": sorted((_decided(c, facts) for c in lanes), key=lambda c: c["card_id"])}}, review, index, failures)


def _specialists(unit: Row, sign: Row, facts: WorkstreamFacts) -> Optional[_Rejection]:
    """The required specialist reviewers' rejection its ``countersign_specialists`` action pins, by the roster round
    that decided it; ``None`` when that round, a failing reviewer's row or the run that decided it is missing. The
    round and its Cards may belong to any Workstream, so the runs come from the review's own evidence."""
    review = (facts.specialist_reviews.get(str(unit["key"])) or {}).get("review") or {}
    round_, failing = review.get("round") or {}, set(sign["pins"]["specialist_reviewer_ids"])
    generation = sign["pins"].get("specialist_generation")  # absent before any required replacement, as in the pins
    runs = review.get(DECIDING_RUNS) or {}
    rows = sorted((r for r in review.get("reviewers") or () if r.get("id") in failing), key=lambda r: str(r["id"]))
    if not round_.get("id") or {r["id"] for r in rows} != failing or not failing <= runs.keys():
        return None
    return _Rejection({"round": {
        "id": str(round_["id"]), "base_branch": sign["pins"].get("base_branch"),
        "policy_revision": sign["pins"]["policy_revision"], **({} if generation is None else {"generation": generation}),
        "reviewers": [{"id": r["id"], "card_id": r.get("card_id"),
                       "run_id": runs[r["id"]], "verdict": r.get("verdict") or r.get("state")} for r in rows]}},
        "Required specialist reviews", round_.get("index"),
        [_failure(r.get("name") or r["id"], r.get("verdict") or r.get("state"), r.get("card_id"), facts.host_roots)
         for r in rows])


def _review(rejection: _Rejection) -> str:
    """The review and its round in one line; it tells one Unit's rejections apart."""
    return rejection.review + ("" if rejection.round_index is None else f" · Round {rejection.round_index}")


def _terms(unit: Row, rejection: _Rejection, target: Row, notice: Optional[str], roots: Sequence[str]) -> str:
    """The plain-text review terms the owner confirms: the scope, the round and every failure."""
    cid = target["change_id"]
    slugs = ", ".join(target["unit_stamps"])
    title = _text(unit.get("title") or unit["key"], roots)
    return "\n".join([
        f"Repository: {_text(target['repo'], roots)}", f"Workstream: {_text(target['workstream'], roots)}",
        f"Unit: {title}" + (f" ({_text(slugs, roots)})" if slugs else ""),
        f"Change: #{cid}" if type(cid) is int else f"Branch: {_text(cid, roots)}",
        f"Revision: {target['head_sha']}",
        f"Review: {_review(rejection)}",
        "Failures:", *("- " + " · ".join(filter(None, f)) for f in rejection.failures), *([notice] if notice else [])])


# --- the owner's standing choice on it -----------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Standing:
    """What the Trail says of one target: its active ``dismissal`` row, its newest transition and how many it has."""

    dismissal: Optional[Row] = None
    last_id: Optional[str] = None
    count: int = 0


def standings(rows: Sequence[Row]) -> dict[str, Standing]:
    """Each target's `Standing` from one Workstream's rows in append order. Only a row this feature writes counts
    (actor, phase, schema, surface); one that does not follow its target's previous transition proves nothing, so it
    leaves the rejection asking. A row naming no target affects no other review. Age never matters."""
    out: dict[str, Standing] = {}
    for row in rows:
        ev = row.get("evidence")
        sha = ev.get("target_sha256") if isinstance(ev, Mapping) else None
        if not isinstance(ev, Mapping) or not isinstance(sha, str) or row.get("actor") != ACTOR \
                or row.get("phase") != PHASE:
            continue
        was = out.get(sha, Standing())
        follows = ev.get("schema_version") == SCHEMA_VERSION and ev.get("surface") == AUDIENCE \
            and ev.get("predecessor_id") == was.last_id and _stamp(row) is not None
        dismisses = follows and was.dismissal is None and row.get("decision") == DISMISS_DECISION
        out[sha] = Standing(row if dismisses else None, str(row.get("id")), was.count + 1)
    return out


def _stamp(row: Row) -> Optional[str]:
    """``23 Dec 2026, 11:32 UTC`` of a Trail row, else ``None``."""
    try:
        at = datetime.fromisoformat(str(row.get("ts")))
    except ValueError:
        return None
    return None if at.tzinfo is None else f"{at.astimezone(timezone.utc):%-d %b %Y, %H:%M} UTC"


def choice_of(*, enabled: bool, lifecycle: str, closed: bool, dismissed: bool) -> Optional[str]:
    """The choice open on a current rejection: none once its Workstream or Change settles or its state is unconfirmed
    or a Retry is pending (its Countersign is not ``enabled``), else ``undo`` when dismissed, else ``dismiss``."""
    if closed or lifecycle != "open" or not enabled:
        return None
    return "undo" if dismissed else "dismiss"


def _fact(unit: Row, kind: str, sign: Row, facts: WorkstreamFacts, rounds: Sequence[Sequence[Row]],
          known: Mapping[str, Standing], closed: bool) -> Optional[dict[str, Any]]:
    """One rejection's plain-JSON decision (kept in the view's attention facts), or ``None`` when its evidence cannot
    identify it (it then stays as it is, without a choice)."""
    found = _checks(unit, sign, facts, rounds) if kind == "review_rejection" else _specialists(unit, sign, facts)
    if found is None:
        return None
    pins = sign["pins"]
    target = {"schema_version": SCHEMA_VERSION, "kind": kind, "workstream": facts.workstream, "unit": str(unit["key"]),
              "unit_stamps": sorted({s for c in unit["cards"] if (s := unit_slug(c))}), "repo": pins["repo"],
              "change_id": pins["change_id"], "head_sha": pins["expected_head_sha"], **found.target}
    sha = terms_digest(target)
    was = known.get(sha, Standing())
    notice = None if was.dismissal is None else f"Dismissed by owner · {_stamp(was.dismissal)}"
    choice = choice_of(enabled=sign["enabled"], lifecycle=change_lifecycle(unit, facts.meta.get("change_gates")),
                       closed=closed, dismissed=was.dismissal is not None)
    terms = _terms(unit, found, target, notice, facts.host_roots)
    return {"choice": choice, "notice": notice, "review": _review(found), "failing": "; ".join(what for what, _ in found.failures), "terms": terms, "generation": was.count, "target": target,
            "target_sha256": sha, "predecessor_id": was.last_id,
            "dismissal_id": None if was.dismissal is None else str(was.dismissal["id"]),
            "version": terms_digest({"target": sha, "choice": choice, "terms": terms, "predecessor": was.last_id})}


Resolved = tuple[list[dict[str, Any]], dict[str, dict[str, dict[str, Any]]]]


def resolve(units: Sequence[Row], facts: WorkstreamFacts, rounds: Sequence[Sequence[Sequence[Row]]], closed: bool
            ) -> Resolved:
    """``(units, {raw Unit key: {rejection kind: decision}})``: each Unit row with the Countersign of a dismissed
    rejection disabled for display, its pins kept, so counts, items and detail follow one decision. A Countersign a
    Retry already disabled keeps that reason."""
    known, out, found = standings(facts.dismissals), list[dict[str, Any]](), dict[str, dict[str, dict[str, Any]]]()
    for unit, rnds in zip(units, rounds, strict=True):
        row = dict(unit)
        for kind, sign_kind in COUNTERSIGN_KINDS.items():
            review = row if kind == "review_rejection" else row.get("specialist_review") or {}
            sign = next((a for a in review.get("actions", ()) if a["kind"] == sign_kind), None)
            fact = None if sign is None else _fact(row, kind, sign, facts, rnds, known, closed)
            if sign is None or fact is None:
                continue
            found.setdefault(str(unit["key"]), {})[kind] = fact
            fact["dismissed"] = fact["notice"] is not None and sign["enabled"]  # a pending Retry wins
            if fact["dismissed"]:
                held = [{**a, "enabled": False, "disabled_reason": DISMISSED_REASON} if a is sign else a
                        for a in review["actions"]]
                row = {**row, "actions": held} if review is row else \
                    {**row, "specialist_review": {**review, "actions": held}}
        out.append(row)
    return out, found


# --- the served choice and its confirmation ------------------------------------------------------------------------


def intent_of(item_id: str, fact: Row) -> str:
    """The binding of exactly ``fact``'s choice on its displayed terms (never a credential)."""
    return intent_digest(Terms(item_id, fact["generation"], fact["version"], str(fact["choice"]), {}, AUDIENCE))


def served_choice(item_id: str, fact: Row) -> Optional[dict[str, Any]]:
    """The item's ``rejection_choice``: the review link, the terms and the Dashboard-only action; ``None`` without a
    current choice. It is served apart from ``actions[]``, so no other surface can dispatch it."""
    choice, version = fact["choice"], fact["version"]
    if choice is None:
        return None
    act = actions.action(DECISIONS[choice], LABELS[choice], CONSEQUENCES[choice], f"/v2/inbox/{item_id}/rejection",
                         pins={"workstream": fact["target"]["workstream"], "choice": choice, "version": version,
                               "intent": intent_of(item_id, fact)})
    return {"review_path": f"/factonio?rejection={quote(item_id, safe='')}&version={quote(version, safe='')}",
            "review": fact["review"], "terms": fact["terms"], "action": {**act, "accepts_idempotency_key": True}}


def matches(item_id: str, fact: Row, request: Row) -> bool:
    """Whether ``request`` (its pins) confirms exactly the choice now served for this item."""
    return fact["choice"] is not None and all(request[k] == v for k, v in (
        ("workstream", fact["target"]["workstream"]), ("choice", fact["choice"]), ("version", fact["version"]),
        ("intent", intent_of(item_id, fact))))


def evidence_of(item_id: str, fact: Row) -> dict[str, Any]:
    """The evidence a confirmed ``fact`` records: the exact review, its predecessor and the confirmed terms."""
    target = fact["target"]
    return {"schema_version": SCHEMA_VERSION, "surface": AUDIENCE, "item_id": item_id, "unit": target["unit"],
            "head_sha": target["head_sha"], "target": target, "target_sha256": fact["target_sha256"],
            "terms": fact["terms"], "version": fact["version"], "intent": intent_of(item_id, fact),
            "predecessor_id": fact["predecessor_id"],
            **({"dismissal_id": fact["dismissal_id"]} if fact["choice"] == "undo" else {})}
