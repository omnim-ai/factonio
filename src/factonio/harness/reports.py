"""Opt-in hook report gate: a hook declaring ``report`` passes only when its command passes and the report it wrote
meets every effective threshold.

Pure core: `evaluate_report` (thresholds against parsed metrics), `canonical_report` and `report_loosening` (a
committed report config weakened by the live one). Thin host-only shell: `check_preexisting_report` before the hook
command and `gate_report` after it. Both walk the report path from the real Repository root one component at a
time with ``O_NOFOLLOW`` (never following a symlink anywhere below the root), read at most the parser's byte cap and
remove only the regular file or symlink entry the hook created (never a symlink's target or a directory), so
re-running is idempotent. They never run inside a runner session.
"""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ..foundation.ports import MAX_REPORT_FINDINGS, ReportConfig, ReportFinding, ReportSummary, ReportThreshold
from ..foundation.registries import REPORT_PARSER_REGISTRY, validate_report_config
from ..foundation.vocabulary import scrub_public

REPORT_ERROR_CODES: tuple[str, ...] = ("missing", "stale", "unreadable", "too_large", "invalid", "not_run")
MAX_REPORT_TEXT = 240
_ELLIPSIS = "\u2026"


# --- pure core --------------------------------------------------------------------------------------------------


def _num(value: Optional[float]) -> str:
    return "null" if value is None else format(value, ".15g")


def report_text(value: Any) -> str:
    """``value`` as single-line, Information-Barrier scrubbed text of at most `MAX_REPORT_TEXT` characters (every
    non-printable character, newlines included, collapses into one space)."""
    text = str(scrub_public(" ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())))
    return text if len(text) <= MAX_REPORT_TEXT else text[:MAX_REPORT_TEXT - 1].rstrip() + _ELLIPSIS


def _published(parser_id: str) -> dict[str, ReportThreshold]:
    if not REPORT_PARSER_REGISTRY.has(parser_id):
        return {}
    return {t.key: t for t in REPORT_PARSER_REGISTRY.get(parser_id).thresholds}


def _violation(threshold: Optional[ReportThreshold], key: str, limit: Optional[float],
               metrics: Mapping[str, Optional[float]]) -> Optional[str]:
    """Why ``metrics`` break the bound ``key: limit`` (``None`` unbounds it), else ``None``; an unpublished threshold
    or an undefined metric under a bound fails closed."""
    if limit is None:
        return None
    if threshold is None:
        return f"{key} {_num(limit)} is not a threshold its parser publishes"
    value = metrics.get(threshold.metric)
    if value is None:
        return f"{threshold.metric} is undefined (null) but {key} is {_num(limit)}"
    if threshold.direction == "max" and value > limit:
        return f"{threshold.metric} {_num(value)} exceeds {key} {_num(limit)}"
    if threshold.direction == "min" and value < limit:
        return f"{threshold.metric} {_num(value)} is below {key} {_num(limit)}"
    return None


def _finding(finding: ReportFinding) -> dict[str, Any]:
    return {"rule": report_text(finding.rule), "level": report_text(finding.level),
            "message": report_text(finding.message),
            "path": None if finding.path is None else report_text(finding.path), "line": finding.line}


def evaluate_report(config: ReportConfig, summary: ReportSummary) -> dict[str, Any]:
    """``{ok, violations, metrics, thresholds, finding_count, findings}`` of ``summary`` against every effective
    threshold of ``config`` (the parser's ``max`` / ``min`` direction). ``ok`` only without violations: a summary of
    another parser, an unpublished bounded threshold or a bounded metric that is ``None`` fails closed. At most
    `ports.MAX_REPORT_FINDINGS` scrubbed findings are kept; ``finding_count`` stays the true total."""
    published = _published(config.parser)
    violations = [] if summary.parser == config.parser else [
        f"report was parsed by {report_text(summary.parser)!r}, not {config.parser!r}"]
    for key, limit in sorted(config.thresholds.items()):
        why = _violation(published.get(key), key, limit, summary.metrics)
        if why is not None:
            violations.append(why)
    return {"ok": not violations, "violations": violations,
            "metrics": {key: summary.metrics[key] for key in sorted(summary.metrics)},
            "thresholds": dict(sorted(config.thresholds.items())), "finding_count": summary.finding_count,
            "findings": [_finding(f) for f in summary.findings[:MAX_REPORT_FINDINGS]]}


def report_config(hook: Mapping[str, Any]) -> Optional[ReportConfig]:
    """The validated `ReportConfig` of a hook declaring ``report`` (``None`` when it declares none); ``ValueError``
    when the declared one is invalid (`registries.validate_report_config`)."""
    if "report" not in hook:
        return None
    return validate_report_config(hook["report"], hook_kind=str(hook.get("kind") or "custom"))


def canonical_report(hook: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The canonical ``report`` object (`ports.ReportConfig.to_dict`, parser defaults filled) of a hook declaring
    one, else ``None``; ``ValueError`` when it is invalid."""
    config = report_config(hook)
    return None if config is None else config.to_dict()


_INVALID = "invalid"


def _comparable(hook: Mapping[str, Any]) -> tuple[str, Any]:
    """``("valid", canonical)`` or ``("invalid", raw)`` of a hook's declared ``report``."""
    try:
        return "valid", canonical_report(hook)
    except ValueError:
        return _INVALID, hook.get("report")


def _looser(key: str, base: float, live: float) -> bool:
    if key.startswith("min_"):
        return live < base
    if key.startswith("max_"):
        return live > base
    return live != base  # an unknown direction cannot be proven to tighten


def _threshold_loosening(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    reasons: list[str] = []
    for key, limit in sorted(base.items()):
        current = live.get(key)
        if limit is None:
            continue
        if current is None:
            reasons.append(f"unbounds its committed report threshold `{key}` (was {_num(limit)})")
        elif _looser(key, limit, current):
            reasons.append(f"loosens its committed report threshold `{key}` from {_num(limit)} to {_num(current)}")
    return reasons


def _identical(a: Any, b: Any) -> bool:
    """Structural equality that never equates values of different types (``True`` vs ``1``, ``1`` vs ``1.0``)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_identical(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_identical, a, b))
    return bool(a == b)


def _report_reasons(base_hook: Mapping[str, Any], live_hook: Mapping[str, Any]) -> list[str]:
    if "report" not in live_hook:
        return ["removes its committed `report`"]
    (base_state, base), (live_state, live) = _comparable(base_hook), _comparable(live_hook)
    if base_state == _INVALID:
        return [] if _identical(live_hook.get("report"), base) else ["changes its committed (invalid) `report`"]
    if live_state == _INVALID:
        return ["replaces its committed `report` with an invalid one"]
    reasons = [f"changes its committed report `{key}` from {base[key]!r} to {live[key]!r}"
               for key in ("parser", "path") if live[key] != base[key]]
    return reasons or _threshold_loosening(base["thresholds"], live["thresholds"])


def _by_name(hooks: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for hook in hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, Mapping) else ""
        if name:
            out.setdefault(name, hook)
    return out


def report_loosening(base_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> list[dict[str, Any]]:
    """``[{name, reason}]``: every way a live hook (matched by name) weakens the ``report`` of the committed hook:
    removing it, changing its ``parser`` or ``path``, replacing it with an invalid one, or raising / unbounding a
    ``max_*`` or lowering / unbounding a ``min_*`` effective threshold (parser defaults filled on both sides).
    Adding a ``report`` or tightening a threshold is no finding; a removed hook is reported elsewhere."""
    live = _by_name(live_hooks)
    out: list[dict[str, Any]] = []
    for name, hook in _by_name(base_hooks).items():
        current = live.get(name)
        if "report" in hook and current is not None:
            out.extend({"name": name, "reason": why} for why in _report_reasons(hook, current))
    return out


def report_failure(config: ReportConfig, error_code: str, error: str) -> dict[str, Any]:
    """The ``ok: false`` report result of a report that could not be evaluated (``error_code`` in
    `REPORT_ERROR_CODES`)."""
    return {"parser": config.parser, "path": config.path, "ok": False, "error_code": error_code, "metrics": {},
            "thresholds": dict(sorted(config.thresholds.items())), "violations": [], "errors": [error],
            "finding_count": 0, "findings": []}


# --- thin host-only shell ---------------------------------------------------------------------------------------


def _open_parent(root: Path, rel: str) -> tuple[int, str]:
    """``(descriptor of rel's parent, leaf name)``: every directory from the real ``root`` down is opened relative to
    its parent with ``O_DIRECTORY | O_NOFOLLOW``, so a symlinked or non-directory component raises `OSError`."""
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory or os.open not in os.supports_dir_fd:
        raise OSError("this platform cannot open a path without following symlinks")
    flags = os.O_RDONLY | directory | nofollow
    *parents, leaf = rel.split("/")
    fd = os.open(os.path.realpath(root), flags)
    try:
        for comp in parents:
            child = os.open(comp, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd, leaf


def check_preexisting_report(root: Path, config: ReportConfig) -> Optional[dict[str, Any]]:
    """Before the hook command runs: ``None`` when nothing exists at the report path, else the failed report the hook
    gets instead of running (``stale`` for any entry already there, left untouched; ``unreadable`` when a parent is
    a symlink, not a directory or cannot be opened)."""
    try:
        fd, leaf = _open_parent(root, config.path)
    except FileNotFoundError:
        return None
    except OSError:
        return report_failure(config, "unreadable", f"a parent directory of {config.path} is a symlink, not a "
                                                    "directory or unreadable; the hook command was not run")
    try:
        os.stat(leaf, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        return report_failure(config, "unreadable", f"{config.path} cannot be inspected; the hook command was not run")
    finally:
        os.close(fd)
    return report_failure(config, "stale", f"{config.path} already existed before the hook started (it was left in "
                                           "place and the hook command was not run); remove it and re-run")


def _read_report(root: Path, rel: str, limit: int) -> bytes:
    """At most ``limit`` bytes of the regular file ``rel`` (`_open_parent`, leaf opened ``O_NOFOLLOW``)."""
    fd, leaf = _open_parent(root, rel)
    try:
        file_fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError(f"{rel} is not a regular file")
        return fh.read(limit)


def _remove_created_report(root: Path, rel: str) -> None:
    """Unlink ``rel`` when it is a regular file or a symlink (``unlinkat`` removes the link entry itself, never its
    target; a directory is never removed). Only reached when `check_preexisting_report` found nothing there, so the
    hook created it; best effort: an entry left behind fails the next run as ``stale``."""
    with contextlib.suppress(OSError):
        fd, leaf = _open_parent(root, rel)
        try:
            mode = os.stat(leaf, dir_fd=fd, follow_symlinks=False).st_mode
            if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                os.unlink(leaf, dir_fd=fd)
        finally:
            os.close(fd)


def _evaluate_created_report(root: Path, config: ReportConfig, timed_out: bool) -> dict[str, Any]:
    if timed_out:
        return report_failure(config, "not_run", "the hook command timed out, so its report was not parsed")
    parser = REPORT_PARSER_REGISTRY.get(config.parser)
    try:
        data = _read_report(root, config.path, parser.max_bytes + 1)
    except FileNotFoundError:
        return report_failure(config, "missing", f"the hook did not write {config.path}")
    except OSError:
        return report_failure(config, "unreadable", f"{config.path} is a symlink, not a regular file, below a "
                                                    "symlinked directory or unreadable")
    if len(data) > parser.max_bytes:
        return report_failure(config, "too_large", f"{config.path} exceeds {parser.max_bytes} bytes")
    try:
        summary = parser.parse(data)
    except ValueError as exc:  # `ports.ReportParseError` (a ValueError) or an invalid `ReportSummary`
        return report_failure(config, "invalid", report_text(f"{config.path} is not a valid {config.parser} report: "
                                                             f"{exc}"))
    if not isinstance(summary, ReportSummary):
        return report_failure(config, "invalid", f"the {config.parser} parser returned no report summary")
    evaluation = evaluate_report(config, summary)
    return {"parser": config.parser, "path": config.path, "ok": evaluation.pop("ok"), "error_code": None,
            "metrics": evaluation["metrics"], "thresholds": evaluation["thresholds"],
            "violations": evaluation["violations"], "errors": [], "finding_count": evaluation["finding_count"],
            "findings": evaluation["findings"]}


def gate_report(root: Path, config: ReportConfig, *, timed_out: bool) -> dict[str, Any]:
    """After the hook command ran (on the host checkout, never inside a runner session): the report result of the
    file the hook created at ``config.path`` (``not_run`` when the command ``timed_out``; ``missing`` /
    ``unreadable`` / ``too_large`` / ``invalid`` when it cannot be evaluated), then that entry is removed when it is a
    regular file or a symlink (never following it). `check_preexisting_report` must have found nothing there before the command ran."""
    try:
        return _evaluate_created_report(Path(root), config, timed_out)
    finally:
        _remove_created_report(Path(root), config.path)
