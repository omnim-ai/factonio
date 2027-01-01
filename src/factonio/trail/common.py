"""Shared helpers for the Decision Trail views and pause checks."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import contextmanager
from types import ModuleType
from typing import Iterator

from ..foundation.store_kanban import CardStateUnknown, StoreProblem, sqlite_problem
from ..foundation.vocabulary import StateUnknown

# Keep the package that owns this load, even during a same-home plugin reload.
_PACKAGE = sys.modules[__package__]


def facade() -> ModuleType:
    """Resolve the shared history readers on the package at call time."""
    return _PACKAGE


class TrailUnavailable(StateUnknown, sqlite3.OperationalError):
    """A history read failed outside the ledger's own error boundary."""


class WorkstreamUnrecorded(CardStateUnknown):
    """The Workstream has Cards but neither an open pause hold nor a recorded start."""


@contextmanager
def store_errors(workstream: str) -> Iterator[None]:
    """Keep request errors distinct from I/O failures. Preserve the ledger's own refusals."""
    try:
        yield
    except StateUnknown:
        raise
    except (OSError, sqlite3.DatabaseError) as exc:
        if not isinstance(exc, (OSError, sqlite3.OperationalError)) and type(exc) is not sqlite3.DatabaseError:
            raise
        detail = "" if isinstance(exc, StoreProblem) else f" ({exc})"
        raise TrailUnavailable(f"the Decision Trail is {sqlite_problem(exc)}{detail}", workstream) from exc
