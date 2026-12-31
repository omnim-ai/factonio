"""Publish availability of the `/v2` Workstream views: the stored remote base observations of one read
(`load`, one indexed snapshot), the facts each view decides Publish from (`workstream_units.PublishBases`) and the memo version
of a view that read any (`versions`, `record`). What an observation proves is `repos.publish_rules`'s decision;
nothing here runs Git or starts a refresh.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Hashable, Iterable, Mapping, NamedTuple

from ..repos.publish_remote import base_target
from ..trail import base_key, read_remote_bases
from ..repos.publish_rules import UNKNOWN, observed_state
from . import memo
from .workstream_units import PublishBases

REMOTE = "origin"  # what `POST /publish-change` publishes to


def load(registry: Mapping[str, Any]) -> PublishBases:
    """Every stored observation as it reads now, with the remote each registered Repository publishes to (none for a
    malformed entry: its Publish stays unconfirmed; ``forge`` ``local``: it never publishes)."""
    now_ms, remotes = int(time.time() * 1000), dict[str, Mapping[str, Any]]()
    for entry in registry.values():
        try:
            target = base_target(entry, REMOTE, "")
        except (AttributeError, ValueError):
            continue
        remotes[target["repo"]] = target
    from ..ledger.publications import publications
    pending = frozenset((ev.get("repo"), ev.get("branch"), ev.get("expected_head_sha"))
                        for row in publications() for ev in [row["evidence"]]
                        if row["pending"] or ev.get("waiting_for_owner"))
    from ..ledger.questions import all_questions
    # The precise offer replaces the generic prompt, including after Not now for this commit.
    asked = frozenset((q.asked.stream, d["repo"].lower(), d.get("change_id", d["branch"]), d["head"])
                      for q in all_questions() if not q.end or q.end.data.get("option") == "not_now"
                      for field in ("publication", "landing") if (d := q.asked.data.get(field)))
    return PublishBases(remotes, {key: observed_state(seen, now_ms) for key, seen in read_remote_bases().items()}, pending, asked)


class _Record(NamedTuple):
    under: Hashable
    keys: tuple[str, ...]  # `base_key` of every target the view decided Publish from
    states: tuple[str, ...]
    version: Hashable


_LOCK = threading.Lock()
_RECORDS: dict[str, _Record] = {}
_RECORDS_MAX = 16 * memo.MAX_ENTRIES  # outlives every memoized view: a view without its record is a cold one


def _states(bases: PublishBases, keys: Iterable[str]) -> tuple[str, ...]:
    return tuple(bases.states.get(k, UNKNOWN) for k in keys)


def versions(unders: Mapping[str, Hashable], bases: PublishBases) -> dict[str, Hashable]:
    """The memo version of each view given its version ``unders[name]`` without Publish availability: unchanged while
    the targets it decided from still read the same (none: always), else ``under`` with their new states. A changed or
    expired observation so re-projects only the Workstreams that rest on it."""
    with _LOCK:
        known = {n: r for n, u in unders.items() if (r := _RECORDS.get(n)) is not None and r.under == u}
    return {n: u if (r := known.get(n)) is None else r.version if (now := _states(bases, r.keys)) == r.states else (u, now)
            for n, u in unders.items()}


def record(name: str, under: Hashable, version: Hashable, view: Any, bases: PublishBases) -> None:
    """Record what the ``view`` of ``name`` stored under ``version`` decided from (`versions` reads it back)."""
    keys = tuple(base_key(t) for t in view[1]["publish_targets"])
    with _LOCK:
        memo.remember_bounded(_RECORDS, name, _Record(under, keys, _states(bases, keys), version), _RECORDS_MAX)


def persistable(views: Mapping[str, Any]) -> dict[str, Any]:
    """The views a restarted process may restore: never one that rests on an observation, which may expire meanwhile."""
    return {n: v for n, v in views.items() if not v[1]["publish_targets"]}
