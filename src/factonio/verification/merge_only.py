"""Merge-only Builds (Pure Core, zero I/O): the closed request, the Change-wide cap and its one-use owner grant, what
such a Card is charged, and the fresh Verify its merged head owes.

A merge-only Build integrates a moved base into a published Change on its existing Unit. It is one because the
orchestrator asked for it and the ledger admitted it, never because of its files, its commits or its Card's text.
Each delivered merge-only attempt counts for its Change, whatever became of its Card.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Collection, Iterable, Mapping, Optional, Sequence

from ..foundation.change_identity import RepoIdentity
from ..foundation.registries import KNOWN_FORGE_HOSTS
from ..foundation.validators import validate_full_sha, validate_idempotency_key, validate_workstream_slug
from ..foundation.vocabulary import MERGE_ONLY_REQUEST, scrub_public

CAP = 2
REASONS: Mapping[str, str] = {
    "semantic_conflict": "both sides changed the same behavior, so a choice of side per conflict is not enough",
    "generated_rebuild": "generated files changed on both sides and must be rebuilt",
    "formal_reproof": "the base changed code a formal proof covers, so the proof must be renewed",
    "replay_refused": "the mechanical update does not support this integration",
}
CHOICES: Mapping[str, str] = {
    "grant": "Allows exactly one more merge-only Build for this Change at this head and base. It starts nothing: the "
             "orchestrator must send the same request again. The cap stays at 2, no Retry is granted, and the merged "
             "head still needs a fresh Verify and every other landing gate.",
    "decline": "Allows no further merge-only Build for this Change at this head and base. Nothing else changes.",
}
_TOP_KEYS = frozenset({"repo", "workstream", "idempotency_key", "merge_only"})
_KEYS = frozenset({"change_id", "card_id", "expected_head_sha", "expected_base_sha", "reason"})


class MergeOnlyRefused(ValueError):
    """The request is not admitted; nothing was created or spent. ``fields`` join the refused result."""

    def __init__(self, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.fields = fields


class MergeOnlyMoved(MergeOnlyRefused):
    """The Change, its base or its head was read and is no longer the one of the request. Every other refusal may pass."""


class MergeOnlyUnavailable(MergeOnlyRefused):
    """A store or the live Change could not be read or written, so the outcome is unknown."""


# --- request -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MergeOnlyRequest:
    repo: str
    workstream: str
    idempotency_key: str
    change_id: int
    card_id: str
    head_sha: str
    base_sha: str
    reason: str


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or not value.isprintable():
        raise ValueError(f"merge_only needs {name} as a non-blank string without surrounding whitespace")
    return value


def _pin(body: Mapping[str, Any], name: str) -> str:
    try:
        return validate_full_sha(body[name], name)
    except ValueError:
        raise ValueError(f"merge_only.{name} must be a full commit SHA") from None


def parse_request(args: Mapping[str, Any]) -> MergeOnlyRequest:
    """The tool call as a `MergeOnlyRequest`; ``ValueError`` for any other shape. Nothing is coerced, and no option of an
    ordinary Build can be combined with it."""
    if set(args) != _TOP_KEYS:
        raise ValueError(f"a merge_only request takes exactly {', '.join(sorted(_TOP_KEYS))}: its Unit, title and brief "
                         "come from the Build it continues")
    body = args["merge_only"]
    if not isinstance(body, Mapping) or set(body) != _KEYS:
        raise ValueError(f"merge_only must be an object with exactly {', '.join(sorted(_KEYS))}")
    change_id, reason = body["change_id"], body["reason"]
    if type(change_id) is not int or change_id < 1:
        raise ValueError("merge_only.change_id must be a positive integer")
    if not isinstance(reason, str) or reason not in REASONS:
        raise ValueError(f"merge_only.reason must be one of {', '.join(REASONS)}")
    return MergeOnlyRequest(
        repo=_identifier(args["repo"], "repo"), workstream=validate_workstream_slug(args["workstream"]),
        idempotency_key=validate_idempotency_key(args["idempotency_key"]), change_id=change_id,
        card_id=_identifier(body["card_id"], "card_id"), head_sha=_pin(body, "expected_head_sha"),
        base_sha=_pin(body, "expected_base_sha"), reason=reason)


def key_digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def binding(change: Mapping[str, Any], req: MergeOnlyRequest) -> str:
    """What a delivery key is bound to: the mode, the canonical Change, the Workstream, the source Card, pins and reason."""
    raw = ["merge_only", dict(change), req.workstream, req.card_id, req.head_sha, req.base_sha, req.reason]
    return hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()


def change_key(repository: RepoIdentity, change_id: int) -> dict[str, Any]:
    """The Change every admission counts for, whatever board, Workstream, Unit, branch or head it was asked on."""
    default = next((host for host, forge in KNOWN_FORGE_HOSTS.items() if forge == repository.forge), "")
    return {"forge": repository.forge, "host": (repository.host or default).lower(), "repo": repository.path.lower(),
            "change_id": change_id}


# --- recorded history --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Admission:
    """One admitted merge-only Build; ``seq`` is its place in the ledger."""

    decision_id: str
    seq: int
    change: Mapping[str, Any]
    workstream: str
    unit: Optional[str]
    card_id: str
    source_card_id: str
    head_branch: str
    old_head_sha: str
    target_base_sha: str
    ordinal: int
    rigor_floor: str
    key_digest: str
    binding: str
    choice_id: Optional[str]
    reported: bool = False


def _admission(row: Mapping[str, Any]) -> Admission:
    if not row["card_id"]:
        raise ValueError("An earlier merge-only Build awaits confirmation. Wait for its Card to be checked.")
    ev = row["evidence"]
    return Admission(
        decision_id=str(row["id"]), seq=int(row["seq"]), change=ev["change"], workstream=str(row["workstream"]),
        unit=ev["unit"], card_id=str(row["card_id"]), source_card_id=ev["source_card_id"],
        head_branch=ev["head_branch"], old_head_sha=ev["old_head_sha"], target_base_sha=ev["target_base_sha"],
        ordinal=ev["count_used"], rigor_floor=ev["rigor_floor"], key_digest=ev["key_digest"], binding=ev["binding"],
        choice_id=ev["choice_id"], reported=row.get("reported", False))


def admissions(rows: Iterable[Mapping[str, Any]]) -> list[Admission]:
    """Every admission among the append-ordered ``rows``; ``ValueError`` when one cannot be read (never skipped)."""
    try:
        return [_admission(r) for r in rows if r["decision"] == "spawn_build" and r["evidence"].get("merge_only") is True]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"a recorded merge-only admission is incomplete ({exc})") from None


def of_change(found: Iterable[Admission], change: Mapping[str, Any]) -> list[Admission]:
    return [a for a in found if a.change == change]


def replayed(found: Iterable[Admission], req: MergeOnlyRequest, change: Mapping[str, Any]) -> Optional[Admission]:
    """The admission this delivery key already made, or `MergeOnlyRefused` when the key was used for another request."""
    prior = next((a for a in found if a.key_digest == key_digest(req.idempotency_key)), None)
    if prior is not None and prior.binding != binding(change, req):
        raise MergeOnlyRefused("idempotency_key was already used for a different merge-only request")
    return prior


# --- cap and owner grant -----------------------------------------------------------------------------------------


def request_terms(change: Mapping[str, Any], req: MergeOnlyRequest, *, unit: Optional[str], head_branch: str,
                  base_branch: str, prior: Sequence[Admission]) -> dict[str, Any]:
    """Everything one owner answer is bound to: the Change, its exact pins and its whole admission history. In the form
    the ledger stores (`scrub_public`), so live terms equal the recorded ones whatever a branch is called."""
    terms: dict[str, Any] = scrub_public({
        "change": dict(change), "workstream": req.workstream, "unit": unit, "source_card_id": req.card_id,
        "reason": req.reason, "head_branch": head_branch, "base_branch": base_branch, "old_head_sha": req.head_sha,
        "target_base_sha": req.base_sha, "count_used": len(prior),
        "earlier_card_ids": [a.card_id for a in prior[:CAP]], "admissions": [a.decision_id for a in prior],
        "history": [{"card_id": a.card_id, "decision_id": a.decision_id, "choice_id": a.choice_id} for a in prior]})
    return terms


def _attempt(terms: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in terms.items() if k != "reason"}


def standing_question(rows: Iterable[Mapping[str, Any]], terms: Mapping[str, Any], decision: str
                      ) -> Optional[Mapping[str, Any]]:
    """The one question already asked for these terms. Another reason or delivery key asks no second one; a newer source
    Build does, because the owner can no longer answer the question that names the older one."""
    return next((r for r in rows if r["decision"] == decision
                 and _attempt(r["evidence"]["terms"]) == _attempt(terms)), None)


def open_questions(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Newest local request per Change still backed by exactly the same admissions."""
    found = admissions(rows)
    newest: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if row["decision"] == MERGE_ONLY_REQUEST:
            newest[json.dumps(row["evidence"]["terms"]["change"], sort_keys=True)] = row
    return [q for q in newest.values() if not q.get("superseded_by")
            and [a.decision_id for a in of_change(found, q["evidence"]["terms"]["change"])]
            == q["evidence"]["terms"]["admissions"]]


def repo_name(change: Mapping[str, Any]) -> str:
    return f"{change['host']}/{change['repo']}"


def limit_context(view: Mapping[str, Any]) -> str:
    answer = view.get("option", "not answered")
    if answer == "grant":
        card = view.get("admitted_card_id")
        answer += f", used by {card}" if card else ", not used"
    return f"Question {view['id']}\n{view['why']}\nAnswer: {answer}"


def grant_problem(facts: Mapping[str, Any], digest: str, choice: Mapping[str, Any] | None,
                  terms: Mapping[str, Any], prior: Sequence[Admission]) -> Optional[str]:
    if choice is None:
        return "the owner has not answered"
    if choice["option"] != "grant":
        return "the owner declined"
    if facts["terms"] != terms or choice["digest"] != digest:
        return "the owner's grant covers another request for this head and base"
    if any(a.choice_id == choice["id"] for a in prior):
        return "the owner's grant was already used"
    return None


def merge_terms(facts: dict[str, Any]) -> dict[str, Any]:
    t = facts["terms"]
    change = f"{repo_name(t['change'])}#{t['change']['change_id']}"
    lines = [f"Change {change}, Workstream {t['workstream']}, Unit {t['unit'] or '(implicit)'}, continues Build {t['source_card_id']}.",
             f"Head {t['head_branch']} at {t['old_head_sha'][:12]}, target base {t['base_branch']} at {t['target_base_sha'][:12]}.",
             f"Reason: {REASONS[t['reason']]}.", f"{t['count_used']} merge-only Builds so far; the cap is {CAP}."]
    for n, a in enumerate(t['history'], 1):
        lines.append(f"{n}. {a['card_id']}, admitted by {a['decision_id']}" +
                     (f" on owner grant {a['choice_id']}" if a['choice_id'] else ""))
    # Keep one line per fact even if a recorded name contains a line break.
    lines = [" ".join(line.splitlines()) for line in lines]
    return {"question": f"One more merge-only Build for #{t['change']['change_id']}?", "why": "\n".join(lines),
            "blocks": change, "recommended": "decline",
            "options": [{"id": k, "label": label, "consequence": CHOICES[k]}
                        for k, label in (("grant", "Grant one more"), ("decline", "Decline"))]}


# --- integration -------------------------------------------------------------------------------------------------


def integration_problem(*, merge_base: Optional[str], head: str, base: str) -> Optional[str]:
    """Why ``base`` leaves nothing for a merge-only Build to integrate into ``head``, ``None`` with work on both sides."""
    if merge_base is None:
        return "the Change and its base share no history"
    if merge_base == base:
        return "the Change already contains the current base, so there is nothing to merge; failed CI, review threads " \
               "and findings are not merge-only work"
    if merge_base == head:
        return "the base already contains this Change's head"
    return None


def repair_cards(tasks: Iterable[Mapping[str, Any]], admitted: Collection[str]) -> list[dict[str, Any]]:
    """``tasks`` as Retry accounting reads them: without the ``admitted`` merge-only Builds from the ledger.
    Such a Build is no repair attempt, so it is never charged, never the Build an assessment or owner decision
    is about, and never evidence of a correction; Verify Cards that follow it count for the last real Build."""
    cards = list(tasks)
    # The ledger counts every admission. In the repair view the merged head still belongs
    # to the preceding ordinary Build, and later reviews must use the same numbering.
    merges = [(t["unit"], t["admission"]["number"]) for t in cards if t.get("admission") and t["id"] in admitted]
    result = [dict(t) for t in cards if str(t.get("id")) not in admitted]
    for check in result:
        if "check_report" in check:
            check["attempt_number"] -= sum(unit == check["unit"] and n <= check["attempt_number"] for unit, n in merges)
    return result


def rigor_of(evidence: Mapping[str, Any]) -> str:
    """The rigor a recorded round proves it had; anything but a plain standard round reads as ``high``."""
    return "standard" if evidence.get("rigor") == "standard" and not evidence.get("panel_id") else "high"


def _proves_rigor(evidence: Mapping[str, Any], floor: str) -> bool:
    """The strict counterpart of `rigor_of`: only a recorded panel proves ``high``, and silence proves nothing."""
    panel = evidence.get("rigor") == "high" and bool(evidence.get("panel_id"))
    return panel or (floor == "standard" and evidence.get("rigor") == "standard")


def rigor_floor(configured: str, last_round: Optional[Mapping[str, Any]], earlier: Iterable[Admission]) -> str:
    """The least rigor the merged head's Verify may have: the highest of the configured one, the Unit's last round and
    every earlier merge-only floor of the Unit."""
    levels = {configured, *(a.rigor_floor for a in earlier), *(() if last_round is None else (rigor_of(last_round),))}
    return "standard" if levels == {"standard"} else "high"


# --- freshness ---------------------------------------------------------------------------------------------------

_AGAIN = "run a fresh Verify of the merged head"


@dataclass(frozen=True)
class FreshVerify:
    """What the governing round proves about the fresh Verify that admission ``owed`` requires: the (Workstream, Unit)
    landing, the round's ledger sequence and evidence, and the heads that Unit's Builds recorded from the admission on."""

    owed: Admission
    subject: Optional[tuple[str, Optional[str]]]
    round_seq: Optional[int]
    round_evidence: Mapping[str, Any]
    merged_heads: frozenset[str]
    foreign_only: bool = False


def freshness_problem(facts: FreshVerify, live_head: Optional[str]) -> Optional[str]:
    """Why ``facts`` are not a fresh Verify of the merged head, else ``None``. Only a round of exactly ``live_head`` is one:
    patch continuity never carries it to a later head."""
    owed, subject, round_seq, round_evidence = facts.owed, facts.subject, facts.round_seq, facts.round_evidence
    reviewed = str(round_evidence.get("head_sha") or "").lower()
    why = f"the Change was given a merge-only Build ({owed.decision_id})"
    if facts.foreign_only or subject is not None and subject != (owed.workstream, owed.unit):
        return (f"{why} but the review was for another Unit; "
                f"{_AGAIN} for Unit {owed.unit or 'implicit'} of {owed.workstream}")
    if subject is None or round_seq is None:
        return f"{why} and no Verify round of its merged head is recorded; {_AGAIN}"
    if round_seq < owed.seq:
        return f"{why} after its last Verify round; an earlier pass or an identical patch does not count, {_AGAIN}"
    if not facts.merged_heads:
        return f"{why} whose merged head is not recorded yet; wait for that Build, then {_AGAIN}"
    if live_head == owed.old_head_sha or reviewed not in facts.merged_heads:
        return f"{why} and the last Verify round did not review its merged head; {_AGAIN}"
    if reviewed != live_head:
        return f"{why} and the last Verify round reviewed an earlier head; run a fresh Verify of the live head"
    if not _proves_rigor(round_evidence, owed.rigor_floor):
        return f"{why} and its last Verify round does not prove {owed.rigor_floor} rigor; {_AGAIN} at that rigor"
    return None
