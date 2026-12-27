"""`host_probe` for the ``writes`` suite: its steps are calls that could change a board, each between two looks at it.

Every look is made by a process of its own (``tests/host_rows.py``), so it shares no connection, cache or stand-in with the
call. The moves of the board's file are the fixture's, made while nothing has it open.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":  # beside the other files of the exported ``tests/``, which is no package there
    import host_probe
else:
    from tests import host_probe

NOTES = "trial-notes.jsonl"
ROWS = Path(__file__).with_name("host_rows.py")


class Board(host_probe.Calls):
    def __init__(self, home: Path, host: Any) -> None:
        super().__init__(home, host)
        self.board, self.trail = home / "kanban.db", home / "plugin-data" / "factonio" / "trail.db"

    def look(self) -> Any:
        run = subprocess.run([sys.executable, "-B", str(ROWS), str(self.board), str(self.trail)], capture_output=True, text=True, timeout=60)
        return json.loads(run.stdout) if run.returncode == 0 else None

    def watched(self, call: Any) -> dict[str, Any]:
        before = self.look()
        started = self.witness("start")
        reply = json.loads(call())
        stopped = self.witness("stop")
        return {"reply": reply, "watched": "pid" in started and "pid" in stopped, "pid": stopped.get("pid"), "seen": stopped.get("seen"),
                "before": before, "after": self.look()}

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

    def facts(self, tool: str, args: dict[str, Any]) -> Any:
        return json.loads(self.registry.dispatch(tool, args, session_id="sess-synthetic"))

    def contract(self) -> dict[str, list[str]]:
        """Every board tool that Hermes brings, and all the arguments it declares."""
        names = [name for name in self.registry.get_all_tool_names() if self.registry.get_entry(name).toolset == "kanban"]
        return {name: sorted(self.registry.get_schema(name)["parameters"]["properties"]) for name in sorted(names)}

    def announced(self) -> list[dict[str, Any]]:
        """The Kanban events that reached the SDK plugin so far."""
        path = Path(os.environ["HERMES_HOME"]) / NOTES
        notes = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [{key: note[key] for key in ("hook", "card", "run", "fields")} for note in notes if note["event"] == "kanban"]

    def reassign(self, card: str) -> bool:
        """Hermes's own public operation, in Hermes's own process."""
        from hermes_cli.kanban_db import assign_task
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=self.board) as conn:
            return bool(assign_task(conn, card, "default"))

    def copy(self) -> None:
        """An equal board in another file."""
        with contextlib.closing(sqlite3.connect(self.board)) as source, contextlib.closing(sqlite3.connect(self.board.with_suffix(".copy"))) as made:
            source.backup(made)

    def discard(self) -> None:
        self.board.with_suffix(".copy").unlink()

    def remove(self) -> None:
        self.board.rename(self.board.with_suffix(".kept"))

    def restore(self) -> None:
        """The first file again, without what was in its place."""
        for path in (self.board, *(self.board.with_name(self.board.name + end) for end in ("-wal", "-shm")), self.board.with_suffix(".copy")):
            path.unlink(missing_ok=True)
        self.board.with_suffix(".kept").rename(self.board)

    def swap(self) -> None:
        """An equal board at the same path."""
        self.copy()
        self.remove()
        self.board.with_suffix(".copy").rename(self.board)


if __name__ == "__main__":
    host_probe.main(*map(Path, sys.argv[1:]), kind=Board)
