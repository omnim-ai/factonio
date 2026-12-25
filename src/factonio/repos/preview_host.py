"""Publish preview operations on this host (#473): each stores one transition and hands its work to a detached run.

The owner's actions and the lifecycle call these; none waits for a Repository command. A run (`preview_run`) is its own
process and session, so it outlives the CLI or HTTP request that opened it, and its held lock is the only proof that
it is alive: `recover_previews` reports a run whose lock is free as interrupted and never repeats it.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Collection, Optional

from ..config.preview_store import new_preview_id
from ..foundation.git_cli import minimal_subprocess_env
from ..foundation.store_kanban import get_root_hermes_home_path, resolve_kanban_db_path
from ..verification import preview
from ..verification.preview import Attempt, Candidate, Review, UnitRef
from . import preview_space as space
from .preview_recipe import granted_digests
from .preview_records import STORE

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
# Run by name: this layer cannot import the entry point, which supplies the output redaction.
_BOOT = ("import json, sys; sys.path[:0] = json.loads(sys.argv[1]); "
         "from factonio.entrypoints.commands_preview_job import main; main(sys.argv[2])")
_RUNNING = (preview.STARTING, preview.CLEANING)


def _spawn(request: dict[str, Any], lock_fd: Optional[int] = None) -> None:
    """A detached run with Factonio's home, the caller's board (its verification is read again) and no other variable
    of the caller beyond the command allowlist."""
    env = {k: v for k, v in minimal_subprocess_env().items() if not k.startswith("FACTONIO_")}
    env["HERMES_HOME"] = str(get_root_hermes_home_path())
    env["HERMES_KANBAN_DB"] = str(resolve_kanban_db_path().absolute())  # the run starts in "/"
    modules = [str(_SOURCE_ROOT), *(p for p in sys.path if os.path.isabs(p))]  # Hermes may be importable only here
    proc = subprocess.Popen(
        [sys.executable, "-P", "-c", _BOOT, json.dumps(modules), json.dumps({**request, "lock_fd": lock_fd})], cwd="/",
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        pass_fds=() if lock_fd is None else (lock_fd,))
    # A long-lived caller must reap it; a caller that exits leaves that to init.
    threading.Thread(target=proc.wait, name="factonio-preview-reaper", daemon=True).start()


def _open_run(ref: UnitRef, attempt: Attempt, hint: Optional[str]) -> bool:
    """Whether the run ``attempt`` now names was started, with its lock handed over held."""
    try:
        lock_fd = space.hold_job(attempt.preview_id, attempt.job)
        try:
            _spawn({"ref": ref.key, "preview_id": attempt.preview_id, "job": attempt.job, "hint": hint}, lock_fd)
        finally:
            os.close(lock_fd)
    except OSError:
        return False
    return True


def _interrupted(ref: UnitRef, attempt: Attempt) -> Review:
    granted = granted_digests(ref)
    return STORE.update(ref.key, lambda old: preview.recover(
        old or Review(ref), attempt.preview_id, job=attempt.job, granted=granted))


def _act(ref: UnitRef, change: Callable[[Review], Review], *, hint: Optional[str] = None) -> Review:
    """Store ``change`` and start the run it opens. What the core refuses is raised with nothing changed."""
    before = 0

    def transition(old: Optional[Review]) -> Review:
        nonlocal before
        review = old or Review(ref)
        before = review.generation
        return change(review)

    with space.action_lock():
        review = STORE.update(ref.key, transition)
        for attempt in review.attempts:
            if attempt.state in _RUNNING and attempt.job > before and not _open_run(ref, attempt, hint):
                review = _interrupted(ref, attempt)
        return review


def start_preview(ref: UnitRef, candidate: Candidate, *, version: int, hint: Optional[str] = None) -> Review:
    """Begin a review of ``candidate`` (`preview.start`); the new attempt is ``current`` of the returned record. The
    caller has verified the candidate; the run checks its recipe against the commit and the grants again."""
    granted, preview_id = granted_digests(ref), new_preview_id()
    return _act(ref, lambda r: preview.start(r, candidate, version=version, preview_id=preview_id, granted=granted),
                hint=hint)


def retry_preview(ref: UnitRef, candidate: Candidate, *, failed_id: str, version: int,
                  hint: Optional[str] = None) -> Review:
    """Replace a failed attempt by a fresh one: new id, checkout, data and port."""
    granted, preview_id = granted_digests(ref), new_preview_id()
    return _act(ref, lambda r: preview.retry(r, candidate, failed_id=failed_id, version=version, preview_id=preview_id,
                                             granted=granted), hint=hint)


def stop_preview(ref: UnitRef, preview_id: str, *, version: int) -> Review:
    """Withdraw the review at once, whether starting or ready; its cleanup runs in the background."""
    granted = granted_digests(ref)
    return _act(ref, lambda r: preview.stop(r, preview_id, version=version, granted=granted))


def reconcile_preview(ref: UnitRef, over: Collection[str] = ()) -> Review:
    """`preview.reconcile` against the current grants. For lifecycle events, which have no version and may repeat."""
    granted = granted_digests(ref)
    return _act(ref, lambda r: preview.reconcile(r, over, granted=granted))


def retry_preview_cleanup(ref: UnitRef, preview_id: str, *, version: int) -> Review:
    granted = granted_digests(ref)
    return _act(ref, lambda r: preview.retry_cleanup(r, preview_id, version=version, granted=granted))


def clear_preview(ref: UnitRef, preview_id: str, *, version: int, confirm: bool) -> Review:
    """Close a blocked cleanup the owner did by hand. Only Factonio's own files are removed, in the background."""
    review = _act(ref, lambda r: preview.clear(r, preview_id, version=version, confirm=confirm))
    with contextlib.suppress(OSError):  # `recover_previews` removes them later
        _spawn({"discard": preview_id})
    return review


def material_dir(preview_id: str) -> Path:
    """Where the accepted artifact of ``preview_id`` lies, inside the attempt's own private directory."""
    return space.data_dir(preview_id)


def recover_previews() -> None:
    """Report every run proven dead and remove what settled attempts left behind. Nothing is started or repeated.
    `PreviewStoreUnavailable` when the records cannot all be read."""
    residue = space.residue()
    owed: set[str] = set()
    for review in STORE.read_all():
        for attempt in review.attempts:
            if attempt.state in _RUNNING:
                _recover(review.ref, attempt)
            if attempt.state not in (preview.FAILED, preview.CLOSED):
                owed.add(attempt.preview_id)
    for preview_id in residue - owed:
        if not any(space.job_running(preview_id, job) for job in space.jobs_of(preview_id)):
            space.stop_orphan(preview_id)
            space.discard(preview_id)


def _recover(ref: UnitRef, attempt: Attempt) -> None:
    with space.action_lock():
        if space.job_running(attempt.preview_id, attempt.job):
            return
        with contextlib.suppress(preview.PreviewRefused):  # it reported meanwhile
            _interrupted(ref, attempt)
            space.stop_orphan(attempt.preview_id)
