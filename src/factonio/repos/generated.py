"""Generated-artifact restack recovery: `linguist-generated` overlap/conflict classification and the guarded,
fail-closed operator rebuild that resolves strictly generated-only rebase conflicts in a throwaway worktree.

Generated-ness is always read from the trusted target base ref (`classify_generated_paths`); the rebuild argv
comes only from the operator's local repo config and runs without a shell.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..foundation.git_cli import minimal_subprocess_env, run_command, run_git
from .git_ops import classify_generated_paths, diff_name_bytes, display_paths

MAX_REBUILD_STEPS = 20
REBUILD_TIMEOUT = 180
_STAGES = (b"0", b"1", b"2", b"3")

IndexEntries = dict[bytes, tuple[bytes, bytes]]


def _stage_records(stdout: Any) -> Optional[list[tuple[bytes, bytes, bytes, bytes]]]:
    """Split `git ls-files --stage -z` into ``(mode, object, stage, path)`` records; ``None`` when malformed."""
    if not isinstance(stdout, bytes):
        return None
    if not stdout:
        return []
    if not stdout.endswith(b"\0"):
        return None
    records: list[tuple[bytes, bytes, bytes, bytes]] = []
    for record in stdout[:-1].split(b"\0"):
        meta, sep, path = record.partition(b"\t")
        fields = meta.split(b" ")
        if not sep or not path or len(fields) != 3 or fields[2] not in _STAGES:
            return None
        records.append((fields[0], fields[1], fields[2], path))
    return records


def parse_ls_files_stage_z(stdout: Any) -> Optional[tuple[IndexEntries, set[bytes]]]:
    """Parse `git ls-files --stage -z` into stage-0 ``{path: (mode, object)}`` and the set of unmerged paths.

    Malformed or non-bytes output returns ``None`` so callers fail closed; empty output is an empty index.
    """
    records = _stage_records(stdout)
    if records is None:
        return None
    stage0 = {path: (mode, obj) for mode, obj, stage, path in records if stage == b"0"}
    return stage0, {path for _, _, stage, path in records if stage != b"0"}


def split_by_ours_stage(stdout: Any, conflicts: set[bytes]) -> Optional[tuple[set[bytes], set[bytes]]]:
    """Partition ``conflicts`` into paths with and without a stage-2 (``ours``) entry in `ls-files --stage -z`.

    A rebase's ``ours`` is the target base, so a path without stage 2 is one the target deleted (e.g. ``DU``).
    Malformed output returns ``None`` so callers fail closed.
    """
    records = _stage_records(stdout)
    if records is None:
        return None
    ours = {path for _, _, stage, path in records if stage == b"2"}
    return conflicts & ours, conflicts - ours


def parse_ls_files_v_z(stdout: Any) -> Optional[dict[bytes, bytes]]:
    """Parse `git ls-files -v -z` into ``{path: tag}`` (``H`` normal, ``h`` assume-unchanged, ``S`` skip-worktree).

    Malformed or non-bytes output returns ``None`` so callers fail closed; empty output is an empty index.
    """
    if not isinstance(stdout, bytes):
        return None
    if not stdout:
        return {}
    if not stdout.endswith(b"\0"):
        return None
    tags: dict[bytes, bytes] = {}
    for record in stdout[:-1].split(b"\0"):
        if len(record) < 3 or record[1:2] != b" " or record[0:1] == b" ":
            return None
        tags[record[2:]] = record[0:1]
    return tags


def index_unchanged_outside(before: IndexEntries, after: IndexEntries, allowed: set[bytes]) -> bool:
    """True when every stage-0 entry outside ``allowed`` is identical (none added, removed or changed)."""
    return {p: e for p, e in before.items() if p not in allowed} == {p: e for p, e in after.items() if p not in allowed}


def index_delta(before: IndexEntries, after: IndexEntries) -> set[bytes]:
    """Paths whose stage-0 entry was added, removed or changed between two index snapshots."""
    return {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}


def flags_changed(before: dict[bytes, bytes], after: dict[bytes, bytes]) -> set[bytes]:
    """Paths that newly carry a non-normal `ls-files -v` tag (e.g. assume-unchanged ``h``, skip-worktree ``S``)."""
    return {p for p, tag in after.items() if tag != b"H" and before.get(p) != tag}


def restack_continuity(
    before_patch_id: Optional[str],
    after_patch_id: Optional[str],
    *,
    generated_rebuilt: bool,
    generated_overlap: bool,
    overlap_checked: bool,
) -> bool:
    """A restacked verdict stays valid only for an unchanged patch-id with no generated overlap or rebuild.

    A rebuild, any overlapping generated file, or an overlap lookup that failed always forces re-verification.
    """
    if generated_rebuilt or generated_overlap or not overlap_checked:
        return False
    return bool(before_patch_id and after_patch_id and before_patch_id == after_patch_id)


@dataclass
class ConflictReport:
    """Conflicts seen across every replayed commit of one restack."""

    conflicts: set[bytes] = field(default_factory=set)
    generated: set[bytes] = field(default_factory=set)
    all_generated: bool = True
    rebuilt: bool = False

    @property
    def generated_only(self) -> bool:
        return bool(self.conflicts) and self.all_generated


def _git_z(wt: Path, *args: str, stdin: Optional[bytes] = None, timeout: int = 120) -> Optional[bytes]:
    proc = run_git(
        ["--literal-pathspecs", *args], cwd=wt, input_text=stdin, timeout=timeout, text=False, capture_errors=True,
    )
    if proc.returncode != 0 or not isinstance(proc.stdout, bytes):
        return None
    return proc.stdout


def _paths_z(wt: Path, *args: str) -> Optional[set[bytes]]:
    out = _git_z(wt, *args)
    return None if out is None else {p for p in out.split(b"\0") if p}


def _nul_list(paths: set[bytes]) -> bytes:
    return b"".join(p + b"\0" for p in sorted(paths))


def unmerged_paths(wt: Path) -> Optional[set[bytes]]:
    return _paths_z(wt, "diff", "--name-only", "--diff-filter=U", "-z")


def _index_entries(wt: Path) -> Optional[tuple[IndexEntries, set[bytes]]]:
    return parse_ls_files_stage_z(_git_z(wt, "ls-files", "--stage", "-z"))


def _decode(raw: Any) -> str:
    return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")


def run_git_lossy(
    wt: Path, args: list[str], *, timeout: int = 300, env: Optional[dict[str, str]] = None
) -> subprocess.CompletedProcess[str]:
    """Run git capturing raw bytes and decode output for display, so non-UTF-8 paths in messages never raise."""
    proc = run_git(args, cwd=wt, timeout=timeout, text=False, capture_errors=True, env=env)
    return subprocess.CompletedProcess(proc.args, proc.returncode, _decode(proc.stdout), _decode(proc.stderr))


def _head(wt: Path) -> Optional[str]:
    proc = run_git(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=wt, capture_errors=True)
    return str(proc.stdout).strip() or None if proc.returncode == 0 else None


def _tail(proc: subprocess.CompletedProcess) -> str:
    text = _decode(proc.stderr) or _decode(proc.stdout)
    return (text.strip().splitlines() or [f"exit {proc.returncode}"])[-1][:300]


@dataclass(frozen=True)
class WorktreeSnapshot:
    """Pre-rebuild state: stage-0 index, ``HEAD``, `ls-files -v` tags and every untracked path (ignored too)."""

    stage0: IndexEntries
    head: str
    tags: dict[bytes, bytes]
    others: set[bytes]


def _visibility_tags(wt: Path) -> Optional[dict[bytes, bytes]]:
    return parse_ls_files_v_z(_git_z(wt, "--no-optional-locks", "ls-files", "-v", "-z"))


def _untracked_including_ignored(wt: Path) -> Optional[set[bytes]]:
    return _paths_z(wt, "--no-optional-locks", "ls-files", "--others", "-z")


def snapshot_worktree(wt: Path) -> Optional[WorktreeSnapshot]:
    """Capture the state the rebuild guard compares against; ``None`` when any git read fails."""
    index, head, tags, others = _index_entries(wt), _head(wt), _visibility_tags(wt), _untracked_including_ignored(wt)
    if index is None or head is None or tags is None or others is None:
        return None
    return WorktreeSnapshot(index[0], head, tags, others)


def _hidden_change_error(
    wt: Path, before: WorktreeSnapshot, recreatable: frozenset[bytes]
) -> tuple[Optional[str], set[bytes]]:
    """Refuse a moved ``HEAD``, new assume-unchanged/skip-worktree flags or any new (even ignored) untracked file.

    Only ``recreatable`` paths (generated conflict paths the target deleted and `git rm` cleared) may reappear
    untracked; they are returned so the caller stages them.
    """
    if _head(wt) != before.head:
        return "rebuild changed HEAD", set()
    tags = _visibility_tags(wt)
    if tags is None:
        return "cannot list index visibility flags after the rebuild", set()
    flagged = flags_changed(before.tags, tags)
    if flagged:
        return f"rebuild set assume-unchanged/skip-worktree flags on: {display_paths(flagged)}", set()
    others = _untracked_including_ignored(wt)
    if others is None:
        return "cannot list untracked files after the rebuild", set()
    new = others - before.others
    if new - recreatable:
        return f"rebuild left untracked files: {display_paths(new - recreatable)}", set()
    return None, new


def _stage_generated_output(
    wt: Path, target_ref: str, before: WorktreeSnapshot, generated: set[bytes], resolve: set[bytes]
) -> tuple[Optional[str], set[bytes]]:
    """Refuse any non-generated index or worktree delta, then stage generated output; ``(error, allowed)``.

    ``generated`` paths are already known to be generated; ``resolve`` (unmerged generated paths) is always staged.
    Paths the rebuild staged itself count as changed too, so self-staging generators are classified, not refused.
    """
    index = _index_entries(wt)
    modified = _paths_z(wt, "diff", "--name-only", "-z")
    if index is None or modified is None:
        return "cannot list files changed by the rebuild", set()
    changed = modified | index_delta(before.stage0, index[0])
    extra = changed - generated
    extra_generated, checked = classify_generated_paths(wt, target_ref, extra)
    if not checked or extra_generated != extra:
        return f"rebuild modified non-generated files: {display_paths(extra - extra_generated)}", set()
    staged = resolve | modified
    if staged and _git_z(wt, "add", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=_nul_list(staged)) is None:
        return "git add of generated files failed", set()
    remaining = unmerged_paths(wt)
    if remaining is None or remaining:
        return f"unmerged paths remain after the rebuild: {display_paths(remaining or set())}", set()
    return None, staged | changed


def run_guarded_rebuild(
    wt: Path, target_ref: str, command: list[str], generated: set[bytes], *, resolve: frozenset[bytes] = frozenset(),
    recreatable: frozenset[bytes] = frozenset(),
) -> tuple[Optional[str], bool]:
    """Run the operator rebuild in ``wt`` and stage only generated output; ``(error, index_changed)``.

    ``generated`` holds paths already classified generated at ``target_ref``; ``resolve`` holds unmerged
    generated paths the rebuild must resolve (they are staged even when the rebuild left them untouched);
    ``recreatable`` holds generated conflict paths already removed with `git rm`, the only paths allowed to
    reappear as new untracked files (they are staged when recreated and stay deleted otherwise).

    Fails closed on a non-zero exit or timeout, a moved ``HEAD``, a new assume-unchanged/skip-worktree flag,
    any new untracked file (ignored ones included), a staged or unstaged non-generated change, or a remaining
    unmerged path. Output is captured as raw bytes and replacement-decoded only for diagnostics.
    """
    before = snapshot_worktree(wt)
    if before is None:
        return "cannot snapshot the index before the rebuild", False
    proc = run_command(list(command), cwd=wt, timeout=REBUILD_TIMEOUT, text=False, capture_errors=True,
                       env=minimal_subprocess_env())
    if proc.returncode != 0:
        return f"generated_rebuild_command exited {proc.returncode}: {_tail(proc)}", False
    error, recreated = _hidden_change_error(wt, before, recreatable)
    if error is not None:
        return error, False
    error, allowed = _stage_generated_output(wt, target_ref, before, generated | resolve, set(resolve) | recreated)
    if error is not None:
        return error, False
    after = _index_entries(wt)
    if _head(wt) != before.head or after is None or after[1] or not index_unchanged_outside(
        before.stage0, after[0], allowed
    ):
        return "rebuild changed HEAD or non-generated index entries", False
    return None, after[0] != before.stage0


def _continue_rebase(wt: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_EDITOR", "GIT_SEQUENCE_EDITOR")}
    return run_git_lossy(wt, ["-c", "core.editor=true", "rebase", "--continue"], env=env)


def _refusal(report: ConflictReport, checked: bool, command: Optional[list[str]]) -> Optional[str]:
    if not checked:
        return ".gitattributes inspection of the target base failed"
    if not report.all_generated:
        return "non-generated files conflict"
    if not command:
        return "only linguist-generated files conflict; no generated_rebuild_command is configured"
    return None


def _resolve_transiently(
    wt: Path, conflicts: set[bytes]
) -> tuple[Optional[str], frozenset[bytes], frozenset[bytes]]:
    """Check out ``ours`` for conflicts that have it and `git rm` those the target deleted (no stage 2).

    Returns ``(error, with_ours, removed)``; the rebuild then regenerates or keeps deleting the removed paths.
    """
    split = split_by_ours_stage(_git_z(wt, "ls-files", "--stage", "-z"), conflicts)
    if split is None:
        return "cannot read the unmerged index stages", frozenset(), frozenset()
    ours, deleted = split
    pathspec = ("--pathspec-from-file=-", "--pathspec-file-nul")
    if ours and _git_z(wt, "checkout", "--ours", *pathspec, stdin=_nul_list(ours)) is None:
        return "git checkout --ours of generated conflicts failed", frozenset(), frozenset()
    if deleted and _git_z(wt, "rm", "-q", "--force", "--ignore-unmatch", *pathspec, stdin=_nul_list(deleted)) is None:
        return "git rm of generated conflicts deleted by the target failed", frozenset(), frozenset()
    return None, frozenset(ours), frozenset(deleted)


def recover_generated_conflicts(
    wt: Path, target_ref: str, command: Optional[list[str]], report: ConflictReport
) -> Optional[str]:
    """Resolve a stopped rebase whose conflicts are all generated by rebuilding them, commit by commit.

    Returns ``None`` once the rebase completes, else why it must be aborted (the caller aborts). No command
    runs unless one is configured and every conflicting path is ``linguist-generated`` at ``target_ref``.
    """
    for _ in range(MAX_REBUILD_STEPS):
        conflicts = unmerged_paths(wt)
        if not conflicts:
            return "rebase stopped without unmerged paths"
        generated, checked = classify_generated_paths(wt, target_ref, conflicts)
        report.conflicts |= conflicts
        report.generated |= generated
        report.all_generated = report.all_generated and checked and generated == conflicts
        refusal = _refusal(report, checked, command)
        if refusal is not None or not command:
            return refusal or "no generated_rebuild_command is configured"
        error, ours, deleted = _resolve_transiently(wt, conflicts)
        if error is not None:
            return error
        error, _ = run_guarded_rebuild(wt, target_ref, command, conflicts, resolve=ours, recreatable=deleted)
        if error is not None:
            return error
        if _continue_rebase(wt).returncode == 0:
            report.rebuilt = True
            return None
    return f"generated conflict recovery exceeded {MAX_REBUILD_STEPS} replayed commits"


def classify_generated_in_any(cwd: Path, sources: Iterable[str], paths: Iterable[bytes]) -> tuple[set[bytes], bool]:
    """`classify_generated_paths` over several commits: generated where any of ``sources`` marks a path so, checked only
    when every one could be read."""
    wanted = set(paths)
    found = [classify_generated_paths(cwd, source, wanted) for source in dict.fromkeys(sources)]
    return set().union(*(generated for generated, _ in found)), all(checked for _, checked in found)


def classify_restack_overlap(
    wt: Path, target_ref: str, old_head: str, old_base_commit: Optional[str], *, also: Iterable[str] = ()
) -> tuple[set[bytes], bool]:
    """Generated paths changed by both ``anchor..target_ref`` and ``anchor..old_head``; ``(generated, checked)``.

    ``anchor`` is ``old_base_commit`` or the merge-base; any git failure reports ``checked=False``. The attributes are
    ``target_ref``'s and those of each commit in ``also``.
    """
    anchor = old_base_commit
    if not anchor:
        mb = run_git(["merge-base", target_ref, old_head], cwd=wt, capture_errors=True)
        anchor = str(mb.stdout).strip() if mb.returncode == 0 else ""
    if not anchor:
        return set(), False
    try:
        overlap = diff_name_bytes(wt, f"{anchor}..{target_ref}") & diff_name_bytes(wt, f"{anchor}..{old_head}")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return set(), False
    return classify_generated_in_any(wt, (target_ref, *also), overlap)


def amend_rebuilt_tip(wt: Path) -> Optional[str]:
    """Fold staged generated output into the rebased tip commit; error message or ``None``."""
    env = {k: v for k, v in os.environ.items() if k != "GIT_EDITOR"}
    proc = run_git_lossy(wt, ["-c", "core.editor=true", "commit", "--amend", "--no-edit", "--no-verify"], env=env)
    return None if proc.returncode == 0 else f"git commit --amend failed: {_tail(proc)}"
