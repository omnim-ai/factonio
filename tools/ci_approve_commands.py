#!/usr/bin/env python3
"""Approve this checkout's `.factonio/` commands inside a new, empty Hermes home. For CI, which has no owner to ask.

Usage: HERMES_HOME=<new directory> python3 tools/ci_approve_commands.py [CHECKOUT]

`hermes factonio harness approve` belongs to the owner's own terminal or Desktop. A CI job runs in a home that it made
itself and throws away, so an approval there allows nothing anywhere else. Any other home is refused: one outside the
temporary directory, or one that holds more than the plugin link and its `config.yaml`.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

NEW = {"config.yaml", "plugins"}


def refusal(home: str | None, root: Path) -> str | None:
    """Why nothing may be approved in ``home``; ``root``: where Factonio would keep the approval."""
    if not home:
        return "HERMES_HOME is not set."
    path, temp = Path(home).resolve(), Path(tempfile.gettempdir()).resolve()
    if temp not in path.parents or root.resolve() != path:
        return "HERMES_HOME is not a home of its own in the temporary directory."
    if not path.is_dir() or {p.name for p in path.iterdir()} - NEW:
        return "HERMES_HOME is not new: it holds more than the plugin link and config.yaml."
    return None


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from factonio.config.config import get_root_hermes_home_path
    from factonio.orchestrator.command_owner import approve_harness
    from factonio.verification.decision_host import Caller
    from hermes_filter import bind_filter

    bind_filter()
    if why := refusal(os.environ.get("HERMES_HOME"), get_root_hermes_home_path()):
        print(json.dumps({"ok": False, "error": f"{why} Only the owner approves commands there."}))
        return 1
    done = approve_harness(argv[0] if argv else ".", caller=Caller(surface="cli", worker=False, automation=(), interactive=True))
    print(json.dumps(done, indent=2))
    return 0 if done["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
