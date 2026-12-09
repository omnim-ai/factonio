"""Pure core of `harness formal-starter`: turn the bundled `templates/formal/` files into one starter kit.

A kit is a runnable Quint model, its trace config and a stdlib-only JSONL trace emitter for one Top-4 stack. The
non-clobbering filesystem shell is `prove.scaffold_formal_starter`; nothing here performs I/O.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Mapping

from ..verification.formal import is_identifier

FORMAL_STARTER_STACKS: tuple[str, ...] = ("python", "js_ts", "go", "rust")
EMITTER_EXT: dict[str, str] = {"python": "py", "js_ts": "mjs", "go": "go", "rust": "rs"}
DEFAULT_STARTER_NAME = "state_machine"
STARTER_DIR = ".factonio/formal"
TEMPLATE_TOKEN = "factonio_starter"
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}", re.ASCII)
_ROLES: tuple[str, ...] = ("model", "trace_config", "emitter")


def formal_starter_template_names(stack: Any) -> dict[str, str]:
    """Role -> bundled template file name for ``stack``; ``ValueError`` on an unknown stack."""
    if not isinstance(stack, str) or stack not in FORMAL_STARTER_STACKS:
        raise ValueError(f"--stack must be one of {', '.join(FORMAL_STARTER_STACKS)}; got {stack!r}")
    return {"model": f"{TEMPLATE_TOKEN}.qnt", "trace_config": f"{TEMPLATE_TOKEN}_trace.json",
            "emitter": f"{TEMPLATE_TOKEN}_trace_emitter.{EMITTER_EXT[stack]}"}


def validate_starter_name(name: Any) -> str:
    """``name`` when it matches ``^[a-z][a-z0-9_]{0,47}$`` and is no Quint reserved word, else ``ValueError``."""
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or not is_identifier(name):
        raise ValueError(f"--name must match ^[a-z][a-z0-9_]{{0,47}}$ and not be a Quint reserved word; got {name!r}")
    return name


def formal_starter_run_command(stack: str, name: str) -> str:
    """The shell command (run from the repository root) that prints the emitter's demo JSONL."""
    path = f"{STARTER_DIR}/{name}_trace_emitter.{EMITTER_EXT[stack]}"
    if stack == "rust":
        binary = f'"${{TMPDIR:-/tmp}}/{name}_trace_emitter"'
        return f"rustc --edition 2021 -o {binary} {path} && {binary}"
    return {"python": "python3", "js_ts": "node", "go": "go run"}[stack] + f" {path}"


def formal_starter_next_steps(repo_path: str, stack: str, name: str) -> list[str]:
    demo = f"{STARTER_DIR}/{name}_demo.jsonl"
    return [
        f"From the repository root run the demo emitter: {formal_starter_run_command(stack, name)} > {demo}",
        "Model-check: npx --yes @informalsystems/quint@0.35.0 run --backend typescript --max-samples 500 "
        f"--max-steps 8 --seed 42 --invariant safety_inv {STARTER_DIR}/{name}.qnt",
        f"Replay the trace: hermes factonio harness verify-trace {shlex.quote(repo_path)} --config "
        f"{STARTER_DIR}/{name}_trace.json --trace {demo}",
        "Adapt the model and trace config to your boundary events, call TraceEmitter from your code, then ask the "
        "owner to declare a formal_spec hook (covers, sync_commit, trace_config) in .factonio/harness.json.",
    ]


def render_formal_starter(stack: str, name: str, templates: Mapping[str, str]) -> list[dict[str, str]]:
    """``[{path, role, content}]`` (model, trace config, emitter) with ``factonio_starter`` replaced by ``name``.

    ``templates`` maps bundled template file names to their text; ``ValueError`` on an unknown stack, an invalid
    name or a missing template.
    """
    names = formal_starter_template_names(stack)
    name = validate_starter_name(name)
    out = []
    for role in _ROLES:
        template = templates.get(names[role])
        if not isinstance(template, str):
            raise ValueError(f"missing formal starter template {names[role]}")
        out.append({"path": f"{STARTER_DIR}/{names[role].replace(TEMPLATE_TOKEN, name, 1)}", "role": role,
                    "content": template.replace(TEMPLATE_TOKEN, name)})
    return out
