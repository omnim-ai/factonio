"""`/v2` workstream unit actions and retry facts (pure): land / publish / countersign / revoke / refresh / recheck
eligibility and the reasons a unit cannot land. Zero I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Collection, Iterator, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED
from ..metrics.workstream_summary import (
    can_publish,
    chrono_key,
    countersign_target,
    design_awaiting,
    local_target_landed,
    norm_phase,
    publish_target,
    unit_change,
    unit_head,
    unit_rounds,
    verified_base,
)
from ..metrics.workstream_summary.core import locally_verified, standard_verified, unit_slug
from ..metrics.workstream_summary.evidence import BUILTIN_CHECKS
from ..metrics.workstream_summary.units import verify_panel_hold
from ..repos.publish_rules import MISSING, unavailable_reason
from . import actions
from .served import served_text
from .workstream_units import (Card, Policy, WorkstreamFacts, gate_green, safe_card_id, served_panel_id, specialist_hold,
                               unit_plan)


_PENDING_STATUSES = frozenset({"running", "ready", "todo"})


# --- actions --------------------------------------------------------------------------------------------------


def land_block_reason(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], merge_policy: str
                      ) -> Optional[str]:
    """Why the unit cannot be landed from here, else ``None`` (verified or its failing round countersigned by the
    owner, Merge Gate green at head, policy ``ask``)."""
    if unit["state"] not in ("done", "countersigned"):
        return f"The unit is not ready to land ({unit['badge']})."
    if gate is None:
        return "No Merge Gate snapshot at the unit's head yet."
    if (state := gate["snapshot"].get("state")) in ("merged", "closed"):
        return f"The Change was {state} on the forge."
    if gate["stale"]:
        return "The Merge Gate snapshot is not pinned to the unit's current head."
    if not gate_green(gate):
        return "The Merge Gate is not green."
    if specialist_hold(unit):
        return "A required specialist review blocks landing."
    if merge_policy != "ask":
        return "merge_policy is auto: Factonio lands this change itself."
    return None


def unit_policy(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Policy:
    """The `Policy` of the unit's own repository (`WorkstreamFacts.repo_policies`); the workstream repository's only
    when the unit names none or that same repository; an unresolved other repository lands nothing (no method)."""
    repo = unit.get("repo")
    want = repo.strip().lower() if isinstance(repo, str) else ""
    if want in facts.repo_policies:
        return facts.repo_policies[want]
    home = facts.meta.get("repo")
    if not want or (isinstance(home, str) and want == home.strip().lower()):
        return facts.merge_policy, facts.merge_method, facts.registered_repo
    return "ask", None, None


def _land(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    head = unit_head(unit["cards"])
    merge_policy, method, slug = unit_policy(unit, facts)
    if unit["kind"] != "pr" or unit["number"] is None or not head or method is None:
        return []
    return [actions.land_change_action(
        repo=slug or str(unit["repo"]), change_id=unit["number"], expected_head_sha=head, method=method,
        workstream=facts.workstream, disabled_reason=land_block_reason(unit, gate, merge_policy))]


class PublishCandidate(NamedTuple):
    """What a locally verified Unit would publish: its newest publishable Card, exact target and verified base."""

    card: Card
    repo: str
    branch: str
    head_sha: str
    base: Optional[str]  # `verified_base`


def publish_candidate(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> Optional[PublishCandidate]:
    for card in sorted(unit["cards"], key=chrono_key, reverse=True) if unit["state"] == "human" else ():
        target = publish_target(card)
        if target and can_publish(card, facts.cards, panels) and not local_target_landed(card, unit.get("merged_prs", ())):
            return PublishCandidate(card, *target, verified_base(card, facts.cards))
    return None


def publish_targets(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """The remote base every publishable Unit rests on (`PublishBases.target`), whatever its state: what `POST
    /v2/refresh` re-checks and the view's memo version follows."""
    found = [publish_candidate(u, facts, panels) for u in units]
    return [t for c in found if c is not None and (t := facts.publish_bases.target(c.repo, c.base)) is not None]


def _review_key(card: Card, repo: Any, branch: Any) -> tuple[str, str]:
    """``(lowercase Repository, stable Unit identity)`` of a publish preview: the ``- Unit:`` stamp, else the branch. It
    outlives the projected Unit key."""
    slug = unit_slug(card)
    return str(repo).lower(), f"unit:{slug}" if slug else f"branch:{branch}"


def _verified_builds(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any
                     ) -> Iterator[tuple[Card, str, Optional[str], str]]:
    """``(Build, repo, branch, head_sha)`` of each revision of ``unit`` that passed verification, whether or not it can be
    published now. A revision delivered as a Change names no ``branch``."""
    for card in unit["cards"]:
        target = publish_target(card)
        if target is not None and locally_verified(card, facts.cards, panels):
            yield card, *target
    for rnd in unit_plan(unit) if unit["kind"] == "pr" else ():
        checks = [c for c in rnd.active if norm_phase(c) in BUILTIN_CHECKS]
        if rnd.build is not None and rnd.head and standard_verified(checks) and verify_panel_hold(checks, panels) is None:
            yield rnd.build, str(unit["repo"]), None, rnd.head


def preview_facts(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts, panels: Any) -> dict[str, Any]:
    """What publish previews read: ``preview_candidates`` (`_preview_candidates`), ``preview_verified`` (the newest verified
    revision of each Unit, whatever its Repository's policy: what may replace an older review) and ``preview_builds``
    (Card id -> its place in creation order, archived Builds included)."""
    order = {str(c.get("id")): chrono_key(c) for c in (*facts.builds, *facts.cards)}
    verified: dict[tuple[str, str], tuple[Chrono, dict[str, Any]]] = {}
    for unit in units:
        for build, repo, branch, head in _verified_builds(unit, facts, panels):
            at, key = chrono_key(build), _review_key(build, repo, branch)
            if key not in verified or at > verified[key][0]:
                verified[key] = at, {"unit": key[1], "repo": repo, "build": str(build.get("id")), "branch": branch,
                                     "head_sha": head}
    return {"preview_candidates": _preview_candidates(units, facts, panels),
            "preview_verified": [found for _, found in verified.values()],
            "preview_builds": {cid: place for place, cid in enumerate(sorted(order, key=order.__getitem__))}}


def _preview_candidates(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """What each Unit would publish now: the newest `publish_candidate` per `_review_key`, none while a later Build of
    that Unit is complete, whatever its verification says. ``hold`` is why no review may start on it, else ``None``; an
    unconfirmed remote base holds nothing, since a preview pushes nothing."""
    built: dict[tuple[str, str], Chrono] = {}
    for card in facts.cards:
        target = card.get("pr") or card.get("local_target")
        if norm_phase(card) == "build" and card.get("status") == "done" and isinstance(target, Mapping):
            key = _review_key(card, target.get("repo"), target.get("branch"))
            built[key] = max(built.get(key, chrono_key(card)), chrono_key(card))
    newest: dict[tuple[str, str], tuple[Chrono, dict[str, Any]]] = {}
    for unit in units:
        found = publish_candidate(unit, facts, panels)
        if found is None:
            continue
        at, key = chrono_key(found.card), _review_key(found.card, found.repo, found.branch)
        if built.get(key, at) > at:
            continue
        state = facts.publish_bases.state(found.repo, found.base)
        hold = "A required specialist review blocks this revision." if specialist_hold(unit) else \
            unavailable_reason(state, found.base, found.repo) if found.base is None or state == MISSING else None
        if key not in newest or at > newest[key][0]:
            newest[key] = at, {
                "unit": key[1], "unit_key": served_text(unit["key"], roots=facts.host_roots) or "unit",
                "build": str(found.card.get("id")), "repo": found.repo, "branch": found.branch,
                "head_sha": found.head_sha, "base": found.base, "hold": hold}
    return [candidate for _, candidate in newest.values()]


def _publish(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """Publish of the verified branch onto its verified base, enabled only while that base is freshly confirmed on the
    remote (`PublishBases`, `publish_rules.unavailable_reason`)."""
    found = publish_candidate(unit, facts, panels)
    if found is None:
        return []
    reason = unavailable_reason(facts.publish_bases.state(found.repo, found.base), found.base, found.repo)
    return [actions.publish_change_action(
        repo=found.repo, branch=found.branch, expected_head_sha=found.head_sha, base_branch=found.base,
        title=served_text(unit["title"], 256, facts.host_roots) or found.branch, workstream=facts.workstream,
        card_id=safe_card_id(found.card.get("id")),
        disabled_reason=reason and (served_text(reason, 1000, facts.host_roots) or HOLDOUT_REDACTED))]


def retry_round(cards: Sequence[Card], rounds: Optional[Sequence[Sequence[Card]]] = None) -> Optional[int]:
    """The 1-based round index of a unit's automatic Build retry that is queued or running, else ``None``
    (``rounds``: the cards' `unit_rounds`, when the caller already has them)."""
    rounds = unit_rounds(cards) if rounds is None else rounds
    last = rounds[-1][0] if len(rounds) > 1 else None
    return len(rounds) if last is not None and norm_phase(last) == "build" and last.get("status") in \
        _PENDING_STATUSES else None


def max_rounds(max_retries: Any) -> Optional[int]:
    """``1 + max_retries`` when ``max_retries`` is an integer >= 0 (never a bool), else ``None``."""
    return 1 + max_retries if type(max_retries) is int and max_retries >= 0 else None


def retry_reason(round_index: int, max_retries: Any) -> str:
    total = max_rounds(max_retries)
    return f"Retry {round_index}{'' if total is None else f' of {total}'} is running"


def retry_view(cards: Sequence[Card], max_retries: Any, rounds: Optional[Sequence[Sequence[Card]]] = None
               ) -> Optional[dict[str, Optional[int]]]:
    """``{round, max_rounds}`` of the unit's queued or running Build retry (`retry_round`), else ``None``."""
    index = retry_round(cards, rounds)
    return None if index is None else {"round": index, "max_rounds": max_rounds(max_retries)}


Chrono = tuple[float, float, str]  # `chrono_key`
_Builds = tuple[tuple[Chrono, Optional[int]], ...]
_UNRESOLVED: Policy = ("ask", None, None)


@dataclass(frozen=True)
class Retirements:
    """One Workstream's retirement index (`retirements`), shared by both rejection kinds. ``units``: delivery group key
    -> its rejections' ``(Unit stamp, registered slug)`` (`_rejection_identity`); ``builds``: that identity -> every
    Build stamped with it (`_build_identity`), archived ones included, oldest first, as ``(chrono_key, its 1-based
    round among them while queued or running, else None)``; ``order``: card id -> `chrono_key`; ``panels``: panel id
    -> its earliest lane's `chrono_key`."""

    units: Mapping[str, tuple[str, str]]
    builds: Mapping[tuple[str, str], _Builds]
    order: Mapping[str, Chrono]
    panels: Mapping[str, Chrono]

    def round_start(self, ids: Collection[Any]) -> Optional[Chrono]:
        """Board creation order (`chrono_key`: ``created_at``, then the board's ``seq`` for a same-second tie) of a
        specialist roster round's earliest Card (``ids``); ``None`` when none is on the board. Looks up only those ids."""
        return min((at for i in ids if (at := self.order.get(str(i))) is not None), default=None)

    def failing_start(self, ids: Collection[Any], panel_id: Any = None) -> Optional[Chrono]:
        """Board creation order of a review's current failing set (`countersign_target`): the newest of its
        independently replaceable failures, each failing Card (``ids``) on its own and its panel (``panel_id``) as one
        failure dated by its earliest lane, so an older surviving failure never backdates a fresher one. ``None``
        (never retired) when the set is empty or any failure is not on the board."""
        starts = [self.order.get(str(i)) for i in ids]
        if panel_id is not None:
            starts.append(self.panels.get(panel_id) if isinstance(panel_id, str) else None)
        known = [at for at in starts if at is not None]
        return max(known) if known and len(known) == len(starts) else None

    def retirement(self, key: str, start: Optional[Chrono], max_retries: Any) -> tuple[bool, Optional[str]]:
        """``(retired, reason)`` of the rejection round governing delivery group ``key``: retired exactly when a Build
        stamped with the same Unit and Repository was created after the round's start (``start``: `round_start`,
        `failing_start`), whatever its status; with the `retry_reason` of the newest such Build while one is queued or
        running, else ``None`` (superseded: nothing to decide). An unidentified rejection or an unattributed round
        (``None``) is never retired."""
        ident = self.units.get(key)
        if ident is None or start is None:
            return False, None
        later = [i for at, i in self.builds.get(ident, ()) if at > start]
        pending = [i for i in later if i is not None]
        return bool(later), retry_reason(max(pending), max_retries) if pending else None


NO_RETIREMENTS = Retirements(MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), MappingProxyType({}))


def _registered(repo: Any, facts: WorkstreamFacts) -> Optional[str]:
    """The registered slug a Repository spelling resolves to (`WorkstreamFacts.repo_policies`), else ``None``."""
    return facts.repo_policies.get(repo.strip().lower(), _UNRESOLVED)[2] if isinstance(repo, str) else None


def _rejection_identity(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Optional[tuple[str, str]]:
    """``(Unit stamp, registered slug)`` of a delivery group's rejections: its cards' one ``- Unit:`` stamp and the one
    registered Repository its Change and its cards' own ``- Repository:`` stamps name; none, several or an
    unregistered one: ``None`` (never retired)."""
    change = unit_change(str(unit["key"]), unit["cards"])
    named = {c.get("repo_stamp") for c in unit["cards"]} | ({change[0]} if change is not None else set())
    repos = {_registered(r, facts) for r in named - {None}}
    slugs = {s for c in unit["cards"] if (s := unit_slug(c))}
    return (slugs.pop(), str(repos.pop())) if len(slugs) == 1 and len(repos) == 1 and None not in repos else None


def _build_identity(build: Mapping[str, Any], facts: WorkstreamFacts) -> Optional[tuple[str, str]]:
    """``(Unit stamp, registered slug)`` of a Build's own header stamps (`card_memo.build_stamps`), else ``None``."""
    slug, repo = unit_slug(build), _registered(build.get("repo_stamp"), facts)
    return (slug, repo) if slug and repo else None


def retirements(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts) -> Retirements:
    """The Workstream's `Retirements` index, built once per projection in O(cards log cards): each rejection's identity
    from its own delivery group and each Build (``facts.builds``, archived ones included) by its own stamps alone, so
    no status, target, branch, group, parent, completion metadata or sibling Card changes what a Build retires."""
    units_of = {str(u["key"]): ident for u in units if (ident := _rejection_identity(u, facts)) is not None}
    builds: dict[tuple[str, str], list[tuple[Chrono, bool]]] = {}
    for build in facts.builds:
        if (ident := _build_identity(build, facts)) is not None:
            builds.setdefault(ident, []).append((chrono_key(build), build.get("status") in _PENDING_STATUSES))
    order: dict[str, Chrono] = {}
    panels: dict[str, Chrono] = {}
    for card in facts.cards:
        at = order[str(card.get("id"))] = chrono_key(card)
        if isinstance(panel := card.get("panel_id"), str) and (panel not in panels or at < panels[panel]):
            panels[panel] = at
    indexed = {ident: tuple((at, i if live else None) for i, (at, live) in enumerate(sorted(rows), 1))
               for ident, rows in builds.items()}
    return Retirements(units_of, indexed, order, panels)


def unit_round_facts(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts
                     ) -> tuple[list[list[list[Card]]], Retirements]:
    """``(rounds, retired)``: each unit's rounds (`unit_plan`: its actions and detail) and the `retirements` index."""
    return [[list(r.cards) for r in unit_plan(u)] for u in units], retirements(units, facts)


def _change_slug(repo: str, facts: WorkstreamFacts) -> Optional[str]:
    """Registered slug of a Change's own repository (a local unit's ``repo`` is empty, so `unit_policy` of the unit
    would fall back to the workstream repository), else ``None``."""
    return unit_policy({"repo": repo}, facts)[2] if repo.strip() else None


def _countersign(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any,
                 rounds: Optional[Sequence[Sequence[Card]]] = None, retired: Retirements = NO_RETIREMENTS
                 ) -> list[dict[str, Any]]:
    """Countersign of the unit's settled, uncountersigned failing round (`countersign_target`, whatever its badge),
    pinned to the registered slug of the target's repository (none when it is unregistered); while a Build retry is
    queued or running it pins the previous rounds and is disabled (a newer retry in another group of the same Unit:
    ``retired``, `retirement`), and none once a Build newer than that round superseded it."""
    if unit["countersigned"]:
        return []
    rounds = unit_rounds(unit["cards"]) if rounds is None else rounds
    retry = retry_round(unit["cards"], rounds)
    rounds = rounds[:-1] if retry is not None else [unit["cards"]]
    target = countersign_target(unit["key"], [c for rnd in rounds for c in rnd], panels)
    slug = _change_slug(target["repo"], facts) if target is not None else None
    if target is None or slug is None:
        return []
    reason = retry_reason(retry, facts.meta.get("max_retries")) if retry is not None else None
    if retry is None:
        start = retired.failing_start(target["verify_card_ids"], target["panel_id"])
        done, reason = retired.retirement(str(unit["key"]), start, facts.meta.get("max_retries"))
        if done and reason is None:
            return []
    return [actions.countersign_action(
        repo=slug, change_id=target["change_id"], expected_head_sha=target["head_sha"],
        verify_card_ids=target["verify_card_ids"], panel_id=target["panel_id"], workstream=facts.workstream,
        disabled_reason=reason)]


def _revoke(unit: Mapping[str, Any], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """Revoke of the unit's countersign, pinned to the registered slug of the covered Change's repository (none when
    unregistered) and that Change (`unit_change`: a PR number or a branch)."""
    cid = safe_card_id(unit["countersign_id"])
    change = unit_change(str(unit["key"]), unit["cards"]) if unit["countersigned"] else None
    slug = _change_slug(change[0], facts) if change is not None else None
    if cid is None or change is None or slug is None:
        return []
    return [actions.revoke_countersign_action(repo=slug, change_id=change[1], countersign_id=cid)]


def refresh_target(unit: Mapping[str, Any], facts: WorkstreamFacts) -> Optional[Mapping[str, Any]]:
    """The unit's open numbered remote Change target (`WorkstreamFacts.gate_targets`: registered on GitHub / GitLab,
    not local-only, not merged), else ``None``."""
    repo = str(unit.get("repo") or "").strip().lower()
    for target in facts.gate_targets if unit["kind"] == "pr" else ():
        if target["change_id"] == unit["number"] and not target.get("merged") and repo in (
                str(target["repo"]).strip().lower(), str(target["repo_slug"]).strip().lower()):
            return target
    return None


def _refresh_gate(unit: Mapping[str, Any], facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """Refresh of the unit's `refresh_target`, pinned to the unit's head when it has one."""
    target = refresh_target(unit, facts)
    if target is None:
        return []
    return [actions.refresh_gate_action(slug=str(target["repo_slug"]), change_id=unit["number"],
                                        expected_head_sha=unit_head(unit["cards"]), workstream=facts.workstream)]


def _recheck_panel(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """Re-check of the panel `panel_view` serves (none when its id is not one `POST /panels/evaluate` accepts)."""
    pid = served_panel_id(unit, panels)
    if pid is None or not actions.PANEL_ID_RE.fullmatch(pid):
        return []
    return [actions.recheck_panel_action(panel_id=pid, workstream=facts.workstream)]


def unit_actions(unit: Mapping[str, Any], gate: Optional[Mapping[str, Any]], facts: WorkstreamFacts,
                 panels: Any, rounds: Optional[Sequence[Sequence[Card]]] = None,
                 retired: Retirements = NO_RETIREMENTS) -> list[dict[str, Any]]:
    """The unit's `ActionV2` list: land, publish, countersign (disabled while a Build retry runs, none once
    superseded: ``retired``), revoke, refresh gate and re-check panel; none once merged (``rounds``: the unit's
    `unit_rounds`, when already computed)."""
    if unit["merged"]:
        return []
    return [*_land(unit, gate, facts), *_publish(unit, facts, panels),
            *_countersign(unit, facts, panels, rounds, retired),
            *_revoke(unit, facts), *_refresh_gate(unit, facts), *_recheck_panel(unit, facts, panels)]


def design_actions(facts: WorkstreamFacts, trail_rows: Any) -> list[dict[str, Any]]:
    """Approve / request revision of every design card awaiting the owner (`design_awaiting`)."""
    out: list[dict[str, Any]] = []
    for card in sorted(facts.cards, key=chrono_key):
        if design_awaiting(card, facts.cards, trail_rows):
            cid = safe_card_id(card.get("id"))
            out += [actions.approve_design_action(workstream=facts.workstream, card_id=cid),
                    actions.request_design_revision_action(workstream=facts.workstream, card_id=cid)]
    return out
