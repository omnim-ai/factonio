"""Pure-core formal verification contracts.

Zero I/O and deterministic: the polyglot JSONL boundary trace schema (`parse_and_validate_trace`), the declarative
trace config (`validate_trace_config`), Quint trace-replay generation (`quint_literal`,
`generate_quint_trace_replay`, `quint_argv`), the formal drift maintenance classifier (`classify_formal_drift`) and
the earned fast-path / fail-closed escalation evaluator (`evaluate_verification_fast_path`), and the Mechanical Verification
Mechanical Verification contracts (`evaluate_ci_pre_gate`, `build_mechanical_verify_evidence`,
`validate_mechanical_verify_receipt`, `derive_fast_path_from_receipt`). The shells
(`tools/formal_trace_check.py`, `harness/`, `orchestrator.py`) run Quint and stamp cards; they hold no rules.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Mapping, Optional, Sequence

from ..foundation.vocabulary import (
    CHECKOUT_ROOT_KINDS,
    GATE_VERIFY_ON_CI_POLICIES,
    HOOK_KINDS,
    MECHANICAL_VERIFY_STATUSES,
    QUINT_BACKEND,
    QUINT_PACKAGE,
    RIGOR_LEVELS,
    contains_holdout_reference,
    is_public_hook_name,
    is_utf8_text,
    mechanical_check_failed_flags,
    scrub_public,
)
from ..foundation.vocabulary import duration_or_none as _duration_or_none
from ..foundation.vocabulary import timeout_or_none as _timeout_or_none

# ---------------------------------------------------------------------------
# Polyglot JSONL boundary trace contract
# ---------------------------------------------------------------------------

TRACE_SCHEMA_VERSION = 1
TRACE_REQUIRED_KEYS: tuple[str, ...] = ("seq", "event", "state")
TRACE_RECORD_KEYS: frozenset[str] = frozenset({"seq", "event", "state", "args", "trace_id", "ts"})
TRACE_MAX_RECORDS = 2000
TRACE_MAX_LINE_BYTES = 65536
DEFAULT_TRACE_ID = "default"

QUINT_NPX_ARGV: tuple[str, ...] = ("npx", "--yes", QUINT_PACKAGE)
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
_QUINT_RESERVED: frozenset[str] = frozenset({
    "module", "import", "export", "from", "as", "const", "var", "val", "def", "pure", "action", "run", "temporal",
    "nondet", "assume", "type", "if", "else", "and", "or", "not", "all", "any", "implies", "iff", "true", "false",
    "match", "Set", "List", "Map", "Bool", "Int", "Nat", "Rec", "Tup", "str", "int", "bool",
})
_GLOB_CHARS = frozenset("*?[]{}")
_MAX_VALUE_DEPTH = 8


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0 or ch in "\u2028\u2029" for ch in text)


def is_identifier(value: Any) -> bool:
    """A strict Quint-safe identifier (ASCII, <= 64 chars, not a reserved word)."""
    return isinstance(value, str) and bool(_IDENT_RE.fullmatch(value)) and value not in _QUINT_RESERVED


def _check_value(value: Any, label: str, depth: int = 0) -> None:
    """Fail closed on control characters, non-finite floats, non-string keys and over-deep nesting."""
    if depth > _MAX_VALUE_DEPTH:
        raise ValueError(f"{label}: value nests deeper than {_MAX_VALUE_DEPTH} levels")
    if isinstance(value, str) and _has_control_chars(value):
        raise ValueError(f"{label}: string contains control characters")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{label}: non-finite number")
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _check_value(item, f"{label}[{idx}]", depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_value(key, f"{label} key", depth + 1)
            _check_value(item, f"{label}.{key}", depth + 1)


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
    _check_value(obj, f"line {lineno}")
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


def _canonical_qnt_path(value: Any, label: str) -> str:
    """A canonical repo-relative POSIX ``.qnt`` file path (no padding, globs, ``.``/``..``/empty segments)."""
    if not isinstance(value, str) or not value.endswith(".qnt") or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"{label} must be a repo-relative `.qnt` file path; got {value!r}")
    bad_char = any(ch.isspace() or ch == "\\" or ch in _GLOB_CHARS or _has_control_chars(ch) for ch in value)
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
        "spec_path": _canonical_qnt_path(raw["spec_path"], "spec_path"),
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
        if _has_control_chars(value) or '"' in value or "\\" in value:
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


def quint_argv(subcommand: str, target: str, *, invariants: Sequence[str] = (), max_samples: int = DEFAULT_MAX_SAMPLES,
               max_steps: int = DEFAULT_MAX_STEPS, seed: int = DEFAULT_SEED) -> list[str]:
    """The pinned `npx --yes @informalsystems/quint@0.35.0` argv (``--backend typescript``: no Java, no download)."""
    base = [*QUINT_NPX_ARGV, subcommand]
    if subcommand in ("parse", "typecheck"):
        return [*base, target]
    if subcommand == "run":
        if not invariants or not all(is_identifier(i) for i in invariants):
            raise ValueError("quint run needs at least one identifier invariant")
        return [*base, "--backend", QUINT_BACKEND, "--max-samples", str(max_samples), "--max-steps",
                str(max_steps), "--seed", str(seed), "--invariant", " and ".join(invariants), target]
    if subcommand == "test":
        return [*base, "--backend", QUINT_BACKEND, "--seed", "1", target]
    raise ValueError(f"unsupported quint subcommand {subcommand!r}")


# ---------------------------------------------------------------------------
# Formal drift maintenance classifier
# ---------------------------------------------------------------------------

FORMAL_DRIFT_CLASSES: tuple[str, ...] = ("no_effect", "model_drifted", "intentional_promise_change", "bug_candidate")
_DRIFT_ITEM_KEYS = frozenset({"file", "classification", "summary", "evidence", "replayed_against_code"})


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _drift_item(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"changes[{idx}] must be an object")
    unknown = sorted(str(k) for k in raw if k not in _DRIFT_ITEM_KEYS)
    if unknown:
        raise ValueError(f"changes[{idx}] has unknown key(s) {unknown!r}")
    if not _nonempty_str(raw.get("file")) or not _nonempty_str(raw.get("summary")):
        raise ValueError(f"changes[{idx}] needs a non-empty `file` and `summary`")
    if raw.get("classification") not in FORMAL_DRIFT_CLASSES:
        raise ValueError(f"changes[{idx}].classification must be one of {', '.join(FORMAL_DRIFT_CLASSES)}")
    evidence = raw.get("evidence")
    if evidence is not None and not isinstance(evidence, str):
        raise ValueError(f"changes[{idx}].evidence must be a string")
    if raw["classification"] == "intentional_promise_change" and not _nonempty_str(evidence):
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


def _canonical_changed_file(value: Any) -> bool:
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        return False
    if value != value.strip() or "\\" in value or _has_control_chars(value):
        return False
    return all(seg not in ("", ".", "..") for seg in value.split("/"))


def _file_reasons(changed_files: Sequence[str], pure_core_globs: Sequence[str]) -> tuple[list[str], dict[str, Any]]:
    files = list(changed_files) if isinstance(changed_files, (list, tuple)) else []
    if not files:
        return ["no changed files reported"], {"covered": [], "uncovered": [], "high_risk": []}
    if not all(_canonical_changed_file(f) for f in files):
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


def _valid_required_hook(hook: Any) -> bool:
    return (isinstance(hook, Mapping) and is_public_hook_name(hook.get("name")) and hook.get("kind") in HOOK_KINDS
            and isinstance(hook.get("optional", False), bool))


# The sanitized diagnostics a failing required hook result carries (`failing_hook_diagnostics`), by type check.
_HOOK_DIAGNOSTICS: dict[str, Callable[[Any], bool]] = {
    "exit_code": lambda v: v is None or type(v) is int,
    "timed_out": lambda v: type(v) is bool,
    "output_excerpt": lambda v: isinstance(v, str),
    "report_error_code": lambda v: v is None or isinstance(v, str),
    "report_violations": lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v),
}


def _valid_hook_result(result: Any) -> bool:
    """A public, path-free ``name``, a bool ``ok``, when ``kind`` is given a known hook kind, and every present
    failing-hook diagnostic well typed."""
    return (isinstance(result, Mapping) and is_public_hook_name(result.get("name"))
            and isinstance(result.get("ok"), bool) and ("kind" not in result or result["kind"] in HOOK_KINDS)
            and all(valid(result[k]) for k, valid in _HOOK_DIAGNOSTICS.items() if k in result))


def _duplicate_names(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    names = [e["name"] for e in entries]
    return sorted({n for n in names if names.count(n) > 1})


def _hook_evidence_reasons(required_hooks: Any, hook_results: Any) -> list[str]:
    """Fail closed on malformed, duplicate or contradictory hook evidence: a failing result is never outvoted."""
    if not isinstance(required_hooks, (list, tuple)) or not isinstance(hook_results, (list, tuple)):
        return ["required_hooks and hook_results must be lists"]
    reasons = []
    if not all(_valid_required_hook(h) for h in required_hooks):
        reasons.append("malformed required hook entry (needs a canonical `name`, a known `kind` and a bool "
                       "`optional`)")
    if not all(_valid_hook_result(r) for r in hook_results):
        reasons.append("malformed hook result entry (needs a canonical `name` and a bool `ok`)")
    if reasons:
        return reasons
    for label, entries in (("required hook", required_hooks), ("hook result", hook_results)):
        dups = _duplicate_names(entries)
        if dups:
            reasons.append(f"duplicate {label} name(s): {', '.join(dups)}")
    failed = sorted({r["name"] for r in hook_results if r["ok"] is False})
    if failed:
        reasons.append(f"{len(failed)} hook result(s) failed: {', '.join(failed)}")
    return reasons


def _hook_reasons(required_hooks: Sequence[Mapping[str, Any]],
                  hook_results: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    reasons = _hook_evidence_reasons(required_hooks, hook_results)
    if reasons:
        return reasons, []
    passed = {r["name"] for r in hook_results if r["ok"] is True}
    required = [h for h in required_hooks if h.get("optional", False) is False]
    failing = sorted(h["name"] for h in required if h["name"] not in passed)
    rungs = sorted({h["kind"] for h in required if h["name"] in passed})
    if failing:
        reasons.append(f"{len(failing)} required hook(s) without a passing result: {', '.join(failing)}")
    if "architecture" not in rungs:
        reasons.append("no passing required `architecture` hook")
    if not FAST_PATH_RUNG_KINDS & set(rungs):
        reasons.append("no passing required property_test / mutation / formal_spec hook")
    return reasons, rungs


def _mechanical_checks_reasons(mechanical_checks_result: Optional[Mapping[str, Any]]) -> list[str]:
    """Mechanical Checks earn the fast path only when EVERY canonical `MECHANICAL_CHECKS_FLAGS` flag is present and
    exactly ``True`` (a missing flag fails closed, listed as failed) and no other sub-check failed."""
    if not isinstance(mechanical_checks_result, Mapping):
        return ["Mechanical Checks have not run"]
    if mechanical_checks_result.get("ran") is not True or mechanical_checks_result.get("ok") is not True:
        return ["Mechanical Checks did not run cleanly"]
    failing = sorted({*mechanical_check_failed_flags(mechanical_checks_result),
                      *(str(k) for k, v in mechanical_checks_result.items() if v is False or v is None),
                      *(k for k in MECHANICAL_CHECKS_FLAGS if mechanical_checks_result.get(k) is not True)})
    return [f"Mechanical Checks sub-check(s) failed: {', '.join(failing)}"] if failing else []


def _gate_reasons(enabled: Any, rigor: Any, has_ui: Any, formal_specs_in_sync: Any) -> list[str]:
    reasons = []
    if enabled is not True:
        reasons.append("fast path is not enabled")
    if rigor not in RIGOR_LEVELS:
        reasons.append(f"unknown rigor {rigor!r} requires full verification")
    elif rigor != "standard":
        reasons.append(f"rigor {rigor!r} requires full verification")
    if has_ui is not False:
        reasons.append("UI change requires full verification")
    if formal_specs_in_sync is not True:
        reasons.append("formal_spec hooks are stale or unchecked")
    return reasons


def _blackbox_reasons(holdout_scenarios: Optional[Sequence[Mapping[str, Any]]]) -> list[str]:
    """Exploratory Checks are skipped only for an empty list: any hidden scenario (whatever its ``executable`` flag), an
    unclassified (``None``) inventory or a malformed entry needs Behavior Check."""
    if not isinstance(holdout_scenarios, (list, tuple)):
        return ["holdout scenarios were not checked"]
    if not all(isinstance(s, Mapping) for s in holdout_scenarios):
        return ["malformed holdout scenario entry"]
    count = len(holdout_scenarios)
    return [f"{count} holdout scenario(s) require Exploratory Checks"] if count else []


def evaluate_verification_fast_path(
    *,
    enabled: bool = False,
    rigor: str = "standard",
    changed_files: Sequence[str] = (),
    pure_core_globs: Sequence[str] = (),
    required_hooks: Sequence[Mapping[str, Any]] = (),
    hook_results: Sequence[Mapping[str, Any]] = (),
    mechanical_checks_result: Optional[Mapping[str, Any]] = None,
    holdout_scenarios: Optional[Sequence[Mapping[str, Any]]] = None,
    has_ui: bool = False,
    formal_specs_in_sync: bool = True,
) -> dict[str, Any]:
    """Earned fast path: `verify-diff` runs ``fast_path`` (Gate-Integrity + Intent) only when no escalation
    reason applies; Mechanical Checks always run and Exploratory Checks are skipped only when neither the Diff nor the
    Black-Box side escalates. Every unknown or malformed input escalates (fail closed)."""
    diff_reasons = _gate_reasons(enabled, rigor, has_ui, formal_specs_in_sync)
    file_reasons, files = _file_reasons(changed_files, pure_core_globs)
    hook_reasons, rungs = _hook_reasons(required_hooks, hook_results)
    diff_reasons += file_reasons + hook_reasons + _mechanical_checks_reasons(mechanical_checks_result)
    bb_reasons = _blackbox_reasons(holdout_scenarios)
    return {
        "fast_path_enabled": enabled is True,
        "diff_mode": "full" if diff_reasons else "fast_path",
        "mechanical_checks_required": True,
        "exploratory_checks_required": bool(diff_reasons or bb_reasons),
        "diff_escalation_reasons": diff_reasons,
        "blackbox_escalation_reasons": bb_reasons,
        "covered_pure_core_files": files["covered"],
        "uncovered_files": files["uncovered"],
        "high_risk_files": files["high_risk"],
        "active_rungs": rungs,
    }


# ---------------------------------------------------------------------------
# Mechanical Verification: CI pre-gate, barrier-safe receipt, validation, earned fast path
# ---------------------------------------------------------------------------

MECHANICAL_VERIFY_SCHEMA_VERSION = 1
MECHANICAL_VERIFY_TARGET_MODES: tuple[str, ...] = ("pr", "local")
MECHANICAL_CHECKS_FLAGS: tuple[str, ...] = (
    "ran", "ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync",
)
_LEGACY_MECHANICAL_CHECKS_FLAGS: tuple[str, ...] = ("scripts_ok", "repo_clean", "cqs_ok")
_ROLLUP_FAIL_STATES = frozenset({"ERROR", "FAILURE"})
_HEX_DIGITS = frozenset("0123456789abcdef")


def _full_sha(value: Any) -> Optional[str]:
    """Lowercase full 40/64-hex commit id, else ``None`` (a character check: this pure core may not import
    `validators`, which owns the one ``FULL_SHA_RE``)."""
    if not isinstance(value, str):
        return None
    sha = value.strip().lower()
    return sha if len(sha) in (40, 64) and set(sha) <= _HEX_DIGITS else None


def _choice(value: Any, allowed: tuple[str, ...], label: str) -> str:
    if isinstance(value, str) and value in allowed:
        return value
    raise ValueError(f"{label} must be one of {', '.join(allowed)}; got {value!r}")


def ci_pre_gate_required(*, policy: str, rigor: str, target_mode: str) -> bool:
    """Whether green remote CI is required before AI Verification; ``ValueError`` on an unknown input (fail closed)."""
    _choice(policy, GATE_VERIFY_ON_CI_POLICIES, "gate_verify_on_ci")
    _choice(rigor, RIGOR_LEVELS, "rigor")
    _choice(target_mode, MECHANICAL_VERIFY_TARGET_MODES, "target_mode")
    return target_mode == "pr" and (policy == "always" or (policy == "auto" and rigor == "high"))


def _check_list(checks: Any, key: str) -> Optional[list[Any]]:
    value = checks.get(key, []) if isinstance(checks, Mapping) else None
    return list(value) if isinstance(value, (list, tuple)) else None


def _ci_head_reasons(gate: Mapping[str, Any], expected_head_sha: Any) -> list[str]:
    reasons = []
    if gate.get("ok") is not True:
        reasons.append("the PR gate query did not succeed")
    head = _full_sha(gate.get("head_sha"))
    if head is None:
        reasons.append("the PR gate reported no full head SHA")
    elif expected_head_sha is not None and _full_sha(expected_head_sha) != head:
        reasons.append("the PR head SHA does not match the expected head_sha")
    if gate.get("contexts_truncated"):
        reasons.append("CI check contexts were truncated; remote CI state is incomplete")
    return reasons


def _ci_gate_reasons(gate: Any, expected_head_sha: Any) -> tuple[list[str], list[str]]:
    """``(fail_reasons, pending_reasons)`` of a required remote CI pre-gate. Tier-4 approval gates alone (no
    failed, pending or truncated checks) never fail or pend it, even when they turn the head rollup red."""
    if not isinstance(gate, Mapping):
        return ["remote CI state is unavailable (no PR gate result)"], []
    fail = _ci_head_reasons(gate, expected_head_sha)
    failed, pending = _check_list(gate.get("checks"), "failed"), _check_list(gate.get("checks"), "pending")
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


def _ci_counts(gate: Any) -> dict[str, int]:
    checks = gate.get("checks") if isinstance(gate, Mapping) else None
    return {f"checks_{key}": len(_check_list(checks, key) or []) for key in ("passed", "failed", "pending")}


def evaluate_ci_pre_gate(*, policy: str, rigor: str, target_mode: str,
                         pr_gate_result: Optional[Mapping[str, Any]] = None,
                         expected_head_sha: Optional[str] = None) -> dict[str, Any]:
    """Remote GitHub CI pre-gate before AI Verification (``gate_verify_on_ci``).

    Local targets, ``never``, and ``auto`` + ``standard`` are ``skipped`` (``ok``). ``always`` and ``auto`` + ``high``
    on a PR require a ``factonio_pr_gate`` result for the exact head: a query failure, SHA mismatch, truncated
    contexts, failed check or failing rollup is ``fail``; pending checks, running review automation or a pending
    rollup is ``pending``; otherwise ``pass``. ``ValueError`` on an unknown policy, rigor or target mode.
    """
    required = ci_pre_gate_required(policy=policy, rigor=rigor, target_mode=target_mode)
    fail, waiting = _ci_gate_reasons(pr_gate_result, expected_head_sha) if required else ([], [])
    status = "skipped" if not required else "fail" if fail else "pending" if waiting else "pass"
    return {"policy": policy, "required": required, "status": status, "ok": status in ("pass", "skipped"),
            **_ci_counts(pr_gate_result), "reasons": fail + waiting}


def _strict_bool(value: Any) -> bool:
    return value is True


def _count(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _status_or(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and value in MECHANICAL_VERIFY_STATUSES else fallback


def _str_list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, (list, tuple)) else []


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _norm_mechanical_checks(raw: Any) -> dict[str, Any]:
    """Canonical Mechanical Checks projection. Failing sub-checks outside `MECHANICAL_CHECKS_FLAGS` (e.g. legacy ``scripts_ok`` /
    ``repo_clean`` or custom ``*_ok`` flags) are judged on the RAW input and kept in ``failed_sub_checks`` so
    projection never drops them. A historical receipt's ``cqs_ok`` feeds ``read_only_probes_ok`` via `_probe_flag_ok`."""
    src = _mapping(raw)
    flags = {k: _strict_bool(src.get(k)) for k in MECHANICAL_CHECKS_FLAGS}
    flags["read_only_probes_ok"] = _probe_flag_ok(src)
    extra = [k for k in mechanical_check_failed_flags(src) if k not in MECHANICAL_CHECKS_FLAGS]
    status = "fail" if extra else _status_or(src.get("status"), "pass" if all(flags.values()) else "fail")
    return {"status": status, **flags, "failed_sub_checks": extra}


def _norm_formal_spec(raw: Any) -> dict[str, Any]:
    src = _mapping(raw)
    return {"status": _status_or(src.get("status"), "skipped" if raw is None else "fail"),
            "in_sync": _strict_bool(src.get("in_sync")), "checked": _strict_bool(src.get("checked")),
            "hook_count": _count(src.get("hook_count")), "stale_count": _count(src.get("stale_count")),
            "errors": _str_list(src.get("errors"))}


def _norm_ci_gate(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("ci_gate must be an evaluate_ci_pre_gate result object")
    policy = raw.get("policy")
    return {"policy": policy if isinstance(policy, str) and policy in GATE_VERIFY_ON_CI_POLICIES else None,
            "required": _strict_bool(raw.get("required")), "status": _status_or(raw.get("status"), "fail"),
            "ok": _strict_bool(raw.get("ok")),
            **{k: _count(raw.get(k)) for k in ("checks_passed", "checks_failed", "checks_pending")},
            "reasons": _str_list(raw.get("reasons"))}


def _norm_gate_loosening(raw: Any) -> dict[str, Any]:
    src = _mapping(raw)
    findings = src.get("findings")
    # A non-boolean `loosened` is unknown evidence and is recorded as loosened (fail closed).
    return {"checked": _strict_bool(src.get("checked")), "loosened": src.get("loosened", False) is not False,
            "findings": list(findings) if isinstance(findings, (list, tuple)) else []}


def _project(entries: Any, keys: tuple[str, ...]) -> list[Any]:
    """Keep only ``keys`` of each mapping entry; a non-mapping entry becomes ``None`` so evaluators fail closed."""
    if not isinstance(entries, (list, tuple)):
        return []
    return [{k: e[k] for k in keys if k in e} if isinstance(e, Mapping) else None for e in entries]


def _public_named(entry: Any) -> Any:
    """A hook entry whose ``name`` is not a public hook name (a path, control character or unpaired surrogate) has
    it nulled, so the path never reaches the Decision Trail and the entry stays malformed (fail closed)."""
    if isinstance(entry, Mapping) and "name" in entry and not is_public_hook_name(entry["name"]):
        return {**entry, "name": None}
    return entry


_TIMED_SUB_GATES: tuple[str, ...] = ("formal_spec", "ci_gate")
_LEGACY_MECHANICAL_CHECKS_KEY = "local_layer_a"


def _mechanical_checks_key(receipt: Mapping[str, Any]) -> str:
    """The receipt's Mechanical Checks key: canonical ``mechanical_checks`` unless only a historical pre-rename
    ``local_layer_a`` block is present (presence, never truthiness, decides)."""
    legacy = "mechanical_checks" not in receipt and _LEGACY_MECHANICAL_CHECKS_KEY in receipt
    return _LEGACY_MECHANICAL_CHECKS_KEY if legacy else "mechanical_checks"


def _receipt_mechanical_checks(receipt: Mapping[str, Any]) -> Any:
    return receipt.get(_mechanical_checks_key(receipt))


def _with_duration(entry: dict[str, Any], raw: Any) -> dict[str, Any]:
    """``entry`` plus the raw mapping's valid ``duration_s``; an absent or invalid duration is omitted."""
    duration = _duration_or_none(_mapping(raw).get("duration_s"))
    return entry if duration is None else {**entry, "duration_s": duration}


def _timed_hook_result(src: Any, diagnostics: bool) -> Any:
    """One hook result kept to ``name`` / ``kind`` / ``ok`` plus valid timings and, with ``diagnostics`` on a failing
    (``ok is False``) result, its well-typed failing-hook diagnostics; a non-mapping becomes ``None``."""
    if not isinstance(src, Mapping):
        return None
    entry = _with_duration({k: src[k] for k in ("name", "kind", "ok") if k in src}, src)
    timeout = _timeout_or_none(src.get("timeout_s"))
    entry = entry if timeout is None else {**entry, "timeout_s": timeout}
    if diagnostics and src.get("ok") is False:
        entry.update((k, src[k]) for k, valid in _HOOK_DIAGNOSTICS.items() if k in src and valid(src[k]))
    return entry


def _timed_hook_results(hook_results: Any, diagnostics: bool = False) -> list[Any]:
    """Each `_timed_hook_result`; ``diagnostics`` only for required ``hook_results`` (optional hooks never carry them)."""
    if not isinstance(hook_results, (list, tuple)):
        return []
    return [_timed_hook_result(e, diagnostics) for e in hook_results]


def _list_or_empty(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _bad_timing(holder: Any, key: str, normalize: Any) -> bool:
    return isinstance(holder, Mapping) and key in holder and normalize(holder[key]) is None


def _timing_errors(receipt: Mapping[str, Any]) -> list[str]:
    """Optional timing keys may be absent (legacy receipts) but, when present, must be well typed."""
    hook_holders = [(f"{key}[{i}]", h) for key in ("hook_results", "optional_hook_results")
                    for i, h in enumerate(_list_or_empty(receipt.get(key)))]
    sub_gates = (_mechanical_checks_key(receipt), *_TIMED_SUB_GATES)
    holders = [("receipt", receipt), *((k, receipt.get(k)) for k in sub_gates), *hook_holders]
    errors = [f"{label} duration_s must be a finite non-negative number"
              for label, holder in holders if _bad_timing(holder, "duration_s", _duration_or_none)]
    return errors + [f"{label} timeout_s must be a positive integer"
                     for label, holder in hook_holders if _bad_timing(holder, "timeout_s", _timeout_or_none)]


def _checkout_root_errors(receipt: Mapping[str, Any]) -> list[str]:
    """Absent ``checkout_root`` (legacy receipts) is fine; present, it must be one of `CHECKOUT_ROOT_KINDS`."""
    if "checkout_root" not in receipt:
        return []
    if receipt["checkout_root"] in CHECKOUT_ROOT_KINDS:
        return []
    return [f"receipt checkout_root must be one of {', '.join(CHECKOUT_ROOT_KINDS)}"]


def _optional_hook_errors(receipt: Mapping[str, Any]) -> list[str]:
    """Absent ``optional_hook_results`` (legacy receipts) is fine; present, it must be a list of hook results."""
    raw = receipt.get("optional_hook_results", [])
    ok = isinstance(raw, list) and all(_valid_hook_result(r) for r in raw)
    return [] if ok else ["optional_hook_results must be a list of hook results (canonical `name`, bool `ok`)"]


def _hook_entry_errors(receipt: Mapping[str, Any]) -> list[str]:
    """``required_hooks`` / ``hook_results`` must be lists of well-formed entries: a public, path-free ``name``
    (never a filesystem path) and a known ``kind``."""
    errors = []
    for key, valid in (("required_hooks", _valid_required_hook), ("hook_results", _valid_hook_result)):
        raw = receipt.get(key)
        if not isinstance(raw, list) or not all(valid(e) for e in raw):
            errors.append(f"{key} must be a list of hook entries with a public, path-free `name` and a known `kind`")
    return errors


def _opaque_scenarios(raw: Any) -> Optional[list[dict[str, Any]]]:
    """Opaque ``scenario-NN`` prose labels; ``None`` (unclassified, so Exploratory Checks are required) unless ``raw`` is a list."""
    if not isinstance(raw, (list, tuple)):
        return None
    return [{"name": f"scenario-{idx:02d}", "executable": False} for idx, _ in enumerate(raw, 1)]


def _clean_str(value: Any) -> bool:
    """A non-blank UTF-8 string with no control characters (NUL, escapes, line breaks) or unpaired surrogates."""
    return _nonempty_str(value) and is_utf8_text(value) and not _has_control_chars(value)


def _receipt_target(target_mode: Any, pr_number: Any, branch: Any, base_branch: Any) -> dict[str, Any]:
    mode = _choice(target_mode, MECHANICAL_VERIFY_TARGET_MODES, "target_mode")
    if mode == "pr" and (type(pr_number) is not int or pr_number < 1):
        raise ValueError(f"a pr target needs a positive integer pr_number; got {pr_number!r}")
    if mode == "local" and not (_clean_str(branch) and _clean_str(base_branch)):
        raise ValueError("a local target needs a clean non-empty branch and base_branch")
    for label, value in (("branch", branch), ("base_branch", base_branch)):
        if value is not None and not _clean_str(value):
            raise ValueError(f"{label} must be a clean non-empty string when given; got {value!r}")
    return {"target_mode": mode, "pr_number": pr_number if mode == "pr" else None, "branch": branch,
            "base_branch": base_branch}


def _receipt_identity(repo: Any, head_sha: Any, base_ref: Any) -> dict[str, Any]:
    if not _clean_str(repo):
        raise ValueError(f"repo must be a clean non-empty string; got {repo!r}")
    sha = _full_sha(head_sha)
    if sha is None:
        raise ValueError(f"head_sha must be a full 40- or 64-character hex commit SHA; got {head_sha!r}")
    if base_ref is not None and not _clean_str(base_ref):
        raise ValueError(f"base_ref must be a clean non-empty string when given; got {base_ref!r}")
    return {"repo": repo, "head_sha": sha, "base_ref": base_ref}


def _sub_status_reasons(sub: Mapping[str, Any], label: str) -> tuple[list[str], list[str]]:
    """A sub-gate passes on ``pass`` / ``skipped``, waits on ``pending`` and fails on anything else."""
    status = sub.get("status")
    if status == "pending":
        return [], [f"{label} is pending"]
    return ([] if status in ("pass", "skipped") else [f"{label} status is {status!r}"]), []


def _mechanical_checks_flag_failures(local: Mapping[str, Any], harness_present: Any) -> set[str]:
    """A harnessed repo needs EVERY canonical flag present and exactly ``True`` (absent counts as failed) plus no
    other failing Mechanical Checks flag. Without a harness only ``ok`` must not be ``False`` and a historical receipt's legacy
    ``scripts_ok`` / ``repo_clean`` / ``cqs_ok`` must be ``True`` when present."""
    if harness_present is True:
        missing = {k for k in MECHANICAL_CHECKS_FLAGS if k != "read_only_probes_ok" and local.get(k) is not True}
        if not _probe_flag_ok(local):
            missing.add("read_only_probes_ok")
        return missing | set(mechanical_check_failed_flags(local))
    flags = {k for k in _LEGACY_MECHANICAL_CHECKS_FLAGS if k in local and local[k] is not True}
    if local.get("ok") is False:
        flags.add("ok")
    return flags


def _probe_flag_ok(local: Mapping[str, Any]) -> bool:
    """``read_only_probes_ok`` is exactly ``True``; a historical `trail.db` receipt without it may carry ``cqs_ok``."""
    return local.get("read_only_probes_ok", local.get("cqs_ok")) is True


def _mechanical_checks_receipt_reasons(local: Mapping[str, Any], harness_present: Any) -> list[str]:
    status = local.get("status")
    fail = [] if status in ("pass", "skipped") else [f"local Mechanical Checks status is {status!r}"]
    if not isinstance(harness_present, bool):
        fail.append("harness_present must be a boolean")
    if harness_present is True and status == "skipped":
        fail.append("local Mechanical Checks were skipped on a harnessed repository")
    flags = _mechanical_checks_flag_failures(local, harness_present)
    if flags:
        fail.append(f"local Mechanical Checks sub-check(s) failed: {', '.join(sorted(flags))}")
    return fail + _failed_sub_checks_reasons(local)


def _failed_sub_checks_reasons(local: Mapping[str, Any]) -> list[str]:
    """``failed_sub_checks`` is optional in schema v1 (the canonical flags above are still required), but when
    present it must be an empty list."""
    if "failed_sub_checks" not in local:
        return []
    extra = local["failed_sub_checks"]
    if not isinstance(extra, list):
        return ["local Mechanical Checks failed_sub_checks must be a list"]
    return [f"{len(extra)} other local Mechanical Checks sub-check(s) failed"] if extra else []


def _formal_reasons(formal: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    fail, waiting = _sub_status_reasons(formal, "formal spec")
    if formal.get("status") == "pass" and formal.get("in_sync") is not True:
        fail.append("formal spec passed without in_sync evidence")
    return fail, waiting


def _error_list_reasons(receipt: Mapping[str, Any]) -> list[str]:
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


def mechanical_verify_blocking_reasons(receipt: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """``(fail_reasons, pending_reasons)`` of a Mechanical Verification receipt; both empty means it passes.

    A failing or pending remote CI pre-gate short-circuits the local checks (Mechanical Checks never ran). Otherwise
    Mechanical Checks, the formal spec, gate loosening and the public error list (plus a historical receipt's legacy
    ``scenario_symptom_errors``) must all be clean.
    """
    ci = _mapping(receipt.get("ci_gate"))
    fail, waiting = _sub_status_reasons(ci, "remote CI pre-gate")
    if not fail and not waiting and ci.get("ok") is not True:
        fail.append("remote CI pre-gate is not ok")
    if fail or waiting:
        return fail, waiting
    formal_fail, waiting = _formal_reasons(_mapping(receipt.get("formal_spec")))
    local = _mapping(_receipt_mechanical_checks(receipt))
    fail = _mechanical_checks_receipt_reasons(local, receipt.get("harness_present")) + formal_fail
    if _mapping(receipt.get("gate_loosening")).get("loosened") is not False:
        fail.append("gate loosening detected against the base ref")
    return fail + _hook_entry_errors(receipt) + _error_list_reasons(receipt), waiting


def _barrier_clean(value: Any) -> bool:
    try:
        text = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return is_utf8_text(text) and not contains_holdout_reference(text)


def build_mechanical_verify_evidence(
    *,
    target_mode: str,
    repo: str,
    head_sha: str,
    ci_gate: Mapping[str, Any],
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    base_ref: Optional[str] = None,
    harness_present: bool = False,
    mechanical_checks: Optional[Mapping[str, Any]] = None,
    formal_spec: Optional[Mapping[str, Any]] = None,
    gate_loosening: Optional[Mapping[str, Any]] = None,
    required_hooks: Sequence[Mapping[str, Any]] = (),
    hook_results: Sequence[Mapping[str, Any]] = (),
    scenarios: Sequence[Mapping[str, Any]] = (),
    changed_files: Sequence[str] = (),
    pure_core_globs: Sequence[str] = (),
    has_ui: Optional[bool] = None,
    public_errors: Sequence[Any] = (),
    duration_s: Optional[float] = None,
    optional_hook_results: Sequence[Mapping[str, Any]] = (),
    checkout_root: Optional[str] = None,
) -> dict[str, Any]:
    """The canonical schema-v1 ``mechanical_verify`` receipt (the `trail.db` row's evidence).

    Inputs are normalized fail closed (non-boolean flags count as failed, scenarios become opaque
    ``scenario-NN`` labels, hook entries keep only ``name`` / ``kind`` / ``optional`` / ``ok`` plus, on a failing
    required hook result, its well-typed ``exit_code`` / ``timed_out`` / ``output_excerpt`` / ``report_error_code`` /
    ``report_violations`` diagnostics), every field is scrubbed with `scrub_public`, and the overall ``status``
    (``pass`` / ``fail`` / ``pending``) and ``ok`` are derived by `mechanical_verify_blocking_reasons`. ``ValueError`` on an invalid target, repo or SHA, a missing
    ``ci_gate``, or if any hidden-scenario reference survives serialization.

    Optional timings are additive: a finite non-negative ``duration_s`` (overall, and on the raw ``mechanical_checks`` /
    ``formal_spec`` / ``ci_gate`` / ``hook_results`` entries) and a positive integer hook ``timeout_s`` are kept;
    absent or invalid timings are omitted, so a timing-free call yields the exact legacy receipt.
    ``optional_hook_results`` (executed optional hooks: ``name`` / ``kind`` / ``ok`` plus timings) are display-only
    and kept apart from ``hook_results``, so an optional hook never gates the receipt or the fast path; the key is
    present only when at least one well-formed entry remains. ``checkout_root`` (`CHECKOUT_ROOT_KINDS`: where the
    throwaway checkout lived) is kept only when it is one of those values; absent, the legacy receipt is unchanged.
    """
    out: dict[str, Any] = {
        "schema_version": MECHANICAL_VERIFY_SCHEMA_VERSION,
        **_receipt_target(target_mode, pr_number, branch, base_branch),
        **_receipt_identity(repo, head_sha, base_ref),
        "harness_present": _strict_bool(harness_present),
        "mechanical_checks": _with_duration(_norm_mechanical_checks(mechanical_checks), mechanical_checks),
        "formal_spec": _with_duration(_norm_formal_spec(formal_spec), formal_spec),
        "ci_gate": _with_duration(_norm_ci_gate(ci_gate), ci_gate),
        "gate_loosening": _norm_gate_loosening(gate_loosening),
        "required_hooks": [_public_named(e) for e in _project(required_hooks, ("name", "kind", "optional"))],
        "hook_results": [_public_named(e) for e in _timed_hook_results(hook_results, diagnostics=True)],
        "scenarios": _opaque_scenarios(scenarios),
        "changed_files": list(changed_files) if isinstance(changed_files, (list, tuple)) else [],
        "pure_core_globs": _str_list(pure_core_globs),
        "has_ui": has_ui if isinstance(has_ui, bool) else None,
        "public_errors": _str_list(public_errors),
    }
    out = _with_duration(out, {"duration_s": duration_s})
    if checkout_root in CHECKOUT_ROOT_KINDS:
        out["checkout_root"] = checkout_root
    optional = [e for e in map(_public_named, _timed_hook_results(optional_hook_results)) if _valid_hook_result(e)]
    out = scrub_public({**out, "optional_hook_results": optional} if optional else out)
    fail, waiting = mechanical_verify_blocking_reasons(out)
    out["status"] = "fail" if fail else "pending" if waiting else "pass"
    out["ok"] = out["status"] == "pass"
    if not _barrier_clean(out):
        raise ValueError("mechanical_verify receipt still references hidden scenarios after scrubbing")
    return out


def _receipt_target_errors(receipt: Mapping[str, Any], target_mode: Any, pr_number: Any, branch: Any,
                           base_branch: Any) -> list[str]:
    if target_mode not in MECHANICAL_VERIFY_TARGET_MODES or receipt.get("target_mode") != target_mode:
        return [f"receipt target_mode {receipt.get('target_mode')!r} does not match {target_mode!r}"]
    errors = []
    if target_mode == "pr" and (type(pr_number) is not int or type(receipt.get("pr_number")) is not int
                                or receipt.get("pr_number") != pr_number):
        errors.append(f"receipt pr_number {receipt.get('pr_number')!r} does not match {pr_number!r}")
    if target_mode == "local" and (not _nonempty_str(branch) or receipt.get("branch") != branch):
        errors.append(f"receipt branch {receipt.get('branch')!r} does not match {branch!r}")
    if base_branch is not None and receipt.get("base_branch") != base_branch:
        errors.append(f"receipt base_branch {receipt.get('base_branch')!r} does not match {base_branch!r}")
    return errors


def _receipt_ci_errors(receipt: Mapping[str, Any], require_ci_pass: bool) -> list[str]:
    ci = _mapping(receipt.get("ci_gate"))
    if require_ci_pass and (ci.get("status") != "pass" or ci.get("ok") is not True):
        return [f"remote CI pre-gate must pass on this head; the receipt's CI status is {ci.get('status')!r}"]
    return []


def validate_mechanical_verify_receipt(
    receipt: Any,
    *,
    target_mode: str,
    head_sha: str,
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    require_ci_pass: bool = False,
) -> tuple[bool, list[str]]:
    """``(ok, errors)``: whether ``receipt`` is a passing schema-v1 Mechanical Verification receipt for exactly this target and
    ``head_sha``. Fails closed on any schema, SHA, target, strict-flag, formal-spec, gate-loosening, CI (when
    ``require_ci_pass``), present-but-malformed timing (``duration_s`` / hook ``timeout_s``) or
    ``optional_hook_results``, a present ``checkout_root`` outside `CHECKOUT_ROOT_KINDS`, or hidden-scenario barrier
    violation; absent timings, optional hook results and ``checkout_root`` (legacy receipts) are fine. Never raises
    on malformed values (e.g. a ``duration_s`` of ``10**400``)."""
    if not isinstance(receipt, Mapping):
        return False, ["receipt must be an object"]
    errors: list[str] = []
    if type(receipt.get("schema_version")) is not int or receipt.get("schema_version") != MECHANICAL_VERIFY_SCHEMA_VERSION:
        errors.append(f"receipt schema_version must be {MECHANICAL_VERIFY_SCHEMA_VERSION}")
    expected = _full_sha(head_sha)
    if expected is None or receipt.get("head_sha") != expected:
        errors.append("receipt head_sha does not match the target head_sha")
    errors += _receipt_target_errors(receipt, target_mode, pr_number, branch, base_branch)
    if receipt.get("status") != "pass" or receipt.get("ok") is not True:
        errors.append(f"receipt status is {receipt.get('status')!r}, not a passing gate")
    fail, waiting = mechanical_verify_blocking_reasons(receipt)
    errors += fail + waiting + _receipt_ci_errors(receipt, require_ci_pass is True) + _timing_errors(receipt)
    errors += _optional_hook_errors(receipt) + _checkout_root_errors(receipt)
    if not _barrier_clean(receipt):
        errors.append("receipt is not barrier-safe (hidden-scenario reference or unserializable value)")
    return not errors, errors


def derive_fast_path_from_receipt(receipt: Mapping[str, Any], *, rigor: str, has_ui: Optional[bool] = None,
                                  pure_core_globs: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """Earned fast path straight from a Mechanical Verification receipt via `evaluate_verification_fast_path`.

    Enabled only for a harnessed, passing receipt with zero blocking reasons; ``has_ui`` and ``pure_core_globs``
    default to the receipt's own values (an unknown ``has_ui`` escalates to full verification).
    """
    if not isinstance(receipt, Mapping):
        raise ValueError("receipt must be an object")
    fail, waiting = mechanical_verify_blocking_reasons(receipt)
    passed = receipt.get("status") == "pass" and receipt.get("ok") is True and not fail and not waiting
    mechanical_checks = _receipt_mechanical_checks(receipt)
    globs = receipt.get("pure_core_globs") if pure_core_globs is None else pure_core_globs
    ui = receipt.get("has_ui") if has_ui is None else has_ui
    return evaluate_verification_fast_path(
        enabled=receipt.get("harness_present") is True and passed,
        rigor=rigor,
        changed_files=receipt.get("changed_files") or (),
        pure_core_globs=globs or (),
        required_hooks=receipt.get("required_hooks") or (),
        hook_results=receipt.get("hook_results") or (),
        mechanical_checks_result=mechanical_checks if isinstance(mechanical_checks, Mapping) else None,
        holdout_scenarios=receipt.get("scenarios"),
        has_ui=ui is not False,
        formal_specs_in_sync=_mapping(receipt.get("formal_spec")).get("in_sync") is True,
    )
