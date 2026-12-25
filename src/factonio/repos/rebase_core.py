"""Pure Core of the base-only Change update (``rebase_only``, zero I/O): the closed request, which recorded head a Change
may move from, the three-way tree plan of each replayed commit, conflict identity and the Verify disposition.

The shells (`rebase_provenance`, `rebase_replay`, `rebase_only`) gather facts, run Git and render; every refusal is a
`RebaseRefused` raised before anything is published.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import AbstractSet, Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..foundation.validators import validate_full_sha, validate_workstream_slug
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES

CHOICES = ("base", "change", "both")
COUNTED_PATH = "route any actual repair through a normal Build Retry"
_REQUEST_KEYS = frozenset({"repo", "change_id", "workstream", "card_id", "rebase_only"})
_CONFLICT_ID_RE = re.compile(r"[0-9a-f]{64}")
_FILE_MODES = frozenset({b"100644", b"100755"})
_SIGNATURE_HEADERS = (b"gpgsig", b"gpgsig-sha256")
_TEXT_CONFLICT = b"CONFLICT (contents)"

Entry = tuple[bytes, bytes]  # (mode, object id)
Tree = Mapping[bytes, Entry]


class RebaseRefused(ValueError):
    """The update cannot be proven or is not allowed; ``fields`` join the refused result."""

    def __init__(self, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.fields = fields


class RebaseUnreadable(RebaseRefused):
    """The live Change or its remote could not be read, so nothing is known about it."""


# --- request -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RebaseRequest:
    repo: str
    change_id: int
    workstream: str
    card_id: str
    expected_head_sha: str
    choices: Mapping[str, str] = field(default_factory=dict)


def _identifier(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value or value != value.strip() or "\x00" in value:
        raise ValueError(f"rebase_only needs {name} as a non-blank string without surrounding whitespace")
    return value


def _closed(value: Any, required: frozenset[str], optional: frozenset[str], what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{what} must be an object")
    if not required <= set(value) or not set(value) <= required | optional:
        raise ValueError(f"{what} takes exactly {', '.join(sorted(required))}"
                         + (f" and optionally {', '.join(sorted(optional))}" if optional else ""))
    return value


def _choices(value: Any) -> dict[str, str]:
    if not isinstance(value, list):
        raise ValueError("rebase_only.resolutions must be a list of {id, choice} objects")
    out: dict[str, str] = {}
    for item in value:
        pair = _closed(item, frozenset({"id", "choice"}), frozenset(), "each rebase_only.resolutions item")
        cid, choice = pair["id"], pair["choice"]
        if not isinstance(cid, str) or not _CONFLICT_ID_RE.fullmatch(cid):
            raise ValueError("a resolution id must be a conflict id this tool reported")
        if not isinstance(choice, str) or choice not in CHOICES:
            raise ValueError(f"a resolution choice must be one of {', '.join(CHOICES)}")
        if cid in out:
            raise ValueError("rebase_only.resolutions names a conflict id more than once")
        out[cid] = choice
    return out


def parse_request(args: Mapping[str, Any]) -> RebaseRequest:
    """The tool call as a `RebaseRequest`; ``ValueError`` for any other shape. Nothing is coerced and stack, push,
    retarget or dry-run options cannot be combined with it."""
    extra = sorted(str(k) for k in set(args) - _REQUEST_KEYS)
    if extra:
        raise ValueError(f"rebase_only cannot be combined with other options ({len(extra)} given): pass only repo, "
                         "change_id, workstream, card_id and rebase_only")
    change_id = args.get("change_id")
    if type(change_id) is not int or change_id < 1:
        raise ValueError("rebase_only needs change_id as a positive integer")
    body = _closed(args.get("rebase_only"), frozenset({"expected_head_sha"}), frozenset({"resolutions"}), "rebase_only")
    try:
        head = validate_full_sha(body["expected_head_sha"], "expected_head_sha")
    except ValueError:
        raise ValueError("rebase_only.expected_head_sha must be a full commit SHA") from None
    return RebaseRequest(
        repo=_identifier(args, "repo"), change_id=change_id, workstream=validate_workstream_slug(args.get("workstream")),
        card_id=_identifier(args, "card_id"), expected_head_sha=head, choices=_choices(body.get("resolutions", [])))


# --- identity ----------------------------------------------------------------------------------------------------


def newest_completed_build(builds: Sequence[Mapping[str, Any]], card_id: str) -> Mapping[str, Any]:
    """``card_id``'s Build when it is the Unit's newest completed one (``builds`` oldest first) and none is active."""
    active = [str(b["id"]) for b in builds if b.get("status") not in INACTIVE_CARD_STATUSES]
    if active:
        raise RebaseRefused(f"Build {', '.join(active)} of this Unit is unfinished; wait for it, then use its Change head")
    done = [b for b in builds if b.get("status") == "done" or (b.get("status") == "archived" and b.get("completed_at"))]
    if not done or str(done[-1]["id"]) != card_id:
        newest = str(done[-1]["id"]) if done else "none"
        raise RebaseRefused(f"card_id is not the Unit's newest completed Build (newest: {newest})")
    return done[-1]


class HeadUpdate(NamedTuple):
    """One recorded, sent update of a Change (oldest first when listed)."""

    old_head_sha: Optional[str]
    new_head_sha: Optional[str]
    continuous: bool


def follow_updates(build_head: str, updates: Iterable[HeadUpdate]) -> tuple[str, tuple[str, ...]]:
    """``(tip, equivalent heads)`` after the unbroken chain of ``updates`` from the head the Build recorded: an update
    from any other head is ignored, and the equivalent heads are the tip and those before it that only identical
    mechanical patches separate from it."""
    tip = build_head
    same: tuple[str, ...] = (build_head,)
    for update in updates:
        if update.old_head_sha == tip and update.new_head_sha:
            tip = update.new_head_sha
            same = (tip, *same) if update.continuous else (tip,)
    return tip, same


def require_target(gate: Mapping[str, Any], *, full_repo: str, default_branch: str, expected_head: str,
                   recorded_branch: Optional[str]) -> str:
    """The live Change's head branch when it is open, unstacked, in ``full_repo`` and at ``expected_head``."""
    branch = gate.get("head_branch")
    checks = (
        (gate.get("ok") is True, str(gate.get("error") or "the Change could not be read")),
        (str(gate.get("state") or "").upper() == "OPEN", "the Change is not open"),
        (gate.get("is_cross_repository") is False
         and str(gate.get("head_repository") or "").lower() == full_repo.lower(),
         "the forge does not attest that the Change's branch is in this Repository"),
        (gate.get("base_branch") == default_branch and gate.get("is_stacked") is False,
         "the Change does not target the Repository's default branch; use the stacked restack options"),
        (isinstance(branch, str) and bool(branch) and branch != default_branch, "the Change has no branch of its own"),
        (recorded_branch in (None, branch), "the Change's branch is not the one its Build recorded"),
        (str(gate.get("head_sha") or "").lower() == expected_head,
         "expected_head_sha is not the Change's live head; re-read it with factonio_change_gate"),
    )
    problem = next((why for ok, why in checks if not ok), None)
    if problem is not None:
        raise (RebaseRefused if gate.get("ok") is True else RebaseUnreadable)(problem)
    return str(branch)


# --- replay ------------------------------------------------------------------------------------------------------


class ContentMerge(NamedTuple):
    path: bytes
    mode: bytes
    base: bytes
    ours: bytes
    theirs: bytes


class StepPlan(NamedTuple):
    """The replayed tree of one commit: ``entries`` settled by a single side, ``merges`` that need file content."""

    entries: dict[bytes, Entry]
    merges: list[ContentMerge]


def _pick(base: Any, ours: Any, theirs: Any) -> Any:
    """The three-way result when at most one side changed (or both alike); ``NotImplemented`` when they differ."""
    if theirs in (base, ours):
        return ours
    return theirs if ours == base else NotImplemented


def _content_merge(path: bytes, base: Optional[Entry], ours: Optional[Entry], theirs: Optional[Entry]) -> ContentMerge:
    if base is None or ours is None or theirs is None or {base[0], ours[0], theirs[0]} - _FILE_MODES:
        raise RebaseRefused(f"{show(path)}: both sides added, deleted, renamed or changed the type of this path; "
                            f"{COUNTED_PATH}")
    mode = _pick(base[0], ours[0], theirs[0])
    return ContentMerge(path, mode, base[1], ours[1], theirs[1])


def _parents(path: bytes) -> list[bytes]:
    parts = path.split(b"/")
    return [b"/".join(parts[:n]) for n in range(1, len(parts))]


def _require_placeable(paths: Iterable[bytes], base: Tree, ours: Tree, theirs: Tree) -> None:
    """Refuse a file standing where another path needs a directory, and a file the Change adds to a directory the base
    removed or renamed (a rename-aware merge would place it elsewhere)."""
    final = set(paths)
    clash = next((p for p in final if any(d in final for d in _parents(p))), None)
    if clash is not None:
        raise RebaseRefused(f"{show(clash)}: a file and a directory collide; {COUNTED_PATH}")
    base_dirs, our_dirs = ({d for p in tree for d in _parents(p)} for tree in (base, ours))
    moved = next((p for p in theirs if p not in base and p not in ours
                  and any(d in base_dirs and d not in our_dirs for d in _parents(p))), None)
    if moved is not None:
        raise RebaseRefused(f"{show(moved)}: the base removed or renamed this file's directory; {COUNTED_PATH}")


def plan_step(base: Tree, ours: Tree, theirs: Tree) -> StepPlan:
    """Three-way merge by path: ``base`` the original parent's tree, ``theirs`` the original commit's and ``ours`` the
    replay so far. Renames are never guessed: one that meets an edit on the other side refuses here, one that meets a
    rename or delete in `require_git_agrees`."""
    entries: dict[bytes, Entry] = {}
    merges: list[ContentMerge] = []
    for path in sorted({*base, *ours, *theirs}):
        sides = base.get(path), ours.get(path), theirs.get(path)
        picked = _pick(*sides)
        if picked is NotImplemented:
            merges.append(_content_merge(path, *sides))
        elif picked is not None:
            entries[path] = picked
    _require_placeable([*entries, *(m.path for m in merges)], base, ours, theirs)
    return StepPlan(entries, merges)


def require_git_agrees(output: bytes, text_conflicts: Optional[AbstractSet[bytes]]) -> None:
    """Refuse every conflict in ``git merge-tree --write-tree -z --name-only`` output that is not an ordinary text
    conflict at one of ``text_conflicts`` (``None``: at any path). `plan_step` merges path by path, so only Git's rename
    detection sees a rename that meets another rename or a delete. Output that cannot be read refuses too."""
    head, _, messages = output.partition(b"\0\0")
    paths, fields = head.split(b"\0")[1:], iter(messages.split(b"\0")[:-1])
    kinds: dict[bytes, list[bytes]] = {}
    try:
        for count in fields:
            named = [next(fields) for _ in range(int(count))]
            kinds.setdefault(next(fields), named)
            next(fields)  # the sentence for people
    except (StopIteration, ValueError):
        kinds = {}
    unsupported = next((k for k in kinds if k not in (_TEXT_CONFLICT, b"Auto-merging")), None)
    if unsupported is not None:
        raise RebaseRefused(f"{', '.join(map(show, kinds[unsupported]))}: Git reports {show(unsupported)}, which a choice "
                            f"cannot resolve; {COUNTED_PATH}")
    if not paths or _TEXT_CONFLICT not in kinds:
        raise RebaseRefused(f"Git reported a conflict that could not be read; {COUNTED_PATH}")
    unknown = sorted(set(paths) - text_conflicts) if text_conflicts is not None else []
    if unknown:
        raise RebaseRefused(f"{show(unknown[0])}: Git reports a conflict this replay did not find; {COUNTED_PATH}")


@dataclass(frozen=True)
class Conflict:
    id: str
    commit_sha: str
    path: bytes

    def public(self) -> dict[str, str]:
        return {"id": self.id, "commit_sha": self.commit_sha, "path": show(self.path)}


def show(path: bytes) -> str:
    return path.decode("utf-8", "replace")


def conflict_of(scope: Sequence[str], commit_sha: str, merge: ContentMerge) -> Conflict:
    """The conflict of ``merge`` at ``commit_sha``. Its id binds ``scope`` (repository, Change, branch, old head and
    target commit), the original commit, the path bytes and the three input blobs, so any moved input changes it."""
    digest = hashlib.sha256()
    for part in (*(s.encode("utf-8") for s in scope), commit_sha.encode("ascii"), merge.path, merge.base, merge.ours,
                 merge.theirs):
        digest.update(len(part).to_bytes(8, "big") + part)
    return Conflict(digest.hexdigest(), commit_sha, merge.path)


def require_choices(conflicts: Sequence[Conflict], choices: Mapping[str, str], used: Iterable[str]) -> None:
    """Refuse while a conflict of this step has no choice, naming any supplied choice no step so far needed."""
    open_ = [c for c in conflicts if c.id not in choices]
    if not open_:
        return
    stale = set(choices) - set(used) - {c.id for c in conflicts}
    note = f"; {len(stale)} supplied choice(s) match no current conflict and were not applied" if stale else ""
    raise RebaseRefused(f"{len(open_)} file(s) conflict with the base{note}: resubmit with a choice of "
                        f"{', '.join(CHOICES)} for each listed id, or {COUNTED_PATH}",
                        conflict=True, conflicts=[c.public() for c in open_])


def require_all_used(choices: Mapping[str, str], used: Iterable[str]) -> None:
    unused = set(choices) - set(used)
    if unused:
        raise RebaseRefused(f"{len(unused)} supplied choice(s) match no conflict of this head on the current base (stale or "
                            "extraneous); nothing was applied: request again without them")


def commit_headers(raw: bytes) -> tuple[list[bytes], bytes]:
    """A raw commit object as its header fields (continuation lines kept) and its ``\\n``-led message."""
    head, sep, message = raw.partition(b"\n\n")
    fields: list[bytes] = []
    for line in head.split(b"\n"):
        if line.startswith(b" ") and fields:
            fields[-1] += b"\n" + line
        else:
            fields.append(line)
    if not sep or not fields[0].startswith(b"tree "):
        raise RebaseRefused(f"the Change holds a commit that cannot be replayed; {COUNTED_PATH}")
    return fields, message


def only_parent(raw: bytes) -> str:
    """The one parent of a raw commit; a root or merge commit is not replayed."""
    parents = [f[len(b"parent "):].decode("ascii") for f in commit_headers(raw)[0] if f.startswith(b"parent ")]
    if len(parents) != 1:
        raise RebaseRefused(f"the Change's history is not a line of single-parent commits from its base; {COUNTED_PATH}")
    return parents[0]


def replayed_commit(raw: bytes, tree: str, parent: str) -> bytes:
    """``raw`` on ``parent`` with ``tree``: author, committer, encoding and message stay byte for byte (so the same
    replay always yields the same commit); a signature no longer applies and is dropped."""
    fields, message = commit_headers(raw)
    kept = [f for f in fields if f.split(b" ", 1)[0] not in (b"tree", b"parent", *_SIGNATURE_HEADERS)]
    return b"\n".join([b"tree " + tree.encode("ascii"), b"parent " + parent.encode("ascii"), *kept]) + b"\n\n" + message


# --- Verify disposition ------------------------------------------------------------------------------------------


def carries_verdicts(*, forge: str, clean: bool, same_patch: bool, verified: bool, open_repairs: Sequence[str]) -> bool:
    """Whether the update leaves existing Verdicts eligible to be carried (landing still needs its own opt-in): only an
    identical patch replayed without a choice, on a forge that allows carrying, over a passing Verify, no repair owed."""
    return forge == "github" and clean and same_patch and verified and not open_repairs
