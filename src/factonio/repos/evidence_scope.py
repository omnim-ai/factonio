"""What a specialist reviewer's evidence command may show (pure; `specialist_evidence` runs Git for it).

A Change can carry proposed reviewer definitions under `PROTECTED`. A specialist who reads them no longer judges
independently, so these rules pin one comparison from the Card's command and name every path to withhold: the subtree
itself on both sides, whatever its own links lead to, exact copies of its files, files with a reviewer record that keeps a
definition's brief, the other ends of their moves, and links into any of it. Whether a definition is valid never matters.
Paths are raw Git bytes, compared literally.
"""

from __future__ import annotations

import json
import posixpath
import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from functools import lru_cache
from typing import Any, NamedTuple, Optional

from ..foundation.validators import is_full_sha

PROTECTED = b".factonio/reviewers"
SYMLINK, GITLINK = "120000", "160000"
# Every empty file has this content (SHA-1 and SHA-256 repositories), so sharing it shows no copy.
_EMPTY_BLOBS = frozenset({"e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
                          "473a0f4c3be8a93681a267e3b1e9a7dcda1185436fe141f7749120a303721813"})
_MAX_LINKS = 40  # followed for one path, as Linux does
_STRING = r'"(?:[^"\\]|\\.)*"'
# In text that is not valid JSON: a brace, or a member with a string (which the end of the file may cut) or a string list.
_PART = re.compile(rf'[{{}}]|("(?:[^"\\]|\\.){{0,64}}")\s*:\s*({_STRING}|\[(?:[\s,]|{_STRING})*\]|"(?:[^"\\]|\\.)*\\?\Z)',
                   re.DOTALL)
# The key of every brief, each letter as it is or escaped. A file without it holds no reviewer record.
_BRIEF_KEY = re.compile(b'"' + b"".join(rb"(?:%c|\\u%04x)" % (c, c) for c in b"brief") + rb'"\s*:')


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


class Record(NamedTuple):
    """The reviewer id and brief of one JSON object, with single spaces (several only when the object repeats the key)."""

    ids: frozenset[str]
    briefs: frozenset[str]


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
    if not (is_full_sha(pins.diff_base) if named[0] == "gitlab" else pins.diff_base is None):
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
    """``git diff-tree -r --raw -z`` output, with or without rename, copy and rewrite detection (``R099``, ``M100``)."""
    fields, changes = iter(_records(raw)), []
    for meta in fields:
        status = meta.decode("ascii", "replace").split(" ")[-1][:1]
        first = next(fields, b"")
        source, path = (first, next(fields, b"")) if status in ("R", "C") else (None, first)
        if not meta.startswith(b":") or status not in ("A", "D", "M", "T", "R", "C") or not path:
            raise EvidenceUnavailable("Git listed the changed files in an unknown form")
        changes.append(Change(status, path, source))
    return changes


def is_protected(path: bytes, roots: Collection[bytes] = frozenset({PROTECTED})) -> bool:
    """Whether ``path`` is one of ``roots`` or below one."""
    return path in roots or any(path[:end] in roots for end, byte in enumerate(path) if byte == ord("/"))


def _followed(path: bytes, links: Mapping[bytes, bytes]) -> Optional[bytes]:
    """Where ``path`` leads through ``links`` (target text by path), by text alone; the file need not exist. ``None`` when
    that is outside the repository, its root, or never settles."""
    done: list[bytes] = []
    todo, followed = path.split(b"/")[::-1], 0
    while todo:
        part = todo.pop()
        if part == b"..":
            if not done:
                return None
            done.pop()
        elif part not in (b"", b"."):
            target = links.get(b"/".join([*done, part]))
            if target is None:
                done.append(part)
                continue
            followed += 1
            if target.startswith(b"/") or followed > _MAX_LINKS:
                return None
            todo += target.split(b"/")[::-1]
    return b"/".join(done) or None


def _link_texts(tree: Tree, links: Mapping[str, bytes]) -> dict[bytes, bytes]:
    return {path: links[entry.oid] for path, entry in tree.items() if entry.mode == SYMLINK}


def protected_roots(tree: Tree, links: Mapping[str, bytes]) -> frozenset[bytes]:
    """`PROTECTED` and every path that holds its definitions on this side because it, a directory above it or anything
    below it is a link. ``links``: the target of each symbolic link by object id."""
    texts = _link_texts(tree, links)
    roots, found, waiting = {PROTECTED}, [PROTECTED], list(texts)
    while found:
        for path in found:
            end = _followed(path, texts)
            if end is None:
                raise EvidenceUnavailable("a link in place of the reviewer definitions has no certain target in the repository")
            roots.add(end)
        found = [path for path in waiting if is_protected(path, roots)]
        waiting = [path for path in waiting if not is_protected(path, roots)]
    return frozenset(roots)


def _is_alias(path: bytes, texts: Mapping[bytes, bytes], roots: Collection[bytes]) -> bool:
    """Whether the link at ``path`` names protected material, read as text only (an absolute one by its components)."""
    named = posixpath.normpath(posixpath.join(posixpath.dirname(path), texts[path]))
    if named.startswith(b"/"):
        return any(b"/" + root + b"/" in named + b"/" for root in roots)
    return is_protected(named, roots) or is_protected(_followed(path, texts) or b"", roots)


def compared_blobs(trees: Collection[Tree], roots: Collection[bytes]) -> tuple[set[str], set[str]]:
    """The object ids of the protected files of all sides, and of all their other files."""
    files = {(path, entry.oid) for tree in trees for path, entry in tree.items() if entry.mode not in (SYMLINK, GITLINK)}
    protected = {oid for path, oid in files if is_protected(path, roots)}
    return protected, {oid for _, oid in files} - protected


def may_hold_records(content: bytes) -> bool:
    return _BRIEF_KEY.search(content) is not None


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [text for item in value for text in _texts(item)] if isinstance(value, (list, tuple)) else []


def _record(members: Iterable[tuple[str, Any]]) -> Record:
    found: dict[str, set[str]] = {"id": set(), "brief": set()}
    for key, value in members:
        if key in found:
            found[key].add(" ".join(" ".join(_texts(value)).split()))
    return Record(frozenset(found["id"] - {""}), frozenset(found["brief"] - {""}))


def _unquoted(quoted: str) -> str:
    try:
        return str(json.loads(quoted, strict=False))
    except ValueError:
        return quoted.strip('"')


def _loose_objects(text: str) -> list[list[tuple[str, Any]]]:
    """The members of each object in text that is not valid JSON, as far as its braces tell the objects apart."""
    objects: list[list[tuple[str, Any]]] = [[]]
    enclosing = [objects[0]]
    for part in _PART.finditer(text):
        key, value = part.groups()
        if key is not None:
            strings = re.findall(_STRING, value, re.DOTALL) if value.startswith("[") else [value]
            enclosing[-1].append((_unquoted(key), [_unquoted(quoted) for quoted in strings]))
            continue
        if part[0] == "}":
            enclosing.pop()
        if part[0] == "{" or not enclosing:
            objects.append([])
            enclosing.append(objects[-1])
    return objects


def definition_records(content: bytes) -> frozenset[Record]:
    """Every object with a ``brief`` in ``content``, wherever it stands and even when the file is not valid JSON."""
    text = content.decode("utf-8", "replace")
    objects: list[list[tuple[str, Any]]] = []

    def keep(members: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
        objects.append(members)
        return members

    try:
        json.loads(text, strict=False, object_pairs_hook=keep)
        records = [_record(members) for members in objects]
    except (ValueError, RecursionError):
        records = [_record(members) for members in _loose_objects(text)]
    return frozenset(record for record in records if record.briefs)


@lru_cache(maxsize=256)  # one definition is compared with many records
def _words(text: str, gap: str) -> tuple[str, ...]:
    return tuple(re.sub(r"[^\w\s]|_", gap, unicodedata.normalize("NFKC", text).casefold()).split())


def _keeps_words(text: str, brief: str) -> bool:
    """Whether every word of ``brief`` stands in ``text`` in the same order, whatever the letter case, the punctuation (it
    may join or part words) and the words between them."""
    for gap in (" ", ""):
        words, rest = _words(brief, gap), iter(_words(text, gap))
        if words and all(word in rest for word in words):
            return True
    return False


def _keeps_brief(record: Record, known: Record) -> bool:
    """The one rule for a structured copy: an intact brief under any id, or all its words in order unless the ids differ."""
    same_id = not record.ids or not known.ids or bool(record.ids & known.ids)
    return any(f" {brief} " in f" {text} " or brief.replace(" ", "") == text.replace(" ", "")
               or same_id and _keeps_words(text, brief) for brief in known.briefs for text in record.briefs)


def repeats_definition(file: Collection[Record], definitions: Collection[Record]) -> bool:
    """Whether a reviewer record in ``file`` still holds the brief of one of ``definitions``. Records are never combined,
    and prose that quotes a brief outside such a record is not matched."""
    return any(_keeps_brief(record, known) for record in file for known in definitions)


def _with_moves(paths: Iterable[bytes], moves: Iterable[Change]) -> set[bytes]:
    """``paths`` and every path that a chain of ``moves`` connects to one of them, in either direction."""
    ends: dict[bytes, set[bytes]] = {}
    for move in moves:
        if move.source is not None:
            ends.setdefault(move.source, set()).add(move.path)
            ends.setdefault(move.path, set()).add(move.source)
    found = set(paths)
    waiting = list(found)
    while waiting:
        new = ends.pop(waiting.pop(), set()) - found
        found |= new
        waiting += new
    return found


def withheld_paths(trees: Collection[Tree], links: Mapping[str, bytes], roots: Collection[bytes], moves: Iterable[Change],
                   repeated: Collection[str]) -> frozenset[bytes]:
    """Every path to withhold on all sides. ``roots``: the `protected_roots` of all sides. ``moves``: the changes between
    the sides with renames and copies detected. ``repeated``: the object ids of the files that `repeats_definition`."""
    files = [(path, entry) for tree in trees for path, entry in tree.items() if entry.mode != GITLINK]
    held = {(entry.oid, entry.mode == SYMLINK) for path, entry in files if is_protected(path, roots)}
    content = {oid for oid, is_link in held if not is_link} - _EMPTY_BLOBS | set(repeated)
    copies = content | {oid for oid, _ in held} - _EMPTY_BLOBS
    # A link holds no definition, so moves are followed from files with content only.
    found = _with_moves({path for path, entry in files if entry.oid in content and entry.mode != SYMLINK}, moves)
    found |= {path for tree in trees for path in tree if is_protected(path, roots)}
    found |= {path for path, entry in files if entry.oid in copies}
    for texts in (_link_texts(tree, links) for tree in trees):
        found |= {path for path in texts if _is_alias(path, texts, roots)}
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
