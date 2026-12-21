"""Pure Core: rebase-only maintenance of one tracked, open, unstacked Change (zero I/O).

A rebase-only update cleanly replays a Change's own linear commits onto the current tip of its existing base without
a new Build, so it spends no Retry and touches no assessment, allowance or owner decision. Everything it may change is
decided here from facts the shells gathered: the strict request, the Build it binds to, the push destination, whether
the outgoing history is exactly the planned one and the one send history (`resolve_sends`) that authorization
(`repos.rebase_only`), resume (`verification.pause`) and landing (`repos.publish_verify`) all decide on. A conflict,
or anything unprovable, refuses and grants nothing: the work can only proceed as an ordinary budgeted Retry. No
Verdict ever carries across an update: after a confirmed rebase-only send, landing and resume need a Verify round
started after it (`round_refusal`) at exactly the resolved head, and an uncertain history requires reconciliation.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.validators import (
    is_full_sha, safe_card_id, validate_full_sha, validate_positive_int, validate_workstream_slug,
)
from ..foundation.vocabulary import scrub_public

REBASE_DECISION = "rebase_change"
LEGACY_DECISION = "restack_change"
VERIFY_ROUND_DECISION = "spawn_verify"
SPAWN_BUILD_DECISION = "spawn_build"
# Every row the send history reads, in one Decision Trail append order (`resolve_sends`).
HISTORY_DECISIONS = (LEGACY_DECISION, REBASE_DECISION, VERIFY_ROUND_DECISION, SPAWN_BUILD_DECISION)
# The results a ``rebase_change`` row is recorded with: ``PENDING_RESULT`` just before the push (an attempt whose
# outcome may never be confirmed), then one outcome of that attempt: ``SENT_RESULT`` once the Change reads back the
# new head (fresh Verify required) or ``NOT_SENT_RESULT`` for a push Git reports rejected and the Change does not show.
SENT_RESULT = "reverify_required"
PENDING_RESULT = "send_attempted"
NOT_SENT_RESULT = "not_sent"
_RESULTS = (PENDING_RESULT, SENT_RESULT, NOT_SENT_RESULT)
REQUIRED_FIELDS = ("repo", "change_id", "workstream", "impl_card_id", "expected_head_sha")
OPTIONAL_FIELDS = ("rebase_only", "expected_base_sha", "dry_run", "card_id")
MODE_ONLY_FIELDS = ("impl_card_id", "expected_head_sha", "expected_base_sha")
# Evidence fields naming one transition of a Change; with its ``occurrence`` (how many attempts of that very
# transition were recorded before it) they derive the provenance id of a ``rebase_change`` row (`provenance_id`).
_TRANSITION_KEYS = ("repo", "change_id", "unit", "build_card_id", "old_head_sha", "new_head_sha")
_LINK_KEYS = (*_TRANSITION_KEYS, "occurrence")
# Evidence keys of every ``restack_change`` row Factonio's restack writer records (`repos.restack`); with the writer's
# ``receipt`` nonce they derive that row's id (`legacy_receipt_id`), which no same-named note has.
LEGACY_EVIDENCE_KEYS = ("change_id", "head_branch", "old_head_sha", "new_head_sha", "target_base", "rebase_mode",
                        "verdict_continuous", "reverify_required", "pushed", "retargeted", "dry_run")
LEGACY_LINK_KEYS = (*LEGACY_EVIDENCE_KEYS, "receipt")
NO_HEAD = "its handoff records no full head SHA"
CONFLICT_GUIDANCE = ("nothing was sent. Rebase-only updates replay cleanly or not at all: resolve it in an ordinary "
                     "Build Retry, which spends a Retry under the usual limit, assessment and owner rules")


class RebaseRequest(NamedTuple):
    repo: str
    change_id: int
    workstream: str
    impl_card_id: str
    expected_head_sha: str
    expected_base_sha: Optional[str]
    dry_run: bool
    card_id: Optional[str]


def rebase_only_requested(args: Mapping[str, Any]) -> bool:
    """Whether a `factonio_restack_change` call asks for the rebase-only mode. ``rebase_only`` must be a JSON boolean;
    conflict ``resolutions`` are refused in every mode, and outside the mode its own fields are refused, so neither can
    fall through to a legacy restack write."""
    flag = args.get("rebase_only", False)
    if not isinstance(flag, bool):
        raise ValueError("rebase_only must be a boolean (true or false)")
    if "resolutions" in args:
        raise ValueError("resolutions is not accepted: a conflict is resolved only in an ordinary Build Retry; "
                         "nothing was restacked")
    if not flag:
        stray = sorted(k for k in MODE_ONLY_FIELDS if k in args)
        if stray:
            raise ValueError(f"{', '.join(stray)} only apply with rebase_only: true; nothing was restacked")
    return flag


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or "\0" in value:
        raise ValueError(f"{field} must be a non-blank string without surrounding whitespace")
    return value


def _card_id(value: Any, field: str) -> str:
    card = safe_card_id(value)
    if card is None:
        raise ValueError(f"{field} must be a Kanban Card id")
    return card


def parse_request(args: Mapping[str, Any]) -> RebaseRequest:
    """The strict rebase-only request (`rebase_only_requested` true): every required identifier and no unknown or
    legacy restack option (batch, old/new base, retarget, push, alternate heads, patches or conflict choices).
    ``ValueError`` names the first problem; nothing is coerced."""
    unknown = sorted(set(args) - set(REQUIRED_FIELDS) - set(OPTIONAL_FIELDS))
    if unknown:
        raise ValueError(f"rebase_only does not accept {', '.join(unknown)}; nothing was restacked")
    missing = [k for k in REQUIRED_FIELDS if args.get(k) is None]
    if missing:
        raise ValueError(f"rebase_only requires {', '.join(missing)}")
    dry_run = args.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    base, card = args.get("expected_base_sha"), args.get("card_id")
    return RebaseRequest(
        repo=_text(args["repo"], "repo"), change_id=validate_positive_int(args["change_id"], "change_id"),
        workstream=validate_workstream_slug(args["workstream"]),
        impl_card_id=_card_id(args["impl_card_id"], "impl_card_id"),
        expected_head_sha=validate_full_sha(args["expected_head_sha"], "expected_head_sha"),
        expected_base_sha=None if base is None else validate_full_sha(base, "expected_base_sha"),
        dry_run=dry_run, card_id=None if card is None else _card_id(card, "card_id"))


def bind_build(unit_builds: Sequence[Mapping[str, Any]], impl_card_id: str, unit: Optional[str]) -> Optional[str]:
    """Why ``impl_card_id`` cannot carry a rebase-only update (``None`` when it can): it must be the newest Build Card
    of its Unit (``unit_builds`` oldest first) and ``done``; a superseding Build, queued or running, is the one
    that owns the Change now."""
    label = f"Unit `{unit}`" if unit else "the implicit Unit"
    if not unit_builds:
        return f"{label} has no Build Card"
    newest = unit_builds[-1]
    if str(newest.get("id")) != impl_card_id:
        return (f"Build Card {impl_card_id} is not the newest Build of {label} (newest: {newest.get('id')}); "
                "only the newest done Build's Change can be rebased")
    if newest.get("status") != "done":
        return f"Build Card {impl_card_id} is {newest.get('status')}, not done; only a finished Build can be rebased"
    return None


def _lower(value: Any) -> Optional[str]:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _identity_refusal(handoff: Mapping[str, Any], repos: frozenset[str], change_urls: frozenset[str],
                      change_id: int) -> Optional[str]:
    """Why the handoff's Change number, repository and Change URLs do not all name Change ``change_id`` of the
    registered repository (spelled ``repos``) on its forge host (``change_urls``: that Change's canonical web URLs,
    lowercase), ``None`` when every one present agrees. A Change URL must be exactly a canonical one (case aside: no
    trailing slash, suffix or other host), and the handoff itself must bind the forge host: a repository spelling
    alone names no host, so at least one Change URL is required (never recovered from elsewhere)."""
    number = handoff["pr_number"]
    if isinstance(number, bool) or not isinstance(number, int) or number != change_id:
        shown = f"#{number}" if isinstance(number, int) and not isinstance(number, bool) else repr(number)
        return f"the Build recorded Change {shown}, not #{change_id}"
    if "repo" in handoff and _lower(handoff.get("repo")) not in repos:
        return "its handoff names no repository or another one"
    hosted = False
    for key in ("published_pr", "pr_url"):
        if key in handoff:
            if _lower(handoff[key]) not in change_urls:
                return f"its handoff's {key} is not exactly Change #{change_id} of this repository on its forge host"
            hosted = True
    return None if hosted else ("its handoff identifies no forge host (no published_pr or pr_url naming this "
                                "Change); an older run or a publication never supplies one")


def recorded_change(handoff: Optional[Mapping[str, Any]], *, repos: frozenset[str], change_urls: frozenset[str],
                    change_id: int, local_stamp: bool, projected: tuple[Any, Any] = (None, None)
                    ) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(error, recorded head, recorded branch)`` of the newest done Build's own newest handoff (``None``: recorded
    but unreadable, ``{}``: nothing recorded) for Change ``change_id``. Only a handoff that itself names this numbered
    Change in this Repository on its forge host (`_identity_refusal`), with a full head, is eligible: an older run is
    never consulted, every identity field it carries must agree, and a Build that delivered a local branch
    (``local_stamp``, or no Change number) is never eligible, even when a later publication matches it exactly.
    ``projected`` (``(repo, number)`` resume and Verify read the Build's target as, `pause.build_target`) must name the
    same Change: sources that disagree refuse, so no consumer ever falls back to another Change."""
    if handoff is None:
        return "its newest handoff cannot be read (not a JSON object); an older run is never used", None, None
    if not handoff:
        return "its newest completed run handed off nothing; an older run is never used", None, None
    if local_stamp or handoff.get("pr_number") is None:
        return ("it delivered a local branch or no numbered Change; a later publication never makes a local Build "
                "eligible, so update it through an ordinary Build Retry"), None, None
    error = _identity_refusal(handoff, repos, change_urls, change_id)
    if error is not None:
        return error, None, None
    if _lower(projected[0]) not in repos or projected[1] != change_id:
        return (f"its Card reads as Change {projected[0]}#{projected[1]} to resume and Verify, not #{change_id}; "
                "the sources disagree"), None, None
    branch = handoff.get("branch")
    if branch is not None and (not isinstance(branch, str) or not branch.strip()):
        return "its handoff's branch is not a branch name", None, None
    if not is_full_sha(handoff.get("head_sha")):
        return NO_HEAD, None, None
    return None, str(handoff["head_sha"]).lower(), branch


def _stored(value: Any) -> Any:
    """``value`` as the Decision Trail stores it (`scrub_public`: a valid branch or Unit name can read ``[redacted]``)."""
    return scrub_public(json.loads(json.dumps(value, default=str)))


def _fields(evidence: Mapping[str, Any], keys: Sequence[str] = _LINK_KEYS) -> str:
    return json.dumps(_stored({k: evidence.get(k) for k in keys}), sort_keys=True)


def provenance_id(workstream: Any, evidence: Mapping[str, Any], result: str = SENT_RESULT) -> str:
    """The Decision Trail row id Factonio gives the ``rebase_change`` row it records with ``result`` for ``evidence``
    in ``workstream``: derived from the occurrence of the transition it proves (`_LINK_KEYS`) in its stored form, so
    it reads back unchanged however the Trail scrubs text, and an older same-named note (a random id) never matches."""
    link = {"decision": REBASE_DECISION, "workstream": _stored(workstream), "result": result,
            "link": _fields(evidence)}
    digest = hashlib.sha256(json.dumps(link, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"d_{digest[:12]}"


def is_factonio_row(row: Mapping[str, Any]) -> bool:
    """Whether a ``rebase_change`` row is one Factonio recorded (`provenance_id`): an attempt or one's outcome."""
    evidence, result = row.get("evidence"), row.get("result")
    return (row.get("decision") == REBASE_DECISION and result in _RESULTS
            and isinstance(evidence, Mapping) and row.get("id") == provenance_id(row.get("workstream"), evidence, result))


def legacy_receipt_id(workstream: Any, evidence: Mapping[str, Any], result: Any) -> str:
    """The Decision Trail row id Factonio's restack writer (`repos.restack`) gives the ``restack_change`` row it records
    with ``result`` for ``evidence`` in ``workstream`` (``""``: unscoped, as the owner CLI records it), derived from
    its stored `LEGACY_LINK_KEYS`; ``receipt`` is the writer's own random nonce, so a genuine repeat is a new row. A
    same-named note, whatever its actor, phase or evidence, has a random id that never matches."""
    link = {"decision": LEGACY_DECISION, "workstream": _stored(workstream or ""), "result": result,
            "link": _fields(evidence, LEGACY_LINK_KEYS)}
    digest = hashlib.sha256(json.dumps(link, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return f"d_{digest[:12]}"


def is_system_restack(row: Mapping[str, Any]) -> bool:
    """Whether a ``restack_change`` row is one Factonio's restack writer recorded (`legacy_receipt_id`), for any
    caller: the orchestrator, a Workstream or the unscoped owner CLI (``actor=cli``). Provenance is the row's own
    receipt, never its actor, phase or evidence keys, so a lookalike note never authorizes anything."""
    evidence = row.get("evidence")
    return (row.get("decision") == LEGACY_DECISION and isinstance(evidence, Mapping)
            and all(k in evidence for k in LEGACY_LINK_KEYS)
            and row.get("id") == legacy_receipt_id(row.get("workstream"), evidence, row.get("result")))


def next_occurrence(rows: Sequence[Mapping[str, Any]], workstream: str, evidence: Mapping[str, Any]) -> int:
    """The ``occurrence`` of a new attempt of ``evidence``'s transition: how many Factonio attempts of exactly that
    transition ``workstream`` recorded before (a genuine repeat after a rollback is a new row, never an old one)."""
    transition = _fields(evidence, _TRANSITION_KEYS)
    return sum(1 for row in rows if row.get("result") == PENDING_RESULT and is_factonio_row(row)
               and row.get("workstream") == _stored(workstream) and _fields(row["evidence"], _TRANSITION_KEYS) == transition)


def proven_row(row: Mapping[str, Any]) -> bool:
    """``False`` only for a ``rebase_change`` row (any spelling) Factonio did not record (`is_factonio_row`): a
    same-named note, which no consumer, ledger label included, may treat as a rebase."""
    return str(row.get("decision") or "").strip().lower() != REBASE_DECISION or is_factonio_row(row)


def is_sent_row(row: Mapping[str, Any]) -> bool:
    """Whether a ``rebase_change`` row is Factonio's record of a confirmed send (`is_factonio_row`)."""
    evidence = row.get("evidence")
    return (is_factonio_row(row) and row.get("result") == SENT_RESULT and isinstance(evidence, Mapping)
            and evidence.get("pushed") is True)


def change_evidence(row: Mapping[str, Any], repos: frozenset[str], change_id: Any) -> Optional[Mapping[str, Any]]:
    """The evidence of a row about Change ``change_id`` of the repository spelled ``repos``, else ``None``: the one
    rule deciding which rows belong to a Change, for authorization, unresolved attempts, Verify rounds and landing."""
    evidence = row.get("evidence")
    if not isinstance(evidence, Mapping) or evidence.get("change_id") != change_id:
        return None
    repo = _lower(evidence.get("repo") or row.get("repo") or row.get("repo_slug"))
    return evidence if repo in repos else None


def _own(row: Mapping[str, Any], evidence: Mapping[str, Any], identity: Mapping[str, Any]) -> bool:
    """Whether a Factonio ``rebase_change`` row of any result belongs to exactly this Build (in its stored form)."""
    want = _stored({k: identity.get(k) for k in ("workstream", "unit", "build_card_id")})
    return (is_factonio_row(row) and row.get("workstream") == want["workstream"]
            and evidence.get("unit") == want["unit"] and evidence.get("build_card_id") == want["build_card_id"])


def root_head(handoff: Optional[Mapping[str, Any]], change_id: Any) -> Optional[str]:
    """The full head the newest Build's newest completed run itself handed off for Change ``change_id`` (``handoff``:
    ``None`` unreadable, ``{}`` nothing), else ``None``: never another run's head, a publication or a live read."""
    number = handoff.get("pr_number") if handoff else None
    if isinstance(number, bool) or number != change_id or not is_full_sha((handoff or {}).get("head_sha")):
        return None
    return str((handoff or {})["head_sha"]).lower()


class SendHistory(NamedTuple):
    """The one decision on a Build's sends of its Change (`resolve_sends`), shared by rebase-only authorization, resume
    and landing. ``tip``: the proven current head (``None`` when ``reconcile`` says why the history is unresolved);
    ``maintained``: the lineage holds a confirmed rebase-only send or an unsettled attempt; ``boundary``: the append
    position of its newest confirmed rebase-only send (a Verify round must start after it); ``heads``: every head the
    chain passed through (a pin at one the Change already left is a stale repeat)."""

    tip: Optional[str]
    reconcile: Optional[str]
    maintained: bool
    boundary: Optional[int]
    heads: frozenset[str]


class _Chain:
    """One pass over the Build's rows in append order (`resolve_sends`)."""

    def __init__(self, head: Optional[str]) -> None:
        self.tip, self.heads = head, {head} if head else set()
        self.problem = None if head else "the newest Build's own handoff records no head of this Change"
        self.pending: dict[tuple[Any, str], Mapping[str, Any]] = {}
        self.maintained, self.boundary = False, None

    def fail(self, why: str) -> None:
        self.problem = self.problem or why

    def link(self, row: Mapping[str, Any], evidence: Mapping[str, Any], *, own: bool) -> None:
        """Follow one confirmed send. An unscoped legacy send from another head is not this lineage's (the live check
        still catches its result); this Build's own confirmed send from another head contradicts the chain."""
        old, new = _lower(evidence.get("old_head_sha")), _lower(evidence.get("new_head_sha"))
        if old != self.tip or not is_full_sha(new):
            if own:
                self.fail(f"the confirmed send {row.get('id')} moved the Change from {old}, not from its proven head "
                          f"{self.tip}")
            return
        self.tip = str(new)
        self.heads.add(self.tip)

    def rebase(self, row: Mapping[str, Any], evidence: Mapping[str, Any]) -> None:
        """Pair an attempt with its own outcome (same transition and occurrence); only a confirmed send links."""
        key, result = (row.get("workstream"), _fields(evidence)), row.get("result")
        if result == PENDING_RESULT:
            self.pending[key] = row
        elif self.pending.pop(key, None) is None:
            self.fail(f"the rebase-only outcome {row.get('id')} matches no recorded attempt")
        elif result == SENT_RESULT:
            self.link(row, evidence, own=True)
            self.maintained, self.boundary = True, row.get("seq")

    def result(self, live: Optional[str], confirm: bool) -> SendHistory:
        for row in self.pending.values():
            self.maintained = True
            self.fail(f"the rebase-only send attempt {row.get('id')} from {row['evidence'].get('old_head_sha')} to "
                      f"{row['evidence'].get('new_head_sha')} has no confirmed outcome")
        if confirm and live != self.tip:
            self.fail(f"the Change head is {live or 'unreadable'}, not its proven head {self.tip} (the Build's "
                      "recorded head or a confirmed send of it); work outside this lineage can only go through an "
                      "ordinary Retry")
        heads = frozenset(self.heads)
        if self.problem is not None:
            return SendHistory(None, f"{self.problem} (reconcile_required)", self.maintained, self.boundary, heads)
        return SendHistory(self.tip, None, self.maintained, self.boundary, heads)


def resolve_sends(identity: Mapping[str, Any], head: Optional[str], rows: Sequence[Mapping[str, Any]],
                  repos: frozenset[str], live: Optional[str], *, confirm: bool = True) -> SendHistory:
    """The send history of the newest Build ``identity`` (``workstream``, ``change_id``, ``unit``,
    ``build_card_id``) of its Change (repository spellings ``repos``), rooted at the head its own newest handoff
    recorded (``head``, `root_head`), over `sequenced` ``rows`` (`HISTORY_DECISIONS`, Decision Trail append order)
    appended after the Build's own newest ``spawn_build`` row, so a superseded Build's history never counts.

    Each of its own ``rebase_change`` attempts is paired with its outcome by occurrence: ``not_sent`` settles it and
    changes nothing, an unsettled one is uncertain. Its confirmed sends and every attributable legacy send
    (`is_system_restack`, pushed, not a preview, a failed retarget included) are followed in that one order from the
    current tip. The live head (``None``: unreadable) only confirms the result: anything unrecorded, stale, uncertain
    or contradictory returns ``reconcile_required`` and no tip, never a guessed or live head. ``confirm=False`` skips
    only that live check (before the forge is read), so an unresolved history already refuses then."""
    build = identity.get("build_card_id")
    start = max((r["seq"] for r in rows if r.get("decision") == SPAWN_BUILD_DECISION and r.get("card_id") == build),
                default=-1)
    chain = _Chain(head)
    for row in rows:
        evidence = change_evidence(row, repos, identity.get("change_id")) if row["seq"] > start else None
        if evidence is None:
            continue
        if row.get("decision") == REBASE_DECISION and _own(row, evidence, identity):
            chain.rebase(row, evidence)
        elif is_system_restack(row) and evidence.get("dry_run") is False and evidence.get("pushed") is True:
            chain.link(row, evidence, own=False)
    return chain.result(live, confirm)


def maintenance_scope(rows: Sequence[Mapping[str, Any]], repos: frozenset[str], change_id: Any
                      ) -> Optional[tuple[Any, Any]]:
    """``(workstream, unit)`` of the newest Factonio ``rebase_change`` row of Change ``change_id`` when, for any Build,
    it has a confirmed rebase-only send or an attempt without an outcome, else ``None``: resume and landing then keep
    their legacy contracts, so a conclusively rejected push (``not_sent``) or a same-named note changes nothing."""
    open_attempts: set[tuple[Any, str]] = set()
    sent, newest = False, None
    for row in rows:
        evidence = change_evidence(row, repos, change_id)
        if evidence is None or row.get("decision") != REBASE_DECISION or not is_factonio_row(row):
            continue
        key, newest = (row.get("workstream"), _fields(evidence)), (row.get("workstream"), evidence.get("unit"))
        if row.get("result") == PENDING_RESULT:
            open_attempts.add(key)
        else:
            open_attempts.discard(key)
            sent = sent or is_sent_row(row)
    return newest if sent or open_attempts else None


def round_refusal(history: SendHistory, round_seq: Any) -> Optional[str]:
    """Why the Verify round recorded at append position ``round_seq`` (its ``spawn_verify`` row's ``seq``; ``None``:
    no round) cannot vouch for ``history`` (`resolve_sends`), ``None`` when it can or the lineage has no rebase-only
    send: each confirmed send is a new occurrence, so only a round started after the newest one counts."""
    if history.reconcile is not None:
        return history.reconcile
    if history.maintained and (isinstance(round_seq, bool) or not isinstance(round_seq, int)
                               or round_seq <= (history.boundary or 0)):
        return ("no Verify round was started after the newest rebase-only send occurrence of this Change: a resend, "
                "even of a head verified before, is a new occurrence and needs a fresh exact-head round")
    return None


def head_refusal(expected: str, live: str, history: SendHistory) -> Optional[tuple[str, bool, bool]]:
    """``(error, already_applied, reconcile_required)`` unless the live head is the Build's proven tip
    (`resolve_sends`) and the caller's expectation is exactly that head, else ``None``. A head outside the history is
    never trusted, whatever its label or patch-id; a pin at a head the chain already left is a stale repeat."""
    if history.reconcile is not None:
        return f"{history.reconcile}; nothing was sent", False, True
    if expected != live:
        if expected in history.heads:
            return (f"already applied: the Change was moved from {expected} to {live}; nothing was sent again. "
                    "Request a new preview with expected_head_sha set to the current head"), True, False
        return f"expected_head_sha {expected} is not the Change's live head {live}", False, False
    return None


def open_change_refusal(gate: Mapping[str, Any], *, unreadable: str, closed: str) -> Optional[str]:
    """Why an `inspect_pr_gate` result is not a readable OPEN Change (``None`` when it is): the gate's own error
    (else ``unreadable``), or ``closed`` formatted with its ``state``. Shared by both restack modes."""
    if not gate.get("ok"):
        return str(gate.get("error") or unreadable)
    if str(gate.get("state") or "").upper() != "OPEN":
        return closed.format(state=gate.get("state"))
    return None


def gate_refusal(gate: Mapping[str, Any], recorded_branch: Optional[str], *, live_default: str,
                 registered_default: str) -> Optional[str]:
    """Why the live Change (a readable `inspect_pr_gate` result) is not an open, same-repository, unstacked Change on
    the branch the Build recorded (``None`` when it is): it must target the forge's live default branch
    (``live_default``), still the registered one, from another branch. The gate's own stacking verdict is not
    trusted: a gate may derive it from the registered default rather than the live one."""
    refusal = open_change_refusal(gate, unreadable="the Change cannot be read from its forge",
                                  closed="the Change is {state}; only an OPEN Change can be rebased")
    if refusal is not None:
        return refusal
    if live_default != registered_default:
        return (f"the forge's default branch is {live_default!r}, not the registered {registered_default!r}; "
                "re-register the repository before a rebase-only update")
    base, default, head = gate.get("base_branch"), live_default, gate.get("head_branch")
    if gate.get("is_stacked") or not base or base != default:
        return (f"the Change targets {base!r}, not the default branch {default!r}; stacked Changes keep the "
                "parent_change_id restack")
    if not isinstance(head, str) or not head or head == base:
        return "the Change has no head branch distinct from its base"
    if gate.get("is_cross_repository") is not False:
        return "the Change's head is not proven to live in this repository (a fork or unknown provenance)"
    if recorded_branch is not None and recorded_branch != head:
        return f"the Change's head branch {head!r} is not the branch {recorded_branch!r} the Build recorded"
    if not is_full_sha(gate.get("head_sha")):
        return "the forge reported no full head SHA"
    return None


def source_refusal(fetch_urls: Sequence[str], registered: Sequence[bool]) -> Optional[str]:
    """Why the remote's fetch source (``fetch_urls``; ``registered``: whether each names the registered repository on
    its host) is not the registered repository the push targets (``None`` when it is): a base read from another
    repository (a fork or mirror) could carry commits the registered base never had."""
    if len(fetch_urls) != 1:
        return f"the remote has {len(fetch_urls)} fetch sources, not exactly one"
    if not all(registered):
        return "the remote fetches from another repository than the registered one its push targets"
    return None


def destination_refusal(push_urls: Sequence[str], *, mirror: bool, rewritten: bool, registered: bool
                        ) -> Optional[str]:
    """Why the remote's effective push destination is not provably the registered repository (``None`` when it is):
    exactly one push URL (``push_urls``, after URL rewriting), no mirror configuration, no further rewrite at push
    time (``rewritten``) and an identity that names the registered repository on its host (``registered``)."""
    if mirror:
        return "the remote is configured as a mirror; a mirror push could rewrite other refs"
    if len(push_urls) != 1:
        return f"the remote has {len(push_urls)} push destinations, not exactly one"
    if rewritten:
        return "a URL rewrite applies to the push destination at push time"
    if not registered:
        return "the remote's push destination is not the registered repository on its forge host"
    return None


def linear_commits(merge_base: str, rows: Sequence[tuple[str, tuple[str, ...]]]) -> Optional[str]:
    """Why the Change's commits (``rev-list --reverse --parents <merge_base>..<head>`` as ``(commit, parents)``) are
    not one linear chain on ``merge_base`` (``None`` when they are). Merges, gaps and an empty Change are refused."""
    if not rows:
        return "the Change has no commits of its own on its base"
    parent = merge_base
    for commit, parents in rows:
        if parents != (parent,):
            return f"commit {commit} is not a linear successor of {parent}; only linear histories can be rebased"
        parent = commit
    return None


def outgoing_refusal(base: str, planned: Sequence[tuple[str, str, str]],
                     actual: Sequence[tuple[str, tuple[str, ...], str]]) -> Optional[str]:
    """Why the outgoing history read back from Git (``(commit, parents, tree)`` of ``<base>..<tip>``, oldest first) is
    not exactly the planned replay (``(commit, parent, tree)``), else ``None``: no extra, missing or dropped commit,
    no other parent and no other tree."""
    if len(actual) != len(planned):
        return f"the outgoing history has {len(actual)} commits, not the {len(planned)} replayed ones"
    parent = base
    for (commit, want_parent, tree), (got, parents, got_tree) in zip(planned, actual, strict=True):
        if got != commit or parents != (want_parent,) or want_parent != parent or got_tree != tree:
            return f"outgoing commit {got} is not the replayed commit {commit} on {want_parent}"
        parent = commit
    return None


def commit_object(raw: bytes, tree: str, parent: str) -> Optional[bytes]:
    """The replayed commit object: ``raw`` (a ``cat-file commit`` body) with its tree and parent replaced and any
    signature dropped (it signed other content); author, committer, encoding and message are kept byte for byte, so
    the same replay always yields the same commit. ``None`` for an object this mode does not support."""
    header, sep, message = raw.partition(b"\n\n")
    lines = header.split(b"\n")
    if not sep or not lines or not lines[0].startswith(b"tree ") or not any(
            line.startswith(b"committer ") for line in lines):
        return None
    kept: list[bytes] = [b"tree " + tree.encode("ascii"), b"parent " + parent.encode("ascii")]
    skipping = False
    for line in lines[1:]:
        if line.startswith(b" ") and skipping:
            continue
        skipping = line.split(b" ", 1)[0] in (b"gpgsig", b"gpgsig-sha256", b"mergetag")
        if not skipping and not line.startswith(b"parent "):
            kept.append(line)
    return b"\n".join(kept) + b"\n\n" + message


def push_outcome(returncode: int, porcelain: str, branch: str) -> Optional[bool]:
    """What one ``git push --porcelain`` of ``refs/heads/<branch>`` proves: ``True`` it exited 0, ``False`` only when
    Git's own report shows that ref rejected (a failed lease or a remote refusal: nothing was updated), else ``None``:
    a failure that proves nothing (the connection may have dropped after the remote accepted the update)."""
    if returncode == 0:
        return True
    for line in porcelain.splitlines():
        flag, _, rest = line.partition("\t")
        if flag == "!" and rest.partition("\t")[0].endswith(f":refs/heads/{branch}"):
            return False
    return None


def confirmed_send(push_ok: Optional[bool], readback: Optional[str], new: str) -> Optional[bool]:
    """Whether the update was sent, from the push outcome (`push_outcome`; ``None`` also when it timed out or could not
    run) and the registered Change's head read back from its forge (``None``: unreadable): ``True`` only when the
    Change now has exactly ``new``; ``False`` only for a push Git reports rejected that the Change does not show;
    else ``None`` (unknown: reconcile, never push again)."""
    if readback == new:
        return True
    if push_ok is False and readback is not None:
        return False
    return None


def sequenced(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` (read in Decision Trail append order) each with its append position as ``seq``."""
    return [{**row, "seq": position} for position, row in enumerate(rows)]
