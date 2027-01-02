"""Current scenario inventory for local reads. No run directory is created by a read."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

from ..config.config import contract_version_path
from ..foundation.private_text import for_reader


def scenario_names(workstream: str, *, receipt: bool = False) -> list[str] | None:
    try:
        directory = contract_version_path(workstream, "").parent.parent / "holdout"
    except ImportError:  # without Hermes there is no home to read them from
        return None
    return directory_names(directory, receipt=receipt)


def directory_names(directory: Path, *, receipt: bool = False) -> list[str] | None:
    try:
        return checked_names(directory, receipt=receipt)
    except OSError:
        return None


def checked_names(directory: Path, *, receipt: bool = False) -> list[str]:
    """Only a missing directory at first lookup is an empty list; propagate interrupted reads."""
    from ..foundation.run_files import ScenariosUnusable, private_names

    try:
        before = directory.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(before.st_mode):
        raise ScenariosUnusable("Not a scenario directory")
    entries = private_names(directory, include_special=True) if receipt else private_names(directory)
    after = directory.lstat()
    if (before.st_dev, before.st_ino, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_mtime_ns):
        raise OSError("Scenario inventory changed during the read")
    return sorted({rel.rsplit("/", 1)[-1] for rel, kind in entries if kind != "dir"})


class UnavailableAction(ValueError):
    """The reply cannot carry the original action operands."""


def _check_operands(original: Any, shown: Any) -> None:
    if isinstance(original, list) and isinstance(shown, list):
        for before, after in zip(original, shown, strict=True):
            _check_operands(before, after)
    if isinstance(original, dict) and isinstance(shown, dict):
        for key, value in original.items():
            if isinstance(key, str) and (key in {"id", "request_key", "workstream", "argv"} or key.endswith(("_id", "_ids"))):
                if key not in shown or value != shown[key]:
                    raise UnavailableAction("This reply cannot safely identify the action. Check the scenario directory.")
            if key in shown:
                _check_operands(value, shown[key])


def local_reply(value: Any, workstream: str | None, *, check_actions: bool = False, page: bool = False) -> Any:
    """Project a JSON reply as a whole; a nested value cannot escape its parent key or scope."""
    def streams(node: Any) -> set[str]:
        if isinstance(node, dict):
            stream = node.get("workstream")
            if isinstance(stream, str) and stream:
                return {stream}
            node = list(node.values())
        if isinstance(node, list):
            return {s for child in node for s in streams(child)}
        return set()

    names: set[str] = set()
    # On the owner's page the names of all entries are enough: a link in one folder must not take every page away. An agent
    # gets a reply only from a complete folder, except about a Card that is already there.
    receipt = page or check_actions and isinstance(value, dict) and value.get("replayed") is True and bool(value.get("task_id"))
    for stream in {workstream} if workstream else streams(value):
        current = scenario_names(stream, receipt=receipt)
        if current is None:
            shown = for_reader(value, names=None)
            break
        names.update(current)
    else:
        shown = for_reader(value, names=names or ())
    if check_actions:
        _check_operands(value, shown)
    return shown
