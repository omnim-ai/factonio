"""Rerunning one specialist reviewer (Pure Core, zero I/O): what a request must say, whether the round's inputs are still
the ones it reviewed, and whether its Unit has a Retry left for it (`retry_charges` counts them).

`verification.rounds` owns the attempts themselves (`rerun_refusal`, `build_rerun_evidence`). Here:

- **Request** (`parse_request`): strict types, no caller-supplied actor, never coerced.
- **Inputs** (`pins_problem`, `reviewer_problem`, `build_problem`): a replacement reads exactly what the round
  read, or a full Verify is due. `offer_problem` checks what a confirmed offer named.
- **Allowance** (`rerun_availability`, `rerun_allowance`): the last Retry may be spent once. A fresh limit follows only a
  Build the owner's decision already allowed, and a one-Build decision buys no rerun.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple, Optional

from ..config.config.specialists import ID_RE
from ..foundation.validators import (
    require_clean_str, validate_branch_field, validate_change_id, validate_decision_id, validate_idempotency_key,
    validate_unit_slug, validate_workstream_slug,
)
from ..foundation.vocabulary import SENSITIVE_TEXT_RE, WITHHELD_SENSITIVE
from .panel import summarize_unit_retries
from .retry_assessment import decision_effect, early_wait, parse_retry_decision_stamp, repeat_reason
from .rounds import MAX_RERUN_WHY_CHARS, RoundCard, RoundRecord, RoundSubject, subject_rounds

Row = Mapping[str, Any]
FULL_VERIFY = "run a fresh full Verify"


# --- Request -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RerunRequest:
    """One request as every surface makes it. ``unit`` ``None``: the one Unit reviewed on the target, or the implicit
    Unit when an offer is confirmed. ``why`` is the public reason; ``why_sha256`` tells reasons apart that read the same
    once their sensitive text is withheld."""

    repo: str
    workstream: str
    unit: Optional[str]
    change_id: int | str
    reviewer_id: str
    round_id: str
    expected_attempt: int
    why: str
    why_sha256: str
    idempotency_key: Optional[str]

    def terms(self, unit: Optional[str], slug: str) -> dict[str, Any]:
        """What an idempotency key is bound to besides the public reason and the origin, for the resolved ``unit``."""
        return {"repo": slug, "workstream": self.workstream, "unit": unit, "change_id": self.change_id,
                "reviewer_id": self.reviewer_id, "round_id": self.round_id, "expected_attempt": self.expected_attempt,
                "why_sha256": self.why_sha256}


REQUEST_FIELDS = ("repo", "workstream", "unit", "change_id", "reviewer_id", "round_id", "expected_attempt", "why",
                  "idempotency_key")


def _change_id(value: Any) -> int | str:
    if isinstance(value, str):
        return validate_branch_field(value, "change_id")
    return validate_change_id(value)


def _why(value: Any) -> tuple[str, str]:
    """``(why, why_sha256)``: the reason as every reader may show it (a secret, URL or host path in it is never recorded)
    and the digest of the trimmed reason as given. The digest only ever enters the one-way request fingerprint."""
    require_clean_str(value, "why", non_empty=True)
    text = str(value).strip()
    if len(text) > MAX_RERUN_WHY_CHARS:
        raise ValueError(f"why must be 1 to {MAX_RERUN_WHY_CHARS} characters long")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return SENSITIVE_TEXT_RE.sub(WITHHELD_SENSITIVE, text)[:MAX_RERUN_WHY_CHARS], digest


def parse_request(args: Mapping[str, Any]) -> RerunRequest:
    """The whole request; ``ValueError`` on an unknown, missing or mistyped field (nothing is coerced)."""
    unknown = sorted(str(k) for k in args if k not in REQUEST_FIELDS)
    if unknown:
        raise ValueError(f"a specialist rerun takes only {', '.join(REQUEST_FIELDS)}; {len(unknown)} other field(s) given")
    require_clean_str(args.get("repo"), "repo", non_empty=True)
    reviewer, attempt = args.get("reviewer_id"), args.get("expected_attempt")
    if not isinstance(reviewer, str) or ID_RE.fullmatch(reviewer) is None:
        raise ValueError("reviewer_id must be a specialist reviewer id")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("expected_attempt must be a positive integer")
    unit, key = args.get("unit"), args.get("idempotency_key")
    why, why_sha256 = _why(args.get("why"))
    return RerunRequest(
        repo=str(args["repo"]).strip(), workstream=validate_workstream_slug(args.get("workstream")),
        unit=None if unit is None else validate_unit_slug(unit), change_id=_change_id(args.get("change_id")),
        reviewer_id=reviewer, round_id=validate_decision_id(args.get("round_id"), "round_id"), expected_attempt=attempt,
        why=why, why_sha256=why_sha256, idempotency_key=None if key is None else validate_idempotency_key(key))


# --- Unchanged inputs --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RerunPins:
    """What decides what a reviewer reads: the exact head and base, the commits its diff compares, the required policy
    revision and the digest of each document. The recorded and the live side use the same coordinates."""

    head_sha: Optional[str]
    base_branch: Optional[str]
    base_commit: Optional[str]
    diff_base_sha: Optional[str]
    policy_revision: Optional[str]
    inputs: Mapping[str, Optional[str]]


_PIN_LABELS = (("head_sha", "head"), ("base_branch", "base branch"), ("base_commit", "base commit"),
               ("diff_base_sha", "diff base commit"), ("policy_revision", "required policy revision"))


def pins_problem(recorded: RerunPins, live: RerunPins) -> Optional[str]:
    """Why a replacement would not review what the round reviewed, ``None`` when every pin is proven unchanged."""
    if not recorded.head_sha or not recorded.base_branch or not (recorded.base_commit or recorded.diff_base_sha) \
            or not recorded.inputs.get("specification"):
        return f"this Verify round did not record every input a rerun must prove unchanged; {FULL_VERIFY}"
    for field, label in _PIN_LABELS:
        before, now = getattr(recorded, field), getattr(live, field)
        if before != now:
            return f"the {label} is {now or 'none'} now, not the reviewed {before or 'none'}; {FULL_VERIFY}"
    if None in recorded.inputs.values() or dict(recorded.inputs) != dict(live.inputs):
        return f"the Specification or approved Design is not provably the one this round reviewed; {FULL_VERIFY}"
    return None


def recorded_pins_of(row: Row, binding: Row) -> RerunPins:
    """The pins the round ``row`` (`rounds.round_binding` ``binding``) recorded; an input it did not record is absent."""
    pins = row["evidence"].get("review_pins")
    inputs = pins.get("inputs") if isinstance(pins, Mapping) else None
    return RerunPins(**{k: binding[k] for k, _ in _PIN_LABELS}, inputs=inputs if isinstance(inputs, Mapping) else {})


_OFFER_LABELS = (("unit", "Unit"), *(p for p in _PIN_LABELS if p[0] in ("head_sha", "base_branch", "policy_revision")))


def offer_problem(offered: Optional[Row], binding: Row) -> Optional[str]:
    """Which pin of the offer a caller confirmed (``{unit, head_sha, base_branch, policy_revision}``; ``None``: a surface
    that names only the round) is not exactly the round's own; ``None`` as a Unit names the implicit one only."""
    wrong = [] if offered is None else [label for field, label in _OFFER_LABELS if offered[field] != binding[field]]
    return f"the confirmed {', '.join(wrong)} is not what Verify round {binding['round_id']} recorded; read its status " \
           "again" if wrong else None


def build_problem(unit_builds: Sequence[Row], binding: Row) -> Optional[str]:
    """Why the Unit's Builds (oldest first) retire the round: one after the reviewed Build, or one still at work, is about
    to move its head."""
    builds = [b for b in unit_builds
              if str(b["id"]) == binding["parent"] or b.get("status") not in ("archived", "cancelled")]
    if builds and (binding["parent"] not in (None, str(builds[-1]["id"]))
                   or builds[-1].get("status") not in ("done", "archived", "cancelled")):
        return f"Build Card {builds[-1]['id']} follows this Verify round; run a fresh full Verify once it is done"
    return None


def deleted_build_problem(parent: str) -> str:
    return f"Build Card {parent}, which this Verify round reviewed, no longer exists; {FULL_VERIFY}"


_MODEL_FIELDS = ("provider", "model", "reasoning_effort")


def reviewer_problem(recorded: Row, current: Optional[Row]) -> Optional[str]:
    """Why the current policy's reviewer is not the rostered one: ``{role, brief_sha256, model_selection, model}`` with
    the resolved model. A display name or another reviewer's edit never matters."""
    if current is None:
        return f"the reviewer is no longer in the Repository's policy; {FULL_VERIFY}"
    model, now = recorded.get("model"), current["model"]
    if not isinstance(model, Mapping):
        return f"this Verify round did not record the reviewer's model; {FULL_VERIFY}"
    for what, same in (("role", recorded.get("role") == current["role"]),
                       ("brief", recorded.get("brief_sha256") == current["brief_sha256"]),
                       ("model selection", recorded.get("model_selection") == current["model_selection"]),
                       ("model settings", all(model.get(k) == now.get(k) for k in _MODEL_FIELDS))):
        if not same:
            return f"the reviewer's {what} changed since this Verify round; {FULL_VERIFY}"
    return None


def live_replacement(rounds: Sequence[RoundRecord], subject: RoundSubject, head_sha: Optional[str],
                     reruns: Mapping[str, Optional[str]], cards: Mapping[str, RoundCard]) -> Optional[str]:
    """Why a full Verify of ``subject`` at ``head_sha`` must wait: a specialist rerun (``reruns``: its Card -> the round
    it belongs to) of a round there is still active, so the round can neither be returned nor replaced."""
    here = {r.decision_id for r in subject_rounds(rounds, subject)
            if not r.superseded and head_sha is not None and str(r.evidence.get("head_sha") or "").lower() == head_sha.lower()}
    busy = sorted(card for card, round_id in reruns.items() if round_id in here and card in cards and cards[card].live)
    return None if not busy else (f"specialist rerun Card {', '.join(busy)} of round {reruns[busy[0]]} on this target is "
                                  "active; let it finish, then run Verify again")


# --- Allowance ---------------------------------------------------------------------------------------------------------


class RerunAllowance(NamedTuple):
    """May one more rerun of the Unit be admitted? ``epoch``: the owner decision whose fresh limit it spends (``None``:
    the first one), ``used``: the Retries that limit has spent before this one. Refused, ``awaiting`` names what the
    Unit waits for; ``assess`` leaves that to the Retry-limit assessment flow."""

    allowed: bool
    reason: str = ""
    epoch: Optional[str] = None
    awaiting: Optional[str] = None
    assess: bool = False
    used: int = 0


def rerun_allowance(builds: Sequence[Row], runs: Any, max_retries: Optional[int], decision: Optional[Row], *,
                    entry: Optional[Row], amendment_done: bool, mode: Any,
                    epoch_used: Optional[int]) -> RerunAllowance:
    """The Unit's allowance over its Build Cards ``builds`` (oldest first), its `unit_retries` ``entry`` and its governing
    Retry-limit ``decision``; ``epoch_used`` is `epoch_charges` of that decision (``None``: unknown,
    so nothing is left)."""
    if epoch_used is None:
        return RerunAllowance(False, "the Retries specialist reruns spent cannot be read", awaiting="none")
    if type(max_retries) is not int or max_retries < 1:
        return RerunAllowance(False, f"max_retries {max_retries!r} is not a positive integer", awaiting="none")
    effect = None if decision is None else decision_effect(mode, decision["choice"])
    stamped = [] if decision is None else [b for b in builds if parse_retry_decision_stamp(b.get("body")) == decision["id"]]
    newest_stamped = bool(stamped) and stamped[-1] is builds[-1]
    used, epoch = (entry or {}).get("retries") or 0, None
    if decision is not None and effect in ("amendment", "directed_build"):
        if effect == "amendment" and not amendment_done:
            return RerunAllowance(False, f"the owner's decision {decision['id']} waits for its amendment", awaiting="amendment")
        if not newest_stamped:
            return RerunAllowance(False, f"the fresh limit of the owner's decision {decision['id']} starts with the Build it "
                                         "allows, not with a specialist rerun", awaiting="none")
        fresh = summarize_unit_retries(stamped, runs, max_retries=max_retries, implicit_unit=True)["by_unit"].values()
        used, epoch = sum(e["retries"] for e in fresh) + epoch_used, str(decision["id"])
    if used < max_retries:
        return RerunAllowance(True, epoch=epoch, used=used)
    reason = f"Retry budget exhausted: {used} of {max_retries} retries used"
    if decision is None or newest_stamped:
        return RerunAllowance(False, reason, assess=True)
    return RerunAllowance(False, f"{reason}, and the owner's decision {decision['id']} allows no specialist rerun",
                          awaiting="none")


class RerunAvailability(NamedTuple):
    """The Unit's `RerunAllowance` with the repeated blockers it waits on; ``refusal``: why no rerun may start now."""

    allowance: RerunAllowance
    repeats: list[str]
    refusal: Optional[str]


def rerun_availability(tasks: Sequence[Row], unit: Optional[str], builds: Sequence[Row], runs: Any,
                       max_retries: Optional[int], decision: Optional[Row], *, entry: Optional[Row], amendment_done: bool,
                       mode: Any, epoch_used: Optional[int]) -> RerunAvailability:
    """`rerun_allowance` over the Workstream's Cards ``tasks``, and the repeated blockers an assessment already recorded
    (`early_wait`; a rerun confirms none anew), whose reason comes first."""
    allowance = rerun_allowance(builds, runs, max_retries, decision, entry=entry, amendment_done=amendment_done, mode=mode,
                                epoch_used=epoch_used)
    repeats = early_wait(tasks, unit, str(builds[-1]["id"]), decision, []) if builds else []
    return RerunAvailability(allowance, repeats, repeat_reason(repeats) or (None if allowance.allowed else allowance.reason))
