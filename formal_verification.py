"""Pure-core formal verification contracts (Verification Stack Phase 4).

Zero I/O and deterministic: the polyglot JSONL boundary trace schema (`parse_and_validate_trace`), the declarative
trace config (`validate_trace_config`), Quint trace-replay generation (`quint_literal`,
`generate_quint_trace_replay`, `quint_argv`), the formal drift maintenance classifier (`classify_formal_drift`) and
the earned fast-path / fail-closed escalation evaluator (`evaluate_verification_fast_path`). The shells
(`tools/formal_trace_check.py`, `harness.py`, `orchestrator.py`) run Quint and stamp cards; they hold no rules.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping, Optional, Sequence

from .vocabulary import HOOK_KINDS, QUINT_BACKEND, QUINT_PACKAGE, RIGOR_LEVELS, layer_a_failed_flags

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
        "requirements*.txt", "Dockerfile*",
    ),
    "db_schema": (
        "migrations/**", "sql/**", "prisma/**", "alembic/**", "supabase/**", "*.sql", "**/*schema*",
        "**/*migration*", "store_*.py", "trail/store.py",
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
        "desktop/**", "docs/images/**", "*.html", "*.css", "*.scss", "*.jsx", "*.tsx", "*.vue", "*.svelte", "*.svg",
        "*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp",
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
    """The `HIGH_RISK_PATTERNS` categories ``path`` falls in (slash-free patterns match any basename)."""
    return [cat for cat, pats in HIGH_RISK_PATTERNS.items()
            if any(glob_match(path, p, basename_fallback=True) for p in pats)]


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


def _canonical_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _valid_required_hook(hook: Any) -> bool:
    return (isinstance(hook, Mapping) and _canonical_name(hook.get("name")) and hook.get("kind") in HOOK_KINDS
            and isinstance(hook.get("optional", False), bool))


def _valid_hook_result(result: Any) -> bool:
    return isinstance(result, Mapping) and _canonical_name(result.get("name")) and isinstance(result.get("ok"), bool)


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


def _layer_a_reasons(layer_a_result: Optional[Mapping[str, Any]]) -> list[str]:
    if not isinstance(layer_a_result, Mapping):
        return ["Black-Box Layer A has not run"]
    if layer_a_result.get("ran") is not True or layer_a_result.get("ok") is not True:
        return ["Black-Box Layer A did not run cleanly"]
    failing = sorted({*layer_a_failed_flags(layer_a_result),
                      *(str(k) for k, v in layer_a_result.items() if v is False or v is None)})
    return [f"Black-Box Layer A sub-check(s) failed: {', '.join(failing)}"] if failing else []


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


HOLDOUT_SCRIPT_RUNNERS: dict[str, str] = {".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node"}
_SCRIPT_FORBIDDEN_CHARS = frozenset("\\*?[]{}()<>;&|$`'\"!#@")


def classify_holdout_script(rel_path: Any) -> Optional[str]:
    """``"python"`` (``.py``) or ``"node"`` (``.js`` / ``.mjs`` / ``.cjs``) for an executable Black-Box boundary
    script, else ``None`` (prose such as ``.md`` and every other file).

    Only a canonical POSIX relative path qualifies: no leading ``/`` / ``~`` / ``@``, no empty, ``.`` or ``..``
    segment, no backslash, wildcard, shell metacharacter, quote, whitespace or control character."""
    if not isinstance(rel_path, str) or not rel_path or rel_path[0] in "/~@":
        return None
    if any(ch in _SCRIPT_FORBIDDEN_CHARS or ch.isspace() for ch in rel_path) or _has_control_chars(rel_path):
        return None
    if any(seg in ("", ".", "..") for seg in rel_path.split("/")):
        return None
    name = rel_path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return HOLDOUT_SCRIPT_RUNNERS.get(name[dot:]) if dot > 0 else None


def _blackbox_reasons(holdout_scenarios: Optional[Sequence[Mapping[str, Any]]]) -> list[str]:
    if holdout_scenarios is None or not isinstance(holdout_scenarios, (list, tuple)):
        return ["holdout scenarios were not classified as executable"]
    if not all(isinstance(s, Mapping) and isinstance(s.get("executable"), bool) for s in holdout_scenarios):
        return ["malformed holdout scenario entry (needs a bool `executable`)"]
    prose = sum(1 for s in holdout_scenarios if s["executable"] is not True)
    return [f"{prose} holdout scenario(s) are not executable and need Layer B"] if prose else []


def evaluate_verification_fast_path(
    *,
    enabled: bool = False,
    rigor: str = "standard",
    changed_files: Sequence[str] = (),
    pure_core_globs: Sequence[str] = (),
    required_hooks: Sequence[Mapping[str, Any]] = (),
    hook_results: Sequence[Mapping[str, Any]] = (),
    layer_a_result: Optional[Mapping[str, Any]] = None,
    holdout_scenarios: Optional[Sequence[Mapping[str, Any]]] = None,
    has_ui: bool = False,
    formal_specs_in_sync: bool = True,
) -> dict[str, Any]:
    """Earned fast path: `verify-diff` runs ``fast_path`` (Gate-Integrity + Intent) only when no escalation
    reason applies; Black-Box Layer A always runs and Layer B is skipped only when neither the Diff nor the
    Black-Box side escalates. Every unknown or malformed input escalates (fail closed)."""
    diff_reasons = _gate_reasons(enabled, rigor, has_ui, formal_specs_in_sync)
    file_reasons, files = _file_reasons(changed_files, pure_core_globs)
    hook_reasons, rungs = _hook_reasons(required_hooks, hook_results)
    diff_reasons += file_reasons + hook_reasons + _layer_a_reasons(layer_a_result)
    bb_reasons = _blackbox_reasons(holdout_scenarios)
    return {
        "fast_path_enabled": enabled is True,
        "diff_mode": "full" if diff_reasons else "fast_path",
        "blackbox_layer_a_required": True,
        "blackbox_layer_b_required": bool(diff_reasons or bb_reasons),
        "diff_escalation_reasons": diff_reasons,
        "blackbox_escalation_reasons": bb_reasons,
        "covered_pure_core_files": files["covered"],
        "uncovered_files": files["uncovered"],
        "high_risk_files": files["high_risk"],
        "active_rungs": rungs,
    }
