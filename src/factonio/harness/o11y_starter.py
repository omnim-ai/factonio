"""Pure core of `harness o11y-starter`: turn one bundled `templates/o11y/` capture into a starter file plus the
suggested `o11y_check` hook that gates its OTLP/JSON output with the `otel_traces` Report Parser.

A capture is a stdlib-only span recorder for one Top-4 stack whose demo prints the same OTLP/JSON document in every
language. The non-clobbering filesystem shell is `prove.scaffold_o11y_starter`; nothing here performs I/O.
"""

from __future__ import annotations

import shlex
from typing import Any, Mapping

from ..foundation.vocabulary import O11Y_STARTER_STACKS as O11Y_STARTER_STACKS
CAPTURE_EXT: dict[str, str] = {"python": "py", "js_ts": "mjs", "go": "go", "rust": "rs"}
STARTER_DIR = ".factonio/o11y"
CAPTURE_STEM = "otlp_capture"
REPORT_PATH = "build/factonio/o11y/spans.json"
SUGGESTED_HOOK_NAME = "o11y-traces"


def o11y_starter_template_name(stack: Any) -> str:
    """The bundled capture template file name for ``stack``; ``ValueError`` on an unknown stack."""
    if not isinstance(stack, str) or stack not in O11Y_STARTER_STACKS:
        raise ValueError(f"--stack must be one of {', '.join(O11Y_STARTER_STACKS)}; got {stack!r}")
    return f"{CAPTURE_STEM}.{CAPTURE_EXT[stack]}"


def o11y_starter_run_command(stack: str) -> str:
    """The shell command (run from the repository root) that prints the capture's demo OTLP/JSON document; append
    ``--out <path>`` to write it instead."""
    path = f"{STARTER_DIR}/{o11y_starter_template_name(stack)}"
    if stack == "rust":
        binary = f'"${{TMPDIR:-/tmp}}/{CAPTURE_STEM}"'
        return f"rustc --edition 2021 -o {binary} {path} && {binary}"
    return {"python": "python3", "js_ts": "node", "go": "go run"}[stack] + f" {path}"


def suggested_o11y_hook(stack: str) -> dict[str, Any]:
    """A required ``o11y_check`` hook that writes the demo capture to `REPORT_PATH` and gates it with
    ``otel_traces`` (every span must carry ``service.name``); valid ``harness.json`` hook input as is."""
    return {
        "name": SUGGESTED_HOOK_NAME,
        "kind": "o11y_check",
        "command": f"{o11y_starter_run_command(stack)} --out {REPORT_PATH}",
        "optional": False,
        "description": "Gate the OTLP/JSON spans the o11y starter capture writes (replace the demo with your "
                       "instrumented run).",
        "report": {"parser": "otel_traces", "path": REPORT_PATH, "required_attributes": ["service.name"]},
    }


def o11y_starter_next_steps(repo_path: str, stack: str) -> list[str]:
    run = o11y_starter_run_command(stack)
    return [
        f"From the repository root print the demo OTLP/JSON document: {run}",
        f"Write it where the suggested hook's report reads it: {run} --out {REPORT_PATH}",
        f"Copy the capture into your code (or export OTLP/JSON from an OpenTelemetry SDK) and make an instrumented "
        f"run write {REPORT_PATH} instead of the demo.",
        "Ask the owner to declare the suggested_hook in a schema-v4 .factonio/harness.json and approve it; then "
        f"hermes factonio harness check {shlex.quote(repo_path)} --run-hooks gates the spans.",
    ]


def render_o11y_starter(stack: str, templates: Mapping[str, str]) -> list[dict[str, str]]:
    """``[{path, role, content}]``: the one ``capture`` file of ``stack``, copied verbatim from ``templates`` (bundled
    template file name -> text); ``ValueError`` on an unknown stack or a missing template."""
    name = o11y_starter_template_name(stack)
    template = templates.get(name)
    if not isinstance(template, str):
        raise ValueError(f"missing o11y starter template {name}")
    return [{"path": f"{STARTER_DIR}/{name}", "role": "capture", "content": template}]
