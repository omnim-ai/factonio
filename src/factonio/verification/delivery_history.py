"""Which Changes of a bound Workstream are confirmed merged, and which merges on the fork a merged release brought upstream (pure).

A `ConfirmedMerge` is a recorded landing or a merged gate, held against the publication that opened the Change: never against
today's integration branch, and never by the commit the Change was opened at, because it may have grown. What a release
contains is kept as pairs of commits that Git proved while it had both (`CONTAINMENT_DECISION` rows): Git can prune them later.
No name, time or order proves anything, and nothing here permits a new delivery.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import CONTAINMENT_DECISION, on_fork

Row = Mapping[str, Any]


class CommitOf(NamedTuple):
    """One commit of one Change: the same commit of another project or Change is another one. Change 0 is none: the commit is
    that of a combined round of the fork ``repo``."""

    host: str
    repo: str
    change_id: int
    sha: str


Proven = frozenset[tuple[CommitOf, CommitOf]]  # (the head a release merged at, a commit of the fork that it contains)


class ConfirmedMerge(NamedTuple):
    """One merged Change. ``head`` is the commit that merged, ``opened_head`` the published one and ``landed`` the commit its
    base branch got; ``""`` for what is not known. Without a ``base_branch`` it merged, but nobody said where.
    ``workstream`` and ``revision`` say who published it."""

    host: str
    repo: str
    change_id: int
    source_repo: str
    source_branch: str
    base_branch: str
    opened_head: str
    head: str
    landed: str
    workstream: str
    revision: str

    @property
    def commit(self) -> str:
        return self.landed or self.head

    def at(self, sha: str) -> CommitOf:
        return CommitOf(self.host, self.repo, self.change_id, sha)

    def brought(self, merge: ConfirmedMerge, proven: Proven) -> bool:
        """Whether this release is known to contain ``merge``. A proof about its head also counts once the commit it landed as
        is known: only the best known commit is ever proven."""
        return bool(self.head) and (self.head in (merge.head, merge.landed)
                                    or any((self.at(self.head), merge.at(sha)) in proven for sha in (merge.commit, merge.head)))


def _low(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _name(value: Any) -> str:
    return value if isinstance(value, str) else ""


_IDENTITY: tuple[tuple[str, Callable[[Any], str]], ...] = (
    ("host", _low), ("target_repo", _low), ("source_repo", _low), ("source_branch", _name), ("base_branch", _name))


def merge_of(opened: Row, facts: Row, *, landed: str = "landed_sha") -> Optional[ConfirmedMerge]:
    """The merge that ``facts`` report of the Change published as ``opened``; ``None`` when they name another project, source
    or base branch. ``landed``: the key of the commit its base branch got."""
    pairs = [(same(facts.get(key)), same(opened.get(key))) for key, same in _IDENTITY]
    if any(said and named and said != named for said, named in pairs):
        return None
    return ConfirmedMerge(
        _low(opened.get("host")), _low(opened.get("target_repo")), opened.get("change_id") or 0, _low(opened.get("source_repo")),
        _name(opened.get("source_branch")), _name(facts.get("base_branch")), _low(opened.get("head_sha")), _low(facts.get("head_sha")),
        _low(facts.get(landed)), _name(opened.get("workstream")), _name(opened.get("binding_revision")))


def merge_read(opened: Row, snapshot: Row) -> Optional[ConfirmedMerge]:
    """`merge_of` a Merge Gate snapshot, ``None`` unless it says merged."""
    if snapshot.get("state") != "merged":
        return None
    said = snapshot.get("merge") or {}
    names = ("base_branch", "head_sha", "merge_commit_sha", "source_repo", "source_branch")
    return merge_of(opened, {**{name: said.get(name) or snapshot.get(name) for name in names},
                             "target_repo": snapshot.get("target_repo") or snapshot.get("repo")}, landed="merge_commit_sha")


ChangeKey = tuple[bool, str, int]  # whether it is on the fork, its project and its number


def change_key(evidence: Row) -> Optional[ChangeKey]:
    """Of the evidence of a delivery row or of a snapshot; ``None`` when it names no numbered Change."""
    number = evidence.get("change_id")
    return (on_fork(evidence), _low(evidence.get("target_repo") or evidence.get("repo")), number) if type(number) is int else None


def fork_merges(published: Iterable[Row], landed: Iterable[Row], snapshots: Iterable[Row]) -> list[ConfirmedMerge]:
    """Every merge into an integration branch: each landing, which was held against its publication when it was recorded, then
    each other published Change that was read as merged. All arguments hold evidence or snapshots."""
    mine = [ev for ev in landed if on_fork(ev)]
    done, opened = {change_key(ev) for ev in mine}, {change_key(ev): ev for ev in published if on_fork(ev)}
    read = [merge_read(opened[key], s) for s in snapshots if (key := change_key(s)) in opened and key not in done]
    return [m for m in (*(merge_of(ev, ev) for ev in mine), *read) if m is not None]


def is_release(evidence: Row) -> bool:
    return evidence.get("from_integration") is True and type(evidence.get("change_id")) is int


# --- what a registration has to keep --------------------------------------------------------------------------------------


class History(NamedTuple):
    """Every confirmed merge of one registration, whoever published it, and what is already proven of them."""

    merges: Sequence[ConfirmedMerge]  # into the fork, and the newest combined round of each branch as one
    releases: Sequence[ConfirmedMerge]  # newest first
    proven: Proven

    def unproven(self) -> list[ConfirmedMerge]:
        """Those of ``merges`` that no release is known to have brought upstream for the Workstream that owns them."""
        return [m for m in self.merges if is_full_sha(m.commit)
                and not any(counts_for(r, m) and r.brought(m, self.proven) for r in self.releases)]


def counts_for(release: ConfirmedMerge, merge: ConfirmedMerge) -> bool:
    """Whether ``release`` surely counts for the Workstream of ``merge``: it is its own, or of the branch the merge went into."""
    return release.workstream == merge.workstream or (release.source_repo, release.source_branch) == (merge.repo, merge.base_branch)


def newest_rounds(rows: Iterable[Row]) -> dict[tuple[str, str], Row]:
    """The evidence of the newest local Verify round of each branch, by Workstream and branch."""
    return {(_name(r["workstream"]), ev["branch"]): ev for r in rows if r["decision"] == "spawn_verify"
            and isinstance((ev := r["evidence"]).get("branch"), str) and ev.get("pr_number") is None}


def combined_commit(evidence: Row) -> str:
    """The commit of a combined round, ``""`` for another one."""
    return _low(evidence.get("head_sha")) if evidence.get("stage") == "combined" else ""


def published_in(rows: Iterable[Row]) -> list[Row]:
    return [r["evidence"] for r in rows if r["decision"] == "publish_change" and r["result"] == "published"]


def landed_in(rows: Iterable[Row]) -> list[Row]:
    return [r["evidence"] for r in rows if r["decision"] == "land_change" and r["result"] == "merged"]


def history_of(rows: Sequence[Row], snapshots: Sequence[Row], landing: Optional[Row] = None) -> History:
    """The `History` in the delivery ``rows`` of one registration and the ``snapshots`` of its Changes, with the ``landing``
    that is about to be recorded."""
    published, landed = published_in(rows), [*landed_in(rows), *([] if landing is None else [landing])]
    opened = {change_key(ev): ev for ev in published if is_release(ev)}
    found = [*(merge_of(opened[key], ev) for ev in landed if (key := change_key(ev)) in opened),
             *(merge_read(opened[key], s) for s in snapshots if (key := change_key(s)) in opened)]
    releases = list(dict.fromkeys(m for m in reversed(found) if m is not None and m.base_branch and is_full_sha(m.head)))
    rounds = [ConfirmedMerge(host, fork, 0, fork, branch, branch, sha, sha, "", workstream, _name(ev.get("binding_revision")))
              for (workstream, branch), ev in newest_rounds(rows).items() if (sha := combined_commit(ev))
              for host, fork in dict.fromkeys((r.host, r.source_repo) for r in releases)]
    return History([*fork_merges(published, landed, snapshots), *rounds], releases, proven_in(rows))


def proof_evidence(release: ConfirmedMerge, merges: Iterable[ConfirmedMerge]) -> dict[str, Any]:
    """The evidence of one `CONTAINMENT_DECISION` row."""
    return {"release": {**release.at(release.head)._asdict(), "source_repo": release.source_repo, "source_branch": release.source_branch,
                        "base_branch": release.base_branch},
            "contains": [{**m.at(m.commit)._asdict(), "base_branch": m.base_branch, "workstream": m.workstream} for m in merges]}


def _commit_in(raw: Any) -> Optional[CommitOf]:
    if not isinstance(raw, Mapping):
        return None
    host, repo, number, sha = (raw.get(name) for name in CommitOf._fields)
    if not (isinstance(host, str) and isinstance(repo, str) and repo and type(number) is int and is_full_sha(sha)):
        return None
    return CommitOf(host, repo, number, str(sha).lower())


def _proofs(evidence: Row) -> Iterator[tuple[CommitOf, CommitOf]]:
    """What one `CONTAINMENT_DECISION` row proves; nothing for a malformed part."""
    release, contains = _commit_in(evidence.get("release")), evidence.get("contains")
    if release is None or not isinstance(contains, list):
        return
    for raw in contains:
        merge = _commit_in(raw)
        if merge is not None:
            yield release, merge


def proven_in(rows: Iterable[Row]) -> Proven:
    return frozenset(pair for r in rows if r["decision"] == CONTAINMENT_DECISION for pair in _proofs(r["evidence"]))
