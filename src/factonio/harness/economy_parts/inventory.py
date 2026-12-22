"""Verification inventory (pure): the checks a checkout already declares, as obligations an owner can adopt.

Rows use the policy's own obligation fields, so they can be copied into ``policy.obligations``. Commands, scripts,
conditions and expressions are never reported, and what cannot be resolved is a gap, never an exemption.
"""

from __future__ import annotations

import itertools
import re
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from .records import WITHHELD, opaque as _alias, public_name

MAX_SHARDS = 64
_EVENT_SCOPES = {"pull_request": "pr", "pull_request_target": "pr", "merge_group": "pr", "push": "push",
                 "release": "release"}
_EVENT_RE = re.compile(r"[a-z][a-z_]{0,39}")
_FILTERS = ("paths", "paths-ignore", "branches", "branches-ignore", "tags", "tags-ignore", "types")
_ALWAYS = frozenset({"always()", "success()", "true"})
_GITLAB_WORK = ("script", "run", "trigger", "extends")
_GITLAB_CONDITIONS = ("rules", "only", "except", "when", "extends")
_GITLAB_RULE_CONDITIONS = ("if", "changes", "exists")

_TEXT = {
    "no_checks_found": "no declared check was found; a command can be supplied explicitly",
    "harness_unreadable": "the Harness declaration could not be read",
    "workflow_unreadable": "a CI file could not be parsed within bounds, or no YAML parser is available",
    "workflow_scan_partial": "only part of the CI files was read",
    "required_unknown": "the CI file does not say whether this check is required",
    "scope_unresolved": "the scope of this trigger is not resolvable from the file",
    "condition_unresolved": "it runs under a condition that was not evaluated",
    "step_failure_ignored": "one of its steps may fail without failing it, so its pass does not show that every step passed",
    "matrix_unresolved": "its matrix is not a bounded static list",
    "reusable_workflow": "it calls another workflow whose jobs are not listed here",
    "external_include": "the file includes configuration that was not followed",
    "name_withheld": "its name is not shown, so it cannot be matched to evidence yet",
}


class Discovery(NamedTuple):
    rows: list[dict[str, Any]]
    gaps: list[dict[str, Any]]


def gap(code: str, obligation: Optional[str] = None) -> dict[str, Any]:
    return {"code": code, "obligation": obligation,
            "message": f"{obligation}: {_TEXT[code]}." if obligation else f"{_TEXT[code]}."}


def _row(row_id: str, source: str, job: str, **fields: Any) -> dict[str, Any]:
    return {"id": row_id, "source": source, "trigger": None, "stage": fields.get("scope"), "scope": None,
            "required": None, "level": "job", "job": job, **fields}


def harness_inventory(hooks: Iterable[Any]) -> Discovery:
    """One handoff command per declared Harness hook; an optional hook is the owner's own exemption."""
    rows, gaps = [], []
    for hook in (h for h in hooks if isinstance(h, Mapping)):
        name = public_name(hook.get("name"))
        row_id = f"harness:{name or _alias('hook', hook.get('name'))}"
        rows.append(_row(row_id, "harness", name or WITHHELD, trigger="mechanical_verification", scope="handoff",
                         required=hook.get("optional") is not True, level="command"))
        if name is None:
            gaps.append(gap("name_withheld", row_id))
    return Discovery(rows, gaps)


def command_inventory(kinds: Iterable[tuple[str, str]], required: Optional[bool] = None) -> Discovery:
    """Command-only checks: ``(kind, command)`` pairs named by kind and an opaque digest, never by their body or
    position, so a name follows its command and one listed twice is one check."""
    rows, gaps = [], []
    for name in dict.fromkeys(_alias(kind, command.strip()) for kind, command in kinds):
        rows.append(_row(f"command:{name}", "command", name, trigger="manual", scope="handoff", required=required,
                         level="command"))
        if required is None:
            gaps.append(gap("required_unknown", f"command:{name}"))
    return Discovery(rows, gaps)


def _events(doc: Mapping[Any, Any]) -> list[tuple[str, bool]]:
    """``(event, filtered)`` pairs of a workflow's ``on`` (YAML 1.1 loaders read that key as ``True``)."""
    on = doc.get("on", doc.get(True))
    named = {on: None} if isinstance(on, str) else dict.fromkeys(on) if _is_texts(on) else on
    if not isinstance(named, Mapping):
        return []
    return [(event, isinstance(config, Mapping) and any(key in config for key in _FILTERS))
            for event, config in named.items() if isinstance(event, str) and _EVENT_RE.fullmatch(event)]


def _is_texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _axis(value: Any) -> Optional[list[str]]:
    """A static matrix axis as text, else ``None`` (an expression, a nested value or an unshowable one)."""
    if not isinstance(value, list) or not value or not all(isinstance(v, (str, int, float)) for v in value):
        return None
    shown = [public_name(str(v).lower() if isinstance(v, bool) else str(v)) for v in value]
    return None if None in shown else [v for v in shown if v is not None]


def _matrix(matrix: Any) -> Optional[list[Optional[str]]]:
    """Every static ``axis=value`` combination, axes by name so their order in the file never renames a shard;
    ``[None]`` without a matrix, ``None`` when not statically bounded."""
    if matrix is None:
        return [None]
    if not isinstance(matrix, Mapping) or not matrix or "include" in matrix or "exclude" in matrix:
        return None
    axes = [(public_name(key), _axis(values)) for key, values in sorted(matrix.items(), key=lambda axis: str(axis[0]))]
    size = 1
    for name, values in axes:
        if name is None or values is None:
            return None
        size *= len(values)
        if size > MAX_SHARDS:
            return None
    names = [str(name) for name, _ in axes]
    combos = itertools.product(*(values or [] for _, values in axes))
    return [",".join(f"{n}={v}" for n, v in zip(names, combo, strict=True)) for combo in combos]


def _step_codes(steps: Any) -> list[str]:
    """Why the job can pass without a pass of every step: one runs under a condition other than one that always holds, or
    its failure is, or may be, ignored."""
    listed = [step for step in steps if isinstance(step, Mapping)] if isinstance(steps, list) else []
    conditional = any("if" in step and _plain(step["if"]) not in _ALWAYS for step in listed)
    ignored = any(step.get("continue-on-error") is not None and _plain(step["continue-on-error"]) != "false" for step in listed)
    return [code for bad, code in ((conditional, "condition_unresolved"), (ignored, "step_failure_ignored")) if bad]


def _plain(value: Any) -> str:
    return str(value).lower().strip("${} ")


def _github_codes(job: Mapping[Any, Any], filtered: bool, shards: Any, scope: Optional[str]) -> list[str]:
    checks = ((scope is None, "scope_unresolved"), (filtered or "if" in job, "condition_unresolved"),
              (shards is None, "matrix_unresolved"), ("uses" in job, "reusable_workflow"),
              (job.get("continue-on-error") is not True, "required_unknown"))
    return list(dict.fromkeys([*(code for bad, code in checks if bad), *_step_codes(job.get("steps"))]))


def _emit(out: Discovery, row: dict[str, Any], codes: Iterable[str]) -> None:
    found = list(codes)
    if "condition_unresolved" in found:
        row["condition"] = "unresolved"
    out.rows.append(row)
    out.gaps.extend(gap(code, row["id"]) for code in found)


def _emit_shards(out: Discovery, shards: Optional[Iterable[Optional[str]]], codes: Iterable[str], *, source: str,
                 alias: str, event: Optional[str], **fields: Any) -> None:
    """One row per shard of a CI job, or one for a job whose shards are not resolved."""
    found = list(codes)
    for shard in shards or [None]:
        row_id = f"ci:{source}:{alias}{f'[{shard}]' if shard else ''}:{event or 'unknown'}"
        _emit(out, _row(row_id, "ci", trigger=event, **fields, **({"shard": shard} if shard else {})), found)


def github_inventory(workflow: str, doc: Optional[Mapping[Any, Any]]) -> Discovery:
    """One obligation per job, static matrix combination and triggering event of a GitHub Actions workflow."""
    jobs = doc.get("jobs") if doc is not None else None
    if doc is None or not isinstance(jobs, Mapping):
        return Discovery([], [gap("workflow_unreadable")])
    out, label = Discovery([], []), public_name(workflow)
    events: list[tuple[Optional[str], bool]] = [*_events(doc)] or [(None, False)]
    for (key, job), (event, filtered) in itertools.product(jobs.items(), events):
        if not isinstance(job, Mapping):
            continue
        name = public_name(key)
        strategy = job.get("strategy")
        shards = _matrix(strategy.get("matrix") if isinstance(strategy, Mapping) else strategy)
        scope = _EVENT_SCOPES.get(event or "")
        codes = [*_github_codes(job, filtered, shards, scope), *([] if name and label else ["name_withheld"])]
        _emit_shards(out, shards, codes, source=label or _alias("workflow", workflow), alias=name or _alias("job", key), event=event,
                     job=name or WITHHELD, workflow=label or WITHHELD, scope=scope,
                     required=False if job.get("continue-on-error") is True else None)
    return out


def _parallel(value: Any) -> Optional[list[Optional[str]]]:
    if value is None:
        return [None]
    return [f"{i}/{value}" for i in range(1, value + 1)] if type(value) is int and 0 < value <= MAX_SHARDS else None


def _always_runs(workflow: Any) -> bool:
    """Does a GitLab pipeline start whatever happened? Only when no rule restricts it, or one without any condition is
    reached before every rule that could keep it from starting."""
    if workflow is None:
        return True
    rules = workflow.get("rules", True) if isinstance(workflow, Mapping) else None
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, Mapping) or rule.get("when", "always") != "always":
            return False
        if not any(key in rule for key in _GITLAB_RULE_CONDITIONS):
            return True
    return rules is True and not any(key in workflow for key in _GITLAB_CONDITIONS)


def gitlab_inventory(doc: Optional[Mapping[Any, Any]]) -> Discovery:
    """One obligation per visible job and parallel index of a simple ``.gitlab-ci.yml``."""
    if doc is None:
        return Discovery([], [gap("workflow_unreadable")])
    out = Discovery([], [gap("external_include")] if "include" in doc else [])
    conditional = not _always_runs(doc.get("workflow"))
    for key, job in doc.items():
        if not isinstance(job, Mapping) or str(key).startswith(".") or not any(k in job for k in _GITLAB_WORK):
            continue
        name, shards = public_name(key), _parallel(job.get("parallel"))
        advisory = job.get("allow_failure") is True
        checks = ((conditional or any(k in job for k in _GITLAB_CONDITIONS), "condition_unresolved"),
                  (shards is None, "matrix_unresolved"), ("trigger" in job, "reusable_workflow"),
                  (not advisory, "required_unknown"), (name is None, "name_withheld"))
        codes = ["scope_unresolved", *(code for bad, code in checks if bad)]
        stage = None if job.get("stage") is None else public_name(job["stage"]) or WITHHELD
        _emit_shards(out, shards, codes, source="gitlab", alias=name or _alias("job", key), event="pipeline",
                     job=name or WITHHELD, workflow="gitlab", stage=stage, required=False if advisory else None)
    return out


def summarize(parts: Iterable[Discovery]) -> dict[str, Any]:
    """The public discovery document: a preview only, with nothing adopted, written or run."""
    found = list(parts)
    rows = sorted((row for part in found for row in part.rows), key=lambda row: row["id"])
    gaps = [g for part in found for g in part.gaps] + ([] if rows else [gap("no_checks_found")])
    gaps.sort(key=lambda g: (g["obligation"] or "", g["code"]))
    action = ("Review the rows, settle every gap, copy the owed ones into policy.obligations of a v1 input with a "
              "version, and supply observed results beside them; see docs/examples/economy." if rows else
              "Name an existing check with --command, or declare one in CI or the Harness, then discover again.")
    return {"schema_version": 1, "report_only": True, "inventory": rows, "gaps": gaps, "next_action": action}
