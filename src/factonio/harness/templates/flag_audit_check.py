#!/usr/bin/env python3
"""Feature-flag lifecycle audit (standalone, stdlib only): writes a schema-1 `flag_audit` report.

Materialized by `hermes factonio harness flag-starter` as `.factonio/flag_audit_check.py` next to the
`.factonio/flags.json` flag registry.

Usage:
    python3 .factonio/flag_audit_check.py [--root .] [--registry .factonio/flags.json]
                                          [--out build/factonio/flag-audit.json] [--as-of YYYY-MM-DD]

Relative ``--registry`` / ``--out`` paths resolve against ``--root``. The registry is a Factonio v1 registry
(``{"schema_version": 1, "flags": [{"key", "status", "owner"?, "expires_at"?, "default"?, "description"?}],
"lookup_patterns"?: [regex]}``), a CNCF OpenFeature CLI manifest (``flags`` entries with ``flagType`` and
``defaultValue``) or a CNCF flagd ``flags.json`` (``flags`` entries with ``state``, ``variants`` and
``defaultVariant``); OpenFeature CLI / flagd flags are ``active`` and have no owner.

The scan covers git-tracked plus untracked non-ignored files (a directory walk outside git) with a source
extension, skipping vendored / build directories, symlinks (also as parent directories) and files over 1 MiB. Each
OpenFeature lookup whose whole key argument is a string literal (Python, JS/TS incl. React hooks, Go, Rust; never an
interpolated ``${...}`` template), with a bare identifier bound exactly once in the same file to a plain string literal, or a
registry ``lookup_patterns`` match (exactly one capture group: the key) is one reference; every other non-empty
built-in key argument in a non-test file (an interpolated template, a dotted name, a call, a concatenation, an
ambiguous or unknown name) is a sorted ``dynamic_references`` entry. Test files only count towards ``tested_on`` /
``tested_off`` through ``factonio-flag: <key>=on|off`` markers and towards ``undeclared_references``.

``as_of`` is ``--as-of``, else ``SOURCE_DATE_EPOCH`` (UTC date), else today (UTC). Output is sorted and
byte-identical across runs, written atomically (parent directories created).

Exit 0 whenever a report is written (findings included: the `flag_audit` Report Parser judges them); 2 with nothing
written and a message on stderr for a usage error or an invalid registry. Read-only towards git (every probe uses
``--no-optional-locks``).
"""

from __future__ import annotations

import argparse
import ast
import bisect
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import warnings
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1024 * 1024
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
IDENT_RE = {"js_ts": re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STRING = r"""(?:"(?:[^"\\\n\0]|\\[^\n\0])*"|'(?:[^'\\\n\0]|\\[^\n\0])*'|`(?:[^`\\\0]|\\[^\0])*`)"""
_STRING_RE = re.compile(_STRING)
_ARG_TOKEN_RE = re.compile(_STRING + r"|[()\[\]{},;\0]")
_PLAIN_LITERAL_RE = re.compile(_KEY)


class RegistryError(ValueError):
    """An invalid registry or argument: exit 2, nothing written."""


class Flag(NamedTuple):
    key: str
    status: str
    owner: Optional[str]
    expires_at: Optional[str]
    has_default: bool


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
    return Flag(key, entry["status"], owner, expires_at, entry.get("default") is not None)


def _openfeature_flag(key: str, entry: Dict[str, Any]) -> Flag:
    owner, expires_at = _lifecycle(entry, f"flags.{key}")
    return Flag(key, "active", owner, expires_at, entry["defaultValue"] is not None)


def _flagd_flag(key: str, entry: Dict[str, Any]) -> Flag:
    owner, expires_at = _lifecycle(entry, f"flags.{key}")
    variants = entry["variants"]
    return Flag(key, "active", owner, expires_at, variants.get(entry["defaultVariant"]) is not None)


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


def blank_comments(text: str, stack: str, strings: bool = False) -> str:
    """``text`` with every comment of ``stack``'s language (and, with ``strings``, every string literal's contents)
    replaced by spaces: line breaks and offsets stay exact; the other string literals stay untouched."""
    def blank(m: "re.Match[str]") -> str:
        if m["comment"] is not None:
            return _spaces(m[0])
        return m[0][0] + _spaces(m[0][1:-1]) + m[0][-1] if strings else m[0]
    lexemes = _LEXEMES.get(stack)
    return lexemes.sub(blank, text) if lexemes else text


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


_JS_NAME = r"[A-Za-z_$][\w$]*"
_GO_NAMES = r"[A-Za-z_]\w*(?:[ \t]*,[ \t]*[A-Za-z_]\w*)*"
_GO_BLOCK_RE = re.compile(r"\b(?P<kw>const|var)[ \t]*\((?:(?P<body>[ \t]*(?://[^\n]*)?\n.*?)^[ \t]*\)|"
                          r"(?P<line>[^\n]*?)\))", re.S | re.M)
_PARENS = r"\((?:[^()]|\([^()]*\))*\)"  # a parenthesised list with at most one nesting level
_DESTRUCTURE = r"\{(?:[^{};]|\{[^{};]*\})*\}|\[(?:[^\[\];]|\[[^\[\];]*\])*\]"  # at most one nesting level
_COMMENTS = r"[ \t]*(?:/\*[^\n]*?\*/[ \t]*)*"
_JS_NOT_PARAMS = r"(?!(?:if|while|switch|return|typeof|await|new|in|of|else|do|case|void|delete|throw|yield)\b)"
_JS_TYPE = r"(?:<[^<>;\n]*>|[^=;,<\n])+"  # a type annotation: commas only inside one level of angle brackets
_JS_DECLARATOR_RE = re.compile(r"\s*(?P<name>" + _JS_NAME + r")\s*(?:(?::" + _JS_TYPE + r")?=(?![=>])\s*)?")
_JS_TOKEN_RE = re.compile(_STRING + r"|[()\[\]{},;\n]")
# A next line that continues the expression before its line break (no automatic semicolon insertion).
_JS_CONTINUES_RE = re.compile(r"\s*(?:[-+*/%.\[(?:&|^~=!<>`,]|(?:in|instanceof|as|satisfies)\b)")
# Per stack: the literal declaration (groups ``name`` and ``lit``; JS/TS: the declaration keyword) and every
# binding form (group ``names``).
REGEX_CONSTANTS: Dict[str, Tuple["re.Pattern[str]", Tuple["re.Pattern[str]", ...]]] = {
    "js_ts": (re.compile(r"\b(?:const|let|var)\b"),  # a declaration list: see `_js_declarators`
              (re.compile(r"\b(?:const|let|var|class)\s+(?P<names>" + _JS_NAME + ")"),
               re.compile(r"\bfunction\b\s*\*?\s*(?P<names>" + _JS_NAME + ")"),
               re.compile(r"(?<![\w$.])(?P<names>" + _JS_NAME + r")\s*(?:\*\*|<<|>>>?|&&|\|\||\?\?|[-+*/%&|^])?="
                          r"(?![=>])"),
               re.compile(r",\s*(?P<names>" + _JS_NAME + r")\s*:" + _JS_TYPE + r"=(?![=>])"),  # annotated declarator
               re.compile(r"(?<![\w$.])(?P<names>" + _JS_NAME + r")\s*(?:\+\+|--)"),
               re.compile(r"(?:\+\+|--)\s*(?P<names>" + _JS_NAME + ")"),
               re.compile(r"(?<![\w$.])" + _JS_NOT_PARAMS + _JS_NAME + r"\s*(?:<[^<>()]*>\s*)?(?P<names>" + _PARENS
                          + r")\s*(?::[^{};=()]*)?\{"),  # function, method and catch parameters
               re.compile(r"(?P<names>" + _PARENS + r")\s*(?::[^{};=()]*)?=>"),
               re.compile(r"(?<![\w$.])(?P<names>" + _JS_NAME + r")\s*=>"),
               re.compile(r"\b(?:const|let|var)\s*(?P<names>[{\[][^;]*?[}\]])\s*(?::[^=;\n]*)?(?:=(?![=>])|\bof\b|\bin\b)"),
               re.compile(r"(?:^|(?<=[(;,{}=]))\s*(?P<names>" + _DESTRUCTURE + r")\s*=(?![=>])", re.M),  # reassignment
               re.compile(r"\bfor\s*(?:await\s*)?\(\s*(?P<names>" + _JS_NAME + "|" + _DESTRUCTURE
                          + r")\s*(?<![\w$])(?:of|in)\b"),  # non-declaration for-of / for-in targets
               re.compile(r"\bimport\b(?P<names>[^;'\"`]*?)\bfrom\b"))),
    "go": (re.compile(r"\bconst[ \t]+(?P<name>[A-Za-z_]\w*)(?:[ \t]+string)?[ \t]*=[ \t]*"
                      r"(?P<lit>\"[^\"\n]*\"|`[^`\n]*`)" + _COMMENTS + r"(?://[^\n]*)?$", re.M),
           (re.compile(r"\b(?:const|var)[ \t]+(?P<names>" + _GO_NAMES + ")"),
            re.compile(r"\b(?P<names>" + _GO_NAMES + r")[ \t]*:="),
            re.compile(r"\bfor[ \t]+(?P<names>" + _GO_NAMES + r")[ \t]*=[ \t]*range\b"),
            re.compile(r"\bfunc\b(?P<names>(?:[^{}()\n]|" + _PARENS + ")*)"),  # receiver, name, parameters, results
            re.compile(r"(?:^|\bimport\b)[ \t]*(?P<names>[A-Za-z_]\w*)[ \t]+\"", re.M))),
    "rust": (re.compile(r"\b(?:const|static)\s+(?P<name>[A-Za-z_]\w*)\s*:\s*&\s*(?:'static\s+)?str\s*=\s*"
                        r"(?P<lit>\"[^\"\n]*\")\s*;"),
             (re.compile(r"\b(?:const|static)\s+(?:mut\s+)?(?P<names>[A-Za-z_]\w*)"),
              re.compile(r"\blet\b(?P<names>[^=;]*)"),
              re.compile(r"\bfn\b(?P<names>(?:[^{};()]|" + _PARENS + ")*)"),
              re.compile(r"\|(?P<names>[^|\n]*)\|"),  # closure parameters
              re.compile(r"\bfor\b(?P<names>[^{;]*?)\bin\b"),
              re.compile(r"\buse\b(?P<names>[^;]*);"),
              re.compile(r"^[ \t]*(?P<names>[^\n{}=;]*)=>", re.M))),  # match arm patterns
}


def _ends_initializer(code: str, token: "re.Match[str]") -> bool:
    """Whether the depth-0 ``token`` ends a JS/TS initializer: ``,``, ``;``, an unmatched closing bracket or a line
    break whose next line cannot continue the expression."""
    char = token[0][0]
    return char in ",;)]}" or (char == "\n" and not _JS_CONTINUES_RE.match(code, token.end()))


def _initializer_end(code: str, pos: int) -> int:
    """The end offset of the JS/TS initializer starting at ``pos`` of the comment-blanked ``code``."""
    depth = 0
    for token in _JS_TOKEN_RE.finditer(code, pos):
        char = token[0][0]
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
        elif depth == 0 and _ends_initializer(code, token):
            return token.start()
    return len(code)


def _js_declarators(code: str, pos: int) -> List[Tuple[str, str]]:
    """``(name, initializer source)`` of each declarator of the ``const`` / ``let`` / ``var`` list at ``pos`` of the
    comment-blanked ``code``, up to its end or the first declarator that is no plain identifier."""
    found: List[Tuple[str, str]] = []
    while True:
        m = _JS_DECLARATOR_RE.match(code, pos)
        if not m:
            return found
        end = _initializer_end(code, m.end())
        found.append((m["name"], code[m.end():end].strip()))
        if code[end:end + 1] != ",":
            return found
        pos = end + 1


def _literal_declarations(code: str, blanked: str, stack: str) -> Dict[str, str]:
    """``{name: initializer source}`` of the literal declarations of ``stack`` in the comment-blanked ``code``
    (``blanked``: also string-blanked, so JS/TS declaration keywords inside strings never match)."""
    literal = REGEX_CONSTANTS[stack][0]
    if stack == "js_ts":
        return dict(d for m in literal.finditer(blanked) for d in _js_declarators(code, m.end()))
    return {m["name"]: m["lit"] for m in literal.finditer(code)}


def _flat_go_block(m: "re.Match[str]") -> str:
    """One ``const`` / ``var`` line per non-blank line of a multiline block, per ``;``-part of a compact one."""
    parts = m["body"].splitlines() if m["body"] is not None else m["line"].split(";")
    return "".join(f"{m['kw']} {part.strip()}\n" for part in parts if part.strip())


def _flatten_go_blocks(text: str) -> str:
    """``text`` with every multiline or single-line ``const ( ... )`` / ``var ( ... )`` block flattened."""
    return _GO_BLOCK_RE.sub(_flat_go_block, text)


def _binding_counts(text: str, patterns: Sequence["re.Pattern[str]"]) -> Dict[str, int]:
    """How often each name is bound by ``patterns`` (one binding per distinct name position)."""
    seen: Set[Tuple[str, int]] = set()
    for pattern in patterns:
        for m in pattern.finditer(text):
            seen.update((name[0], m.start("names") + name.start()) for name in re.finditer(_JS_NAME, m["names"]))
    counts: Dict[str, int] = {}
    for name, _ in seen:
        counts[name] = counts.get(name, 0) + 1
    return counts


def constant_table(text: str, stack: str) -> Dict[str, str]:
    """``{name: key}`` for every name bound exactly once in ``text``, to a plain string literal."""
    if stack == "python":
        return python_constants(text)
    if stack not in REGEX_CONSTANTS:
        return {}
    flat = _flatten_go_blocks if stack == "go" else str
    blanked = flat(blank_comments(text, stack, strings=True))
    counts = _binding_counts(blanked, REGEX_CONSTANTS[stack][1])
    return _single_literals(counts, _literal_declarations(flat(blank_comments(text, stack)), blanked, stack))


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


def _literal_owned(expression: str, stack: str) -> bool:
    """Whether the string-literal path owns ``expression``: one whole string literal, never an interpolated JS/TS
    template."""
    return bool(_STRING_RE.fullmatch(expression)) and not (stack == "js_ts" and expression[0] == "`"
                                                            and "${" in expression)


def _literal_key(code: str, pos: int, stack: str) -> Optional[Tuple[str, int]]:
    """``(key, offset)`` when the key argument at ``pos`` of ``code`` is one whole `_KEY` string literal (up to
    blanked comments), never an interpolated JS/TS template; else ``None``."""
    m = _PLAIN_LITERAL_RE.match(code, pos)
    if not m or _interpolated(m, stack) or code[m.end():_argument_end(code, pos)].strip():
        return None
    return m["key"], m.start("key")


def key_arguments(code: str, stack: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    """``(literals, others)`` of every built-in lookup of ``stack`` in the comment-blanked ``code``: ``(key,
    offset)`` of each whole string-literal key, ``(expression, offset)`` of each other non-empty key argument that
    is not one whole (escaped) string literal."""
    literals: List[Tuple[str, int]] = []
    others: List[Tuple[str, int]] = []
    for head in HEAD_LOOKUPS.get(stack, ()):
        for m in head.finditer(code):
            literal = _literal_key(code, m.end(), stack)
            expression = key_argument(code, m.end())
            if literal is not None:
                literals.append(literal)
            elif expression and not _literal_owned(expression, stack):
                others.append((expression, m.end()))
    return literals, others


def _identifier(expression: str, stack: str) -> bool:
    """Whether ``expression`` is one identifier of ``stack`` (Python: any ``str.isidentifier`` name, non-ASCII too)."""
    if stack == "python":
        return expression.isidentifier()
    return bool(IDENT_RE.get(stack, _IDENT).fullmatch(expression))


def resolve_arguments(text: str, ext: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    """``(references, dynamic)`` of ``text``'s live built-in lookups, classified in one pass over the comment-blanked
    text: ``(key, line)`` of each string-literal key and of each identifier bound once in the file to a plain string
    literal, ``(expression, line)`` of every other key argument."""
    stack = EXT_STACK.get(ext, "")
    literals, arguments = key_arguments(blank_comments(text, stack), stack)
    table = constant_table(text, stack) if any(_identifier(e, stack) for e, _ in arguments) else {}
    resolved = [(table[e], pos) for e, pos in arguments if e in table]  # table keys are identifiers only
    dynamic = [(e[:MAX_EXPRESSION_CHARS], pos) for e, pos in arguments if e not in table]
    return _lines(text, literals + resolved), _lines(text, dynamic)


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


def _read_fd(fd: int) -> Optional[bytes]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
        return None
    chunks: List[bytes] = []
    while chunk := os.read(fd, MAX_FILE_BYTES + 1):
        chunks.append(chunk)
    data = b"".join(chunks)
    return data if len(data) <= MAX_FILE_BYTES else None


def _read_regular(path: str) -> Optional[bytes]:
    """``path``'s bytes when it is a regular, non-symlink file of at most 1 MiB, else ``None`` (a FIFO never
    blocks, a directory or device is never read)."""
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError:
        return None
    try:
        return _read_fd(fd)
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
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    try:
        if not os.path.isdir(root):
            raise RegistryError(f"--root {args.root} is not a directory")
        as_of = resolve_as_of(args.as_of, dict(os.environ), datetime.datetime.now(datetime.timezone.utc).date())
        registry = read_registry(os.path.join(root, args.registry))
        report = build_report(registry, scan_texts(source_files(root), registry), as_of)
        write_atomic(os.path.join(root, args.out), render_report(report))
    except (RegistryError, OSError) as exc:
        print(f"flag_audit_check: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
