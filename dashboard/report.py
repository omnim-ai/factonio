"""Read-only investigation report viewer (`GET /workstreams/{workstream}/report`): confined, bounded, redacted."""

from __future__ import annotations

import codecs
import importlib
import os
import stat
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import HTTPException

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")


_REPORT_NAME = "investigation.md"


_REPORT_MAX_BYTES = 256 * 1024


# Fail-closed line policy (decision d_fc009afdf6ad): prose is never parsed for paths. A line is
# withheld whole when it names holdout, carries a raw terminal control character (which could
# disguise anything), or echoes this Hermes home / the Factonio runs root.
_RUNS_MARKER = "plugin-data/factonio/runs"


def _has_terminal_ctrl(line: str) -> bool:
    return any((ord(c) < 0x20 and c not in ("\t", "\r")) or 0x7F <= ord(c) <= 0x9F for c in line)


def _hermes_path_markers() -> tuple[str, ...]:
    home = _config.get_root_hermes_home_path()
    markers = {str(home), str(home.resolve()), _RUNS_MARKER}
    return tuple(m.replace("\\", "/").casefold() for m in markers if m.strip(" /\\."))


def _contains_hermes_path(line: str, markers: tuple[str, ...]) -> bool:
    folded = line.replace("\\", "/").casefold()
    return any(marker in folded for marker in markers)


_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _trim_utf8_bytes(value: str | bytes, max_bytes: int = _REPORT_MAX_BYTES) -> tuple[str, bool]:
    """Cut to at most ``max_bytes`` of UTF-8 on a character boundary; returns ``(text, trimmed)``.

    A multi-byte sequence split by the cut is dropped, never turned into U+FFFD.
    """
    raw = value.encode("utf-8") if isinstance(value, str) else value
    trimmed = len(raw) > max_bytes
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw[:max_bytes], final=not trimmed)
    return text, trimmed


def _redact_report(text: str) -> tuple[str, bool]:
    """Withhold every line naming holdout, a terminal control char, or the Hermes home / runs root.

    The whole report is withheld if a holdout reference survives across line joins.
    """
    markers = _hermes_path_markers()
    lines = text.split("\n")
    kept = [
        "[redacted]"
        if _trail.contains_holdout_reference(line) or _has_terminal_ctrl(line) or _contains_hermes_path(line, markers)
        else line
        for line in lines
    ]
    out = "\n".join(kept)
    if _trail.contains_holdout_reference(out):
        return "[redacted]", True
    return out, kept != lines


def _read_confined_report(workstream_dir: str) -> Optional[tuple[bytes, os.stat_result]]:
    """Read ``<hermes_home>/plugin-data/factonio/runs/<workstream>/investigation.md`` through pinned dir fds.

    No component below the Hermes home may be a symlink or change identity mid-walk (``403``); a
    missing component returns ``None``. Every descriptor is closed before returning.
    """
    forbidden = HTTPException(status_code=403, detail="The investigation report is not a regular file.")
    parts = ("plugin-data", _config.PLUGIN_ID, "runs", workstream_dir)
    fds: list[int] = []
    try:
        try:
            fds.append(os.open(_config.get_root_hermes_home_path(), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)))
            for name in parts:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            fds.append(os.open(_REPORT_NAME, _FILE_FLAGS, dir_fd=fds[-1]))
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise forbidden from exc
        st = os.fstat(fds[-1])
        if not stat.S_ISREG(st.st_mode):
            raise forbidden
        # Re-check every pinned component still names the opened inode (no swap during the walk).
        for parent, name, fd in zip(fds, (*parts, _REPORT_NAME), fds[1:], strict=False):
            try:
                now = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except OSError as exc:
                raise forbidden from exc
            pinned = os.fstat(fd)
            if (now.st_dev, now.st_ino) != (pinned.st_dev, pinned.st_ino):
                raise forbidden
        with os.fdopen(fds.pop(), "rb") as fh:
            return fh.read(_REPORT_MAX_BYTES + 1), st
    finally:
        for fd in fds:
            os.close(fd)


def workstream_report(workstream: str) -> Any:
    safe = _validators.safe_workstream_dirname(validation.validate_workstream_slug(workstream))
    result: dict[str, Any] = {
        "ok": True, "exists": False, "workstream": workstream, "filename": _REPORT_NAME, "content": None,
        "updated_at": None, "size_bytes": 0, "truncated": False, "redacted": False,
    }
    read = _read_confined_report(safe)
    if read is None:
        return result
    data, st = read
    if b"\x00" in data:
        raise validation.unprocessable("The investigation report contains binary (NUL) data.")
    text, truncated = _trim_utf8_bytes(data)
    content, redacted = _redact_report(text)
    content, trimmed = _trim_utf8_bytes(content)
    if trimmed and _trail.contains_holdout_reference(content):
        content = "[redacted]"
    result.update(
        exists=True,
        content=content,
        updated_at=datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat().replace("+00:00", "Z"),
        size_bytes=int(st.st_size),
        truncated=truncated or trimmed,
        redacted=redacted,
    )
    return result
