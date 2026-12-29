"""What Trail history serves about the Acceptance Contract each Verify round assigned to its Behavior Check (read-only)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Optional

from ..config.config import contract_version_path, get_root_hermes_home_path
from ..foundation.run_files import intact_version
from ..foundation.validators import validate_workstream_slug
from ..verification.use_cases import ASSIGNMENT_KEY, assignment_history


def with_assignments(rows: Iterable[Mapping[str, Any]], *, stored: Optional[Mapping[str, Mapping[str, Any]]] = None
                     ) -> list[dict[str, Any]]:
    """``rows`` with `use_cases.assignment_history` as ``evidence.behavior_assignment`` of each ``spawn_verify`` row; stored
    rows never change. It judges the row as it is stored: ``stored`` holds those by id when ``rows`` are already
    redacted, since a redacted record can look sound. Each distinct version is checked once per call and never remembered
    after it, so later damage shows. Call it on the rows a read returns, not on its whole history."""
    home, seen = get_root_hermes_home_path(), dict[tuple[str, str], bool]()

    def served(row: Mapping[str, Any]) -> dict[str, Any]:
        fact = row if stored is None else stored.get(str(row["id"]), {})
        evidence, workstream = fact.get("evidence"), fact.get("workstream")
        if fact.get("decision") != "spawn_verify" or not isinstance(evidence, Mapping):
            return dict(row)

        def intact(sha256: str) -> bool:
            try:  # any other stored name would borrow the run directory of the valid one it folds to
                key = (validate_workstream_slug(workstream), sha256)
            except ValueError:
                return False
            if key not in seen:
                seen[key] = intact_version(home, contract_version_path(*key))
            return seen[key]

        found = assignment_history(evidence, intact)
        return dict(row) if found is None else {**row, "evidence": {**row["evidence"], ASSIGNMENT_KEY: found}}

    return [served(row) for row in rows]
