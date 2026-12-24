"""Hook-run bookkeeping of the harness runtime: the hook environment, parallel scheduling, flake attempts,
progress serialization and result summaries.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Callable, Mapping, Optional, Sequence

from ...foundation.git_cli import minimal_subprocess_env
from ...foundation.ports import (
    EnvRunnerError, HEAD_SHA_ENV, JOURNEY_CONTRACTS_ENV, QUARANTINED_TESTS_ENV, ReportConfig,
)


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


class InterruptedHooks(EnvRunnerError):
    """The caller's runner session failed mid-run; ``report`` is the `run_harness_hooks` report (``ok`` False, the
    failure in ``error``) of the hooks that had finished."""

    def __init__(self, failure: EnvRunnerError, report: Mapping[str, Any]) -> None:
        super().__init__(str(failure))
        self.report = {**report, "ok": False, "error": str(failure)}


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


def hook_schedule(hooks: Sequence[Mapping[str, Any]], parallel: bool) -> list[tuple[int, ...]]:
    """The batches of ``hooks`` indexes `run_harness_hooks` runs one after another: without ``parallel`` each hook
    alone in manifest order; with it each ``exclusive`` hook alone (manifest order), then one concurrent batch of all
    the others, so no hook overlaps an exclusive one."""
    if not parallel:
        return [(index,) for index in range(len(hooks))]
    solo: list[tuple[int, ...]] = [(index,) for index, hook in enumerate(hooks) if hook.get("exclusive") is True]
    pooled = tuple(index for index, hook in enumerate(hooks) if hook.get("exclusive") is not True)
    return [*solo, pooled] if pooled else solo


def _report_failure_reason(report: Mapping[str, Any]) -> str:
    """A report failure named for humans: its ``error_code`` and first error, or its first threshold violations."""
    if report.get("error_code") is not None:
        errors = report.get("errors") or []
        return f"report {report['error_code']} ({errors[0] if errors else report.get('path')})"
    violations = list(report.get("violations") or [])
    more = f" (+{len(violations) - 3} more)" if len(violations) > 3 else ""
    return "report thresholds not met: " + "; ".join(violations[:3]) + more


NOT_RUN_PREFIX = "hook did not run: "


def not_run_reason(text: Any) -> Optional[str]:
    """The reason in the ``stderr`` (or its excerpt) of a hook whose command never started, else None."""
    return text[len(NOT_RUN_PREFIX):] if isinstance(text, str) and text.startswith(NOT_RUN_PREFIX) else None


def _entry_not_run(entry: Mapping[str, Any]) -> Optional[str]:
    return not_run_reason(entry.get("stderr")) if entry.get("exit_code") is None else None


def _hook_failure_reason(entry: Mapping[str, Any]) -> str:
    report = entry.get("report")
    command_ok = entry.get("exit_code") == 0 and entry.get("timed_out") is not True
    not_run = _entry_not_run(entry)
    why = "timed out" if entry["timed_out"] else f"exit {entry['exit_code']}" if not_run is None else f"did not run: {not_run}"
    if not isinstance(report, Mapping) or report.get("ok") is True:
        return why
    reason = _report_failure_reason(report)
    return reason if command_ok or report.get("error_code") == "stale" else f"{why}; {reason}"


def summarize_hook_results(entries: list[dict[str, Any]], warnings_first: Sequence[str] = ()) -> dict[str, Any]:
    """The `run_harness_hooks` report of per-hook ``entries``, every list in ``entries`` order. A failed hook report
    or a hook that did not run is named in ``warnings`` (required hooks too, which also land in ``failed_required``)
    after ``warnings_first``."""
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
            if "report" in entry or _entry_not_run(entry) is not None:
                warnings.append(f"Required hook {entry['name']!r} ({entry['kind']}) failed: {why}")
    return {
        "ok": not failed_required,
        "ran": len(entries),
        "passed": sum(1 for e in entries if e["ok"]),
        "failed_required": failed_required,
        "warnings": warnings,
        "results": entries,
    }


def hook_failed_error(name: str) -> str:
    return f"Required hook {name!r} failed"


def hooks_not_run_error(names: Sequence[str]) -> str:
    return f"Hook(s) not run after the failed batch: {', '.join(map(repr, names))}"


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
