"""Pure-core `verify.md` playbook rendering and Markdown section / hook parsing (no I/O)."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from ..foundation.vocabulary import HOOK_KINDS
from .schema import (
    V5_ONLY_HOOK_KEYS,
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    HARNESS_SCHEMA_VERSION,
    HOOK_META_KEYS,
    PHASE_KEYS,
    REQUIRED_SECTIONS,
    as_dict,
    fmt_cmd,
    is_str_list,
    md_json_argv,
    parse_hooks_list,
)


H2_RE = re.compile(r"^##\s+(.+?)\s*#*\s*$", re.MULTILINE)
FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
HOOK_LINE_RE = re.compile(
    r"^\s*[-*]\s+\*\*(?P<name>[^*]+)\*\*\s*\(`?(?P<kind>[a-z0-9_]+)`?(?:\s*,\s*(?P<opt>optional|required))?\)\s*:\s*`(?P<cmd>[^`]+)`",
    re.MULTILINE,
)


def hook_metadata_md(hook: dict[str, Any]) -> str:
    """Trailing ` [covers: `a/**`; sync_commit: `abc`]` rendered after a hook's backticked command."""
    parts: list[str] = []
    for key in HOOK_META_KEYS:
        value = hook.get(key)
        if value is None:
            continue
        if key == "mutation_proof":
            command = as_dict(value).get("command")
            parts.append(f"{key}: `{json.dumps(command) if isinstance(command, list) else command}`")
        elif isinstance(value, list):
            parts.append(f"{key}: " + ", ".join(f"`{v}`" for v in value))
        else:
            parts.append(f"{key}: `{str(value).lower() if isinstance(value, bool) else value}`")
    if hook.get("report") is not None:
        parts.append(f"report: `{report_md(hook['report'])}`")
    return f" [{'; '.join(parts)}]" if parts else ""


def report_md(report: Any) -> str:
    """A hook ``report`` (canonical: `ports.ReportConfig.to_dict` key order) as compact JSON for a `verify.md` code
    span (a backtick is escaped as ``\\u0060``, which JSON decodes back, so the span never breaks)."""
    return json.dumps(report, separators=(",", ":")).replace("`", "\\u0060")


def parse_report_md(text: str) -> Any:
    """The JSON value a `verify.md` ``report`` code span spells; unparsable text stays a string so validation
    rejects it."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


# Built from every key `hook_metadata_md` renders, so a rendered key is never silently dropped on parse, plus
# `batch` and `resources`, tokenized only so `md_v5_key_errors` can refuse them (both live only in harness.json hooks).
HOOK_META_RE = re.compile(
    r"\b(" + "|".join((*HOOK_META_KEYS, "report", *V5_ONLY_HOOK_KEYS)) + r"):\s*((?:`[^`\n]*`\s*,?\s*)+)"
)
JSON_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", re.ASCII)


MD_LIST_KEYS = frozenset({"covers", "baseline_paths"})
MD_BOOL_KEYS = frozenset({"frozen_baseline", "changed_only"})
MD_NUMBER_KEYS = frozenset({"max_diff", "max_crap", "max_clone_percent", "min_kill_rate", "max_mutants", "flake_runs"})


def md_number(text: str) -> Any:
    """A JSON number spelled in a `verify.md` code span; any other text stays a string so validation rejects it."""
    if not JSON_NUMBER_RE.fullmatch(text):
        return text
    try:
        return json.loads(text)
    except (ValueError, RecursionError):  # e.g. an int past Python's int-string digit limit
        return text


def parse_hook_metadata_md(rest: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for key, raw in HOOK_META_RE.findall(rest):
        if key in V5_ONLY_HOOK_KEYS:  # never parsed: `md_v5_key_errors` refuses it
            continue
        values = re.findall(r"`([^`\n]*)`", raw)
        first = values[0] if values else None
        if key in MD_LIST_KEYS:
            meta[key] = values
        elif first is None:
            meta[key] = None
        elif key in MD_BOOL_KEYS:
            meta[key] = {"true": True, "false": False}.get(first.strip().lower(), first)
        elif key in MD_NUMBER_KEYS:
            meta[key] = md_number(first)
        elif key == "mutation_proof":
            meta[key] = {"command": md_json_argv(first) or first}
        elif key == "report":
            meta[key] = parse_report_md(first)
        else:
            meta[key] = first
    return meta


SCHEMA_LINE_PREFIX = f"- Schema: `{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}` (schema_version "
SCHEMA_LINE_RE = re.compile(r"^" + re.escape(SCHEMA_LINE_PREFIX) + r"[0-9]+\)(?=\r?$)", re.MULTILINE)


def update_verify_md_schema_line(md_text: str, version: int) -> str:
    """``md_text`` with only its first generated ``- Schema: ... (schema_version N)`` line set to ``version``; every
    other (hand-edited) line is kept byte-for-byte, and text without that line is returned unchanged."""
    return SCHEMA_LINE_RE.sub(f"{SCHEMA_LINE_PREFIX}{version})", md_text, count=1)


def render_verify_md(manifest: dict[str, Any]) -> str:
    """Render the canonical `.factonio/verify.md` playbook from a harness manifest."""
    phases = manifest.get("phases") or {}
    lines: list[str] = [
        f"# Verification Harness: {manifest.get('repo') or 'repository'}",
        "",
        "Black-box playbook for Factonio `[verify:behavior]` cards and humans. Run every stage in order",
        "(Launch -> Doctor -> Drive -> Evidence -> Cleanup) against a fresh checkout of the change under test.",
        "This file describes how to run and observe the software; it is not implementation source.",
        "",
        f"{SCHEMA_LINE_PREFIX}{manifest.get('schema_version') or HARNESS_SCHEMA_VERSION})",
        f"- Detected stack: {', '.join(manifest.get('stack') or []) or 'unknown'}",
        f"- Generated at: {manifest.get('generated_at') or '-'} from `{manifest.get('base_commit') or 'working tree'}`",
        "",
    ]
    lines += _render_phases_md(phases)
    lines += _render_surfaces_and_features_md(manifest)
    kinds = ", ".join(f"`{k}`" for k in HOOK_KINDS)
    lines += ["", "## Hooks", "", f"Repo-defined checks ({kinds}). Required hook failures reject; optional ones are "
              "disclosed limits; a stale required `formal_spec` fails closed.", ""]
    hooks = manifest.get("hooks") or []
    for hook in hooks:
        req = "optional" if hook.get("optional") else "required"
        lines.append(
            f"- **{hook['name']}** (`{hook['kind']}`, {req}): `{fmt_cmd(hook['command'])}`{hook_metadata_md(hook)}"
        )
    if not hooks:
        lines.append("_No hooks declared._")
    lines.append("")
    return "\n".join(lines)


_PHASE_DESCRIPTIONS = {
    "Launch": "Install, build, and start the artifact or CLI in a clean checkout.",
    "Doctor": "Prove the environment is ready before driving it (each command must exit 0).",
    "Drive": "Exercise the black-box surfaces: commands, HTTP probes, CLI or UI interactions.",
    "Evidence": "Capture what proves each behavior.",
    "Cleanup": "Tear down everything Launch and Drive started.",
}


def _render_phases_md(phases: dict[str, Any]) -> list[str]:
    """The five required stage sections, in order."""
    lines: list[str] = []
    for section in REQUIRED_SECTIONS:
        key = section.lower()
        items = [str(x) for x in phases.get(key) or []]
        lines += [f"## {section}", "", _PHASE_DESCRIPTIONS[section], ""]
        if key in {"evidence", "cleanup"}:
            lines += [f"- {item}" for item in items] or ["- (none declared)"]
        elif items:
            lines += ["```bash", *items, "```"]
        else:
            lines += ["_No commands detected; document them here._"]
        lines.append("")
    return lines


def _render_surfaces_and_features_md(manifest: dict[str, Any]) -> list[str]:
    """The optional discovered-surfaces list and the Feature Map table."""
    lines: list[str] = []
    surfaces = manifest.get("discovered_surfaces") or {}
    if surfaces.get("routes") or surfaces.get("cli_commands"):
        lines += ["### Discovered surfaces", ""]
        if surfaces.get("routes"):
            lines.append("- HTTP routes: " + ", ".join(f"`{r}`" for r in surfaces["routes"]))
        if surfaces.get("cli_commands"):
            lines.append("- CLI commands: " + ", ".join(f"`{c}`" for c in surfaces["cli_commands"]))
        lines.append("")
    lines += ["## Feature Map", "", "| Feature | Surface | Paths | Verify with |", "|---|---|---|---|"]
    for feat in manifest.get("feature_map") or []:
        paths = ", ".join(f"`{p}`" for p in feat.get("paths") or [])
        verify = "; ".join([*(f"`{c}`" for c in feat.get("commands") or []), *(feat.get("scenarios") or [])][:4]) or "-"
        surface = f"{feat.get('surface') or '-'}{' (read-only)' if feat.get('read_only') is True else ''}"
        lines.append(f"| `{feat.get('id')}` | {surface} | {paths} | {verify} |")
    return lines


def split_sections(md_text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    matches = list(H2_RE.finditer(md_text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md_text)
        sections.setdefault(m.group(1).strip(), md_text[m.end():end])
    return sections


def section_commands(body: str) -> list[str]:
    cmds: list[str] = []
    for block in FENCE_RE.findall(body):
        for line in block.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                cmds.append(line)
    return cmds


def parse_md_hooks(body: str) -> list[dict[str, Any]]:
    hooks: list[dict[str, Any]] = []
    for m in HOOK_LINE_RE.finditer(body):
        eol = body.find("\n", m.end())
        hooks.append({
            "name": m.group("name").strip(),
            "kind": m.group("kind"),
            "command": m.group("cmd").strip(),
            "optional": m.group("opt") == "optional",
            **parse_hook_metadata_md(body[m.end(): eol if eol >= 0 else len(body)]),
        })
    return hooks


def md_v5_key_errors(body: str) -> list[str]:
    """One error per `V5_ONLY_HOOK_KEYS` metadata key (``batch``, ``resources``) a hook line of the `verify.md` Hooks
    section ``body`` carries (the `parse_hook_metadata_md` tokenizer, so text inside a backticked value such as a
    report reason, or prose, is never a key): a schedule or resource claim lives only in harness.json hooks, so a
    Markdown one is refused, never parsed, normalized or silently dropped."""
    what = {"batch": "batches", "resources": "resource claims"}
    errors: list[str] = []
    for m in HOOK_LINE_RE.finditer(body):
        keys = dict.fromkeys(key for key, _ in HOOK_META_RE.findall(body[m.end():].split("\n", 1)[0])
                             if key in V5_ONLY_HOOK_KEYS)
        errors.extend(f"hook {m.group('name').strip()!r} declares `{key}`; declare {what[key]} in "
                      f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME} hooks" for key in keys)
    return errors


def effective_hooks_and_phases(
    manifest: Optional[dict[str, Any]], md_sections: Optional[dict[str, str]]
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Per-field fallback shared by discovery and the gate-loosening baseline: each of `hooks` / `phases`
    comes from harness.json when that key is set there, else from verify.md (``md_sections`` None = absent).
    Malformed manifest fields are reported by check_harness; only well-typed values are exposed here."""
    hooks: list[dict[str, Any]] = []
    if manifest is not None and manifest.get("hooks") is not None:
        hooks = [h for h in parse_hooks_list(manifest["hooks"]) if isinstance(h, dict)]
    elif md_sections is not None and "Hooks" in md_sections:
        hooks = parse_md_hooks(md_sections["Hooks"])
    phases: dict[str, list[str]] = {}
    if manifest is not None and isinstance(manifest.get("phases"), dict):
        raw_phases = manifest["phases"]
        phases = {k: list(raw_phases[k]) if is_str_list(raw_phases.get(k)) else [] for k in PHASE_KEYS}
    elif manifest is not None and manifest.get("phases") is not None:
        phases = {k: [] for k in PHASE_KEYS}
    elif md_sections is not None:
        phases = {s.lower(): section_commands(md_sections.get(s, "")) for s in REQUIRED_SECTIONS}
    return hooks, phases
