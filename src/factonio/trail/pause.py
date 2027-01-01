"""Facts needed by the Workstream hold and archive gates."""

from __future__ import annotations

from .. import ledger
from ..ledger.plans import governing_plan


def put_away(workstream: str) -> bool:
    from ..ledger.closures import archived
    return archived(ledger.read(workstream))


def repo_slug(workstream: str) -> str:
    origin = governing_plan(ledger.read(workstream)).origin
    return origin.data["repo"] if origin else ""
