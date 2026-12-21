"""Controlled clean replay of a Change's own commits for a rebase-only update (`repos.rebase_only`).

Every step runs in a throwaway, config-less ``GIT_DIR`` with its own object directory and the registered checkout's
objects as a read-only alternate: no hook, merge driver, rerere, filter, attribute or worktree can add content, and
nothing is written into the checkout. Each original commit is merged onto its replayed parent with
``git merge-tree --merge-base=<original parent>`` (the built-in three-way merge); the first conflict stops the replay
(no resolution is ever applied). The commit objects keep the original author, committer and message, so the same
replay always yields the same head; preview and send share this one path. What may be replayed is decided by
`verification.rebase_only`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

from ..foundation.git_cli import run_git
from ..foundation.validators import is_full_sha
from ..verification import rebase_only as core
from .git_ops import isolated_attr_env, stable_patch_id

Runner = Callable[..., subprocess.CompletedProcess]
_facade = sys.modules[__package__]  # seam: ``factonio.repos.tempfile`` resolves at call time


class ReplayError(RuntimeError):
    """A replay step that cannot be proven: nothing may be sent."""


def _checkout_objects(cwd: Path) -> tuple[str, str]:
    objs = run_git(["--no-optional-locks", "rev-parse", "--path-format=absolute", "--git-path", "objects"], cwd=cwd,
                   capture_errors=True)
    fmt = run_git(["--no-optional-locks", "rev-parse", "--show-object-format"], cwd=cwd, capture_errors=True)
    objects_dir, object_format = str(objs.stdout).rstrip("\n"), str(fmt.stdout).strip()
    if objs.returncode != 0 or fmt.returncode != 0 or not os.path.isdir(objects_dir) or object_format not in (
            "sha1", "sha256"):
        raise ReplayError("cannot locate the registered checkout's object store")
    return objects_dir, object_format


def _write_git_dir(git_dir: str, object_format: str) -> None:
    os.makedirs(os.path.join(git_dir, "refs"))
    os.makedirs(os.path.join(git_dir, "objects", "info"))
    with open(os.path.join(git_dir, "HEAD"), "w", encoding="ascii") as fh:
        fh.write("ref: refs/heads/main\n")  # unborn: a bare repository reads no attributes from its HEAD tree
    sha256 = object_format == "sha256"
    with open(os.path.join(git_dir, "config"), "w", encoding="ascii") as fh:
        fh.write(f"[core]\n\trepositoryformatversion = {1 if sha256 else 0}\n\tbare = true\n")
        if sha256:
            fh.write("[extensions]\n\tobjectformat = sha256\n")


@contextmanager
def isolated_replay(cwd: Path) -> Iterator[tuple[Runner, str]]:
    """``(run, objects dir)``: ``run(args, input=None)`` runs ``git`` in the throwaway repository (bytes out); its
    new objects land only in ``objects dir`` (removed on exit), the checkout's objects are read as an alternate."""
    checkout_objects, object_format = _checkout_objects(cwd)
    with _facade.tempfile.TemporaryDirectory(prefix="factonio-rebase-") as tmp:
        git_dir = os.path.join(tmp, "git")
        _write_git_dir(git_dir, object_format)
        objects = os.path.join(git_dir, "objects")
        with open(os.path.join(objects, "info", "alternates"), "w", encoding="utf-8") as fh:
            fh.write(checkout_objects + "\n")  # so the replay repository can also send what it read from the checkout
        env = {**isolated_attr_env(tmp, objects), "GIT_ALTERNATE_OBJECT_DIRECTORIES": checkout_objects,
               "GIT_INDEX_FILE": os.path.join(tmp, "index")}

        def run(args: list[str], input: Optional[bytes] = None, timeout: int = 120) -> subprocess.CompletedProcess:
            return run_git([f"--git-dir={git_dir}", "--no-optional-locks", *args], cwd=tmp, input_text=input,
                           timeout=timeout, text=False, capture_errors=True, env=env)

        yield run, objects


def _out(proc: subprocess.CompletedProcess, what: str) -> str:
    if proc.returncode != 0:
        raise ReplayError(f"git {what} failed (exit {proc.returncode})")
    return bytes(proc.stdout or b"").decode("utf-8", "strict").strip()


def change_commits(run: Runner, base_sha: str, head_sha: str) -> tuple[str, list[tuple[str, tuple[str, ...]]]]:
    """``(unique merge base, [(commit, parents)] oldest first)`` of the Change on ``base_sha``."""
    bases = _out(run(["merge-base", "--all", base_sha, head_sha]), "merge-base").split()
    if len(bases) != 1:
        raise ReplayError(f"the Change and its base have {len(bases)} merge bases; only a unique one can be replayed")
    listed = _out(run(["rev-list", "--reverse", "--topo-order", "--parents", f"{bases[0]}..{head_sha}"]), "rev-list")
    rows = [line.split() for line in listed.splitlines() if line.strip()]
    return bases[0], [(row[0], tuple(row[1:])) for row in rows]


def _merge(run: Runner, merge_base: str, ours: str, theirs: str) -> tuple[str, Optional[list[str]]]:
    """``(tree, conflicted paths)`` of Git's built-in three-way merge; paths are ``None`` for a clean merge."""
    proc = run(["merge-tree", "--write-tree", "-z", "--name-only", f"--merge-base={merge_base}", ours, theirs])
    if proc.returncode not in (0, 1):
        _out(proc, "merge-tree")
    fields = bytes(proc.stdout or b"").split(b"\0")
    tree = fields[0].decode("ascii", "replace").strip()
    if not is_full_sha(tree):
        raise ReplayError("git merge-tree reported an unreadable result")
    if proc.returncode == 0:
        return tree, None
    paths: list[str] = []
    for raw in fields[1:]:
        if not raw:
            break
        paths.append(raw.decode("utf-8", "replace"))
    return tree, paths


def _tree(run: Runner, commit: str) -> str:
    return _out(run(["rev-parse", "--verify", f"{commit}^{{tree}}"]), "rev-parse")


def _commit(run: Runner, original: str, tree: str, parent: str) -> str:
    raw = run(["cat-file", "commit", original])
    obj = core.commit_object(bytes(raw.stdout or b""), tree, parent) if raw.returncode == 0 else None
    if obj is None:
        raise ReplayError(f"commit {original} cannot be replayed (unreadable or unsupported commit object)")
    return _out(run(["hash-object", "-t", "commit", "-w", "--stdin"], input=obj), "hash-object")


def replay(run: Runner, base_sha: str, commits: Sequence[tuple[str, tuple[str, ...]]]) -> dict[str, Any]:
    """Replay ``commits`` (linear, oldest first) onto ``base_sha`` by clean three-way merges only. Stops at the first
    commit that conflicts: ``{stopped, conflicts}`` (``commit_sha``, ``path``); else ``{planned, tip}``.
    ``ReplayError`` for anything unprovable (a commit that became empty, a failed step)."""
    parent, parent_tree = base_sha, _tree(run, base_sha)
    planned: list[tuple[str, str, str]] = []
    for commit, parents in commits:
        tree, conflicts = _merge(run, parents[0], parent, commit)
        if conflicts is not None:
            return {"stopped": commit, "conflicts": [{"commit_sha": commit, "path": p} for p in conflicts]}
        if tree == parent_tree and _tree(run, commit) != _tree(run, parents[0]):
            raise ReplayError(f"commit {commit} became empty on the new base (trunk already holds it)")
        new = _commit(run, commit, tree, parent)
        planned.append((new, parent, tree))
        parent, parent_tree = new, tree
    return {"planned": planned, "tip": parent}


def outgoing(run: Runner, base_sha: str, tip: str) -> list[tuple[str, tuple[str, ...], str]]:
    """The history Git would send, read back: ``(commit, parents, tree)`` of ``<base_sha>..<tip>``, oldest first."""
    listed = _out(run(["log", "--reverse", "--no-show-signature", "--format=%H %T %P", f"{base_sha}..{tip}"]), "log")
    rows = [line.split() for line in listed.splitlines() if line.strip()]
    return [(row[0], tuple(row[2:]), row[1]) for row in rows]


def patch_id(run: Runner, base: str, tip: str) -> Optional[str]:
    """The stable patch-id of ``<base>...<tip>`` (`git_ops.stable_patch_id` in the isolated repository), ``None``
    when empty."""
    try:
        return stable_patch_id(lambda args, data: run(args, input=data),
                               ["diff", "--no-ext-diff", "--no-textconv", f"{base}...{tip}", "--"])
    except RuntimeError:
        raise ReplayError("git patch-id failed") from None


def same_tree(run: Runner, a: str, b: str) -> bool:
    return _tree(run, a) == _tree(run, b)
