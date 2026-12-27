"""Where the Units of a Workstream are delivered, for the `/v2` reads: its integration branch, each Unit's next step on the
owner's fork and the one combined release upstream.

`load` is the shell: one batched read of the binding and delivery rows of every projected Workstream, on the read's own
`trail.db` snapshot. `resolve` is pure: it gives each Unit row its ``offers``, the publish or land action of its next step
(disabled with the reason while something holds it, none while the policy is ``auto``), under the rules
`verification.delivery_target` decides by. An offer decides nothing: `repos.deliver_bound` judges everything again. An
unbound Workstream keeps the direct actions of `workstream_actions`; one whose binding is unknown gets none.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache, partial
from typing import Any, NamedTuple, Optional

from .. import trail
from ..config import config
from ..foundation.validators import MISSING, PRESENT
from ..foundation.vocabulary import format_change_ref, on_fork
from ..metrics.workstream_closure import SETTLED_CHANGE_STATES
from ..metrics.workstream_summary import change_lifecycle, publish_target, unit_gate_snapshot
from ..metrics.workstream_summary.core import local_round_current, low_text
from ..metrics.workstream_summary.holds import change_snapshot, unit_gate_hold
from ..repos import binding_fields, first_base_refusal, fork_base_seen, fork_context
from ..repos.publish_remote import contained_commits
from ..trail.reserved_rows import binding_rows_by_workstream, delivery_rows_on, fork_base_rows_on
from ..trail.store import trail_db_exists
from ..verification.delivery_target import DeliveryBinding, VerifyStage, proof_problem, recorded_binding, route_problem
from . import actions
from .served import served_text
from .watermark import has_table
from .workstream_units import (
    PublishBases, WorkstreamFacts, epoch_ms, land_block_reason, lifecycle_unit, publish_candidate, safe_card_id, specialist_hold,
)

FIELDS: tuple[str, ...] = ("integration_remote", "integration_repo", "integration_branch", "integration_publish_policy",
                           "integration_merge_policy", "binding_revision", "integration_state", "integration_error")
AWAITS_RELEASE = "awaits_release"
ASTRAY = "merged, but not into its base branch as far as confirmed"
_LINE_MAX = 80
_MERGED: Mapping[str, Any] = {"merged": True, "is_complete": True, "state": "merged", "badge": "Merged", "tone": "ok",
                              "specialist_review": None}
_UNKNOWN = "Integration branch unknown · Nothing can be delivered"
_NO_FIELDS: dict[str, Optional[str]] = {**dict.fromkeys(FIELDS), "integration_state": "unknown"}

Row = Mapping[str, Any]


class _Merge(NamedTuple):
    """One merged Change as its forge tells it: its head and the commit it ``landed`` as, each ``""`` when not known."""

    head: str
    landed: str

    @classmethod
    def of(cls, facts: Row, landed: str) -> _Merge:
        return cls(low_text(facts.get("head_sha")), low_text(facts.get(landed)))

    @property
    def commit(self) -> str:
        """What the branch it went into got from it."""
        return self.landed or self.head


@dataclass(frozen=True)
class Delivery:
    """One Workstream's binding (``bind``) and what was recorded under it, in append order. ``fork_repo``: the fork's
    canonical path; ``first_base``: why its missing integration branch may not be created (``""``: it may); ``high``: the
    Repository asks for a Panel round; ``contained``: which of some commits a release head contains (`contained_commits`)."""

    bind: DeliveryBinding = DeliveryBinding("unbound")
    fields: Mapping[str, Optional[str]] = field(default_factory=lambda: _NO_FIELDS)
    slug: str = ""
    upstream: str = ""
    forge: str = ""
    default_branch: str = "main"
    fork_repo: str = ""
    policies: Mapping[str, Optional[str]] = field(default_factory=dict)
    method: Optional[str] = None
    high: bool = False
    contained: Callable[[str, frozenset[str]], frozenset[str]] = lambda head, commits: frozenset()
    rounds: Sequence[Row] = ()
    published: Sequence[Row] = ()
    landed: Sequence[Row] = ()
    snapshots: Sequence[Row] = ()
    first_base: str = "its absence is not confirmed"

    @property
    def bound(self) -> bool:
        return self.bind.state == "bound"

    def publications(self, target: str) -> list[Row]:
        """The evidence of every publication on ``target`` under the current binding, oldest first."""
        return [ev for r in self.published if (ev := r["evidence"]).get("target") == target and type(ev.get("change_id")) is int
                and ev.get("binding_revision") == self.bind.revision]

    @property
    def fork_publications(self) -> list[Row]:
        """The evidence of every publication on the fork for its integration branch, under any binding, oldest first."""
        return [ev for r in self.published if (ev := r["evidence"]).get("target") == "integration" and type(ev.get("change_id")) is int
                and low_text(ev.get("target_repo")) == low_text(self.fork_repo) and ev.get("base_branch") == self.bind.branch]

    @property
    def released(self) -> bool:
        """Whether the last thing this binding landed was its combined release."""
        mine = [r["evidence"] for r in self.landed if r["evidence"].get("binding_revision") == self.bind.revision]
        return bool(mine) and not on_fork(mine[-1])

    def settled(self, gates: Any) -> bool:
        """Whether nothing collected on the fork still has to go upstream: the newest release is confirmed merged there, by
        its landing or by ``gates`` (the upstream snapshots), and the head of it or of an earlier one is or contains the
        commit of every merge on the fork. Only the commits tell: the fork's branch can be rewritten, or continued under
        another name, whatever merged first. One that Git cannot look at, or that a rewrite removed or copied, is still owed."""
        numbers = [r["evidence"].get("change_id") for r in self.published if r["evidence"].get("from_integration") is True]
        if not numbers or self.release_state(numbers[-1], gates) != "merged":
            return False
        owed = self._fork_merges()
        for head in dict.fromkeys(m.head for n in dict.fromkeys(reversed(numbers)) for m in self._release_merges(n, gates) if m.head):
            owed = {unit for unit in owed if head not in unit}
            if owed:
                found = self.contained(head, frozenset(unit.commit for unit in owed))
                owed = {unit for unit in owed if unit.commit not in found}
        return not owed

    def _fork_merges(self) -> set[_Merge]:
        """Every merge into an integration branch, as recorded or read. One read to have gone into another branch is none."""
        read = [s.get("merge") or {} for s in self.snapshots if s.get("state") == "merged"]
        return {*(_Merge.of(ev, "landed_sha") for r in self.landed if on_fork(ev := r["evidence"])),
                *(_Merge.of(merge, "merge_commit_sha") for merge in read if merge.get("base_branch") in (None, self.bind.branch))}

    def _release_merges(self, number: int, gates: Any) -> list[_Merge]:
        """The merge of upstream Change ``number`` into the branch it was published for, as its landings and its snapshot have
        it; none before it merged, nor when it went into another branch or it is not known which."""
        opened = next(reversed(self.release_publications(number)), {})
        read = change_snapshot(self._upstream_change(number), gates) or {}
        found = [(ev, "landed_sha") for ev in self._landings(number)]
        if read.get("state") == "merged":
            found.append(({**read, **(read.get("merge") or {})}, "merge_commit_sha"))
        return [_Merge.of(facts, landed) for facts, landed in found
                if facts.get("base_branch") and facts.get("base_branch") == opened.get("base_branch")]

    def ended_releases(self, gates: Any) -> Iterator[tuple[int, str, set[str]]]:
        """``(number, state, heads)`` of every release of this branch into the upstream default branch that is over, newest
        first and under any binding; ``heads``: where it ended, else what it was published at. No other delivers that commit."""
        ends = low_text(self.fork_repo), self.bind.branch, self.default_branch
        numbers = [ev["change_id"] for r in self.published if (ev := r["evidence"]).get("from_integration") is True
                   and (low_text(ev.get("source_repo")), ev.get("source_branch"), ev.get("base_branch")) == ends]
        for number in dict.fromkeys(reversed(numbers)):
            state = self.release_state(number, gates)
            if state in (*SETTLED_CHANGE_STATES, ASTRAY):
                read = change_snapshot(self._upstream_change(number), gates) or {}
                last = {low_text(ev.get("head_sha")) for ev in (*self._landings(number), read, read.get("merge") or {})} - {""}
                yield number, state, last or {low_text(ev.get("head_sha")) for ev in self.release_publications(number)}

    def release_publications(self, number: int) -> list[Row]:
        """The evidence of every recorded publication of the release ``number``, oldest first."""
        return [ev for r in self.published if (ev := r["evidence"]).get("change_id") == number and ev.get("from_integration") is True]

    def release_state(self, number: int, gates: Any) -> str:
        """The `change_lifecycle` of the release ``number``, but `ASTRAY` for one that merged without being confirmed in the
        branch it was published for: that one is over, and brought nothing there."""
        state = change_lifecycle(self._upstream_change(number), gates)
        return state if state != "merged" or self._release_merges(number, gates) else ASTRAY

    def _upstream_change(self, number: int) -> dict[str, Any]:
        return {"kind": "pr", "number": number, "repo": self.upstream, "merged": bool(self._landings(number)), "cards": ()}

    def _landings(self, number: int) -> list[Row]:
        """The evidence of every recorded landing of upstream Change ``number``."""
        return [ev for r in self.landed if (ev := r["evidence"]).get("change_id") == number and not on_fork(ev)]

    @property
    def gate_targets(self) -> list[dict[str, Any]]:
        """The Merge Gate refresh target of every Change for the integration branch that Factonio did not land on the fork; another
        fork can have landed its number. One of an earlier binding still tells that its Unit merged."""
        done = {ev.get("change_id") for r in self.landed if on_fork(ev := r["evidence"])
                and low_text(ev.get("target_repo")) == low_text(self.fork_repo)}
        newest = {ev["change_id"]: ev for ev in self.fork_publications if ev["change_id"] not in done}
        return [{"forge": self.forge, "repo": self.upstream, "repo_slug": self.slug, "change_id": number, "merged": False,
                 "head_sha": ev.get("head_sha"), "target": "integration", "target_repo": self.fork_repo}
                for number, ev in newest.items()]


DIRECT = Delivery()


# --- shell ------------------------------------------------------------------------------------------------------------


def load(conn: Optional[sqlite3.Connection], names: Sequence[str], registry: Mapping[str, Any], bases: PublishBases
         ) -> dict[str, Delivery]:
    """The `Delivery` of each of ``names``, from a fixed number of queries whatever their number."""
    found = _bindings(conn, names, registry)
    bound = [n for n, (bind, _) in found.items() if bind.state == "bound"]
    rows = delivery_rows_on(conn, bound) if conn is not None and bound else {}
    entries = {entry["slug"]: entry for bind, entry in found.values() if bind.state == "bound" and entry is not None}
    rules = {slug: _rules(entry) for slug, entry in entries.items()}  # once per Repository, from the registry read above
    held = {n: _delivery(bind, entry, rows.get(n, []), rules) for n, (bind, entry) in found.items()}
    return {**held, **_first_bases(conn, held, bases)} if conn is not None else held


def _first_bases(conn: sqlite3.Connection, held: Mapping[str, Delivery], bases: PublishBases) -> dict[str, Delivery]:
    """Those of ``held`` whose integration branch was just seen missing on the fork, with why a publication would refuse to
    create it, from one query for all their Repositories."""
    gone = {n: d for n, d in held.items() if d.bound and bases.seen(bases.fork_target(d.slug, str(d.bind.branch)))[0] == MISSING}
    if not gone:
        return {}
    history = fork_base_rows_on(conn, sorted({d.slug for d in gone.values()}))
    bindings = {r["id"]: r["evidence"] for rows in history.values() for r in rows}
    seen = {at: fork_base_seen(history[at[0]], *at[1:]) for at in {_fork_base(d) for d in gone.values()}}
    return {n: replace(d, first_base=first_base_refusal(str(d.bind.branch), d.fork_repo, seen[_fork_base(d)],
                                                        bindings.get(str(d.bind.revision))) or "") for n, d in gone.items()}


def _fork_base(d: Delivery) -> tuple[str, str, str]:
    return d.slug, str(d.bind.branch), d.fork_repo


def _bindings(conn: Optional[sqlite3.Connection], names: Sequence[str], registry: Mapping[str, Any]
              ) -> dict[str, tuple[DeliveryBinding, Optional[dict[str, Any]]]]:
    if conn is None or not has_table(conn, "decisions"):
        try:
            unreadable = trail_db_exists(trail.trail_db_path())
        except OSError:
            unreadable = True
        state = DeliveryBinding("unknown", reason="the Decision Trail cannot be read") if unreadable else DIRECT.bind
        return {n: (replace(state, workstream=n), None) for n in names}
    slugs, rows, out = trail.workstream_repos_on_conn(conn, names, any_decision=True), binding_rows_by_workstream(conn, names), {}
    for name in names:
        slug = slugs.get(name, "")
        stored = registry.get(slug)
        entry = {**stored, "slug": slug} if isinstance(stored, Mapping) else None
        out[name] = recorded_binding(name, rows[name], fork_context(entry)), entry
    return out


def _policy(resolve: Any, entry: Mapping[str, Any]) -> Optional[str]:
    try:
        return str(resolve(repo=entry))
    except ValueError:
        return None


def _rules(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The `Delivery` fields that a Repository's registration and the settings alone decide. ``contained`` asks Git once
    per release head and set of commits for all its Workstreams.
    shortcut: a view keeps its answer until something it reads changes, not when the checkout fetches a missing commit. A
    release is verified in the checkout, which so has its commits; one that grew on the forge and merged there unverified waits
    for a fetch and the next gate refresh. Re-key on a fetch if that gets common."""
    return {"policies": {"publish_policy": _policy(config.resolve_publish_policy, entry),
                         "merge_policy": _policy(config.resolve_merge_policy, entry)},
            "method": _policy(config.resolve_merge_method, entry),
            "contained": cache(partial(contained_commits, entry)),
            "high": _policy(config.resolve_rigor, entry) in ("high", None)}  # a rigor that cannot be read asks for the most


def _delivery(bind: DeliveryBinding, entry: Optional[Mapping[str, Any]], rows: Sequence[Row],
              rules: Mapping[str, Mapping[str, Any]]) -> Delivery:
    fields = binding_fields(bind, entry)
    if bind.state != "bound":
        return Delivery(bind, fields)
    if entry is None or fields["integration_state"] == "unknown":
        return Delivery(replace(bind, state="unknown", reason=fields["integration_error"]), fields)
    slug, fork = str(entry["slug"]), fork_context(entry) or {}
    asked = rules[slug]
    of = {name: [r for r in rows if r["decision"] == name and (done is None or r["result"] == done)]
          for name, done in (("spawn_verify", None), ("publish_change", "published"), ("land_change", "merged"))}
    held = Delivery(
        bind, fields, slug, str(entry.get("repo") or ""), fork.get("forge", ""), str(entry.get("default_branch") or "main"),
        fork.get("repo", ""), {**{k: fields[k] for k in ("integration_publish_policy", "integration_merge_policy")}, **asked["policies"]},
        asked["method"], asked["high"], asked["contained"], of["spawn_verify"], of["publish_change"], of["land_change"])
    return replace(held, snapshots=trail.read_gate_snapshots_for_targets(held.gate_targets))


# --- pure: one step ---------------------------------------------------------------------------------------------------


class _Step(NamedTuple):
    """One delivery of the commit ``head`` of ``branch``: ``stage`` of `verification.delivery_target`."""

    d: Delivery
    stage: str
    branch: str
    head: str

    @property
    def target(self) -> str:
        return "integration" if self.stage == "unit" else "upstream"

    @property
    def target_repo(self) -> str:
        return self.d.fork_repo if self.stage == "unit" else self.d.upstream

    @property
    def base(self) -> str:
        return str(self.d.bind.branch) if self.stage == "unit" else self.d.default_branch

    def policy(self, operation: str) -> Optional[str]:
        return self.d.policies.get(f"integration_{operation}_policy" if self.stage == "unit" else f"{operation}_policy")

    def terms(self, **more: Any) -> dict[str, Any]:
        return {"source_repo": self.d.fork_repo, "source_branch": self.branch, "target": self.target,
                "target_repo": self.target_repo, "base_branch": self.base, "head_sha": self.head, **more}

    @property
    def scope(self) -> dict[str, Any]:
        return {"target": self.target, "target_repo": self.target_repo, "base_branch": self.base,
                "binding_revision": self.d.bind.revision}

    def pins(self, **more: Any) -> dict[str, Any]:
        return {"repo": self.d.slug, "workstream": self.d.bind.workstream, **self.scope, "expected_head_sha": self.head, **more}


def _unusable(step: _Step, operation: str, unit: Row, bases: PublishBases) -> Optional[str]:
    d = step.d
    if d.bind.branch == d.default_branch:
        return "The integration branch is now the default branch; set another one."
    if step.policy(operation) not in ("ask", "auto"):
        return f"The stored {operation} policy is not valid; set ask or auto."
    if (unit.get("checks") or {}).get("blocked"):
        return "Mechanical Verification does not pass."
    fork = bases.fork_target(d.slug, str(d.bind.branch))
    if bases.seen(fork)[0] not in (PRESENT, MISSING):
        return f"Integration branch {d.bind.branch!r} has not yet been confirmed on {d.fork_repo}."
    default = None if fork is None else bases.fork_defaults.get(trail.base_key(fork))
    if default is None:
        return f"The default branch of {d.fork_repo} has not yet been confirmed."
    if default in (d.bind.branch, step.branch):
        return f"{default!r} is the default branch of {d.fork_repo}: nothing is delivered to or from it."
    return None


def _proof(step: _Step, tip: Optional[str]) -> Optional[str]:
    """Why the newest local round of the branch does not prove ``head`` for this stage against the base commit ``tip``
    (``None``: there is no such branch yet)."""
    mine = [r["evidence"] for r in step.d.rounds if r["evidence"].get("branch") == step.branch]
    if not mine or low_text(mine[-1].get("head_sha")) != step.head:
        return "No Verification round is recorded for this commit; verify it again."
    now = VerifyStage("unit" if step.stage == "unit" else "combined", step.d.bind.revision, step.base,
                      tip or mine[-1].get("base_sha"))
    why = proof_problem(mine[-1], now)
    if why is not None:
        return f"Verify it again: {why}."
    return _rigor_hold(step.d, mine[-1])


def _rigor_hold(d: Delivery, proof: Row) -> Optional[str]:
    """Why the round ``proof`` is below the Repository's rigor now, as `repos.publish_verify.rigor_problem`."""
    return "The Repository requires a high-rigor Panel round." if d.high and proof.get("rigor") != "high" else None


def _publish_hold(step: _Step, unit: Row, bases: PublishBases) -> tuple[Optional[str], bool]:
    """``(why it cannot be published now, whether it would create the fork's integration branch)``."""
    why, d, branch = _unusable(step, "publish", unit, bases), step.d, str(step.d.bind.branch)
    if why is not None:
        return why, False
    state, tip = bases.seen(bases.fork_target(d.slug, branch))
    if step.stage == "release":
        there, base_tip = bases.seen(bases.target(d.upstream, step.base))
        if there == MISSING:
            return f"Base branch {step.base!r} does not exist on {d.upstream}.", False
        if there != PRESENT or base_tip is None:
            return f"Base branch {step.base!r} has not yet been confirmed on {d.upstream}.", False
        if tip != step.head:
            return f"{branch!r} on {d.fork_repo} is not at the verified commit; bring the local branch there and verify it.", False
        return _proof(step, base_tip), False
    if state == MISSING:
        gone = f"Base branch {branch!r} is not on {d.fork_repo} and is not created again: {d.first_base}"
        return (gone, False) if d.first_base else (_proof(step, None), True)
    return _proof(step, tip), False


def _land_hold(step: _Step, unit: Row, gate: Optional[Row], number: int, bases: PublishBases) -> Optional[str]:
    why = _unusable(step, "merge", unit, bases) or land_block_reason(unit, gate, "ask")
    if why is not None:
        return why
    if step.d.method is None:
        return "The stored merge method is not valid."
    if step.stage == "unit":
        state, tip = bases.seen(bases.fork_target(step.d.slug, step.base))
        return _proof(step, tip) if state == PRESENT else f"Base branch {step.base!r} is not on {step.target_repo}."
    own = [r["evidence"] for r in step.d.rounds if r["evidence"].get("pr_number") == number]
    again = route_problem({**own[-1], "stage": own[-1].get("stage") or "direct"},
                          VerifyStage(binding_revision=step.d.bind.revision)) if own else None
    if again is not None:
        return f"Verify it again: {again}."
    # Without a round of its own the combined one it was published on counts, which its Card group already shows passing.
    return _rigor_hold(step.d, own[-1] if own else _opening_round(step.d, number))


def _opening_round(d: Delivery, number: int) -> Row:
    """The combined round that the first publication of the release ``number`` carried, as `repos.round_scope` links it."""
    proof = next((ev.get("verification") for ev in d.release_publications(number)), None)
    opened = proof.get("round_id") if isinstance(proof, Mapping) else None
    return next((r["evidence"] for r in d.rounds if r["id"] == opened), {})


def _offered(step: _Step, operation: str, hold: Optional[str], act: Any) -> tuple[list[dict[str, Any]], Optional[str]]:
    """``(offers, line)``: ``act(disabled_reason)``, or under policy ``auto`` no button and what happens instead."""
    where = "to the fork" if step.stage == "unit" else "upstream"
    word = f"Publishes {where}" if operation == "publish" else "Lands on the fork" if step.stage == "unit" else "Lands upstream"
    if step.policy(operation) == "auto":
        return [], f"{word} automatically" if hold is None else hold
    return [act(hold)], hold


def _publish(step: _Step, unit: Row, facts: WorkstreamFacts, title: str, card: Optional[str] = None
             ) -> tuple[list[dict[str, Any]], Optional[str]]:
    hold, creates = _publish_hold(step, unit, facts.publish_bases)
    return _offered(step, "publish", hold, lambda why: actions.publish_target_action(
        pins=step.pins(branch=step.branch, title=served_text(title, 256, facts.host_roots) or step.branch,
                       from_integration=step.stage == "release", card_id=card),
        terms=step.terms(creates_base=creates), disabled_reason=_served(why, facts)))


def _land(step: _Step, unit: Row, gate: Optional[Row], number: int, facts: WorkstreamFacts
          ) -> tuple[list[dict[str, Any]], Optional[str]]:
    said = {"change_id": number, "method": step.d.method or "unset"}
    return _offered(step, "merge", _land_hold(step, unit, gate, number, facts.publish_bases), lambda why: actions.land_target_action(
        pins=step.pins(**said), terms=step.terms(**said), disabled_reason=_served(why, facts)))


def _served(why: Optional[str], facts: WorkstreamFacts) -> Optional[str]:
    return why and (served_text(why, 1000, facts.host_roots) or "It cannot be delivered from here now.")


# --- pure: Units and the release ----------------------------------------------------------------------------------------


def resolve(units: Sequence[Row], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """``units`` with their ``offers`` (absent for an unbound Workstream, which keeps its direct actions), and
    ``release`` on the Card groups that verify the combined branch: those are the Workstream's release, no Unit."""
    d = facts.delivery or DIRECT
    if d.bind.state == "unbound":
        return [dict(u) for u in units]
    if not d.bound:
        return [_waiting(u, [], _UNKNOWN, ("Held", "warn")) for u in units]
    out = []
    for unit in units:
        if _is_release(unit, d):
            unit = {**_settled_release(unit, facts), "release": True}
            offers, line = _release(unit, facts)
            word = ("Ready to publish", "warn") if offers and offers[0]["enabled"] else ("Held", "warn") if offers else ("Checking", "info")
            passing = unit["kind"] == "local" and unit["state"] == "done"
            out.append({**unit, "offers": offers, "line": line, **({"word": word} if passing else {})})
        elif unit["kind"] == "local":
            out.append(_unit(unit, facts, panels))
        else:
            out.append(_waiting(unit, [], "Not delivered through the integration branch", ("Held", "warn")))
    return out


def _waiting(unit: Row, offers: list[dict[str, Any]], line: Optional[str], word: tuple[str, str]) -> dict[str, Any]:
    """``unit`` while its verified commit waits for something other than the owner."""
    if unit["state"] != "human":
        return {**unit, "offers": offers}
    return {**unit, "offers": offers, "line": line, "state": "done", "word": word}


def _unit(unit: Row, facts: WorkstreamFacts, panels: Any) -> dict[str, Any]:
    d, branch = facts.delivery, str(unit["key"])[len("local:"):]
    done = None if unit["merged"] else next((ev for ev in reversed(d.fork_publications) if ev.get("source_branch") == branch
                                             and _merged_as_published(d, ev) and _is_current(unit, ev.get("head_sha"))), None)
    if done is not None:  # by somebody else: it settles the Unit as a recorded landing does, whatever the binding is now
        return {**unit, **_MERGED, "fork_change": _fork_change(d, done, "merged"), "offers": []}
    published = next((ev for ev in reversed(d.publications("integration")) if ev.get("source_branch") == branch), None)
    found = publish_candidate(unit, facts, panels)
    if published is None:
        if found is None:
            return {**unit, "offers": []}
        return _to_publish(unit, _Step(d, "unit", branch, found.head_sha), facts, safe_card_id(found.card.get("id")))
    gate, status, state = _fork_gate(d, published)
    if state in SETTLED_CHANGE_STATES and not unit["merged"] and not _is_current(unit, published.get("head_sha")):
        # That Change is over and carried an earlier commit; a new one goes to a Change of its own.
        return {**unit, "offers": []} if found is None else _to_publish(
            unit, _Step(d, "unit", branch, found.head_sha), facts, safe_card_id(found.card.get("id")))
    if state == "merged" and not unit["merged"]:
        state = "unknown"  # what merged there is not confirmed to be this commit
    unit = {**unit, "fork_change": _fork_change(d, published, state)}
    if unit["merged"] or found is None:
        return {**unit, "offers": []}
    step = _Step(d, "unit", branch, found.head_sha)
    refresh = actions.refresh_gate_action(slug=d.slug, change_id=published["change_id"], workstream=facts.workstream,
                                          expected_head_sha=published.get("head_sha"), scope=step.scope)
    if published.get("head_sha") != found.head_sha:  # a Retry: its new commit goes to the same Change
        again = _to_publish(unit, step, facts, safe_card_id(found.card.get("id")))
        return {**again, "offers": [*again["offers"], refresh]}
    passed = {**unit, "state": "done", "badge": "Passed", "tone": "ok", "specialist_review": None}
    offers, line = _land(step, {**passed, **(status or {})}, gate, published["change_id"], facts)
    return {**passed, **(status or {}), "offers": [*offers, refresh], "fork_gate": gate, "line": None if status else line,
            **({"word": ("Checking", "info")} if gate is None else {})}


def _fork_change(d: Delivery, publication: Row, state: str) -> dict[str, Any]:
    return {"forge": d.forge, "change_id": publication["change_id"], "url": publication.get("url"),
            "head_sha": publication.get("head_sha"), "state": state, "target": "integration", "target_repo": d.fork_repo}


def _to_publish(unit: Row, step: _Step, facts: WorkstreamFacts, card: Optional[str]) -> dict[str, Any]:
    offers, line = _publish(step, unit, facts, str(unit["title"]), card)
    if offers and offers[0]["enabled"]:
        return {**unit, "offers": offers}
    return _waiting(unit, offers, line, ("Held", "warn") if offers else ("Checking", "info"))


def _is_current(unit: Row, *heads: Any) -> bool:
    """Whether one of ``heads`` is the commit of the Unit's current round and no newer Card is unfinished, as
    `local_round_landed` asks of a recorded landing."""
    current, later = local_round_current(unit["cards"])
    return current is not None and low_text(current["local_target"].get("head_sha")) in map(low_text, heads) \
        and all(c.get("status") == "done" for c in later)


def _merged_as_published(d: Delivery, publication: Row) -> bool:
    """Whether the fork's forge reported the merged Change at exactly the published commit, into the integration branch."""
    merges = [s.get("merge") or {} for s in d.snapshots if s.get("change_id") == publication["change_id"]]
    return any(low_text(m.get("head_sha")) == low_text(publication.get("head_sha")) and m.get("base_branch") == d.bind.branch
               for m in merges)


def _fork_gate(d: Delivery, publication: Row) -> tuple[Optional[Row], Optional[Row], str]:
    """``(gate, the status it holds the Unit at, the Change's state)`` of a Change on the fork, from the snapshots of that
    fork alone. `unit_gate_snapshot` never reads one marked as such, so that no upstream Change of the number takes it."""
    number = publication["change_id"]
    own = [{k: v for k, v in s.items() if k not in ("target", "target_repo")} for s in d.snapshots if s.get("change_id") == number]
    unit = {"kind": "pr", "number": number, "repo": d.slug, "merged": False, "cards": [
        {"id": "published", "phase": "publish", "pr": {"head_sha": publication.get("head_sha")}}]}
    stated = [s["state"] for s in own if s.get("state")]
    return unit_gate_snapshot(unit, own), unit_gate_hold(unit, own), str(stated[-1]) if stated else "unknown"


def _is_release(unit: Row, d: Delivery) -> bool:
    if unit["kind"] == "local":
        return str(unit["key"]) == f"local:{d.bind.branch}"
    numbers = {r["evidence"].get("change_id") for r in d.published if r["evidence"].get("from_integration") is True}
    return unit["kind"] == "pr" and unit["number"] in numbers and low_text(unit["repo"]) == low_text(d.upstream)


def _settled_release(unit: Row, facts: WorkstreamFacts) -> Row:
    """``unit``, merged when it is a combined round of a commit at which a release of this branch already merged."""
    if unit["merged"] or unit["kind"] != "local":
        return unit
    merged = [head for _, state, heads in facts.delivery.ended_releases(facts.meta.get("change_gates")) if state == "merged" for head in heads]
    return {**unit, **_MERGED} if _is_current(unit, *merged) else unit


def _release(unit: Row, facts: WorkstreamFacts) -> tuple[list[dict[str, Any]], Optional[str]]:
    """The offers of the release: a passing combined commit is published once no release is open, an open one is landed."""
    d, gates = facts.delivery, facts.meta.get("change_gates")
    settled = {r["evidence"].get("change_id") for r in d.landed if not on_fork(r["evidence"])}
    open_ = [ev for ev in d.publications("upstream") if ev["change_id"] not in settled]
    if lifecycle_unit(unit, facts)["merged"]:
        return [], _astray(d, unit, gates)
    if unit["kind"] == "pr":
        if not open_ or open_[-1]["change_id"] != unit["number"]:
            return [], "It was not published under the current integration branch."
        gate = unit_gate_snapshot(unit, facts.meta.get("change_gates"))
        head = (gate or {}).get("head_sha") or open_[-1].get("head_sha")
        return _land(_Step(d, "release", str(open_[-1].get("source_branch")), str(head)), unit, gate, unit["number"], facts)
    current, _ = local_round_current(unit["cards"])
    if current is None or unit["state"] != "done" or specialist_hold(unit):
        return [], "Its combined verification does not pass yet."
    head = low_text(current["local_target"].get("head_sha"))
    for number in (ev["change_id"] for ev in reversed(open_)):
        if d.release_state(number, gates) not in (*SETTLED_CHANGE_STATES, ASTRAY):
            return [], f"Release {format_change_ref(d.forge, number)} is already open; verify that Change."
    for number, state, heads in d.ended_releases(gates):
        if head in heads:
            return [], f"Release {format_change_ref(d.forge, number)} already carried this commit and is {state}."
    step = _Step(d, "release", str(d.bind.branch), head)
    return _publish(step, unit, facts, f"Release {d.bind.branch}")


def _astray(d: Delivery, unit: Row, gates: Any) -> Optional[str]:
    """What to say of the merged release ``unit`` that is `ASTRAY`; ``None`` when it is not."""
    if unit["kind"] != "pr" or d.release_state(unit["number"], gates) != ASTRAY:
        return None
    return (f"Release {format_change_ref(d.forge, unit['number'])} is not confirmed merged into {d.default_branch!r}: it went into "
            "another branch, or its Merge Gate does not say which. A new commit of the integration branch can be released.")


def base_targets(units: Sequence[Row], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """The remote branches the open deliveries of a bound Workstream rest on (`PublishBases`): what `POST /v2/refresh`
    re-checks and its view is versioned by."""
    d, bases = facts.delivery, facts.publish_bases
    pending = [u for u in units if not u["merged"] and (u.get("release") or any(publish_target(c) for c in u["cards"]))]
    if not pending:
        return []
    upstream = bases.target(d.upstream, d.default_branch) if any(u.get("release") for u in pending) else None
    return [t for t in (bases.fork_target(d.slug, str(d.bind.branch)), upstream) if t is not None]


# --- pure: what is served -------------------------------------------------------------------------------------------------


def open_meta(meta: Mapping[str, Any], d: Delivery) -> Mapping[str, Any]:
    """``meta`` of a bound Workstream, which its Units alone do not close: they landed on the fork, and the combined
    release is still to come."""
    if not d.bound or meta.get("closed_reason") != "planned_units_merged":
        return meta
    settled = d.settled(meta.get("change_gates"))
    if settled and d.released:
        return meta
    return {**meta, "closed": False, "closed_reason": None, "waiting_reason": None if settled else AWAITS_RELEASE}


def is_settled(facts: WorkstreamFacts, release: Optional[Mapping[str, Any]]) -> bool:
    """Whether no combined release is owed besides the Units, given the served ``release``: never while the binding is
    unknown or, once bound, before the newest release is confirmed merged upstream with everything on the fork."""
    d = facts.delivery or DIRECT
    if not d.bound:
        return d.bind.state == "unbound"
    return release is not None and release["state"] == "merged" and d.settled(facts.meta.get("change_gates"))


def served_fields(facts: WorkstreamFacts) -> dict[str, Optional[str]]:
    shown = (facts.delivery or DIRECT).fields
    return {**shown, "integration_error": _served(shown["integration_error"], facts)}


def served_change(change: Optional[dict[str, Any]], unit: Row) -> Optional[dict[str, Any]]:
    """``change`` as `change_view` serves it, or for a Unit published on the fork the Change there."""
    mine = unit.get("fork_change")
    if change is None or not mine:
        return change
    return {**mine, "merged_ms": change["merged_ms"], **({"state": "merged"} if unit["merged"] else {})}


def status_line(unit: Row, facts: WorkstreamFacts) -> Optional[str]:
    """The Unit's line while its delivery does not need the owner."""
    return served_text(unit.get("line"), _LINE_MAX, facts.host_roots) if unit["state"] == "done" and not unit["merged"] else None


def release_view(rows: Sequence[Row], details: Sequence[Mapping[str, Any]], facts: WorkstreamFacts) -> Optional[dict[str, Any]]:
    """The one combined release of a bound Workstream: both endpoints, its policies, why it waits (``hold``) and ``review``,
    the served detail of its newest Card group with its actions (``None``: nothing verified yet)."""
    d = facts.delivery or DIRECT
    if not d.bound:
        return None
    newest = max(range(len(rows)), default=None, key=lambda i: (
        any(a["enabled"] for a in rows[i]["offers"]), max((epoch_ms(c.get("created_at")) or 0 for c in rows[i]["cards"]), default=0)))
    row = None if newest is None else rows[newest]
    step = _Step(d, "release", str(d.bind.branch), "")
    astray = row is not None and row["merged"] and _astray(d, row, facts.meta.get("change_gates")) is not None
    state = "waiting" if row is None else "merged" if row["merged"] and not astray else "published" if row["kind"] == "pr" else "verified" \
        if row["state"] == "done" else "verifying"
    return {**{k: v for k, v in step.terms().items() if k not in ("head_sha", "target")}, "state": state,
            "publish_policy": step.policy("publish"), "merge_policy": step.policy("merge"),
            "hold": None if row is None else _served(row.get("line"), facts), "review": None if newest is None else details[newest]}
