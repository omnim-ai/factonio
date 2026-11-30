"""Shared seam for tests that predate the Phase 3a deterministic gate.

`spawn_verification_pair` runs `orchestrator.run_deterministic_verify` before creating any card. Suites whose subject
is card content, panel fan-out or metrics (mock checkouts with fake SHAs, no live GitHub) stub that gate to
``skipped`` so they keep exercising exactly the Phase 3b behavior they pin. The gate itself is covered end to end
(real git worktrees, CI pre-gate matrix, receipts, fail-fast, stamps) in `tests/test_phase_3a_gate.py`.
"""

from __future__ import annotations

from typing import Any, Optional
from unittest import mock


def skipped_phase_3a(repo_spec: str, tenant: str, pr_number: Optional[int] = None, **kwargs: Any) -> dict[str, Any]:
    return {
        "ok": True, "status": "skipped", "phase_3a_status": "skipped", "decision_id": None, "receipt": None,
        "reused": False, "reasons": [], "public_errors": [], "scenario_symptom_errors": [],
        "verification_mode": None, "tenant": tenant, "pr_number": pr_number, "head_sha": kwargs.get("head_sha"),
        "gate_verify_on_ci": kwargs.get("gate_verify_on_ci"),
    }


_ACTIVE: list[Any] = []


def start_legacy_gate_stub() -> None:
    """``setUpModule`` for a legacy suite: Phase 3a reports ``skipped`` (no receipt, no stamp)."""
    patcher = mock.patch("factonio.orchestrator.run_deterministic_verify", side_effect=skipped_phase_3a)
    patcher.start()
    _ACTIVE.append(patcher)


def stop_legacy_gate_stub() -> None:
    """``tearDownModule`` counterpart of `start_legacy_gate_stub`."""
    _ACTIVE.pop().stop()
