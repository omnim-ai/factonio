"""Pure Core: rebase-only maintenance of one tracked, open, unstacked Change (zero I/O).

A rebase-only update cleanly replays a Change's own linear commits onto the current tip of its existing base without
a new Build, so it spends no Retry and touches no assessment, allowance or owner decision. Everything it may change is
decided here from facts the shell (`repos.rebase_only`) gathered: the strict request, the Build it binds to, the
heads proven by earlier sends (Factonio's own confirmed ``rebase_change`` rows and pushed legacy ``restack_change``
rows, in Decision Trail append order), the push destination and whether the outgoing history is exactly the planned one. A
conflict, or anything unprovable, refuses and grants nothing: the work can only proceed as an ordinary budgeted
Retry. No Verdict ever carries across an update: once a Change has a rebase-only send, or an attempted one
(`maintained`), landing needs a passing Verify at its exact live head.
"""

from __future__ import annotations

import hashlib
import json
import re
from itertools import pairwise
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.validators import is_full_sha, validate_full_sha, validate_positive_int, validate_workstream_slug
from ..foundation.vocabulary import scrub_public

REBASE_DECISION = "rebase_change"
LEGACY_DECISION = "restack_change"
# The results a ``rebase_change`` row is recorded with: ``PENDING_RESULT`` just before the push (an attempt whose
# outcome may never be confirmed), then one outcome of that attempt: ``SENT_RESULT`` once the Change reads back the
# new head (fresh Verify required) or ``NOT_SENT_RESULT`` for a rejected push the Change shows did not take effect.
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
_CARD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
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
    if not isinstance(value, str) or not _CARD_ID_RE.fullmatch(value):
        raise ValueError(f"{field} must be a Kanban Card id")
    return value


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
    lowercase), ``None`` when every one present agrees. The handoff itself must bind the forge host: a repository
    spelling alone names no host, so at least one Change URL is required (never recovered from elsewhere)."""
    number = handoff["pr_number"]
    if isinstance(number, bool) or not isinstance(number, int) or number != change_id:
        shown = f"#{number}" if isinstance(number, int) and not isinstance(number, bool) else repr(number)
        return f"the Build recorded Change {shown}, not #{change_id}"
    if "repo" in handoff and _lower(handoff.get("repo")) not in repos:
        return "its handoff names no repository or another one"
    hosted = False
    for key in ("published_pr", "pr_url"):
        if key in handoff:
            url = _lower(handoff[key])
            if url is None or url.rstrip("/") not in change_urls:
                return f"its handoff's {key} is not Change #{change_id} of this repository on its forge host"
            hosted = True
    return None if hosted else ("its handoff identifies no forge host (no published_pr or pr_url naming this "
                                "Change); an older run or a publication never supplies one")


def recorded_change(handoff: Optional[Mapping[str, Any]], *, repos: frozenset[str], change_urls: frozenset[str],
                    change_id: int, local_stamp: bool) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(error, recorded head, recorded branch)`` of the newest done Build's own newest handoff (``None``: recorded
    but unreadable, ``{}``: nothing recorded) for Change ``change_id``. Only a handoff that itself names this numbered
    Change in this Repository on its forge host (`_identity_refusal`), with a full head, is eligible: an older run is
    never consulted, every identity field it carries must agree, and a Build that delivered a local branch
    (``local_stamp``, or no Change number) is never eligible, even when a later publication matches it exactly."""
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
    branch = handoff.get("branch")
    if branch is not None and (not isinstance(branch, str) or not branch.strip()):
        return "its handoff's branch is not a branch name", None, None
    if not is_full_sha(handoff.get("head_sha")):
        return "its handoff records no full head SHA", None, None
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


def _row_repo(row: Mapping[str, Any], evidence: Mapping[str, Any]) -> Optional[str]:
    return _lower(evidence.get("repo") or row.get("repo") or row.get("repo_slug"))


def _own(row: Mapping[str, Any], evidence: Mapping[str, Any], identity: Mapping[str, Any]) -> bool:
    """Whether a Factonio ``rebase_change`` row of any result belongs to exactly this Build (in its stored form)."""
    want = _stored({k: identity.get(k) for k in ("workstream", "unit", "build_card_id")})
    return (is_factonio_row(row) and (want["workstream"] is None or row.get("workstream") == want["workstream"])
            and evidence.get("unit") == want["unit"] and evidence.get("build_card_id") == want["build_card_id"])


def _send_link(row: Mapping[str, Any], identity: Mapping[str, Any], repos: frozenset[str]
               ) -> Optional[tuple[bool, Optional[str], Optional[str]]]:
    """``(own maintenance, old head, new head)`` of a send of this Change (``identity``: ``repo`` spellings
    ``repos``, ``change_id``, ``unit``, ``build_card_id`` and optionally ``workstream``), else ``None``: this
    Build's own confirmed ``rebase_change`` rows, and every pushed legacy ``restack_change`` row attributed by its
    target, whatever its result (a push whose retarget then failed was still sent). Another Build's maintenance, an
    attempt, an unsent row and a same-named note never link."""
    evidence = row.get("evidence")
    if not isinstance(evidence, Mapping) or _row_repo(row, evidence) not in repos \
            or evidence.get("change_id") != identity["change_id"]:
        return None
    old, new = _lower(evidence.get("old_head_sha")), _lower(evidence.get("new_head_sha"))
    if row.get("decision") == REBASE_DECISION:
        return (True, old, new) if is_sent_row(row) and _own(row, evidence, identity) else None
    sent = row.get("decision") == LEGACY_DECISION and not evidence.get("dry_run") and evidence.get("pushed") is True
    return (False, old, new) if sent else None


def _of_change(row: Mapping[str, Any], repos: frozenset[str], change_id: Any) -> bool:
    evidence = row.get("evidence")
    return isinstance(evidence, Mapping) and _row_repo(row, evidence) in repos and evidence.get("change_id") == change_id


def unresolved_attempt(rows: Sequence[Mapping[str, Any]], identity: Mapping[str, Any], repos: frozenset[str]
                       ) -> Optional[str]:
    """Why this Build's sends of this Change cannot be established (``None`` when they can): one of its own attempts
    has no recorded outcome (the push may have landed while its readback or final record failed)."""
    outcomes = {(row.get("workstream"), _fields(row["evidence"])) for row in rows
                if row.get("result") in (SENT_RESULT, NOT_SENT_RESULT) and is_factonio_row(row)}
    for row in rows:
        if row.get("result") == PENDING_RESULT and _of_change(row, repos, identity["change_id"]) \
                and _own(row, row["evidence"], identity) \
                and (row.get("workstream"), _fields(row["evidence"])) not in outcomes:
            return (f"the rebase-only send attempt {row.get('id')} from {row['evidence'].get('old_head_sha')} to "
                    f"{row['evidence'].get('new_head_sha')} has no confirmed outcome (reconcile_required)")
    return None


def sent_lineage(start: str, rows: Sequence[Mapping[str, Any]], identity: Mapping[str, Any], repos: frozenset[str]
                 ) -> tuple[list[str], Optional[str]]:
    """``(heads oldest first, ambiguity)``: the Build's recorded head ``start``, then each head a send (`_send_link`,
    either kind) moved it to, following old-to-new links in Decision Trail append order (``rows``), never
    timestamps. A send from the current tip is always followed, even back to an earlier head (a rollback, and a
    genuine repeat of an earlier transition after one: its own occurrence row); a send repeating a transition already
    on the chain is a replayed receipt. ``ambiguity`` names a send that cannot be placed on that chain (another send
    from an earlier head, this Build's own maintenance from an unknown head, or a later send of the Change from
    outside it) or an own attempt without an outcome (`unresolved_attempt`): the caller must reconcile instead of
    choosing a stale or guessed head."""
    heads, seen = [start.lower()], set()
    unresolved = unresolved_attempt(rows, identity, repos)
    if unresolved is not None:
        return heads, unresolved
    for row in rows:
        link = _send_link(row, identity, repos)
        if link is None or (row.get("id") is not None and row.get("id") in seen):
            continue
        seen.add(row.get("id"))
        own, old, new = link
        if old == heads[-1] and is_full_sha(new):
            heads.append(str(new))
        elif any(link == (old, new) for link in pairwise(heads)):
            continue
        elif own or old in heads or len(heads) > 1:
            kind = REBASE_DECISION if own else LEGACY_DECISION
            return heads, (f"a sent {kind} from {old} to {new} (row {row.get('id')}) does not continue the proven "
                           f"chain ending at {heads[-1]}")
    return heads, None


def head_refusal(expected: str, live: Optional[str], heads: Sequence[str]) -> Optional[tuple[str, bool]]:
    """``(error, already_applied)`` when the live head or the caller's expectation is not the newest proven head
    (`sent_lineage`), else ``None``. A head outside the lineage is never trusted, whatever its label or patch-id."""
    newest = heads[-1]
    if live != newest:
        return (f"the Change head is {live}, not its proven head {newest} (the Build's recorded head or a confirmed "
                "send of it); work outside this lineage can only go through an ordinary Retry"), False
    if expected != newest:
        if expected in heads:
            return (f"already applied: the Change was moved from {expected} to {newest}; nothing was sent again. "
                    "Request a new preview with expected_head_sha set to the current head"), True
        return f"expected_head_sha {expected} is not the Change's proven head {newest}", False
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


def confirmed_send(push_ok: Optional[bool], readback: Optional[str], new: str) -> Optional[bool]:
    """Whether the update was sent, from the push outcome (``True`` exit 0, ``False`` rejected, ``None`` timed out or
    could not run) and the registered Change's head read back from its forge (``None``: unreadable): ``True`` only
    when the Change now has exactly ``new``; ``False`` only for a rejected push the Change shows did not take effect;
    else ``None`` (unknown: reconcile, never push again)."""
    if readback == new:
        return True
    if push_ok is False and readback is not None:
        return False
    return None


def maintained(rows: Sequence[Mapping[str, Any]], repos: frozenset[str], change_id: Any) -> bool:
    """Whether Change ``change_id`` (repository spellings ``repos``) has a rebase-only send or an attempted one
    (`is_factonio_row`, whatever its confirmation or lineage): its landing then needs a passing Verify at the exact
    live head, never patch continuity, an untracked state or a Check that records no head. Same-named notes never
    count."""
    for row in rows:
        if is_factonio_row(row) and _of_change(row, repos, change_id):
            return True
    return False
