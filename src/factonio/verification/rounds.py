"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps. A round counts as completed only on its Card's newest
completed run (`settled_run`), and `pin_of` reduces the target claims of a Build or a Verify report (`header_claims`
and the run claims `recurrence` reads) to the one Change and revision they agree on in the registered scope (forge,
host, Repository), failing closed on any conflict. The last sections hold what an assessment Card is checked against: its
one-scope header, its append-only creation record and the record of its trusted completion (`completion_problem`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shlex
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.registries import resolve_repo_forge_id
from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import (
    ANSWER_CLAIM, CLAIM, COMPLETE_ASSESSMENT as COMPLETE_ASSESSMENT, COMPLETION_CLAIM, REPORT_ASSESSMENT, WORKER_PROFILE,
    normalize_card_phase,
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


# --- Round targets: the completed run of a round and the one Change and revision it pinned ---------------------


def completed_round(build: Mapping[str, Any], runs: Any) -> bool:
    """Did the Card complete its round: `settled_run`, or ``done`` without any recorded run (a legacy Card)? A
    ``cancelled``, unfinished, or mid-run archived Card did not, nor one whose newest run says it did not complete."""
    return settled_run(build, runs) is not None or not runs and str(build.get("status") or "").strip().lower() == "done"


def contradicted(run: Optional[Mapping[str, Any]]) -> bool:
    """Does ``run`` say that it completed (its outcome) and that it did not (its status)? It proves neither. Hermes writes
    ``done`` or ``completed``; a run read without its status contradicts nothing."""
    return run is not None and run.get("outcome") == "completed" \
        and str(run.get("status") or "done").strip().lower() not in ("done", "completed")


def settled_run(card: Mapping[str, Any], runs: Any) -> Optional[Mapping[str, Any]]:
    """The run that completed ``card``'s round, the one positive rule for a Build and a Verify Card alike: its newest
    run, when that run ``completed`` and the Card is ``done`` or ``archived``. ``None`` for a cancelled, unfinished or
    mid-run archived Card, and for one whose newest run was cancelled, reclaimed or is a rerun: an older run never
    stands in for it."""
    status = str(card.get("status") or "").strip().lower()
    listed = [r for r in (runs if isinstance(runs, (list, tuple)) else []) if isinstance(r, Mapping)]
    return listed[-1] if status in ("done", "archived") and listed and listed[-1].get("outcome") == "completed" \
        and not contradicted(listed[-1]) else None


class ChangeScope(NamedTuple):
    """The registered target every claim must name: Repository, forge id and host (with any port; ``None``: local)."""

    repo: str
    forge: str
    host: Optional[str]


DEFAULT_HOSTS = {"github": "github.com", "gitlab": "gitlab.com"}


def change_scope(entry: Any) -> Optional[ChangeScope]:
    """The registered target every repeat claim must name (`ChangeScope`): a Repository entry's ``repo``,
    forge and lower-cased ``host`` (else the forge's public host; ``None``: local). ``None`` for no entry or an
    invalid forge, so nothing can match."""
    repo = entry.get("repo") if isinstance(entry, Mapping) else None
    if not isinstance(repo, str) or not repo:
        return None
    try:
        forge = resolve_repo_forge_id(entry)
    except ValueError:
        return None
    raw = entry.get("host")
    host = raw.strip().lower() if isinstance(raw, str) and raw.strip() else DEFAULT_HOSTS.get(forge)
    return ChangeScope(repo, forge, host)


def change_diff_command(pr: Optional[Mapping[str, Any]], local: Optional[Mapping[str, Any]], *, forge: str,
                        repo_path: str, default_branch: str,
                        host: Optional[str] = None) -> str:
    """The command printing the cumulative diff of a Build Card's Change (PR / MR, on a
    non-default ``host`` named to its CLI; else ``git diff base...head``)."""
    q = shlex.quote
    if pr is not None:
        env, tool = ("GITLAB_HOST", "glab mr diff") if forge == "gitlab" else ("GH_HOST", "gh pr diff")
        at = f"{env}={q(host)} " if host and host != DEFAULT_HOSTS.get(forge) else ""
        return f"{at}{tool} {int(pr['number'])} --repo {q(str(pr['repo']))}"
    if local is not None:
        base = str(local.get("base_branch") or default_branch)
        return f"git -C {q(repo_path)} diff {q(base)}...{q(str(local['head_sha']))}"
    return "(no Change is recorded on the newest Build Card)"


Pin = tuple[tuple[Any, ...], str]  # ((``pr``, repo, number) | (``local``, branch, base), full head SHA)
_PR_STAMP_RE = re.compile(r"^- Pull Request: `([^`\n]+)#([1-9][0-9]{0,17})`$")
_LOCAL_STAMP_RE = re.compile(r"^- Local branch target: `([^`\n]+)` \(base=`([^`\n]+)`, head=`([^`\n]+)`\)$")
_HEAD_STAMP_RE = re.compile(r"^- Expected HEAD SHA: `([^`\n]+)`$")
_REPO_STAMP_RE = re.compile(r"^- Repository: `([^`\n]+)`")
_BASE_STAMP_RE = re.compile(r"^- Target base branch: `([^`\n]+)`$")
_STAMP_LABELS = ("- Pull Request:", "- Local branch target:", "- Expected HEAD SHA:", "- Repository:", "- Target base branch:")


def full_sha(value: Any) -> Optional[str]:
    """``value`` lower-cased when it is a full SHA, else ``None``."""
    return value.lower() if isinstance(value, str) and FULL_SHA_RE.fullmatch(value) else None


def repo_claim(value: Any) -> Optional[tuple[Any, ...]]:
    return ("repo", value.casefold()) if isinstance(value, str) and value and value == value.strip() else None


def branch_claim(value: Any) -> Optional[tuple[Any, ...]]:
    ok = isinstance(value, str) and value and not any(c.isspace() or c == "`" for c in value)
    return ("branch", value) if ok else None


def _local_claims(branch: str, base: str, head: str) -> set[Optional[tuple[Any, ...]]]:
    base_ok = branch_claim(base)
    return {("local",), branch_claim(branch), ("base", base) if base_ok else None,
            ("head", full_sha(head)) if full_sha(head) else None}


def header_claims(header: str) -> Optional[set[tuple[Any, ...]]]:
    """Every target claim of a Card's trusted ``header`` (`card_header_block`): each ``- Pull Request:``, ``- Local
    branch target:`` (branch, base and head), ``- Expected HEAD SHA:``, ``- Repository:`` and (a stacked Build)
    ``- Target base branch:`` stamp, as ``pr`` / ``local`` / ``branch`` / ``base`` / ``head`` / ``repo`` claims; ``None``
    when any of them is malformed."""
    out: set[Optional[tuple[Any, ...]]] = set()
    for line in (raw.strip() for raw in header.splitlines()):
        if not line.startswith(_STAMP_LABELS):
            continue
        pr, local = _PR_STAMP_RE.fullmatch(line), _LOCAL_STAMP_RE.fullmatch(line)
        head, repo, base = _HEAD_STAMP_RE.fullmatch(line), _REPO_STAMP_RE.match(line), _BASE_STAMP_RE.fullmatch(line)
        if pr:
            out |= {("pr", pr[1].casefold(), int(pr[2])), repo_claim(pr[1])}
        elif local:
            out |= _local_claims(local[1], local[2], local[3])
        elif head:
            out.add(("head", full_sha(head[1])) if full_sha(head[1]) else None)
        elif base:
            out.add(("base", base[1]) if branch_claim(base[1]) else None)
        else:
            out.add(repo_claim(repo[1]) if repo else None)
    return None if None in out else {k for k in out if k is not None}


# One GitHub PR (``owner/repo``) or GitLab MR (``group/.../repo``) URL on any host, with an optional port.
_CHANGE_URL_RE = re.compile(r"https://([a-z0-9.-]+(?::[0-9]{1,5})?)/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+?)/"
                            r"(pull|-/merge_requests)/([1-9][0-9]{0,17})")


def _url_claims(value: Any) -> Optional[set[tuple[Any, ...]]]:
    """The ``pr`` and ``forge`` claims of one PR / MR URL; ``None`` when it is not exactly one (a GitHub PR path is
    ``owner/repo``)."""
    m = _CHANGE_URL_RE.fullmatch(value) if isinstance(value, str) else None
    if m is None or m[3] == "pull" and m[2].count("/") != 1:
        return None
    forge = "github" if m[3] == "pull" else "gitlab"
    return {("pr", m[2].casefold(), int(m[4])), ("forge", forge, m[1])}


def _declared(meta: Mapping[str, Any]) -> Optional[set[tuple[Any, ...]]]:
    """Every Change identity a run's ``meta`` supplies, each supported reference read on its own: ``published_pr``
    and ``pr_url`` (one PR / MR URL each, with its forge and host), ``repo`` with ``pr_number``, and a bare ``repo``.
    ``None`` when any supplied one is malformed: disagreeing references are never settled by preferring one."""
    out: set[tuple[Any, ...]] = set()
    for field in ("published_pr", "pr_url"):
        if meta.get(field) is not None:
            found = _url_claims(meta[field])
            if found is None:
                return None
            out |= found
    repo, number, name = meta.get("repo"), meta.get("pr_number"), repo_claim(meta.get("repo"))
    if repo is not None and name is None or number is not None and (name is None or type(number) is not int
                                                                       or number <= 0):
        return None
    if name is not None:
        out.add(name)
    if number is not None and name is not None:
        out.add(("pr", name[1], number))
    return out


def run_claims(meta: Mapping[str, Any]) -> Optional[set[tuple[Any, ...]]]:
    """A completing run's target claims: its Change identities (`_declared`), ``branch``, ``base_branch`` and
    ``head_sha``; ``None`` when any supplied one is malformed (a ``null`` head is; a ``null`` branch or base says
    nothing)."""
    out = _declared(meta)
    for field, kind in (("branch", "branch"), ("base_branch", "base"), ("head_sha", "head")):
        if out is None or field not in meta or meta[field] is None and kind != "head":
            continue
        value = meta[field]
        claim = ("head", full_sha(value)) if kind == "head" and full_sha(value) else \
            (kind, value) if kind != "head" and branch_claim(value) else None
        out = None if claim is None else out | {claim}
    return out


def _scope_conflicts(kinds: Mapping[str, set[tuple[Any, ...]]], scope: ChangeScope) -> bool:
    """Does any claim name another Repository, forge or host than ``scope``?"""
    repos = {c[1] for c in kinds.get("repo", set()) | kinds.get("pr", set())}
    forges = kinds.get("forge", set())
    host = scope.host.casefold() if isinstance(scope.host, str) else None
    return bool(repos - {scope.repo.casefold()}) or any(f != ("forge", scope.forge, host) for f in forges)


def pin_of(claims: Optional[set[tuple[Any, ...]]], scope: Optional[ChangeScope]) -> Optional[Pin]:
    """The one Change and revision ``claims`` name together in ``scope`` (Repository, forge and host): exactly one PR (and no local target), or exactly one local branch with exactly one base; exactly
    one head; every Repository, forge and host claim the scope's. ``None`` otherwise, and for no scope."""
    if claims is None or scope is None or repo_claim(scope.repo) is None:
        return None
    kinds: dict[str, set[tuple[Any, ...]]] = {}
    for claim in claims:
        kinds.setdefault(claim[0], set()).add(claim)
    prs, branches, heads, bases = (kinds.get(k, set()) for k in ("pr", "branch", "head", "base"))
    if _scope_conflicts(kinds, scope) or len(heads) != 1 or len(branches) > 1 or len(bases) > 1:
        return None
    head = next(iter(heads))[1]
    if prs:
        return (next(iter(prs)), head) if len(prs) == 1 and "local" not in kinds else None
    if not branches or not bases:
        return None
    return ("local", next(iter(branches))[1], next(iter(bases))[1]), head


def same_change(a: Pin, b: Pin) -> bool:
    """Do two Build rounds' pins name one Change: the same PR, or local continuation (two local branches on one
    base)?"""
    return a[0] == b[0] if a[0][0] == "pr" else b[0][0] == "local" and a[0][2] == b[0][2]


# --- The stop counts of an assessment Card's header against its creation record -----------------------------------


def header_lines(header: str, label: str) -> list[str]:
    """Every line of a trusted Card ``header`` that states ``label``, stripped: also an indented or malformed one."""
    return [s for s in (line.strip() for line in header.splitlines()) if s.startswith(label)]


# Any header line that names one of these identities, however it is indented, bulleted or cased.
_IDENTITY_RE = re.compile(r"^[^\S\n]*(?:[-*+][^\S\n]*)?(Repository|Workstream|Unit|Amendment for decision|Amendment)"
                          r"[^\S\n]*:", re.MULTILINE | re.IGNORECASE)


_IDENTITY_LINE_RE = re.compile(_IDENTITY_RE.pattern + r"(.*)$", re.MULTILINE | re.IGNORECASE)


def named_identities(header: str) -> list[str]:
    """The identities a trusted Card ``header`` names, lower-cased, one entry per line that names one."""
    return [m.lower() for m in _IDENTITY_RE.findall(header)]


def one_identity(header: str) -> bool:
    """Does no identity have a second line in ``header``? A second one contradicts the stamp that parses."""
    named = named_identities(header)
    return len(named) == len(set(named))


# The header line only an assessment created with a complete creation record carries (`sealed_digest` of its runs).
GOVERNING_LABEL = "- Governing evidence:"


def governed(header: str) -> bool:
    return bool(header_lines(header, GOVERNING_LABEL))


def opened_on(header: str, records: Any, *, required: bool = False) -> bool:
    """Are ``records`` the governing runs the `GOVERNING_LABEL` line of an assessment Card ``header`` was stamped with? A
    Card without that line is an original one, which stated none (``required``: ``records`` come from a newer record,
    whose Card has one)."""
    lines = header_lines(header, GOVERNING_LABEL)
    return not lines and not required or lines == [f"{GOVERNING_LABEL} `{sealed_digest(records)}`"]


def scope_agrees(header: str, workstream: Optional[str], unit: Optional[str]) -> bool:
    """Does a Card ``header`` name no identity twice and no other Workstream or Unit than the ones it is read for
    (``workstream`` ``None``: unknown)? A Card from before a stamp names none, which contradicts nothing."""
    named = {name.lower(): rest.strip() for name, rest in _IDENTITY_LINE_RE.findall(header)}
    return one_identity(header) and all(named.get(name) in (None, f"`{want}`") for name, want in (
        ("workstream", workstream), ("unit", unit)) if name == "unit" or want is not None)


def retries(count: Any) -> str:
    """``1 Retry``, any other number ``Retries``."""
    return f"{count} {'Retry' if count == 1 else 'Retries'}"


# --- The proof an assessment Card's episode and completed result rest on ------------------------------------------


# The contract of an assessment opened with a complete creation record, whose trusted completion is recorded too.
ASSESSMENT_CONTRACT = 2
# What only that contract's creation record states: any one left tells a damaged new record from an original one.
CREATION_TERMS: tuple[str, ...] = ("contract", "trigger", "governing", "mandatory", "target")


def sealed_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def target_terms(scope: Optional[ChangeScope]) -> Optional[list[Optional[str]]]:
    """The registered target an episode is opened for, as its creation record keeps it: Repository, forge and host
    with any port."""
    return None if scope is None else [scope.repo.casefold(), scope.forge, scope.host]


def completions_of(card_id: str, rows: Sequence[Any]) -> list[Mapping[str, Any]]:
    """The `COMPLETE_ASSESSMENT` rows of assessment Card ``card_id`` among the Trail ``rows``."""
    return [r for r in rows if isinstance(r, Mapping) and r.get("decision") == COMPLETE_ASSESSMENT
            and str(r.get("card_id")) == card_id]


def _claims(rows: Sequence[Any], kind: str) -> list[tuple[str, str]]:
    return [(str(r["card_id"]), str(r["evidence"]["decision_id"])) for r in rows if isinstance(r, Mapping)
            and r.get("decision") == CLAIM and r["evidence"]["kind"] == kind]


def answer_claims(rows: Sequence[Any]) -> dict[str, str]:
    """``{assessment Card: the id of the owner's answer recorded on it}`` among the claims in ``rows``."""
    return dict(_claims(rows, ANSWER_CLAIM))


def completion_recorded(card_id: str, rows: Sequence[Any]) -> bool:
    """Was a completion of assessment Card ``card_id`` ever recorded, whether or not its row is still there?"""
    return bool(completions_of(card_id, rows)) or card_id in dict(_claims(rows, COMPLETION_CLAIM))


def completed_before(card_id: str, rows: Sequence[Any]) -> bool:
    """Was assessment Card ``card_id`` ever reported or recorded complete under `ASSESSMENT_CONTRACT`?"""
    reported_rows = [r for r in rows if isinstance(r, Mapping) and r.get("decision") == REPORT_ASSESSMENT]
    return completion_recorded(card_id, rows) or card_id in {str(r.get("card_id")) for r in reported_rows}


def run_problem(card_id: str, run_id: Any, runs: Any) -> str:
    """Why run ``run_id`` of assessment Card ``card_id``, as the board holds it, is not the Factonio worker's successful
    run (``""``: it is, or ``runs`` do not say)."""
    run = next((r for r in runs or () if isinstance(r, Mapping) and r.get("id") == run_id), None)
    bad = run is not None and (contradicted(run) or run.get("profile", WORKER_PROFILE) != WORKER_PROFILE)
    return f"run {run_id} of assessment Card {card_id} no longer reads as the Factonio worker's completed run" if bad else ""


def completion_terms(card_id: str, run_id: Any, result_sha256: Any, creation: Sequence[Mapping[str, Any]]
                     ) -> dict[str, Any]:
    """What the trusted completion of run ``run_id`` of assessment Card ``card_id`` binds, sealed: that run, the digest
    of its exact result and the digest of the Card's own ``creation`` rows (its episode: scope, Build, trigger, counts,
    governing runs, mandatory ids and registered target). Digests only: no report text."""
    terms = {"contract": ASSESSMENT_CONTRACT, "assessment_run_id": run_id, "result_sha256": result_sha256,
             "creation_sha256": sealed_digest([[r.get("repo_slug"), r.get("evidence")] for r in creation])}
    return {**terms, "completion_sha256": sealed_digest([card_id, terms])}


# Who writes a `COMPLETE_ASSESSMENT` row, and the one outcome it is written for.
COMPLETION_ACTOR, COMPLETION_RESULT = "factonio", "completed"


def _completed_run(row: Mapping[str, Any]) -> Optional[int]:
    ev = row.get("evidence")
    run = ev.get("assessment_run_id") if isinstance(ev, Mapping) else None
    return run if type(run) is int else None


def _intact_completion(card_id: str, row: Mapping[str, Any], creation: Sequence[Mapping[str, Any]]) -> bool:
    """Is ``row`` a whole trusted completion of this very episode: written by Factonio, for the Repository and Workstream of the
    Card's ``creation``, of a run that completed, with the terms it was sealed with?"""
    scope = {(r.get("repo_slug"), r.get("workstream")) for r in creation}
    ev = row.get("evidence")
    return isinstance(ev, Mapping) and scope == {(row.get("repo_slug"), row.get("workstream"))} and row.get("actor") == COMPLETION_ACTOR \
        and row.get("result") == COMPLETION_RESULT \
        and ev == completion_terms(card_id, _completed_run(row), ev.get("result_sha256"), creation)


def completion_problem(card_id: str, run_id: Any, result_sha256: Any, creation: Sequence[Mapping[str, Any]],
                       rows: Sequence[Any]) -> str:
    """Why the result ``result_sha256`` of run ``run_id`` is not the one that run was recorded to complete with
    (``""``: it is). Neither a missing nor a contradicting record is ever rebuilt from what the Card holds now. An
    intact record of an earlier run says nothing about this one; a damaged one (which run it was is then unproven)
    contradicts the Card's whole history."""
    stated = completions_of(card_id, rows)
    broken = [r for r in stated if not _intact_completion(card_id, r, creation)]
    if broken:
        return (f"a completion record of assessment Card {card_id} no longer holds this Repository's trusted, successful "
                "completion as it was recorded")
    mine = [r["evidence"] for r in stated if _completed_run(r) == run_id]
    if not mine:
        return f"the completion of run {run_id} of assessment Card {card_id} was never recorded, or that record is lost"
    claimed = [row_id for cid, row_id in _claims(rows, COMPLETION_CLAIM) if cid == card_id]
    if claimed and claimed[-1] not in {str(r.get("id")) for r in stated}:
        return f"assessment Card {card_id} completed again after run {run_id}, but the record of that completion is lost"
    return "" if all(e["result_sha256"] == result_sha256 for e in mine) else \
        f"run {run_id} of assessment Card {card_id} no longer holds the result and episode recorded when it completed"


def later_completion(card_id: str, run_id: Any, rows: Sequence[Any]) -> Optional[int]:
    """The newest run after ``run_id`` that assessment Card ``card_id`` was recorded to complete, whether or not the
    board still holds it: losing that run never makes an older one the newest again."""
    found = [run for r in completions_of(card_id, rows) if (run := _completed_run(r)) is not None]
    return max(found) if found and type(run_id) is int and max(found) > run_id else None


# --- What a completing run must have reported ----------------------------------------------------------------------


_HOST_FIELDS = frozenset({"worker_session_id"})  # what Hermes itself adds to a completion that reported nothing


def reported(meta: Mapping[str, Any]) -> bool:
    """Did a completing run report anything? An empty object, or only empty values, is no completion evidence."""
    return any(v not in (None, "", [], {}) for k, v in meta.items() if k not in _HOST_FIELDS)


SPAWN_VERIFY = "spawn_verify"  # the Decision Trail transition recording a verification round and its panel's Cards


def panel_lane_cards(rows: Sequence[Any]) -> dict[tuple[str, str], set[str]]:
    """``{(panel id, lane): the Verify Cards recorded for it}`` from the `SPAWN_VERIFY` ``rows``: a member the board
    lost is still a member."""
    out = dict[tuple[str, str], set[str]]()
    stated = [r["evidence"] for r in rows if isinstance(r, Mapping) and r.get("decision") == SPAWN_VERIFY
              and isinstance(r.get("evidence"), Mapping)]
    for ev in stated:
        for member in ev["panel_lanes"] if isinstance(ev.get("panel_lanes"), list) else ():
            for lane in ("code", "behavior"):
                cid = member.get(f"verify_{lane}_task_id") if isinstance(member, Mapping) else None
                if isinstance(cid, str) and cid:
                    out.setdefault((str(ev.get("panel_id")), lane), set()).add(cid)
    return out


_COUNTS_LABEL = "- Retry assessment:"
_COUNTS_RE = re.compile(rf"{_COUNTS_LABEL} retries ([0-9]{{1,9}}) of ([0-9]{{1,9}}|None)")


def _count(value: Any) -> bool:
    return value is None or type(value) is int and value >= 0


def _recorded_counts(records: Sequence[Mapping[str, Any]]) -> list[tuple[Any, Any]]:
    evidence = [r["evidence"] for r in records if isinstance(r.get("evidence"), Mapping)]
    return [(e.get("retries_used"), e.get("max_retries")) for e in evidence if "retries_used" in e or "max_retries" in e]


def _stamped_counts(header: str) -> Optional[list[tuple[Any, Any]]]:
    """The stop counts each display line of the header states; ``None`` when one is there but malformed or oversized."""
    found = [_COUNTS_RE.fullmatch(line) for line in header_lines(header, _COUNTS_LABEL)]
    pairs = [(int(m[1]), None if m[2] == "None" else int(m[2])) for m in found if m is not None]
    return pairs if len(pairs) == len(found) else None


def counts_agree(header: str, records: Sequence[Mapping[str, Any]]) -> bool:
    """Do the stop counts an assessment Card's creation ``records`` state agree with each other and with every
    display line of its header, each one readable? A lost line, or a legacy record without counts, contradicts
    nothing. A record that states its trigger, and any record of a `governed` Card, always stated both counts: without
    them they are lost, whatever the header still shows."""
    recorded, stamped = _recorded_counts(records), _stamped_counts(header)
    if stamped is None or not all(_count(v) for pair in recorded for v in pair):  # before any hashing: any JSON value
        return False
    stated = [e for r in records if isinstance(e := r.get("evidence"), Mapping)]
    newer = governed(header)
    if newer and not stated or any(type(e.get("retries_used")) is not int or "max_retries" not in e
                                   for e in stated if newer or "trigger" in e):
        return False
    return len({*recorded, *stamped}) <= 1


def stop_counts(header: str, records: Sequence[Mapping[str, Any]] = ()) -> tuple[Optional[int], Optional[int]]:
    """``(Retries used, Retry limit)`` when an assessment Card's episode stopped the Unit: its append-only creation
    ``records``'; ``(None, None)`` when they state none or conflict with the header (`counts_agree`). The header, which
    can be edited, only ever contradicts them: it is never the source, and today's settings never fill in."""
    recorded = _recorded_counts(records)
    return recorded[0] if recorded and counts_agree(header, records) else (None, None)


# --- The Builds charged to an owner decision ----------------------------------------------------------------------


SPAWN_BUILD = "spawn_build"  # the Decision Trail transition recording each Build Card and the decision it spends
_CHARGE_LABEL = "- Retry decision:"


class Charged(NamedTuple):
    """One Build Card as its charge is read: its id, trusted header, the one decision that header is stamped with and
    whether it completed without any recorded run."""

    id: str
    header: str
    stamp: Optional[str]
    runs_lost: bool = False


def _spawned_builds(rows: Sequence[Any], repo_slug: Any, unit: Optional[str]) -> list[tuple[str, Any]]:
    """``(Build Card id, the decision its creation record charged)`` of each of this Unit's `SPAWN_BUILD` ``rows``."""
    found = [r for r in rows if isinstance(r, Mapping) and r.get("decision") == SPAWN_BUILD
             and r.get("repo_slug") == repo_slug and isinstance(r.get("evidence"), Mapping)]
    return [(str(r.get("card_id")), r["evidence"].get("retry_decision_id")) for r in found
            if r["evidence"].get("unit") == unit]


def charge_problem(builds: Sequence[Charged], rows: Sequence[Any], known: Collection[str], governing: Optional[str], *,
                   repo_slug: Any, unit: Optional[str]) -> str:
    """Why the Builds charged to the ``governing`` decision cannot be counted (``""``: they can): a Build's
    ``- Retry decision:`` stamp is lost, repeated or not the decision its append-only creation record charged, such a
    Build is gone, or the newest one is stamped with a decision not ``known`` any more. A Build that concerns only
    older decisions is no veto."""
    charged = dict[str, set[str]]()
    for cid, decision in _spawned_builds(rows, repo_slug, unit):
        if decision:
            charged.setdefault(cid, set()).add(str(decision))
    for b in builds:
        named, lines = charged.pop(b.id, set()), header_lines(b.header, _CHARGE_LABEL)
        whole = len(lines) == (b.stamp is not None) and named <= {b.stamp}
        concerns = b is builds[-1] or not named and b.stamp is None or governing in {b.stamp, *named}
        if not whole and concerns:
            return f"which decision Build {b.id} was created under cannot be read"
    gone = [cid for cid, named in charged.items() if governing in named]
    if gone:
        return f"Build {gone[0]}, created under decision {governing}, is gone"
    last = builds[-1].stamp if builds else None
    return f"decision {last}, which the newest Build was created under, cannot be read" \
        if last is not None and last not in known else ""


def interval_problem(builds: Sequence[Charged], rows: Sequence[Any], governing: str, *, assessed: Any, opened: str,
                     repo_slug: Any, unit: Optional[str]) -> str:
    """Why the Builds since the ``governing`` decision's assessment cannot be counted (``""``: they can). That
    assessment (Card ``opened``) held every repair of Build ``assessed`` until the decision, so each later Build was
    created under it: one that does not say so, that lost its runs or that ``rows`` record but the board lost is an
    unexplained gap, never ordinary work, whatever is left of the record that charged it."""
    ids = [b.id for b in builds]
    if str(assessed) not in ids:
        return f"Build {assessed}, which the assessment of decision {governing} was opened on, is gone"
    for b in builds[ids.index(str(assessed)) + 1:]:
        if b.stamp != governing:
            return f"which decision Build {b.id} was created under cannot be read"
        if b.runs_lost:
            return f"the runs of Build {b.id}, created under decision {governing}, are gone"
    since = next((n for n, r in enumerate(rows) if isinstance(r, Mapping) and str(r.get("card_id")) == opened), len(rows))
    gone = [cid for cid, _ in _spawned_builds(rows[since:], repo_slug, unit) if cid not in ids]
    return f"Build {gone[0]}, created after the assessment of decision {governing}, is gone" if gone else ""
