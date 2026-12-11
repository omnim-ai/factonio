"""Stdlib-only workspace and CI text scanners of the profile core: `go.mod` direct requires, workspace members
(`package.json`, `Cargo.toml`, `pnpm-workspace.yaml`, `go.work`, Gradle settings), safe subdirectories and
POSIX quoting, and CI run-step / script shell parsing.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Callable, Iterable, Mapping, Optional

# `manifest_deps` owns these three names (`profiles._TEST_DIRS` / `_VENDOR_DIRS` / `_dig`). They are repeated here, as
# `harness.approval` repeats schema names, because importing a sibling part would make this part less stable than the
# `harness.profiles` facade importing it (a Stable Dependencies violation, see `tests/test_architecture_invariants.py`).
TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})
# Non-hidden `harness.schema.SKIP_DIRS` (vendored / build output): never a polyglot subproject.
VENDOR_DIRS = frozenset({
    "node_modules", "venv", "env", "__pycache__", "dist", "build", "target", "vendor", "coverage", "site-packages",
})


def dig(manifest: Any, *keys: str) -> Any:
    for key in keys:
        manifest = manifest.get(key) if isinstance(manifest, dict) else None
    return manifest


_GO_INDIRECT_RE = re.compile(r"//\s*indirect\b")


def go_direct_requires(text: Any) -> list[str]:
    """Module paths of ``go.mod`` ``require`` directives (single lines and ``require (`` blocks) whose line is not
    marked ``// indirect``."""
    out: list[Optional[str]] = []
    in_block = False
    for raw in text.splitlines() if isinstance(text, str) else []:
        code = strip_go_comment(raw)
        tokens = code.split()
        direct = not _GO_INDIRECT_RE.match(raw[len(code):].strip())
        if in_block:
            in_block = tokens != [")"]
            if len(tokens) == 2 and direct:
                out.append(go_path(tokens[0]))
        elif re.fullmatch(r"require\s*\(", code.strip()):
            in_block = True
        elif len(tokens) == 3 and tokens[0] == "require" and direct:
            out.append(go_path(tokens[1]))
    return [p for p in out if p]


def requires_go_module(module: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: any(p == module or p.startswith(f"{module}/") for p in go_direct_requires(m.get("go_mod")))


MAX_WORKSPACE_LINES = 2000


MAX_WORKSPACE_PATTERNS = 128


MAX_PATTERN_LEN = 256


MAX_PATTERN_WILDCARDS = 8


_GLOB_CHARS = "*?[]"


def sanitize_pattern(raw: Any, *, literal: bool = False) -> Optional[str]:
    """A repo-relative workspace pattern, or None for anything that could escape or blow up the match."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.rstrip("/")
    if not text or len(text) > MAX_PATTERN_LEN or text[0] == "/" or "\\" in text:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    if any(seg in ("", ".", "..") for seg in text.split("/")):
        return None
    wildcards = sum(text.count(ch) for ch in _GLOB_CHARS)
    if wildcards > (0 if literal else MAX_PATTERN_WILDCARDS):
        return None
    return text


def clean_patterns(items: Any, *, literal: bool = False) -> list[str]:
    out: list[str] = []
    for raw in items[:MAX_WORKSPACE_PATTERNS] if isinstance(items, list) else []:
        pattern = sanitize_pattern(raw, literal=literal)
        if pattern is not None and pattern not in out:
            out.append(pattern)
    return out


def partition_patterns(items: Any) -> tuple[list[str], list[str]]:
    """``(includes, excludes)`` of a workspace list; ``!pattern`` entries are exclusions."""
    texts = [i.strip() for i in items[:MAX_WORKSPACE_PATTERNS] if isinstance(i, str)] if isinstance(items, list) else []
    return (clean_patterns([t for t in texts if not t.startswith("!")]),
            clean_patterns([t[1:] for t in texts if t.startswith("!")]))


def parse_package_json_workspaces(package_json: Any) -> tuple[list[str], list[str]]:
    """``package.json`` ``workspaces`` as an array or ``{"packages": [...]}``."""
    workspaces = package_json.get("workspaces") if isinstance(package_json, dict) else None
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    return partition_patterns(workspaces)


def parse_cargo_workspaces(cargo: Any) -> tuple[list[str], list[str]]:
    """``Cargo.toml`` ``[workspace]`` ``members`` and ``exclude``."""
    return clean_patterns(dig(cargo, "workspace", "members")), clean_patterns(dig(cargo, "workspace", "exclude"))


# A plain YAML scalar that resolves to null / bool / number, never a string (YAML 1.1 bools included, fail-closed).
_YAML_NON_STRING_RE = re.compile(
    r"(?i)~|null|true|false|yes|no|on|off"
    r"|[-+]?(?:\.inf|\.nan|0x[0-9a-f_]+|0o[0-7_]+|0b[01_]+|(?=[0-9._]*[0-9])[0-9_]*\.?[0-9_]*(?:e[-+]?[0-9]+)?)")


# Plain scalars cannot start with these YAML indicators; ``!`` stays allowed as the pnpm exclusion prefix.
_YAML_PLAIN_INDICATORS = "[]{},&*|>'\"%@`#"


# One flow-sequence item: a double-quoted, single-quoted or plain (no ``,[]{}``, no `` #`` comment, no trailing
# whitespace) scalar. Every alternative starts on a distinct character class, so matching never backtracks
# exponentially on long unclosed lines.
_YAML_FLOW_ITEM = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s,\[\]{}#'"](?:[^\s,\[\]{}#]|#|\s+[^\s,\[\]{}#])*)"""


_YAML_FLOW_RE = re.compile(rf"\[\s*(?:{_YAML_FLOW_ITEM}\s*(?:,\s*{_YAML_FLOW_ITEM}\s*)*(?:,\s*)?)?\]")


def yaml_comment_only(rest: str) -> bool:
    """True when ``rest`` (text after a complete YAML node) is blank or a whitespace-separated ``#`` comment."""
    return not rest.strip() or (rest[0] in " \t" and rest.strip().startswith("#"))


def yaml_quoted(value: str) -> Optional[tuple[str, str]]:
    """``(inner, rest)`` of a leading quoted scalar (``''`` escapes a single quote), or None when unterminated or
    using double-quote backslash escapes (unsupported, fail-closed)."""
    quote, out, index = value[0], [], 1
    while index < len(value):
        ch = value[index]
        if ch == quote and quote == "'" and value[index + 1:index + 2] == "'":
            out.append("'")
            index += 2
            continue
        if ch == quote:
            return "".join(out), value[index + 1:]
        if ch == "\\" and quote == '"':
            return None
        out.append(ch)
        index += 1
    return None


def yaml_scalar(text: str) -> Optional[str]:
    """One YAML string scalar, or None for non-strings (null / bool / number), unterminated quotes, trailing
    non-comment text after a quoted scalar, nested collections, mappings and other unsupported plain scalars."""
    value = text.strip()
    if value[:1] in ("'", '"'):
        quoted = yaml_quoted(value)
        return quoted[0] if quoted is not None and yaml_comment_only(quoted[1]) else None
    plain = re.split(r"\s#", value, maxsplit=1)[0].strip()
    if not plain or plain[0] in _YAML_PLAIN_INDICATORS or re.match(r"[-?:](?:\s|$)", plain):
        return None
    if re.search(r":(?:\s|$)", plain) or _YAML_NON_STRING_RE.fullmatch(plain):
        return None
    return plain


def yaml_flow_items(rest: str) -> Optional[list[Optional[str]]]:
    """Scalars of a one-line ``[...]`` flow sequence split outside quotes, or None when it is unclosed, nested
    or followed by non-comment text."""
    match = _YAML_FLOW_RE.match(rest)
    if match is None or not yaml_comment_only(rest[match.end():]):
        return None
    return [yaml_scalar(token) for token in re.findall(_YAML_FLOW_ITEM, match.group()[1:-1])]


def yaml_block_items(lines: list[str]) -> Optional[list[Optional[str]]]:
    """``- item`` scalars up to the next column-0 key, or None when an indented non-item line (a continuation,
    nested mapping or other unsupported construct) makes the block ambiguous."""
    items: list[Optional[str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped[0] == "-" and stripped[1:2] in ("", " ", "\t"):
            items.append(yaml_scalar(stripped[1:]))
        elif line[0].isspace():
            return None
        else:
            break
    return items


def parse_pnpm_workspace_yaml(text: Any) -> tuple[list[str], list[str]]:
    """The ``packages:`` block or one-line flow list of ``pnpm-workspace.yaml`` (no YAML dependency, bounded
    lines). Non-string or malformed items are dropped; an ambiguous block or malformed flow list yields nothing."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    for index, line in enumerate(lines):
        if not line.startswith("packages:") or line[9:10] not in ("", " ", "\t"):
            continue
        rest = line[9:].strip()
        if not rest or rest.startswith("#"):
            items = yaml_block_items(lines[index + 1:])
        else:
            items = yaml_flow_items(rest) if rest.startswith("[") else None
        return partition_patterns(items)
    return [], []


def strip_go_comment(line: str) -> str:
    quote = ""
    for index, ch in enumerate(line):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"`":
            quote = ch
        elif line.startswith("//", index):
            return line[:index]
    return line


def go_path(token: str) -> Optional[str]:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"`":
        return token[1:-1]
    return None if any(ch.isspace() or ch in "\"`" for ch in token) else token


def parse_go_work_uses(text: Any) -> list[str]:
    """Literal directories of ``go.work`` ``use`` directives; an unclosed ``use (`` block is dropped."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    paths: list[Optional[str]] = []
    block: Optional[list[Optional[str]]] = None
    for raw in lines:
        line = strip_go_comment(raw).strip()
        if block is not None:
            if line == ")":
                paths, block = paths + block, None
            elif line:
                block.append(go_path(line))
            continue
        single = re.fullmatch(r"use\s+([^(\s].*)", line)
        if single:
            paths.append(go_path(single.group(1)))
        elif re.fullmatch(r"use\s*\(", line):
            block = []
    return clean_patterns(paths, literal=True)


_GRADLE_SKIPS = (("/*", "*/"), ("//", "\n"), ('"""', '"""'), ("'''", "'''"))


_BLOCK_COMMENT_RE = re.compile(r"(/\*)|\*/")


def gradle_skip_end(text: str, index: int, opener: str, closer: str) -> int:
    """Start of the ``closer`` ending the region opened at ``index`` (``/* */`` nest, as in Kotlin), or -1."""
    if opener != "/*":
        return text.find(closer, index + len(opener))
    depth = 0
    for match in _BLOCK_COMMENT_RE.finditer(text, index):
        depth += 1 if match.group(1) else -1
        if depth == 0:
            return match.start()
    return -1


def quote_after(quote: str, escaped: bool, ch: str) -> tuple[str, bool]:
    """``(quote, escaped)`` after ``ch`` inside a ``quote``-delimited string: ``\\`` escapes the next character."""
    if escaped:
        return quote, False
    return ("" if ch == quote else quote), ch == "\\"


def _gradle_skip(text: str, index: int) -> Optional[tuple[str, int]]:
    """``(replacement, resume index)`` for a comment or triple-quoted string opening at ``index`` (newlines kept; a
    string keeps only its delimiters), ``("", -1)`` when unterminated, else None."""
    for opener, closer in _GRADLE_SKIPS:
        if text.startswith(opener, index):
            end = gradle_skip_end(text, index, opener, closer)
            if end == -1:
                return "", -1
            keep = opener if opener == closer else ""
            return keep + "\n" * text.count("\n", index, end) + keep, end + len(closer.strip("\n"))
    return None


def strip_gradle_comments(text: str) -> str:
    """``text`` without (nested) ``/* */`` blocks, ``//`` comments outside quotes, or triple-quoted string contents
    (newlines kept); an unterminated block or triple-quoted string drops the rest."""
    out: list[str] = []
    quote, escaped, index = "", False, 0
    while index < len(text):
        ch = text[index]
        skip = None if quote else _gradle_skip(text, index)
        if skip is not None:
            if skip[1] == -1:
                break
            out.append(skip[0])
            index = skip[1]
            continue
        if quote:
            quote, escaped = ("", False) if ch == "\n" else quote_after(quote, escaped, ch)
        elif ch in "'\"":
            quote = ch
        out.append(ch)
        index += 1
    return "".join(out)


def _gradle_args(text: str, start: int, paren: bool) -> tuple[list[str], int]:
    """Top-level comma-split arguments from ``start`` (outside quotes and nested ``()[]{}``) and the index where they
    end: the matching ``)`` when ``paren`` (``([], -1)`` when unclosed), else the end of the first top-level line
    not ending in ``,``."""
    tokens: list[str] = []
    quote, escaped, nested, begin, line = "", False, 0, start, start
    for index in range(start, len(text)):
        ch = text[index]
        if ch == "\n" and not (paren or nested):
            if not text[line:index].rstrip().endswith(","):
                return tokens + [text[begin:index]], index
            quote, escaped, line = "", False, index + 1
        elif quote:
            quote, escaped = quote_after(quote, escaped, ch)
        elif ch in "'\"":
            quote = ch
        elif ch == "," and not nested:
            tokens.append(text[begin:index])
            begin = index + 1
        elif ch == ")" and paren and not nested:
            return tokens + [text[begin:index]], index
        elif ch in "([{)]}":
            nested = max(nested + (1 if ch in "([{" else -1), 0)
    return ([], -1) if paren else (tokens + [text[begin:]], len(text))


def gradle_module_dir(token: str) -> Optional[str]:
    """``a/b`` for a plain ``':a:b'`` / ``\":a:b\"`` literal, else None (templates, escapes, empty or traversal
    segments, separators, whitespace); glob characters are left to the literal `_clean_patterns`."""
    value = token.strip()
    if value[:1] not in ("'", '"') or value[-1] != value[0]:
        return None
    name = value[1:-1].removeprefix(":")
    if any(ch in "$\\'\"/" or ch.isspace() for ch in name):
        return None
    parts = name.split(":")
    return None if any(p in ("", ".", "..") for p in parts) else "/".join(parts)


_GRADLE_INCLUDE_RE = re.compile(r"^[ \t]*include(?:[ \t]*(\()|[ \t]+)", re.MULTILINE)


_GRADLE_PROJECT_DIR_RE = re.compile(r"\b(?:projectDir|setProjectDir)\b")


_GRADLE_LITERAL_REMAP_RE = re.compile(
    r"(?<![\w$])project\s*\(\s*(\"[^\"\n]*\"|'[^'\n]*')\s*\)\s*\.\s*(?:projectDir|setProjectDir)\b")


def mask_gradle_strings(text: str) -> str:
    """``text`` with ordinary quoted string contents blanked (delimiters and newlines kept)."""
    out: list[str] = []
    quote, escaped = "", False
    for ch in text:
        if quote:
            quote, escaped = ("", False) if ch == "\n" else quote_after(quote, escaped, ch)
            out.append(" " if quote else ch)
        else:
            quote = ch if ch in "'\"" else ""
            out.append(ch)
    return "".join(out)


def gradle_remapped_dirs(clean: str) -> Optional[set[str]]:
    """Module directories remapped by literal ``project(":x").projectDir`` / ``.setProjectDir``; None (fail closed)
    when ``projectDir`` appears outside quotes in any other form (dynamic remapping) or with a non-literal path."""
    literal = {m.end(): gradle_module_dir(m.group(1)) for m in _GRADLE_LITERAL_REMAP_RE.finditer(clean)}
    dirs = {literal.get(m.end()) for m in _GRADLE_PROJECT_DIR_RE.finditer(mask_gradle_strings(clean))}
    return None if None in dirs else {d for d in dirs if d}


def parse_gradle_settings_includes(text: Any) -> list[str]:
    """Module directories of literal ``include(...)`` / Groovy ``include ...`` calls in ``settings.gradle(.kts)``
    (bounded lines; ``:a:b`` -> ``a/b``). Non-literal arguments are dropped; an unclosed ``include(`` and
    everything after it yields nothing. Modules under a literal ``projectDir`` remapping are dropped; any other
    ``projectDir`` use yields nothing."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    clean = strip_gradle_comments("\n".join(lines))
    remapped = gradle_remapped_dirs(clean)
    if remapped is None:
        return []
    paths: list[Optional[str]] = []
    pos = 0
    while (match := _GRADLE_INCLUDE_RE.search(clean, pos)) is not None:
        tokens, pos = _gradle_args(clean, match.end(), match.group(1) is not None)
        if pos == -1:
            break
        paths += [gradle_module_dir(token) for token in tokens]
    return [p for p in clean_patterns(paths, literal=True)
            if not any(p == r or p.startswith(r + "/") for r in remapped)]


_SAFE_SHELL_WORD = re.compile(r"[A-Za-z0-9_@%+=:,./-]+")


def posix_quote(word: str) -> str:
    """``word`` unchanged when it is a plain shell word, else single-quoted for any POSIX shell."""
    if _SAFE_SHELL_WORD.fullmatch(word):
        return word
    return "'" + word.replace("'", "'\"'\"'") + "'"


def safe_subdir(directory: Any) -> Optional[str]:
    """A canonical relative project directory, or None when it could escape, hide or inject (control
    characters, ``..``, absolute, backslash, glob characters, a hidden / ``-`` / test / vendored segment)."""
    clean = sanitize_pattern(directory, literal=True)
    if clean is None or clean != directory:
        return None
    parts = clean.split("/")
    if parts[0] in TEST_DIRS or any(p[0] in ".-" or p in VENDOR_DIRS for p in parts):
        return None
    return clean


MAX_SCRIPT_DEPTH = 10


_POSIX_SHELLS = frozenset({"bash", "sh"})


_GITLAB_RESERVED = frozenset({"stages", "variables", "default", "workflow", "include", "image", "services", "cache",
                              "before_script", "after_script", "types"})


# Allowlist of CI `run:` commands suitable for black-box Drive verification.
# A positive allowlist prevents provisioning, package-manager, privileged, and
# shell-boilerplate steps from leaking into generated verification plans.
# Each executable name must end at a blank or the end of the text (`(?![^ \t])`, never `\b`): `pytest=1`,
# `pytest-x` or `pytest:y` is a different word to the shell.
CI_VERIFY_RE = re.compile(
    r"\A(?:(?:[A-Z_][A-Z0-9_]*=\S+\s+)|(?:env(?:\s+-u\s+\S+)*\s+))*"
    r"(?:(?:pytest|"
    r"python3?(?:\s+-W\s+\S+)*\s+-m\s+(?:pytest|unittest|compileall|mypy|flake8|ruff|black|isort|pylint|doctest)|"
    r"uv\s+run|uvx|ruff|mypy|pyright|flake8|pylint|black|isort|"
    r"npm\s+(?:test|run)|npx|pnpm\s+(?:test|run|exec)|yarn\s+(?:test|run)|bun\s+(?:test|run|x)|"
    r"node\s+(?:--check|--test)|vitest|jest|playwright|eslint|tsc|prettier|"
    r"cargo\s+(?:test|check|clippy|fmt|build)|go\s+(?:test|vet|build)|"
    r"make(?:\s+(?:test|check|lint|verify|build))?|just|ctest|"
    r"mvn|\./mvnw|\./gradlew|gradle|ktlint|detekt|dotnet\s+(?:test|build|format|stryker)|"
    r"bundle\s+exec|rspec|rubocop|rake\s+(?:test|spec)|"
    r"composer\s+(?:test|validate|run-script|run)|vendor/bin/(?:phpunit|phpstan|psalm|infection|pest)|"
    r"phpunit|phpstan|psalm|mix\s+(?:test|format|credo|compile|dialyzer)|"
    r"cmake\s+--build|meson\s+(?:test|compile)|clang-tidy|run-clang-tidy|cppcheck|shellcheck)(?![^ \t])|"
    r"python3?(?:\s+-W\s+\S+)*\s+(?:tools|scripts|tests)/|\./(?:scripts|tools|bin)/)",
    re.IGNORECASE,
)


# Strict positive allowlist of the flat lines a multiline CI block may carry besides `CI_VERIFY_RE` commands and
# literal safe `cd <dir>`: harmless errexit / nounset / xtrace / pipefail `set`, `echo` (both skipped) and known
# package installs (kept). Any other line (`set -n`, `false`, `true`, `export`, an unknown command ...) ends the block.
_SAFE_SET_RE = re.compile(r"set(?:[ \t]+-(?:[eux]+|[eux]*o[ \t]+pipefail))+")


_ECHO_RE = re.compile(r"echo(?:[ \t].*)?")


_CI_INSTALL_RE = re.compile(
    r"(?:uv[ \t]+sync|(?:python3?[ \t]+-m[ \t]+)?pip3?[ \t]+install|npm[ \t]+(?:ci|install)"
    r"|(?:pnpm|yarn|bundle|composer|poetry)[ \t]+install|go[ \t]+mod[ \t]+download|cargo[ \t]+fetch"
    r"|dotnet[ \t]+restore|mix[ \t]+deps\.get|mvn[ \t]+dependency:resolve|gradle[ \t]+dependencies)(?:[ \t].*)?")


_CD_RE = re.compile(r"cd[ \t]+(\S+)")


_SCOPED_RE = re.compile(r"cd[ \t]+(\S+)[ \t]+&&[ \t]+(\S.*)", re.DOTALL)


# Multiline CI text is read only as flat one-command lines: any grouping / function / redirection / pipeline / list /
# expansion metacharacter, or a control / definition / exit first word, ends the block (fail closed, no shell parser).
_SHELL_METACHARS = frozenset("{}()<>;&|`$")


_UNLITERAL_HEAD_CHARS = frozenset("='\"\\")


_SHELL_STOP_WORDS = frozenset({
    "if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case", "esac", "select", "function",
    "trap", "eval", "exec", "alias", "source", ".", "exit", "return", "env"})


def safe_continuation(text: str) -> bool:
    """``text`` (a line minus its trailing ``\\``) ends in an unescaped blank outside any quote or comment, so POSIX
    ``sh`` removing the backslash-newline keeps the same word break as joining the lines."""
    if text[-1:] not in (" ", "\t") or text.rstrip().endswith("\\") or "#" in text:
        return False
    try:
        shlex.split(text)
    except ValueError:
        return False
    return True


def joined_lines(lines: Iterable[str]) -> list[str]:
    """The stripped lines with each `_safe_continuation` ``\\`` joined to the next line (whole-line comments never
    continue). Any other trailing ``\\`` (adjacent-token ``a\\``, escaped ``\\\\``, quoted, commented or dangling at
    the end) is never repaired into another command: the block ends there."""
    joined: list[str] = []
    pending = ""
    for raw in lines:
        text = pending + raw.lstrip(" \t")
        if text.startswith("#") or not text.endswith("\\"):
            joined.append(text.strip(" \t"))
            pending = ""
            continue
        pending = text[:-1]
        if not safe_continuation(pending):
            return joined
    return joined


def scoped_directory(cwd: str, target: str) -> Optional[str]:
    """The directory a literal ``cd <target>`` from ``cwd`` (``""``: the root) enters, or None unless it is a plain
    shell word naming a `_safe_subdir` (no ``..``, ``$VAR``, ``-``, ``~``, absolute, quoted or hidden path)."""
    target = target.rstrip("/")
    if not _SAFE_SHELL_WORD.fullmatch(target):
        return None
    return safe_subdir(f"{cwd}/{target}" if cwd else target)


def scoped_command_body(command: str) -> Optional[str]:
    """``command`` without a leading ``cd <safe dir> && `` scope (unchanged when it has none), or None when that
    scope is unsafe (`scoped_directory`)."""
    match = _SCOPED_RE.fullmatch(command)
    if match is None:
        return command
    return match.group(2) if scoped_directory("", match.group(1)) is not None else None


def _flat_command(command: str) -> bool:
    """``command`` is one flat simple command: closed quotes, no `_SHELL_METACHARS`, and a literal first word (no
    ``=`` assignment prefix, quote or ``\\`` escape, so the regex sees the word the shell runs) outside
    `_SHELL_STOP_WORDS`."""
    if _SHELL_METACHARS.intersection(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    head = command.split()[0]
    return not _UNLITERAL_HEAD_CHARS.intersection(head) and words[0] not in _SHELL_STOP_WORDS


def shell_commands(lines: Iterable[str], cwd: str = "") -> list[str]:
    """Flat install / `CI_VERIFY_RE` shell lines (``\\`` continuations joined), each run from ``cwd``
    (``cd <dir> && <cmd>``); blanks, comments and `_SAFE_SET_RE` / ``echo`` lines are skipped and a literal safe
    ``cd <dir>`` line moves ``cwd``. The first other line ends the block (later lines are never relocated or run):
    one that is not a `_flat_command` (unsafe / dynamic ``cd``, ``pushd``, control flow, function, group, subshell,
    redirection, heredoc, pipeline, ``&&`` / ``;`` list, ``$`` / ``${{ }}`` expansion, unclosed quote, ``exit`` ...)
    or any flat command outside the allowlist (``set -n``, ``false``, ``true``, ``export``, unknown commands ...)."""
    out: list[str] = []
    for command in joined_lines(lines):
        if not command or command.startswith("#"):
            continue
        cd = _CD_RE.fullmatch(command)
        if cd is not None:
            moved = scoped_directory(cwd, cd.group(1))
            if moved is None:
                break
            cwd = moved
            continue
        if not _flat_command(command):
            break
        if _SAFE_SET_RE.fullmatch(command) or _ECHO_RE.fullmatch(command):
            continue
        if not (_CI_INSTALL_RE.fullmatch(command) or CI_VERIFY_RE.match(command)):
            break
        out.append(f"cd {posix_quote(cwd)} && {command}" if cwd else command)
    return out


def extend_unique(out: list[str], items: Iterable[str]) -> None:
    out.extend(item for item in dict.fromkeys(items) if item not in out)


# Characters POSIX ``sh`` never reads as a line break, but ``str.splitlines()`` / Unicode ``strip()`` would: escaped
# CR, other C0 controls, DEL, NEL and the Unicode line / paragraph separators.
_NON_POSIX_LINE_CHARS = frozenset(chr(c) for c in range(32) if chr(c) not in "\n\t") | frozenset("\x7f\x85\u2028\u2029")


def script_lines(script: str) -> list[str]:
    """``script``'s lines split strictly at POSIX ``\\n`` line breaks (one final ``\\n`` ends the last line), or
    ``[]`` (fail closed) when it holds any `_NON_POSIX_LINE_CHARS` (YAML already normalised real CRLF line ends)."""
    return [] if _NON_POSIX_LINE_CHARS.intersection(script) else script.removesuffix("\n").split("\n")


def ci_commands(scripts: Iterable[tuple[Optional[str], Any]]) -> list[str]:
    """Unique `_shell_commands` of each ``(cwd, script)`` string; a None ``cwd`` (unsafe scope) skips its script."""
    out: list[str] = []
    for cwd, script in scripts:
        if cwd is not None and isinstance(script, str):
            extend_unique(out, shell_commands(script_lines(script), cwd))
    return out


def gha_scope(settings: Any, cwd: Optional[str]) -> Optional[str]:
    """The directory a GitHub Actions ``defaults.run`` / step mapping ``settings`` runs in on top of ``cwd``, or None
    when ``cwd`` is, ``settings`` is not a mapping, its ``shell`` is not POSIX ``bash`` / ``sh`` or its
    ``working-directory`` is not a literal `scoped_directory` (a non-string ``shell`` / ``working-directory`` too)."""
    if cwd is None or not isinstance(settings, dict):
        return None
    shell = settings.get("shell", "sh")
    if not isinstance(shell, str) or shell not in _POSIX_SHELLS:
        return None
    if "working-directory" not in settings:
        return cwd
    target = settings["working-directory"]
    return scoped_directory("", target) if isinstance(target, str) else None


def defaults_run(node: Mapping[Any, Any]) -> Any:
    defaults = node.get("defaults", {})
    return defaults.get("run", {}) if isinstance(defaults, dict) else None


def gha_steps(doc: Mapping[Any, Any]) -> Iterable[tuple[Optional[str], Any]]:
    jobs = doc.get("jobs")
    root = gha_scope(defaults_run(doc), "")
    for job in jobs.values() if isinstance(jobs, dict) else ():
        steps = job.get("steps") if isinstance(job, dict) else None
        if isinstance(steps, list):
            cwd = gha_scope(defaults_run(job), root)
            yield from ((gha_scope(step, cwd), step.get("run")) for step in steps if isinstance(step, dict))


def script_text(value: Any, depth: int = 0) -> Optional[str]:
    """A GitLab script value (a string, or a list nesting strings up to `_MAX_SCRIPT_DEPTH` deep) as newline-joined
    text, or None when anything else is in it."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or depth >= MAX_SCRIPT_DEPTH:
        return None
    parts = [script_text(item, depth + 1) for item in value]
    return None if None in parts else "\n".join(p for p in parts if p is not None)


_SAFE_PREREQUISITE_RES = (_SAFE_SET_RE, _ECHO_RE, _CI_INSTALL_RE)


def _safe_prerequisite(line: str) -> bool:
    """``line`` is blank, a comment, or a `_flat_command` fully matching `_SAFE_PREREQUISITE_RES` (a literal command
    name, so never ``cd``, ``source`` / ``.``, ``c""d`` or any unknown command)."""
    if not line or line.startswith("#"):
        return True
    return _flat_command(line) and any(regex.fullmatch(line) for regex in _SAFE_PREREQUISITE_RES)


def gitlab_before_script_safe(value: Any) -> bool:
    """A GitLab ``before_script`` value is absent (None) or a `_script_text` of only `_safe_prerequisite` POSIX lines
    (no `_NON_POSIX_LINE_CHARS`, no ``\\`` at all): a strict positive allowlist that cannot change shell context."""
    if value is None:
        return True
    text = script_text(value)
    if text is None or "\\" in text:
        return False
    lines = script_lines(text)
    return bool(lines) and all(_safe_prerequisite(line) for line in joined_lines(lines))


def gitlab_context_safe(doc: Mapping[Any, Any]) -> bool:
    """No ``include:`` (an included file can add ``default: before_script:``) and every ``before_script`` (top level,
    ``default:``, any job or hidden template) is `_gitlab_before_script_safe`."""
    nodes = (doc, *(v for v in doc.values() if isinstance(v, dict)))
    return "include" not in doc and all(gitlab_before_script_safe(node.get("before_script")) for node in nodes)


def gitlab_scripts(doc: Mapping[Any, Any]) -> Iterable[tuple[Optional[str], Any]]:
    """Each non-hidden job's ``("", script)``; a job with ``extends:`` (it can inherit any ``before_script``) gets a
    None scope and is skipped."""
    for name, job in doc.items():
        if isinstance(name, str) and not name.startswith(".") and name not in _GITLAB_RESERVED and isinstance(job, dict):
            yield (None if "extends" in job else ""), script_text(job.get("script"))
