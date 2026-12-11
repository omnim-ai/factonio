"""Stdlib-only formal contracts: the JSONL boundary trace, trace config and Quint replay generation, the formal
drift classifier, fast-path changed-file scoping and the Mechanical Verification field helpers."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Mapping, Optional, Sequence


# ---------------------------------------------------------------------------
# Polyglot JSONL boundary trace contract
# ---------------------------------------------------------------------------

TRACE_SCHEMA_VERSION = 1
TRACE_REQUIRED_KEYS: tuple[str, ...] = ("seq", "event", "state")
TRACE_RECORD_KEYS: frozenset[str] = frozenset({"seq", "event", "state", "args", "trace_id", "ts"})
TRACE_MAX_RECORDS = 2000
TRACE_MAX_LINE_BYTES = 65536
DEFAULT_TRACE_ID = "default"
DEFAULT_MAX_SAMPLES = 500
DEFAULT_MAX_STEPS = 8
DEFAULT_SEED = 42

TRACE_CONFIG_KEYS: frozenset[str] = frozenset({
    "schema_version", "spec_path", "module", "invariants", "stutter_action", "state_vars", "set_vars",
    "event_actions", "max_samples", "max_steps", "seed",
})
_TRACE_CONFIG_REQUIRED: tuple[str, ...] = (
    "schema_version", "spec_path", "module", "invariants", "stutter_action", "state_vars", "event_actions",
)

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}", re.ASCII)
_TRACE_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}", re.ASCII)
QUINT_RESERVED: frozenset[str] = frozenset({
    "module", "import", "export", "from", "as", "const", "var", "val", "def", "pure", "action", "run", "temporal",
    "nondet", "assume", "type", "if", "else", "and", "or", "not", "all", "any", "implies", "iff", "true", "false",
    "match", "Set", "List", "Map", "Bool", "Int", "Nat", "Rec", "Tup", "str", "int", "bool",
})
_GLOB_CHARS = frozenset("*?[]{}")
_MAX_VALUE_DEPTH = 8


def has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0 or ch in "\u2028\u2029" for ch in text)


def is_identifier(value: Any) -> bool:
    """A strict Quint-safe identifier (ASCII, <= 64 chars, not a reserved word)."""
    return isinstance(value, str) and bool(_IDENT_RE.fullmatch(value)) and value not in QUINT_RESERVED


def check_value(value: Any, label: str, depth: int = 0) -> None:
    """Fail closed on control characters, non-finite floats, non-string keys and over-deep nesting."""
    if depth > _MAX_VALUE_DEPTH:
        raise ValueError(f"{label}: value nests deeper than {_MAX_VALUE_DEPTH} levels")
    if isinstance(value, str) and has_control_chars(value):
        raise ValueError(f"{label}: string contains control characters")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{label}: non-finite number")
    if isinstance(value, list):
        for idx, item in enumerate(value):
            check_value(item, f"{label}[{idx}]", depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            check_value(key, f"{label} key", depth + 1)
            check_value(item, f"{label}.{key}", depth + 1)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name}")


def _load_line(line: str, lineno: int) -> dict[str, Any]:
    if len(line.encode("utf-8")) > TRACE_MAX_LINE_BYTES:
        raise ValueError(f"line {lineno}: exceeds {TRACE_MAX_LINE_BYTES} bytes")
    try:
        obj = json.loads(line, parse_constant=_reject_constant)
    except ValueError as exc:
        raise ValueError(f"line {lineno}: invalid JSON ({exc})") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"line {lineno}: each trace line must be a JSON object")
    check_value(obj, f"line {lineno}")
    return obj


def _identifier_map(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    bad = sorted(str(k) for k in value if not is_identifier(k))
    if bad:
        raise ValueError(f"{label} has unsafe identifier key(s) {bad!r}")
    return dict(value)


def _record_keys(obj: Mapping[str, Any], lineno: int) -> None:
    unknown = sorted(str(k) for k in obj if k not in TRACE_RECORD_KEYS)
    if unknown:
        raise ValueError(f"line {lineno}: unknown key(s) {unknown!r}")
    missing = [k for k in TRACE_REQUIRED_KEYS if k not in obj]
    if missing:
        raise ValueError(f"line {lineno}: missing required key(s) {missing!r}")


def _record_event(obj: Mapping[str, Any], lineno: int,
                  allowed_events: Optional[Mapping[str, Sequence[str]]]) -> tuple[str, dict[str, Any]]:
    event = obj["event"]
    if not is_identifier(event):
        raise ValueError(f"line {lineno}: unsafe event identifier {event!r}")
    args = _identifier_map(obj.get("args", {}), f"line {lineno}: args")
    if allowed_events is None:
        return event, args
    if event not in allowed_events:
        raise ValueError(f"line {lineno}: unknown event {event!r}")
    if set(args) != set(allowed_events[event]):
        raise ValueError(f"line {lineno}: event {event!r} args {sorted(args)!r} != declared "
                         f"{sorted(allowed_events[event])!r}")
    return event, args


def _record_state(obj: Mapping[str, Any], lineno: int, state_vars: Optional[Sequence[str]]) -> dict[str, Any]:
    state = _identifier_map(obj["state"], f"line {lineno}: state")
    if state_vars is not None:
        unknown = sorted(k for k in state if k not in state_vars)
        if unknown:
            raise ValueError(f"line {lineno}: unknown state key(s) {unknown!r}")
    return state


def _record_meta(obj: Mapping[str, Any], lineno: int) -> tuple[int, str]:
    seq = obj["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError(f"line {lineno}: seq must be an integer >= 1; got {seq!r}")
    trace_id = obj.get("trace_id", DEFAULT_TRACE_ID)
    if not isinstance(trace_id, str) or not _TRACE_ID_RE.fullmatch(trace_id):
        raise ValueError(f"line {lineno}: unsafe trace_id {trace_id!r}")
    ts = obj.get("ts")
    if ts is not None and (not isinstance(ts, str) or len(ts) > 64):
        raise ValueError(f"line {lineno}: ts must be a string of <= 64 characters")
    return seq, trace_id


def _validate_record(obj: Mapping[str, Any], lineno: int, allowed_events: Optional[Mapping[str, Sequence[str]]],
                     state_vars: Optional[Sequence[str]]) -> dict[str, Any]:
    _record_keys(obj, lineno)
    seq, trace_id = _record_meta(obj, lineno)
    event, args = _record_event(obj, lineno, allowed_events)
    record = {"seq": seq, "trace_id": trace_id, "event": event, "args": args,
              "state": _record_state(obj, lineno, state_vars)}
    if "ts" in obj:
        record["ts"] = obj["ts"]
    return record


def parse_and_validate_trace(raw_jsonl: str, *, allowed_events: Optional[Mapping[str, Sequence[str]]] = None,
                             state_vars: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """Strict schema-v1 JSONL boundary trace; ``ValueError`` on the first violation (fail closed).

    Each non-blank line is ``{"seq", "event", "state", "args"?, "trace_id"?, "ts"?}``; ``seq`` runs 1, 2, 3, ...
    per ``trace_id``. ``allowed_events`` (event -> arg names) and ``state_vars`` pin events, args and state keys.
    """
    if not isinstance(raw_jsonl, str):
        raise ValueError("trace must be a string of JSONL text")
    lines = [(n, line) for n, line in enumerate(raw_jsonl.splitlines(), 1) if line.strip()]
    if not lines:
        raise ValueError("trace is empty")
    if len(lines) > TRACE_MAX_RECORDS:
        raise ValueError(f"trace has {len(lines)} records; the limit is {TRACE_MAX_RECORDS}")
    traces: dict[str, list[dict[str, Any]]] = {}
    for lineno, line in lines:
        record = _validate_record(_load_line(line, lineno), lineno, allowed_events, state_vars)
        bucket = traces.setdefault(record["trace_id"], [])
        if record["seq"] != len(bucket) + 1:
            raise ValueError(f"line {lineno}: trace {record['trace_id']!r} seq {record['seq']} is out of order "
                             f"(expected {len(bucket) + 1})")
        bucket.append(record)
    return {"schema_version": TRACE_SCHEMA_VERSION, "trace_count": len(traces), "record_count": len(lines),
            "traces": traces}


# ---------------------------------------------------------------------------
# Declarative trace config
# ---------------------------------------------------------------------------


def canonical_qnt_path(value: Any, label: str) -> str:
    """A canonical repo-relative POSIX ``.qnt`` file path (no padding, globs, ``.``/``..``/empty segments)."""
    if not isinstance(value, str) or not value.endswith(".qnt") or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"{label} must be a repo-relative `.qnt` file path; got {value!r}")
    bad_char = any(ch.isspace() or ch == "\\" or ch in _GLOB_CHARS or has_control_chars(ch) for ch in value)
    bad_segment = any(seg in ("", ".", "..") for seg in value.split("/"))
    if bad_char or bad_segment:
        raise ValueError(f"{label} must be canonical (no whitespace, backslashes, globs, empty, '.' or '..' "
                         f"segments); got {value!r}")
    if not is_identifier(value.rsplit("/", 1)[-1][: -len(".qnt")]):
        raise ValueError(f"{label} file stem must be a Quint identifier; got {value!r}")
    return value


def _identifier_list(value: Any, label: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(f"{label} must be a {'' if allow_empty else 'non-empty '}list of identifiers")
    bad = [v for v in value if not is_identifier(v)]
    if bad or len(set(value)) != len(value):
        raise ValueError(f"{label} must hold unique Quint identifiers; got {value!r}")
    return list(value)


def _event_actions(value: Any) -> dict[str, list[str]]:
    if not isinstance(value, dict) or "init" not in value:
        raise ValueError("event_actions must be an object mapping events to arg-name lists and include `init`")
    out = {}
    for event, args in value.items():
        if not is_identifier(event):
            raise ValueError(f"event_actions has unsafe event identifier {event!r}")
        out[event] = _identifier_list(args, f"event_actions.{event}", allow_empty=True)
    if out["init"]:
        raise ValueError("event_actions.init must take no args")
    return out


def _bound(raw: Mapping[str, Any], key: str, default: int, minimum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}; got {value!r}")
    return value


def _config_shape(raw: Any) -> None:
    if not isinstance(raw, dict):
        raise ValueError("trace config must be a JSON object")
    unknown = sorted(str(k) for k in raw if k not in TRACE_CONFIG_KEYS)
    missing = [k for k in _TRACE_CONFIG_REQUIRED if k not in raw]
    if unknown or missing:
        raise ValueError(f"trace config unknown key(s) {unknown!r}, missing key(s) {missing!r}")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != TRACE_SCHEMA_VERSION:
        raise ValueError(f"trace config schema_version must be {TRACE_SCHEMA_VERSION}")


def validate_trace_config(raw: Any) -> dict[str, Any]:
    """Normalize the declarative trace config; ``ValueError`` on any malformed, unsafe or unknown field."""
    _config_shape(raw)
    for key in ("module", "stutter_action"):
        if not is_identifier(raw[key]):
            raise ValueError(f"{key} must be a Quint identifier; got {raw[key]!r}")
    state_vars = _identifier_list(raw["state_vars"], "state_vars")
    set_vars = _identifier_list(raw.get("set_vars", []), "set_vars", allow_empty=True)
    if not set(set_vars) <= set(state_vars):
        raise ValueError(f"set_vars {sorted(set(set_vars) - set(state_vars))!r} are not state_vars")
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "spec_path": canonical_qnt_path(raw["spec_path"], "spec_path"),
        "module": raw["module"],
        "invariants": _identifier_list(raw["invariants"], "invariants"),
        "stutter_action": raw["stutter_action"],
        "state_vars": state_vars,
        "set_vars": set_vars,
        "event_actions": _event_actions(raw["event_actions"]),
        "max_samples": _bound(raw, "max_samples", DEFAULT_MAX_SAMPLES, 1),
        "max_steps": _bound(raw, "max_steps", DEFAULT_MAX_STEPS, 1),
        "seed": _bound(raw, "seed", DEFAULT_SEED, 0),
    }


# ---------------------------------------------------------------------------
# Quint literals, replay module and argv
# ---------------------------------------------------------------------------


def _scalar_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        if has_control_chars(value) or '"' in value or "\\" in value:
            raise ValueError(f"string {value!r} cannot be a Quint literal (quotes, backslashes, control chars)")
        return f'"{value}"'
    raise ValueError(f"unsupported Quint literal value {value!r} (bool, int, str or a list of them only)")


def quint_literal(value: Any, *, as_set: bool = False) -> str:
    """The Quint literal for a bool / int / clean str, or a homogeneous primitive list (``Set(..)`` if ``as_set``)."""
    if not isinstance(value, list):
        if as_set:
            raise ValueError(f"set value must be a JSON list; got {value!r}")
        return _scalar_literal(value)
    if len({type(item) for item in value}) > 1:
        raise ValueError(f"list {value!r} mixes element types")
    items = [_scalar_literal(item) for item in value]
    if as_set:
        return f"Set({', '.join(sorted(set(items)))})"
    return f"List({', '.join(items)})"


def _state_block(record: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    asserts = [f"assert({var} == {quint_literal(record['state'][var], as_set=var in config['set_vars'])})"
               for var in config["state_vars"] if var in record["state"]]
    unknown = sorted(k for k in record["state"] if k not in config["state_vars"])
    if unknown:
        raise ValueError(f"trace state key(s) {unknown!r} are not config state_vars")
    asserts += [f"assert({inv})" for inv in config["invariants"]]
    return "all { " + ", ".join([*asserts, config["stutter_action"]]) + " }"


def _action_call(record: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    event = record["event"]
    declared = config["event_actions"].get(event)
    if event == "init" or declared is None:
        raise ValueError(f"trace event {event!r} is not a declared non-init event_actions transition")
    if set(record["args"]) != set(declared):
        raise ValueError(f"trace event {event!r} args {sorted(record['args'])!r} != declared {sorted(declared)!r}")
    if not declared:
        return event
    return f"{event}({', '.join(quint_literal(record['args'][name]) for name in declared)})"


def _replay_run(idx: int, trace_id: str, records: Sequence[Mapping[str, Any]], config: Mapping[str, Any]) -> str:
    if not records or records[0]["event"] != "init":
        raise ValueError(f"trace {trace_id!r} must start with the `init` event")
    steps = [f".then({_state_block(records[0], config)})"]
    for record in records[1:]:
        steps.append(f".then({_action_call(record, config)})")
        steps.append(f".then({_state_block(record, config)})")
    body = "\n      ".join(steps)
    return f"  // trace_id: {trace_id}\n  run trace_{idx}_Test = init\n      {body}"


def generate_quint_trace_replay(parsed_trace: Mapping[str, Any], config: Mapping[str, Any], *,
                                replay_module: str = "_factonio_trace_replay") -> str:
    """A Quint module replaying every parsed trace against ``config``'s spec: one ``run trace_<i>_Test`` each,
    asserting every recorded state variable and every invariant after ``init`` and after each transition."""
    cfg = validate_trace_config(dict(config))
    if not isinstance(replay_module, str) or not _IDENT_RE.fullmatch(replay_module):
        raise ValueError(f"replay_module must be a Quint identifier; got {replay_module!r}")
    traces = parsed_trace.get("traces") if isinstance(parsed_trace, Mapping) else None
    if not isinstance(traces, Mapping) or not traces:
        raise ValueError("parsed_trace must carry at least one trace")
    stem = cfg["spec_path"].rsplit("/", 1)[-1][: -len(".qnt")]
    runs = [_replay_run(idx, str(tid), records, cfg) for idx, (tid, records) in enumerate(traces.items(), 1)]
    header = (f"// Generated by factonio formal_verification (trace schema v{TRACE_SCHEMA_VERSION}); do not edit.\n"
              f"module {replay_module} {{\n  import {cfg['module']}.* from \"./{stem}\"\n\n")
    return header + "\n\n".join(runs) + "\n}\n"


# ---------------------------------------------------------------------------
# Formal drift maintenance classifier
# ---------------------------------------------------------------------------

FORMAL_DRIFT_CLASSES: tuple[str, ...] = ("no_effect", "model_drifted", "intentional_promise_change", "bug_candidate")
_DRIFT_ITEM_KEYS = frozenset({"file", "classification", "summary", "evidence", "replayed_against_code"})


def nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _drift_item(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"changes[{idx}] must be an object")
    unknown = sorted(str(k) for k in raw if k not in _DRIFT_ITEM_KEYS)
    if unknown:
        raise ValueError(f"changes[{idx}] has unknown key(s) {unknown!r}")
    if not nonempty_str(raw.get("file")) or not nonempty_str(raw.get("summary")):
        raise ValueError(f"changes[{idx}] needs a non-empty `file` and `summary`")
    if raw.get("classification") not in FORMAL_DRIFT_CLASSES:
        raise ValueError(f"changes[{idx}].classification must be one of {', '.join(FORMAL_DRIFT_CLASSES)}")
    evidence = raw.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        raise ValueError(f"changes[{idx}].evidence must be a string")
    if raw["classification"] == "intentional_promise_change" and not nonempty_str(evidence):
        raise ValueError(f"changes[{idx}]: `intentional_promise_change` requires non-empty `evidence`")
    replayed = raw.get("replayed_against_code", False)
    if not isinstance(replayed, bool):
        raise ValueError(f"changes[{idx}].replayed_against_code must be a boolean")
    return {"file": raw["file"].strip(), "classification": raw["classification"], "summary": raw["summary"].strip(),
            "evidence": (evidence or "").strip(), "replayed_against_code": replayed}


def _drift_blocking_reasons(bugs: Sequence[Mapping[str, Any]], unreplayed: Sequence[str], update_required: bool,
                            flags: Mapping[str, bool]) -> list[str]:
    reasons: list[str] = []
    if bugs:
        reasons.append(f"{len(bugs)} bug_candidate item(s): report them as product bugs, separate from model drift")
    if unreplayed:
        reasons.append("replay bug candidate(s) against live code before calling them product bugs: "
                       + ", ".join(unreplayed))
    if update_required and flags["model_updated_from_code"] is not True:
        reasons.append("model drift found: update the model from code before rerunning the model check")
    for key, why in (("model_check_passed", "the model check has not passed"),
                     ("reproved_mutation_ok", "the broken-variant mutation_proof has not been re-proven to fail"),
                     ("trace_validation_passed", "trace validation against real code has not passed")):
        if flags[key] is not True:
            reasons.append(why)
    return reasons


def classify_formal_drift(changes: Sequence[Mapping[str, Any]], *, model_updated_from_code: bool = False,
                          model_check_passed: bool = False, reproved_mutation_ok: bool = False,
                          trace_validation_passed: bool = True) -> dict[str, Any]:
    """Fail-closed formal drift maintenance pass over covered-file diffs.

    Model drift (`model_drifted`, `intentional_promise_change`) is reported separately from product bugs
    (`bug_candidate`, confirmed only once replayed against live code). ``can_advance_sync_commit`` is True only
    with zero bug candidates, the model updated from code when drift was found, and every proof passing.
    """
    if isinstance(changes, (str, bytes, Mapping)) or not isinstance(changes, Sequence):
        raise ValueError("changes must be a list of drift items")
    items = [_drift_item(raw, idx) for idx, raw in enumerate(changes)]
    drift = [i for i in items if i["classification"] in ("model_drifted", "intentional_promise_change")]
    bugs = [{**i, "confirmed_product_bug": i["replayed_against_code"]} for i in items
            if i["classification"] == "bug_candidate"]
    unreplayed = [b["file"] for b in bugs if not b["confirmed_product_bug"]]
    flags = {"model_updated_from_code": model_updated_from_code, "model_check_passed": model_check_passed,
             "reproved_mutation_ok": reproved_mutation_ok, "trace_validation_passed": trace_validation_passed}
    reasons = _drift_blocking_reasons(bugs, unreplayed, bool(drift), flags)
    return {
        "counts": {cls: sum(1 for i in items if i["classification"] == cls) for cls in FORMAL_DRIFT_CLASSES},
        "model_drift_items": drift,
        "bug_candidate_items": bugs,
        "unreplayed_bug_candidates": unreplayed,
        "model_update_required": bool(drift),
        "can_advance_sync_commit": not reasons,
        "blocking_reasons": reasons,
    }


# ---------------------------------------------------------------------------
# Earned fast path & fail-closed escalation
# ---------------------------------------------------------------------------

VERIFICATION_MODES: tuple[str, ...] = ("fast_path", "full")
FAST_PATH_RUNG_KINDS: frozenset[str] = frozenset({"property_test", "mutation", "formal_spec"})
HIGH_RISK_PATTERNS: dict[str, tuple[str, ...]] = {
    "harness": (".factonio/**",),
    "dependencies_workflows": (
        ".github/**", "pyproject.toml", "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
        "uv.lock", "poetry.lock", "Pipfile.lock", "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "plugin.yaml",
        "requirements*.txt", "Dockerfile*", "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
        "settings.gradle.kts", "gradle.lockfile", "gradle/libs.versions.toml", "gradle/wrapper/gradle-wrapper.properties",
    ),
    "db_schema": (
        "migrations/**", "sql/**", "prisma/**", "alembic/**", "supabase/**", "*.sql", "**/*schema*",
        "**/*migration*", "store_*.py", "trail/store.py", "src/factonio/trail/store.py",
    ),
    "auth_security": (
        "**/*auth*", "**/*security*", "**/*secret*", "**/*token*", "**/*crypto*", "**/*permission*", "**/*rbac*",
        "**/*acl*", "**/*oauth*", "**/*jwt*", "SECURITY.md", "eval_skills.py",
    ),
    "public_api": (
        "commands.py", "agent_tools.py", "dashboard/**", "**/*route*", "**/*http*", "**/*server*", "**/*proto*",
        "**/*openapi*", "**/*graphql*", "**/*_api.py", "**/api/**", "**/cli.py",
    ),
    "ui_visual": (
        "desktop/**", "desktop/plugin.js", "src/desktop/**", "docs/images/**", "*.html", "*.css", "*.scss", "*.jsx", "*.tsx", "*.vue", "*.svelte", "*.svg",
        "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp",
    ),
}
# Excludes win over `HIGH_RISK_PATTERNS`: native desktop backends are not visual surface.
HIGH_RISK_EXCLUDES: dict[str, tuple[str, ...]] = {
    "ui_visual": (
        "**/src-tauri/**", "desktop/**/*.rs", "desktop/**/*.go", "desktop/**/*.py", "desktop/**/*.c",
        "desktop/**/*.cc", "desktop/**/*.cpp", "desktop/**/*.h", "desktop/**/*.hpp",
    ),
    # Test sources under an `api` path are not public surface; `spec` dirs stay flagged (API contracts).
    "public_api": (
        "**/tests/**", "**/test/**", "**/__tests__/**", "**/src/it/**", "**/src/*Test/**", "**/src/testFixtures/**",
        "**/*_test.go", "**/test_*.py", "**/*_test.py", "**/*.test.ts", "**/*.test.tsx", "**/*.test.js",
        "**/*.spec.ts", "**/*.spec.js",
    ),
}


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """``**/`` matches zero or more directories, ``**`` anything, ``*`` / ``?`` stay within one segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            ch = pattern[i]
            out.append("[^/]*" if ch == "*" else "[^/]" if ch == "?" else re.escape(ch))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def glob_match(path: str, pattern: str, *, basename_fallback: bool = False) -> bool:
    """Anchored repo glob match; with ``basename_fallback`` a slash-free pattern also matches any basename."""
    if _glob_regex(pattern).fullmatch(path):
        return True
    return basename_fallback and "/" not in pattern and bool(_glob_regex(pattern).fullmatch(path.rsplit("/", 1)[-1]))


def high_risk_categories(path: str) -> list[str]:
    """The `HIGH_RISK_PATTERNS` categories ``path`` falls in (slash-free patterns match any basename), minus excludes."""
    return [cat for cat, pats in HIGH_RISK_PATTERNS.items()
            if any(glob_match(path, p, basename_fallback=True) for p in pats)
            and not any(glob_match(path, p) for p in HIGH_RISK_EXCLUDES.get(cat, ()))]


def canonical_changed_file(value: Any) -> bool:
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        return False
    if value != value.strip() or "\\" in value or has_control_chars(value):
        return False
    return all(seg not in ("", ".", "..") for seg in value.split("/"))


def changed_file_reasons(changed_files: Sequence[str], pure_core_globs: Sequence[str]) -> tuple[list[str], dict[str, Any]]:
    files = list(changed_files) if isinstance(changed_files, (list, tuple)) else []
    if not files:
        return ["no changed files reported"], {"covered": [], "uncovered": [], "high_risk": []}
    if not all(canonical_changed_file(f) for f in files):
        return ["non-canonical changed file path(s)"], {"covered": [], "uncovered": list(files), "high_risk": []}
    globs = [g for g in pure_core_globs if isinstance(g, str) and g.strip()] if isinstance(
        pure_core_globs, (list, tuple)) else []
    covered = [f for f in files if any(glob_match(f, g) for g in globs)]
    uncovered = [f for f in files if f not in covered]
    risky = [{"file": f, "categories": high_risk_categories(f)} for f in files if high_risk_categories(f)]
    reasons = []
    if uncovered:
        reasons.append(f"{len(uncovered)} changed file(s) outside the pure-core globs")
    if risky:
        cats = sorted({c for r in risky for c in r["categories"]})
        reasons.append(f"{len(risky)} high-risk file(s) touched ({', '.join(cats)})")
    return reasons, {"covered": covered, "uncovered": uncovered, "high_risk": risky}


# The sanitized diagnostics a failing required hook result carries (`failing_hook_diagnostics`), by type check.
HOOK_DIAGNOSTICS: dict[str, Callable[[Any], bool]] = {
    "exit_code": lambda v: v is None or type(v) is int,
    "timed_out": lambda v: type(v) is bool,
    "output_excerpt": lambda v: isinstance(v, str),
    "report_error_code": lambda v: v is None or isinstance(v, str),
    "report_violations": lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v),
}


def duplicate_names(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    names = [e["name"] for e in entries]
    return sorted({n for n in names if names.count(n) > 1})


def blackbox_reasons(holdout_scenarios: Optional[Sequence[Mapping[str, Any]]]) -> list[str]:
    """Exploratory Checks are skipped only for an empty list: any hidden scenario (whatever its ``executable`` flag), an
    unclassified (``None``) inventory or a malformed entry needs Behavior Check."""
    if not isinstance(holdout_scenarios, (list, tuple)):
        return ["holdout scenarios were not checked"]
    if not all(isinstance(s, Mapping) for s in holdout_scenarios):
        return ["malformed holdout scenario entry"]
    count = len(holdout_scenarios)
    return [f"{count} holdout scenario(s) require Exploratory Checks"] if count else []


# ---------------------------------------------------------------------------
# Mechanical Verification: CI pre-gate, barrier-safe receipt, validation, earned fast path
# ---------------------------------------------------------------------------

MECHANICAL_VERIFY_SCHEMA_VERSION = 1
MECHANICAL_VERIFY_TARGET_MODES: tuple[str, ...] = ("pr", "local")
MECHANICAL_CHECKS_FLAGS: tuple[str, ...] = (
    "ran", "ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync",
)
LEGACY_MECHANICAL_CHECKS_FLAGS: tuple[str, ...] = ("scripts_ok", "repo_clean", "cqs_ok")
_ROLLUP_FAIL_STATES = frozenset({"ERROR", "FAILURE"})
_HEX_DIGITS = frozenset("0123456789abcdef")


def full_sha(value: Any) -> Optional[str]:
    """Lowercase full 40/64-hex commit id, else ``None`` (a character check: this pure core may not import
    `validators`, which owns the one ``FULL_SHA_RE``)."""
    if not isinstance(value, str):
        return None
    sha = value.strip().lower()
    return sha if len(sha) in (40, 64) and set(sha) <= _HEX_DIGITS else None


def choice(value: Any, allowed: tuple[str, ...], label: str) -> str:
    if isinstance(value, str) and value in allowed:
        return value
    raise ValueError(f"{label} must be one of {', '.join(allowed)}; got {value!r}")


def check_list(checks: Any, key: str) -> Optional[list[Any]]:
    value = checks.get(key, []) if isinstance(checks, Mapping) else None
    return list(value) if isinstance(value, (list, tuple)) else None


def ci_head_reasons(gate: Mapping[str, Any], expected_head_sha: Any) -> list[str]:
    reasons = []
    if gate.get("ok") is not True:
        reasons.append("the PR gate query did not succeed")
    head = full_sha(gate.get("head_sha"))
    if head is None:
        reasons.append("the PR gate reported no full head SHA")
    elif expected_head_sha is not None and full_sha(expected_head_sha) != head:
        reasons.append("the PR head SHA does not match the expected head_sha")
    if gate.get("contexts_truncated"):
        reasons.append("CI check contexts were truncated; remote CI state is incomplete")
    return reasons


def ci_gate_reasons(gate: Any, expected_head_sha: Any) -> tuple[list[str], list[str]]:
    """``(fail_reasons, pending_reasons)`` of a required remote CI pre-gate. Tier-4 approval gates alone (no
    failed, pending or truncated checks) never fail or pend it, even when they turn the head rollup red."""
    if not isinstance(gate, Mapping):
        return ["remote CI state is unavailable (no PR gate result)"], []
    fail = ci_head_reasons(gate, expected_head_sha)
    failed, pending = check_list(gate.get("checks"), "failed"), check_list(gate.get("checks"), "pending")
    if failed is None or pending is None:
        return [*fail, "malformed PR gate checks (failed/pending must be lists)"], []
    rollup = str(gate.get("head_rollup_state") or "").upper()
    approval_only = bool(gate.get("approval_gates")) and not failed and not pending and not gate.get(
        "contexts_truncated")
    if failed:
        fail.append(f"{len(failed)} failed CI check(s): {', '.join(str(c) for c in failed)}")
    if rollup in _ROLLUP_FAIL_STATES and not approval_only:
        fail.append(f"head statusCheckRollup is {rollup}")
    waiting = [f"{len(pending)} pending CI check(s): {', '.join(str(c) for c in pending)}"] if pending else []
    if gate.get("review_automation_running"):
        waiting.append("review automation is still running")
    if rollup == "PENDING" and not approval_only:
        waiting.append("head statusCheckRollup is PENDING")
    return fail, waiting


def ci_counts(gate: Any) -> dict[str, int]:
    checks = gate.get("checks") if isinstance(gate, Mapping) else None
    return {f"checks_{key}": len(check_list(checks, key) or []) for key in ("passed", "failed", "pending")}


def strict_bool(value: Any) -> bool:
    return value is True


def nonneg_count(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def str_list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else []


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def norm_gate_loosening(raw: Any) -> dict[str, Any]:
    src = mapping(raw)
    findings = src.get("findings")
    # A non-boolean `loosened` is unknown evidence and is recorded as loosened (fail closed).
    return {"checked": strict_bool(src.get("checked")), "loosened": src.get("loosened", False) is not False,
            "findings": list(findings) if isinstance(findings, (list, tuple)) else []}


def project(entries: Any, keys: tuple[str, ...]) -> list[Any]:
    """Keep only ``keys`` of each mapping entry; a non-mapping entry becomes ``None`` so evaluators fail closed."""
    if not isinstance(entries, (list, tuple)):
        return []
    return [{k: e[k] for k in keys if k in e} if isinstance(e, Mapping) else None for e in entries]


TIMED_SUB_GATES: tuple[str, ...] = ("formal_spec", "ci_gate")
_LEGACY_MECHANICAL_CHECKS_KEY = "local_layer_a"


def mechanical_checks_key(receipt: Mapping[str, Any]) -> str:
    """The receipt's Mechanical Checks key: canonical ``mechanical_checks`` unless only a historical pre-rename
    ``local_layer_a`` block is present (presence, never truthiness, decides)."""
    legacy = "mechanical_checks" not in receipt and _LEGACY_MECHANICAL_CHECKS_KEY in receipt
    return _LEGACY_MECHANICAL_CHECKS_KEY if legacy else "mechanical_checks"


def receipt_mechanical_checks(receipt: Mapping[str, Any]) -> Any:
    return receipt.get(mechanical_checks_key(receipt))


def list_or_empty(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def bad_timing(holder: Any, key: str, normalize: Any) -> bool:
    return isinstance(holder, Mapping) and key in holder and normalize(holder[key]) is None


def opaque_scenarios(raw: Any) -> Optional[list[dict[str, Any]]]:
    """Opaque ``scenario-NN`` prose labels; ``None`` (unclassified, so Exploratory Checks are required) unless ``raw`` is a list."""
    if not isinstance(raw, (list, tuple)):
        return None
    return [{"name": f"scenario-{idx:02d}", "executable": False} for idx, _ in enumerate(raw, 1)]


def sub_status_reasons(sub: Mapping[str, Any], label: str) -> tuple[list[str], list[str]]:
    """A sub-gate passes on ``pass`` / ``skipped``, waits on ``pending`` and fails on anything else."""
    status = sub.get("status")
    if status == "pending":
        return [], [f"{label} is pending"]
    return ([] if status in ("pass", "skipped") else [f"{label} status is {status!r}"]), []


def probe_flag_ok(local: Mapping[str, Any]) -> bool:
    """``read_only_probes_ok`` is exactly ``True``; a historical `trail.db` receipt without it may carry ``cqs_ok``."""
    return local.get("read_only_probes_ok", local.get("cqs_ok")) is True


def failed_sub_checks_reasons(local: Mapping[str, Any]) -> list[str]:
    """``failed_sub_checks`` is optional in schema v1 (the canonical flags above are still required), but when
    present it must be an empty list."""
    if "failed_sub_checks" not in local:
        return []
    extra = local["failed_sub_checks"]
    if not isinstance(extra, list):
        return ["local Mechanical Checks failed_sub_checks must be a list"]
    return [f"{len(extra)} other local Mechanical Checks sub-check(s) failed"] if extra else []


def formal_reasons(formal: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    fail, waiting = sub_status_reasons(formal, "formal spec")
    if formal.get("status") == "pass" and formal.get("in_sync") is not True:
        fail.append("formal spec passed without in_sync evidence")
    return fail, waiting


def error_list_reasons(receipt: Mapping[str, Any]) -> list[str]:
    """``public_errors`` must be an empty list; a historical receipt's legacy ``scenario_symptom_errors`` must be an
    empty list when present."""
    reasons = []
    for key in ("public_errors", *(("scenario_symptom_errors",) if "scenario_symptom_errors" in receipt else ())):
        value = receipt.get(key)
        if not isinstance(value, list):
            reasons.append(f"{key} must be a list")
        elif value:
            reasons.append(f"{len(value)} {key}")
    return reasons


def receipt_target_errors(receipt: Mapping[str, Any], target_mode: Any, pr_number: Any, branch: Any,
                           base_branch: Any) -> list[str]:
    if target_mode not in MECHANICAL_VERIFY_TARGET_MODES or receipt.get("target_mode") != target_mode:
        return [f"receipt target_mode {receipt.get('target_mode')!r} does not match {target_mode!r}"]
    errors = []
    if target_mode == "pr" and (type(pr_number) is not int or type(receipt.get("pr_number")) is not int
                                or receipt.get("pr_number") != pr_number):
        errors.append(f"receipt pr_number {receipt.get('pr_number')!r} does not match {pr_number!r}")
    if target_mode == "local" and (not nonempty_str(branch) or receipt.get("branch") != branch):
        errors.append(f"receipt branch {receipt.get('branch')!r} does not match {branch!r}")
    if base_branch is not None and receipt.get("base_branch") != base_branch:
        errors.append(f"receipt base_branch {receipt.get('base_branch')!r} does not match {base_branch!r}")
    return errors


def receipt_ci_errors(receipt: Mapping[str, Any], require_ci_pass: bool) -> list[str]:
    ci = mapping(receipt.get("ci_gate"))
    if require_ci_pass and (ci.get("status") != "pass" or ci.get("ok") is not True):
        return [f"remote CI pre-gate must pass on this head; the receipt's CI status is {ci.get('status')!r}"]
    return []
