"""The Verify history of one Workstream read, indexed once so that any number of targets are judged over it.

`orchestrator.preview_evidence` reads both stores and builds one `VerifyIndex` per read; nothing outlives that read. Each
Verify Card and round is parsed once, then every target gets the `VerifyFacts` holding just what its own decision can
depend on, in the stores' order: the rules of Publish and the Merge Gate decide over that as over the whole history. What
a Change or a branch had proven before is asked of its `verify_history.History` instead, one pass over the same facts.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping, Sequence
from functools import partial
from typing import Any, Optional

from ..config.config import resolve_repo_slug
from ..foundation.vocabulary import trail_phase_filter_values
from ..verification.merge_only import admissions
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import VERIFY_PHASES
from ..verification.panel import classify_phase_from_card, local_target_from_body, parse_unit_slug
from ..verification.rounds import RoundTarget, names_no_target
from ..verification.verify_facts import Row, RunsByTask, VerifyFacts
from .rebase_provenance import UPDATE_DECISIONS
from .round_scope import (
    CheckCard, Named, check_card, landing_history, recorded_revision, recorded_slugs, round_records,
)
from .verify_history import ChangeFacts, card_names, round_names

Places = dict[Hashable, list[int]]  # what is asked for -> where it is in the stored order


def _evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    ev = row["evidence"]
    return ev if isinstance(ev, Mapping) else {}


def _places(keys: Iterable[Iterable[Hashable]]) -> Places:
    found: Places = {}
    for at, names in enumerate(keys):
        for name in names:
            found.setdefault(name, []).append(at)
    return found


def _picked(items: Sequence[Any], places: Places, names: Iterable[Hashable]) -> list[Any]:
    """The ``items`` filed under any of ``names``, each once, in their own order."""
    return [items[at] for at in sorted({at for name in names for at in places.get(name, ())})]


def _row_names(row: Mapping[str, Any]) -> list[Hashable]:
    """What a Trail row is asked for by. A malformed number is of no known Change; a round with one may be of any."""
    ev, slug = _evidence(row), row["repo_slug"]
    number = ev.get("change_id")
    change = [number] if isinstance(number, (int, float)) else []
    if row["decision"] in UPDATE_DECISIONS:
        return [("update", n) for n in change] + [("from", n, full_sha_or_none(ev.get("old_head_sha"))) for n in change]
    if row["decision"] == "publish_change":
        return [("published", slug, n) for n in change]
    if row["decision"] != "spawn_verify":
        return []
    if names_no_target(ev):
        return [("unknown", slug)]
    if ev.get("pr_number") is not None:
        return [("round", slug, ev["pr_number"])]
    branch = ev.get("branch")
    return [("local", slug, branch, *recorded_revision(ev)), ("branch", slug, branch)] if isinstance(branch, str) else []


class TrailRows:
    """Every Verify round, publication and Change update of any Workstream in append order, superseded ones too."""

    def __init__(self, rows: Sequence[Row]) -> None:
        self.rows = rows
        self._places = _places(map(_row_names, rows))

    def updates(self, number: int, head_sha: str) -> list[Row]:
        """The recorded base updates that may lead Change ``number`` of any Repository on from ``head_sha``."""
        found: set[int] = set()
        heads: list[Any] = [head_sha]
        while heads:
            new = [at for at in self._places.get(("from", number, heads.pop()), ()) if at not in found]
            found.update(new)
            heads += [head for at in new if (head := full_sha_or_none(_evidence(self.rows[at]).get("new_head_sha")))]
        return [self.rows[at] for at in sorted(found)]

    def of_branch(self, slugs: Iterable[str], branch: str) -> list[Row]:
        """Every round of the local ``branch`` and each that names no target."""
        return _picked(self.rows, self._places, [n for s in slugs for n in (("branch", s, branch), ("unknown", s))])

    def of_change(self, repo: str, slug: str, number: int) -> list[Row]:
        """Every row that Change ``number`` of ``repo``, named ``slug``, depends on: its rounds, the publications that
        name it with the local rounds of exactly what they published, its updates and each round that names no target."""
        slugs = recorded_slugs(repo) | {slug}
        published = [("published", s, number) for s in slugs]
        local = [("local", s, ev.get("branch"), *recorded_revision(ev)) for s in slugs
                 for ev in map(_evidence, _picked(self.rows, self._places, published)) if isinstance(ev.get("branch"), str)]
        return _picked(self.rows, self._places, [
            *published, *local, ("update", number), *(("round", s, number) for s in slugs), *(("unknown", s) for s in slugs)])


def _admitted(rows: Optional[Sequence[Row]]) -> Optional[dict[int, list[Row]]]:
    """The merge-only admissions by the number of their Change; ``None`` when any record is unreadable."""
    if rows is None:
        return None
    found: dict[int, list[Row]] = {}
    try:
        for row in rows:
            for admission in admissions([row]):
                found.setdefault(admission.change["change_id"], []).append(row)
    except ValueError:
        return None
    return found


class VerifyIndex:
    """``cards``: every worker Card of the ``workstream``, archived too, in creation order, with its ``runs``. Only a
    Change needs ``merge_only``, the merge-only Build records (``None``: unreadable), and ``checks``, every Verify Card
    of the board with its runs."""

    def __init__(self, workstream: str, cards: Sequence[Row], runs: RunsByTask, trail: TrailRows,
                 merge_only: Optional[Sequence[Row]] = (), checks: Sequence[tuple[Row, list[Row]]] = ()) -> None:
        self.workstream, self._cards, self._runs, self.trail = workstream, cards, runs, trail
        self._local: dict[tuple[str, str], list[Row]] = {}
        for card in cards:
            target = local_target_from_body(card.get("body")) if card["status"] != "archived" else None
            if target is not None:
                self._local.setdefault((target["branch"], target["head_sha"]), []).append(card)
        phases = trail_phase_filter_values("verify")
        self._rounds = sorted((r for r in trail.rows if r["decision"] == "spawn_verify" and r["workstream"] == workstream
                               and r["phase"] in phases), key=lambda r: (str(r["ts"]), r["seq"]), reverse=True)
        self._round_places = _places(round_names(_evidence(r)) for r in self._rounds)
        self._checks = [check_card(task, task_runs) for task, task_runs in checks]
        self._check_places = _places([*card_names(c.task), c.named] for c in self._checks)
        self._merge_only = _admitted(merge_only)
        self._builds = _places([parse_unit_slug(c.get("body"))] if classify_phase_from_card(c) == "build" else [] for c in cards)
        self._changes: dict[tuple[str, int], ChangeFacts] = {}
        self._branches: Optional[Places] = None

    def local(self, branch: str, head_sha: str) -> VerifyFacts:
        """What decides for exactly ``head_sha`` of the local ``branch``."""
        cards = self._local.get((branch, head_sha), [])
        rounds = _picked(self._rounds, self._round_places, [n for c in cards for n in card_names(c)])
        return VerifyFacts(self.workstream, runs=self._runs, local={branch: cards}, rounds=rounds)

    def change(self, repo: str, number: int) -> ChangeFacts:
        """What decides for Change ``number`` of ``repo``, whatever its head: its own Verify Cards and those its rounds
        and Panels name. Its rounds are found for a claim of a Workstream and Unit, not of a Card or Panel."""
        if (repo, number) not in self._changes:
            self._changes[repo, number] = self._change(repo, number)
        return self._changes[repo, number]

    def _change(self, repo: str, number: int) -> ChangeFacts:
        slug = resolve_repo_slug(repo)
        rows = self.trail.of_change(repo, slug, number)
        own = [r.evidence for r in round_records(rows, repo, slug, number)
               if r.linked_change is not None or r.evidence.get("pr_number") == number]
        checks = _picked(self._checks, self._check_places,
                         [Named(repo.lower(), number, None), *(n for ev in own for n in round_names(ev))])
        admitted = None if self._merge_only is None else self._merge_only.get(number, [])
        builds = _picked(self._cards, self._builds, {a.unit for a in admissions(admitted or ())})
        facts = VerifyFacts(self.workstream, builds, self._runs, merge_only=admitted,
                            checks=[(c.task, c.runs) for c in checks], updates=partial(self.trail.updates, number))
        return ChangeFacts(repo, landing_history(repo, RoundTarget(slug, number, None), checks, rows), facts)

    def branch(self, repo: str, branch: str) -> ChangeFacts:
        """What was ever reviewed of the local ``branch`` of ``repo`` for this Workstream, at any head, archived Cards too."""
        slug, places = resolve_repo_slug(repo), self._reviews()
        checks = [CheckCard(card, self._runs.get(card["id"], []), Named(repo.lower(), None, branch))
                  for card in _picked(self._cards, places, [(repo.lower(), branch)])]
        rows = self.trail.of_branch(recorded_slugs(repo) | {slug}, branch)
        return ChangeFacts(repo, landing_history(repo, RoundTarget(slug, None, branch), checks, rows),
                           VerifyFacts(self.workstream, runs=self._runs))

    def _reviews(self) -> Places:
        """The Verify Cards of the Workstream by the local branch they review."""
        if self._branches is None:
            self._branches = _places(
                [(str(target["repo"] or "").lower(), target["branch"])] if classify_phase_from_card(card) in VERIFY_PHASES
                and (target := local_target_from_body(card.get("body"))) is not None else [] for card in self._cards)
        return self._branches
