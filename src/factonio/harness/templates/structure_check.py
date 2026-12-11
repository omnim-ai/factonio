#!/usr/bin/env python3
"""Git-relative file-LOC structure check (standalone, stdlib only).

Materialized by `hermes factonio harness structure-starter` as `.factonio/structure_check.py` together with
`.factonio/structure.json`. It measures one thing, the line count of every file in scope, with no baseline file:
pre-existing debt is whatever the merge-base already had.

Config (`.factonio/structure.json`, unknown keys rejected):

- ``schema_version``: ``1``; ``max_file_loc``: an int >= 1.
- ``include``: a non-empty list of repository-relative POSIX globs; ``exclude`` (default ``[]``): the same.
- ``overrides`` (default ``{}``): glob -> int >= 1 limit. When several match a file the most specific wins: an exact
  path, then the longest literal prefix before the first ``*?[``, then the longest pattern, then the smallest limit.

Globs match whole ``/``-separated paths: ``*``, ``?`` and ``[...]`` stay inside one segment and a ``**`` segment
spans zero or more segments (``**/*.py`` matches ``a.py`` and ``a/b/c.py``). A glob must not be empty, start with
``/``, contain ``\\``, or have an empty, ``.`` or ``..`` segment, an unclosed ``[`` or a reversed range (``[z-a]``).
Matching is a backtracking-free dynamic program over segments and characters.

Scope: ``git ls-files -z`` plus untracked, non-ignored files (``--others --exclude-standard``) below ``--root``, or a
bounded directory walk (skipping ``.git``) outside git. Symlinks and other non-regular entries are skipped, never
followed. A file in scope that is unreadable, contains a NUL byte or is not UTF-8 fails closed (exit 2). Its LOC is
``len(text.splitlines())``.

Usage:
    python3 .factonio/structure_check.py [--root .] [--config .factonio/structure.json]
        [--base REF | --no-base] [--sarif PATH] [--json]

``--base REF`` (default ``FACTONIO_BASE_REF``; ``--no-base`` or neither set: every oversized file fails) compares
with ``merge-base(REF, HEAD)``: an oversized file fails only when it is absent there or grew; one that kept or shrank
its size is grandfathered. When the config exists at the merge-base it may only tighten: raising ``max_file_loc``,
dropping an ``include`` glob, adding an ``exclude`` glob, dropping or raising an override, or giving any file in scope
a higher effective limit is a ratchet failure. Whatever files exist, a new literal-path override may not exceed that
path's merge-base limit and a new glob override neither the merge-base ``max_file_loc`` nor a stricter merge-base
override it may overlap. git is only invoked read-only (``--no-optional-locks``).

``--sarif PATH`` atomically writes a deterministic SARIF 2.1.0 log (mode 0o600, confined to ``--root``, parent must
exist, symlinks refused): one error per violation or ratchet failure, one accepted suppression per grandfathered file.

Exit 0 pass, 1 violation or ratchet failure, 2 usage, config, unreadable file, git or write error.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import functools
import itertools
import json
import operator
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional
from urllib.parse import quote

DEFAULT_CONFIG = ".factonio/structure.json"
SCHEMA_VERSIONS = (1,)
CONFIG_KEYS = frozenset({"schema_version", "max_file_loc", "include", "exclude", "overrides"})
GLOB_CHARS = frozenset("*?[")
MAX_WALK_ENTRIES = 200_000
GIT_TIMEOUT = 120


# --- globs (pure) ------------------------------------------------------------------------------------------------

def validate_glob(value: Any, what: str) -> str:
    """``value`` when it is a normalized repository-relative POSIX glob, else ``ValueError``."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what} must be a non-empty string glob")
    if value.startswith("/") or "\\" in value or "\0" in value:
        raise ValueError(f"{what} {value!r} must be a relative POSIX glob (no leading '/', '\\\\' or NUL)")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError(f"{what} {value!r} must not have an empty, '.' or '..' segment")
    try:
        compile_glob(value)
    except ValueError as exc:
        raise ValueError(f"{what} {value!r} is not a valid glob: {exc}") from None
    return value


STAR, ANY = ("*",), ("?",)


def _class_token(segment: str, start: int) -> tuple[tuple[Any, ...], int]:
    """The ``("[", negated, ((lo, hi), ...))`` token of the ``[...]`` class opening at ``start`` and the index after
    it; a leading ``]`` is literal. ``ValueError`` when it is unclosed or has a reversed range."""
    first = start + 2 if segment[start + 1:start + 2] == "!" else start + 1
    end = segment.find("]", first + 1)
    if end < 0:
        raise ValueError(f"unclosed '[' at offset {start}")
    body, ranges, i = segment[first:end], [], 0
    while i < len(body):
        if i + 2 < len(body) and body[i + 1] == "-":
            if body[i] > body[i + 2]:
                raise ValueError(f"reversed range {body[i]}-{body[i + 2]}")
            ranges.append((body[i], body[i + 2]))
            i += 3
        else:
            ranges.append((body[i], body[i]))
            i += 1
    return ("[", first > start + 1, tuple(ranges)), end + 1


def _segment_tokens(segment: str) -> tuple[tuple[Any, ...], ...]:
    """The tokens of one non-``**`` segment; consecutive ``*`` collapse into one."""
    out: list[tuple[Any, ...]] = []
    i = 0
    while i < len(segment):
        char = segment[i]
        if char == "[":
            token, i = _class_token(segment, i)
            out.append(token)
            continue
        if not (char == "*" and out and out[-1] == STAR):
            out.append(STAR if char == "*" else ANY if char == "?" else ("=", char))
        i += 1
    return tuple(out)


@functools.lru_cache(maxsize=None)
def compile_glob(pattern: str) -> tuple[Any, ...]:
    """``pattern`` as segments: ``"**"`` (consecutive ones collapsed) or a token tuple; ``ValueError`` when invalid."""
    segments: list[Any] = []
    for segment in pattern.split("/"):
        if segment != "**":
            segments.append(_segment_tokens(segment))
        elif not segments or segments[-1] != "**":
            segments.append("**")
    return tuple(segments)


def _token_matches(token: tuple[Any, ...], char: str) -> bool:
    if token[0] == "[":
        return any(lo <= char <= hi for lo, hi in token[2]) != token[1]
    return token is ANY or token[1] == char


def _segment_match(tokens: tuple[tuple[Any, ...], ...], text: str) -> bool:
    """O(tokens * chars) DP within one path segment (so no class ever sees a ``/``); ``row[j]``: the tokens so far
    match ``text[:j]``."""
    row = [True] + [False] * len(text)
    for token in tokens:
        if token is STAR:
            row = list(itertools.accumulate(row, operator.or_))
        else:
            row = [False] + [row[j] and _token_matches(token, text[j]) for j in range(len(text))]
    return row[-1]


def glob_match(path: str, pattern: str) -> bool:
    """Whether ``path`` matches ``pattern``: an O(segments * segments) DP where a ``**`` segment spans zero or more
    path segments (one or more when it is the last one)."""
    segments, parts = compile_glob(pattern), path.split("/")
    row = [True] + [False] * len(parts)
    for index, segment in enumerate(segments):
        if segment == "**":
            spans = list(itertools.accumulate(row, operator.or_))
            row = [False, *spans[:-1]] if index == len(segments) - 1 else spans
        else:
            row = [False] + [row[j] and _segment_match(segment, parts[j]) for j in range(len(parts))]
    return row[-1]


def specificity(pattern: str, cap: int) -> tuple[bool, int, int, int]:
    """Sort key of an override: exact path, then longest literal prefix, then longest pattern, then smallest cap."""
    prefix = next((i for i, char in enumerate(pattern) if char in GLOB_CHARS), len(pattern))
    return prefix == len(pattern), prefix, len(pattern), -cap


# --- config (pure) -----------------------------------------------------------------------------------------------

class Config(NamedTuple):
    max_file_loc: int
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    overrides: tuple[tuple[str, int], ...]


def _limit(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{what} must be an int >= 1, got {value!r}")
    return value


def _globs(doc: Mapping[str, Any], key: str, required: bool) -> tuple[str, ...]:
    value = doc.get(key, None if required else [])
    if not isinstance(value, list) or (required and not value):
        raise ValueError(f"{key} must be a {'non-empty ' if required else ''}list of globs")
    return tuple(validate_glob(item, f"{key} entry") for item in value)


def _overrides(doc: Mapping[str, Any]) -> tuple[tuple[str, int], ...]:
    value = doc.get("overrides", {})
    if not isinstance(value, dict):
        raise ValueError("overrides must be an object mapping a glob to an int >= 1")
    return tuple(sorted((validate_glob(pattern, "overrides key"), _limit(cap, f"overrides[{pattern!r}]"))
                        for pattern, cap in value.items()))


def parse_config(doc: Any) -> Config:
    if not isinstance(doc, dict):
        raise ValueError("config must be a JSON object")
    unknown = sorted(set(doc) - CONFIG_KEYS)
    if unknown:
        raise ValueError(f"unknown config key(s): {', '.join(unknown)}")
    version = doc.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version not in SCHEMA_VERSIONS:
        raise ValueError(f"schema_version must be 1, got {version!r}")
    return Config(_limit(doc.get("max_file_loc"), "max_file_loc"), _globs(doc, "include", True),
                  _globs(doc, "exclude", False), _overrides(doc))


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name} is not allowed")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def config_from_text(text: str, label: str) -> Config:
    try:
        return parse_config(json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_keys))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label}: {exc}") from None


def in_scope(path: str, config: Config) -> bool:
    return (any(glob_match(path, p) for p in config.include)
            and not any(glob_match(path, p) for p in config.exclude))


def effective_limit(path: str, config: Config) -> int:
    matching = [(pattern, cap) for pattern, cap in config.overrides if glob_match(path, pattern)]
    if not matching:
        return config.max_file_loc
    return max(matching, key=lambda item: specificity(*item))[1]


# --- ratchet (pure) ----------------------------------------------------------------------------------------------

def _may_overlap(a: str, b: str) -> bool:
    """``False`` only when no path can match both globs (one is a literal path the other does not match)."""
    if not GLOB_CHARS & set(a):
        return glob_match(a, b)
    return glob_match(b, a) if not GLOB_CHARS & set(b) else True


def _new_override_failures(base: Config, pattern: str, cap: int) -> list[str]:
    """Why the override ``pattern: cap`` absent at the merge-base may loosen some path, present or future."""
    if not GLOB_CHARS & set(pattern):
        old = effective_limit(pattern, base)
        return [f"new override {pattern!r} raises its limit from {old} to {cap}"] if cap > old else []
    failures = []
    if cap > base.max_file_loc:
        failures.append(f"new override {pattern!r} ({cap}) exceeds the base max_file_loc {base.max_file_loc}")
    failures += [f"new override {pattern!r} ({cap}) may loosen stricter override {old!r} ({old_cap})"
                 for old, old_cap in base.overrides if old_cap < cap and _may_overlap(pattern, old)]
    return failures


def _override_ratchet(base: Config, live: Config) -> list[str]:
    live_caps, base_caps = dict(live.overrides), dict(base.overrides)
    failures = []
    for pattern, cap in base.overrides:
        if pattern not in live_caps:
            failures.append(f"override {pattern!r} removed")
        elif live_caps[pattern] > cap:
            failures.append(f"override {pattern!r} raised from {cap} to {live_caps[pattern]}")
    for pattern, cap in live.overrides:
        if pattern not in base_caps:
            failures += _new_override_failures(base, pattern, cap)
    return failures


def _raised_limits(base: Config, live: Config, paths: Iterable[str]) -> list[str]:
    raised = [f"{path} ({effective_limit(path, base)} -> {effective_limit(path, live)})" for path in paths
              if in_scope(path, base) and effective_limit(path, live) > effective_limit(path, base)]
    if not raised:
        return []
    more = f" and {len(raised) - 10} more" if len(raised) > 10 else ""
    return [f"effective limit raised for {', '.join(raised[:10])}{more}"]


def config_ratchet(base: Optional[Config], live: Config, paths: Iterable[str]) -> list[str]:
    """Why ``live`` is weaker than the merge-base config ``base`` (``[]`` when ``base`` is ``None``)."""
    if base is None:
        return []
    failures = []
    if live.max_file_loc > base.max_file_loc:
        failures.append(f"max_file_loc raised from {base.max_file_loc} to {live.max_file_loc}")
    failures += [f"include glob {p!r} removed" for p in base.include if p not in live.include]
    failures += [f"exclude glob {p!r} added" for p in live.exclude if p not in base.exclude]
    return failures + _override_ratchet(base, live) + _raised_limits(base, live, paths)


class Oversized(NamedTuple):
    path: str
    loc: int
    limit: int
    base_loc: Optional[int]  # None: absent at the merge-base (or no base)

    @property
    def grandfathered(self) -> bool:
        return self.base_loc is not None and self.loc <= self.base_loc

    def message(self) -> str:
        where = ("new file" if self.base_loc is None else
                 f"grandfathered, was {self.base_loc}" if self.grandfathered else f"grew from {self.base_loc}")
        return f"{self.path}: {self.loc} lines > limit {self.limit} ({where})"


# --- SARIF 2.1.0 (pure) ------------------------------------------------------------------------------------------

SARIF_RULES = {
    "file-loc": "A file in scope stays within its line limit; a pre-existing oversized file may not grow.",
    "structure-ratchet": "The structure config only tightens against the merge-base.",
}
SARIF_RULE_IDS = sorted(SARIF_RULES)


def _sarif_result(rule: str, path: str, message: str, accepted: bool) -> dict[str, Any]:
    location = {"artifactLocation": {"uri": quote(os.fsencode(path), safe="/")}, "region": {"startLine": 1}}
    result: dict[str, Any] = {"ruleId": rule, "ruleIndex": SARIF_RULE_IDS.index(rule), "level": "error",
                              "message": {"text": message}, "locations": [{"physicalLocation": location}]}
    if accepted:
        result["suppressions"] = [{"kind": "external", "status": "accepted",
                                   "justification": "pre-existing oversized file did not grow"}]
    return result


def sarif_log(oversized: Iterable[Oversized], failures: Iterable[str], config_rel: str) -> dict[str, Any]:
    results = [_sarif_result("file-loc", item.path, item.message(), item.grandfathered) for item in oversized]
    results += [_sarif_result("structure-ratchet", config_rel, message, False) for message in failures]
    results.sort(key=lambda r: (r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                                r["message"]["text"]))
    rules = [{"id": rule, "name": rule, "shortDescription": {"text": SARIF_RULES[rule]},
              "defaultConfiguration": {"level": "error"}} for rule in SARIF_RULE_IDS]
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": "factonio-structure-check", "rules": rules}}, "results": results}]}


# --- thin shell --------------------------------------------------------------------------------------------------

def _git(root: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, timeout=GIT_TIMEOUT)


def _git_ok(root: str, *args: str, warnings_fail: bool = False) -> bytes:
    proc = _git(root, *args)
    if proc.returncode != 0 or (warnings_fail and proc.stderr.strip()):
        detail = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise ValueError(f"git {' '.join(args)} failed (exit {proc.returncode}): {detail}")
    return proc.stdout


def in_git(root: str) -> bool:
    try:
        return _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == b"true"
    except FileNotFoundError:
        return False


def git_paths(root: str) -> list[str]:
    tracked = _git_ok(root, "ls-files", "-z")
    # git only warns (exit 0) when it cannot open a directory, so any stderr means an incomplete listing
    untracked = _git_ok(root, "ls-files", "--others", "--exclude-standard", "-z", warnings_fail=True)
    names = (tracked + untracked).split(b"\0")
    return sorted({os.fsdecode(name) for name in names if name})


def _raise(exc: OSError) -> None:
    raise ValueError(f"cannot read directory {exc.filename!r}: {exc.strerror or exc}") from None


def walk_paths(root: str) -> list[str]:
    found: list[str] = []
    for current, dirs, files in os.walk(root, followlinks=False, onerror=_raise):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        rel = os.path.relpath(current, root)
        found += [name if rel == os.curdir else f"{Path(rel).as_posix()}/{name}" for name in files]
        if len(found) > MAX_WALK_ENTRIES:
            raise ValueError(f"more than {MAX_WALK_ENTRIES} files below {root!r}; run inside git")
    return sorted(found)


def read_regular(root: str, rel: str) -> Optional[bytes]:
    """The bytes of ``rel`` below ``root``, ``None`` when absent or not a regular file (symlinks are never followed;
    an intermediate symlinked directory is skipped too)."""
    path = os.path.join(root, rel)
    try:
        parent = os.path.normpath(os.path.join(root, os.path.dirname(rel)))
        if os.path.normpath(os.path.realpath(os.path.dirname(path))) != parent:
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            return None
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def count_lines(data: bytes, label: str) -> int:
    if b"\0" in data:
        raise ValueError(f"{label} contains a NUL byte")
    try:
        return len(data.decode("utf-8").splitlines())
    except UnicodeDecodeError as exc:
        raise ValueError(f"{label} is not valid UTF-8: {exc.reason} at byte {exc.start}") from None


def measure(root: str, paths: Iterable[str], config: Config) -> dict[str, int]:
    """LOC of every regular file in scope; ``ValueError`` (exit 2) when one is unreadable or not UTF-8 text."""
    out = {}
    for rel in paths:
        if not in_scope(rel, config):
            continue
        try:
            data = read_regular(root, rel)
        except OSError as exc:
            raise ValueError(f"{rel} is unreadable: {exc.strerror or exc}") from None
        if data is not None:
            out[rel] = count_lines(data, rel)
    return out


def merge_base(root: str, ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise ValueError(f"base ref must be non-empty and not start with '-': {ref!r}")
    return _git_ok(root, "merge-base", ref, "HEAD").decode("ascii").strip()


def show_at(root: str, commit: str, rel: str) -> Optional[bytes]:
    """The bytes of ``rel`` at ``commit``: ``None`` when absent or not a regular file there (a directory, symlink or
    submodule is never a base); ``ValueError`` when git fails or the blob object is missing or corrupt."""
    listing = _git_ok(root, "--literal-pathspecs", "ls-tree", "-z", commit, "--", rel)
    for record in listing.split(b"\0"):
        meta, _, name = record.partition(b"\t")
        mode, obj_type, oid = (meta.decode("ascii", "replace").split(" ") + ["", "", ""])[:3]
        if os.fsdecode(name) == rel:
            regular = mode in ("100644", "100755") and obj_type == "blob"
            return _git_ok(root, "cat-file", "blob", oid) if regular else None
    return None


def oversized_files(root: str, locs: Mapping[str, int], config: Config, base: Optional[str]) -> list[Oversized]:
    out = []
    for rel, loc in sorted(locs.items()):
        limit = effective_limit(rel, config)
        if loc <= limit:
            continue
        old = show_at(root, base, rel) if base else None
        base_loc = None if old is None else len(old.decode("utf-8", "replace").splitlines())
        out.append(Oversized(rel, loc, limit, base_loc))
    return out


def _inside(real_root: str, path: str) -> str:
    """Root-relative POSIX path of ``path`` (parent resolved); ``ValueError`` when it leaves the root."""
    parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    name = os.path.basename(os.path.abspath(path))
    rel = os.path.relpath(os.path.join(parent, name), real_root)
    if name in ("", os.curdir, os.pardir) or rel.split(os.sep)[0] == os.pardir:
        raise ValueError(f"{path!r} is outside the root {real_root!r}")
    return Path(rel).as_posix()


def read_config(path: str) -> Config:
    """The config at ``path``: missing, non-regular (a symlink included), unreadable or invalid is ``ValueError``."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise ValueError(f"config {path!r} cannot be opened as a regular file: {exc.strerror or exc}") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"config {path!r} is not a regular file")
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    try:
        return config_from_text(data.decode("utf-8"), path)
    except UnicodeDecodeError:
        raise ValueError(f"config {path!r} is not valid UTF-8") from None


def _root_parts(real_root: str, path: str) -> list[str]:
    """Lexical components of ``path`` below its shortest ancestor resolving to the root (never ``..``)."""
    _inside(real_root, path)
    parts = Path(os.path.abspath(path)).parts
    for end in range(1, len(parts)):
        if os.path.realpath(os.path.join(*parts[:end])) == real_root:
            return list(parts[end:])
    raise ValueError(f"{path!r} is outside the root {real_root!r}")


def _open_parent(real_root: str, path: str) -> tuple[int, str]:
    """A directory fd for the parent of ``path``, walked from the root one ``O_NOFOLLOW`` component at a time."""
    *dirs, name = _root_parts(real_root, path)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(real_root, flags)
    for part in dirs:
        try:
            child = os.open(part, flags, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd, name


def write_atomic(real_root: str, path: str, text: str) -> None:
    """Atomically replace ``path`` (inside the root, parent must exist, no symlinks) with ``text``, mode 0o600."""
    dir_fd, name = _open_parent(real_root, path)
    tmp, created_tmp = f".{name}.{os.getpid()}.tmp", False
    try:
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(os.lstat(name, dir_fd=dir_fd).st_mode):
                raise ValueError(f"{name!r} exists and is not a regular file (symlinks are refused)")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dir_fd)
        created_tmp = True
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        if created_tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=dir_fd)
        raise
    finally:
        os.close(dir_fd)


class Outcome(NamedTuple):
    oversized: list[Oversized]
    failures: list[str]
    checked: int
    base: Optional[str]
    config_rel: str


def evaluate(args: argparse.Namespace, real_root: str) -> Outcome:
    config_path = args.config or os.path.join(real_root, DEFAULT_CONFIG)
    config = read_config(config_path)
    git = in_git(real_root)
    ref = None if args.no_base else args.base
    if ref is not None and not git:
        raise ValueError(f"--base {ref} needs --root inside a git work tree")
    locs = measure(real_root, git_paths(real_root) if git else walk_paths(real_root), config)
    commit = None if ref is None else merge_base(real_root, ref)
    config_rel = _inside(real_root, config_path) if commit else Path(config_path).as_posix()
    old = show_at(real_root, commit, config_rel) if commit else None
    base_config = None if old is None else config_from_text(old.decode("utf-8", "replace"), f"{config_rel} at {ref}")
    failures = config_ratchet(base_config, config, locs)
    return Outcome(oversized_files(real_root, locs, config, commit), failures, len(locs), commit, config_rel)


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Git-relative file-LOC structure check.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--config", default=None, help=f"default: <root>/{DEFAULT_CONFIG}")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or None,
                       help="ratchet against merge-base(REF, HEAD) (default: FACTONIO_BASE_REF)")
    group.add_argument("--no-base", action="store_true", help="no ratchet: every oversized file fails")
    parser.add_argument("--sarif", default=None, help="write a SARIF 2.1.0 log to PATH (inside --root)")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


def _fail(exc: BaseException) -> int:
    print(f"structure_check: {exc}", file=sys.stderr)
    return 2


def _report(args: argparse.Namespace, outcome: Outcome) -> int:
    violations = [item for item in outcome.oversized if not item.grandfathered]
    ok = not violations and not outcome.failures
    if args.json:
        print(json.dumps({"ok": ok, "base": outcome.base, "checked_files": outcome.checked,
                          "violations": [item._asdict() for item in violations],
                          "grandfathered": [item._asdict() for item in outcome.oversized if item.grandfathered],
                          "ratchet_failures": outcome.failures}, indent=2, sort_keys=True))
    else:
        lines = [item.message() for item in violations] + outcome.failures
        kept = len(outcome.oversized) - len(violations)
        print("\n".join(lines) if lines else
              f"structure_check: {outcome.checked} files checked, no violations ({kept} grandfathered)")
    return 0 if ok else 1


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    real_root = os.path.realpath(args.root)
    try:
        if not os.path.isdir(real_root):
            raise ValueError(f"--root {args.root!r} is not a directory")
        outcome = evaluate(args, real_root)
        if args.sarif:
            log = sarif_log(outcome.oversized, outcome.failures, outcome.config_rel)
            write_atomic(real_root, args.sarif, json.dumps(log, indent=2, sort_keys=True) + "\n")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return _fail(exc)
    return _report(args, outcome)


if __name__ == "__main__":
    sys.exit(main())
