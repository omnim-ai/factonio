"""Pure core of the advisory stateful-core `formal_spec` gap detection in `harness audit` (`stateful_core` schema v1).

`stateful_stack`, `stateful_signals`, `stateful_flagged` and `stateful_core_report` take strings and mappings and return
deterministic dicts (no I/O). The read-only shell `loosening.audit_stateful_core` lists and reads the files next to the
other `formal_spec` audit. The block is advisory only: it never changes an audit's drift verdict or exit code.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from .schema import SKIP_DIRS, any_match, gap_waiver_label, pruned_path_filter, str_list

STATEFUL_CORE_SCHEMA_VERSION = 1
MAX_STATEFUL_SCAN_FILES = 4000
MAX_STATEFUL_READ_BYTES = 131072
STATEFUL_GAP = "formal_spec"
SIGNAL_ORDER: tuple[str, ...] = ("path_token", "state_type", "transition_table", "transition_fn")
_STATE_SIGNALS = frozenset({"path_token", "state_type"})
_TRANSITION_SIGNALS = frozenset({"transition_table", "transition_fn"})

STACK_BY_SUFFIX: dict[str, str] = {
    ".py": "python", ".js": "js_ts", ".mjs": "js_ts", ".cjs": "js_ts", ".ts": "js_ts", ".mts": "js_ts",
    ".cts": "js_ts", ".go": "go", ".rs": "rust",
}
_JS_TS_EXTS = ("js", "mjs", "cjs", "ts", "mts", "cts")
EXCLUDED_DIRS = frozenset({
    "test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures", "examples", "example", "e2e", "benches",
    "bench", "vendor", "third_party", "node_modules", "dist", "build", "target", "docs",
})
_EXCLUDED_NAME = re.compile(
    r"test_.*\.py|.*_test\.py|conftest\.py|.*_test\.go|.*_pb2\.py|.*\.pb\.go|.*\.d\.ts"
    rf"|.*\.(?:test|spec)\.(?:{'|'.join(_JS_TS_EXTS)})"
    rf"|.*\.generated\.(?:py|go|rs|{'|'.join(_JS_TS_EXTS)})"
)
PATH_TOKENS = frozenset({
    "fsm", "statemachine", "consensus", "raft", "paxos", "ledger", "lease", "mutex", "lock", "locks", "locking",
    "transition", "transitions", "saga", "workflow", "workflows", "orchestrator", "orchestration", "reconciler",
    "scheduler", "lifecycle",
})
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_STATE_SUFFIXES = ("State", "Status", "Phase", "Stage")
_TRANSITION_FN_NAMES = frozenset({
    "next_state", "nextState", "apply_event", "applyEvent", "advance_state", "advanceState", "set_state", "setState",
    "change_state", "changeState",
})
_GO_EXPORTED_FN_NAMES = frozenset({"NextState", "ApplyEvent", "SetState"})
_ENUM_BASE = re.compile(r"[\w.]*Enum")

# Every pattern is anchored at a line start (re.M) and captures one identifier: the name rules live in predicates
# below, so no pattern nests unbounded quantifiers around an identifier (linear on the bounded prefix).
_PY_CLASS = re.compile(r"^[ \t]*class[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*\((?P<bases>[^)\n]*)\)", re.M)
_PY_ASSIGN = re.compile(r"^[ \t]*(?P<name>[A-Za-z_]\w*)[ \t]*(?::[^=\n]*)?=(?!=)", re.M)
_PY_DEF = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*\(", re.M)
_JS_ID = r"[A-Za-z_$][\w$]*"
_JS_EXPORT = r"(?:export[ \t]+)?(?:declare[ \t]+)?"
_JS_ENUM = re.compile(rf"^[ \t]*{_JS_EXPORT}(?:const[ \t]+)?enum[ \t]+(?P<name>{_JS_ID})", re.M)
_JS_TYPE = re.compile(rf"^[ \t]*{_JS_EXPORT}type[ \t]+(?P<name>{_JS_ID})[ \t]*(?:<[^>\n]*>)?[ \t]*=", re.M)
_JS_ASSIGN = re.compile(rf"^[ \t]*{_JS_EXPORT}(?:const|let|var)[ \t]+(?P<name>{_JS_ID})[ \t]*(?::[^=\n]*)?=(?!=)", re.M)
_JS_FUNCTION = re.compile(
    rf"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function[ \t]*\*?[ \t]*(?P<name>{_JS_ID})", re.M
)
# An arrow needs `=>` after its parameter list (one nesting level, may span lines): `= (x)` alone is a value.
_JS_PARAMS = r"\((?:[^()]|\([^()]*\))*\)"
_JS_ARROW = re.compile(
    rf"^[ \t]*(?:export[ \t]+)?(?:const|let|var)[ \t]+(?P<name>{_JS_ID})[ \t]*(?::[^=\n]*)?=[ \t]*(?:async\b[ \t]*)?"
    rf"(?:function\b|{_JS_ID}[ \t]*=>|(?:<[^>\n]*>[ \t]*)?{_JS_PARAMS}[ \t]*(?::[^=\n]*)?=>)", re.M
)
_JS_METHOD = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|static|async|override|readonly|get|set)[ \t]+)*"
    rf"(?P<name>{_JS_ID})[ \t]*(?:<[^>\n]*>)?[ \t]*\([^)\n]*\)[ \t]*(?::[^{{\n]*)?\{{", re.M
)
_GO_TYPE = re.compile(
    r"^[ \t]*type[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]+(?:u?int(?:8|16|32|64)?|uintptr|byte|rune|string)[ \t]*(?:$|//|/\*|;)",
    re.M,
)
_NEWLINE = re.compile(r"\r\n?")
_GO_MAP = re.compile(r"^[ \t]*(?:var[ \t]+)?(?P<name>[A-Za-z_]\w*)[ \t]*:?=[ \t]*map\[", re.M)
_GO_FUNC = re.compile(r"^func[ \t]*(?:\([^)\n]*\)[ \t]*)?(?P<name>[A-Za-z_]\w*)[ \t]*[(\[]", re.M)
_RS_VIS = r"(?:pub(?:\([^)\n]*\))?[ \t]+)?"
_RS_ENUM = re.compile(rf"^[ \t]*{_RS_VIS}enum[ \t]+(?P<name>[A-Za-z_]\w*)", re.M)
_RS_BIND = re.compile(rf"^[ \t]*{_RS_VIS}(?:const|static|let)[ \t]+(?:mut[ \t]+)?(?P<name>[A-Za-z_]\w*)[ \t]*[:=]", re.M)
_RS_FN = re.compile(
    rf"^[ \t]*{_RS_VIS}(?:(?:const|async|unsafe|extern(?:[ \t]+\"[^\"\n]*\")?)[ \t]+)*fn[ \t]+(?P<name>[A-Za-z_]\w*)",
    re.M,
)

_Rule = tuple[re.Pattern[str], Callable[[re.Match[str]], bool]]


def _named(pred: Callable[[str], bool]) -> Callable[[re.Match[str]], bool]:
    return lambda m: pred(m.group("name"))


def _state_name(name: str) -> bool:
    return name.endswith(_STATE_SUFFIXES)


def _table_name(name: str) -> bool:
    return name.endswith(("TRANSITIONS", "Transitions", "transitions"))


def _fn_name(name: str) -> bool:
    return name.startswith("transition") or name in _TRANSITION_FN_NAMES


def _go_fn_name(name: str) -> bool:
    return _fn_name(name) or name.startswith("Transition") or name in _GO_EXPORTED_FN_NAMES


def _py_state_class(m: re.Match[str]) -> bool:
    bases = [b.strip() for b in m.group("bases").split(",")]
    return any(s in m.group("name") for s in _STATE_SUFFIXES) and any(_ENUM_BASE.fullmatch(b) for b in bases)


_RULES: dict[str, dict[str, tuple[_Rule, ...]]] = {
    "python": {
        "state_type": ((_PY_CLASS, _py_state_class),),
        "transition_table": ((_PY_ASSIGN, _named(_table_name)),),
        "transition_fn": ((_PY_DEF, _named(_fn_name)),),
    },
    "js_ts": {
        "state_type": ((_JS_ENUM, _named(_state_name)), (_JS_TYPE, _named(_state_name))),
        "transition_table": ((_JS_ASSIGN, _named(_table_name)),),
        "transition_fn": ((_JS_FUNCTION, _named(_fn_name)), (_JS_ARROW, _named(_fn_name)),
                          (_JS_METHOD, _named(_fn_name))),
    },
    "go": {
        "state_type": ((_GO_TYPE, _named(_state_name)),),
        "transition_table": ((_GO_MAP, _named(_table_name)),),
        "transition_fn": ((_GO_FUNC, _named(_go_fn_name)),),
    },
    "rust": {
        "state_type": ((_RS_ENUM, _named(_state_name)),),
        "transition_table": ((_RS_BIND, _named(_table_name)),),
        "transition_fn": ((_RS_FN, _named(_fn_name)),),
    },
}


def stateful_stack(path: str, *, regenerable_dirs: Sequence[str] = ()) -> Optional[str]:
    """The stack (``python`` / ``js_ts`` / ``go`` / ``rust``) of an eligible repo-relative POSIX ``path``, else
    ``None``: a scanned suffix (never ``.tsx`` / ``.jsx`` / ``.d.ts``), no dot segment, no excluded / harness skip /
    ``regenerable_dirs`` directory, and no test / generated file name."""
    parts = path.split("/")
    name = parts[-1]
    if not name or any(not p or p.startswith(".") for p in parts):
        return None
    if not EXCLUDED_DIRS.isdisjoint(parts[:-1]) or pruned_path_filter(SKIP_DIRS, regenerable_dirs)(path):
        return None
    stack = STACK_BY_SUFFIX.get(Path(name).suffix)
    if stack is None or _EXCLUDED_NAME.fullmatch(name):
        return None
    return stack


def _words(segment: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(segment)]


def has_path_token(path: str) -> bool:
    """Whether a whole word of a directory segment or the file stem is a stateful-core token (or ``state machine``)."""
    parts = path.split("/")
    for segment in [*parts[:-1], Path(parts[-1]).stem]:
        words = _words(segment)
        if not PATH_TOKENS.isdisjoint(words) or " state machine " in f" {' '.join(words)} ":
            return True
    return False


def _first_line(text: str, rules: Sequence[_Rule]) -> Optional[int]:
    best: Optional[int] = None
    for pattern, pred in rules:
        for match in pattern.finditer(text):
            if pred(match):
                line = text.count("\n", 0, match.start()) + 1
                best = line if best is None else min(best, line)
                break
    return best


def stateful_signals(path: str, stack: str, text: str) -> list[dict[str, Any]]:
    """Every stateful-core signal of ``text`` (a ``stack`` file at ``path``) in `SIGNAL_ORDER`: ``line`` is the
    1-based line of the first match (``None`` for ``path_token``). ``[]`` for an unknown ``stack``."""
    rules = _RULES.get(stack)
    if rules is None:
        return []
    text = _NEWLINE.sub("\n", text)  # CRLF / CR files keep the LF line numbers and `$` anchors
    signals: list[dict[str, Any]] = []
    if has_path_token(path):
        signals.append({"signal": "path_token", "line": None})
    for kind in SIGNAL_ORDER[1:]:
        line = _first_line(text, rules[kind])
        if line is not None:
            signals.append({"signal": kind, "line": line})
    return signals


def stateful_flagged(signals: Sequence[Mapping[str, Any]]) -> bool:
    """The flag rule: at least one transition signal AND at least one state signal."""
    kinds = {s["signal"] for s in signals}
    return bool(kinds & _TRANSITION_SIGNALS) and bool(kinds & _STATE_SIGNALS)


def _rationale(signals: Sequence[Mapping[str, Any]]) -> str:
    parts = [s["signal"] if s["line"] is None else f"{s['signal']} (line {s['line']})" for s in signals]
    return (", ".join(parts) + ": likely stateful core with no formal_spec covers glob or honored formal_spec "
            "gap waiver")


def _matching_waiver(path: str, stack: str, waivers: Sequence[Mapping[str, Any]]) -> Optional[str]:
    for waiver in waivers:
        if waiver.get("gap") != STATEFUL_GAP or waiver.get("stack") not in (None, stack):
            continue
        if "paths" not in waiver or any_match(str_list(waiver["paths"]), path):
            return gap_waiver_label(waiver)
    return None


def stateful_core_report(
    texts: Mapping[str, str], *, formal_hooks: Sequence[tuple[str, Sequence[str]]],
    waivers: Sequence[Mapping[str, Any]], unhonored: Sequence[str], scanned: int, truncated: bool,
    regenerable_dirs: Sequence[str] = (),
) -> dict[str, Any]:
    """The `stateful_core` schema-v1 block for the scanned ``texts`` (path -> bounded prefix): each flagged file in
    exactly one of ``covered`` (a ``formal_hooks`` ``covers`` glob matches), ``waived`` (an honored ``formal_spec``
    waiver of ``waivers`` matches) or ``gaps``, each sorted by ``path``. Never echoes source text or waiver
    ``reason``."""
    gaps: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []
    for path in sorted(texts):
        stack = stateful_stack(path, regenerable_dirs=regenerable_dirs)
        if stack is None:
            continue
        signals = stateful_signals(path, stack, texts[path])
        if not stateful_flagged(signals):
            continue
        hooks = sorted({name for name, covers in formal_hooks if any_match(covers, path)})
        label = None if hooks else _matching_waiver(path, stack, waivers)
        if hooks:
            covered.append({"path": path, "stack": stack, "hooks": hooks})
        elif label is not None:
            waived.append({"path": path, "stack": stack, "waiver": label})
        else:
            gaps.append({"path": path, "stack": stack, "signals": signals, "rationale": _rationale(signals)})
    return {
        "schema_version": STATEFUL_CORE_SCHEMA_VERSION,
        "gap": STATEFUL_GAP,
        "severity": "advisory",
        "blocking": False,
        "scanned_files": scanned,
        "scan_truncated": truncated,
        "gaps": gaps,
        "covered": covered,
        "waived": waived,
        "unhonored_waivers": sorted(set(unhonored)),
    }
