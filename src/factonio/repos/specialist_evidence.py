"""The Git reads behind a specialist reviewer's evidence command (`tools/specialist_evidence.py`); `evidence_scope` decides.

Everything comes from commits already in the registered checkout's object store, read without its configuration,
attributes, replaced objects, hooks or working tree (`git_ops.run_git_isolated`). Nothing is fetched. A step that fails
refuses the whole answer: no partial or unfiltered one is ever returned.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Iterator, Sequence
from typing import NamedTuple, Optional

from ..foundation.git_cli import clean_git_env, run_git_ro
from .evidence_scope import (
    GITLINK, SYMLINK, Change, Comparison, EvidenceUnavailable, Fields, Pins, compared_blobs, comparison, definition_fields,
    diff_header, is_protected, parse_changes, parse_tree, protected_roots, repeats_definition, shown_path, withheld_note,
    withheld_paths,
)
from .git_ops import run_git_isolated

SIDES = ("head", "base", "diff-base")
_TIMEOUT_S = 120
# Files above this size are not searched for a definition's fields; at most `_BATCH` files are held in memory at once.
_MAX_FIELDS_BYTES, _BATCH = 1_048_576, 64
_RAW = ("diff-tree", "-r", "--raw", "-z", "--no-abbrev")
# One changed file at a time, by its literal path. Git quotes control characters in names, so none can pose as a line.
_PATCH = ("--literal-pathspecs", "-c", "core.quotePath=false", "diff-tree", "-r", "-p", "--no-renames", "--no-ext-diff",
          "--no-textconv", "--no-color")


class Evidence(NamedTuple):
    """The answer, and a note for stderr about what it leaves out."""

    out: bytes
    note: str = ""


def _blob_size(oid: str, header: bytes) -> int:
    size = header.removeprefix(f"{oid} blob ".encode())
    if size == header or not size.isdigit():
        raise EvidenceUnavailable("a committed file or link cannot be read")
    return int(size)


class _Objects:
    """The object store of one checkout."""

    def __init__(self, checkout: str, sha256: bool) -> None:
        found = run_git_ro(["rev-parse", "--path-format=absolute", "--git-path", "objects"], cwd=checkout,
                           capture_errors=True, env=clean_git_env())
        self.path, self.sha256 = str(found.stdout).rstrip("\n"), sha256
        if found.returncode != 0 or not os.path.isabs(self.path):
            raise EvidenceUnavailable("the registered checkout cannot be read")

    def git(self, *args: str, stdin: Optional[bytes] = None,
            refusal: str = "Git could not read the pinned commits from the registered checkout") -> bytes:
        done = run_git_isolated(self.path, list(args), stdin=stdin, timeout=_TIMEOUT_S, sha256=self.sha256)
        if done.returncode != 0:
            raise EvidenceUnavailable(refusal)
        return bytes(done.stdout)

    def require_commit(self, sha: str) -> None:
        missing = "a pinned commit is not in the registered checkout, and nothing is downloaded for it"
        if self.git("cat-file", "-t", sha, refusal=missing) != b"commit\n":
            raise EvidenceUnavailable(missing)

    def merge_base(self, base: str, head: str) -> str:
        found = self.git("merge-base", "--all", base, head, refusal="the pinned commits share no readable history").split()
        if len(found) != 1:
            raise EvidenceUnavailable("the pinned commits have several merge bases, so their comparison is ambiguous")
        return found[0].decode("ascii")

    def blobs(self, oids: Collection[str]) -> dict[str, bytes]:
        """The content of each blob, read in one `cat-file --batch`."""
        found, raw, at = {}, self.git("cat-file", "--batch", stdin="".join(f"{o}\n" for o in oids).encode()), 0
        for oid in oids:
            start = raw.find(b"\n", at) + 1
            size = _blob_size(oid, raw[at:start - 1])
            found[oid], at = raw[start:start + size], start + size + 1
        return found

    def fields(self, oids: Collection[str]) -> Iterator[tuple[str, Fields]]:
        """The definition fields of each blob of at most `_MAX_FIELDS_BYTES`."""
        ids = sorted(oids)
        sizes = self.git("cat-file", "--batch-check", stdin="".join(f"{o}\n" for o in ids).encode()).splitlines()
        small = [oid for oid, line in zip(ids, sizes, strict=True) if _blob_size(oid, line) <= _MAX_FIELDS_BYTES]
        for first in range(0, len(small), _BATCH):
            for oid, content in self.blobs(small[first:first + _BATCH]).items():
                yield oid, definition_fields(content)


class _Scope:
    """The pinned commits with their files, and the paths withheld from every answer."""

    def __init__(self, target: Comparison) -> None:
        self.objects = _Objects(target.checkout, len(target.head) == 64)
        for sha in filter(None, (target.base, target.head, target.diff_base)):
            self.objects.require_commit(sha)
        self.left, self.right = target.diff_base or self.objects.merge_base(target.base, target.head), target.head
        self.base = target.base
        self.trees = {side: parse_tree(self.objects.git("ls-tree", "-r", "-z", "--full-tree", commit))
                      for side, commit in zip(SIDES, (self.right, target.base, self.left), strict=True)}
        trees = self.trees.values()
        links = self.objects.blobs({e.oid for tree in trees for e in tree.values() if e.mode == SYMLINK})
        self.roots = frozenset().union(*(protected_roots(tree, links) for tree in trees))
        self.withheld = withheld_paths(trees, links, self.roots, self._moves(), self._repeated())

    def _repeated(self) -> set[str]:
        """The changed files that still hold a protected definition, which Git misses when little else is alike."""
        protected, others = compared_blobs(self.trees.values(), self.roots)
        definitions = [fields for _, fields in self.objects.fields(protected) if fields.briefs]
        return {oid for oid, fields in self.objects.fields(others) if repeats_definition(fields, definitions)} \
            if definitions else set()

    def _moves(self) -> list[Change]:
        """The renames and copies between every two sides, looked for only when a side holds something to protect. ``-B``
        also finds a move over an existing file. The limit is raised because above it Git skips the search without failing."""
        if not any(is_protected(path, self.roots) for tree in self.trees.values() for path in tree):
            return []
        pairs = dict.fromkeys(((self.left, self.right), (self.left, self.base), (self.base, self.right)))
        return [move for old, new in pairs if old != new for move in parse_changes(
            self.objects.git(*_RAW, "-B", "-M", "-C", "--find-copies-harder", "-l32767", old, new))]

    def diff(self) -> Evidence:
        changes = parse_changes(self.objects.git(*_RAW, "--no-renames", self.left, self.right))
        held = {c.path for c in changes if c.path in self.withheld}
        # A path alone also matches everything below a directory of that name on the other side, which may be withheld.
        # Those files have the opposite status, so the filter leaves exactly this one.
        patches = [self.objects.git(*_PATCH, f"--diff-filter={c.status}", self.left, self.right, "--", os.fsdecode(c.path))
                   for c in changes if c.path not in held]
        return Evidence(os.fsencode(diff_header(len(changes), held)) + b"".join(patches))

    def files(self, side: str) -> Evidence:
        tree = self.trees[side]
        names = "".join(f"{shown_path(p)}\n" for p in sorted(tree) if p not in self.withheld)
        return Evidence(names.encode(), withheld_note(self.withheld & tree.keys()))

    def file(self, side: str, path: bytes) -> Evidence:
        if is_protected(path, self.roots) or path in self.withheld:
            raise EvidenceUnavailable("that path is withheld: it is reserved for reviewer definitions, or copies one")
        entry = self.trees[side].get(path)
        if entry is None:
            raise EvidenceUnavailable("that side has no file at exactly this path (links are never followed)")
        if entry.mode == GITLINK:
            return Evidence(f"submodule at commit {entry.oid}\n".encode(), "a submodule, which is not opened\n")
        note = "a symbolic link: this is its target text, which is not followed\n" if entry.mode == SYMLINK else ""
        return Evidence(self.objects.git("cat-file", "blob", entry.oid), note)


def read_evidence(request: Sequence[str], selector: Sequence[str], pins: Pins) -> Evidence:
    """The answer to ``diff``, ``list SIDE`` or ``show SIDE PATH`` about the target command ``selector``."""
    if request[0] != "diff" and request[1] not in SIDES:
        raise EvidenceUnavailable("the side must be head, base or diff-base")
    scope = _Scope(comparison(selector, pins))
    if request[0] == "diff":
        return scope.diff()
    return scope.files(request[1]) if request[0] == "list" else scope.file(request[1], os.fsencode(request[2]))
