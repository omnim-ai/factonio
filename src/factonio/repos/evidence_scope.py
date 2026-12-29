"""What a specialist reviewer's evidence command may show (pure; `specialist_evidence` runs Git for it).

A Change can carry proposed reviewer definitions under `PROTECTED`. A specialist who reads them no longer judges
independently, so these rules pin one comparison from the Card's command and name every path to withhold: the subtree
itself on both sides, exact copies of its files, links into it, and the other end of a move. Whether a definition is
valid never matters. Paths are raw Git bytes, compared literally.
"""

from __future__ import annotations

import posixpath
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import NamedTuple, Optional

from ..foundation.validators import is_full_sha

PROTECTED = b".factonio/reviewers"
SYMLINK, GITLINK = "120000", "160000"
# Every empty file has this content (SHA-1 and SHA-256 repositories), so sharing it shows no copy.
_EMPTY_BLOBS = frozenset({"e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
                          "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"})


class EvidenceUnavailable(ValueError):
    """Safe evidence cannot be established. The message is a fixed sentence: never a path, content or Git's own text."""


class Pins(NamedTuple):
    """What the Card records of a numbered Change; ``target`` is ``<repository>#<number>``."""

    target: Optional[str] = None
    checkout: Optional[str] = None
    base: Optional[str] = None
    head: Optional[str] = None
    diff_base: Optional[str] = None


class Comparison(NamedTuple):
    """One pinned comparison. ``diff_base`` is its left commit, ``None`` for the merge base of ``base`` and ``head``."""

    checkout: str
    base: str
    head: str
    diff_base: Optional[str]


class Entry(NamedTuple):
    mode: str
    oid: str


class Change(NamedTuple):
    status: str
    path: bytes
    source: Optional[bytes] = None  # of a rename or copy


Tree = Mapping[bytes, Entry]


def _forge_target(selector: Sequence[str]) -> Optional[tuple[str, str]]:
    """``(forge, <repository>#<number>)`` of a forge's own diff command (`ForgeAdapter.card_snippets`), else ``None``."""
    if len(selector) != 7 or selector[3] != "diff" or selector[5] != "--repo":
        return None
    env, tool, noun, _, number, _, repo = selector
    if (tool, noun) == ("gh", "pr") and env.startswith("GH_HOST="):
        return "github", f"{repo.removeprefix(env.removeprefix('GH_HOST=') + '/')}#{number}"
    if (tool, noun) == ("glab", "mr") and env.startswith("GITLAB_HOST="):
        return "gitlab", f"{repo}#{number}"
    return None


def _local_comparison(selector: Sequence[str], pins: Pins) -> Optional[Comparison]:
    if len(selector) != 5 or (*selector[:2], selector[3]) != ("git", "-C", "diff") or pins != Pins():
        return None
    base, _, head = selector[4].partition("...")
    if not (is_full_sha(base) and is_full_sha(head)):
        return None
    return Comparison(selector[2], base, head, None)


def comparison(selector: Sequence[str], pins: Pins) -> Comparison:
    """The comparison the target command ``selector`` names: a local target's own two commits, or a Change's recorded
    ``pins``, compared as its forge does (GitHub from the merge base, GitLab from its stored diff base)."""
    local = _local_comparison(selector, pins)
    if local is not None:
        return local
    named = _forge_target(selector)
    if named is None or pins.target is not None and named[1] != pins.target:
        raise EvidenceUnavailable("the target after `--` is not the one this Card was issued for")
    if not (pins.target and pins.checkout and is_full_sha(pins.base) and is_full_sha(pins.head)):
        raise EvidenceUnavailable("this review round recorded no pinned base and head commit")
    if is_full_sha(pins.diff_base) != (named[0] == "gitlab"):
        raise EvidenceUnavailable("this review round recorded no usable diff base for its forge")
    return Comparison(pins.checkout, str(pins.base), str(pins.head), pins.diff_base)


def _records(raw: bytes) -> list[bytes]:
    *records, end = raw.split(b"\0")
    if end:
        raise EvidenceUnavailable("Git's file list is incomplete")
    return records


def parse_tree(listing: bytes) -> dict[bytes, Entry]:
    """``git ls-tree -r -z`` output."""
    tree: dict[bytes, Entry] = {}
    for record in _records(listing):
        meta, tab, path = record.partition(b"\t")
        fields = meta.decode("ascii", "replace").split(" ")
        if not tab or not path or len(fields) != 3 or path in tree:
            raise EvidenceUnavailable("Git listed the committed files in an unknown form")
        tree[path] = Entry(fields[0], fields[2])
    return tree


def parse_changes(raw: bytes) -> list[Change]:
    """``git diff-tree -r --raw -z`` output, with or without rename and copy detection."""
    fields, changes = iter(_records(raw)), []
    for meta in fields:
        status = meta.decode("ascii", "replace").split(" ")[-1][:1]
        first = next(fields, b"")
        source, path = (first, next(fields, b"")) if status in ("R", "C") else (None, first)
        if not meta.startswith(b":") or status not in ("A", "D", "M", "T", "R", "C") or not path:
            raise EvidenceUnavailable("Git listed the changed files in an unknown form")
        changes.append(Change(status, path, source))
    return changes


def is_protected(path: bytes) -> bool:
    return path == PROTECTED or path.startswith(PROTECTED + b"/")


def _links_inside(path: bytes, target: bytes) -> bool:
    """Whether a link at ``path`` names the protected subtree, read as text only (an absolute one by its components)."""
    named = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    return is_protected(named) or target.startswith(b"/") and b"/" + PROTECTED + b"/" in named + b"/"


def withheld_paths(trees: Collection[Tree], links: Mapping[str, bytes], moves: Iterable[Change]) -> frozenset[bytes]:
    """Every path to withhold on all sides. ``links``: the target of each symbolic link in ``trees`` by object id.
    ``moves``: the changes between the sides with renames and copies detected."""
    files = [(path, entry) for tree in trees for path, entry in tree.items()]
    copies = {entry.oid for path, entry in files if is_protected(path) and entry.mode != GITLINK} - _EMPTY_BLOBS
    found = {path for path, entry in files if is_protected(path) or entry.oid in copies
             or entry.mode == SYMLINK and _links_inside(path, links[entry.oid])}
    for move in moves:
        if move.source is not None and (is_protected(move.source) or is_protected(move.path)):
            found |= {move.source, move.path}
    return frozenset(found)


def shown_path(path: bytes) -> str:
    """``path`` on one line: as it is when printable, else quoted with octal escapes, as Git does."""
    text = path.decode("utf-8", "surrogateescape")
    if text.isprintable() and not text.startswith('"'):
        return text
    return '"' + "".join(chr(b) if 32 <= b < 127 and b not in b'"\\' else f"\\{b:03o}" for b in path) + '"'


def withheld_note(paths: Iterable[bytes]) -> str:
    """What was withheld, naming only paths outside the subtree (``""`` for nothing)."""
    held = set(paths)
    outside = sorted(p for p in held if not is_protected(p))
    inside = len(held) - len(outside)
    note = f"withheld: {inside} file(s) under {PROTECTED.decode()} (reviewer definitions)\n" if inside else ""
    return note + "".join(f"withheld: {shown_path(p)} (a copy, link or moved version of one)\n" for p in outside)


def diff_header(changed: int, held: Collection[bytes]) -> str:
    """The first lines of a comparison: how much it shows, so that withheld material never reads as no change."""
    if not changed:
        return "The compared commits hold the same files: nothing changed.\n"
    only = " Nothing else changed; this is not an empty Change." if changed == len(held) else ""
    return f"{changed} changed file(s): {changed - len(held)} shown, {len(held)} withheld.{only}\n{withheld_note(held)}\n"
