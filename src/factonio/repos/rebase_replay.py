"""Git shell of the base-only Change update: replay a Change's commits onto a pinned base from immutable objects only.

Each step merges three committed trees path by path (`rebase_core.plan_step`) and writes the result through a private
index, so no checkout, hook, merge driver, rerere record or generator can contribute a byte. Git's own merge of the same
commits then only vetoes: a conflict it reports and the plan does not know refuses. New objects stay unreferenced in the
registered clone unless the caller pushes them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Iterable, Mapping, Optional, Sequence

from ..foundation.git_cli import INERT_GIT_CONFIG, run_git
from .generated import classify_generated_in_any
from .git_ops import run_git_isolated
from .rebase_core import (
    COUNTED_PATH, ContentMerge, Entry, RebaseRefused, conflict_of, only_parent, plan_step, replayed_commit,
    require_all_used, require_choices, require_git_agrees, show,
)

MAX_COMMITS = 200
_RENAME_LIMIT = 100_000  # Git's default silently stops looking for edited renames in a large merge
_FAVOR = {"base": "--ours", "change": "--theirs", "both": "--union"}
_INERT = [arg for key, value in INERT_GIT_CONFIG for arg in ("-c", f"{key}={value}")]


@dataclass
class Replay:
    """A finished replay: ``steps`` pair each original commit with its replayed commit and tree, oldest first."""

    new_head_sha: str
    steps: list[dict[str, str]] = field(default_factory=list)
    resolved: list[dict[str, str]] = field(default_factory=list)
    chosen_paths: set[bytes] = field(default_factory=set)


@dataclass(frozen=True)
class Replayer:
    cwd: Path
    scratch: Path
    target_sha: str
    scope: Sequence[str]
    choices: Mapping[str, str]

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return {**env, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_INDEX_FILE": str(self.scratch / "index")}

    def git(self, *args: str, stdin: Optional[bytes] = None) -> bytes:
        proc = run_git([*_INERT, *args], cwd=self.cwd, input_text=stdin, timeout=120, text=False, capture_errors=True,
                       env=self._env())
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()[:200]
            raise RebaseRefused(f"git {args[0]} failed while replaying the Change: {detail}")
        return bytes(proc.stdout)

    def commits(self, head: str) -> tuple[str, list[tuple[str, bytes]]]:
        """``(merge base, [(commit, raw object), ...])`` of the Change, oldest first."""
        bases = self.git("merge-base", "--all", self.target_sha, head).decode("ascii").split()
        if len(bases) != 1:
            raise RebaseRefused(f"the Change and its base have no single merge base; {COUNTED_PATH}")
        found: list[tuple[str, bytes]] = []
        while head != bases[0]:
            if len(found) == MAX_COMMITS:
                raise RebaseRefused(f"the Change has more than {MAX_COMMITS} commits; {COUNTED_PATH}")
            found.append((head, self.git("cat-file", "commit", head)))
            head = only_parent(found[-1][1])
        return bases[0], found[::-1]

    def tree(self, commit: str) -> dict[bytes, Entry]:
        out: dict[bytes, Entry] = {}
        for record in self.git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")[:-1]:
            meta, _, path = record.partition(b"\t")
            mode, _, oid = meta.split(b" ")
            out[path] = (mode, oid)
        return out

    def _require_text_rule(self, onto: str, commit: str, merges: Sequence[ContentMerge]) -> None:
        """Refuse a path whose Git attributes ask for anything but the built-in text merge, also where only the replayed
        commit ``onto`` combines them."""
        stdin = b"".join(m.path + b"\0" for m in merges)
        for source in dict.fromkeys((self.target_sha, onto, commit)) if merges else ():
            fields = self.git("check-attr", f"--source={source}", "--stdin", "-z", "merge", stdin=stdin).split(b"\0")
            custom = [p for p, v in zip(fields[:-1:3], fields[2::3], strict=True) if v not in (b"unspecified", b"set", b"text")]
            if custom:
                raise RebaseRefused(f"{show(custom[0])}: both sides changed a file with its own merge rule; {COUNTED_PATH}")

    def _merge_file(self, merge: ContentMerge, favor: Optional[str] = None) -> tuple[bytes, bool]:
        """``(merged bytes, conflicted)`` of the three blobs; ``favor`` decides the conflicting hunks only."""
        blobs = [self.git("cat-file", "blob", oid.decode("ascii")) for oid in (merge.ours, merge.base, merge.theirs)]
        if any(b"\0" in blob for blob in blobs):
            raise RebaseRefused(f"{show(merge.path)}: both sides changed a binary file; {COUNTED_PATH}")
        for name, blob in zip(("ours", "base", "theirs"), blobs, strict=True):
            (self.scratch / name).write_bytes(blob)
        # Run outside the Repository: `merge-file` otherwise follows its `merge.conflictStyle`, which moves hunks.
        env = {**self._env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CEILING_DIRECTORIES": str(self.scratch.parent)}
        proc = run_git(["merge-file", "-p", "-q", *([favor] if favor else []), "ours", "base", "theirs"],
                       cwd=self.scratch, timeout=60, text=False, capture_errors=True, env=env)
        if not 0 <= proc.returncode < 128 or (favor and proc.returncode):
            raise RebaseRefused(f"{show(merge.path)}: the two edits cannot be merged as text; {COUNTED_PATH}")
        return bytes(proc.stdout), proc.returncode != 0

    def _require_git_agrees(self, base: str, ours: str, theirs: str, text_conflicts: Optional[AbstractSet[bytes]]) -> None:
        """Refuse when Git's own merge of the three commits finds a conflict other than ``text_conflicts``."""
        objects = os.fsdecode(self.git("rev-parse", "--path-format=absolute", "--git-path", "objects")).rstrip("\n")
        proc = run_git_isolated(objects, [
            "-c", f"merge.renameLimit={_RENAME_LIMIT}", "merge-tree", "--write-tree", "-z", "--name-only",
            f"--merge-base={base}", ours, theirs], timeout=120, sha256=len(ours) == 64)
        if proc.returncode not in (0, 1):
            raise RebaseRefused(f"Git could not check the replay for conflicts; {COUNTED_PATH}")
        if proc.returncode:
            require_git_agrees(proc.stdout, text_conflicts)

    def _require_authored(self, paths: Iterable[bytes], sources: Iterable[str]) -> None:
        """Refuse a conflict in a file that any of the commits ``sources`` marks as generated."""
        generated, checked = classify_generated_in_any(self.cwd, sources, paths)
        if generated or not checked:
            raise RebaseRefused("a generated file conflicts (or could not be classified) and its rebuild cannot be proven; "
                                f"{COUNTED_PATH}")

    def _merged_entries(self, commit: str, merges: Sequence[ContentMerge], replay: Replay, *, parent: str,
                        change: Sequence[str]) -> dict[bytes, Entry]:
        """The merged files of ``commit`` (whose parent is ``parent``) in the Change ``change`` (its base, then its commits)."""
        self._require_text_rule(replay.new_head_sha, commit, merges)
        merged = {m.path: self._merge_file(m) for m in merges}
        conflicts = {m.path: conflict_of(self.scope, commit, m) for m in merges if merged[m.path][1]}
        self._require_authored(conflicts, (self.target_sha, *change[1:], *(s["replayed_sha"] for s in replay.steps)))
        self._require_git_agrees(parent, replay.new_head_sha, commit, conflicts.keys())
        if not replay.steps:
            # The whole Change at once shows a rename split over several commits. Its text conflicts are each step's to judge.
            self._require_git_agrees(change[0], self.target_sha, change[-1], None)
        require_choices(list(conflicts.values()), self.choices, [r["id"] for r in replay.resolved])
        entries: dict[bytes, Entry] = {}
        for m in merges:
            content = merged[m.path][0]
            if m.path in conflicts:
                conflict = conflicts[m.path]
                choice = self.choices[conflict.id]
                content = self._merge_file(m, _FAVOR[choice])[0]
                replay.resolved.append({**conflict.public(), "choice": choice})
                replay.chosen_paths.add(m.path)
            entries[m.path] = (m.mode, self.git("hash-object", "-w", "-t", "blob", "--stdin", stdin=content).strip())
        return entries

    def _write_tree(self, entries: Mapping[bytes, Entry]) -> str:
        (self.scratch / "index").unlink(missing_ok=True)
        records = b"".join(mode + b" " + oid + b"\t" + path + b"\0" for path, (mode, oid) in sorted(entries.items()))
        self.git("update-index", "-z", "--index-info", stdin=records)
        return self.git("write-tree").decode("ascii").strip()

    def replay(self, base: str, commits: Sequence[tuple[str, bytes]]) -> Replay:
        """Replay ``commits`` (oldest first, the first on ``base``) onto the target; every step's tree is read back
        and must be exactly the planned one, and a step that changes nothing refuses."""
        out, before, ours = Replay(self.target_sha), self.tree(base), self.tree(self.target_sha)
        parent, change = base, (base, *(sha for sha, _ in commits))
        for sha, raw in commits:
            after = self.tree(sha)
            plan = plan_step(before, ours, after)
            entries = {**plan.entries, **self._merged_entries(sha, plan.merges, out, parent=parent, change=change)}
            if entries == ours:
                raise RebaseRefused(f"commit {sha} changes nothing on the current base (empty or already there); "
                                    f"{COUNTED_PATH}")
            tree = self._write_tree(entries)
            if self.tree(tree) != entries:
                raise RebaseRefused(f"the replayed tree of commit {sha} is not the proven one; nothing was published")
            commit = replayed_commit(raw, tree, out.new_head_sha)
            out.new_head_sha = self.git("hash-object", "-w", "-t", "commit", "--stdin", stdin=commit).decode("ascii").strip()
            out.steps.append({"commit_sha": sha, "replayed_sha": out.new_head_sha, "tree_sha": tree})
            # Both sides' attributes together can mark a file that neither marks alone, and a later commit can unmark it.
            self._require_authored(out.chosen_paths, (out.new_head_sha,))
            parent, before, ours = sha, after, entries
        require_all_used(self.choices, [r["id"] for r in out.resolved])
        return out
