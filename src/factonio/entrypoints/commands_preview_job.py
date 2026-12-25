"""The process of one publish preview run (#473), started only by `repos.preview_host`; not a CLI command. It joins the run
(`repos.preview_run`) with the served redaction (`projections`), which the run's own layer cannot import.
"""

from __future__ import annotations

import json
import os
from typing import Sequence

from ..orchestrator.preview_target import target_refusal
from ..projections.preview_served import serve_diagnostic
from ..repos.preview_run import PreviewRun, discard_attempt
from ..verification.preview import UnitRef


def diagnose(output: str, *, roots: Sequence[str], limit: int, clipped: bool) -> str:
    return serve_diagnostic(output, roots=roots, limit=limit, clipped=clipped).text


def main(argument: str) -> None:
    request = json.loads(argument)
    if "discard" in request:
        discard_attempt(request["discard"])
        return
    lock_fd = request["lock_fd"]
    os.set_inheritable(lock_fd, False)  # no command may keep this run looking alive
    PreviewRun(UnitRef(*request["ref"]), request["preview_id"], request["job"], lock_fd, hint=request["hint"],
               diagnose=diagnose, recheck=target_refusal).run()
