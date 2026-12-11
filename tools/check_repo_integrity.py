#!/usr/bin/env python3
"""Static repository integrity checks for Factonio.

Validates:
- plugin.yaml manifest structure, required keys, and declared skills/tools
- plugin.yaml `provides_hooks` in exact parity with the hooks `src/factonio/__init__.py` registers
- dashboard/manifest.json structure and version parity with plugin.yaml
- All bundled skills/*/SKILL.md YAML frontmatter
- Local Markdown links and image paths in README.md, GLOSSARY.md, CONTRIBUTING.md, SECURITY.md, AGENTS.md,
  docs/**/*.md (including docs/ARCHITECTURE.md and docs/THREAT_MODEL.md) and .agents/skills/*/SKILL.md: each target
  stays inside the repository root (symlinks resolved), exists, and every `#fragment` on a `.md` target or the same
  file names a GitHub heading anchor
- docs/ARCHITECTURE.md names every Python layer in LAYER_ORDER and points to tools/generate_arch_map.py
- Standalone reference templates (src/factonio/harness/templates/*.py), every formal starter template
  (templates/formal/: Quint model, trace config, Python / JS / Go / Rust emitters) and every o11y starter capture
  (templates/o11y/: Python / JS / Go / Rust) and the flag starter (flag_audit_check.py, flags.json) exist; `.py`
  parses, `.json` loads
- Bundled skills, docs/**/*.md and live top-level docs name no retired `*_pr` tool, CLI, route, parameter or decision
- src/desktop/types/api.generated.ts exists and its `inputs-sha256` / `body-sha256` header digests match
  dashboard/schemas.py + tools/generate_api_types.py and its own body (stdlib only: no Pydantic needed)
- src/desktop/styles/watermark.generated.ts equals a fresh tools/generate_watermark.py render of docs/images/logo.svg
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import generate_watermark  # sibling stdlib-only tool: the script's directory is on sys.path

try:
    from yaml import safe_load
except ImportError:  # the unit-test runtime ships the Hermes ruamel-backed loader instead of PyYAML
    from hermes_yaml import safe_load

REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_SKILLS = (
    "orchestrator",
    "define",
    "design",
    "build",
    "verify-code",
    "verify-behavior",
    "verify-formal",
    "onboard",
)

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
HTML_SRC_RE = re.compile(r"""(?:src|srcset|href)=["']([^"']+)["']""")


def check_plugin_manifest(errors: list[str]) -> None:
    path = REPO_ROOT / "plugin.yaml"
    if not path.is_file():
        errors.append("Missing plugin.yaml")
        return
    data = safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        errors.append("plugin.yaml did not parse as a YAML mapping")
        return
    for key in ("name", "label", "version", "manifest_version", "description", "license", "provides_tools"):
        if not data.get(key):
            errors.append(f"plugin.yaml missing required field: {key}")
    if data.get("name") != "factonio":
        errors.append(f"plugin.yaml name must be 'factonio', got {data.get('name')!r}")


def registered_hook_names(source: str) -> list[str]:
    """Literal hook names of every ``<x>.register_hook("<name>", ...)`` call in ``source``."""
    names = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr == "register_hook" and node.args:
            first = node.args[0]
            literal = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
            names.append(literal or "<dynamic>")
    return names


def check_hook_parity(errors: list[str]) -> None:
    """`provides_hooks` must list exactly the hooks `src/factonio/__init__.py` registers, each once."""
    if not (REPO_ROOT / "plugin.yaml").is_file():
        return  # reported by check_plugin_manifest
    data = safe_load((REPO_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
    declared = data.get("provides_hooks") if isinstance(data, dict) else None
    if not isinstance(declared, list) or not all(isinstance(h, str) for h in declared):
        errors.append("plugin.yaml provides_hooks must be a list of hook names")
        return
    if len(set(declared)) != len(declared):
        errors.append(f"plugin.yaml provides_hooks has duplicates: {declared}")
    init_py = REPO_ROOT / "src" / "factonio" / "__init__.py"
    if not init_py.is_file():
        errors.append("src/factonio/__init__.py is missing; cannot check provides_hooks parity")
        return
    registered = registered_hook_names(init_py.read_text(encoding="utf-8"))
    if "<dynamic>" in registered:
        errors.append("__init__.py registers a hook with a non-literal name; use a string literal")
    if set(declared) != set(registered):
        errors.append(
            f"plugin.yaml provides_hooks {sorted(set(declared))} != hooks registered in __init__.py "
            f"{sorted(set(registered))}"
        )


def check_dashboard_manifest(errors: list[str]) -> None:
    path = REPO_ROOT / "dashboard" / "manifest.json"
    if not path.is_file():
        errors.append("Missing dashboard/manifest.json")
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        errors.append("dashboard/manifest.json must be a JSON object")
        return
    for key in ("name", "version"):
        if not data.get(key):
            errors.append(f"dashboard/manifest.json missing required field: {key}")
    plugin_yaml = REPO_ROOT / "plugin.yaml"
    plugin = safe_load(plugin_yaml.read_text(encoding="utf-8")) if plugin_yaml.is_file() else None
    plugin_version = plugin.get("version") if isinstance(plugin, dict) else None
    if plugin_version and data.get("version") and str(data["version"]) != str(plugin_version):
        errors.append(f"dashboard/manifest.json version {data['version']!r} != plugin.yaml version {plugin_version!r}")
    api_path = REPO_ROOT / "dashboard" / "plugin_api.py"
    if not api_path.is_file():
        errors.append("Missing dashboard/plugin_api.py")


def _check_skill_file(skill_md: Path, expected_name: str, errors: list[str]) -> None:
    if not skill_md.is_file():
        errors.append(f"Missing skill file: {skill_md.relative_to(REPO_ROOT)}")
        return
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---"):
        errors.append(f"{skill_md.relative_to(REPO_ROOT)} missing YAML frontmatter")
        return
    parts = text.split("---", 2)
    if len(parts) < 3:
        errors.append(f"{skill_md.relative_to(REPO_ROOT)} has unterminated YAML frontmatter")
        return
    fm = safe_load(parts[1]) or {}
    if not isinstance(fm, dict):
        errors.append(f"{skill_md.relative_to(REPO_ROOT)} frontmatter is not a mapping")
        return
    if fm.get("name") != expected_name:
        errors.append(f"{skill_md.relative_to(REPO_ROOT)} frontmatter name={fm.get('name')!r} != {expected_name!r}")
    if not str(fm.get("description") or "").strip():
        errors.append(f"{skill_md.relative_to(REPO_ROOT)} frontmatter missing description")


def check_skills(errors: list[str]) -> None:
    for skill in EXPECTED_SKILLS:
        _check_skill_file(REPO_ROOT / "skills" / skill / "SKILL.md", skill, errors)
    contrib_root = REPO_ROOT / ".agents" / "skills"
    if contrib_root.is_dir():
        for skill_md in sorted(contrib_root.glob("*/SKILL.md")):
            _check_skill_file(skill_md, skill_md.parent.name, errors)


FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}(?!.*`)|~{3,})")  # GFM: a backtick fence info string has no backticks
ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")
INLINE_LINK_TEXT_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
SLUG_DROP_RE = re.compile(r"[^\w\- ]")
# CommonMark code span (an exact-length N-backtick run up to the next exact-length N run; an escaped backtick
# cannot open one) or backslash-escaped ASCII punctuation; one left-to-right pass keeps backslashes in code literal.
INLINE_TOKEN_RE = re.compile(r"(?<!(?<!\\)\x60)(\x60+)(?!\x60)(.+?)(?<!\x60)\1(?!\x60)|\\([!-/:-@\[-\x60{-~])")
UNDERSCORE_EMPHASIS_RE = re.compile(r"(?<!\w)(_+)(?=\S)(.+?)(?<=\S)\1(?!\w)")
PLACEHOLDER_RE = re.compile("\ue000(\\d+)\ue001")  # private-use, non-word delimiters, stripped from input first


def _code_span_text(inner: str) -> str:
    """CommonMark §6.1: strip one leading and trailing space when both exist and the content is not all spaces."""
    return inner[1:-1] if len(inner) > 1 and inner[0] == inner[-1] == " " and inner.strip(" ") else inner


def _rendered_inline_text(text: str) -> str:
    """Heading text as rendered: escapes resolved, links unwrapped, ``_`` emphasis stripped, code spans kept verbatim.

    Code spans and escapes are masked first so neither the link nor the emphasis pass can rewrite their text.
    """
    protected: list[str] = []

    def protect(token: re.Match[str]) -> str:
        protected.append(token.group(3) if token.group(3) is not None else _code_span_text(token.group(2)))
        return f"\ue000{len(protected) - 1}\ue001"

    masked = INLINE_TOKEN_RE.sub(protect, text.replace("\ue000", "").replace("\ue001", ""))
    rendered = UNDERSCORE_EMPHASIS_RE.sub(r"\2", INLINE_LINK_TEXT_RE.sub(r"\1", masked))
    return PLACEHOLDER_RE.sub(lambda m: protected[int(m.group(1))], rendered)


def _unfenced_lines(markdown: str) -> list[str]:
    """Lines outside ``` / ~~~ fenced code blocks; an unclosed fence runs to the end of the document."""
    lines: list[str] = []
    close: re.Pattern[str] | None = None
    for line in markdown.splitlines():
        if close is not None:
            if close.fullmatch(line):
                close = None
            continue
        opener = FENCE_OPEN_RE.match(line)
        if opener:
            fence = opener.group(1)
            close = re.compile(rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*")
            continue
        lines.append(line)
    return lines


def heading_anchors(markdown: str) -> set[str]:
    """GitHub anchor slugs of every ATX heading outside fenced code; duplicates get ``-1``, ``-2``, ... suffixes."""
    occurrences: dict[str, int] = {}  # github-slugger: every emitted slug, natural or suffixed, is reserved
    for line in _unfenced_lines(markdown):
        heading = ATX_HEADING_RE.match(line)
        if not heading:
            continue
        text = _rendered_inline_text(heading.group(1))
        base = slug = SLUG_DROP_RE.sub("", text.lower()).replace(" ", "-")
        while slug in occurrences:
            occurrences[base] += 1
            slug = f"{base}-{occurrences[base]}"
        occurrences[slug] = 0
    return set(occurrences)


def _target_anchors(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if path not in cache:
        cache[path] = heading_anchors(path.read_text(encoding="utf-8"))
    return cache[path]


def _check_target(md_file: Path, raw_target: str, errors: list[str],
                  anchor_cache: dict[Path, set[str]] | None = None) -> None:
    parts = raw_target.split()
    if not parts or parts[0].startswith(("http://", "https://", "mailto:", "data:")):
        return
    path_part, _, fragment = parts[0].partition("#")
    path_part = path_part.split("?", 1)[0]
    resolved = (md_file.parent / path_part).resolve() if path_part else md_file.resolve()
    rel = md_file.relative_to(REPO_ROOT)
    if not resolved.is_relative_to(REPO_ROOT.resolve()):
        errors.append(f"Local link escapes the repository in {rel}: {raw_target!r}")
    elif not resolved.exists():
        errors.append(f"Broken local link in {rel}: {raw_target!r}")
    elif fragment and resolved.suffix == ".md" and resolved.is_file() and \
            unquote(fragment) not in _target_anchors(resolved, {} if anchor_cache is None else anchor_cache):
        errors.append(f"Broken anchor in {rel}: {raw_target!r}")


def check_markdown_links(errors: list[str]) -> None:
    md_files = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "GLOSSARY.md",
        REPO_ROOT / "CONTRIBUTING.md",
        REPO_ROOT / "SECURITY.md",
        REPO_ROOT / "AGENTS.md",
        *sorted((REPO_ROOT / "docs").rglob("*.md")),
        *sorted((REPO_ROOT / ".agents" / "skills").glob("*/SKILL.md")),
    ]
    anchor_cache: dict[Path, set[str]] = {}
    for md_file in md_files:
        if not md_file.is_file():
            continue
        stripped = "\n".join(_unfenced_lines(md_file.read_text(encoding="utf-8")))
        for match in MD_LINK_RE.finditer(stripped):
            _check_target(md_file, match.group(1), errors, anchor_cache)
        for match in HTML_SRC_RE.finditer(stripped):
            _check_target(md_file, match.group(1), errors, anchor_cache)


ARCH_MAP_TOOL = "tools/generate_arch_map.py"
ARCHITECTURE_DOC = "docs/ARCHITECTURE.md"


def _string_literals(value: ast.expr | None) -> list[str] | None:
    if not isinstance(value, (ast.Tuple, ast.List)) or not value.elts:
        return None
    names = [e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return names if len(names) == len(value.elts) and all(n.strip() for n in names) else None


def _extract_layer_order(invariants_path: Path) -> list[str] | None:
    """`LAYER_ORDER` string literals from the invariants test, read via AST only (the test is never imported)."""
    try:
        tree = ast.parse(invariants_path.read_text(encoding="utf-8"), filename=str(invariants_path))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return None
    found: list[str] | None = None
    for node in tree.body:
        targets = [node.target] if isinstance(node, ast.AnnAssign) else getattr(node, "targets", [])
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and any(
                isinstance(t, ast.Name) and t.id == "LAYER_ORDER" for t in targets):
            found = _string_literals(node.value)  # the last top-level binding wins, as at import time
    return found


def check_architecture_doc(errors: list[str]) -> None:
    """ARCHITECTURE.md must name every Python layer and point to the on-demand component map."""
    doc = REPO_ROOT / ARCHITECTURE_DOC
    if not doc.is_file():
        errors.append(f"Missing {ARCHITECTURE_DOC}")
        return
    text = doc.read_text(encoding="utf-8")
    layers = _extract_layer_order(REPO_ROOT / "tests" / "test_architecture_invariants.py")
    if layers is None:
        errors.append("Cannot read a non-empty string-literal LAYER_ORDER from tests/test_architecture_invariants.py")
    for name in layers or ():
        if name not in text:
            errors.append(f"{ARCHITECTURE_DOC} does not name layer {name!r} from LAYER_ORDER")
    if ARCH_MAP_TOOL not in text:
        errors.append(f"{ARCHITECTURE_DOC} does not reference {ARCH_MAP_TOOL}")


# Hard-renamed to the canonical `change` names with no alias, so prose naming one points at a dead surface.
RETIRED_CHANGE_NAME_RE = re.compile(
    r"\bfactonio_(?:pr_gate|merge_pr|publish_pr|restack_pr|close_pr)\b|"
    r"(?<![\w-])(?:pr-gate|merge-pr|publish-pr|close-pr|restack-pr)(?![\w-])|"
    r"\bhermes factonio restack(?![\w-])|"
    r"\b(?:stack_parent_pr|stack_pr_numbers|parent_pr)\b|"
    r"`(?:pr_gate|merge_pr|publish_pr|restack_pr|close_pr)`"
)
CHANGE_NAME_DOCS = ("README.md", "SECURITY.md", "docs/THREAT_MODEL.md", "AGENTS.md", "docs/ARCHITECTURE.md",
                    "THIRD_PARTY_NOTICES.md", ".github/pull_request_template.md")


def retired_change_name_hits(text: str) -> list[str]:
    """``\"<line>: <name>\"`` for every retired `*_pr` spelling in ``text``."""
    return [f"{text.count(chr(10), 0, m.start()) + 1}: {m.group(0)}" for m in RETIRED_CHANGE_NAME_RE.finditer(text)]


def check_retired_change_names(errors: list[str]) -> None:
    files = dict.fromkeys([*sorted((REPO_ROOT / "skills").rglob("*.md")), *sorted((REPO_ROOT / "docs").rglob("*.md")),
                           *(REPO_ROOT / rel for rel in CHANGE_NAME_DOCS)])
    for path in files:
        if path.is_file():
            for hit in retired_change_name_hits(path.read_text(encoding="utf-8")):
                errors.append(f"Retired *_pr name in {path.relative_to(REPO_ROOT)}:{hit}; use the canonical change name "
                              "(factonio_change_gate, land-change, publish_change, ...)")


EXPECTED_TEMPLATES = (
    "python_architecture_invariants.py", "crap_check.py", "baseline_ratchet.py", "oxlintrc.json",
    "oxlint-complexity.json", "dependency-cruiser.cjs", "dependency-cruiser-known-violations.json", "depcruise_to_sarif.py",
    "clippy.toml", "deny.toml",
    "golangci.yml", "golangci-complexity.yml",
    *(f"formal/factonio_starter{suffix}" for suffix in (
        ".qnt", "_trace.json", ".tla", "_tla_trace.json", "_trace_emitter.py", "_trace_emitter.mjs", "_trace_emitter.go", "_trace_emitter.rs")),
    *(f"o11y/otlp_capture.{ext}" for ext in ("py", "mjs", "go", "rs")),
    "flag_audit_check.py", "flags.json", "architecture_graph_check.py",
    "structure_check.py", "ruff-structure.toml", "oxlint-structure.json", "golangci-structure.yml",
    "clippy-structure.toml",
)
TEMPLATES_DIR = "src/factonio/harness/templates"


def check_templates(errors: list[str]) -> None:
    """`harness init` / `harness formal-starter` / `harness o11y-starter` / `harness flag-starter` /
    `harness arch-starter` / `harness structure-starter` copy each template
    into other repositories, so it must exist and (`.py` / `.json`) parse."""
    for name in EXPECTED_TEMPLATES:
        path = REPO_ROOT / TEMPLATES_DIR / name
        if not path.is_file():
            errors.append(f"Missing template: {TEMPLATES_DIR}/{name}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
            if name.endswith(".py"):
                ast.parse(text, filename=str(path))
            elif name.endswith(".json"):
                json.loads(text)
        except (SyntaxError, ValueError) as exc:
            errors.append(f"{TEMPLATES_DIR}/{name} does not parse: {exc}")


GENERATED_API_TYPES = "src/desktop/types/api.generated.ts"
API_TYPES_INPUTS = ("dashboard/schemas.py", "tools/generate_api_types.py")
API_TYPES_HEADER = b"// GENERATED by tools/generate_api_types.py from dashboard/schemas.py: do not edit.\n"
API_TYPES_DIGEST_RE = re.compile(rb"// inputs-sha256: ([0-9a-f]{64})\n// body-sha256: ([0-9a-f]{64})\n")


def _api_types_staleness() -> str | None:
    """Why the generated API types are stale, or ``None`` when both header digests match the live bytes."""
    try:
        data = (REPO_ROOT / GENERATED_API_TYPES).read_bytes()
        inputs = [(REPO_ROOT / rel).read_bytes() for rel in API_TYPES_INPUTS]
    except OSError as exc:
        return f"cannot read {getattr(exc, 'filename', None) or exc}"
    digests = API_TYPES_DIGEST_RE.match(data, len(API_TYPES_HEADER)) if data.startswith(API_TYPES_HEADER) else None
    if digests is None:
        return "missing or malformed generated header"
    if digests.group(1).decode() != hashlib.sha256(b"\0".join(inputs)).hexdigest():
        return "inputs-sha256 does not match " + " + ".join(API_TYPES_INPUTS)
    if digests.group(2).decode() != hashlib.sha256(data[digests.end():]).hexdigest():
        return "body-sha256 does not match the file body (hand-edited?)"
    return None


def check_generated_api_types(errors: list[str]) -> None:
    reason = _api_types_staleness()
    if reason:
        errors.append(f"{GENERATED_API_TYPES} is stale ({reason}); run python3 tools/generate_api_types.py")


def check_generated_watermark(errors: list[str]) -> None:
    reason = generate_watermark.staleness(REPO_ROOT)
    if reason:
        errors.append(f"{generate_watermark.OUTPUT_REL} is {reason}; run python3 {generate_watermark.GENERATOR_REL}")


def main() -> int:
    errors: list[str] = []
    check_plugin_manifest(errors)
    check_hook_parity(errors)
    check_dashboard_manifest(errors)
    check_skills(errors)
    check_markdown_links(errors)
    check_architecture_doc(errors)
    check_templates(errors)
    check_retired_change_names(errors)
    check_generated_api_types(errors)
    check_generated_watermark(errors)

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: plugin manifest, hook parity, dashboard manifest, {len(EXPECTED_SKILLS)} skills, templates, architecture doc parity, all local documentation links, canonical change names, generated API types and watermark verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
