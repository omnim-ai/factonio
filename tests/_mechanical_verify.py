"""Shared seam for tests that predate the Mechanical Verification.

`spawn_verification_pair` runs `orchestrator.run_mechanical_verify` before creating any card. Suites whose subject
is card content, panel fan-out or metrics (mock checkouts with fake SHAs, no live GitHub) stub that gate to
``skipped`` so they keep exercising exactly the AI Verification behavior they pin. The gate itself is covered end to end
(real git worktrees, CI pre-gate matrix, receipts, fail-fast, stamps) in `tests/test_mechanical_verify_gate.py`.

It also holds the receipt / CI pre-gate / registry and real-git feature-branch builders shared by
`tests/test_mechanical_verify_gate.py`, `tests/test_mechanical_verify_dashboard.py` and
`tests/test_mechanical_verify_live_progress.py`.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import write_spec
from tests._harness_fixtures import (
    _commit_all,
    _git,
    _harnessed_repo,
    _make_repo,
    _write,
    approve_test_repo,
    start_approval_stub,
)

SHA = "a" * 40
HOOKS = [
    {"name": "arch", "kind": "architecture", "optional": False},
    {"name": "props", "kind": "property_test", "optional": False},
]
HOOK_RESULTS = [{"name": "arch", "kind": "architecture", "ok": True, "stdout": "x"},
                {"name": "props", "kind": "property_test", "ok": True}]
MECHANICAL_CHECKS = {"status": "pass", "ran": True, "ok": True, "harness_valid": True, "doctor_ok": True, "hooks_ok": True,
           "read_only_probes_ok": True, "formal_specs_in_sync": True}
FORMAL = {"status": "pass", "in_sync": True, "checked": True, "hook_count": 1, "stale_count": 0, "errors": []}


def _ci(policy: str = "auto", rigor: str = "standard", mode: str = "pr", **kw: Any) -> dict[str, Any]:
    from factonio.verification import formal as fv

    return fv.evaluate_ci_pre_gate(policy=policy, rigor=rigor, target_mode=mode, **kw)


def _receipt(**over: Any) -> dict[str, Any]:
    from factonio.verification import formal as fv

    kwargs: dict[str, Any] = {
        "target_mode": "pr", "repo": "acme/sample", "head_sha": SHA.upper(), "pr_number": 7, "base_branch": "main",
        "base_ref": "origin/main", "harness_present": True, "mechanical_checks": MECHANICAL_CHECKS, "formal_spec": FORMAL,
        "ci_gate": _ci(), "gate_loosening": {"checked": True, "loosened": False, "findings": []},
        "required_hooks": HOOKS, "hook_results": HOOK_RESULTS,
        "scenarios": [{"name": "holdout/s1.py", "executable": True}, {"name": "holdout/s2.py", "executable": True}],
        "changed_files": ["validators.py"], "pure_core_globs": ["validators.py"], "has_ui": False,
    }
    kwargs.update(over)
    return fv.build_mechanical_verify_evidence(**kwargs)


def _register(home: Path, **kw: Any) -> dict[str, Any]:
    """Register ``acme/sample`` against a stub local checkout (no clone, no remote inspection)."""
    from factonio.repos import add_repo

    local = home / "dev" / "sample"
    (local / ".git").mkdir(parents=True, exist_ok=True)
    return add_repo("acme/sample", local_path=str(local), clone=False, inspect_remote=False, **kw)


def _store(home: Path) -> dict[str, Any]:
    return json.loads((home / "plugin-data" / "factonio" / "repos.json").read_text(encoding="utf-8"))


def skipped_mechanical_verify(repo_spec: str, workstream: str, pr_number: Optional[int] = None, **kwargs: Any) -> dict[str, Any]:
    return {
        "ok": True, "status": "skipped", "mechanical_verify_status": "skipped", "decision_id": None, "receipt": None,
        "reused": False, "reasons": [], "public_errors": [],
        "verification_mode": None, "workstream": workstream, "pr_number": pr_number,
        "head_sha": kwargs.get("head_sha") or (None if pr_number is None else LEGACY_HEAD_SHA),
        "gate_verify_on_ci": kwargs.get("gate_verify_on_ci"),
        **({} if pr_number is None else {"base_branch": "main"}),
    }


# A legacy suite has no forge. As the real gate does, its stub pins a Change's base branch (`main`) and, when the
# request does not, its head; a base it cannot read reads as `LEGACY_BASE_SHA`.
LEGACY_HEAD_SHA, LEGACY_BASE_SHA = "d" * 40, "e" * 40


_ACTIVE: list[Any] = []


def start_legacy_gate_stub() -> None:
    """``setUpModule`` for a legacy suite: Mechanical Verification reports ``skipped`` (no receipt, no stamp)."""
    for patcher in (mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=skipped_mechanical_verify),
                    forge_base()):
        patcher.start()
        _ACTIVE.append(patcher)


def forge_base() -> Any:
    """Patch the live base read of a Verify request whose forge a test fakes (`_legacy_base`)."""
    return mock.patch("factonio.orchestrator.verify_reuse.mv_current_base", side_effect=_legacy_base)


def start_forge_suite() -> None:
    """``setUpModule`` of a suite faking its Changes' forge: `forge_base` and `start_approval_stub` module-wide."""
    patcher = forge_base()
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    start_approval_stub()


def _legacy_base(t: dict[str, Any]) -> Optional[str]:
    """`mv_current_base` of a legacy suite: the real read, else (no forge, or a local base the stubbed gate never
    required to exist) `LEGACY_BASE_SHA`."""
    from factonio.orchestrator.mechanical_verify import mv_current_base

    return mv_current_base(t) or LEGACY_BASE_SHA


def stop_legacy_gate_stub() -> None:
    """``tearDownModule`` counterpart of `start_legacy_gate_stub`."""
    for _ in range(2):
        _ACTIVE.pop().stop()


WORKSTREAM = "t-mv"


def _feature_repo(home: Path, *, harness: bool = True, globs: Optional[list[str]] = None) -> tuple[Path, str, str]:
    """``(repo, base_sha, head_sha)``: ``main`` plus a ``feat`` branch touching ``svc/core.py``; ``origin/main`` set."""
    repo = _harnessed_repo(home) if harness else _make_repo(home)
    if globs is not None:
        manifest = repo / ".factonio" / "harness.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["pure_core_globs"] = globs
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        _commit_all(repo, "pure core globs")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    _git(repo, "checkout", "-q", "-b", "feat")
    _write(repo, "svc/core.py", "X = 1\n")
    head = _commit_all(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    return repo, base, head


def _register_repo(repo: Path, *, specs: tuple[str, ...] = (), **kw: Any) -> None:
    """Register ``acme/svc`` against a real local git checkout (no clone, no remote inspection), owner-approving
    its harness under the registered key when it has one. Each Workstream in ``specs`` gets its `spec.md`."""
    from factonio.repos import add_repo

    add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False, **kw)
    write_spec(*specs)
    if (repo / ".factonio").is_dir():
        approve_test_repo("acme/svc")
