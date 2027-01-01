"""`/v2` workstream unit actions and retry facts (pure): land / publish / refresh / recheck
eligibility and the reasons a unit cannot land. Zero I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED
from ..metrics.workstream_summary import (
    can_publish,
    chrono_key,
    local_target_landed,
    norm_phase,
    publish_target,
    unit_change,
    unit_head,
    unit_rounds,
    verified_base,
)
from ..metrics.workstream_summary.core import unit_slug
from ..repos.publish_rules import unavailable_reason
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
    if (facts.workstream, str(unit["repo"]).lower(), unit["number"], head) in facts.publish_bases.asked:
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
    for card in sorted(unit["cards"], key=chrono_key, reverse=True) if unit["state"] in ("human", "countersigned") else ():
        target = publish_target(card)
        if target and (unit["countersigned"] or can_publish(card, facts.cards, panels)) and not local_target_landed(card, unit.get("merged_prs", ())):
            return PublishCandidate(card, *target, verified_base(card, facts.cards))
    return None


def publish_targets(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """The remote base every publishable Unit rests on (`PublishBases.target`), whatever its state: what `POST
    /v2/refresh` re-checks and the view's memo version follows."""
    found = [publish_candidate(u, facts, panels) for u in units]
    return [t for c in found if c is not None and (t := facts.publish_bases.target(c.repo, c.base)) is not None]


def _publish(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Any) -> list[dict[str, Any]]:
    """Publish of the verified branch onto its verified base, enabled only while that base is freshly confirmed on the
    remote (`PublishBases`, `publish_rules.unavailable_reason`)."""
    found = publish_candidate(unit, facts, panels)
    if found is None:
        return []
    reason = unavailable_reason(facts.publish_bases.state(found.repo, found.base), found.base, found.repo)
    if (facts.workstream, found.repo.lower(), found.branch, found.head_sha) in facts.publish_bases.asked:
        return []
    if not reason and (found.repo, found.branch, found.head_sha) in facts.publish_bases.pending:
        return []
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
    """Index the stamped Builds of each Unit for the sidebar and delivery identity."""

    units: Mapping[str, tuple[str, str]]
    builds: Mapping[tuple[str, str], _Builds]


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
    indexed = {ident: tuple((at, i if live else None) for i, (at, live) in enumerate(sorted(rows), 1))
               for ident, rows in builds.items()}
    return Retirements(units_of, indexed)


def unit_round_facts(units: Sequence[Mapping[str, Any]], facts: WorkstreamFacts
                     ) -> tuple[list[list[list[Card]]], Retirements]:
    """``(rounds, retired)``: each unit's rounds (`unit_plan`: its actions and detail) and the `retirements` index."""
    return [[list(r.cards) for r in unit_plan(u)] for u in units], retirements(units, facts)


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
                 panels: Any) -> list[dict[str, Any]]:
    """Land, publish, refresh and recheck. Review choices come from the ledger."""
    if unit["merged"]:
        return []
    return [*_land(unit, gate, facts), *_publish(unit, facts, panels),
            *_refresh_gate(unit, facts), *_recheck_panel(unit, facts, panels)]
