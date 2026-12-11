"""Translate an issue into the repository's committed `.factonio/` environment (never from issue text)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ..foundation.git_cli import is_git_repo, run_git_ro
from ..harness import (
    HARNESS_DIR_NAME, HARNESS_JSON_NAME, VERIFY_MD_NAME, detect_repo_profile, discover_harness,
    effective_hooks_and_phases, split_sections,
)
from .issue_text import issue_title_body, quarantine_issue_text, str_items


def _git_ro(repo_path: Path, args: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return run_git_ro(args, cwd=repo_path, timeout=timeout, capture_errors=True)


def _literal_path_tokens(globs: Iterable[str]) -> list[str]:
    out: list[str] = []
    for glob in globs:
        g = str(glob).strip().rstrip("/")
        lit = re.split(r"[*?\[]", g, maxsplit=1)[0].rstrip("/")
        for token in {g if lit == g else "", lit, Path(lit).name if lit else ""}:
            if token and len(token) >= 3 and token not in out and token not in {"*.md", "tests", "docs"}:
                out.append(token)
    return out


def _mentions(text_low: str, token: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(token.lower())}(?![A-Za-z0-9_-])", text_low) is not None


def _cli_mentioned(text_low: str, cmd: str) -> bool:
    """A CLI subcommand counts as mentioned inside inline code or on a shell-style `prog [group] cmd` line."""
    c = re.escape(cmd.lower())
    if re.search(rf"`[^`\n]*(?<![A-Za-z0-9_-]){c}(?![A-Za-z0-9_-])[^`\n]*`", text_low):
        return True
    return re.search(rf"(?:^|\n)[ \t]*(?:\$[ \t]*)?[a-z0-9_.-]+(?:[ \t]+[a-z0-9_.-]+)?[ \t]+{c}(?![A-Za-z0-9_-])", text_low) is not None


def _committed_harness(root: Path) -> dict[str, Any]:
    """The `.factonio/` harness as committed at HEAD (read-only `git show`), ignoring the working tree.

    Uncommitted, staged and untracked `.factonio/` changes never become trusted commands; they are only
    reported through `worktree_dirty` so the caller can warn.
    """
    hdir = root / HARNESS_DIR_NAME
    json_proc = _git_ro(root, ["show", f"HEAD:./{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}"])
    md_proc = _git_ro(root, ["show", f"HEAD:./{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}"])
    has_json = json_proc.returncode == 0
    has_md = md_proc.returncode == 0
    manifest: Optional[dict[str, Any]] = None
    manifest_error: Optional[str] = None
    if has_json:
        try:
            loaded = json.loads(json_proc.stdout)
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                manifest_error = "harness.json must contain a JSON object"
        except ValueError as exc:
            manifest_error = f"harness.json is not valid JSON: {exc}"
    md_sections = split_sections(md_proc.stdout) if has_md else None
    _, phases = effective_hooks_and_phases(manifest, md_sections)
    status = _git_ro(root, ["status", "--porcelain", "--untracked-files=all", "--", f"{HARNESS_DIR_NAME}/"])
    dirty = status.returncode != 0 or bool(status.stdout.strip())
    return {
        "present": has_md,
        "mode": "full" if (has_md and has_json) else ("verify_md_only" if has_md else ("json_only" if has_json else "absent")),
        "harness_dir": str(hdir),
        "manifest": manifest,
        "manifest_error": manifest_error,
        "phases": phases,
        "source": "git_head",
        "worktree_dirty": dirty,
    }


def _match_feature(feat: dict[str, Any], text_low: str) -> Optional[dict[str, Any]]:
    fid = str(feat.get("id") or "").strip()
    paths = str_items(feat.get("paths"))
    hits: list[str] = []
    if fid and len(fid) >= 3 and _mentions(text_low, fid):
        hits.append(f"id:{fid}")
    surface = str(feat.get("surface") or "").strip()
    if surface and len(surface) >= 4 and surface.lower() in text_low:
        hits.append(f"surface:{surface}")
    for token in _literal_path_tokens(paths):
        if _mentions(text_low, token):
            hits.append(f"path:{token}")
    if not hits:
        return None
    return {
        "id": fid,
        "surface": surface,
        "paths": paths,
        "commands": str_items(feat.get("commands")),
        "scenarios": str_items(feat.get("scenarios")),
        "matched_on": hits,
    }


def _route_mentions(routes_known: list[str], text_low: str) -> list[str]:
    route_mentions = []
    for route in routes_known:
        path = route.split(" ", 1)[-1].lower()
        if route.lower() in text_low or (len(path) > 1 and _mentions(text_low, path)):
            route_mentions.append(route)
    return route_mentions


def _known_surfaces(root: Path, manifest: Optional[Mapping[str, Any]]) -> tuple[list[str], list[str], bool]:
    """``(cli_commands, routes, from_profile)``: the harness's discovered surfaces, else a live repo profile."""
    surfaces = (manifest or {}).get("discovered_surfaces")
    surfaces = surfaces if isinstance(surfaces, dict) else {}
    cli_known = str_items(surfaces.get("cli_commands"))
    routes_known = str_items(surfaces.get("routes"))
    if cli_known or routes_known:
        return cli_known, routes_known, False
    try:
        profile = detect_repo_profile(root)
        return list(profile["cli_commands"]), list(profile["routes"]), True
    except (OSError, ValueError):
        return cli_known, routes_known, False


def _collect_feature_commands(matched: list[dict[str, Any]]) -> list[str]:
    feature_commands: list[str] = []
    for feat in matched:
        for cmd in feat["commands"]:
            if cmd not in feature_commands:
                feature_commands.append(cmd)
    return feature_commands


def _env_recommendations(info: Mapping[str, Any], matched: list[dict[str, Any]]) -> list[str]:
    recommendations: list[str] = []
    if not info.get("present"):
        recommendations.append(
            "No committed .factonio/verify.md: run `hermes factonio harness init <repo>` (and commit it) before reproducing."
        )
    if info.get("worktree_dirty"):
        recommendations.append(
            "Working-tree .factonio/ differs from HEAD (modified, staged or untracked); those changes were ignored. "
            "Commit them through review before relying on them."
        )
    if info.get("manifest_error"):
        recommendations.append(f"Repair .factonio/harness.json before relying on its feature_map: {info['manifest_error']}")
    if not matched:
        recommendations.append("No feature_map entry matched the issue; reproduce through the full Drive phase.")
    return recommendations


def translate_issue_environment(repo_path: str | Path, issue: Mapping[str, Any]) -> dict[str, Any]:
    """Map an issue's mentions onto the repo's committed `.factonio/` Launch/Doctor/Drive + feature_map.

    Commands are copied only from the committed harness (trusted repository data): in a git checkout the
    harness is read from `HEAD` and working-tree edits are ignored. Issue text is matched for mentions of
    features, paths, CLI commands and routes, and is never executed or turned into a command.
    """
    root = Path(repo_path).expanduser()
    if not root.is_dir():
        raise ValueError(f"Repository path {root} is not a directory")
    if is_git_repo(root):
        info = _committed_harness(root)
    else:
        info = {**discover_harness(root), "source": "working_tree", "worktree_dirty": False}
    manifest = info.get("manifest") if not info.get("manifest_error") else None
    text_low = issue_title_body(issue).lower()

    features = [f for f in ((manifest or {}).get("feature_map") or []) if isinstance(f, dict)]
    matched = [entry for entry in (_match_feature(feat, text_low) for feat in features) if entry is not None]

    cli_known, routes_known, profile_used = _known_surfaces(root, manifest)
    cli_mentions = [c for c in cli_known if _cli_mentioned(text_low, c)]
    route_mentions = _route_mentions(routes_known, text_low)

    phases = info.get("phases") or {}
    feature_commands = _collect_feature_commands(matched)
    recommendations = _env_recommendations(info, matched)
    return {
        "present": bool(info.get("present")),
        "mode": info.get("mode"),
        "harness_dir": info.get("harness_dir"),
        "commands_source": (
            ("HEAD:" if info.get("source") == "git_head" else "")
            + (".factonio/harness.json" if manifest else ".factonio/verify.md")
        ) if (manifest or info.get("present")) else None,
        "harness_source": info.get("source"),
        "harness_worktree_dirty": bool(info.get("worktree_dirty")),
        "launch": str_items(phases.get("launch")),
        "doctor": str_items(phases.get("doctor")),
        "drive": str_items(phases.get("drive")),
        "cleanup": str_items(phases.get("cleanup")),
        "matched_features": matched,
        "feature_commands": feature_commands,
        "cli_mentions": cli_mentions,
        "route_mentions": route_mentions,
        "surfaces_from_profile": profile_used,
        "executed": False,
        "untrusted_issue": quarantine_issue_text(issue),
        "recommendations": recommendations,
    }
