"""`host_probe` for the ``writes`` suite: its steps are calls that could change a board, each between two looks at it.

Every look is made by a process of its own (``tests/host_rows.py``), so it shares no connection, cache or stand-in with the
call. The moves of the board's file are the fixture's, made while nothing has it open, and each is between two looks as well.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from functools import partial, wraps
from pathlib import Path
from typing import Any

if __name__ == "__main__":  # beside the other files of the exported ``tests/``, which is no package there
    import host_probe
else:
    from tests import host_probe

NOTES = "trial-notes.jsonl"
ROWS = Path(__file__).with_name("host_rows.py")


def told(fact: Callable[..., Any]) -> Callable[..., Any]:
    """A step that finds something out. One that fails is missing evidence, and the later steps still follow."""
    @wraps(fact)
    def asked(*args: Any) -> Any:
        with contextlib.suppress(Exception):
            return fact(*args)
        return None

    return asked


def looked(move: Callable[..., None]) -> Callable[..., dict[str, Any]]:
    """A step of the fixture's own. One that fails leaves the stores as they show."""
    return wraps(move)(lambda self, *args: {"before": self.look(), "after": (told(move)(self, *args), self.look())[1]})


class Board(host_probe.Calls):
    def __init__(self, home: Path, host: Any) -> None:
        super().__init__(home, host)
        self.board, self.trail = home / "kanban.db", home / "plugin-data" / "factonio" / "trail.db"

    @told
    def look(self) -> Any:
        """The stores now, or ``None`` where they could not be read."""
        run = subprocess.run([sys.executable, "-B", str(ROWS), str(self.board), str(self.trail)], capture_output=True, text=True, timeout=60)
        return json.loads(run.stdout) if run.returncode == 0 else None

    def watched(self, call: Callable[[], str]) -> dict[str, Any]:
        """The call between two looks and between the witness's start and stop. Each of the five is made whatever became of the
        others, and one that failed is ``None``."""
        before = self.look()
        started, reply, stopped = (told(step)() for step in (partial(self.witness, "start_writes"), lambda: json.loads(call()), partial(self.witness, "stop_writes")))
        pids = [found.get("pid") if isinstance(found, dict) else None for found in (started, stopped)]
        return {"reply": reply, "pid": pids[1], "watched": type(pids[1]) is int and pids[0] == pids[1], "before": before, "after": self.look(),
                **{name: (stopped or {}).get(name) for name in ("seen", "journal")}}

    def attempt(self, wait: dict[str, Any], during: str) -> dict[str, Any]:
        """One native attempt in the process that runs the plugins."""
        return self.watched(lambda: self.registry.dispatch("guard", {
            "do": "attempt", "wait": wait, "during": during, "rows": str(ROWS), "trail": str(self.trail)}))

    def release(self, wait: dict[str, Any]) -> dict[str, Any]:
        """Hermes's own release of the same Card there, without the guard."""
        return self.watched(lambda: self.registry.dispatch("guard", {"do": "release", "wait": wait}))

    def ask(self, tool: str, args: dict[str, Any], *granted: str) -> dict[str, Any]:
        """A model's call of an SDK tool, in a session that has these other tools too."""
        return self.watched(lambda: self.model_call(tool, args, session_id="sess-synthetic", enabled_tools=[tool, *granted]))

    @told
    def facts(self, tool: str, args: dict[str, Any]) -> Any:
        return json.loads(self.registry.dispatch(tool, args, session_id="sess-synthetic"))

    @told
    def contract(self) -> dict[str, list[str]]:
        """Every board tool that Hermes brings, and all the arguments it declares."""
        names = [name for name in self.registry.get_all_tool_names() if self.registry.get_entry(name).toolset == "kanban"]
        return {name: sorted(self.registry.get_schema(name)["parameters"]["properties"]) for name in sorted(names)}

    @told
    def announced(self) -> list[dict[str, Any]]:
        """The Kanban events that reached the SDK plugin so far."""
        path = Path(os.environ["HERMES_HOME"]) / NOTES
        notes = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [{key: note[key] for key in ("hook", "card", "run", "fields")} for note in notes if note["event"] == "kanban"]

    @looked
    def reassign(self, card: str) -> None:
        """Hermes's own public operation, in Hermes's own process."""
        from hermes_cli.kanban_db import assign_task
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=self.board) as conn:
            assign_task(conn, card, "default")

    @looked
    def copy(self) -> None:
        """An equal board in another file."""
        self._copy()

    def _copy(self) -> None:
        with contextlib.closing(sqlite3.connect(self.board)) as source, contextlib.closing(sqlite3.connect(self.board.with_suffix(".copy"))) as made:
            source.backup(made)

    @looked
    def discard(self) -> None:
        self.board.with_suffix(".copy").unlink()

    @looked
    def remove(self) -> None:
        self._set_aside()

    def _set_aside(self) -> None:
        self.board.rename(self.board.with_suffix(".kept"))

    @looked
    def restore(self) -> None:
        """The first file again, without what was in its place. An attempt that ended before the move has left it there."""
        self.board.with_suffix(".copy").unlink(missing_ok=True)
        if (kept := self.board.with_suffix(".kept")).exists():
            for end in ("", "-wal", "-shm"):
                self.board.with_name(self.board.name + end).unlink(missing_ok=True)
            kept.rename(self.board)

    @looked
    def swap(self) -> None:
        """An equal board at the same path."""
        self._copy()
        self._set_aside()
        self.board.with_suffix(".copy").rename(self.board)


if __name__ == "__main__":
    host_probe.main(*map(Path, sys.argv[1:]), kind=Board)
