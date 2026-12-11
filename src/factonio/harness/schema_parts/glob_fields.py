"""Stdlib-only glob matching (bounded NFA over `*` / `**` / `?` tokens) and the glob, number and path field
validators built on it: repo globs, code-health / mutation / visual metadata, setup cwd, watched files,
feature maps and frozen-baseline prefix matching.
"""

from __future__ import annotations

import functools
import math
import os
import re
from typing import Any, Iterable, Optional, Sequence, TypeGuard


HARNESS_DIR_NAME = ".factonio"


SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", HARNESS_DIR_NAME, ".worktrees", "node_modules", ".venv", "venv", "env",
    "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", ".nox", "dist", "build",
    "target", "vendor", ".next", ".nuxt", "coverage", ".cache", "site-packages",
})


def is_str_list(value: Any, *, non_empty_items: bool = False) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, str) and (v.strip() or not non_empty_items) for v in value
    )


# `glob_to_regex` refuses more `*` / `**` / `**/` runs than this: each one is a backtracking point of the regex, so
# `*a*a*a...b` against a long path is a ReDoS. `glob_matches` never needs the cap (see `_nfa_glob_match`).
MAX_GLOB_WILDCARDS = 8


# Globs with at most this many star runs match through the C regex engine (polynomial of this degree at worst).
_REGEX_SAFE_STARS = 2


_GLOB_TOKEN_RE = re.compile(r"\*\*/|\*\*|\*|\?|[^*?]", re.DOTALL)


_GLOB_REGEX = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}


_STAR_TOKENS = frozenset({"*", "**", "**/"})


def merge_stars(prev: str, tok: str) -> Optional[str]:
    """The one star token matching what the adjacent ``prev`` + ``tok`` match (None when they must stay apart)."""
    if prev not in _STAR_TOKENS or tok not in _STAR_TOKENS:
        return None
    if "**" in (prev, tok):
        return "**"
    return prev if prev == tok else None


@functools.lru_cache(maxsize=1024)
def glob_tokens(pattern: str) -> tuple[str, ...]:
    """A glob as `*` / `**` / `**/` / `?` / single-character tokens; a trailing `/` adds `**` (everything below), and
    adjacent star runs collapse into the one token matching the same paths (`***`, `**/**/` and `**/**` included)."""
    pat = pattern.strip()
    if pat.startswith("./"):
        pat = pat[2:]
    out: list[str] = []
    for tok in [*_GLOB_TOKEN_RE.findall(pat), *(["**"] if pat.endswith("/") else [])]:
        merged = merge_stars(out[-1], tok) if out else None
        if merged is None:
            out.append(tok)
        else:
            out[-1] = merged
    return tuple(out)


def star_count(tokens: Sequence[str]) -> int:
    return sum(tok in _STAR_TOKENS for tok in tokens)


@functools.lru_cache(maxsize=1024)
def tokens_regex(tokens: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"\A" + "".join(_GLOB_REGEX.get(tok) or re.escape(tok) for tok in tokens) + r"\Z", re.DOTALL)


def validate_glob_pattern(pattern: str, label: str = "glob") -> tuple[str, ...]:
    """The tokens of ``pattern``; more than `MAX_GLOB_WILDCARDS` star runs raise ``ValueError`` (a manifest glob that
    pathological is a schema error, never a silent zero-match)."""
    tokens = glob_tokens(pattern)
    if star_count(tokens) > MAX_GLOB_WILDCARDS:
        raise ValueError(f"{label} {pattern!r} has more than {MAX_GLOB_WILDCARDS} wildcards")
    return tokens


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """`*` (one segment), `?`, `**` / `**/` (any depth) and a trailing `/` (everything below) as an anchored regex that
    matches newlines like any other character; more than `MAX_GLOB_WILDCARDS` star runs raise ``ValueError``."""
    return tokens_regex(validate_glob_pattern(pattern))


def glob_closure(tokens: Sequence[str], states: set[int]) -> set[int]:
    """``states`` plus every state reachable by letting star tokens match nothing (a negative state ``~i`` is inside
    a started `**/` run and has no such shortcut: it must still reach a `/`)."""
    out = set(states)
    for i in sorted(s for s in states if s >= 0):
        while i < len(tokens) and tokens[i] in _STAR_TOKENS:
            i += 1
            out.add(i)
    return out


def glob_step(tokens: Sequence[str], states: set[int], ch: str) -> set[int]:
    nxt: set[int] = set()
    for state in states:
        i = ~state if state < 0 else state
        tok = tokens[i] if i < len(tokens) else ""
        if tok == "**/":
            nxt.add(~i)
            if ch == "/":
                nxt.add(i + 1)
        elif tok == "**" or (tok == "*" and ch != "/"):
            nxt.add(i)
        elif (tok == "?" and ch != "/") or (tok not in _GLOB_REGEX and tok == ch):
            nxt.add(i + 1)
    return glob_closure(tokens, nxt)


def nfa_glob_match(tokens: Sequence[str], path: str) -> bool:
    """Linear-time (path length x glob length) simulation of the glob, never backtracking."""
    states = glob_closure(tokens, {0})
    for ch in path:
        states = glob_step(tokens, states, ch)
        if not states:
            return False
    return len(tokens) in states


def glob_matches(pattern: str, rel_path: str) -> bool:
    """True when a POSIX-relative path matches a feature-map glob (`*`, `?`, `**`); never raises and never backtracks
    exponentially: a glob with many star runs is simulated linearly instead of compiled to a regex."""
    tokens = glob_tokens(pattern)
    path = rel_path.replace(os.sep, "/")
    if star_count(tokens) <= _REGEX_SAFE_STARS:
        return tokens_regex(tokens).fullmatch(path) is not None
    return nfa_glob_match(tokens, path)


def any_match(patterns: Iterable[str], rel_path: str) -> bool:
    return any(glob_matches(p, rel_path) for p in patterns)


# Formal invariants may cover the harness's own files (e.g. `.factonio/model.cfg`), so their inventory keeps
# `.factonio/` while every other skipped directory (`.git/`, venvs, build output) stays excluded.
INVARIANT_SKIP_DIRS = SKIP_DIRS - {HARNESS_DIR_NAME}


def glob_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{label} must be a non-empty list of non-empty glob strings; got {value!r}")
    for v in value:
        validate_glob_pattern(v, label)
    return [v.strip() for v in value]


def unnormalized_repo_glob(glob: str) -> bool:
    """Whether a `baseline_paths` / `covers` / `watch_paths` glob is not a normalized repo-relative POSIX path: a
    leading `/`, a backslash, or an empty, `.` or `..` component (`alias/../snapshots/home.png` names no committed
    blob, so protecting it would silently protect nothing). A single trailing `/` (directory glob) is allowed."""
    pat = glob.strip()
    if not pat or pat.startswith("/") or "\\" in pat:
        return True
    return any(part in ("", ".", "..") for part in (pat[:-1] if pat.endswith("/") else pat).split("/"))


def repo_glob_list(value: Any, label: str) -> list[str]:
    globs = glob_list(value, label)
    bad = [g for g in globs if unnormalized_repo_glob(g)]
    if bad:
        raise ValueError(
            f"{label} must be normalized repo-relative paths/globs without a leading '/', "
            f"backslashes, empty, '.' or '..' segments; got {bad!r}"
        )
    return globs


def valid_max_diff(value: Any) -> TypeGuard[int | float]:
    """Whether ``value`` is a real finite non-negative int/float (never a bool, string or None)."""
    return finite_number(value) and value >= 0


def finite_number(value: Any) -> bool:
    """A real finite int/float (never a bool, string or None)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # Only floats can be non-finite; `math.isfinite` on a huge JSON int raises OverflowError.
    return not (isinstance(value, float) and not math.isfinite(value))


def valid_percent(value: Any) -> TypeGuard[int | float]:
    """A real finite int/float percentage in ``[0, 100]`` (shared by validation and gate-loosening)."""
    return finite_number(value) and 0 <= value <= 100


def positive_int(value: Any) -> TypeGuard[int]:
    return type(value) is int and value > 0


def valid_positive_number(value: Any) -> TypeGuard[int | float]:
    return finite_number(value) and value > 0


def validate_bool_meta(present: dict[str, Any], key: str, label: str) -> dict[str, Any]:
    if key not in present:
        return {}
    if not isinstance(present[key], bool):
        raise ValueError(f"{label}.{key} must be a boolean; got {present[key]!r}")
    return {key: present[key]}


def validate_code_health_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "max_crap" in present:
        if not valid_positive_number(present["max_crap"]):
            raise ValueError(f"{label}.max_crap must be a finite positive number; got {present['max_crap']!r}")
        meta["max_crap"] = present["max_crap"]
    if "max_clone_percent" in present:
        value = present["max_clone_percent"]
        if not valid_percent(value):
            raise ValueError(f"{label}.max_clone_percent must be a finite number in [0, 100]; got {value!r}")
        meta["max_clone_percent"] = value
    return {**meta, **validate_bool_meta(present, "changed_only", label)}


PATH_FORBIDDEN_CHARS = frozenset("\\*?[]`\x00\n\r")


def validate_repo_file_path(value: Any, label: str) -> str:
    """A normalized repo-relative POSIX file path (never a glob): no leading/trailing `/`, backslash, empty, `.`
    or `..` segment, glob metacharacter, newline, NUL, backtick, or whitespace other than inner single spaces."""
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"{label} must be a non-empty repo-relative file path; got {value!r}")
    segments = value.split("/")
    bad_char = any(ch in PATH_FORBIDDEN_CHARS or (ch.isspace() and ch != " ") for ch in value)
    bad_segment = any(seg in ("", ".", "..") or seg != seg.strip() or "  " in seg for seg in segments)
    if bad_char or bad_segment:
        raise ValueError(
            f"{label} must be a normalized repo-relative POSIX path without backslashes, glob characters, "
            f"empty, '.' or '..' segments, newlines, NUL, backticks or stray whitespace; got {value!r}"
        )
    return value


def validate_mutation_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "manifest_path" in present:
        meta["manifest_path"] = validate_repo_file_path(present["manifest_path"], f"{label}.manifest_path")
    if "min_kill_rate" in present:
        value = present["min_kill_rate"]
        if not valid_percent(value):
            raise ValueError(f"{label}.min_kill_rate must be a finite number in [0, 100]; got {value!r}")
        meta["min_kill_rate"] = value
    if "max_mutants" in present:
        value = present["max_mutants"]
        if not positive_int(value):
            raise ValueError(f"{label}.max_mutants must be a positive integer; got {value!r}")
        meta["max_mutants"] = value
    return {**meta, **validate_bool_meta(present, "changed_only", label)}


def validate_visual_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "baseline_paths" in present:
        meta["baseline_paths"] = repo_glob_list(present["baseline_paths"], f"{label}.baseline_paths")
    if "frozen_baseline" in present:
        if not isinstance(present["frozen_baseline"], bool):
            raise ValueError(f"{label}.frozen_baseline must be a boolean")
        meta["frozen_baseline"] = present["frozen_baseline"]
    elif "baseline_paths" in meta:
        meta["frozen_baseline"] = True
    if "max_diff" in present:
        if not valid_max_diff(present["max_diff"]):
            raise ValueError(f"{label}.max_diff must be a finite non-negative number; got {present['max_diff']!r}")
        meta["max_diff"] = present["max_diff"]
    return meta


MAX_SETUP_TIMEOUT = 1800


def validate_setup_timeout(value: Any) -> int | float:
    if not valid_positive_number(value) or value > MAX_SETUP_TIMEOUT:
        raise ValueError(f"setup_timeout must be a finite positive number of seconds <= {MAX_SETUP_TIMEOUT}; "
                         f"got {value!r}")
    return value


MAX_WATCHED_FILES = 256


# `.git` and the harness itself are guarded by gate loosening; never a setup cwd or a watched_files pattern.
_PROTECTED_TOP_DIRS = frozenset({".git", HARNESS_DIR_NAME})


def validate_setup_cwd(value: Any, label: str) -> str:
    """``"."`` (the Repository root) or a normalized repo-relative directory outside ``.git`` / ``.factonio``."""
    if value == ".":
        return value
    try:
        cwd = validate_repo_file_path(value, label)
    except ValueError:
        cwd = None
    if cwd is None or cwd.split("/")[0] in _PROTECTED_TOP_DIRS:
        raise ValueError(f"{label} must be '.' or a normalized repo-relative directory outside .git and "
                         f"{HARNESS_DIR_NAME} (no '..', globs, backslashes or a leading/trailing '/'); got {value!r}")
    return cwd


def protected_top_dir_globs(globs: Iterable[str]) -> list[str]:
    """The ``globs`` whose first path segment is ``.git`` or ``.factonio`` (guarded by gate loosening, so never a
    watched file nor a waived path)."""
    return [g for g in globs if g.split("/")[0] in _PROTECTED_TOP_DIRS]


def validate_watched_files(value: Any) -> list[str]:
    """1..`MAX_WATCHED_FILES` normalized repo-relative path / glob patterns outside ``.git`` and ``.factonio``."""
    globs = repo_glob_list(value, "watched_files")
    if len(globs) > MAX_WATCHED_FILES:
        raise ValueError(f"watched_files must declare at most {MAX_WATCHED_FILES} patterns")
    protected = protected_top_dir_globs(globs)
    if protected:
        raise ValueError(f"watched_files must not name .git or {HARNESS_DIR_NAME} (gate loosening already guards "
                         f"them); got {protected!r}")
    return globs


MAX_GAP_WAIVER_PATHS = 32


def gap_waiver_paths(value: Any, label: str) -> list[str]:
    if isinstance(value, list) and len(value) > MAX_GAP_WAIVER_PATHS:
        raise ValueError(f"{label}.paths must declare at most {MAX_GAP_WAIVER_PATHS} globs")
    globs = repo_glob_list(value, f"{label}.paths")
    if globs != value or len(set(globs)) != len(globs):
        raise ValueError(f"{label}.paths must be unique globs without leading/trailing whitespace; got {value!r}")
    protected = protected_top_dir_globs(globs)
    if protected:
        raise ValueError(f"{label}.paths must not name .git or {HARNESS_DIR_NAME}; got {protected!r}")
    return globs


def watched_file_matches(patterns: Iterable[Any], paths: Iterable[str]) -> list[str]:
    """The sorted unique ``paths`` matching any stripped string glob of ``patterns`` (`glob_matches`)."""
    globs = list(dict.fromkeys(p.strip() for p in patterns if isinstance(p, str) and p.strip()))
    return sorted({p for p in paths if any_match(globs, p)}) if globs else []


def receipt_duration(value: Any) -> float:
    """A finite non-negative ``duration_s`` as a float, else ``0.0`` (an int too large for a float never raises)."""
    if not valid_max_diff(value):
        return 0.0
    try:
        return float(value)
    except OverflowError:
        return 0.0


def feature_map_errors(fmap: list[Any]) -> list[str]:
    errors: list[str] = []
    ids: set[str] = set()
    for idx, feat in enumerate(fmap):
        fid = feat.get("id") if isinstance(feat, dict) else None
        if not isinstance(fid, str) or not fid.strip():
            errors.append(f"feature_map[{idx}] must be an object with a non-empty string `id`; got {fid!r}")
            continue
        if fid in ids:
            errors.append(f"feature_map has duplicate id {fid!r}")
        ids.add(fid)
        if not is_str_list(feat.get("paths"), non_empty_items=True) or not feat.get("paths"):
            errors.append(f"feature_map[{idx}] ({fid}) `paths` must be a non-empty list of glob strings")
        else:
            errors.extend(_glob_errors(feat["paths"], f"feature_map[{idx}] ({fid}) `paths`"))
        for key in ("commands", "scenarios"):
            if key in feat and not is_str_list(feat[key]):
                errors.append(f"feature_map[{idx}] ({fid}) `{key}` must be a list of strings")
        if "surface" in feat and not isinstance(feat["surface"], str):
            errors.append(f"feature_map[{idx}] ({fid}) `surface` must be a string")
        errors.extend(feature_read_only_probe_errors(f"feature_map[{idx}] ({fid})", feat))
    return errors


def _glob_errors(globs: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for glob in globs:
        try:
            validate_glob_pattern(glob, label)
        except ValueError as exc:
            errors.append(str(exc))
    return errors


def feature_read_only_probe_errors(label: str, feat: dict[str, Any]) -> list[str]:
    """`read_only: true` declares every command a pure query (read-only probe): it needs commands; `watch_paths` needs it."""
    read_only = feat.get("read_only", False)
    if not isinstance(read_only, bool):
        return [f"{label} `read_only` must be a boolean; got {read_only!r}"]
    errors: list[str] = []
    if read_only and not (is_str_list(feat.get("commands"), non_empty_items=True) and feat.get("commands")):
        errors.append(f"{label} `read_only: true` requires a non-empty `commands` list of non-empty strings")
    if "watch_paths" in feat:
        if not read_only:
            errors.append(f"{label} `watch_paths` is only allowed with `read_only: true`")
        else:
            try:
                repo_glob_list(feat["watch_paths"], f"{label} `watch_paths`")
            except ValueError as exc:
                errors.append(str(exc))
    return errors


def surfaces_errors(surfaces: Any) -> list[str]:
    if surfaces is None:
        return []
    if not isinstance(surfaces, dict):
        return ["harness.json `discovered_surfaces` must be an object"]
    return [f"harness.json `discovered_surfaces.{key}` must be a list of strings"
            for key in ("routes", "cli_commands", "entrypoints") if key in surfaces and not is_str_list(surfaces[key])]


def formal_spec_hooks(hooks: Iterable[Any]) -> list[dict[str, Any]]:
    """Well-typed `formal_spec` hooks declaring a non-empty `covers` glob list (malformed ones are schema errors)."""
    return [
        h for h in hooks
        if isinstance(h, dict) and h.get("kind") == "formal_spec"
        and is_str_list(h.get("covers"), non_empty_items=True) and h.get("covers")
    ]


def frozen_baseline_globs(hook: dict[str, Any]) -> list[str]:
    """`baseline_paths` of a `visual_diff` hook whose baseline is frozen (the default once paths are set)."""
    if not isinstance(hook, dict) or hook.get("kind") != "visual_diff" or hook.get("frozen_baseline") is False:
        return []
    paths = hook.get("baseline_paths")
    return [p.strip() for p in paths] if is_str_list(paths, non_empty_items=True) and paths else []


def could_prefix_match(globs: Iterable[str], rel: str) -> bool:
    """Whether some path strictly below the directory ``rel`` could match one of ``globs`` (component-wise; a
    `**` component at or before the depth of ``rel`` may match anything below it)."""
    parts = rel.split("/")
    for glob in globs:
        pat = glob.strip()
        gparts = [*pat.split("/")[:-1], "**"] if pat.endswith("/") else pat.split("/")
        for n, gp in enumerate(gparts):
            if "**" in gp:
                return True
            if n == len(parts):
                return True  # every component of ``rel`` matched and the glob continues below it
            if not glob_matches(gp, parts[n]):
                break
    return False


def concrete_prefix_match(globs: Iterable[str], rel: str) -> bool:
    """Whether ``rel`` names a directory the glob spells out before any `**` component (`snapshots` for
    `snapshots/**` or `snapshots/*.png`, never an arbitrary `docs/tool_link` under a leading `**/*.png`)."""
    parts = rel.split("/")
    for glob in globs:
        pat = glob.strip()
        gparts = [*pat.split("/")[:-1], "**"] if pat.endswith("/") else pat.split("/")
        if len(gparts) > len(parts) and all("**" not in gp and glob_matches(gp, part)
                                            for gp, part in zip(gparts, parts, strict=False)):
            return True
    return False
