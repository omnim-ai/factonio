"""`/v2` workstream unit actions and retry facts (pure): land / publish / countersign / revoke / refresh / recheck
eligibility and the reasons a unit cannot land. Zero I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Collection, Mapping, Optional, Sequence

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
)
from ..metrics.workstream_summary.core import PENDING_STATUSES, unit_slug
from . import actions
from .served import served_text
from .workstream_units import (Card, Policy, WorkstreamFacts, gate_green, safe_card_id, served_panel_id, specialist_hold,
                               unit_plan)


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


def _publish(unit: Mapping[str, Any], cards: Sequence[Card], facts: WorkstreamFacts, panels: Any
             ) -> list[dict[str, Any]]:
    if unit["state"] != "human":
        return []
    for card in sorted(unit["cards"], key=chrono_key, reverse=True):
        target = publish_target(card)
        if target and can_publish(card, cards, panels) and not local_target_landed(card, unit.get("merged_prs", ())):
            return [actions.publish_change_action(
                repo=target[0], branch=target[1], expected_head_sha=target[2],
                title=served_text(unit["title"], 256, facts.host_roots) or target[1], workstream=facts.workstream,
                card_id=safe_card_id(card.get("id")))]
    return []


def retry_round(cards: Sequence[Card], rounds: Optional[Sequence[Sequence[Card]]] = None) -> Optional[int]:
    """The 1-based round index of a unit's automatic Build retry that is queued or running, else ``None``
    (``rounds``: the cards' `unit_rounds`, when the caller already has them)."""
    rounds = unit_rounds(cards) if rounds is None else rounds
    last = rounds[-1][0] if len(rounds) > 1 else None
    return len(rounds) if last is not None and norm_phase(last) == "build" and last.get("status") in \
        PENDING_STATUSES else None


def max_rounds(max_retries: Any) -> Optional[int]:
    """``1 + max_retries`` when ``max_retries`` is an integer >= 0 (never a bool), else ``None``."""
    return 1 + max_retries if type(max_retries) is int and max_retries >= 0 else None


def retry_reason(charge: Optional[int], max_retries: Any, running: bool = True) -> str:
    """The status sentence of a queued or running follow-up Build: ``Retry N of L`` by its charge ordinal ``charge``
    and the configured Retry limit (``L`` omitted when unknown), never its round; an uncharged Build (``None``) is no
    Retry. ``queued`` until its worker starts, ``running`` only while it runs."""
    state = "running" if running else "queued"
    if charge is None:
        return f"A follow-up Build is {state}"
    limit = max_retries if type(max_retries) is int and max_retries >= 1 else None
    return f"Retry {charge}{'' if limit is None else f' of {limit}'} is {state}"


def build_charge(build: Card, budgets: Mapping[str, Mapping[str, Any]]) -> Optional[int]:
    """The 1-based ordinal of ``build`` among its Unit's charged Builds (`WorkstreamFacts.budgets` ``charged_ids``),
    else ``None`` (no Retry: uncharged, uncounted or unknown)."""
    bid = str(build.get("id"))
    charged = list((budgets.get(bid) or {}).get("charged_ids") or ())
    return charged.index(bid) + 1 if bid in charged else None


def build_reason(build: Card, facts: WorkstreamFacts) -> str:
    """`retry_reason` of one queued or running follow-up Build from the Unit's one charge decision."""
    return retry_reason(build_charge(build, facts.budgets), facts.meta.get("max_retries"),
                        build.get("status") == "running")


def pending_reason(cards: Sequence[Card], facts: WorkstreamFacts,
                   rounds: Optional[Sequence[Sequence[Card]]] = None) -> Optional[str]:
    """`build_reason` of the unit's queued or running follow-up Build (`retry_round`), else ``None``."""
    rounds = unit_rounds(cards) if rounds is None else rounds
    return build_reason(rounds[-1][0], facts) if retry_round(cards, rounds) is not None else None


def charged_reason(cards: Sequence[Card], facts: WorkstreamFacts, rounds: Optional[Sequence[Sequence[Card]]] = None,
                   state: str = "running") -> Optional[str]:
    """`build_reason` when the unit (``state``) is queued or running its newest Build and that Build is a charged
    Retry (also the first Build of a row on a new Change), else ``None``."""
    build = (unit_rounds(cards) if rounds is None else rounds)[-1][0] if cards else None
    if state not in ("queued", "running") or build is None or build.get("status") not in PENDING_STATUSES:
        return None
    return build_reason(build, facts) if build_charge(build, facts.budgets) is not None else None


def retry_view(cards: Sequence[Card], max_retries: Any, rounds: Optional[Sequence[Sequence[Card]]] = None
               ) -> Optional[dict[str, Optional[int]]]:
    """``{round, max_rounds}`` of the unit's queued or running Build retry (`retry_round`), else ``None``."""
    index = retry_round(cards, rounds)
    return None if index is None else {"round": index, "max_rounds": max_rounds(max_retries)}


Chrono = tuple[float, float, str]  # `chrono_key`
_Builds = tuple[tuple[Chrono, Optional[str]], ...]
_UNRESOLVED: Policy = ("ask", None, None)


@dataclass(frozen=True)
class Retirements:
    """One Workstream's retirement index (`retirements`), shared by both rejection kinds. ``units``: delivery group key
    -> its rejections' ``(Unit stamp, registered slug)`` (`_rejection_identity`); ``builds``: that identity -> every
    Build stamped with it (`_build_identity`), archived ones included, oldest first, as ``(chrono_key, its
    `build_reason` while queued or running, else None)``; ``order``: card id -> `chrono_key`; ``panels``: panel id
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

    def retirement(self, key: str, start: Optional[Chrono]) -> tuple[bool, Optional[str]]:
        """``(retired, reason)`` of the rejection round governing delivery group ``key``: retired exactly when a Build
        stamped with the same Unit and Repository was created after the round's start (``start``: `round_start`,
        `failing_start`), whatever its status; with the `build_reason` of the newest such Build while one is queued or
        running, else ``None`` (superseded: nothing to decide). An unidentified rejection or an unattributed round
        (``None``) is never retired."""
        ident = self.units.get(key)
        if ident is None or start is None:
            return False, None
        later = [reason for at, reason in self.builds.get(ident, ()) if at > start]
        pending = [reason for reason in later if reason is not None]
        return bool(later), pending[-1] if pending else None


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
    builds: dict[tuple[str, str], list[tuple[Chrono, Optional[str]]]] = {}
    for build in facts.builds:
        if (ident := _build_identity(build, facts)) is not None:
            builds.setdefault(ident, []).append((chrono_key(build), build_reason(build, facts)
                                                 if build.get("status") in PENDING_STATUSES else None))
    order: dict[str, Chrono] = {}
    panels: dict[str, Chrono] = {}
    for card in facts.cards:
        at = order[str(card.get("id"))] = chrono_key(card)
        if isinstance(panel := card.get("panel_id"), str) and (panel not in panels or at < panels[panel]):
            panels[panel] = at
    indexed = {ident: tuple(sorted(rows, key=lambda row: row[0])) for ident, rows in builds.items()}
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
    reason = pending_reason(unit["cards"], facts, rounds)
    rounds = rounds[:-1] if reason is not None else [unit["cards"]]
    target = countersign_target(unit["key"], [c for rnd in rounds for c in rnd], panels)
    slug = _change_slug(target["repo"], facts) if target is not None else None
    if target is None or slug is None:
        return []
    if reason is None:
        start = retired.failing_start(target["verify_card_ids"], target["panel_id"])
        done, reason = retired.retirement(str(unit["key"]), start)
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
    return [*_land(unit, gate, facts), *_publish(unit, facts.cards, facts, panels),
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
