"""Pure core of `harness formal-starter`: turn the bundled `templates/formal/` files into one starter kit.

A kit is a runnable Quint (``quint``) or TLA+ (``tlc``) model, its trace config and a stdlib-only JSONL trace emitter
for one Top-4 stack. The non-clobbering filesystem shell is `prove.scaffold_formal_starter`; nothing here performs I/O.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Mapping

from ..foundation.vocabulary import FORMAL_STARTER_BACKENDS as FORMAL_STARTER_BACKENDS
from ..verification.formal import is_identifier

FORMAL_STARTER_STACKS: tuple[str, ...] = ("python", "js_ts", "go", "rust")
DEFAULT_STARTER_BACKEND = "quint"
EMITTER_EXT: dict[str, str] = {"python": "py", "js_ts": "mjs", "go": "go", "rust": "rs"}
DEFAULT_STARTER_NAME = "state_machine"
STARTER_DIR = ".factonio/formal"
TEMPLATE_TOKEN = "factonio_starter"
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}", re.ASCII)
_ROLES: tuple[str, ...] = ("model", "trace_config", "emitter")


def _trace_config_name(backend: str) -> str:
    return f"{TEMPLATE_TOKEN}_tla_trace.json" if backend == "tlc" else f"{TEMPLATE_TOKEN}_trace.json"


def formal_starter_template_names(stack: Any, backend: Any = DEFAULT_STARTER_BACKEND) -> dict[str, str]:
    """Role -> bundled template file name for ``stack`` and ``backend``; ``ValueError`` on an unknown stack or
    backend."""
    if not isinstance(stack, str) or stack not in FORMAL_STARTER_STACKS:
        raise ValueError(f"--stack must be one of {', '.join(FORMAL_STARTER_STACKS)}; got {stack!r}")
    if not isinstance(backend, str) or backend not in FORMAL_STARTER_BACKENDS:
        raise ValueError(f"--backend must be one of {', '.join(FORMAL_STARTER_BACKENDS)}; got {backend!r}")
    return {"model": f"{TEMPLATE_TOKEN}.{'tla' if backend == 'tlc' else 'qnt'}",
            "trace_config": _trace_config_name(backend),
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


def formal_starter_next_steps(repo_path: str, stack: str, name: str,
                              backend: str = DEFAULT_STARTER_BACKEND) -> list[str]:
    formal_starter_template_names(stack, backend)
    demo = f"{STARTER_DIR}/{name}_demo.jsonl"
    config = f"{STARTER_DIR}/{_trace_config_name(backend).replace(TEMPLATE_TOKEN, name, 1)}"
    repo = shlex.quote(repo_path)
    if backend == "tlc":
        model_check = [
            "Install java and point $FACTONIO_TLA2TOOLS_JAR at the absolute path of tla2tools.jar (TLA+ tools)",
            f"Model-check: hermes factonio harness verify-model {repo} --config {config}",
        ]
    else:
        model_check = [
            "Model-check: npx --yes @informalsystems/quint@0.35.0 run --backend typescript --max-samples 500 "
            f"--max-steps 8 --seed 42 --invariant safety_inv {STARTER_DIR}/{name}.qnt",
        ]
    return [
        f"From the repository root run the demo emitter: {formal_starter_run_command(stack, name)} > {demo}",
        *model_check,
        f"Replay the trace: hermes factonio harness verify-trace {repo} --config {config} --trace {demo}",
        "Adapt the model and trace config to your boundary events, call TraceEmitter from your code, then ask the "
        "owner to declare a formal_spec hook (covers, sync_commit, trace_config) in .factonio/harness.json.",
    ]


def render_formal_starter(stack: str, name: str, templates: Mapping[str, str],
                          backend: str = DEFAULT_STARTER_BACKEND) -> list[dict[str, str]]:
    """``[{path, role, content}]`` (model, trace config, emitter) with ``factonio_starter`` replaced by ``name``
    (the ``tlc`` emitter's usage text points at the TLA+ trace config).

    ``templates`` maps bundled template file names to their text; ``ValueError`` on an unknown stack or backend, an
    invalid name or a missing template.
    """
    names = formal_starter_template_names(stack, backend)
    name = validate_starter_name(name)
    out = []
    for role in _ROLES:
        template = templates.get(names[role])
        if not isinstance(template, str):
            raise ValueError(f"missing formal starter template {names[role]}")
        if role == "emitter":
            template = template.replace(_trace_config_name(DEFAULT_STARTER_BACKEND), _trace_config_name(backend))
        out.append({"path": f"{STARTER_DIR}/{names[role].replace(TEMPLATE_TOKEN, name, 1)}", "role": role,
                    "content": template.replace(TEMPLATE_TOKEN, name)})
    return out
