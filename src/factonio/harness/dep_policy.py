"""Pure ``dep_cache`` policy (zero I/O): which setup steps fill a cacheable dependency tree, the snapshot key, the
verdict on one snapshot entry and on its symlink chains, the least-recently-used eviction plan and the fixed-key
setup receipt field.

The copy-on-write shell (`dep_snapshot`) gathers the facts (step argv, lockfile digests, probe output, entry kinds
and link targets, store entries) and only acts on the decisions made here.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
from collections import deque
from dataclasses import dataclass
from typing import Any, Collection, Mapping, Optional, Sequence, Union

# Zero imports beyond the stdlib keep this core the most stable harness module (Stable Dependencies): `schema` and
# `dep_snapshot` depend on it. ``MAX_DEP_TREES`` mirrors `validators.MAX_DEP_TREES` (a test pins the two).
MAX_DEP_TREES = 8
SCHEMA_TAG = "factonio-dep-cache/v1"
DEP_CACHE_STATUSES: tuple[str, ...] = ("disabled", "hit", "miss_sealed", "miss_not_cacheable", "bypassed", "fallback")
REASONS: tuple[str, ...] = (
    "cow_unsupported", "cross_device", "container_runtime", "store_unusable", "lockfile_missing", "probe_failed",
    "ambiguous_step", "tracked_tree", "target_exists", "step_side_effects", "unsafe_symlink", "special_file",
    "baked_path", "size_cap", "cow_failed", "entry_corrupt", "lock_busy",
)
# Statuses that carry a reason code; the rest always report ``reason: null``.
_REASONED = frozenset({"miss_not_cacheable", "bypassed", "fallback"})
# The receipt status of a run is the most severe tree outcome, in this order.
_SEVERITY: tuple[str, ...] = ("fallback", "bypassed", "miss_not_cacheable", "miss_sealed", "hit")
KEY_FIELDS: tuple[str, ...] = (
    "approval_key", "steps", "dir", "lockfiles", "probes", "runner", "runtime_digest", "platform", "env_digest",
)
ENTRY_KINDS: tuple[str, ...] = ("dir", "file", "symlink", "special")
_PROTECTED_TOP = frozenset({".git", ".factonio"})
# Linux's MAXSYMLINKS: a chain needing more expansions is a loop (ELOOP).
MAX_SYMLINK_HOPS = 40


@dataclass(frozen=True)
class Plan:
    """One cacheable tree: setup step ``step`` (run in ``cwd``) fills ``dir`` (``cwd``-relative; ``rel`` is the
    checkout-relative spelling), keyed by its ``cwd``-relative ``lockfiles`` and ``probes`` output."""

    step: int
    cwd: str
    dir: str
    rel: str
    lockfiles: tuple[str, ...]
    probes: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Bypass:
    """Nothing is cached in this setup run, for the fixed `REASONS` code ``reason``."""

    reason: str


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value: Any) -> str:
    """SHA-256 hex of the canonical JSON of ``value``."""
    return hashlib.sha256(_canonical(value).encode("ascii")).hexdigest()


def prunes(rel: str, regenerable_dirs: Collection[str]) -> bool:
    """Whether the checkout-relative directory ``rel`` lies in a ``regenerable_dirs`` entry: a single-segment entry
    at any depth, a nested one anchored at the root (`schema.pruned_path_filter` of ``rel + "/"``)."""
    segments = rel.split("/")
    return any(("/" in d and (rel + "/").startswith(d + "/")) or ("/" not in d and d in segments)
               for d in regenerable_dirs)


def _matching_steps(installer: Sequence[str], steps: Sequence[Mapping[str, Any]]) -> list[int]:
    width = len(installer)
    return [i for i, step in enumerate(steps) if list(step["argv"][:width]) == list(installer)]


def dirs_overlap(a: str, b: str) -> bool:
    """Whether relative directory ``a`` equals ``b`` or one lies inside the other."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def tree_rel(cwd: str, tree_dir: str) -> str:
    """The checkout-relative spelling of ``tree_dir`` below a step's ``cwd``."""
    return tree_dir if cwd == "." else f"{cwd}/{tree_dir}"


def unpruned_trees(manifest_dep_cache: Optional[Mapping[str, Any]], steps: Sequence[Mapping[str, Any]],
                   regenerable_dirs: Collection[str]) -> list[str]:
    """The checkout-relative dirs of declared ``trees`` (below each step their installer matches, else as is)
    that ``regenerable_dirs`` does not prune: such a tree would show up as drift, so validation refuses it."""
    out: list[str] = []
    for tree in (manifest_dep_cache or {}).get("trees") or []:
        cwds = [steps[i]["cwd"] for i in _matching_steps(tree["installer"], steps)] or ["."]
        out += [rel for rel in (tree_rel(c, tree["dir"]) for c in cwds) if not prunes(rel, regenerable_dirs)]
    return out


def effective_trees(manifest_dep_cache: Optional[Mapping[str, Any]], pack_trees: Sequence[Mapping[str, Any]],
                    steps: Sequence[Mapping[str, Any]], regenerable_dirs: Collection[str]) -> Union[list[Plan], Bypass]:
    """The `Plan` of every cacheable tree, in step order: the validated manifest ``dep_cache`` trees, else (``trees``
    omitted) the matched Stack Packs' ``pack_trees`` whose installer some step starts with; ``[]`` when disabled.
    A declared tree must match exactly one step and a default tree at most one, no two trees may share a step or
    overlap, else `Bypass` ``ambiguous_step``. A tree ``regenerable_dirs`` does not prune is never cached."""
    if manifest_dep_cache is None:
        return []
    declared = "trees" in manifest_dep_cache
    plans: list[Plan] = []
    for tree in manifest_dep_cache["trees"] if declared else pack_trees:
        matches = _matching_steps(tree["installer"], steps)
        if len(matches) > 1 or (declared and not matches):
            return Bypass("ambiguous_step")
        if not matches:
            continue
        cwd = steps[matches[0]]["cwd"]
        rel = tree_rel(cwd, tree["dir"])
        if prunes(rel, regenerable_dirs):
            plans.append(Plan(matches[0], cwd, tree["dir"], rel, tuple(tree["lockfiles"]),
                              tuple(tuple(p) for p in tree.get("probes") or ())))
    shared = len({p.step for p in plans}) != len(plans)
    if shared or any(dirs_overlap(a.rel, b.rel) for i, a in enumerate(plans) for b in plans[i + 1:]):
        return Bypass("ambiguous_step")
    return sorted(plans, key=lambda p: p.step)


def snapshot_key(inputs: Mapping[str, Any]) -> str:
    """The snapshot key: SHA-256 over the canonical JSON of `SCHEMA_TAG` and every `KEY_FIELDS` input (approval key,
    the matched and every earlier step ``{cwd, argv}``, the tree ``dir``, sorted ``[lockfile, sha256]`` pairs,
    ``[probe argv, first stdout line]`` pairs, runner id, runtime digest, ``[sys.platform, machine, libc]`` and the
    step environment digest). ``KeyError`` when one is missing."""
    return digest({"schema": SCHEMA_TAG, **{key: inputs[key] for key in KEY_FIELDS}})


def env_digest(env: Mapping[str, str], cache_env: Mapping[str, Optional[str]]) -> str:
    """Digest of a step environment: every value, except that each ``cache_env`` name counts by its approved
    ``{cache_dir}`` template instead of its resolved path, so a different ``slot-<n>`` or throwaway cache path never
    changes the key while an edited template (``{cache_dir}/a`` -> ``{cache_dir}/b``) does."""
    return digest({"env": {k: v for k, v in env.items() if k not in cache_env}, "cache": dict(cache_env)})


def _leading_parent_refs_only(target: str) -> bool:
    """``..`` appears only as a leading run (``../../x``), so lexical and physical resolution agree on it."""
    parts = [p for p in target.split("/") if p not in ("", ".")]
    seen_name = False
    for part in parts:
        if part == "..":
            if seen_name:
                return False
        else:
            seen_name = True
    return True


def _clean_rel(rel: Any) -> bool:
    return isinstance(rel, str) and bool(rel) and "\x00" not in rel and posixpath.normpath(rel) == rel \
        and not rel.startswith(("/", "../")) and rel not in (".", "..")


def entry_verdict(kind: str, rel: str, link_target: Optional[str], checkout_rel_root: str) -> Optional[str]:
    """Why the snapshot entry ``rel`` (relative to the tree, whose checkout-relative path is ``checkout_rel_root``)
    is unsafe, else ``None``: a special file (``special_file``), or a symlink whose target is empty, absolute,
    carries NUL, uses ``..`` after a name, or resolves lexically (`posixpath.normpath` from the link's parent)
    outside the checkout or into ``.git`` / ``.factonio`` (``unsafe_symlink``)."""
    if kind not in ENTRY_KINDS or kind == "special" or not _clean_rel(rel) or not _clean_rel(checkout_rel_root):
        return "special_file"
    if kind != "symlink":
        return None
    target = link_target
    if not isinstance(target, str) or not target or "\x00" in target or target.startswith("/") \
            or not _leading_parent_refs_only(target):
        return "unsafe_symlink"
    parent = posixpath.dirname(f"{checkout_rel_root}/{rel}")
    resolved = posixpath.normpath(posixpath.join(parent, target))
    # case-folded: on a case-insensitive volume (APFS) `.GIT` is `.git`
    if resolved == ".." or resolved.startswith("../") or resolved.split("/")[0].lower() in _PROTECTED_TOP:
        return "unsafe_symlink"
    return None


def _segments(path: str) -> list[str]:
    return [p for p in path.split("/") if p not in ("", ".")]


def _link_index(links: Mapping[str, str], checkout_rel_root: str, fold: bool) -> Optional[dict[str, list[str]]]:
    """Each link's target segments keyed by its checkout-relative path (case-folded when ``fold``); ``None`` when two
    links fold to the same path (a case-insensitive volume would hold only one of them)."""
    index: dict[str, list[str]] = {}
    for rel, target in links.items():
        key = f"{checkout_rel_root}/{rel}"
        key = key.lower() if fold else key
        if key in index:
            return None
        index[key] = _segments(target)
    return index


def _chain_unsafe(stack: list[str], queue: deque[str], index: Mapping[str, list[str]], fold: bool) -> bool:
    """Resolve ``queue`` (a starting link's already expanded target, its first hop) component by component from the
    checkout-relative directory ``stack``, expanding every prefix that names a link in ``index`` (looked up
    case-folded when ``fold``): whether it climbs above the checkout, enters ``.git`` / ``.factonio`` or needs more
    than `MAX_SYMLINK_HOPS` links in all (a loop; Linux ``ELOOP``)."""
    hops = 1
    while queue:
        part = queue.popleft()
        if part == "..":
            if not stack:
                return True
            stack.pop()
            continue
        stack.append(part)
        if stack[0].lower() in _PROTECTED_TOP:
            return True
        key = "/".join(stack)
        expansion = index.get(key.lower() if fold else key)
        if expansion is not None:
            hops += 1
            if hops > MAX_SYMLINK_HOPS:
                return True
            stack.pop()
            queue.extendleft(reversed(expansion))
    return False


def symlink_chain_verdict(links: Mapping[str, str], checkout_rel_root: str) -> Optional[str]:
    """Why the snapshot symlinks ``links`` (tree-relative path -> target, the tree at ``checkout_rel_root``) are
    unsafe together, else ``None``: the first `entry_verdict` of any one link, else ``unsafe_symlink`` when two links
    collide case-insensitively or any link's chain through the others escapes the checkout, reaches ``.git`` /
    ``.factonio`` or loops, resolved both exact-case (Linux) and case-folded (APFS). Links outside the tree are not
    known here, so not followed.
    """
    if not _clean_rel(checkout_rel_root):
        return "special_file"
    for rel, target in links.items():
        reason = entry_verdict("symlink", rel, target, checkout_rel_root)
        if reason is not None:
            return reason
    for fold in (False, True):
        index = _link_index(links, checkout_rel_root, fold)
        if index is None:
            return "unsafe_symlink"
        for rel, target in links.items():
            start = _segments(posixpath.dirname(f"{checkout_rel_root}/{rel}"))
            if _chain_unsafe(start, deque(_segments(target)), index, fold):
                return "unsafe_symlink"
    return None


def eviction_plan(entries: Sequence[Mapping[str, Any]], busy: Collection[str], max_entries: int, max_bytes: int,
                  now: float) -> list[str]:
    """The keys to evict, least recently used first (``last_used`` after ``now`` counts as ``now``, ties by key),
    until at most ``max_entries`` entries of at most ``max_bytes`` logical bytes remain; never a ``busy`` key (the
    entry just sealed and every entry in use), so the caps may stay exceeded when only busy entries are left."""
    count = len(entries)
    total = sum(int(e["bytes"]) for e in entries)
    candidates = sorted((e for e in entries if e["key"] not in busy),
                        key=lambda e: (min(float(e["last_used"]), now), str(e["key"])))
    out: list[str] = []
    for entry in candidates:
        if count <= max_entries and total <= max_bytes:
            break
        out.append(str(entry["key"]))
        count -= 1
        total -= int(entry["bytes"])
    return out


def _count(value: Any, cap: int) -> int:
    return value if type(value) is int and 0 <= value <= cap else 0


DISABLED_RECEIPT: dict[str, Any] = {"status": "disabled", "reason": None, "trees": 0, "hydrated": 0, "sealed": 0}


def normalize_dep_cache_receipt(raw: Any) -> dict[str, Any]:
    """The fixed-key ``dep_cache`` setup receipt field (no paths, names or free text): ``status`` (an unknown or
    absent one reads as ``disabled``, so older receipts still validate), a `REASONS` ``reason`` only on a
    reason-carrying status (else ``null``), and ``trees`` / ``hydrated`` / ``sealed`` counts bounded by
    `MAX_DEP_TREES` (``hydrated + sealed <= trees``). Idempotent."""
    if not isinstance(raw, Mapping) or raw.get("status") not in DEP_CACHE_STATUSES:
        return dict(DISABLED_RECEIPT)
    status = str(raw["status"])
    reason = raw.get("reason")
    trees = _count(raw.get("trees"), MAX_DEP_TREES)
    hydrated = min(_count(raw.get("hydrated"), MAX_DEP_TREES), trees)
    return {"status": status, "reason": reason if status in _REASONED and reason in REASONS else None,
            "trees": trees, "hydrated": hydrated, "sealed": min(_count(raw.get("sealed"), MAX_DEP_TREES),
                                                                trees - hydrated)}


def summarize_outcomes(outcomes: Sequence[tuple[str, Optional[str]]], trees: int) -> dict[str, Any]:
    """The receipt of per-tree ``(status, reason)`` outcomes: the most severe status (`_SEVERITY`) with its first
    reason, ``hydrated`` hits and ``sealed`` snapshots; ``disabled`` without trees, ``bypassed`` (no reason) when
    trees were planned but setup stopped before any was reached."""
    if not outcomes:
        return normalize_dep_cache_receipt({"status": "bypassed" if trees else "disabled", "trees": trees})
    status = next(s for s in _SEVERITY if any(o[0] == s for o in outcomes))
    reason = next((r for s, r in outcomes if s == status and r is not None), None)
    return normalize_dep_cache_receipt({
        "status": status, "reason": reason, "trees": trees,
        "hydrated": sum(1 for s, _ in outcomes if s == "hit"),
        "sealed": sum(1 for s, _ in outcomes if s == "miss_sealed"),
    })


def bypass_receipt(reason: str, trees: int) -> dict[str, Any]:
    return normalize_dep_cache_receipt({"status": "bypassed", "reason": reason, "trees": trees})
