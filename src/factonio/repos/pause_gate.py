"""The checks every forge write runs first: publish, land and restack refuse while their Workstream is paused (#476),
refuse ``state_unknown`` while its state cannot be established, and refuse ``integration_unavailable`` for a
Workstream bound to an integration branch (#741), whose deliveries must never reach these direct paths.

The Workstream is the caller's explicit one, else every Workstream whose Build Card recorded the target (its branch
or Change) and, for a Change number, every Workstream a ``publish_change`` Trail row that created that Change names or
whose Build Card recorded that row's branch (a local-first Build records only its branch). Whoever is named, those are
checked too, and so is every other owner of the work: one that ever had the delivered branch as its integration branch
(`branch_owners`) or verified it. Each is checked through the creation gate's own state read
(`store_kanban.forge_gate_refusal`). Reads only: nothing here records, holds or creates anything.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional

from ..config.config import get_repo, kanban_spawn_lock, repos_store_lock
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.store_kanban import CardStateUnknown, forge_gate_refusal, resolve_kanban_db_path, task_workstream
from ..foundation.validators import DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST
from ..foundation.vocabulary import (
    BINDING_FORK_KEY, VERIFY_PHASES, StateUnknown, on_fork,
)
from ..trail import query_decisions_in_append_order, read_trail_snapshot
from ..trail.audit import ACTIVE_DV_SQL
from ..trail.decisions import workstream_repos_on_conn
from ..trail.integration import binding_rows_on, recorded_at, recorded_before, workstreams_naming_branch
from ..trail.store import (
    WorkstreamUnrecorded, query_trail_ro, resolve_db_path, row_to_dict, trail_db_exists, trail_health,
)
from ..verification.delivery_target import DeliveryBinding, DeliveryDecision, DeliveryRefused, governing, recorded_binding
from ..verification.panel import (
    card_targets, local_branch_verification_status, parse_json_dict, parse_unit_slug, verdict_bucket,
)
from ..verification.pause import card_phase, card_target_head, round_lane_ids
from ..verification.rounds import RoundSubject, SubjectClaim
from .build_records import board_builds, board_checks, recorded_target
from .git_ops import repo_host, verify_commit
from .mechanical_checks import mechanical_checks_stand_in
from .round_scope import read_landing_round

UNIDENTIFIED_REPO = "an unidentified repository"  # the source of a Change whose forge does not name it
_READ_ERRORS = (StateUnknown, sqlite3.Error, OSError, ValueError, subprocess.SubprocessError)


def records_change(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: Optional[str], change: Any) -> bool:
    """Whether a Build Card recorded ``change`` (a branch name, or a Change number) of ``repo``: in its trusted stamp
    or handoff, or as its worktree branch. A Build that recorded no repository matches any, and one whose recorded
    target cannot be parsed matches too (its Workstream is then checked: fail closed)."""
    try:
        handoff, pr, target = recorded_target(task, runs)
    except (TypeError, ValueError):
        return True
    recorded = {str(r).lower() for r in (target["repo"], handoff.get("repo"), (pr or {}).get("repo")) if r}
    if repo is not None and recorded and repo.lower() not in recorded:
        return False
    if isinstance(change, str):
        return change in {target["branch"], handoff.get("branch"), task.get("branch_name")}
    return change in {target["pr_number"], (pr or {}).get("number"), handoff.get("pr_number")}


def _active_rows(repo: str, decision: str) -> list[dict[str, Any]]:
    """Every active ``decision`` row of ``repo`` (any spelling its rows carry), newest first; `CardStateUnknown` when
    `trail.db` is missing or unhealthy (`trail_health`: a row there may link the Change). Never creates it."""
    entry = get_repo(repo)
    spellings = sorted({str((entry or {}).get("slug") or ""), repo, repo.lower()} - {""})
    path = resolve_db_path(None)
    problem = trail_health(path, write_probe=False)
    if problem is not None:
        raise CardStateUnknown(f"the Decision Trail {path.name} is {problem}")
    sql = ACTIVE_DV_SQL.format(decisions="?", where=f"AND d.repo_slug IN ({', '.join('?' * len(spellings))})")
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return [row_to_dict(r) for r in conn.execute(sql, [decision, *spellings])]


def _published(repo: Optional[str], change: Any) -> tuple[set[str], set[str]]:
    """``(Workstreams, branches)`` named by every active ``publish_change`` row of ``repo`` that created Change number
    ``change``; `CardStateUnknown` when the Repository registry or `trail.db` cannot be read (a row there may link it).
    """
    if isinstance(change, bool) or not isinstance(change, int) or not repo:
        return set(), set()
    try:
        rows = _active_rows(repo, "publish_change")
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the Decision Trail publish records are unreadable ({exc})") from None
    links = [r["evidence"] | {"workstream": r["workstream"]} for r in rows
             if isinstance(r["evidence"], dict) and r["evidence"].get("change_id") == change
             and not on_fork(r["evidence"])]
    return ({str(e["workstream"]) for e in links if e["workstream"]},
            {e["branch"] for e in links if isinstance(e.get("branch"), str)})


def recording_workstreams(repo: Optional[str], change: Any) -> list[str]:
    """Every Workstream whose Build Card (any status) recorded ``change`` of ``repo``, or, for a Change number, that
    a ``publish_change`` row creating it names or whose Build recorded that row's branch (`_published`), sorted;
    `CardStateUnknown` when the board or the Trail is missing, unreadable or corrupt (a record there may name it)."""
    named, branches = _published(repo, change)
    try:
        builds, runs = board_builds()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is unreadable ({exc})") from None
    targets = [change, *sorted(branches)]
    return sorted(named | {task_workstream(b) for b in builds
                           if any(records_change(b, list(runs.get(b["id"]) or []), repo, t) for t in targets)})


def fork_context(entry: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    """The canonical fork settings a binding records and is later compared with; ``None`` when ``entry`` names no fork
    on a forge or its stored settings are unusable."""
    if entry is None:
        return None
    names = [entry.get(key) for key in ("integration_remote", "integration_repo")]
    try:
        forge, host = resolve_repo_forge_id(entry), repo_host(entry)
    except ValueError:
        return None
    if forge == "local" or not all(isinstance(name, str) and name for name in names):
        return None
    default = DEFAULT_GITLAB_HOST if forge == "gitlab" else DEFAULT_GITHUB_HOST
    return {"forge": forge, "host": host or default, "upstream": str(entry.get("repo") or "").lower(),
            "remote": str(names[0]), "repo": str(names[1]).lower()}


def recorded_workstream(workstream: str) -> tuple[DeliveryBinding, str]:
    """``(binding, Repository slug or "")`` the Decision Trail records, without the board's state check; an unreadable
    Trail or registry is ``unknown``."""
    path, rows, slug = resolve_db_path(None), list[dict[str, Any]](), ""
    try:
        if trail_db_exists(path):
            with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
                slug = workstream_repos_on_conn(conn, [workstream], any_decision=True).get(workstream, "")
                rows = binding_rows_on(conn, workstream)
        entry = get_repo(slug) if slug else None
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", workstream, reason=str(exc)), ""
    return recorded_binding(workstream, rows, fork_context(entry)), slug


def workstream_binding(workstream: str, action: str = "delivering", paused: Optional[dict[str, str]] = None,
                       *, only_verified: bool = False) -> DeliveryBinding:
    """The recorded binding of ``workstream``; ``unknown`` when its board or Trail state cannot be established. Why a pause
    refuses ``action`` on its work is added to ``paused``. One that ``only_verified`` the work and that the Trail never
    recorded was neither bound nor paused."""
    try:
        refusal = forge_gate_refusal(workstream, action)
    except WorkstreamUnrecorded as exc:
        return recorded_workstream(workstream)[0] if only_verified else DeliveryBinding("unknown", workstream, reason=str(exc))
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", workstream, reason=str(exc))
    if refusal is not None and paused is not None:
        paused[workstream] = refusal
    return recorded_workstream(workstream)[0]


def worker_push_refusal(workstream: str) -> Optional[str]:
    """Why a worker of ``workstream`` must not write to a forge, whatever its Card was created with: the Workstream is
    bound to an integration branch, or that cannot be established. ``None`` for an unbound one."""
    bind = recorded_workstream(workstream)[0]
    if bind.state == "unbound":
        return None
    why = f"is bound to integration branch {bind.branch!r} of its fork" if bind.state == "bound" else \
        f"has an unknown integration branch (state_unknown: {bind.reason})"
    return f"Workstream {workstream!r} {why}, so its Builds stay local-only and never push or open a Change."


def branch_owners(repo: Optional[str], branch: Any) -> list[str]:
    """The Workstreams of ``repo`` that ever had ``branch`` as their integration branch on this board, whatever they are
    bound to now: delivering it is delivering their work, and a clear or a move does not make what it holds somebody
    else's. One that only another board recorded with it counts while it names the branch, or may (its binding cannot be
    read)."""
    board = os.path.realpath(resolve_kanban_db_path())
    return [name for name, rows in _naming(repo, branch).items()
            if any(row.get("board") in (None, board) for row in rows) or _named_now(name, branch)]


def _naming(repo: Optional[str], branch: Any) -> dict[str, list[dict[str, Any]]]:
    entry = get_repo(repo) if repo and isinstance(branch, str) else None
    return {} if entry is None else workstreams_naming_branch(str(entry["slug"]), branch)


def _named_now(workstream: str, branch: str) -> bool:
    bind = recorded_workstream(workstream)[0]
    return bind.branch == branch or (bind.state == "unknown" and bind.branch is None)


def governing_binding(named: Optional[str], repo: Optional[str], change: Any,
                      source: Optional[ChangeSource] = None) -> DeliveryBinding:
    """The integration binding governing ``change`` of ``repo``: that of the ``named`` Workstream or of any Workstream
    recorded for the Change or that owns that very branch (`branch_owners`), so naming another Workstream (or none) never
    hides a binding.
    ``unknown`` wins over ``bound``, which wins over ``unbound``. A missing ``change`` checks only ``named``. ``source``:
    where a numbered Change comes from, whose owners (`_source_owners`) then count too."""
    try:
        read = _Owners("delivering", {}, {})
        return governing(_with_owners(_change_bindings(named, repo, change, read=read),
                                      _source_owners(repo, change, source, read)))
    except _READ_ERRORS as exc:
        return _unreadable(named, exc)


def _unreadable(named: Optional[str], exc: Exception) -> DeliveryBinding:
    return DeliveryBinding("unknown", getattr(exc, "workstream", None) or named, reason=str(exc))


class _Owners(NamedTuple):
    """The Workstreams read so far for one decision about ``action``, each once: its binding, and why it is ``paused``."""

    action: str
    bindings: dict[str, DeliveryBinding]
    paused: dict[str, str]


def _change_bindings(named: Optional[str], repo: Optional[str], change: Any, claim: Optional[SubjectClaim] = None, *,
                     read: _Owners) -> list[DeliveryBinding]:
    """The bindings of ``named``, of every Workstream recorded for ``change`` or owning it (`branch_owners`), and of those
    that only verified it (a named branch delivery reads the named one's Cards only)."""
    names, verified = [named] if named else [], set[str]()
    if change:
        names += [*recording_workstreams(repo, change), *branch_owners(repo, change)]
        if repo and not (named and isinstance(change, str)):
            verified = _proof(repo, change, claim).workstreams().difference(names)
    found = [*dict.fromkeys(names), *sorted(verified)]
    for name in found:
        if name not in read.bindings:
            read.bindings[name] = workstream_binding(name, read.action, read.paused, only_verified=name in verified)
    return [read.bindings[name] for name in found]


class ChangeSource(NamedTuple):
    """The ``branch`` and ``repo`` a numbered Change comes from, as its forge reports them (``None``: it does not say)."""

    branch: Any
    repo: Any


class LiveChange(NamedTuple):
    """A Change read from its forge: where it comes from and, when it is about to land, why its own Verification does not
    pass at a head (`publish_verify.verify_state_refusal`)."""

    source: ChangeSource
    unverified: Optional[Callable[..., Optional[str]]] = None


def _source_owners(repo: Optional[str], change: Any, source: Optional[ChangeSource], read: _Owners
                   ) -> list[DeliveryBinding]:
    """The bindings of every Workstream whose work the ``source`` branch of a numbered Change is: those a delivery of that
    branch itself belongs to. In the fork, one it was recorded with, or ``repo``: the same name in any other repository is
    somebody else's."""
    if source is None or not repo or not isinstance(change, int) or not isinstance(source.branch, str) or not source.branch:
        return []
    naming = _naming(repo, source.branch)
    own = {repo.lower(), str((get_repo(repo) or {}).get("integration_repo") or repo).lower()}

    def forks(bind: DeliveryBinding) -> set[str]:
        recorded = [row.get(BINDING_FORK_KEY) for row in naming.get(str(bind.workstream), [])]
        return own | {str(f.get("repo")).lower() for f in (*recorded, {"repo": bind.fork_repo}) if isinstance(f, Mapping)}

    return [b for b in _change_bindings(None, repo, source.branch, read=read)
            if not source.repo or not b.fork_repo or str(source.repo).lower() in forks(b)]


def _fork_publishers(fork: str, change: Any, branch: str) -> list[str]:
    """The Workstreams a ``publish_change`` row names for ``change`` of repository ``fork``, or for any Change it has from
    ``branch``. The rows name the repository a Change is in, so an upstream Change of the same number is another one."""
    rows = query_decisions_in_append_order(("publish_change",), workstream=None)
    found = [(str(r["workstream"] or ""), r["evidence"]) for r in rows if isinstance(r["evidence"], Mapping)]
    return sorted({name for name, ev in found if name and str(ev.get("repo") or "").lower() == fork.lower()
                   and ev.get("change_id") and (ev["change_id"] == change or ev.get("branch") == branch)})


def require_active_fork_owners(repo: str, fork: str, change: Any, branch: str) -> None:
    """`DeliveryRefused` when landing ``change`` of ``fork`` from its ``branch`` would deliver the work of a paused Workstream,
    whoever asks, or when that cannot be established. The owners are those of ``branch`` recorded for ``repo`` or for the
    fork itself, and whoever published it there; ``change`` is never looked up as a number of ``repo``."""
    read = _Owners("landing", {}, {})
    _require_active(branch, read, lambda: [*_source_owners(repo, change, ChangeSource(branch, fork), read),
                                           *_fork_owners(fork, change, branch, read)])


def require_active_release_owners(repo: str, fork: str, change: Any, branch: str) -> None:
    """`require_active_fork_owners` of delivering the integration ``branch`` of ``fork`` to ``repo``: also whoever ever had
    that branch, and those recorded for upstream ``change`` (a branch name before there is one)."""
    read = _Owners("delivering", {}, {})
    _require_active(branch, read, lambda: [*(b for named in dict.fromkeys((branch, change))
                                             for b in _change_bindings(None, repo, named, read=read)),
                                           *_fork_owners(fork, None, branch, read)])


def _fork_owners(fork: str, change: Any, branch: str, read: _Owners) -> list[DeliveryBinding]:
    return [*_change_bindings(None, fork, branch, read=read),
            *(b for name in _fork_publishers(fork, change, branch) for b in _change_bindings(name, None, None, read=read))]


def _require_active(branch: str, read: _Owners, find: Callable[[], list[DeliveryBinding]]) -> None:
    try:
        owners = find()
    except _READ_ERRORS as exc:
        owners = [_unreadable(None, exc)]
    for owner in owners:
        if owner.workstream in read.paused:
            raise DeliveryRefused("workstream_paused", read.paused[owner.workstream].rstrip("."))
    bind = governing(owners)
    if bind.state == "unknown":
        raise DeliveryRefused("state_unknown", f"state_unknown: who owns branch {branch!r} cannot be established ({bind.reason})")


def _with_owners(found: list[DeliveryBinding], owners: list[DeliveryBinding]) -> list[DeliveryBinding]:
    """``found`` and those of ``owners`` it does not name yet: a Workstream counts once."""
    names = {b.workstream for b in found}
    return [*found, *(b for b in owners if b.workstream not in names)]


class _Proof(NamedTuple):
    """The Verification records that may vouch for a Change: its own newest round, else its own Check Cards; for a branch,
    or a Change without either, those of ``branches`` (published as it, or its live source), by any commit. All of the one
    Unit the caller's claim names or the records prove (`round_scope`), when there is one; ``foreign`` are the Check Cards
    of others there. ``runs`` are those of every Check Card."""

    rounds: list[dict[str, Any]]
    cards: list[dict[str, Any]]
    branches: set[str]
    runs: Mapping[str, list[dict[str, Any]]]
    foreign: frozenset[str] = frozenset()

    def workstreams(self) -> set[str]:
        return {str(r["workstream"]) for r in self.rounds if r["workstream"]} | {task_workstream(c) for c in self.cards} - {""}


def _check_target(card: Mapping[str, Any], runs: list[dict[str, Any]]) -> tuple[str, Any]:
    """``(repository, branch or Change number)`` a Check Card judges, as the delivery gate reads it."""
    try:
        pr, local = card_targets(dict(card), runs)
    except (TypeError, ValueError):
        return "", None  # the gate reads no target in it either
    target = local or pr or {}
    return str(target.get("repo") or "").lower(), target.get("branch", target.get("number"))


def _other_unit(subject: Optional[RoundSubject], workstream: str, unit: Any) -> bool:
    return subject is not None and (workstream not in ("", subject.workstream) or unit not in (None, subject.unit))


def _proof(repo: str, change: Any, claim: Optional[SubjectClaim] = None, source: Optional[str] = None) -> _Proof:
    full = str((get_repo(repo) or {}).get("repo") or repo).lower()
    named = isinstance(change, str)
    found = read_landing_round(repo, {"branch" if named else "pr_number": change}, claim)
    if not found.readable:
        raise CardStateUnknown("the Verification records are unreadable")
    subject = found.subject if found.refusal is None else None
    cards, runs = board_checks()
    targets = [(card, _check_target(card, list(runs.get(card["id"]) or []))) for card in cards]
    foreign = frozenset(str(c["id"]) for c in cards if _other_unit(subject, task_workstream(c), parse_unit_slug(c["body"])))
    rounds = [r for r in (_active_rows(repo, "spawn_verify") if trail_db_exists(resolve_db_path(None)) else [])
              if isinstance(r["evidence"], dict) and not _other_unit(subject, str(r["workstream"] or ""), r["evidence"].get("unit"))]
    branches = {change}
    if not named:
        own = [] if found.linked else [r for r in rounds if r["evidence"].get("pr_number") == change][:1]
        checks = [] if own or found.linked else [c for c, target in targets if target == (full, change) and c["id"] not in foreign]
        if own or checks:
            return _Proof(own, checks, set(), runs, foreign)
        branches = _published(repo, change)[1] | ({source} if source else set())
    return _Proof([r for r in rounds if r["evidence"].get("branch") in branches],
                  [c for c, (where, name) in targets if where == full and name in branches and c["id"] not in foreign],
                  branches, runs, foreign)


def _passed_since(proof: _Proof, full: str, branch: str, sha: str, workstream: Optional[str], decision: str) -> bool:
    """Whether local verification of exactly ``branch`` at ``sha`` passes, and would on the Cards made after ``decision``
    alone: named only by rounds recorded after it, or by none and created after it (Card times are whole seconds, so one
    of the very second of the decision counts as earlier). An older Card never fills in for an archived newer one."""
    status = local_branch_verification_status(resolve_kanban_db_path(), repo=full, branch=branch, head_sha=sha,
                                              workstream=workstream, exclude=proof.foreign)
    if status["verified"] is not True:
        return False
    since, before = recorded_at(decision), [r for r in proof.rounds if recorded_before(str(r["id"]), decision)]
    after = [r for r in proof.rounds if r not in before]
    fresh = {str(c["id"]) for c in proof.cards if float(c["created_at"] or 0) > since}
    fresh |= {card for r in after for card in round_lane_ids(r["evidence"])}
    fresh -= {card for r in before for card in round_lane_ids(r["evidence"])}
    panel = {str(lane["task_id"]) for lane in status["lanes"] if lane["panel_id"] and lane["panel_id"] == status["panel_id"]}
    if panel and panel <= fresh:
        return True
    passed = {str(lane["task_id"]): lane["phase"] for lane in status["lanes"] if str(lane["task_id"]) in fresh
              and not lane["panel_id"] and lane["status"] == "done" and verdict_bucket(lane["verdict"]) == "pass"}
    if set(passed.values()) == set(VERIFY_PHASES):
        return True
    return mechanical_checks_stand_in(after, {card for card, phase in passed.items() if phase == "verify-code"},
                                      branch=branch, base_branch=status["base_branch"], sha=sha)


def _verified_head(card: Mapping[str, Any], runs: list[dict[str, Any]]) -> Any:
    """The commit a Check Card was created for, else the one its latest run names."""
    return card_target_head(card["body"]) or parse_json_dict(runs[-1]["metadata"] if runs else None).get("head_sha")


def _cards_outdated(proof: _Proof, head: Optional[str], decision: str) -> bool:
    """Whether the newest Check Cards of any phase were made before ``decision`` (Card times are whole seconds, so a tie
    counts as earlier) or did not verify exactly ``head``."""
    phases: dict[Optional[str], list[dict[str, Any]]] = {}
    for card in proof.cards:
        phases.setdefault(card_phase(card), []).append(card)
    for cards in phases.values():
        newest = max(float(c["created_at"] or 0) for c in cards)
        deciding = [c for c in cards if float(c["created_at"] or 0) == newest]
        if newest <= recorded_at(decision) or (head is not None and any(
                _verified_head(c, proof.runs.get(c["id"]) or []) != head for c in deciding)):
            return True
    return False


def _outdated(proof: _Proof, named: Optional[str], repo: str, change: Any, head: Optional[str], decision: str) -> bool:
    """Whether nothing in ``proof`` that passes for the delivered commit was made after ``decision``. A Change's own
    round or Cards must be newer and, once ``head`` is known, name exactly it (a patch-equivalent rebase needs its own
    round); `_stale_proof` judges their outcome. A Change without them is judged once ``head`` is known, and a branch
    that was never verified is left to the delivery gate."""
    if not proof.branches and proof.rounds:
        newest = proof.rounds[0]
        return recorded_before(str(newest["id"]), decision) or head not in (None, newest["evidence"].get("head_sha"))
    if not proof.branches and proof.cards:
        return _cards_outdated(proof, head, decision)
    entry = get_repo(repo) or {}
    full, path, scope = str(entry.get("repo") or repo), entry.get("path"), None
    if isinstance(change, str):
        if not (proof.rounds or proof.cards):
            return False
        scope, head = named, verify_commit(Path(path), f"refs/heads/{change}") if path else None
    elif head is None:
        return False
    return head is None or not any(_passed_since(proof, full, branch, head, scope, decision) for branch in proof.branches)


def _stale_proof(found: list[DeliveryBinding], named: Optional[str], repo: Optional[str], change: Any,
                 head: Optional[str], live: Optional[LiveChange], source: Optional[str],
                 claim: Optional[SubjectClaim]) -> Optional[str]:
    """The Workstream of ``found`` whose newest integration branch change left ``change`` without current proof: what
    passed before it was for another destination. A ``live`` numbered Change's own newer round must pass by now: one that is
    pending or rejected never lends its age to an earlier pass. ``source``: its live branch,
    when that is a Workstream's, whose passes at this very commit then count; a Change with no other proof waits for
    that reading."""
    changed = [(str(b.workstream), b.decision) for b in found if b.decision]
    if not changed or not repo or not change:
        return None
    proof = _proof(repo, change, claim, source)
    if live is None and not (proof.rounds or proof.cards or proof.branches):
        return None
    unverified = None if live is None else live.unverified
    if unverified is not None and isinstance(change, int) and unverified(repo, change, head_sha=head, claim=claim) is not None:
        return changed[0][0]
    return next((ws for ws, decision in changed if _outdated(proof, named, repo, change, head, decision)), None)


def _binding_refusal(named: Optional[str], repo: Optional[str], change: Any, action: str, head: Optional[str],
                     live: Optional[LiveChange], claim: Optional[SubjectClaim]) -> Optional[dict[str, Any]]:
    stale, read = None, _Owners(action, {}, {})  # every decision below judges the same owners
    try:
        found = _change_bindings(named, repo, change, claim, read=read)
        owners = _source_owners(repo, change, live and live.source, read)
        found = _with_owners(found, owners)
        for owner in found:
            if owner.workstream in read.paused:
                return {"workstream": owner.workstream, "error": read.paused[owner.workstream]}
        bind = governing(found)
        if bind.state == "unbound" and action in ("publishing", "landing"):
            stale = _stale_proof(found, named, repo, change, head, live, live.source.branch if live and owners else None,
                                 claim)
    except _READ_ERRORS as exc:
        bind = _unreadable(named, exc)
    if bind.state == "unbound":
        return None if stale is None else {
            "workstream": stale, "blocked_by": "verification_outdated",
            "error": f"Workstream {stale!r} changed its integration branch and this commit has not passed Verification "
                     f"since, so {action} it needs a new Verification round that passes"}
    if bind.state == "unknown":
        return {"workstream": bind.workstream, "blocked_by": "state_unknown",
                "error": f"state_unknown: the integration branch cannot be established ({bind.reason})"}
    return {"workstream": bind.workstream, "blocked_by": "integration_unavailable",
            "error": f"Workstream {bind.workstream!r} delivers through integration branch {bind.branch!r}: {action} it "
                     "directly is refused, and it never falls back to direct delivery"}


def forge_pause_refusal(workstream: Optional[str], repo: Optional[str], change: Any, action: str, *,
                        head: Optional[str] = None, live: Optional[LiveChange] = None,
                        claim: Optional[SubjectClaim] = None) -> Optional[dict[str, Any]]:
    """``{workstream, error}`` when ``action`` on ``change`` of ``repo`` is refused because a Workstream that owns the
    work is paused, whoever is named, plus ``blocked_by`` when its state cannot be established (``state_unknown``), it is
    bound to an integration branch (``integration_unavailable``) or that branch changed since the delivered commit passed Verification
    (``verification_outdated``); else ``None``. ``head``: the commit a numbered Change is landed at, without which its
    branch's proof is not judged yet (`live_head_refusal`); a branch is judged at its current commit. ``live``: the
    Change as its forge reports it, whose branch's integration owners count as its own, recorded or not. ``claim``: the
    Unit it is for."""
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    try:
        for name in [named] if named else recording_workstreams(repo, change):
            refusal = forge_gate_refusal(name, action)
            if refusal is not None:
                return {"workstream": name, "error": refusal}
    except StateUnknown as exc:
        return {"workstream": exc.workstream or named, "error": str(exc), "blocked_by": exc.blocked_by}
    return _binding_refusal(named, repo, change, action, head, live, claim or SubjectClaim(named))


def live_source_refusal(workstream: Optional[str], repo: str, change: int, action: str, gate: Mapping[str, Any]
                        ) -> Optional[dict[str, Any]]:
    """`forge_pause_refusal` of rewriting numbered ``change``, for the owners of the live branch its Merge Gate ``gate``
    read too (``{}``: not read yet)."""
    source = ChangeSource(gate.get("head_branch"), gate.get("head_repository"))
    return forge_pause_refusal(workstream, repo, change, action, live=LiveChange(source))


def consent_refusal(workstream: Optional[str], repo: Optional[str], change: Any, approved: Optional[str], check: str,
                    source: Optional[ChangeSource] = None) -> Optional[dict[str, Any]]:
    """Why the human approval of this delivery no longer counts, as refusal fields naming the policy ``check``: the
    integration branch governing it changed since. ``approved`` is the revision the approval names (``""``: never bound;
    ``None``: nothing was approved here, so nothing is compared)."""
    if approved is None or (governing_binding(workstream or None, repo, change, source).consent_revision or "") == approved:
        return None
    return {"check": check, "error": "the integration branch of its Workstream changed after the human approval; "
                                     "request a new approval"}


def bind_source_owners(decision: DeliveryDecision) -> DeliveryDecision:
    """``decision``, a landing with its branches bound, naming the integration binding of whoever owns the source branch
    too, as `consent_refusal` compares it at the merge. Local reads only."""
    route = decision.route
    source = ChangeSource(route.source_branch, None if route.source_repo == UNIDENTIFIED_REPO else route.source_repo)
    bind = governing_binding(route.workstream, route.registered_repo, dict(decision.terms)["change_id"], source)
    return replace(decision, route=replace(route, binding_revision=bind.consent_revision))


def live_head_refusal(claim: SubjectClaim, change: Any, pinned: Optional[str], approved: Optional[str],
                      unverified: Callable[..., Optional[str]], gate: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """`forge_pause_refusal` of landing ``change`` at the live head and from the live branch its Merge Gate ``gate`` read,
    the commit the merge is pinned to, then `consent_refusal`, as refusal fields. A head other than ``pinned`` is left to
    the gate's own mismatch refusal."""
    head, repo = gate.get("head_sha"), gate.get("repo")
    if pinned is not None and head != pinned:
        return None
    source = ChangeSource(gate.get("head_branch"), gate.get("head_repository"))
    refusal = forge_pause_refusal(claim.workstream, repo, change, "landing", head=head,
                                  live=LiveChange(source, unverified), claim=claim)
    if refusal is None:
        return consent_refusal(claim.workstream, repo, change, approved, "merge_policy", source)
    return {**refusal, "check": refusal.get("blocked_by") or "workstream_paused"}


@contextmanager
def delivery_held(refuse: Optional[Callable[[], Optional[dict[str, Any]]]]) -> Iterator[Optional[dict[str, Any]]]:
    """Judge ``refuse()`` again, last, and yield its refusal fields (``None``: deliver now) while no integration branch can
    be bound, changed or cleared: the locks those changes take, in their order (board, then registry), are held until the
    caller's forge calls return. A lock that cannot be taken refuses as ``state_unknown``."""
    with ExitStack() as held:
        try:
            held.enter_context(kanban_spawn_lock(resolve_kanban_db_path()))
            held.enter_context(repos_store_lock())
        except (StateUnknown, OSError) as exc:
            why = exc if isinstance(exc, StateUnknown) else "the repository registry cannot be locked"
            stale: Optional[dict[str, Any]] = {"check": "state_unknown", "blocked_by": "state_unknown", "error":
                                               f"state_unknown: the integration branch cannot be held for the delivery ({why})"}
        else:
            stale = None if refuse is None else refuse()
        yield stale
