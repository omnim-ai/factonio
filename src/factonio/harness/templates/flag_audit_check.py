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
OpenFeature lookup with a string-literal key (Python, JS/TS incl. React hooks, Go, Rust; never an interpolated
``${...}`` template) or registry ``lookup_patterns`` match (exactly one capture group: the key) is one reference;
test files only count towards ``tested_on`` / ``tested_off`` through
``factonio-flag: <key>=on|off`` markers and towards ``undeclared_references``.

``as_of`` is ``--as-of``, else ``SOURCE_DATE_EPOCH`` (UTC date), else today (UTC). Output is sorted and
byte-identical across runs, written atomically (parent directories created).

Exit 0 whenever a report is written (findings included: the `flag_audit` Report Parser judges them); 2 with nothing
written and a message on stderr for a usage error or an invalid registry. Read-only towards git (every probe uses
``--no-optional-locks``).
"""

from __future__ import annotations

import argparse
import bisect
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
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
BUILTIN_LOOKUPS: Dict[str, Tuple["re.Pattern[str]", ...]] = {
    "python": (re.compile(r"\.get_(?:boolean|string|integer|float|object)_value(?:_details)?\(\s*" + _KEY),),
    "js_ts": (re.compile(r"\.get(?:Boolean|String|Number|Object)Value(?:Details)?\(\s*" + _KEY),
              re.compile(r"\buse(?:Boolean|String|Number|Object)FlagValue\(\s*" + _KEY),
              re.compile(r"\buseFlag\(\s*" + _KEY)),
    "go": (re.compile(r"\.(?:Boolean|String|Int|Float|Object)Value(?:Details)?\(\s*[^,;\n]*?,\s*" + _KEY),),
    "rust": (re.compile(r"\.get_(?:bool|string|int|float|struct)_value(?:_details)?\(\s*" + _KEY),),
}
EXT_STACK = {".py": "python", ".go": "go", ".rs": "rust", **{e: "js_ts" for e in EXTENSIONS[1:9]}}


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


def find_references(text: str, ext: str, patterns: Sequence["re.Pattern[str]"]) -> List[Tuple[str, int]]:
    """``(key, line)`` for every built-in lookup of ``ext``'s stack and every ``patterns`` match in ``text``."""
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    found: List[Tuple[str, int]] = []
    stack = EXT_STACK.get(ext, "")
    for pattern in BUILTIN_LOOKUPS.get(stack, ()):
        found.extend((m["key"], m.start("key")) for m in pattern.finditer(text)
                     if not (stack == "js_ts" and m["q"] == "`" and "${" in m["key"]))  # interpolated: no fixed key
    for pattern in patterns:
        found.extend((m[1], m.start(1)) for m in pattern.finditer(text) if m[1] and m[1].strip() and "\0" not in m[1])
    return [(key, bisect.bisect_right(starts, pos)) for key, pos in found]


def find_markers(text: str) -> List[Tuple[str, str]]:
    """The ``(key, on|off)`` pairs of every ``factonio-flag: <key>=on|off`` marker."""
    return [(m[1], m[2]) for m in MARKER_RE.finditer(text)]


class Scan(NamedTuple):
    references: Dict[str, int]
    tested: Dict[str, Set[str]]
    undeclared: List[Tuple[str, str, int]]


def scan_texts(files: Sequence[Tuple[str, str]], registry: Registry) -> Scan:
    """Tally the references and markers of the ``(rel, text)`` files against ``registry``."""
    scan = Scan({}, {}, [])
    for rel, text in files:
        test = is_test_file(rel)
        for key, line in find_references(text, os.path.splitext(rel)[1], registry.patterns):
            if key not in registry.flags:
                scan.undeclared.append((key, rel, line))
            elif not test:
                scan.references[key] = scan.references.get(key, 0) + 1
        for key, state in find_markers(text) if test else ():
            scan.tested.setdefault(key, set()).add(state)
    return scan


def build_report(registry: Registry, scan: Scan, as_of: str) -> Dict[str, Any]:
    """The schema-1 `flag_audit` report: flags sorted by key, undeclared references by (key, file, line)."""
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
    return {"schema_version": SCHEMA_VERSION, "as_of": as_of, "flags": flags, "undeclared_references": undeclared}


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
