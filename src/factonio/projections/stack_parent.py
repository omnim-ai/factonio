"""Why a Queued Unit whose Build passed still waits: it is stacked on a PR / MR of its own Workstream that has not landed.

`evidence` folds one Workstream's stored facts (the Build's trusted ``- Stack parent Change:`` stamp, the registered
Repository, the served Merge Gate target and its stored observation) into clock-free candidates by Build id, which
`dependencies.stack_waits` matches to Units and the view memoizes. `at` decides each read which candidates still hold:
the observation is of the very head the Workstream serves, current by the refresher's own deadline
(`trail.gate_snapshots.is_gate_snapshot_due`), and no landing of that Change is recorded, in any Workstream. Anything unclear leaves the ordinary reason. Display only: never a gate
verdict, a refresh target or a forge read.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, NamedTuple, Optional

from ..foundation.validators import is_local_only_entry, validate_change_id, validate_repo_path
from ..foundation.vocabulary import VERIFY_PHASES, format_change_ref
from ..metrics.card_repos import remote_repo_index
from ..repos.forge import change_url, repo_forge_id
from ..trail import is_gate_snapshot_due, merged_prs_from_trail
from ..trail.live_progress import canonical_repo_key
from ..verification.panel_parts.stamps import card_header_block, classify_phase
from .watermark import StoreChangedError, open_trail

SENTENCE = "Its Build passed. It's stacked on {ref}, which hasn't landed yet."
READ_ATTEMPTS = 3  # an idle `trail.db` written under an immutable read is re-read, then unclear

_REPO_LINE_RE = re.compile(r"- Repository: `([^`]+)`(?: \(`[^`]+`\))?")
_STACK_LINE_RE = re.compile(r"- Stack parent Change: `([^`#]+)#([1-9][0-9]*)`")
_GATE_KEYS = ("ok", "checked_at", "head_sha", "has_required_checks")  # with the CI counts: all its deadline reads
_CI_KEYS = ("checks_passed", "checks_failed", "checks_pending")
_READS = "stack-parents"  # the one group every candidate's landing is looked up under (rows are scanned once)

Candidate = dict[str, Any]
Waits = dict[str, dict[str, dict[str, str]]]  # workstream -> served Unit key -> the parent's ``{ref, url}``


class Repo(NamedTuple):
    """One unambiguously registered GitHub / GitLab Repository."""

    entry: Mapping[str, Any]  # with its registry ``slug``
    forge: str
    path: str


def _repo(slug: str, info: Any) -> Optional[Repo]:
    if not isinstance(info, Mapping) or is_local_only_entry(info):
        return None
    try:
        forge, path = repo_forge_id(info), validate_repo_path(info.get("repo"))
    except ValueError:
        return None
    return Repo({**info, "slug": str(info.get("slug") or slug)}, forge, path) if forge != "local" else None


def registered(registry: Mapping[str, Any]) -> dict[str, Repo]:
    """Each registered remote Repository by every lowercase name `change_gate_targets` resolves to it (its full path and
    its registry slug); a path registered twice, or a slug two entries share but for case, names none."""
    out: dict[str, Repo] = {}
    twice: set[str] = set()
    for slug, info in registry.items():
        repo = _repo(str(slug), info)
        if repo is not None:
            twice |= {repo.path.lower()} & out.keys()
            out[repo.path.lower()] = repo
    slugs = Counter(str(slug).lower() for slug in registry)
    paths = {name: full.lower() for name, (_, _, full) in remote_repo_index(registry).items()}
    return {name: out[path] for name, path in paths.items()
            if path in out and path not in twice and (name == path or slugs[name] == 1)}


def _once(lines: Sequence[str], label: str, pattern: re.Pattern[str]) -> Optional[re.Match[str]]:
    """The match of the header's one ``label`` line; none, several or a malformed one: ``None``."""
    found = [line for line in lines if line.startswith(label)]
    return pattern.fullmatch(found[0]) if len(found) == 1 else None


def stamped_parent(row: Mapping[str, Any]) -> Optional[tuple[str, int]]:
    """``(lowercase repository path, Change number)`` a Build row's trusted header stacks on, in its own Repository. A
    row's memoized ``header`` (`card_memo.with_units`) is read instead of cutting its body again."""
    header = row.get("header")
    lines = (header if isinstance(header, str) else card_header_block(row.get("body"))).split("\n")
    stack = _once(lines, "- Stack parent Change:", _STACK_LINE_RE)
    repo = _once(lines, "- Repository:", _REPO_LINE_RE) if stack is not None else None
    if stack is None or repo is None or stack.group(1).lower() != repo.group(1).lower():
        return None
    try:
        return stack.group(1).lower(), int(validate_change_id(stack.group(2)))
    except ValueError:
        return None


def _candidate(repo: Repo, target: Mapping[str, Any], gate: Mapping[str, Any]) -> Optional[Candidate]:
    """The clock-free candidate of one served Change whose stored observation is a successful, unmerged one of exactly
    that Change, else ``None``."""
    number = target["change_id"]
    ref, url = format_change_ref(repo.forge, number), change_url(repo.entry, number)
    same = url is not None and gate.get("url") == url and gate.get("forge") == repo.forge \
        and str(gate.get("repo")).lower() == repo.path.lower()
    if ref is None or not same or gate.get("ok") is not True or gate.get("state") not in ("open", "closed"):
        return None
    ci = gate.get("ci") or {}
    return {"ref": ref, "url": url, "repo": repo.path, "slug": repo.entry["slug"], "number": number,
            "head_sha": target.get("head_sha"),
            "gate": {**{k: gate.get(k) for k in _GATE_KEYS}, "ci": {k: ci.get(k) for k in _CI_KEYS}}}


def _recorded(row: Mapping[str, Any], repo: Repo, repos: Mapping[str, Repo]) -> bool:
    """Whether a Build's own runs (``pr_runs``, newest first) record its ``pr``, a Change of ``repo``: every PR field of
    the deciding run names exactly it, an unreadable or conflicting one proves nothing. The Card's text is never read:
    without a recorded target `panel.card_targets` falls back to a Change it names, its own stack parent included."""
    number = row["pr"]["number"]
    url = change_url(repo.entry, number)
    for meta in reversed(row.get("pr_runs") or ()):
        urls = [meta[k] for k in ("published_pr", "pr_url") if meta.get(k) is not None]
        change, path = meta.get("pr_number"), meta.get("repo")
        if url is None or any(not isinstance(u, str) or u.lower() != url.lower() for u in urls) \
                or (change is not None and (type(change) is not int or change != number)) \
                or (path is not None and (not isinstance(path, str) or _named(path, repos) is not repo)):
            return False
        if urls or path is not None:
            return True
    return False


def _serves(row: Mapping[str, Any], repos: Mapping[str, Repo]) -> bool:
    """Whether a Card itself works on its ``pr``: a Verify Card's stamped target, or a Build's `_recorded` one."""
    phase, repo = classify_phase(dict(row)), _named(row["pr"].get("repo"), repos)
    return phase in VERIFY_PHASES or (phase == "build" and repo is not None and _recorded(row, repo, repos))


def _named(name: Any, repos: Mapping[str, Repo]) -> Optional[Repo]:
    return repos.get(str(name).strip().lower())


def _key(pr: Any, repos: Mapping[str, Repo]) -> Optional[tuple[str, Any]]:
    """``(lowercase repository path, Change number)`` of a Card's ``pr``, however it names its registered Repository."""
    repo = _named(pr.get("repo"), repos) if isinstance(pr, Mapping) else None
    return (repo.path.lower(), pr.get("number")) if repo is not None else None


def _doubt(row: Mapping[str, Any], runs: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a run with ``unreadable`` metadata is newer (by run id) than the Build's last run that readably names its
    target (``target_run``): what the Build then worked on is unknown."""
    return max((r["id"] for r in runs if r["unreadable"]), default=0) > (row.get("target_run") or 0)


def evidence(rows: Sequence[Mapping[str, Any]], builds: Iterable[Mapping[str, Any]], targets: Iterable[Mapping[str, Any]],
             gates: Iterable[Mapping[str, Any]], repos: Mapping[str, Repo],
             runs: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, Candidate]:
    """``{Build id: candidate}`` of one Workstream: each of its Build Cards (``builds``: `card_memo.build_stamps` of
    the snapshot ``rows``) stamped on a Change the Workstream itself serves (a Card of ``rows`` works on it, `_serves`)
    whose stored observation in ``gates`` proves it unmerged at its ``targets`` head (`change_gate_targets`). A Build in
    `_doubt` over its ``runs`` (`workstream_reads.load_runs`) neither waits nor serves. Every collection is read once."""
    ids = {b["id"] for b in builds}
    rows = [r for r in rows if str(r.get("id")) not in ids or not _doubt(r, runs.get(str(r.get("id")), ()))]
    parents = {str(r["id"]): p for r in rows if str(r.get("id")) in ids and (p := stamped_parent(r)) is not None}
    wanted = set(parents.values())
    served = {key for r in rows if (key := _key(r.get("pr"), repos)) in wanted and _serves(r, repos)}
    observed = {(g.get("repo_slug"), g.get("change_id")): g for g in gates} if served else {}
    found: dict[tuple[str, int], Candidate] = {}
    for target in targets if served else ():
        key = (str(target["repo"]).lower(), target["change_id"])
        repo, gate = repos.get(key[0]), observed.get((canonical_repo_key(target["repo_slug"]), key[1]))
        candidate = _candidate(repo, target, gate) if key in served and repo is not None and gate is not None else None
        if candidate is not None:
            found[key] = candidate
    return {cid: found[parent] for cid, parent in parents.items() if parent in found}


def _landed(parents: Mapping[tuple[str, int], str]) -> Optional[set[tuple[Optional[str], int]]]:
    """``(lowercase repository or None, number)`` of every recorded landing that may be one of ``parents``
    (``(repository path, number)`` -> registry slug), whichever Workstream recorded it; ``None`` when no readable
    Decision Trail can tell."""
    aliases = {name.lower(): path for (path, _), slug in parents.items() for name in (slug, path)}
    for _ in range(READ_ATTEMPTS):
        try:
            with open_trail(True) as conn:
                if conn is None:
                    return None
                found = merged_prs_from_trail([_READS], card_prs_by_workstream={_READS: list(parents)},
                                              repo_aliases=aliases, conn=conn)
            return {(str(m["repo"]).lower() if m["repo"] else None, m["number"]) for m in found.get(_READS, ())}
        except StoreChangedError:
            continue
        except (sqlite3.Error, OSError):
            return None
    return None


def _current(candidate: Candidate, now: datetime) -> bool:
    """Whether the stored observation is of the served parent head and not yet due. The deadline alone only shortens for
    another head (`gate_snapshot_ttl_s`), so it would accept one for a while."""
    head, gate = candidate["head_sha"], candidate["gate"]
    return head is not None and gate["head_sha"] == head and not is_gate_snapshot_due(gate, now, head_sha=head)


def at(views: Iterable[Any], now_ms: int) -> Waits:
    """The waits that hold at ``now_ms`` (UTC epoch ms) in each memoized ``(detail, attention facts)`` view, landings
    read from the Decision Trail once for all of them (never, without a current candidate)."""
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    current = [(view[0]["workstream"], key, c) for view in views for key, c in (view[1].get("stack_waits") or {}).items()
               if _current(c, now)]
    landed = _landed({(c["repo"], c["number"]): c["slug"] for _, _, c in current}) if current else None
    out: Waits = {}
    for workstream, key, c in current if landed is not None else ():
        if not {(c["repo"].lower(), c["number"]), (None, c["number"])} & (landed or set()):
            out.setdefault(workstream, {})[key] = {"ref": c["ref"], "url": c["url"]}
    return out


def apply(payload: Mapping[str, Any], waits: Waits) -> dict[str, Any]:
    """A list summary or a detail with each held Unit's ``stack_parent`` reason in place of its ``verify_not_started``
    one; never mutates the shared memoized ``payload``."""
    mine = waits.get(payload["workstream"], {})
    return {**payload, "units": [{**u, "queue_reason": _reason(mine[u["key"]])} if u["key"] in mine else u
                                 for u in payload["units"]]}


def _reason(parent: Mapping[str, str]) -> dict[str, Any]:
    return {"kind": "stack_parent", "sentence": SENTENCE.format(ref=parent["ref"]), "on": [],
            "parent": {**parent, "unit_key": None}}


def page_key(waits: Waits) -> tuple[Any, ...]:
    """A hashable digest of every served wait of one list read (part of its rendered page's memo version)."""
    return tuple(sorted((ws, key, p["ref"], p["url"]) for ws, mine in waits.items() for key, p in mine.items()))
