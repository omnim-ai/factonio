"""Hook-run bookkeeping of the harness runtime: the hook environment, parallel scheduling, wave admission of
resource-claiming hooks, flake attempts, progress serialization and result summaries.
"""

from __future__ import annotations

import contextvars
import json
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Callable, Generic, Mapping, Optional, Protocol, Sequence, TypeVar

from ...foundation.git_cli import minimal_subprocess_env
from ...foundation.ports import HEAD_SHA_ENV, JOURNEY_CONTRACTS_ENV, QUARANTINED_TESTS_ENV, ReportConfig


HOOK_ENV_VARS: dict[str, tuple[tuple[str, str], ...]] = {
    "formal_spec": (("trace_config", "FACTONIO_FORMAL_TRACE_CONFIG"),),
    "code_health": (("max_crap", "FACTONIO_MAX_CRAP"), ("max_clone_percent", "FACTONIO_MAX_CLONE_PERCENT")),
    "mutation": (("manifest_path", "FACTONIO_MUTATION_MANIFEST"), ("min_kill_rate", "FACTONIO_MIN_KILL_RATE"),
                 ("max_mutants", "FACTONIO_MAX_MUTANTS")),
}


CHANGED_FILES_FILE_ENV = "FACTONIO_CHANGED_FILES_FILE"


CHANGED_FILES_FILE_NAME = "changed_files.txt"


def journey_env(config: ReportConfig, head_sha: Optional[str]) -> dict[str, str]:
    """The variables a ``journey_perf`` hook measures against: its canonical contracts as the compact, key-sorted
    ASCII JSON array `JOURNEY_CONTRACTS_ENV` and the checkout ``head_sha`` as `HEAD_SHA_ENV` (omitted when
    unresolvable)."""
    contracts = json.dumps([journey.to_dict() for journey in config.journeys], sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return {JOURNEY_CONTRACTS_ENV: contracts, **({} if head_sha is None else {HEAD_SHA_ENV: head_sha})}


def hook_env(hook: dict[str, Any], base_ref: Optional[str],
             quarantined_tests: Optional[Sequence[str]] = None,
             changed_files_file: Optional[str] = None, journeys: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """The hook's minimal environment: declared thresholds reach the committed command as `FACTONIO_*` variables,
    the active ``quarantined_tests`` ids of a hook declaring any as the JSON array `QUARANTINED_TESTS_ENV`, a
    non-empty ``changed_files_file`` as `CHANGED_FILES_FILE_ENV` and a ``journey_perf`` hook's `journey_env`
    ``journeys`` (never inherited from the caller's environment)."""
    extra: dict[str, str] = dict(journeys or {})
    if quarantined_tests is not None:
        extra[QUARANTINED_TESTS_ENV] = json.dumps(list(quarantined_tests))
    if changed_files_file:
        extra[CHANGED_FILES_FILE_ENV] = changed_files_file
    if "max_diff" in hook:
        extra["FACTONIO_MAX_DIFF"] = repr(hook["max_diff"])
    if base_ref is not None:
        extra["FACTONIO_BASE_REF"] = base_ref
    for key, var in HOOK_ENV_VARS.get(hook["kind"], ()):
        if key in hook:
            extra[var] = hook[key] if isinstance(hook[key], str) else repr(hook[key])
    if hook["kind"] in ("code_health", "mutation"):
        extra["FACTONIO_CHANGED_ONLY"] = "1" if hook.get("changed_only", True) else "0"
    return minimal_subprocess_env(extra)


ProgressCallback = Callable[[dict[str, Any]], None]


def serialized_progress(progress_cb: ProgressCallback) -> ProgressCallback:
    """``progress_cb`` behind a lock, so concurrent hooks never deliver overlapping events to it."""
    lock = threading.Lock()

    def locked(event: dict[str, Any]) -> None:
        with lock:
            progress_cb(event)

    return locked


def hook_public(hook: dict[str, Any], timeout_s: int) -> dict[str, Any]:
    return {"name": hook["name"], "kind": hook["kind"], "optional": hook["optional"], "timeout_s": timeout_s}


PARALLEL_HOOKS_ENV = "FACTONIO_PARALLEL_HOOKS"


MAX_PARALLEL_HOOKS = 8


def resolve_parallel_hooks(parallel_hooks: bool = False, env_value: Optional[str] = None) -> bool:
    """Whether hooks run concurrently: the explicit flag, or a `FACTONIO_PARALLEL_HOOKS` value of 1/true/yes."""
    return bool(parallel_hooks) or (env_value or "").strip().lower() in ("1", "true", "yes")


def hook_schedule(hooks: Sequence[Mapping[str, Any]], parallel: bool,
                  indices: Optional[Sequence[int]] = None) -> list[tuple[int, ...]]:
    """The waves of ``hooks`` indexes (only ``indices``, e.g. one `batch_groups` group, when given) `run_harness_hooks`
    runs one after another: without ``parallel`` each hook alone in manifest order; with it each ``exclusive`` hook
    alone (manifest order), then one concurrent wave of all the others, so no hook overlaps an exclusive one."""
    order = range(len(hooks)) if indices is None else indices
    if not parallel:
        return [(index,) for index in order]
    solo: list[tuple[int, ...]] = [(index,) for index in order if hooks[index].get("exclusive") is True]
    pooled = tuple(index for index in order if hooks[index].get("exclusive") is not True)
    return [*solo, pooled] if pooled else solo


class Claim(Protocol):
    """The `resource_store.Reservation` surface wave admission uses."""

    labels: dict[str, tuple[str, ...]]
    stopped: Optional[str]

    def poll(self) -> Optional[list[dict[str, Any]]]: ...
    def requeue(self) -> None: ...
    def close(self) -> None: ...


C = TypeVar("C", bound=Claim)


def admit_wave(wave: Sequence[int], workers: int, run: Callable[[int, Optional[C]], Optional[dict[str, Any]]],
               reserve: Callable[[int], Optional[C]],
               on_wait: Callable[[int, dict[str, Any]], None],
               refused: Callable[[int, Exception], Optional[dict[str, Any]]], poll_s: float,
               done: dict[int, dict[str, Any]]) -> None:
    """Run one `hook_schedule` wave, admitting each hook only when it can start: every claimed hook of the wave
    queues first (``reserve``, declaration order); a free execution worker then takes, in declaration order, an
    unclaimed hook or a claimed one whose `Claim.poll` grants all its slots, so waiting never occupies a worker
    and unclaimed or other-resource hooks run past a full pool of waiters. A lone hook runs inline. A hook the
    owner stopped (``Claim.stopped`` after ``run``) is requeued at its FIFO place and run again from the start. A
    ``poll`` exception (a proven deadlock) completes that hook with ``refused(index, exc)`` (``None`` re-raises).
    Each claim is closed as its hook completes, and every other when the wave raises or is interrupted. Records each completed hook's result in
    ``done`` as it completes, so a raising wave keeps its finished peers (``run`` returning ``None`` records nothing), with ``resources``, cumulative ``resource_wait_s`` and any ``requeued``
    reasons for a claimed hook."""
    state: _Wave[C] = _Wave(wave, workers, run, on_wait, refused, poll_s, done)
    state.run_all(reserve)


class _Wave(Generic[C]):
    """`admit_wave`'s state: the claims, the hooks still pending (declaration order) and those running."""

    def __init__(self, wave: Sequence[int], workers: int, run: Callable[[int, Optional[C]], Optional[dict[str, Any]]],
                 on_wait: Callable[[int, dict[str, Any]], None],
                 refused: Callable[[int, Exception], Optional[dict[str, Any]]], poll_s: float,
                 done: dict[int, dict[str, Any]]) -> None:
        self.workers, self.run, self.on_wait, self.refused, self.poll_s = workers, run, on_wait, refused, poll_s
        self.pending = list(wave)
        self.claims: dict[int, C] = {}
        self.queued_at = {i: time.monotonic() for i in wave}
        self.waited: dict[int, float] = {}
        self.requeued: dict[int, list[str]] = {}
        self.done = done
        self.running: dict[Future[Optional[dict[str, Any]]], int] = {}
        self.pool = ThreadPoolExecutor(max_workers=workers) if len(wave) > 1 else None

    def run_all(self, reserve: Callable[[int], Optional[C]]) -> None:
        try:
            for index in self.pending:
                claim = reserve(index)
                if claim is not None:
                    self.claims[index] = claim
            while self.pending or self.running:
                self._admit()
                if self.running:
                    blocked = self.pending and len(self.running) < self.workers
                    finished, _ = wait(self.running, timeout=self.poll_s if blocked else None,
                                       return_when=FIRST_COMPLETED)
                    self._collect(finished)
                elif self.pending:
                    time.sleep(self.poll_s)
        finally:
            if self.pool is not None:
                self.pool.shutdown(wait=True)
                self._collect(list(self.running), requeue=False)  # peers that finished while a sibling raised
            for claim in self.claims.values():
                claim.close()

    def _collect(self, finished: Any, *, requeue: bool = True) -> None:
        """Record every finished future (requeueing owner-stopped hooks only while the wave still runs); re-raise the
        first hook error once all of them are recorded."""
        error: Optional[BaseException] = None
        for future in finished:
            index = self.running.pop(future)
            exc = future.exception()
            if exc is not None:
                error = error or exc
            elif requeue or (self.claims.get(index) is None or self.claims[index].stopped is None):
                self._finish(index, future.result())
        if error is not None:
            raise error

    def _admit(self) -> None:
        for index in list(self.pending):
            if len(self.running) >= self.workers:
                return
            claim = self.claims.get(index)
            if claim is not None and not self._granted(index, claim):
                continue
            self.pending.remove(index)
            self.running[self._start(index, claim)] = index

    def _granted(self, index: int, claim: C) -> bool:
        try:
            events = claim.poll()
        except Exception as exc:
            entry = self.refused(index, exc)
            if entry is None:
                raise
            self.pending.remove(index)
            self.claims.pop(index).close()
            self.done[index] = entry
            return False
        if events is not None:
            for event in events:
                self.on_wait(index, event)
            return False
        self.waited[index] = self.waited.get(index, 0.0) + time.monotonic() - self.queued_at[index]
        return True

    def _start(self, index: int, claim: Optional[C]) -> Future[Optional[dict[str, Any]]]:
        """``run(index, claim)`` on a pool worker in its own copy of this context (a `failure_log` collector sees
        it), or inline without a pool."""
        if self.pool is not None:
            return self.pool.submit(contextvars.copy_context().run, self.run, index, claim)
        future: Future[Optional[dict[str, Any]]] = Future()
        try:
            future.set_result(self.run(index, claim))
        except BaseException as exc:
            future.set_exception(exc)
        return future

    def _finish(self, index: int, entry: Optional[dict[str, Any]]) -> None:
        """Record a finished hook and release its claim at once (its slots serve the rest of the wave), or put a
        hook the owner stopped back at its FIFO place."""
        claim = self.claims.get(index)
        if entry is None:
            return
        if claim is not None and claim.stopped is not None:
            self.requeued.setdefault(index, []).append(claim.stopped)
            claim.requeue()
            self.queued_at[index] = time.monotonic()
            self.pending.insert(sum(1 for i in self.pending if i < index), index)
            return
        if claim is not None:
            self.claims.pop(index).close()
            entry = {**entry, "resources": {k: list(v) for k, v in claim.labels.items()},
                     "resource_wait_s": round(self.waited.get(index, 0.0), 3),
                     **({"requeued": self.requeued[index]} if index in self.requeued else {})}
        self.done[index] = entry


def _report_failure_reason(report: Mapping[str, Any]) -> str:
    """A report failure named for humans: its ``error_code`` and first error, or its first threshold violations."""
    if report.get("error_code") is not None:
        errors = report.get("errors") or []
        return f"report {report['error_code']} ({errors[0] if errors else report.get('path')})"
    violations = list(report.get("violations") or [])
    more = f" (+{len(violations) - 3} more)" if len(violations) > 3 else ""
    return "report thresholds not met: " + "; ".join(violations[:3]) + more


def _hook_failure_reason(entry: Mapping[str, Any]) -> str:
    report = entry.get("report")
    command_ok = entry.get("exit_code") == 0 and entry.get("timed_out") is not True
    why = "timed out" if entry["timed_out"] else f"exit {entry['exit_code']}"
    if not isinstance(report, Mapping) or report.get("ok") is True:
        return why
    reason = _report_failure_reason(report)
    return reason if command_ok or report.get("error_code") == "stale" else f"{why}; {reason}"


def summarize_hook_results(entries: list[dict[str, Any]], warnings_first: Sequence[str] = (),
                           not_run: Sequence[str] = ()) -> dict[str, Any]:
    """The `run_harness_hooks` report of per-hook ``entries``, every list in ``entries`` order. A failed hook report
    is named in ``warnings`` (required hooks too, which also land in ``failed_required``) after ``warnings_first``.
    ``not_run`` (the hooks a required failure in an earlier batch blocked, in manifest order) is reported only when
    non-empty and never counts toward ``ran`` / ``passed`` / ``failed_required``; it always fails the report."""
    warnings: list[str] = list(warnings_first)
    failed_required: list[str] = []
    for entry in entries:
        if entry["ok"]:
            continue
        why = _hook_failure_reason(entry)
        if entry["optional"]:
            warnings.append(f"Optional hook {entry['name']!r} ({entry['kind']}) failed: {why}")
        else:
            failed_required.append(entry["name"])
            if "report" in entry:
                warnings.append(f"Required hook {entry['name']!r} ({entry['kind']}) failed: {why}")
    return {
        "ok": not failed_required and not not_run,
        "ran": len(entries),
        "passed": sum(1 for e in entries if e["ok"]),
        "failed_required": failed_required,
        "warnings": warnings,
        "results": entries,
        **({"not_run": list(not_run)} if not_run else {}),
    }


HOOK_CACHE_ENV = (("PYTHONPYCACHEPREFIX", "pycache"), ("MYPY_CACHE_DIR", "mypy"), ("RUFF_CACHE_DIR", "ruff"))


def hook_cache_env(env: dict[str, str], cache_dir: str) -> dict[str, str]:
    """``env`` with bytecode and the mypy / Ruff caches redirected below ``cache_dir`` (values already in ``env``
    win), so hooks — concurrent or not — leave none of them in the checkout."""
    redirected = {var: os.path.join(cache_dir, sub) for var, sub in HOOK_CACHE_ENV}
    return {"PYTHONDONTWRITEBYTECODE": "1", **redirected, **env}


def attempt_outcome(res: Mapping[str, Any], report: Optional[Mapping[str, Any]],
                    findings_digest: Optional[str] = None) -> tuple[bool, Any, Any, tuple[str, ...]]:
    """The outcome signature ``(ok, failures, errors, failing)`` of one hook attempt: whether the command (and its
    report, when declared) passed, the report's ``failures`` / ``errors`` metrics (``None`` when absent) and
    ``failing``: the report's pre-truncation ``findings_digest`` (`gate_report` ``outcome_meta``) when given, else the
    sorted messages of its capped findings, so two attempts compare by outcome, never by output or timing."""
    ok = res.get("ok") is True and (report is None or report.get("ok") is True)
    raw_metrics, raw_findings = (report.get("metrics"), report.get("findings")) if report is not None else ({}, [])
    metrics: Mapping[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}
    findings: list[Any] = raw_findings if isinstance(raw_findings, list) else []
    failing = (f"findings_digest:{findings_digest}",) if findings_digest is not None else tuple(
        sorted(str(f.get("message")) for f in findings if isinstance(f, dict)))
    return ok, metrics.get("failures"), metrics.get("errors"), failing


def run_flake_attempts(attempt: Callable[[], tuple[dict[str, Any], Optional[dict[str, Any]], Optional[str]]],
                       runs: int) -> tuple[dict[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """Run ``attempt`` (``(res, report, findings_digest)``) up to ``runs`` times in sequence, stopping at the first
    attempt whose `attempt_outcome` differs from the first one's: ``(res, report, flake)`` of the last attempt run, with ``flake`` =
    ``{requested, executed, flaky, outcomes}`` (one ``{attempt, ok, exit_code, failures, errors}`` per attempt).
    Each attempt gets the hook's full timeout; a report hook re-checks and consumes its report every attempt."""
    outcomes: list[dict[str, Any]] = []
    first: Optional[tuple[bool, Any, Any, tuple[str, ...]]] = None
    flaky = False
    for number in range(1, runs + 1):
        res, report, findings_digest = attempt()
        outcome = attempt_outcome(res, report, findings_digest)
        outcomes.append({"attempt": number, "ok": outcome[0], "exit_code": res.get("exit_code"),
                         "failures": outcome[1], "errors": outcome[2]})
        first = outcome if first is None else first
        if outcome != first:
            flaky = True
            break
    return res, report, {"requested": runs, "executed": len(outcomes), "flaky": flaky, "outcomes": outcomes}
