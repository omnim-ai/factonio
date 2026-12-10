"""The opt-in ``tlc`` Formal Backend: TLA+ specs run by the TLA+ tools in ``$FACTONIO_TLA2TOOLS_JAR`` with ``java`` on
``PATH`` (SANY parse -> bounded TLC simulation, or exhaustive TLC BFS with ``mode: "check"`` -> one TLC replay run per
JSONL trace), staged in a throwaway ``factonio-tlc-*`` temp dir. Config validation, TLA+ literals, the replay modules and the ``.cfg`` files are pure; an
invalid trace (schema or literal) is rejected before the jar is checked or any process starts."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ...verification.formal import (
    DEFAULT_MAX_SAMPLES,
    DEFAULT_MAX_STEPS,
    DEFAULT_SEED,
    TRACE_SCHEMA_VERSION,
    is_identifier,
    parse_and_validate_trace,
)
from ...foundation.git_cli import run_process_captured
from ...foundation.ports import FormalBackendConfig, FormalBackendError, FormalStep, FormalVerifyRequest, FormalVerifyResult

JAR_ENV = "FACTONIO_TLA2TOOLS_JAR"
OUTPUT_TAIL = 2000
UNRUNNABLE_EXIT_CODES = (126, 127)
SIM_CFG = "_ft_sim.cfg"
INVALID_TRACE = "invalid trace: "
INT32 = (-(2 ** 31), 2 ** 31 - 1)  # TLC's integer range

CONFIG_KEYS = frozenset({"schema_version", "spec_path", "module", "init", "next", "invariants", "state_vars",
                         "set_vars", "event_actions", "max_samples", "max_steps", "seed", "mode", "specification",
                         "properties", "check_deadlock"})
MODES = ("simulate", "check")
_REQUIRED = ("spec_path", "module", "invariants", "state_vars", "event_actions")
_TLA_IDENT_RE = re.compile(r"[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*", re.ASCII)
# TLA+ keywords, TLC `.cfg` keywords and built-in constants.
TLA_RESERVED = frozenset({
    "ACTION", "ASSUME", "ASSUMPTION", "AXIOM", "BOOLEAN", "BY", "CASE", "CHOOSE", "CONSTANT", "CONSTANTS",
    "COROLLARY", "DEF", "DEFINE", "DEFS", "DOMAIN", "ELSE", "ENABLED", "EXCEPT", "EXTENDS", "FALSE", "HAVE", "HIDE",
    "IF", "IN", "INSTANCE", "LAMBDA", "LEMMA", "LET", "LOCAL", "MODULE", "NEW", "OBVIOUS", "OMITTED", "ONLY",
    "OTHER", "PICK", "PROOF", "PROPOSITION", "PROVE", "QED", "RECURSIVE", "STATE", "STRING", "SUBSET", "SUFFICES",
    "TAKE", "TEMPORAL", "THEN", "THEOREM", "TRUE", "UNCHANGED", "UNION", "USE", "VARIABLE", "VARIABLES", "WITH",
    "WITNESS", "INIT", "NEXT", "INVARIANT", "INVARIANTS", "PROPERTY", "PROPERTIES", "SPECIFICATION", "CONSTRAINT",
    "CONSTRAINTS", "ACTION_CONSTRAINT", "ACTION_CONSTRAINTS", "SYMMETRY", "VIEW", "ALIAS", "POSTCONDITION",
    "CHECK_DEADLOCK",
})
# Names the generated replay module defines; user identifiers may not shadow them (nor use the `_ft_` prefix).
INTERNAL_NAMES = frozenset({"Match", "ReplayInit", "ReplayNext"})
_DISTINCT_RE = re.compile(r"([0-9][0-9,]*) distinct states found")


def is_tla_identifier(value: Any) -> bool:
    """A TLA+ identifier (ASCII letters / digits / ``_`` with a letter, <= 64 chars) that is no reserved word, no
    ``WF_`` / ``SF_`` fairness prefix and no name of the generated replay module."""
    return (isinstance(value, str) and len(value) <= 64 and bool(_TLA_IDENT_RE.fullmatch(value))
            and value not in TLA_RESERVED and value not in INTERNAL_NAMES
            and not value.startswith(("WF_", "SF_", "_ft_")))


def _ident(value: Any, label: str, *, trace_safe: bool = False) -> str:
    """``value`` when a TLA+ identifier (and, with ``trace_safe``, a name the JSONL trace schema accepts)."""
    if not is_tla_identifier(value) or (trace_safe and not is_identifier(value)):
        raise ValueError(f"{label} must be a non-reserved TLA+ identifier; got {value!r}")
    return str(value)


def _ident_list(value: Any, label: str, *, allow_empty: bool = False, trace_safe: bool = False) -> list[str]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(f"{label} must be a {'' if allow_empty else 'non-empty '}list of TLA+ identifiers")
    if len(set(map(repr, value))) != len(value):
        raise ValueError(f"{label} must hold unique identifiers; got {value!r}")
    return [_ident(v, f"{label} entry", trace_safe=trace_safe) for v in value]


def _spec_path(value: Any, module: str) -> str:
    """A canonical repo-relative POSIX ``.tla`` path (no padding, globs, ``.``/``..``/empty segments) whose file
    stem is ``module`` (TLA+ requires the module name to match its file name)."""
    if not isinstance(value, str) or not value.endswith(".tla") or value.startswith("/"):
        raise ValueError(f"spec_path must be a repo-relative `.tla` file path; got {value!r}")
    bad_char = any(not ("!" <= ch <= "~") or ch in "\\*?[]{}" for ch in value)
    if bad_char or any(seg in ("", ".", "..") for seg in value.split("/")):
        raise ValueError(f"spec_path must be canonical (printable ASCII, no backslashes, globs, empty, '.' or '..' "
                         f"segments); got {value!r}")
    if value.rpartition("/")[2][: -len(".tla")] != module:
        raise ValueError(f"spec_path file stem must equal module {module!r}; got {value!r}")
    return value


def _event_actions(value: Any) -> dict[str, list[str]]:
    """``{event: [arg names]}`` (the Quint shape): ``init`` (no args) is the initial state, every other event names
    the TLA+ action it applies with its args' literals in the declared order."""
    if not isinstance(value, dict) or "init" not in value:
        raise ValueError("event_actions must be an object mapping events to arg-name lists and include `init`")
    out = {}
    for event, args in value.items():
        if event != "init":
            _ident(event, "event_actions event", trace_safe=True)
        out[event] = _arg_names(args, f"event_actions.{event}")
    if out["init"]:
        raise ValueError("event_actions.init must take no args")
    return out


def _arg_names(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not all(is_identifier(a) for a in value) or len(set(value)) != len(value):
        raise ValueError(f"{label} must be a list of unique trace payload field names; got {value!r}")
    return list(value)


def _bound(raw: Mapping[str, Any], key: str, default: int, minimum: int) -> int:
    value = raw.get(key, default)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}; got {value!r}")
    return value


def _shape(raw: Any) -> None:
    if not isinstance(raw, Mapping):
        raise ValueError("tlc trace config must be a mapping")
    if "backend" in raw:
        raise ValueError("tlc trace config options must not repeat `backend`")
    unknown = sorted(str(k) for k in raw if k not in CONFIG_KEYS)
    missing = [k for k in _REQUIRED if k not in raw]
    if unknown or missing:
        raise ValueError(f"tlc trace config unknown key(s) {unknown!r} (`stutter_action` is Quint-only), missing "
                         f"key(s) {missing!r}")
    version = raw.get("schema_version", TRACE_SCHEMA_VERSION)
    if type(version) is not int or version != TRACE_SCHEMA_VERSION:
        raise ValueError(f"trace config schema_version must be {TRACE_SCHEMA_VERSION}")


def validate_tlc_config(raw: Any) -> dict[str, Any]:
    """The canonical ``tlc`` trace config options; ``ValueError`` on any malformed, unsafe or unknown field."""
    _shape(raw)
    module = _ident(raw["module"], "module")
    state_vars = _ident_list(raw["state_vars"], "state_vars", trace_safe=True)
    set_vars = _ident_list(raw.get("set_vars", []), "set_vars", allow_empty=True)
    if not set(set_vars) <= set(state_vars):
        raise ValueError(f"set_vars {sorted(set(set_vars) - set(state_vars))!r} are not state_vars")
    return {
        "schema_version": TRACE_SCHEMA_VERSION,
        "spec_path": _spec_path(raw["spec_path"], module),
        "module": module,
        "init": _ident(raw.get("init", "Init"), "init"),
        "next": _ident(raw.get("next", "Next"), "next"),
        "invariants": _ident_list(raw["invariants"], "invariants"),
        "state_vars": state_vars,
        "set_vars": set_vars,
        "event_actions": _event_actions(raw["event_actions"]),
        "max_samples": _bound(raw, "max_samples", DEFAULT_MAX_SAMPLES, 1),
        "max_steps": _bound(raw, "max_steps", DEFAULT_MAX_STEPS, 1),
        "seed": _bound(raw, "seed", DEFAULT_SEED, 0),
        **_model_check_options(raw),
    }


def _model_check_options(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The non-default ``mode`` / ``specification`` / ``properties`` / ``check_deadlock`` options (defaults are
    omitted so configs without them stay byte-identical); temporal ``properties`` need exhaustive ``mode: "check"``."""
    mode = raw.get("mode", "simulate")
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}; got {mode!r}")
    out: dict[str, Any] = {"mode": mode} if mode != "simulate" else {}
    if "specification" in raw:
        out["specification"] = _ident(raw["specification"], "specification")
    if "properties" in raw:
        if mode != "check":
            raise ValueError('properties (temporal) need mode "check"; simulation does not verify them')
        out["properties"] = _ident_list(raw["properties"], "properties")
    deadlock = raw.get("check_deadlock", True)
    if type(deadlock) is not bool:
        raise ValueError(f"check_deadlock must be a boolean; got {deadlock!r}")
    if not deadlock:
        out["check_deadlock"] = False
    return out


# ---------------------------------------------------------------------------
# Pure TLA+ generation
# ---------------------------------------------------------------------------


def _scalar(value: Any) -> str:
    if isinstance(value, bool):  # before int: bool is an int subclass
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        if not INT32[0] <= value <= INT32[1]:
            raise ValueError(f"integer {value} is outside TLC's 32-bit range")
        return str(value)
    if isinstance(value, str):
        if any(not (" " <= ch <= "~") or ch in '"\\' for ch in value):
            raise ValueError(f"string {value!r} cannot be a TLA+ literal (quotes, backslashes, non-printable chars)")
        return f'"{value}"'
    raise ValueError(f"unsupported TLA+ literal value {value!r} (bool, int, str or a list of them only)")


def tla_literal(value: Any, *, is_set: bool = False) -> str:
    """The TLA+ literal of a bool / 32-bit int / printable-ASCII str without quotes or backslashes, or of a list:
    ``<<...>>`` (elements recursively), or with ``is_set`` a ``{...}`` of same-typed scalars in sorted order."""
    if not isinstance(value, list):
        if is_set:
            raise ValueError(f"set value must be a JSON list; got {value!r}")
        return _scalar(value)
    if not is_set:
        return f"<<{', '.join(tla_literal(item) for item in value)}>>"
    if len({type(item) for item in value}) > 1:
        raise ValueError(f"set {value!r} mixes element types")
    for item in value:
        _scalar(item)  # rejects nested lists and other unhashable or unsupported elements before sorting
    return "{" + ", ".join(_scalar(item) for item in sorted(set(value))) + "}"


def _match(record: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    state = record["state"]
    unknown = sorted(k for k in state if k not in config["state_vars"])
    if unknown:
        raise ValueError(f"trace state key(s) {unknown!r} are not config state_vars")
    terms = [f"{var} = {tla_literal(state[var], is_set=var in config['set_vars'])}"
             for var in config["state_vars"] if var in state]
    return " /\\ ".join(terms) if terms else "TRUE"


def _action(record: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    event, declared = record["event"], config["event_actions"].get(record["event"])
    if event == "init" or declared is None:
        raise ValueError(f"trace event {event!r} is not a declared non-init event_actions transition")
    if set(record["args"]) != set(declared):
        raise ValueError(f"trace event {event!r} args {sorted(record['args'])!r} != declared {sorted(declared)!r}")
    if not declared:
        return event
    return f"{event}({', '.join(tla_literal(record['args'][name]) for name in declared)})"


def tla_replay_module(name: str, trace_id: str, records: Sequence[Mapping[str, Any]],
                      config: Mapping[str, Any]) -> str:
    """The replay module ``name`` of one trace: ``ReplayInit`` matches record 1 under the spec's init and each
    ``ReplayNext`` disjunct applies record ``k + 1``'s action with literal args and matches its state; once the trace
    is replayed it stutters, so a diverging step is a TLC deadlock."""
    if not records or records[0]["event"] != "init":
        raise ValueError(f"trace {trace_id!r} must start with the `init` event")
    count, state_vars = len(records), [*config["state_vars"], "_ft_k"]
    cases = "\n    [] ".join(f"i = {i} -> {_match(r, config)}" for i, r in enumerate(records, 1))
    steps = [f"  \\/ /\\ _ft_k = {k}\n     /\\ {_action(r, config)}\n     /\\ _ft_k' = {k + 1}\n"
             f"     /\\ Match({k + 1})'" for k, r in enumerate(records[1:], 1)]
    steps.append(f"  \\/ /\\ _ft_k = {count}\n     /\\ UNCHANGED <<{', '.join(state_vars)}>>")
    # Integers (a superset of Naturals) parses negative literals.
    return (f"---- MODULE {name} ----\n\\* Generated by factonio (trace {trace_id}, schema v{TRACE_SCHEMA_VERSION}); "
            f"do not edit.\nEXTENDS {config['module']}, Integers, Sequences\n\nVARIABLE _ft_k\n\n"
            f"Match(i) ==\n    CASE {cases}\n    [] OTHER -> FALSE\n\n"
            f"ReplayInit == {config['init']} /\\ _ft_k = 1 /\\ Match(1)\n\n"
            f"ReplayNext ==\n" + "\n".join(steps) + "\n====\n")


def tla_cfg(init: str, next_: str, invariants: Sequence[str]) -> str:
    """A TLC ``.cfg``: ``INIT``, ``NEXT`` and one ``INVARIANT`` line per invariant."""
    return f"INIT {init}\nNEXT {next_}\n" + "".join(f"INVARIANT {inv}\n" for inv in invariants)


def tlc_model_cfg(config: Mapping[str, Any]) -> str:
    """The model-check `SIM_CFG`: `tla_cfg` of ``init`` / ``next``, or ``SPECIFICATION`` (never both) plus the
    invariants, one ``PROPERTY`` line per property and ``CHECK_DEADLOCK FALSE`` when deadlock checking is off. Replay
    ``.cfg`` files never get these: a diverging replay step must stay a TLC deadlock."""
    if "specification" not in config:
        cfg = tla_cfg(config["init"], config["next"], config["invariants"])
    else:
        cfg = f"SPECIFICATION {config['specification']}\n" + "".join(f"INVARIANT {i}\n" for i in config["invariants"])
    cfg += "".join(f"PROPERTY {prop}\n" for prop in config.get("properties", ()))
    return cfg + ("CHECK_DEADLOCK FALSE\n" if config.get("check_deadlock") is False else "")


def tlc_replay_files(text: str, config: Mapping[str, Any]) -> tuple[dict[str, str], list[int], tuple[int, int]]:
    """``(file name -> text, record count per replay run, (trace_count, record_count))`` of every replay module and
    ``.cfg`` for the JSONL ``text``; ``ValueError`` on an invalid trace or an unsupported literal."""
    parsed = parse_and_validate_trace(text, allowed_events=config["event_actions"], state_vars=config["state_vars"])
    files: dict[str, str] = {}
    counts = []
    for idx, (trace_id, records) in enumerate(parsed["traces"].items(), 1):
        name = f"_ft_replay_{idx}"
        files[f"{name}.tla"] = tla_replay_module(name, trace_id, records, config)
        files[f"{name}.cfg"] = tla_cfg("ReplayInit", "ReplayNext", config["invariants"])
        counts.append(len(records))
    return files, counts, (parsed["trace_count"], parsed["record_count"])


def tlc_argv(jar: str, step: str, target: str, config: Mapping[str, Any]) -> list[str]:
    """The ``java -cp <jar>`` argv of a ``sany`` / ``tlc`` (bounded simulation, or exhaustive BFS with ``mode:
    "check"``, judged by its exit code alone) / ``replay`` step on ``target``."""
    if step == "sany":
        return ["java", "-cp", jar, "tla2sany.SANY", target]
    base = ["java", "-cp", jar, "tlc2.TLC", "-workers", "1", "-cleanup"]
    if step == "tlc" and config.get("mode") == "check":
        return [*base, "-config", SIM_CFG, target]
    if step == "tlc":
        return [*base, "-simulate", f"num={config['max_samples']}", "-depth", str(config["max_steps"]), "-seed",
                str(config["seed"]), "-config", SIM_CFG, target]
    return [*base, "-config", f"{target[: -len('.tla')]}.cfg", target]


def distinct_states(stdout: str) -> Optional[int]:
    """The last ``<n> distinct states found`` count TLC printed (``None``: none)."""
    found = _DISTINCT_RE.findall(stdout)
    return int(found[-1].replace(",", "")) if found else None


def resolve_jar(env: Mapping[str, str]) -> tuple[Optional[str], Optional[str]]:
    """``(jar, None)`` when ``env``'s `JAR_ENV` is an absolute path to a regular file, else ``(None, error)``."""
    jar = env.get(JAR_ENV) or ""
    if not jar or "\0" in jar or not os.path.isabs(jar):
        return None, f"${JAR_ENV} must be an absolute path to tla2tools.jar; got {jar!r}"
    try:
        regular = stat.S_ISREG(os.stat(jar).st_mode)
    except OSError:
        regular = False
    return (jar, None) if regular else (None, f"${JAR_ENV} {jar!r} is missing or not a regular file")


# ---------------------------------------------------------------------------
# Execution (thin shell)
# ---------------------------------------------------------------------------


def _step(name: str, res: Mapping[str, Any], records: Optional[int] = None) -> tuple[FormalStep, Optional[str]]:
    """The step of a spawn result and its error; a replay run must also report >= ``records`` distinct states."""
    code, timed_out, out, err = res["exit_code"], bool(res["timed_out"]), res["stdout"], res["stderr"]
    unrunnable = timed_out or code in UNRUNNABLE_EXIT_CODES
    error = None
    if code != 0 or unrunnable:
        error = f"tlc {name} failed (exit {code}): " + ("timed out" if timed_out else (out + err)[-OUTPUT_TAIL:].strip())
    elif records is not None and (distinct_states(out) or 0) < records:
        error = (f"tlc {name} rejected the trace: its output lacks `<n> distinct states found` with n >= its "
                 f"{records} records (got {distinct_states(out)}; the recorded init matches no initial state)")
    return FormalStep(name, code, error is None, timed_out, unrunnable, out, err), error


class TlcFormalBackend:
    id = "tlc"
    engine = "tlc"
    spec_suffix = ".tla"

    def validate_config(self, raw: Mapping[str, Any]) -> FormalBackendConfig:
        """`validate_tlc_config` of ``raw`` (which must not repeat ``backend``)."""
        return FormalBackendConfig(self.id, validate_tlc_config(raw))

    def _checked(self, config: FormalBackendConfig) -> dict[str, Any]:
        """The plain options of ``config``; `FormalBackendError` unless it is this backend's validated config."""
        if not isinstance(config, FormalBackendConfig) or config.backend != self.id:
            raise FormalBackendError("the tlc backend refuses a config for another backend")
        options = {k: v for k, v in config.to_dict().items() if k != "backend"}
        try:
            valid = self.validate_config(options) == config
        except ValueError:
            valid = False
        if not valid:
            raise FormalBackendError("the tlc backend refuses an unvalidated trace config")
        return options

    def verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        """Generate every replay module from the validated trace, then resolve the jar, and only then spawn
        ``sany`` -> ``tlc`` -> one ``replay`` per trace in a temp dir that is always removed, stopping at the first
        failed step."""
        config = self._checked(request.config)
        spec = config["spec_path"].rpartition("/")[2]
        if spec not in request.sources:
            return self._result((), (0, 0), (f"spec {spec} is not among the staged sources",))
        files: dict[str, str] = {}
        records: list[int] = []
        counts = (0, 0)
        if request.trace_text is not None:
            try:
                files, records, counts = tlc_replay_files(request.trace_text, config)
            except ValueError as exc:
                return self._result((), counts, (f"{INVALID_TRACE}{exc}",), trace_ok=False)
        if request.model_check:
            files[SIM_CFG] = tlc_model_cfg(config)
        clash = sorted(set(files) & set(request.sources))
        if clash:
            return self._result((), counts, (f"staged sources {clash!r} clash with generated files",))
        jar, jar_error = resolve_jar(os.environ if request.env is None else request.env)
        if jar is None:
            return self._result((), counts, (f"tlc could not run: {jar_error}",), unrunnable=True)
        plan = self._plan(jar, spec, config, request, records)
        with tempfile.TemporaryDirectory(prefix="factonio-tlc-") as tmp:
            for name, text in {**request.sources, **files}.items():
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            steps, errors = self._run(plan, Path(tmp), request)
        return self._result(tuple(steps), counts, tuple(errors))

    @staticmethod
    def _plan(jar: str, spec: str, config: Mapping[str, Any], request: FormalVerifyRequest,
              records: Sequence[int]) -> list[tuple[str, list[str], Optional[int]]]:
        plan: list[tuple[str, list[str], Optional[int]]] = []
        if request.syntax_check:
            plan.append(("sany", tlc_argv(jar, "sany", spec, config), None))
        if request.model_check:
            plan.append(("tlc", tlc_argv(jar, "tlc", spec, config), None))
        plan += [("replay", tlc_argv(jar, "replay", f"_ft_replay_{i}.tla", config), n)
                 for i, n in enumerate(records, 1)]
        return plan

    @staticmethod
    def _run(plan: Sequence[tuple[str, list[str], Optional[int]]], tmp: Path,
             request: FormalVerifyRequest) -> tuple[list[FormalStep], list[str]]:
        steps: list[FormalStep] = []
        for name, argv, records in plan:
            step, error = _step(name, run_process_captured(argv, tmp, request.timeout, request.env), records)
            steps.append(step)
            if error is not None:
                return steps, [error]
        return steps, []

    def _result(self, steps: tuple[FormalStep, ...], counts: tuple[int, int], errors: tuple[str, ...], *,
                trace_ok: Optional[bool] = None, unrunnable: bool = False) -> FormalVerifyResult:
        model = next((s.ok for s in steps if s.name == "tlc"), None)
        replays = [s.ok for s in steps if s.name == "replay"]
        if replays:
            trace_ok = all(replays)
        unrunnable = unrunnable or any(s.unrunnable for s in steps)
        return FormalVerifyResult(not errors, self.id, self.engine, steps, model, trace_ok, *counts, errors,
                                  unrunnable)
