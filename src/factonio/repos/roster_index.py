"""Which targets of `trail.db` may hold a specialist roster: the index a read asks before it decides any review
(pure; `specialist_gate.roster_index` reads its rows, and `specialist_gate` alone decides a review)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


def repo_spellings(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """The ``repo_slug`` values a Repository's rows may carry (its slug, ``owner/repo`` and that lowercased)."""
    repo = str(entry.get("repo") or "")
    return str(entry.get("slug") or ""), repo, repo.lower()


@dataclass(frozen=True)
class RosterIndex:
    """Every target a ``spawn_verify`` row of any Workstream recorded a specialist roster for (``(repo_slug,
    ("pr", n) | ("branch", b))``) and every ``published`` ``publish_change`` link (``(repo_slug, n, branch)``), from
    `specialist_gate.roster_index`. A superset of the targets `specialist_gate.target_rounds` can find a roster for
    (superseded rows and any head or base count), so a target outside it has none."""

    rostered: frozenset[tuple[str, tuple[str, Any]]] = frozenset()
    links: frozenset[tuple[str, Any, str]] = frozenset()

    def of(self, spellings: Sequence[str]) -> tuple[frozenset[Any], frozenset[Any]]:
        """The entries of the Repository spelled ``spellings`` (`repo_spellings`): empty when it has no roster."""
        keys = set(spellings) - {""}
        rostered = frozenset(r for r in self.rostered if r[0] in keys)
        return rostered, frozenset(link for link in self.links if link[0] in keys) if rostered else frozenset()

    def covers(self, spellings: Sequence[str], target: Mapping[str, Any]) -> bool:
        """Whether the Repository spelled ``spellings`` may hold a roster of ``target``: its own rounds or, for a
        Change, a rostered branch a published link names (`specialist_gate._round_matches`)."""
        rostered, links = self.of(spellings)
        own = {t for _, t in rostered}
        if "branch" in target:
            return ("branch", target["branch"]) in own
        number = target["pr_number"]
        return ("pr", number) in own or any(n == number and ("branch", b) in own for _, n, b in links)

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
        elif decision == "publish_change" and result == "published" and isinstance(branch, str) \
                and isinstance(ev.get("change_id"), _SCALAR):
            links.add((repo, ev["change_id"], branch))
    return RosterIndex(frozenset(rostered), frozenset(links))
