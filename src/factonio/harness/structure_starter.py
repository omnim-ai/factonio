"""Pure core of `harness structure-starter`: the git-relative file-LOC check kit (the bundled
`templates/structure_check.py` script plus a `.factonio/structure.json` config) and, for a language stack, one
native-linter structural recipe, with their suggested hooks.

The non-clobbering filesystem shell is `prove.scaffold_structure_starter`; nothing here performs I/O.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

STRUCTURE_STARTER_STACKS: tuple[str, ...] = ("python", "js_ts", "go", "rust", "generic")
DEFAULT_STRUCTURE_STACK = "generic"
STRUCTURE_STARTER_DIR = ".factonio"
STRUCTURE_SCRIPT = "structure_check.py"
STRUCTURE_CONFIG = "structure.json"
STRUCTURE_REPORT = "build/factonio/structure.sarif"
MAX_FILE_LOC = 500
EXCLUDE: tuple[str, ...] = (".factonio/**", ".venv/**", "build/**", "dist/**", "node_modules/**", "target/**",
                            "vendor/**")
INCLUDE: dict[str, tuple[str, ...]] = {
    "python": ("**/*.py",),
    "js_ts": ("**/*.ts", "**/*.tsx", "**/*.js", "**/*.jsx"),
    "go": ("**/*.go",),
    "rust": ("**/*.rs",),
    "generic": ("src/**/*",),
}
# stack -> (bundled template name, repo-relative destination)
RECIPES: dict[str, tuple[str, str]] = {
    "python": ("ruff-structure.toml", ".factonio/ruff-structure.toml"),
    "js_ts": ("oxlint-structure.json", ".factonio/oxlint-structure.json"),
    "go": ("golangci-structure.yml", ".factonio/golangci-structure.yml"),
    # CLIPPY_CONF_DIR names a directory holding `clippy.toml`, so the recipe gets a directory of its own.
    "rust": ("clippy-structure.toml", ".factonio/clippy-structure/clippy.toml"),
}
_MKDIR = "mkdir -p build/factonio && "
NATIVE_COMMANDS: dict[str, str] = {
    "python": "uvx ruff check --config .factonio/ruff-structure.toml --output-format sarif "
              "--output-file build/factonio/structure-python.sarif .",
    # oxlint resolves a config's ignorePatterns against the config's directory, so root ones go on the command line.
    "js_ts": "npx --no-install oxlint -c .factonio/oxlint-structure.json --ignore-pattern 'build/**' "
             "--ignore-pattern 'dist/**' --ignore-pattern 'coverage/**' --ignore-pattern 'node_modules/**' "
             "--ignore-pattern '.factonio/**' --format sarif > build/factonio/structure-js.sarif",
    "go": "golangci-lint run --config .factonio/golangci-structure.yml "
          "--output.sarif.path=build/factonio/structure-go.sarif ./...",
    "rust": 'CLIPPY_CONF_DIR="$PWD/.factonio/clippy-structure" cargo clippy --workspace --all-targets -- '
            "-A clippy::all -D clippy::too_many_arguments -D clippy::too_many_lines",
}
NATIVE_REPORTS: dict[str, str] = {
    "python": "build/factonio/structure-python.sarif",
    "js_ts": "build/factonio/structure-js.sarif",
    "go": "build/factonio/structure-go.sarif",
}
NATIVE_LIMITS: dict[str, str] = {
    "python": "ruff PLR0912 / PLR0913 / PLR0915: at most 12 branches, 5 arguments and 50 statements per function",
    "js_ts": "oxlint max-params 5, max-depth 4 and max-lines-per-function 50",
    "go": "golangci-lint funlen (60 lines, 40 statements) and nestif (complexity 5)",
    "rust": "clippy too_many_arguments (5) and too_many_lines (50)",
}


def _stack(stack: Any) -> str:
    if not isinstance(stack, str) or stack not in STRUCTURE_STARTER_STACKS:
        raise ValueError(f"--stack must be one of {', '.join(STRUCTURE_STARTER_STACKS)}; got {stack!r}")
    return stack


def structure_starter_template_names(stack: str) -> tuple[str, ...]:
    """The bundled template file names the ``stack`` kit copies; ``ValueError`` on an unknown stack."""
    recipe = RECIPES.get(_stack(stack))
    return (STRUCTURE_SCRIPT,) if recipe is None else (STRUCTURE_SCRIPT, recipe[0])


def structure_starter_config(stack: str) -> dict[str, Any]:
    """A clean schema-v1 ``structure.json`` for ``stack``."""
    return {"schema_version": 1, "max_file_loc": MAX_FILE_LOC, "include": list(INCLUDE[_stack(stack)]),
            "exclude": list(EXCLUDE), "overrides": {}}


def structure_starter_run_command() -> str:
    """The shell command (run from the repository root) that checks file sizes."""
    return f"python3 {STRUCTURE_STARTER_DIR}/{STRUCTURE_SCRIPT}"


def structure_starter_suggested_hooks(stack: str) -> list[dict[str, Any]]:
    """Required ``code_health`` hooks: the SARIF-gated file-LOC check, plus the stack's native-linter structural
    check (SARIF-gated except Rust, gated by its exit code) unless ``stack`` is ``generic``; valid ``harness.json``
    hook input as is."""
    hooks = [{
        "name": "structure",
        "kind": "code_health",
        "command": f"{_MKDIR}{structure_starter_run_command()} --sarif {STRUCTURE_REPORT}",
        "optional": False,
        "description": f"Gate file sizes: no new file over max_file_loc and no oversized file growing "
                       f"(see {STRUCTURE_STARTER_DIR}/{STRUCTURE_CONFIG}).",
        "report": {"parser": "sarif", "path": STRUCTURE_REPORT},
    }]
    if _stack(stack) in NATIVE_COMMANDS:
        native: dict[str, Any] = {"name": f"structure-{stack}", "kind": "code_health",
                                  "command": _MKDIR + NATIVE_COMMANDS[stack], "optional": False,
                                  "description": f"Gate function structure: {NATIVE_LIMITS[stack]}."}
        if stack in NATIVE_REPORTS:
            native["report"] = {"parser": "sarif", "path": NATIVE_REPORTS[stack]}
        hooks.append(native)
    return hooks


def structure_starter_next_steps(stack: str) -> list[str]:
    config = f"{STRUCTURE_STARTER_DIR}/{STRUCTURE_CONFIG}"
    run = structure_starter_run_command()
    steps = [
        f"Tune include, exclude, max_file_loc and overrides in {config} (overrides may only tighten once committed).",
        f"Check file sizes: {run} --base origin/main (exit 0 clean, 1 new or grown oversized file or loosened "
        "config, 2 config / read / git error); oversized files already at the merge-base are grandfathered while "
        "they do not grow.",
    ]
    if _stack(stack) in RECIPES:
        steps.append(f"Run the native structural check: {_MKDIR}{NATIVE_COMMANDS[stack]}")
    steps.append("Ask the owner to declare the suggested_hooks in a schema-v4 .factonio/harness.json and approve "
                 "them; then hermes factonio harness check . --run-hooks --base origin/main gates them.")
    return steps


def render_structure_starter(stack: str, templates: Mapping[str, str]) -> dict[str, Any]:
    """The ``stack`` kit: ``files`` (``[{path, role, content}]``: the ``script`` and the stack's ``recipe`` copied
    verbatim from ``templates`` plus the rendered ``config``), ``suggested_hooks``, ``run_check`` and ``next_steps``;
    ``ValueError`` on an unknown stack or a missing / empty template."""
    names = structure_starter_template_names(stack)
    for name in names:
        source = templates.get(name)
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"missing structure starter template {name}")
    config = json.dumps(structure_starter_config(stack), indent=2) + "\n"
    files = [{"path": f"{STRUCTURE_STARTER_DIR}/{STRUCTURE_SCRIPT}", "role": "script",
              "content": templates[STRUCTURE_SCRIPT]},
             {"path": f"{STRUCTURE_STARTER_DIR}/{STRUCTURE_CONFIG}", "role": "config", "content": config}]
    if stack in RECIPES:
        name, path = RECIPES[stack]
        files.append({"path": path, "role": "recipe", "content": templates[name]})
    return {"files": files, "suggested_hooks": structure_starter_suggested_hooks(stack),
            "run_check": structure_starter_run_command(), "next_steps": structure_starter_next_steps(stack)}
