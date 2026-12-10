#!/usr/bin/env python3
"""Feature-flag lifecycle audit (standalone, stdlib only): writes a schema-1 `flag_audit` report.

Materialized by `hermes factonio harness flag-starter` as `.factonio/flag_audit_check.py` next to the
`.factonio/flags.json` flag registry.

Usage:
    python3 .factonio/flag_audit_check.py [--root .] [--registry .factonio/flags.json]
                                          [--out build/factonio/flag-audit.json] [--as-of YYYY-MM-DD]
                                          [--telemetry PATH]... [--eval-log PATH]...
                                          [--require-runtime-proof]

Relative ``--registry`` / ``--out`` paths resolve against ``--root``. The registry is a Factonio v1 registry
(``{"schema_version": 1, "flags": [{"key", "status", "owner"?, "expires_at"?, "default"?, "description"?}],
"lookup_patterns"?: [regex]}``), a CNCF OpenFeature CLI manifest (``flags`` entries with ``flagType`` and
``defaultValue``) or a CNCF flagd ``flags.json`` (``flags`` entries with ``state``, ``variants`` and
``defaultVariant``); OpenFeature CLI / flagd flags are ``active`` and have no owner.

The scan covers git-tracked plus untracked non-ignored files (a directory walk outside git) with a source
extension, skipping vendored / build directories, symlinks (also as parent directories) and files over 1 MiB. Each
OpenFeature lookup whose whole key argument is a string literal (Python, JS/TS incl. React hooks, Go, Rust; never an
interpolated ``${...}`` template) or, in Python only, a bare identifier bound exactly once in the same module to a
plain string literal, or a registry ``lookup_patterns`` match (exactly one capture group: the key) is one reference;
every other non-empty built-in key argument in a non-test file (an interpolated template, a dotted name, a call, a
concatenation, any JS/TS, Go or Rust identifier, an ambiguous or unknown Python name) is a sorted
``dynamic_references`` entry. Test files only count towards ``tested_on`` /
``tested_off`` through ``factonio-flag: <key>=on|off`` markers and towards ``undeclared_references``.

Runtime evaluation proof: each repeatable ``--telemetry`` file is OTLP/JSON (one document, else one per non-blank line)
whose ``feature_flag.evaluation`` log records, span events and dedicated spans are evaluations; each repeatable
``--eval-log`` file holds ``{"key", "value"?, "variant"?}`` lines. `branch_proof` turns them into ``tested_on`` /
``tested_off``, OR-ed with the markers unless ``--require-runtime-proof`` ignores the markers.

``as_of`` is ``--as-of``, else ``SOURCE_DATE_EPOCH`` (UTC date), else today (UTC). Output is sorted and
byte-identical across runs, written atomically (parent directories created).

Exit 0 whenever a report is written (findings included: the `flag_audit` Report Parser judges them); 2 with nothing
written and a message on stderr for a usage error, an invalid registry or invalid runtime evidence. Read-only
towards git (every probe uses ``--no-optional-locks``).
"""

from __future__ import annotations

import argparse
import ast
import bisect
import datetime
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata
import warnings
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple, Union

SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1024 * 1024
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
EXTENSIONS = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".go", ".rs")
SKIP_DIRS = frozenset({".git", ".factonio", "node_modules", "vendor", "target", "dist", "build", ".venv", "venv",
                       "__pycache__"})
STATUSES = ("active", "permanent", "stale", "expired")
KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_PATTERNS = 32
MAX_PATTERN_CHARS = 512
OPENFEATURE_TYPES = ("boolean", "string", "integer", "float", "number", "object")
FLAGD_STATES = ("ENABLED", "DISABLED")
TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec"})
_TEST_NAME_RE = re.compile(r"(test_.*\.py|.*_test\.(py|go)|.*\.(test|spec)\.[^.]+)")
MARKER_RE = re.compile(r"factonio-flag:\s*([^\s=]+)=(on|off)\b")
EVALUATION_EVENT = "feature_flag.evaluation"
ANY_VALUE_FIELDS = frozenset({"stringValue", "boolValue", "intValue", "doubleValue", "arrayValue", "kvlistValue",
                              "bytesValue"})
ON_TOKENS = frozenset({"on", "true", "enabled"})
OFF_TOKENS = frozenset({"off", "false", "disabled"})
_INT_STRING_RE = re.compile(r"-?[0-9]{1,4300}")  # int() rejects longer decimal strings

_KEY = r"""(?P<q>["'`])(?P<key>[^"'`\\\r\n]+)(?P=q)"""
# Each call head ends right before the key argument; `BUILTIN_LOOKUPS` appends the string-literal key to it.
CALL_HEADS: Dict[str, Tuple[str, ...]] = {
    "python": (r"\.get_(?:boolean|string|integer|float|object)_value(?:_details)?\(\s*",),
    "js_ts": (r"\.get(?:Boolean|String|Number|Object)Value(?:Details)?\(\s*",
              r"\buse(?:Boolean|String|Number|Object)FlagValue\(\s*", r"\buseFlag\(\s*"),
    "go": (r"\.(?:Boolean|String|Int|Float|Object)Value(?:Details)?\(\s*[^,;\n]*?,\s*",),
    "rust": (r"\.get_(?:bool|string|int|float|struct)_value(?:_details)?\(\s*",),
}
BUILTIN_LOOKUPS: Dict[str, Tuple["re.Pattern[str]", ...]] = {
    stack: tuple(re.compile(head + _KEY) for head in heads) for stack, heads in CALL_HEADS.items()}
HEAD_LOOKUPS: Dict[str, Tuple["re.Pattern[str]", ...]] = {
    stack: tuple(map(re.compile, heads)) for stack, heads in CALL_HEADS.items()}
EXT_STACK = {".py": "python", ".go": "go", ".rs": "rust", **{e: "js_ts" for e in EXTENSIONS[1:9]}}
MAX_EXPRESSION_CHARS = 120
MAX_ARGUMENT_CHARS = 4096  # an unclosed call never scans past this window
_STRING = r"""(?:"(?:[^"\\\n\0]|\\[^\n\0])*"|'(?:[^'\\\n\0]|\\[^\n\0])*'|`(?:[^`\\\0]|\\[^\0])*`)"""
_ARG_TOKEN_RE = re.compile(_STRING + r"|[()\[\]{},;\0]")
_PLAIN_LITERAL_RE = re.compile(_KEY)


class RegistryError(ValueError):
    """An invalid registry or argument: exit 2, nothing written."""


Scalar = Union[bool, str, int, float]


class Flag(NamedTuple):
    key: str
    status: str
    owner: Optional[str]
    expires_at: Optional[str]
    has_default: bool
    default: Optional[Scalar] = None
    default_variant: Optional[str] = None


class Registry(NamedTuple):
    flags: Dict[str, Flag]
    patterns: Tuple["re.Pattern[str]", ...]


# --- pure core: registry ---------------------------------------------------------------------------------------

def _no_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise RegistryError(f"duplicate JSON object key {key!r}")
        out[key] = value
    return out


def _reject_constant(token: str) -> Any:
    raise RegistryError(f"non-finite JSON number {token}")


def scalar(value: Any) -> Optional[Scalar]:
    """``value`` when it is a bool, a string, an int or a finite float, else ``None``."""
    if isinstance(value, (bool, str)) or _is_finite_number(value):
        return value
    return None


def parse_date(value: Any, what: str) -> str:
    """A ``YYYY-MM-DD`` calendar date string, else `RegistryError`."""
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise RegistryError(f"{what} must be a YYYY-MM-DD date")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise RegistryError(f"{what} must be a valid calendar date") from None
    return value


def _optional_text(entry: Dict[str, Any], name: str, what: str) -> Optional[str]:
    value = entry.get(name)
    if name in entry and (not isinstance(value, str) or "\0" in value):
        raise RegistryError(f"{what}.{name} must be a string without NUL")
    return value


def _lifecycle(entry: Dict[str, Any], what: str) -> Tuple[Optional[str], Optional[str]]:
    """The optional ``owner`` and ``expires_at`` of a registry entry."""
    expires_at = parse_date(entry["expires_at"], f"{what}.expires_at") if "expires_at" in entry else None
    return _optional_text(entry, "owner", what), expires_at


def _v1_flag(entry: Any, index: int) -> Flag:
    what = f"flags[{index}]"
    if not isinstance(entry, dict):
        raise RegistryError(f"{what} must be an object")
    key = entry.get("key")
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        raise RegistryError(f"{what}.key must match {KEY_RE.pattern}")
    if entry.get("status") not in STATUSES:
        raise RegistryError(f"{what}.status must be one of {', '.join(STATUSES)}")
    _optional_text(entry, "description", what)
    owner, expires_at = _lifecycle(entry, what)
    return Flag(key, entry["status"], owner, expires_at, entry.get("default") is not None, scalar(entry.get("default")))


def _openfeature_flag(key: str, entry: Dict[str, Any]) -> Flag:
    owner, expires_at = _lifecycle(entry, f"flags.{key}")
    return Flag(key, "active", owner, expires_at, entry["defaultValue"] is not None, scalar(entry["defaultValue"]))


def _flagd_flag(key: str, entry: Dict[str, Any]) -> Flag:
    owner, expires_at = _lifecycle(entry, f"flags.{key}")
    default = entry["variants"].get(entry["defaultVariant"])
    return Flag(key, "active", owner, expires_at, default is not None, scalar(default), entry["defaultVariant"])


def _is_openfeature(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("flagType") in OPENFEATURE_TYPES and "defaultValue" in entry


def _is_flagd(entry: Any) -> bool:
    return (isinstance(entry, dict) and entry.get("state") in FLAGD_STATES and isinstance(entry.get("variants"), dict)
            and isinstance(entry.get("defaultVariant"), str))


def _foreign_flags(flags: Any) -> List[Flag]:
    """An OpenFeature CLI or flagd ``flags`` object: every entry of one format, keys non-blank without NUL."""
    if not isinstance(flags, dict) or not flags:
        raise RegistryError("schema_version must be the integer 1 (or flags an OpenFeature CLI / flagd object)")
    for fmt, matches, build in (("OpenFeature CLI", _is_openfeature, _openfeature_flag),
                                ("flagd", _is_flagd, _flagd_flag)):
        if all(map(matches, flags.values())):
            if any(not key.strip() or "\0" in key for key in flags):
                raise RegistryError(f"{fmt} flag keys must be non-blank without NUL")
            return [build(key, entry) for key, entry in flags.items()]
    raise RegistryError("flags must be all OpenFeature CLI (flagType, defaultValue) or all flagd (state, variants, "
                        "defaultVariant) entries")


def _v1_flags(doc: Dict[str, Any]) -> List[Flag]:
    if type(doc["schema_version"]) is not int or doc["schema_version"] != SCHEMA_VERSION:
        raise RegistryError(f"schema_version must be the integer {SCHEMA_VERSION}")
    if not isinstance(doc.get("flags"), list):
        raise RegistryError("flags must be a list")
    return [_v1_flag(entry, i) for i, entry in enumerate(doc["flags"])]


def compile_patterns(patterns: Any) -> Tuple["re.Pattern[str]", ...]:
    """The validated ``lookup_patterns``: a list of at most 32 regexes of at most 512 characters, each with exactly
    one capture group."""
    if not isinstance(patterns, list) or len(patterns) > MAX_PATTERNS:
        raise RegistryError(f"lookup_patterns must be a list of at most {MAX_PATTERNS} regexes")
    out = []
    for i, pattern in enumerate(patterns):
        if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN_CHARS:
            raise RegistryError(f"lookup_patterns[{i}] must be a non-empty string of at most {MAX_PATTERN_CHARS} chars")
        try:
            compiled = re.compile(pattern)
        except (re.error, RecursionError, OverflowError) as exc:
            raise RegistryError(f"lookup_patterns[{i}] is not a valid regex: {exc}") from None
        if compiled.groups != 1:
            raise RegistryError(f"lookup_patterns[{i}] must have exactly one capture group")
        out.append(compiled)
    return tuple(out)


def parse_registry(text: str) -> Registry:
    """The validated registry ``text``; `RegistryError` on any deviation."""
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise RegistryError(f"not valid JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise RegistryError("must be a JSON object")
    flags = _v1_flags(doc) if "schema_version" in doc else _foreign_flags(doc.get("flags"))
    keys = [flag.key for flag in flags]
    if len(set(keys)) != len(keys):
        raise RegistryError("flags must not repeat a key")
    return Registry({flag.key: flag for flag in flags}, compile_patterns(doc.get("lookup_patterns", [])))


# --- pure core: scan and report --------------------------------------------------------------------------------

def is_test_file(rel: str) -> bool:
    """Whether the root-relative POSIX path ``rel`` is a test file (by directory segment or file name)."""
    *dirs, name = rel.split("/")
    return bool(TEST_DIRS.intersection(dirs)) or bool(_TEST_NAME_RE.fullmatch(name))


_C_COMMENT = r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|\Z))"
# Per stack: the string literals or comments of `blank_comments`.
# shortcut: JS/TS regex literals and nested template / Rust block comments are not lexed; a parser would need them.
_LEXEMES: Dict[str, "re.Pattern[str]"] = {
    "python": re.compile(r"'''[\s\S]*?'''|" + r'"""[\s\S]*?"""|' + r"'(?:[^'\\\n]|\\[\s\S])*'|"
                         + r'"(?:[^"\\\n]|\\[\s\S])*"|(?P<comment>#[^\n]*)'),
    "js_ts": re.compile(_STRING + "|" + _C_COMMENT),
    "go": re.compile(r'"(?:[^"\\\n]|\\[^\n])*"|`[^`]*`|' + r"'(?:[^'\\\n]|\\[^\n])*'|" + _C_COMMENT),
    "rust": re.compile(r'(?<!\w)b?r(#*)"[\s\S]*?"\1|b?"(?:[^"\\]|\\[\s\S])*"|'
                       + r"b?'(?:[^'\\\n]|\\(?:x[0-9A-Fa-f]{2}|u\{[0-9A-Fa-f]{1,6}\}|[^\n]))'|" + _C_COMMENT),
}


def _spaces(raw: str) -> str:
    return re.sub(r"[^\n]", " ", raw)


def blank_comments(text: str, stack: str) -> str:
    """``text`` with every comment of ``stack``'s language replaced by spaces: line breaks, offsets and string
    literals stay exact."""
    lexemes = _LEXEMES.get(stack)
    return lexemes.sub(lambda m: m[0] if m["comment"] is None else _spaces(m[0]), text) if lexemes else text


def _lines(text: str, found: Sequence[Tuple[str, int]]) -> List[Tuple[str, int]]:
    """``found`` with each character offset replaced by its 1-based line number."""
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    return [(item, bisect.bisect_right(starts, pos)) for item, pos in found]


def _commented_lookups(text: str, code: str, stack: str) -> List[Tuple[str, int]]:
    """``(key, offset)`` of every commented-out built-in string-literal lookup of the raw ``text``: its key literal
    is blanked in ``code`` (`blank_comments`); never an interpolated JS/TS template."""
    found: List[Tuple[str, int]] = []
    for pattern in BUILTIN_LOOKUPS.get(stack, ()):
        found.extend((m["key"], m.start("key")) for m in pattern.finditer(text)
                     if code[m.start("q")] != m["q"] and not _interpolated(m, stack))
    return found


def _interpolated(m: "re.Match[str]", stack: str) -> bool:
    """Whether the `_KEY` match ``m`` is an interpolated JS/TS template (no fixed key)."""
    return stack == "js_ts" and m["q"] == "`" and "${" in m["key"]


def _usable_key(key: Optional[str]) -> bool:
    """Whether a ``lookup_patterns`` capture is a key: non-blank, without NUL."""
    return bool(key and key.strip() and "\0" not in key)


def find_references(text: str, ext: str, patterns: Sequence["re.Pattern[str]"]) -> List[Tuple[str, int]]:
    """``(key, line)`` of every commented-out built-in lookup of ``ext``'s stack and every ``patterns`` match in
    ``text`` (`resolve_arguments` classifies the live built-in lookups)."""
    stack = EXT_STACK.get(ext, "")
    found = _commented_lookups(text, blank_comments(text, stack), stack)
    for pattern in patterns:
        found.extend((m[1], m.start(1)) for m in pattern.finditer(text) if _usable_key(m[1]))
    return _lines(text, found)


# --- pure core: same-file string constants ---------------------------------------------------------------------

def plain_literal(raw: str) -> Optional[str]:
    """The value of the quoted source literal ``raw`` when it is plain: non-blank, without a backslash, NUL, line
    break or quote character, and no interpolated ``${...}`` template; else ``None``."""
    m = _PLAIN_LITERAL_RE.fullmatch(raw)
    if not m or not m["key"].strip() or "\0" in m["key"] or (m["q"] == "`" and "${" in m["key"]):
        return None
    return m["key"]


def _single_literals(counts: Dict[str, int], literals: Dict[str, str]) -> Dict[str, str]:
    """The plain value of every literal declaration whose name is bound exactly once in the file."""
    values = {name: plain_literal(raw) for name, raw in literals.items() if counts.get(name) == 1}
    return {name: value for name, value in values.items() if value is not None}


def _py_bound_names(node: ast.AST) -> List[str]:
    """The names ``node`` binds: store/del targets, arguments, import aliases, ``global`` / ``nonlocal`` names and
    `_py_named_fields`."""
    if isinstance(node, ast.Name):
        return [] if isinstance(node.ctx, ast.Load) else [node.id]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.alias):
        return [node.asname or node.name.split(".")[0]]
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    return _py_named_fields(node)


def _py_named_fields(node: ast.AST) -> List[str]:
    """The string ``name`` / ``rest`` of definitions, ``except`` handlers, ``match`` captures and type parameters."""
    return [name for name in (getattr(node, "name", None), getattr(node, "rest", None)) if isinstance(name, str)]


def _py_assignment(node: ast.AST) -> Tuple[Optional[ast.expr], Optional[ast.expr]]:
    """``(target, value)`` of a single-target assignment or an annotated assignment, else ``(None, None)``."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        return node.targets[0], node.value
    if isinstance(node, ast.AnnAssign):
        return node.target, node.value
    return None, None


def _py_literal(node: ast.AST, lines: List[bytes]) -> Optional[Tuple[str, str]]:
    """``(name, raw literal source)`` of a ``NAME = "lit"`` / ``NAME: T = "lit"`` statement whose string literal sits
    on one line of the UTF-8 ``lines`` (AST columns are byte offsets), else ``None``."""
    target, value = _py_assignment(node)
    if not (isinstance(target, ast.Name) and isinstance(value, ast.Constant) and isinstance(value.value, str)
            and value.lineno == value.end_lineno):
        return None
    return target.id, lines[value.lineno - 1][value.col_offset:value.end_col_offset].decode("utf-8", "replace")


def python_constants(text: str) -> Dict[str, str]:
    """The module-wide single-binding string constants of the Python source ``text`` (``{}`` when unparsable)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # e.g. SyntaxWarning for an invalid escape: never on stderr
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    lines = text.encode("utf-8", "surrogatepass").splitlines()  # the tokenizer's \n / \r\n / \r line breaks
    counts: Dict[str, int] = {}
    literals: Dict[str, str] = {}
    for node in ast.walk(tree):
        for name in _py_bound_names(node):
            counts[name] = counts.get(name, 0) + 1
        declaration = _py_literal(node, lines)
        if declaration is not None:
            literals[declaration[0]] = declaration[1]
    return _single_literals(counts, literals)


def constant_table(text: str, stack: str) -> Dict[str, str]:
    """``{name: key}`` for every Python name bound exactly once in ``text`` to a plain string literal; ``{}`` for
    every other stack (their identifier keys stay dynamic)."""
    return python_constants(text) if stack == "python" else {}


# --- pure core: key arguments ----------------------------------------------------------------------------------

def _argument_end(text: str, pos: int) -> int:
    """The end offset of the argument starting at ``pos`` (line breaks included): the first ``,``, ``;`` or unmatched
    closing bracket at bracket depth 0 or NUL outside a string literal, else the end of the `MAX_ARGUMENT_CHARS`
    window."""
    depth = 0
    end = min(len(text), pos + MAX_ARGUMENT_CHARS)
    for token in _ARG_TOKEN_RE.finditer(text, pos, end):
        char = token[0][0]
        if char in "([{":
            depth += 1
        elif char in "\"'`":
            continue
        elif depth == 0 or char == "\0":
            return token.start()
        elif char in ")]}":
            depth -= 1
    return end


def key_argument(text: str, pos: int) -> str:
    """The full key argument starting at ``pos`` (`_argument_end`), whitespace runs collapsed and trimmed."""
    return " ".join(text[pos:_argument_end(text, pos)].split())


def _literal_key(code: str, pos: int, stack: str) -> Optional[Tuple[str, int]]:
    """``(key, offset)`` when the key argument at ``pos`` of ``code`` is one whole `_KEY` string literal (up to
    blanked comments), never an interpolated JS/TS template; else ``None``."""
    m = _PLAIN_LITERAL_RE.match(code, pos)
    if not m or _interpolated(m, stack) or code[m.end():_argument_end(code, pos)].strip():
        return None
    return m["key"], m.start("key")


def key_arguments(code: str, stack: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    """``(literals, others)`` of every built-in lookup of ``stack`` in the comment-blanked ``code``: ``(key,
    offset)`` of each whole string-literal key, ``(expression, offset)`` of every other non-empty key argument."""
    literals: List[Tuple[str, int]] = []
    others: List[Tuple[str, int]] = []
    for head in HEAD_LOOKUPS.get(stack, ()):
        for m in head.finditer(code):
            literal = _literal_key(code, m.end(), stack)
            expression = key_argument(code, m.end())
            if literal is not None:
                literals.append(literal)
            elif expression:
                others.append((expression, m.end()))
    return literals, others


def resolve_arguments(text: str, ext: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    """``(references, dynamic)`` of ``text``'s live built-in lookups, classified in one pass over the comment-blanked
    text: ``(key, line)`` of each string-literal key and of each `constant_table` identifier, ``(expression, line)``
    of every other key argument."""
    stack = EXT_STACK.get(ext, "")
    literals, arguments = key_arguments(blank_comments(text, stack), stack)
    table = constant_table(text, stack) if any(e.isidentifier() for e, _ in arguments) else {}
    dynamic: List[Tuple[str, int]] = []
    for e, pos in arguments:
        # `ast` stores NFKC-normalized identifiers; a miss keeps the source spelling for the diagnostic.
        key = table.get(unicodedata.normalize("NFKC", e)) if e.isidentifier() else None
        if key is None:
            dynamic.append((e[:MAX_EXPRESSION_CHARS], pos))
        else:
            literals.append((key, pos))
    return _lines(text, literals), _lines(text, dynamic)


def find_markers(text: str) -> List[Tuple[str, str]]:
    """The ``(key, on|off)`` pairs of every ``factonio-flag: <key>=on|off`` marker."""
    return [(m[1], m[2]) for m in MARKER_RE.finditer(text)]


class Scan(NamedTuple):
    references: Dict[str, int]
    tested: Dict[str, Set[str]]
    undeclared: List[Tuple[str, str, int]]
    dynamic: List[Tuple[str, int, str]]


def file_lookups(rel: str, text: str, patterns: Sequence["re.Pattern[str]"]
                 ) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int, str]]]:
    """``(references, dynamic)`` of one file: every ``(key, line)`` string-literal, resolved-constant or
    ``lookup_patterns`` reference and, outside test files, every ``(rel, line, expression)`` dynamic lookup."""
    ext = os.path.splitext(rel)[1]
    resolved, dynamic = resolve_arguments(text, ext)
    test = is_test_file(rel)
    return find_references(text, ext, patterns) + resolved, [(rel, n, e) for e, n in dynamic if not test]


def scan_texts(files: Sequence[Tuple[str, str]], registry: Registry) -> Scan:
    """Tally the references, dynamic lookups and markers of the ``(rel, text)`` files against ``registry``."""
    scan = Scan({}, {}, [], [])
    for rel, text in files:
        test = is_test_file(rel)
        references, dynamic = file_lookups(rel, text, registry.patterns)
        for key, line in references:
            if key not in registry.flags:
                scan.undeclared.append((key, rel, line))
            elif not test:
                scan.references[key] = scan.references.get(key, 0) + 1
        scan.dynamic.extend(dynamic)
        for key, state in find_markers(text) if test else ():
            scan.tested.setdefault(key, set()).add(state)
    return scan


def build_report(registry: Registry, scan: Scan, as_of: str) -> Dict[str, Any]:
    """The schema-1 `flag_audit` report: flags sorted by key, undeclared references by (key, file, line), dynamic
    references by (file, line, expression)."""
    flags = []
    for key in sorted(registry.flags):
        flag = registry.flags[key]
        tested = scan.tested.get(key, set())
        item: Dict[str, Any] = {"key": key, "status": flag.status, "references_count": scan.references.get(key, 0),
                                "has_default": flag.has_default, "tested_on": "on" in tested,
                                "tested_off": "off" in tested}
        item.update({k: v for k, v in (("owner", flag.owner), ("expires_at", flag.expires_at)) if v is not None})
        flags.append(item)
    undeclared = [{"key": k, "file": f, "line": n} for k, f, n in sorted(scan.undeclared)]
    dynamic = [{"file": f, "line": n, "expression": e} for f, n, e in sorted(scan.dynamic)]
    return {"schema_version": SCHEMA_VERSION, "as_of": as_of, "flags": flags, "undeclared_references": undeclared,
            "dynamic_references": dynamic}


def render_report(report: Dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True) + "\n"


def resolve_as_of(explicit: Optional[str], environ: Dict[str, str], today: datetime.date) -> str:
    """``explicit``, else the UTC date of ``SOURCE_DATE_EPOCH``, else ``today``; `RegistryError` when invalid."""
    if explicit is not None:
        return parse_date(explicit, "--as-of")
    epoch = environ.get("SOURCE_DATE_EPOCH")
    if epoch is None:
        return today.isoformat()
    if not re.fullmatch(r"[0-9]{1,11}", epoch):
        raise RegistryError("SOURCE_DATE_EPOCH must be a non-negative integer of at most 11 digits")
    return datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc).date().isoformat()


# --- pure core: runtime evaluation proof ------------------------------------------------------------------------

class Observation(NamedTuple):
    """One runtime flag evaluation: a scalar ``value``, a ``variant`` or both."""
    key: str
    value: Optional[Scalar]
    variant: Optional[str]


def _strict_json(text: str) -> Any:
    """``text`` as strict JSON (no duplicate keys, no NaN/Infinity); a syntax error stays `json.JSONDecodeError`."""
    try:
        return json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except (json.JSONDecodeError, RegistryError):
        raise
    except (ValueError, RecursionError) as exc:
        raise RegistryError(f"not valid JSON: {exc}") from None


def _json_line(line: str, number: int, what: str) -> Any:
    try:
        return _strict_json(line)
    except json.JSONDecodeError as exc:
        raise RegistryError(f"{what} line {number} is not valid JSON: {exc.msg}") from None


def parse_documents(text: str, what: str) -> List[Any]:
    """The JSON documents of ``text``: the whole text as one document, else one per non-blank line (JSONL);
    `RegistryError` when blank or invalid."""
    if not text.strip():
        raise RegistryError(f"{what} is empty")
    try:
        return [_strict_json(text)]
    except json.JSONDecodeError:
        lines = text.split("\n")
    return [_json_line(line, n, what) for n, line in enumerate(lines, 1) if line.strip()]


def _objects(parent: Dict[str, Any], name: str, what: str) -> List[Dict[str, Any]]:
    """``parent[name]``: a list of objects, ``[]`` when absent."""
    items = parent.get(name, [])
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise RegistryError(f"{what}: {name} must be a list of objects")
    return items


def _attributes(item: Dict[str, Any], what: str) -> Dict[str, Dict[str, Any]]:
    """``{key: AnyValue}`` of ``item``'s OTLP ``attributes`` list (unique non-empty string keys, object values
    holding at most one AnyValue ``oneof`` member)."""
    out: Dict[str, Dict[str, Any]] = {}
    for attribute in _objects(item, "attributes", what):
        key, value = attribute.get("key"), attribute.get("value")
        if not isinstance(key, str) or not key or key in out or not isinstance(value, dict):
            raise RegistryError(f"{what}: every attribute needs a unique non-empty string key and an object value")
        if len(value) > 1 or not value.keys() <= ANY_VALUE_FIELDS:
            raise RegistryError(f"{what}: attribute {key!r} must hold at most one AnyValue field")
        out[key] = value
    return out


def _log_evaluations(doc: Dict[str, Any], what: str) -> List[Dict[str, Any]]:
    """The ``feature_flag.evaluation`` log records of an OTLP document."""
    found: List[Dict[str, Any]] = []
    for resource in _objects(doc, "resourceLogs", what):
        for scope in _objects(resource, "scopeLogs", what):
            found.extend(r for r in _objects(scope, "logRecords", what) if r.get("eventName") == EVALUATION_EVENT)
    return found


def _span_evaluations(doc: Dict[str, Any], what: str) -> List[Dict[str, Any]]:
    """The ``feature_flag.evaluation`` span events and dedicated spans of an OTLP document."""
    found: List[Dict[str, Any]] = []
    for resource in _objects(doc, "resourceSpans", what):
        for span in (s for scope in _objects(resource, "scopeSpans", what) for s in _objects(scope, "spans", what)):
            found.extend(e for e in _objects(span, "events", what) if e.get("name") == EVALUATION_EVENT)
            found.extend([span] if span.get("name") == EVALUATION_EVENT else [])
    return found


def _bool_value(value: Any) -> Optional[Scalar]:
    return value if isinstance(value, bool) else None


def _string_value(value: Any) -> Optional[Scalar]:
    return value if isinstance(value, str) else None


def _int_value(value: Any) -> Optional[Scalar]:
    if isinstance(value, str) and _INT_STRING_RE.fullmatch(value):
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _is_finite_number(value: Any) -> bool:
    """Whether ``value`` is a non-bool int (any size, never converted to float) or a finite float."""
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float) and math.isfinite(value))


def _double_value(value: Any) -> Optional[Scalar]:
    return value if _is_finite_number(value) else None


_ANY_VALUES: Tuple[Tuple[str, Callable[[Any], Optional[Scalar]]], ...] = (
    ("boolValue", _bool_value), ("stringValue", _string_value), ("intValue", _int_value),
    ("doubleValue", _double_value))


def _result_value(any_value: Optional[Dict[str, Any]], what: str) -> Optional[Scalar]:
    """The scalar of a ``feature_flag.result.value`` AnyValue; ``None`` when absent or not scalar (array, kvlist,
    bytes, empty)."""
    for field, parse in _ANY_VALUES:
        if any_value is not None and field in any_value:
            value = parse(any_value[field])
            if value is None:
                raise RegistryError(f"{what}: feature_flag.result.value {field} has the wrong type")
            return value
    return None


def _string_attribute(any_value: Optional[Dict[str, Any]], name: str, what: str) -> Optional[str]:
    """The ``stringValue`` of the AnyValue of attribute ``name``, ``None`` when absent."""
    if any_value is None:
        return None
    value = any_value.get("stringValue")
    if not isinstance(value, str):
        raise RegistryError(f"{what}: {name} must be a stringValue")
    return value


def _observation(key: Any, value: Optional[Scalar], variant: Optional[str], what: str) -> Observation:
    if not isinstance(key, str) or not _usable_key(key):
        raise RegistryError(f"{what}: the flag key must be a non-blank string without NUL")
    if value is None and variant is None:
        raise RegistryError(f"{what}: flag {key!r} needs a scalar value or a variant")
    return Observation(key, value, variant)


def _otlp_observation(item: Dict[str, Any], what: str) -> Optional[Observation]:
    """The evaluation of one ``feature_flag.evaluation`` record, span event or span; ``None`` when it carries
    ``error.type`` (an errored evaluation proves no branch)."""
    attributes = _attributes(item, what)
    if "error.type" in attributes:
        return None
    key = _string_attribute(attributes.get("feature_flag.key"), "feature_flag.key", what)
    value = _result_value(attributes.get("feature_flag.result.value"), what)
    variant_name = "feature_flag.result.variant"
    return _observation(key, value, _string_attribute(attributes.get(variant_name), variant_name, what), what)


def evaluations_from_otlp(documents: Sequence[Any], what: str) -> List[Observation]:
    """The flag evaluations of OTLP/JSON ``documents``: ``feature_flag.evaluation`` log records (``eventName``),
    span events and dedicated spans (``name``), each read from its own ``attributes``."""
    found: List[Observation] = []
    for doc in documents:
        if not isinstance(doc, dict) or not {"resourceLogs", "resourceSpans"} & doc.keys():
            raise RegistryError(f"{what} must hold OTLP/JSON objects with resourceLogs and/or resourceSpans")
        for item in _log_evaluations(doc, what) + _span_evaluations(doc, what):
            observation = _otlp_observation(item, what)
            found.extend([observation] if observation is not None else [])
    return found


def _eval_entry(entry: Any, what: str) -> Observation:
    if not isinstance(entry, dict):
        raise RegistryError(f"{what} must be a JSON object")
    value = scalar(entry["value"]) if "value" in entry else None
    if "value" in entry and value is None:
        raise RegistryError(f"{what}: value must be a bool, string, integer or finite number")
    variant = entry.get("variant")
    if "variant" in entry and not isinstance(variant, str):
        raise RegistryError(f"{what}: variant must be a string")
    return _observation(entry.get("key"), value, variant, what)


def evaluations_from_eval_log(documents: Sequence[Any], what: str) -> List[Observation]:
    """The evaluations of eval-log ``documents``: ``{"key", "value"?, "variant"?}`` objects (other keys ignored)."""
    return [_eval_entry(entry, f"{what} entry {n}") for n, entry in enumerate(documents, 1)]


def _kind(value: Scalar) -> str:
    return "bool" if isinstance(value, bool) else "str" if isinstance(value, str) else "num"


def _equals_default(observation: Observation, flag: Flag) -> Optional[bool]:
    """Whether ``observation`` equals ``flag``'s registry default (variant first, else same-kind scalar ``==``);
    ``None`` when not comparable."""
    if observation.variant is not None and flag.default_variant is not None:
        return observation.variant == flag.default_variant
    value = observation.value
    if value is None or flag.default is None:
        return None
    return _kind(value) == _kind(flag.default) and value == flag.default


def _named_state(observation: Observation) -> Optional[str]:
    """``on`` / ``off`` when the variant (else a string value) is a well-known on/off word."""
    value = observation.value
    token = observation.variant if observation.variant is not None else value if isinstance(value, str) else ""
    word = token.strip().casefold()
    return "on" if word in ON_TOKENS else "off" if word in OFF_TOKENS else None


def _token(observation: Observation) -> Tuple[Any, ...]:
    """The typed token of an unclassified observation; numbers stay exact (``1 == 1.0`` share a hash, distinct large
    integers stay distinct)."""
    value = observation.value
    if observation.variant is not None:
        return ("variant", observation.variant)
    if isinstance(value, (int, float)):
        return ("value", "num", value)
    return ("value", "str", value)


def classify(observation: Observation, flag: Flag) -> Union[str, Tuple[Any, ...]]:
    """``on`` / ``off`` by the first matching branch-proof rule (boolean value, on/off word, registry default),
    else the observation's unclassified `_token`."""
    if isinstance(observation.value, bool):
        return "on" if observation.value else "off"
    state = _named_state(observation)
    if state is not None:
        return state
    equal = _equals_default(observation, flag)
    return _token(observation) if equal is None else "off" if equal else "on"


def branch_proof(observations: Sequence[Observation], flags: Dict[str, Flag]) -> Dict[str, Set[str]]:
    """The branches (``on`` / ``off``) each registry flag's ``observations`` prove; at least two distinct unclassified
    tokens of one flag prove both, a single one proves nothing. Keys missing from ``flags`` are ignored."""
    proved: Dict[str, Set[str]] = {}
    tokens: Dict[str, Set[Tuple[Any, ...]]] = {}
    for observation in (o for o in observations if o.key in flags):
        result = classify(observation, flags[observation.key])
        if isinstance(result, str):
            proved.setdefault(observation.key, set()).add(result)
        else:
            tokens.setdefault(observation.key, set()).add(result)
    for key in (k for k, seen in tokens.items() if len(seen) >= 2):
        proved.setdefault(key, set()).update(("on", "off"))
    return proved


def combine_tested(markers: Dict[str, Set[str]], runtime: Dict[str, Set[str]],
                   require_runtime_proof: bool) -> Dict[str, Set[str]]:
    """The tested branches per key: runtime proof, OR-ed with test markers unless ``require_runtime_proof``."""
    tested = {key: set(states) for key, states in runtime.items()}
    for key, states in ({} if require_runtime_proof else markers).items():
        tested.setdefault(key, set()).update(states)
    return tested


# --- thin shell ----------------------------------------------------------------------------------------------

def _git_files(root: str) -> Optional[List[str]]:
    """Tracked plus untracked non-ignored root-relative paths, or ``None`` outside a git work tree."""
    def git(*args: str) -> "subprocess.CompletedProcess[bytes]":
        return subprocess.run(["git", "--no-optional-locks", "-C", root, *args], capture_output=True, check=False)
    try:
        inside = git("rev-parse", "--is-inside-work-tree")
    except OSError:
        return None
    if inside.returncode != 0 or inside.stdout.strip() != b"true":
        return None
    listed = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if listed.returncode != 0:
        raise RegistryError(f"git ls-files failed: {listed.stderr.decode(errors='replace').strip()}")
    return sorted({p for p in listed.stdout.decode("utf-8", "surrogateescape").split("\0") if p})


def _walk_files(root: str) -> List[str]:
    out: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        out.extend(name if rel_dir == "." else f"{rel_dir.replace(os.sep, '/')}/{name}" for name in filenames)
    return sorted(out)


def _wanted(rel: str) -> bool:
    *dirs, name = rel.split("/")
    return name.endswith(EXTENSIONS) and not SKIP_DIRS.intersection(dirs)


_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)


def _read_fd(fd: int, limit: int = MAX_FILE_BYTES) -> Optional[bytes]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        return None
    chunks: List[bytes] = []
    while chunk := os.read(fd, limit + 1):
        chunks.append(chunk)
    data = b"".join(chunks)
    return data if len(data) <= limit else None


def _read_regular(path: str, limit: int = MAX_FILE_BYTES) -> Optional[bytes]:
    """``path``'s bytes when it is a regular, non-symlink file of at most ``limit`` bytes, else ``None`` (a FIFO
    never blocks, a directory or device is never read)."""
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError:
        return None
    try:
        return _read_fd(fd, limit)
    finally:
        os.close(fd)


def _read_beneath(root_fd: int, rel: str) -> Optional[bytes]:
    """Like `_read_regular` for the root-relative ``rel``, opened component by component from ``root_fd`` so no
    symlinked (or ``..``) parent directory can lead outside the root."""
    *dirs, name = rel.split("/")
    if any(part in ("", ".", "..") for part in (*dirs, name)):
        return None
    opened: List[int] = []
    try:
        dir_fd = root_fd
        for part in dirs:
            dir_fd = os.open(part, _DIR_FLAGS, dir_fd=dir_fd)
            opened.append(dir_fd)
        fd = os.open(name, _OPEN_FLAGS, dir_fd=dir_fd)
    except OSError:
        return None
    finally:
        for parent_fd in opened:
            os.close(parent_fd)
    try:
        return _read_fd(fd)
    finally:
        os.close(fd)


def source_files(root: str) -> List[Tuple[str, str]]:
    listed = _git_files(root)
    rels = listed if listed is not None else _walk_files(root)
    out: List[Tuple[str, str]] = []
    root_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for rel in filter(_wanted, rels):
            data = _read_beneath(root_fd, rel)
            if data is not None:
                out.append((rel, data.decode("utf-8", "replace")))
    finally:
        os.close(root_fd)
    return out


def read_registry(path: str) -> Registry:
    data = _read_regular(path)
    if data is None:
        raise RegistryError(f"registry {path} must be a readable regular, non-symlink file of at most "
                            f"{MAX_FILE_BYTES} bytes")
    try:
        return parse_registry(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise RegistryError(f"registry {path} is not valid UTF-8") from None


def read_documents(path: str, what: str) -> List[Any]:
    """The `parse_documents` of the regular, non-symlink UTF-8 evidence file ``path`` (at most 16 MiB)."""
    data = _read_regular(path, MAX_EVIDENCE_BYTES)
    if data is None:
        raise RegistryError(f"{what} must be a readable regular, non-symlink file of at most "
                            f"{MAX_EVIDENCE_BYTES} bytes")
    try:
        return parse_documents(data.decode("utf-8"), what)
    except UnicodeDecodeError:
        raise RegistryError(f"{what} is not valid UTF-8") from None


def runtime_proof(root: str, args: argparse.Namespace, flags: Dict[str, Flag]) -> Dict[str, Set[str]]:
    """The `branch_proof` of every ``--telemetry`` / ``--eval-log`` file (relative paths resolve against
    ``root``)."""
    sources = ((args.telemetry or [], "--telemetry", evaluations_from_otlp),
               (args.eval_log or [], "--eval-log", evaluations_from_eval_log))
    if args.require_runtime_proof and not (args.telemetry or args.eval_log):
        raise RegistryError("--require-runtime-proof needs at least one --telemetry or --eval-log")
    observations: List[Observation] = []
    for paths, option, parse in sources:
        for path in paths:
            what = f"{option} {path}"
            observations.extend(parse(read_documents(os.path.join(root, path), what), what))
    return branch_proof(observations, flags)


def write_atomic(path: str, text: str) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".flag-audit-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Write a schema-1 flag_audit report (exit 0 whenever written).")
    parser.add_argument("--root", default=".")
    parser.add_argument("--registry", default=".factonio/flags.json")
    parser.add_argument("--out", default="build/factonio/flag-audit.json")
    parser.add_argument("--as-of", dest="as_of", default=None)
    parser.add_argument("--telemetry", action="append", metavar="PATH", help="OTLP/JSON(L) evaluation telemetry")
    parser.add_argument("--eval-log", dest="eval_log", action="append", metavar="PATH", help="JSONL evaluation log")
    parser.add_argument("--require-runtime-proof", action="store_true", help="ignore factonio-flag test markers")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    try:
        if not os.path.isdir(root):
            raise RegistryError(f"--root {args.root} is not a directory")
        as_of = resolve_as_of(args.as_of, dict(os.environ), datetime.datetime.now(datetime.timezone.utc).date())
        registry = read_registry(os.path.join(root, args.registry))
        runtime = runtime_proof(root, args, registry.flags)
        scan = scan_texts(source_files(root), registry)
        scan = scan._replace(tested=combine_tested(scan.tested, runtime, args.require_runtime_proof))
        report = build_report(registry, scan, as_of)
        write_atomic(os.path.join(root, args.out), render_report(report))
    except (RegistryError, OSError) as exc:
        print(f"flag_audit_check: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
