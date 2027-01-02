"""Installation facts at handover. Exports and chat can mix Workstreams, including retired ones."""

from __future__ import annotations

import stat
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from ..config import config
from ..foundation.private_text import for_outside, for_reader
from ..foundation.run_files import private_names


def current_names() -> set[str] | None:
    for _ in range(5):  # another Workstream can start, or write a scenario, while this is read
        if (names := _names_now()) is not None:
            return names
    return None


def _names_now() -> set[str] | None:
    try:
        runs = config.get_root_hermes_home_path() / "plugin-data" / config.PLUGIN_ID / "runs"
        try:
            before = runs.lstat()
        except FileNotFoundError:
            return set()
        if not stat.S_ISDIR(before.st_mode):
            return None
        result: set[str] = set()
        for stream in runs.iterdir():
            mode = stream.lstat().st_mode
            if not stat.S_ISDIR(mode):
                continue  # no Workstream: Factonio never follows a link there
            # The name of a link counts, and nothing opens it. One bad folder must not withhold the text of all the others.
            for path, kind in private_names(stream / "holdout", include_special=True):
                if kind != "dir":
                    result.add(Path(path).name)
        after = runs.lstat()
        if (before.st_ino, before.st_mtime_ns) != (after.st_ino, after.st_mtime_ns):
            return None
        return result
    except Exception:
        return None


def installation_roots() -> set[str] | None:
    try:
        import os

        root = config.get_root_hermes_home_path()
        settings = config.read_plugin_settings_strict()
        if settings is None or not isinstance(settings.get("repos", {}), dict):
            return None
        override = os.environ.get("HERMES_KANBAN_WORKSPACES_ROOT", "").strip()
        paths = [Path.home(), root, config.get_hermes_home_path(), root / "kanban" / "workspaces"]
        if override:
            paths.append(Path(override).expanduser())
        for entry in config.list_repos().values():
            if entry.get("path"):
                paths.append(Path(entry["path"]).expanduser())
        if not all(p.is_absolute() and p.parent != p for p in paths):
            return None
        return {str(alias) for p in paths for alias in (p, p.resolve())}
    except Exception:
        return None


def record_input(prepared: dict[str, Any], original: list[Any]) -> tuple[dict[str, Any], str]:
    from ..config.config.settings import private_digest
    from ..foundation.private_text import for_record
    return for_record(prepared), private_digest(original)


def local_view(value: Any) -> Any:
    return for_reader(value, current_names())


def outgoing(value: Any) -> Any:
    return for_outside(value, current_names(), installation_roots())


# A publication needs a receipt for text changed by the adapter, including on resumed actions.
publication: ContextVar[Any] = ContextVar("publication", default=None)


def forge_text(value: Any) -> Any:
    report = publication.get()
    if report is None or not isinstance(value, list):
        return outgoing(value)
    marker, changed = report
    title, body = value
    suffix = "\n\n" + marker
    if not body.endswith(suffix):
        raise ValueError("Missing publication reference.")
    fields = [title, body.removesuffix(suffix)]
    shown = outgoing(fields)
    changed(fields, shown)
    return [shown[0], shown[1] + suffix]


def require_public(**operands: Any) -> None:
    """Never turn an unsafe destination into a different one. Field names here are constants."""
    original = list(operands.values())
    for key, value, shown in zip(operands, original, outgoing(original), strict=True):
        if shown != value:
            raise ValueError(f"Cannot send the {key}. Check it for private text and make sure scenario names are readable.")


def forge_operands(args: list[str], host: str | None, repo: str | None = None) -> None:
    # Clone's last argument and --body-file name local files. Text options are projected by their authors.
    skip = {i + 1 for i, flag in enumerate(args) if flag in ("--body-file", "--title", "--subject", "--comment")}
    if args[:2] == ["repo", "clone"]:
        skip.add(len(args) - 1)
    values = [arg for i, arg in enumerate(args) if i not in skip and not (
        i and args[i - 1] == "-f" and arg.startswith(("body=", "squash_commit_message=", "merge_commit_message=")))]
    require_public(host=host, repository=repo, forge_arguments=values)
