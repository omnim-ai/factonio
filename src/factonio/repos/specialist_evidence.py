"""The Git reads behind a specialist reviewer's evidence command (`tools/specialist_evidence.py`); `evidence_scope` decides.

Everything comes from commits already in the registered checkout's object store, read without its configuration,
attributes, replaced objects, hooks or working tree (`git_ops.run_git_isolated`). Nothing is fetched. A step that fails
refuses the whole answer: no partial or unfiltered one is ever returned.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import NamedTuple, Optional

from ..foundation.git_cli import clean_git_env, run_git_ro
from .evidence_scope import (
    GITLINK, SYMLINK, Change, Comparison, EvidenceUnavailable, Pins, comparison, diff_header, is_protected,
    parse_changes, parse_tree, shown_path, withheld_note, withheld_paths,
)
from .git_ops import run_git_isolated

SIDES = ("head", "base", "diff-base")
_TIMEOUT_S = 120
_RAW = ("diff-tree", "-r", "--raw", "-z", "--no-abbrev")
# One changed file at a time, by its literal path. Git quotes control characters in names, so none can pose as a line.
_PATCH = ("--literal-pathspecs", "-c", "core.quotePath=false", "diff-tree", "-r", "-p", "--no-renames", "--no-ext-diff",
          "--no-textconv", "--no-color")


class Evidence(NamedTuple):
    """The answer, and a note for stderr about what it leaves out."""

    out: bytes
    note: str = ""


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

    def link_targets(self, oids: set[str]) -> dict[str, bytes]:
        """The content of each symbolic link, read in one `cat-file --batch`."""
        targets, rest = {}, self.git("cat-file", "--batch", stdin="".join(f"{o}\n" for o in sorted(oids)).encode())
        for oid in sorted(oids):
            header, _, rest = rest.partition(b"\n")
            size = header.removeprefix(f"{oid} blob ".encode())
            if size == header or not size.isdigit():
                raise EvidenceUnavailable("a committed symbolic link cannot be read")
            targets[oid], rest = rest[:int(size)], rest[int(size) + 1:]
        return targets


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
        links = {e.oid for tree in self.trees.values() for e in tree.values() if e.mode == SYMLINK}
        self.withheld = withheld_paths(self.trees.values(), self.objects.link_targets(links), self._moves())

    def _moves(self) -> list[Change]:
        """The renames and copies between every two sides, looked for only when a side holds something to protect. The
        limit is raised because above it Git skips the search without failing."""
        if not any(is_protected(path) for tree in self.trees.values() for path in tree):
            return []
        pairs = dict.fromkeys(((self.left, self.right), (self.left, self.base), (self.base, self.right)))
        return [move for old, new in pairs if old != new for move in parse_changes(
            self.objects.git(*_RAW, "-M", "-C", "--find-copies-harder", "-l32767", old, new))]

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
        if is_protected(path) or path in self.withheld:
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
