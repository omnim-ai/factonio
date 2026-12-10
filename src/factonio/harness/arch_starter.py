"""Pure core of `harness arch-starter`: the Go / Rust architecture graph check kit (the bundled
`templates/architecture_graph_check.py` script plus an empty rule baseline) and its suggested SARIF-gated
`architecture` hook.

The non-clobbering filesystem shell is `prove.scaffold_arch_starter`; nothing here performs I/O.
"""

from __future__ import annotations

import json
from typing import Any

ARCH_STARTER_STACKS: tuple[str, ...] = ("go", "rust")
ARCH_STARTER_DIR = ".factonio"
ARCH_STARTER_SCRIPT = "architecture_graph_check.py"
ARCH_STARTER_BASELINE = "architecture_graph_baseline.json"
# The template's `DEFAULT_PURE_CORE_FORBIDDEN`, spelled out in the starter baseline so the rule is visible.
PURE_CORE_FORBIDDEN: dict[str, list[str]] = {
    "go": ["database/sql", "net", "net/http", "os/exec", "syscall"],
    "rust": ["diesel", "hyper", "reqwest", "rusqlite", "sqlx", "tokio"],
}
_STACK_KNOBS: dict[str, tuple[str, ...]] = {
    "go": ("allow_ignored_go_files", "include_test_imports"),
    "rust": ("include_build_deps", "include_dev_deps"),
}


def _stack(stack: Any) -> str:
    if not isinstance(stack, str) or stack not in ARCH_STARTER_STACKS:
        raise ValueError(f"--stack must be one of {', '.join(ARCH_STARTER_STACKS)}; got {stack!r}")
    return stack


def arch_starter_template_names(stack: str) -> tuple[str, ...]:
    """The bundled template file names the ``stack`` kit copies; ``ValueError`` on an unknown stack."""
    _stack(stack)
    return (ARCH_STARTER_SCRIPT,)


def arch_starter_baseline(stack: str) -> dict[str, Any]:
    """A clean schema-v1 baseline for ``stack``: every rule declared but empty, no recorded violation."""
    return {
        "schema_version": 1, "source": _stack(stack), "layers": [], "module_layers": {}, "fail_on_unmapped": False,
        "forbidden_edges": [], "pure_core_modules": [], "pure_core_forbidden_imports": list(PURE_CORE_FORBIDDEN[stack]),
        **dict.fromkeys(_STACK_KNOBS[stack], False),
        "cycles": [], "layer_violations": [], "forbidden_edge_violations": [], "pure_core_violations": [],
    }


def arch_starter_run_command(stack: str) -> str:
    """The shell command (run from the repository root) that checks the ``stack`` architecture graph."""
    return f"python3 {ARCH_STARTER_DIR}/{ARCH_STARTER_SCRIPT} --source {_stack(stack)}"


def arch_starter_report_path(stack: str) -> str:
    return f"build/factonio/architecture-{_stack(stack)}.sarif"


def arch_starter_suggested_hook(stack: str) -> dict[str, Any]:
    """A required ``architecture`` hook gating the check's SARIF log with the ``sarif`` parser; valid
    ``harness.json`` hook input as is."""
    report = arch_starter_report_path(stack)
    return {
        "name": f"architecture-{stack}",
        "kind": "architecture",
        "command": f"mkdir -p build/factonio && {arch_starter_run_command(stack)} --sarif {report}",
        "optional": False,
        "description": f"Gate the ratcheted {stack} architecture graph: no new cycle, upward layer edge, forbidden "
                       "edge or pure-core I/O import.",
        "report": {"parser": "sarif", "path": report},
    }


def arch_starter_next_steps(stack: str) -> list[str]:
    baseline = f"{ARCH_STARTER_DIR}/{ARCH_STARTER_BASELINE}"
    run = arch_starter_run_command(stack)
    return [
        f"Declare layers, module_layers, forbidden_edges and pure_core_modules in {baseline}.",
        f"From the repository root record the existing debt: {run} --write-baseline (review the diff).",
        f"Check for new violations: {run} (exit 0 clean, 1 new violation or ratchet failure, 2 tool / config error).",
        "Ask the owner to declare the suggested_hook in a schema-v4 .factonio/harness.json and approve it; then "
        "hermes factonio harness check . --run-hooks gates the SARIF log.",
    ]


def render_arch_starter(stack: str, script_source: str) -> dict[str, Any]:
    """The ``stack`` kit: ``files`` (``[{path, role, content}]``: the ``script`` copied verbatim from
    ``script_source`` and the empty ``baseline``), ``suggested_hook``, ``run_check`` and ``next_steps``;
    ``ValueError`` on an unknown stack or an empty script."""
    _stack(stack)
    if not isinstance(script_source, str) or not script_source.strip():
        raise ValueError(f"missing arch starter template {ARCH_STARTER_SCRIPT}")
    baseline = json.dumps(arch_starter_baseline(stack), indent=2, sort_keys=True) + "\n"
    return {
        "files": [{"path": f"{ARCH_STARTER_DIR}/{ARCH_STARTER_SCRIPT}", "role": "script", "content": script_source},
                  {"path": f"{ARCH_STARTER_DIR}/{ARCH_STARTER_BASELINE}", "role": "baseline", "content": baseline}],
        "suggested_hook": arch_starter_suggested_hook(stack),
        "run_check": arch_starter_run_command(stack),
        "next_steps": arch_starter_next_steps(stack),
    }
