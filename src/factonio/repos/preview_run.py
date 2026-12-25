"""One background run of a publish preview (#473): prepare and start it, or clean it up.

`preview_host` opens a run by storing a transition and spawns this in a process of its own. The run is fenced by its
job number: once the record names another one (Stop, a retirement, a revoked approval) it kills its own command,
reports nothing and exits, and the run that replaced it waits for that before it acts. A start that fails goes on to
clean up after itself. Whatever fails, the record gets a fixed reason plus a redacted end of the command's output.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence, TypeVar

from ..config.preview_store import PreviewStoreUnavailable
from ..foundation.git_cli import capture_full_streams, minimal_subprocess_env, run_process_captured, watch_commands
from ..foundation.ports import EnvRunnerError
from ..foundation.registries import validate_runtime_config
from ..foundation.store_kanban import get_root_hermes_home_path
from ..harness import (
    build_checkout, git_common_dir, guarded_setup, open_runner_session, run_setup_steps, snapshot_cache_env,
)
from ..harness.schema import DEFAULT_SETUP_TIMEOUT, validate_setup_timeout
from ..verification import preview
from ..verification.preview_material import MaterialRefused, preview_hint
from . import preview_space as space
from .preview_files import accept_artifact, read_result
from .preview_recipe import (
    Authority, NotAuthorized, authorize, granted_digests, head_is, registered_checkout, restore_tracked_files,
)
from .preview_records import STORE

T = TypeVar("T")
# shortcut: a longer output is cut to its last whole lines before it is redacted; raise it if diagnoses miss context.
MAX_REDACTED_CHARS = 256 * 1024
NOT_PREPARED = "The preview could not be prepared on this host."
MOVED = "The preview checkout is no longer at the reviewed revision."
NOT_CLEANED = "The preview cleanup could not run on this host."
NOT_REMOVED = "The preview was cleaned up, but its private files could not be removed."


class Diagnose(Protocol):
    """The redacted end of ``output`` in at most ``limit`` bytes (`projections.preview_served.serve_diagnostic`, which
    this layer cannot import). ``clipped``: earlier output was already left out."""

    def __call__(self, output: str, *, roots: Sequence[str], limit: int, clipped: bool) -> str: ...


class Recheck(Protocol):
    """Why the reviewed revision may not be shown any more, or ``None`` (`orchestrator.preview_target.target_refusal`)."""

    def __call__(self, ref: preview.UnitRef, candidate: preview.Candidate) -> Optional[str]: ...


class _Fenced(Exception):
    """Another transition took this attempt over: report nothing."""


class _Failed(Exception):
    def __init__(self, reason: str, output: str = "") -> None:
        super().__init__(reason)
        self.reason, self.output = reason, output


def _ended(what: str, result: Mapping[str, Any], timeout: float) -> str:
    if result["timed_out"]:
        return f"The preview {what} timed out after {timeout} s."
    code = result["exit_code"]
    return f"The preview {what} failed." if code is None else f"The preview {what} exited with status {code}."


class PreviewRun:
    """``lock_fd`` is the held `space.hold_job` lock of run ``job``; it stays held until the process exits."""

    def __init__(self, ref: preview.UnitRef, preview_id: str, job: int, lock_fd: int, *, hint: Optional[str],
                 diagnose: Diagnose, recheck: Recheck) -> None:
        self.ref, self.preview_id, self.job, self._lock_fd = ref, preview_id, job, lock_fd
        self._hint, self._diagnose, self._recheck = preview_hint(hint), diagnose, recheck
        self._checkout = space.checkout_dir(preview_id)
        self._recorded: Optional[int] = None

    def run(self) -> None:
        try:
            attempt = self._current()
            space.wait_for_jobs(self.preview_id, before=self.job)
            space.stop_orphan(self.preview_id)
            if attempt.state == preview.STARTING:
                opened = self._start(attempt).find(self.preview_id)
                if opened is None or opened.state != preview.CLEANING:
                    return
                attempt = opened
            self._cleanup(attempt)
        except _Fenced:
            pass
        finally:
            os.close(self._lock_fd)

    # --- the record ----------------------------------------------------------------------------------------------

    def _current(self) -> preview.Attempt:
        review = STORE.read(self.ref.key)
        found = review.find(self.preview_id) if review else None
        if found is None or found.job != self.job or found.state not in (preview.STARTING, preview.CLEANING):
            raise _Fenced
        return found

    def _report(self, change: Callable[[preview.Review], preview.Review]) -> preview.Review:
        """Store this run's report and go on as the run it opens, if any: its lock is held before anyone can look."""
        with space.action_lock():
            try:
                review = STORE.update(self.ref.key, lambda old: change(old or preview.Review(self.ref)))
            except preview.PreviewRefused:
                raise _Fenced from None
            found = review.find(self.preview_id)
            if found is not None and found.state == preview.CLEANING:
                lock_fd = space.hold_job(self.preview_id, found.job)
                os.close(self._lock_fd)
                self.job, self._lock_fd = found.job, lock_fd
            return review

    def _error(self, failure: _Failed) -> str:
        """The reason, then as much of the redacted output as fits the record."""
        output = failure.output.strip("\n")
        clipped = len(output) > MAX_REDACTED_CHARS
        if clipped:
            output = output[-MAX_REDACTED_CHARS:].partition("\n")[2]  # empty when the cut fell in one last long line
        elif not output:
            return failure.reason
        limit = preview.MAX_ERROR_BYTES - len(failure.reason.encode("utf-8")) - 1
        shown = self._diagnose(output, roots=self._roots(), limit=limit, clipped=clipped)
        return f"{failure.reason}\n{shown}".rstrip("\n")

    def _roots(self) -> tuple[str, ...]:
        """The private host directories nothing presented may name."""
        found = registered_checkout(self.ref)
        paths = [get_root_hermes_home_path(), space.attempt_dir(self.preview_id), *(found[:1] if found else ())]
        return tuple(dict.fromkeys(spelling for p in paths for spelling in (str(p), os.path.realpath(p))))

    # --- commands ------------------------------------------------------------------------------------------------

    def _check_fence(self) -> None:
        """`_Fenced` once this run was replaced. A store that cannot be read now decides nothing: the run stays bounded
        by its timeout and its report fails closed."""
        try:
            self._current()
        except PreviewStoreUnavailable:
            pass

    def _watch(self, proc: subprocess.Popen[Any]) -> bool:
        if proc.pid != self._recorded:
            space.record_command(self.preview_id, proc.pid)
            self._recorded = proc.pid
        try:
            self._check_fence()
        except _Fenced:
            return True
        return False

    def _supervised(self, run: Callable[[], T]) -> tuple[T, str]:
        """``(result, whole output of its last command)`` of ``run``, stopped as soon as this run is fenced."""
        try:
            with capture_full_streams() as streams, watch_commands(self._watch):
                result = run()
        finally:
            space.forget_command(self.preview_id)
            self._recorded = None
        self._check_fence()
        return result, "\n".join(s.strip("\n") for s in streams[-1] if s.strip()) if streams else ""

    def _command_env(self, attempt: preview.Attempt) -> dict[str, str]:
        hint = self._read_hint()  # as the start got it: a cleanup may run in a later process
        return minimal_subprocess_env({
            "FACTONIO_PREVIEW_ID": self.preview_id,
            "FACTONIO_PREVIEW_DATA_DIR": str(space.data_dir(self.preview_id)),
            "FACTONIO_PREVIEW_PORT": str(attempt.port),
            "FACTONIO_PREVIEW_RESULT_PATH": str(space.result_path(self.preview_id)),
            "FACTONIO_PREVIEW_BRANCH": attempt.candidate.branch,
            "FACTONIO_PREVIEW_HEAD_SHA": attempt.candidate.head_sha,
            **({"FACTONIO_PREVIEW_HINT": hint} if hint else {}),
        })

    def _read_hint(self) -> Optional[str]:
        try:
            return preview_hint((space.attempt_dir(self.preview_id) / "hint").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _recipe_command(self, authority: Authority, which: str) -> None:
        recipe = authority.committed.recipe
        timeout, env = recipe[f"{which}_timeout"], self._command_env(self._current())
        result, output = self._supervised(lambda: run_process_captured(recipe[which], self._checkout, timeout, env))
        if not result["ok"]:
            raise _Failed(_ended(f"{which} command", result, timeout), output)

    # --- start ---------------------------------------------------------------------------------------------------

    def _start(self, attempt: preview.Attempt) -> preview.Review:
        try:
            result = self._prepare(attempt)
            granted = granted_digests(self.ref)
            return self._report(lambda r: preview.complete(r, self.preview_id, job=self.job, granted=granted, **result))
        except _Failed as exc:
            failure = exc
        except NotAuthorized as exc:
            failure = _Failed(str(exc))
        except (OSError, ValueError, EnvRunnerError, subprocess.SubprocessError):  # no detail: it may name host paths
            failure = _Failed(NOT_PREPARED)
        error, granted = self._error(failure), granted_digests(self.ref)
        return self._report(
            lambda r: preview.fail_start(r, self.preview_id, job=self.job, error=error, granted=granted))

    def _prepare(self, attempt: preview.Attempt) -> dict[str, Any]:
        """The accepted result of a fresh checkout, setup and start command, as `preview.complete` takes it."""
        self._create_checkout(attempt.candidate.head_sha)
        authority = authorize(self._checkout, self.ref, attempt.candidate)
        port, held = space.reserve_port(self.preview_id)
        try:
            # From here on the record says that Repository commands may have run (`_cleanup`).
            self._report(lambda r: preview.bind_port(r, self.preview_id, job=self.job, port=port))
            if authority.committed.recipe["run_setup"] and authority.setup_steps:
                self._setup(authority, attempt.candidate)
            authority = authorize(self._checkout, self.ref, attempt.candidate)
        finally:
            space.release(held)
        self._recipe_command(authority, "start")
        if not head_is(self._checkout, attempt.candidate.head_sha):
            raise _Failed(MOVED)
        result = self._accept(attempt.candidate.kind, port)
        refusal = self._recheck(self.ref, attempt.candidate)  # it may have been published or replaced meanwhile
        if refusal is not None:
            raise _Failed(refusal)
        return result

    def _create_checkout(self, sha: str) -> None:
        found = registered_checkout(self.ref)
        common = git_common_dir(found[0]) if found else None
        if found is None or common is None:
            raise _Failed("The Repository is not registered or its checkout is unavailable.")
        root = space.create_attempt(self.preview_id)
        if self._hint:
            (root / "hint").write_text(self._hint, encoding="utf-8")
        # Self-contained: a prune or removal of the registered checkout cannot break a review in progress.
        checkout, effective = build_checkout(root, found[0], common, sha, (sha, sha, ""), True)
        if not effective or not head_is(checkout, sha):
            raise _Failed("The reviewed revision could not be checked out.")
        os.chmod(checkout, 0o700)

    def _setup(self, authority: Authority, candidate: preview.Candidate) -> None:
        """The approved setup steps directly on this host, whatever ``runtime`` the harness declares for its hooks.
        Every cache lock they take is released on return."""
        manifest, checkout = authority.committed.manifest, self._checkout
        timeout = validate_setup_timeout(manifest.get("setup_timeout", DEFAULT_SETUP_TIMEOUT))

        def before_spawn() -> None:
            """The review may be stopped, the approval revoked or ``HEAD`` moved while an earlier command runs."""
            self._check_fence()
            authorize(checkout, self.ref, candidate)

        with open_runner_session(checkout, runtime_config=validate_runtime_config({"runner": "host"})) as session:
            (result, changed), output = self._supervised(lambda: guarded_setup(
                checkout, candidate.head_sha, ((str(checkout),), ()), lambda: run_setup_steps(
                    checkout, authority.setup_steps, timeout, runner_session=session,
                    approval_key=authority.approval_key, approval=authority.verdict, before_spawn=before_spawn,
                    **snapshot_cache_env(manifest))))
        if not result["ok"]:  # with an ``error`` the failed step never ran: any output is an earlier step's
            raise _Failed(_ended("setup", result, timeout), str(result["error"] or output))
        if changed:
            raise _Failed("The preview setup changed the reviewed revision.", changed)

    def _accept(self, kind: str, port: int) -> dict[str, Any]:
        result, roots = space.result_path(self.preview_id), self._roots()
        try:
            value = read_result(result, kind, port=port, roots=roots)
            if kind == "live":
                return {"url": value}
            ref = accept_artifact(space.data_dir(self.preview_id), value, result_path=result, roots=roots)
        except MaterialRefused as exc:
            raise _Failed(str(exc)) from None
        device, inode = ref.identity[-1]
        return {"artifact": preview.Artifact(ref.path, ref.display, ref.size_bytes, ref.sha256, device, inode)}

    # --- cleanup -------------------------------------------------------------------------------------------------

    def _cleanup(self, attempt: preview.Attempt) -> None:
        """A cleanup that may not run the approved command is blocked, never replaced by another one."""
        error: Optional[str] = None
        granted = granted_digests(self.ref)
        try:
            self._current()  # this run may have waited long for the one it replaced
            if attempt.port is not None and not space.cleaned(self.preview_id):
                self._clean_up_effects(attempt)
            if not space.remove_material(self.preview_id):
                error = NOT_REMOVED
        except NotAuthorized as exc:
            error, granted = str(exc), ()
        except _Failed as exc:
            error, granted = self._error(exc), granted_digests(self.ref)
        except (OSError, ValueError):
            error = NOT_CLEANED
        self._report(lambda r: preview.finish_cleanup(r, self.preview_id, job=self.job, error=error, granted=granted))
        if error is None:
            space.discard(self.preview_id)

    def _clean_up_effects(self, attempt: preview.Attempt) -> None:
        if not self._checkout.is_dir():
            raise NotAuthorized(MOVED)
        authorize(self._checkout, self.ref, attempt.candidate)
        if not restore_tracked_files(self._checkout, attempt.candidate.head_sha):
            raise NotAuthorized(MOVED)
        self._recipe_command(authorize(self._checkout, self.ref, attempt.candidate), "cleanup")
        space.mark_cleaned(self.preview_id)


def discard_attempt(preview_id: str) -> None:
    """Remove what an attempt the owner cleared left behind, once its last run is gone. No Repository command runs."""
    space.wait_for_jobs(preview_id)
    space.stop_orphan(preview_id)
    space.discard(preview_id)
