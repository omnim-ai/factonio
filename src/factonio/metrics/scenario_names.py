"""The names of a Workstream's hidden scenario files, read-only: what no generated Card or served text may repeat."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path
from ..foundation.validators import safe_workstream_dirname
from ..harness import resolve_holdout_scope, walk_scenarios


def workstream_run_dir(workstream: str) -> Path:
    """The Workstream's run directory, never created (unlike `run_data_dir`)."""
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs" / safe_workstream_dirname(workstream)


def restricted_scenario_names(workstream: str) -> Optional[list[str]]:
    """Basenames of the Workstream's hidden scenario files, from a read-only listing (`walk_scenarios`; no scenario
    is read or executed): ``[]`` without the directory, ``None`` when it cannot be listed completely."""
    root = workstream_run_dir(workstream) / "holdout"
    try:
        os.lstat(root)
    except FileNotFoundError:
        return []
    except OSError:  # it cannot be inspected: unknown, never known to be absent
        return None
    try:
        top = resolve_holdout_scope(root)["scoped_dir"]
        files, errors = walk_scenarios(top) if top is not None else ([], ["unlisted"])
    except (OSError, ValueError):
        return None
    return None if errors else sorted({f.rsplit("/", 1)[-1] for f in files})
