"""Stdlib-only hook command and metadata rules of the harness schema: command / argv validation, hook-list
parsing, report claims, mutation bounds, `covered_sha256` digests and setup / toolkit / gap-waiver limits.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from typing import Any, Callable, Iterable, Mapping, Optional


def validate_command(command: Any, label: str) -> Any:
    if isinstance(command, str):
        if not command.strip():
            raise ValueError(f"{label} must be non-empty")
        return command.strip()
    if isinstance(command, list) and command and all(isinstance(c, str) and c for c in command):
        return list(command)
    raise ValueError(f"{label} must be a non-empty string or argv list")


def validate_hook_command(command: Any, idx: int) -> Any:
    return validate_command(command, f"hooks[{idx}].command")


def parse_hooks_input(hooks: Any, object_pairs_hook: Optional[Callable[[list[tuple[str, Any]]], Any]] = None
                      ) -> list[Any]:
    """``hooks`` as a list: ``None`` is empty and a string is parsed as a JSON list (each object through
    ``object_pairs_hook`` when given)."""
    if hooks is None:
        return []
    if isinstance(hooks, str):
        try:
            hooks = json.loads(hooks, object_pairs_hook=object_pairs_hook)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"hooks must be a JSON list of objects: {exc}") from exc
    if not isinstance(hooks, list):
        raise ValueError("hooks must be a list of {name, kind, command, optional} objects")
    return hooks


def parse_hooks_list(hooks: Any) -> list[Any]:
    """`_parse_hooks_input` for readers that must see the hooks `validate_hooks` accepts (a JSON-string list
    included): ``[]`` when unparseable or not a list (`validate_hooks` reports that error itself)."""
    try:
        return parse_hooks_input(hooks)
    except ValueError:
        return []


def hook_flag(raw: Mapping[Any, Any], idx: int, key: str) -> bool:
    """``raw[key]`` (default ``False``); ``ValueError`` naming ``hooks[<idx>].<key>`` unless it is a boolean."""
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"hooks[{idx}].{key} must be a boolean")
    return value


def claim_report_path(hook: dict[str, Any], owners: dict[str, str]) -> None:
    """Record ``hook``'s report path in ``owners`` (casefolded: one file on a case-insensitive filesystem), raising
    ``ValueError`` when another hook already declared it."""
    report = hook.get("report")
    if report is None:
        return
    key = report["path"].casefold()
    if key in owners:
        raise ValueError(f"hooks {owners[key]!r} and {hook['name']!r} share report.path {report['path']!r}")
    owners[key] = hook["name"]


JOURNEY_PARSER = "journey_perf"


def raw_report_parser(hook: Any) -> Any:
    """The raw ``report.parser`` a hook declares (``None`` when it declares no report object)."""
    report = hook.get("report") if isinstance(hook, Mapping) else None
    return report.get("parser") if isinstance(report, Mapping) else None


def claim_journeys(hook: dict[str, Any], idx: int, owners: dict[str, str]) -> None:
    """Record the journey ids of ``hook``'s normalized ``journey_perf`` report in ``owners``, raising ``ValueError``
    when the hook is optional (a contract always gates) or an earlier hook already declared one of its ids: a journey
    id names one contract manifest-wide."""
    journeys = (hook.get("report") or {}).get("journeys", [])
    if journeys and hook["optional"]:
        raise ValueError(f"hooks[{idx}] ({hook['name']}) declares journey contracts, so it must be required "
                         "(optional: false)")
    for journey in journeys:
        if journey["id"] in owners:
            raise ValueError(f"hooks {owners[journey['id']]!r} and {hook['name']!r} both declare journey "
                             f"{journey['id']!r}")
        owners[journey["id"]] = hook["name"]


def journey_hook_errors(hooks: Iterable[Any], v4: bool, label: str = "hooks") -> list[str]:
    """One error per hook declaring a ``journey_perf`` report unless the Harness is a schema-v4 harness.json (a
    v3, verify.md-only or older Factonio can never evaluate one)."""
    return [] if v4 else [f"{label}[{idx}].report parser {JOURNEY_PARSER!r} requires a schema_version 4 harness.json"
                          for idx, hook in enumerate(hooks) if raw_report_parser(hook) == JOURNEY_PARSER]


MUTATION_PROOF_KEYS: tuple[str, ...] = ("command", "verified_commit", "verified_at", "exit_code")


def validate_bounds(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch in value for ch in "\n\r\x00`"):
        raise ValueError(
            f"{label} must be a non-empty single-line string without newlines, NUL or backticks; got {value!r}"
        )
    return value.strip()


def md_json_argv(text: str) -> Optional[list[Any]]:
    """The JSON array a `verify.md` ``mutation_proof`` code span spells, else None (a shell string)."""
    if not text.strip().startswith("["):
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def validate_mutation_command(command: Any, label: str) -> Any:
    """A `mutation_proof.command` must round-trip losslessly through `verify.md`: argv lists render as a JSON
    array, strings verbatim, so neither may hold a newline, NUL or backtick, and a string may not be a JSON array."""
    cmd = validate_command(command, label)
    words = cmd if isinstance(cmd, list) else [cmd]
    if any(ch in w for w in words for ch in "\n\r\x00`"):
        raise ValueError(f"{label} must not contain newlines, NUL or backticks (verify.md code span); got {cmd!r}")
    if isinstance(cmd, str) and md_json_argv(cmd) is not None:
        raise ValueError(f"{label} string is a JSON array, which verify.md reads as an argv list; got {cmd!r}")
    return cmd


COVERED_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)


COVERED_FILE_MODES = frozenset({"100644", "100755", "120000"})


def covered_file_mode(st_mode: int) -> Optional[str]:
    """The git file mode of a covered path's `lstat` mode: `120000` symlink, `100755` when the owner exec bit is
    set, else `100644`; None for anything else (directory, FIFO, device, socket)."""
    if stat.S_ISLNK(st_mode):
        return "120000"
    if stat.S_ISREG(st_mode):
        return "100755" if st_mode & stat.S_IXUSR else "100644"
    return None


def covered_content_digest(entries: Iterable[tuple[str, str, str]]) -> Optional[str]:
    """The canonical `covered_sha256` of ``(path, mode, sha256hex(content))`` entries (a symlink's content is its
    target bytes): sha256 over ``path NUL mode NUL content-sha256 LF`` per entry, sorted by the path's UTF-8
    bytes. None (fail closed) when any mode is not 100644/100755/120000 or a content hash is malformed."""
    lines: list[tuple[bytes, bytes]] = []
    for path, mode, content_sha in entries:
        if mode not in COVERED_FILE_MODES or not COVERED_SHA256_RE.fullmatch(content_sha):
            return None
        raw = path.encode("utf-8", "surrogateescape")
        lines.append((raw, raw + b"\0" + mode.encode() + b"\0" + content_sha.encode() + b"\n"))
    return hashlib.sha256(b"".join(line for _, line in sorted(lines))).hexdigest()


def covered_digest_fresh(declared: Any, live: Optional[str]) -> bool:
    """A `covered_sha256` spec is fresh iff the live digest was computed and equals the declared one."""
    return live is not None and live == declared


def fmt_cmd(command: Any) -> str:
    return " ".join(command) if isinstance(command, list) else str(command)


def str_feature_map(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    fmap = (manifest or {}).get("feature_map")
    return [f for f in fmap if isinstance(f, dict)] if isinstance(fmap, list) else []


DEFAULT_SETUP_TIMEOUT = 300


SETUP_STATUSES: tuple[str, ...] = ("skipped", "pass", "fail")


MAX_SETUP_STEPS = 32


SETUP_STEP_KEYS = frozenset({"cwd", "argv"})


TOOLKIT_LIST_KEYS: tuple[str, ...] = ("adopted", "recommended")


MAX_GAP_WAIVERS = 64


MAX_GAP_WAIVER_REASON_CHARS = 500


GAP_WAIVER_KEYS: tuple[str, ...] = ("gap", "reason", "stack", "paths")


def gap_waiver_label(waiver: Mapping[str, Any]) -> str:
    """``<gap>`` for an all-stacks waiver, ``<gap>@<stack>`` for a stack-scoped one."""
    return f"{waiver['gap']}@{waiver['stack']}" if waiver.get("stack") is not None else str(waiver["gap"])
