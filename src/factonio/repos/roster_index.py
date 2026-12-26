"""Which targets of `trail.db` may hold a specialist roster: the index a read asks before it decides any review
(pure; `specialist_gate.roster_index` reads its rows, and `specialist_gate` alone decides a review)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any, NamedTuple, Optional


RERUN_EVIDENCE = "_rerun_evidence"  # The private key of a decided `/v2` review for its `rerun_evidence`; never served.


class GoverningRound(NamedTuple):
    """The rostered round that decides one live review (`specialist_gate.specialist_reviews`), for `rerun_evidence`: its
    Repository's entry, current reviewers and required revision, the request it answers, its row, its roster with every
    attempt and its `rounds.round_binding`."""

    entry: Mapping[str, Any]
    reviewers: Sequence[Mapping[str, Any]]
    revision: Optional[str]
    request: Mapping[str, Any]
    row: Mapping[str, Any]
    roster: Mapping[str, Any]
    binding: Mapping[str, Any]

from ..foundation.vocabulary import on_fork


def repo_spellings(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """The ``repo_slug`` values a Repository's rows may carry (its slug, ``owner/repo`` and that lowercased)."""
    repo = str(entry.get("repo") or "")
    return str(entry.get("slug") or ""), repo, repo.lower()


@dataclass(frozen=True)
class RosterIndex:
    """Every target a ``spawn_verify`` row of any Workstream recorded a specialist roster for (``(repo_slug,
    ("pr", n) | ("branch", b))``) and every ``published`` ``publish_change`` link (``(repo_slug, n, branch)``), from
    `specialist_gate.roster_index`. A superset of the targets `specialist_gate.RepoRounds` can find a roster for
    (superseded rows and any head or base count), so a target outside it has none."""

    rostered: frozenset[tuple[str, tuple[str, Any]]] = frozenset()
    links: frozenset[tuple[str, Any, str]] = frozenset()

    @cached_property
    def slugs(self) -> frozenset[str]:
        """Every ``repo_slug`` holding a roster."""
        return frozenset(slug for slug, _ in self.rostered)

    @cached_property
    def _linked(self) -> dict[tuple[str, Any], list[str]]:
        out: dict[tuple[str, Any], list[str]] = {}
        for slug, number, branch in self.links:
            out.setdefault((slug, number), []).append(branch)
        return out

    def covers(self, spellings: Sequence[str], target: Mapping[str, Any]) -> bool:
        """Whether the Repository spelled ``spellings`` may hold a roster of ``target``: its own rounds or, for a
        Change, a rostered branch a published link names (`specialist_gate._round_matches`). Keyed lookups, never a
        pass over the index: a read asks once per target."""
        keys = set(spellings) - {""}
        own = ("branch", target["branch"]) if "branch" in target else ("pr", target["pr_number"])
        linked = () if "branch" in target else [b for k in keys for b in self._linked.get((k, own[1]), ())]
        return any((k, t) in self.rostered for t in (own, *(("branch", b) for b in linked)) for k in keys)

    def merged(self, newer: RosterIndex) -> RosterIndex:
        return RosterIndex(self.rostered | newer.rostered, self.links | newer.links)


# A ``pr_number`` / ``change_id`` `specialist_gate._round_matches` may find equal to a Change number.
_SCALAR = (int, float)


def index_rosters(rows: Iterable[tuple[str, Any, Any, Mapping[str, Any]]]) -> RosterIndex:
    """The `RosterIndex` of ``(repo_slug, decision, result, evidence)`` rows (pure). Any non-null ``specialists``
    value counts (a malformed roster blocks a review too)."""
    rostered: set[tuple[str, tuple[str, Any]]] = set()
    links: set[tuple[str, Any, str]] = set()
    for repo, decision, result, ev in rows:
        pr, branch = ev.get("pr_number"), ev.get("branch")
        if decision == "spawn_verify" and ev.get("specialists") is not None:
            if isinstance(pr, _SCALAR):
                rostered.add((repo, ("pr", pr)))
            elif pr is None and isinstance(branch, str):
                rostered.add((repo, ("branch", branch)))
        elif decision == "publish_change" and result == "published" and not on_fork(ev) and isinstance(branch, str) \
                and isinstance(ev.get("change_id"), _SCALAR):
            links.add((repo, ev["change_id"], branch))
    return RosterIndex(frozenset(rostered), frozenset(links))
