"""Clean-room tests for the repo-local verification harness (`harness.py`) and its wiring."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))


# Phase 3b-focused suite: the Phase 3a gate is stubbed to `skipped` (covered in tests/test_phase_3a_gate.py).
from tests._phase3a import start_legacy_gate_stub, stop_legacy_gate_stub

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub

def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=Factonio Test", "-c", "user.email=test@example.com",
         "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
        cwd=str(repo), capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit_all(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _make_repo(root: Path, name: str = "svc") -> Path:
    """A small Python service: FastAPI-style routes, argparse CLI, pyproject scripts, CI workflow."""
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _write(repo, "pyproject.toml", '[project]\nname = "svc"\n\n[project.scripts]\nsvc = "svc.cli:main"\n')
    _write(repo, "api/server.py", (
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n"
        "@router.get(\"/items\")\ndef items():\n    return []\n\n"
        "@router.post('/items/{item_id}')\ndef create(item_id):\n    return {}\n"
    ))
    _write(repo, "svc/cli.py", (
        "import argparse\n\ndef main():\n    p = argparse.ArgumentParser()\n    sub = p.add_subparsers()\n"
        "    sub.add_parser(\"serve\")\n    sub.add_parser('sync')\n"
    ))
    _write(repo, "tests/test_basic.py", "import unittest\n")
    _write(repo, ".github/workflows/ci.yml", "jobs:\n  t:\n    steps:\n      - run: python3 -m unittest discover -s tests -q\n")
    _commit_all(repo, "initial")
    return repo


def _index_fingerprint(repo: Path) -> tuple[bytes, int]:
    index = repo / ".git" / "index"
    return index.read_bytes(), index.stat().st_mtime_ns


class TestDetectRepoProfile(unittest.TestCase):
    def test_python_routes_cli_and_workflow(self):
        from factonio.harness import detect_repo_profile

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            profile = detect_repo_profile(repo)
            self.assertIn("python", profile["stack"])
            self.assertIn("github-actions", profile["stack"])
            self.assertIn("pyproject.toml", profile["manifests"])
            self.assertEqual(profile["routes"], ["GET /items", "POST /items/{item_id}"])
            self.assertEqual(profile["route_sources"]["GET /items"], "api/server.py")
            self.assertEqual(profile["cli_commands"], ["serve", "svc", "sync"])
            self.assertEqual(profile["workflows"], [".github/workflows/ci.yml"])
            self.assertIn("python3 -m unittest discover -s tests -q", profile["commands"]["test"])

    def test_ci_drive_uses_verification_allowlist(self):
        from factonio.harness import _is_ci_verification_command, _phases_for, detect_repo_profile

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(
                repo,
                ".github/workflows/ci.yml",
                "jobs:\n"
                "  t:\n"
                "    steps:\n"
                "      - run: git status\n"
                "      - run: export FOO=1\n"
                "      - run: uv sync --frozen\n"
                "      - run: pip install -e .\n"
                "      - run: python -m pip install ruff\n"
                "      - run: npm ci\n"
                "      - run: apt-get update\n"
                "      - run: dnf install -y ffmpeg\n"
                "      - run: python3 -W error -m compileall -q .\n"
                "      - run: uvx ruff check --select E9,F .\n"
                "      - run: node --check desktop/plugin.js\n"
                "      - run: python3 tools/check_repo_integrity.py\n"
                "      - run: npm run test:ci\n",
            )
            profile = detect_repo_profile(repo)
            drive = _phases_for(profile)["drive"]
            for expected in (
                "python3 -W error -m compileall -q .",
                "uvx ruff check --select E9,F .",
                "node --check desktop/plugin.js",
                "python3 tools/check_repo_integrity.py",
                "npm run test:ci",
            ):
                self.assertIn(expected, drive)
            for excluded in (
                "git status",
                "export FOO=1",
                "uv sync --frozen",
                "pip install -e .",
                "python -m pip install ruff",
                "npm ci",
                "apt-get update",
                "dnf install -y ffmpeg",
            ):
                self.assertNotIn(excluded, drive)
                self.assertFalse(_is_ci_verification_command(excluded))
            self.assertFalse(_is_ci_verification_command("uv run pip install requests"))
            self.assertTrue(_is_ci_verification_command("cargo test --workspace"))
            self.assertTrue(_is_ci_verification_command("go test ./..."))

    def test_node_rust_go_make_flask_express_detection(self):
        from factonio.harness import detect_repo_profile

        with isolated_hermes_home() as home:
            repo = home / "poly"
            _write(repo, "package.json", json.dumps({
                "name": "@acme/tool", "bin": {"acme": "bin/acme.js"},
                "scripts": {"build": "tsc", "test": "jest", "start": "node server.js"},
            }))
            _write(repo, "server.js", "app.get('/health', h)\nrouter.delete(\"/users/:id\", h)\n")
            _write(repo, "Cargo.toml", '[package]\nname = "rtool"\n\n[[bin]]\nname = "rbin"\n')
            _write(repo, "go.mod", "module example.com/x\n")
            _write(repo, "main.go", 'http.HandleFunc("/ping", ping)\nmux.HandleFunc("POST /jobs", jobs)\n')
            _write(repo, "Makefile", "build:\n\tgo build\ntest:\n\tgo test\n")
            _write(repo, "web/app.py", "@app.route('/login', methods=['GET', 'POST'])\ndef login():\n    pass\n")
            _write(repo, "node_modules/dep/index.js", "app.get('/ignored', h)\n")
            profile = detect_repo_profile(repo)  # not a git repo: bounded walk fallback
            for lang in ("node", "rust", "go", "make", "python"):
                self.assertIn(lang, profile["stack"])
            self.assertEqual(
                profile["routes"],
                ["ANY /ping", "DELETE /users/:id", "GET /health", "GET /login", "POST /jobs", "POST /login"],
            )
            self.assertEqual(profile["cli_commands"], ["acme", "rbin"])
            self.assertIn("npm run build", profile["commands"]["build"])
            self.assertIn("make test", profile["commands"]["test"])
            self.assertIn("cargo test", profile["commands"]["test"])

    def test_node_package_manager_setup_and_scripts(self):
        from factonio.harness import detect_repo_profile

        scripts = {"build": "tsc", "test": "vitest", "lint": "eslint .", "start": "node s.js", "dev": "vite"}
        cases = [
            ({"pnpm-lock.yaml": "", "yarn.lock": "", "package-lock.json": "{}"}, {},
             "pnpm install --frozen-lockfile", ["pnpm run build"], ["pnpm test"], ["pnpm run lint"],
             ["pnpm run start", "pnpm run dev"]),
            ({"yarn.lock": "", "bun.lockb": ""}, {}, "yarn install --frozen-lockfile", ["yarn build"], ["yarn test"],
             ["yarn lint"], ["yarn start", "yarn dev"]),
            ({"bun.lock": "", "package-lock.json": "{}"}, {}, "bun install --frozen-lockfile", ["bun run build"],
             ["bun test"], ["bun run lint"], ["bun run start", "bun run dev"]),
            ({"package-lock.json": "{}"}, {"packageManager": "pnpm@9"}, "npm ci", ["npm run build"], ["npm test"],
             ["npm run lint"], ["npm start", "npm run dev"]),
            ({}, {"packageManager": "yarn@4.1.0+sha256.abc"}, "yarn install", ["yarn build"], ["yarn test"],
             ["yarn lint"], ["yarn start", "yarn dev"]),
            ({}, {"packageManager": "bun@1.1"}, "bun install", ["bun run build"], ["bun test"], ["bun run lint"],
             ["bun run start", "bun run dev"]),
            ({}, {"packageManager": "deno@2"}, "npm install", ["npm run build"], ["npm test"], ["npm run lint"],
             ["npm start", "npm run dev"]),
            ({}, {"packageManager": 3}, "npm install", ["npm run build"], ["npm test"], ["npm run lint"],
             ["npm start", "npm run dev"]),
        ]
        with isolated_hermes_home() as home:
            for i, (lockfiles, extra, setup, build, test, lint, start) in enumerate(cases):
                with self.subTest(case=i):
                    repo = home / f"node{i}"
                    _write(repo, "package.json", json.dumps({"name": "n", "scripts": scripts, **extra}))
                    for name, text in lockfiles.items():
                        _write(repo, name, text)
                    commands = detect_repo_profile(repo)["commands"]
                    self.assertEqual(commands, {"setup": [setup], "build": build, "test": test, "lint": lint,
                                                "start": start})

    def test_python_setup_from_lockfiles_and_pipfile(self):
        from factonio.harness import detect_repo_profile

        cases = [
            ({"pyproject.toml": "[project]\nname='p'\n", "uv.lock": "", "poetry.lock": ""}, "uv sync"),
            ({"pyproject.toml": "[project]\nname='p'\n", "poetry.lock": "", "Pipfile": ""}, "poetry install"),
            ({"pyproject.toml": "[project]\nname='p'\n", "Pipfile.lock": "{}"}, "pipenv install"),
            ({"pyproject.toml": "[project]\nname='p'\n"}, "python3 -m pip install -e ."),
        ]
        with isolated_hermes_home() as home:
            for i, (files, setup) in enumerate(cases):
                with self.subTest(setup=setup):
                    repo = home / f"py{i}"
                    for name, text in files.items():
                        _write(repo, name, text)
                    self.assertEqual(detect_repo_profile(repo)["commands"]["setup"], [setup])
            pip = home / "pipenv-only"
            _write(pip, "Pipfile", "[packages]\n")
            _write(pip, "app/main.py", "x = 1\n")
            profile = detect_repo_profile(pip)
            self.assertIn("python", profile["stack"])
            self.assertEqual(profile["manifests"], ["Pipfile"])
            self.assertEqual(profile["commands"]["setup"], ["pipenv install"])
            self.assertEqual(profile["stack_profiles"], ["python"])

    def test_ci_setup_commands_never_drive(self):
        from factonio.harness import _is_ci_verification_command

        for cmd in ("pnpm install --frozen-lockfile", "yarn install", "bun install", "poetry install --no-root",
                    "pipenv install --dev", "npm ci", "npm install", "uv sync", "pip install -e .",
                    "uv run pnpm install", "npx yarn install"):
            with self.subTest(cmd=cmd):
                self.assertFalse(_is_ci_verification_command(cmd))
        for cmd in ("pnpm test", "yarn test", "bun test", "pnpm run lint", "uv run poetry check"):
            with self.subTest(cmd=cmd):
                self.assertTrue(_is_ci_verification_command(cmd))

    def test_monorepo_workspaces_manifests_and_feature_map(self):
        from factonio.harness import detect_repo_profile
        from factonio.harness.detect import build_feature_map

        with isolated_hermes_home() as home:
            repo = home / "mono"
            repo.mkdir()
            _git(repo, "init", "-q")
            _write(repo, "package.json", json.dumps({"name": "root", "private": True,
                                                     "workspaces": {"packages": ["libs/*", "!libs/skip"]}}))
            _write(repo, "pnpm-workspace.yaml", "packages:\n  - 'packages/*'\n  - apps/**\n  - '!apps/old'\n"
                                                "  - ../outside\ncatalog:\n  react: ^18\n")
            _write(repo, "pnpm-lock.yaml", "")
            for pkg in ("packages/ui", "packages/api", "apps/web", "apps/old", "libs/core", "libs/skip"):
                _write(repo, f"{pkg}/package.json", json.dumps({"name": pkg}))
                _write(repo, f"{pkg}/src/index.ts", "export const x = 1\n")
            _write(repo, "packages/notapkg/src/index.ts", "export {}\n")
            _write(repo, "Cargo.toml", '[workspace]\nmembers = ["crates/*", "/etc"]\nexclude = ["crates/gone"]\n')
            for crate in ("crates/core", "crates/gone"):
                _write(repo, f"{crate}/Cargo.toml", f'[package]\nname = "{crate.split("/")[-1]}"\n')
                _write(repo, f"{crate}/src/lib.rs", "pub fn f() {}\n")
            _write(repo, "go.work", "go 1.22\n\nuse (\n\t./services/svc // main\n\t../escape\n)\nuse ./services/none\n")
            _write(repo, "services/svc/go.mod", "module example.com/svc\n")
            _write(repo, "services/svc/main.go", "package main\n")
            _write(repo, "scripts/build.py", "print(1)\n")
            _commit_all(repo, "mono")
            before = _git(repo, "status", "--porcelain")
            profile = detect_repo_profile(repo)
            self.assertEqual(profile, detect_repo_profile(repo))
            self.assertEqual(before, _git(repo, "status", "--porcelain"))
            self.assertEqual(profile["workspaces"], ["apps/web", "crates/core", "libs/core", "packages/api",
                                                     "packages/ui", "services/svc"])
            self.assertEqual(profile["manifests"], [
                "pnpm-workspace.yaml", "package.json", "Cargo.toml", "go.work", "apps/web/package.json",
                "packages/api/package.json", "packages/ui/package.json", "libs/core/package.json",
                "crates/core/Cargo.toml", "services/svc/go.mod"])
            for lang in ("node", "rust", "go"):
                self.assertIn(lang, profile["stack"])
            self.assertEqual(profile["commands"]["setup"], ["pnpm install --frozen-lockfile"])
            self.assertIn("go test ./...", profile["commands"]["test"])
            self.assertIn("go.work", profile["entrypoints"])
            self.assertEqual(set(profile["stack_profiles"]), {"js_ts", "go", "rust", "python"})
            features = {f["id"]: f["paths"] for f in build_feature_map(profile)}
            self.assertEqual(features, {
                "apps": ["apps/**"], "apps-web": ["apps/web/**"], "crates": ["crates/**"],
                "crates-core": ["crates/core/**"], "libs": ["libs/**"], "libs-core": ["libs/core/**"],
                "packages": ["packages/**"], "packages-api": ["packages/api/**"], "packages-ui": ["packages/ui/**"],
                "scripts": ["scripts/**"], "services-svc": ["services/svc/**"]})

    def test_feature_map_keeps_manifest_only_workspaces_and_rejects_non_string_yaml(self):
        from factonio.harness import detect_repo_profile
        from factonio.harness.detect import build_feature_map

        with isolated_hermes_home() as home:
            repo = home / "data-mono"
            _write(repo, "pnpm-workspace.yaml",
                   "packages:\n  - 'packages/*'\n  - 123\n  - true\n  - null\n  - \"apps/a,b\"\n"
                   "  - \"packages/skip\" garbage\n")
            for pkg in ("packages/web", "packages/data", "packages/skip", "apps/a,b", "123", "true", "null"):
                _write(repo, f"{pkg}/package.json", json.dumps({"name": pkg.replace("/", "-")}))
            _write(repo, "packages/web/main.ts", "export const x = 1\n")
            _write(repo, "packages/data/fixtures.json", "{}\n")
            profile = detect_repo_profile(repo)
            self.assertEqual(profile["workspaces"], ["apps/a,b", "packages/data", "packages/skip", "packages/web"])
            features = {f["id"]: f for f in build_feature_map(profile)}
            self.assertEqual({fid: f["paths"] for fid, f in features.items()}, {
                "apps-a-b": ["apps/a,b/**"], "packages-data": ["packages/data/**"],
                "packages-skip": ["packages/skip/**"], "packages-web": ["packages/web/**"]})
            self.assertEqual(features["packages-data"]["surface"], "Module")
            self.assertEqual(build_feature_map(profile), build_feature_map(profile))

    def test_workspace_discovery_without_root_package_json_or_go_mod(self):
        from factonio.harness import detect_repo_profile

        with isolated_hermes_home() as home:
            repo = home / "bare"
            _write(repo, "pnpm-workspace.yaml", "packages: ['pkgs/*']\n")
            _write(repo, "pkgs/a/package.json", "{}")
            _write(repo, "go.work", "use (\n  ./mod\n")
            _write(repo, "mod/go.mod", "module m\n")
            profile = detect_repo_profile(repo)
            self.assertEqual(profile["workspaces"], ["pkgs/a"])
            self.assertEqual(profile["manifests"], ["pnpm-workspace.yaml", "go.work", "pkgs/a/package.json"])
            self.assertEqual(profile["commands"]["setup"], [])
            self.assertEqual(profile["commands"]["build"], ["go build ./..."])
            self.assertEqual(profile["commands"]["test"], ["go test ./..."])
            self.assertEqual(profile["stack"][:2], ["node", "go"])

    def test_scaffolded_js_property_hook_uses_detected_manager(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = home / "pnpm-app"
            repo.mkdir()
            _git(repo, "init", "-q")
            _write(repo, "package.json", json.dumps({"name": "a", "scripts": {"test": "vitest"},
                                                     "devDependencies": {"fast-check": "3"}}))
            _write(repo, "pnpm-lock.yaml", "")
            _write(repo, "src/index.ts", "export {}\n")
            _commit_all(repo, "init")
            res = harness.bootstrap_verify_harness(str(repo), dry_run=True)
            hooks = {h["name"]: h for h in res["manifest"]["hooks"]}
            self.assertEqual(hooks["property-tests-js"]["command"], "pnpm test")
            self.assertTrue(hooks["property-tests-js"]["optional"])

    def test_git_probes_use_no_optional_locks(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            harness.bootstrap_verify_harness(str(repo))
            calls: list[list[str]] = []
            real_run = subprocess.run

            def spy(cmd, *a, **kw):
                if isinstance(cmd, list) and cmd and cmd[0] == "git":
                    calls.append(list(cmd))
                return real_run(cmd, *a, **kw)

            with mock.patch.object(harness.subprocess, "run", side_effect=spy):
                harness.detect_repo_profile(repo)
                harness.audit_harness(str(repo))
                harness.check_harness(str(repo))
            self.assertTrue(calls)
            for cmd in calls:
                self.assertEqual(cmd[1], "--no-optional-locks", cmd)


class TestBootstrap(unittest.TestCase):
    def test_init_refuse_force_dry_run_and_trail(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            head = _git(repo, "rev-parse", "HEAD")
            hooks = [
                {"name": "integrity", "kind": "static_check", "command": "true"},
                {"name": "screens", "kind": "visual_diff", "command": "false", "optional": True},
            ]

            dry = harness.bootstrap_verify_harness(str(repo), dry_run=True, hooks=hooks)
            self.assertTrue(dry["ok"])
            self.assertFalse(dry["written"])
            self.assertFalse((repo / ".factonio").exists())
            self.assertIn("## Launch", dry["verify_md_content"])

            res = harness.bootstrap_verify_harness(str(repo), hooks=hooks, tenant="t-h", card_id="t_card")
            self.assertTrue(res["written"])
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            for section in ("Launch", "Doctor", "Drive", "Evidence", "Cleanup", "Feature Map", "Hooks"):
                self.assertIn(f"\n## {section}\n", md)
            self.assertLess(md.index("## Launch"), md.index("## Doctor"))
            self.assertLess(md.index("## Evidence"), md.index("## Cleanup"))
            self.assertIn("**integrity** (`static_check`, required): `true`", md)
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["base_commit"], head)
            self.assertEqual(set(manifest["phases"]), {"launch", "doctor", "drive", "evidence", "cleanup"})
            self.assertEqual(manifest["discovered_surfaces"]["routes"], ["GET /items", "POST /items/{item_id}"])
            ids = {f["id"]: f for f in manifest["feature_map"]}
            self.assertEqual(ids["api"]["paths"], ["api/**"])
            self.assertEqual(ids["api"]["surface"], "HTTP API")
            self.assertEqual(ids["svc"]["surface"], "CLI")
            self.assertEqual([h["name"] for h in manifest["hooks"]], ["integrity", "screens"])

            rows = query_decisions(phase="harness")
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                (rows[0]["decision"], rows[0]["result"], rows[0]["tenant"], rows[0]["card_id"]),
                ("bootstrap_verify", "written", "t-h", "t_card"),
            )

            (repo / ".factonio" / "verify.md").write_text("# custom\n", encoding="utf-8")
            refused = harness.bootstrap_verify_harness(str(repo))
            self.assertFalse(refused["ok"])
            self.assertTrue(refused["refused"])
            self.assertEqual((repo / ".factonio" / "verify.md").read_text(encoding="utf-8"), "# custom\n")
            self.assertEqual(len(query_decisions(phase="harness")), 1)

            forced = harness.bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(forced["written"] and forced["overwritten"] and forced["preserved_hooks"])
            self.assertIn("## Doctor", (repo / ".factonio" / "verify.md").read_text(encoding="utf-8"))
            again = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            self.assertEqual([h["name"] for h in again["hooks"]], ["integrity", "screens"])
            self.assertEqual(query_decisions(phase="harness")[0]["result"], "overwritten")
            self.assertEqual(list((repo / ".factonio").glob("*.tmp")), [])

    def test_invalid_hooks_and_unknown_repo_raise(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            for bad in (
                [{"name": "x", "kind": "nope", "command": "true"}],
                [{"name": "", "kind": "custom", "command": "true"}],
                [{"name": "x", "kind": "custom", "command": ""}],
                [{"name": "x", "kind": "custom", "command": "a"}, {"name": "x", "kind": "custom", "command": "b"}],
                [{"name": "x", "kind": "custom", "command": "true", "optional": "yes"}],
                "not-a-list",
            ):
                with self.assertRaises(ValueError, msg=repr(bad)):
                    harness.bootstrap_verify_harness(str(repo), hooks=bad)  # type: ignore[arg-type]  # deliberately invalid shapes
            self.assertFalse((repo / ".factonio").exists())
            with self.assertRaises(ValueError):
                harness.bootstrap_verify_harness(str(home / "missing-repo"))

    def test_registered_repo_slug_resolves_to_checkout(self):
        from factonio import harness
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            res = harness.bootstrap_verify_harness("acme/svc")
            self.assertTrue(res["written"])
            self.assertEqual(res["repo"], "acme/svc")
            self.assertEqual(harness.show_harness("acme-svc")["manifest"]["repo"], "acme/svc")


class TestDiscoverCheckHooks(unittest.TestCase):
    HAND_MD = (
        "# Hand harness\n\n## Launch\n```bash\necho launch\n```\n\n## Doctor\n```bash\ntrue\n```\n\n"
        "## Drive\n```bash\necho drive\n```\n\n## Evidence\n- logs\n\n## Cleanup\n- none\n\n"
        "## Hooks\n- **lint** (`static_check`, required): `true`\n- **pixels** (`visual_diff`, optional): `false`\n"
    )

    def test_verify_md_only_harness_is_supported(self):
        from factonio.harness import check_harness, discover_harness, show_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/verify.md", self.HAND_MD)
            info = discover_harness(repo)
            self.assertTrue(info["present"])
            self.assertEqual(info["mode"], "verify_md_only")
            self.assertIsNone(info["harness_json"])
            self.assertEqual(info["missing_sections"], [])
            self.assertEqual([(h["name"], h["kind"], h["optional"]) for h in info["hooks"]],
                             [("lint", "static_check", False), ("pixels", "visual_diff", True)])
            self.assertEqual(info["phases"]["doctor"], ["true"])

            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["ok"], chk["errors"])
            self.assertTrue(any("harness.json" in w for w in chk["warnings"]))
            self.assertTrue(any("pixels" in w for w in chk["warnings"]))
            self.assertTrue(chk["doctor"]["ok"])
            self.assertEqual(show_harness(str(repo))["verify_md_content"], self.HAND_MD)

    def test_check_reports_missing_sections_schema_and_dead_globs(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            missing = check_harness(str(repo))
            self.assertFalse(missing["ok"])
            self.assertFalse(missing["present"])

            bootstrap_verify_harness(str(repo))
            self.assertTrue(check_harness(str(repo))["ok"])

            md_path = repo / ".factonio" / "verify.md"
            md_path.write_text(md_path.read_text(encoding="utf-8").replace("## Cleanup", "## Teardown"), encoding="utf-8")
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["schema_version"] = 3
            manifest["feature_map"].append({"id": "ghost", "paths": ["ghost/**"]})
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertFalse(chk["ok"])
            self.assertEqual(chk["missing_sections"], ["Cleanup"])
            self.assertTrue(any("schema_version" in e for e in chk["errors"]))
            self.assertEqual(chk["dead_globs"], [{"feature": "ghost", "glob": "ghost/**"}])

            hj.write_text("{not json", encoding="utf-8")
            self.assertTrue(any("not valid JSON" in e for e in check_harness(str(repo))["errors"]))

    def test_doctor_and_hook_failures(self):
        from factonio.harness import bootstrap_verify_harness, check_harness, run_harness_hooks

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[
                {"name": "ok", "kind": "static_check", "command": "echo fine"},
                {"name": "soft", "kind": "visual_diff", "command": "exit 3", "optional": True},
                {"name": "hard", "kind": "custom", "command": ["sh", "-c", "echo boom >&2; exit 2"]},
            ])
            res = run_harness_hooks(repo)
            self.assertFalse(res["ok"])
            self.assertEqual(res["failed_required"], ["hard"])
            by_name = {r["name"]: r for r in res["results"]}
            self.assertEqual((by_name["ok"]["exit_code"], by_name["ok"]["stdout"].strip()), (0, "fine"))
            self.assertEqual(by_name["soft"]["exit_code"], 3)
            self.assertIn("boom", by_name["hard"]["stderr"])
            self.assertEqual(len(res["warnings"]), 1)

            only_visual = run_harness_hooks(repo, kinds=["visual_diff"])
            self.assertTrue(only_visual["ok"])
            self.assertEqual(only_visual["ran"], 1)
            with self.assertRaises(ValueError):
                run_harness_hooks(repo, kinds=["bogus"])

            slow = run_harness_hooks(repo, hooks=[{"name": "slow", "kind": "custom", "command": "sleep 5"}], timeout=1)
            self.assertFalse(slow["ok"])
            self.assertTrue(slow["results"][0]["timed_out"])
            optional_slow = run_harness_hooks(
                repo, hooks=[{"name": "slow", "kind": "custom", "command": "sleep 5", "optional": True, "timeout": 1}]
            )
            self.assertTrue(optional_slow["ok"])

            chk = check_harness(str(repo), run_hooks=True)
            self.assertFalse(chk["ok"])
            self.assertTrue(any("'hard'" in e for e in chk["errors"]))

            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"] = []
            manifest["phases"]["doctor"] = ["true", "exit 7"]
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            doc = check_harness(str(repo), run_doctor=True)
            self.assertFalse(doc["ok"])
            self.assertEqual([r["exit_code"] for r in doc["doctor"]["results"]], [0, 7])


class TestAudit(unittest.TestCase):
    def test_missing_and_clean(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            missing = audit_harness(str(repo))
            self.assertEqual((missing["severity"], missing["drifted"]), ("missing", True))
            self.assertTrue(missing["recommendations"])

            bootstrap_verify_harness(str(repo))
            _commit_all(repo, "add harness")
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["drifted"]), ("clean", False), clean)
            self.assertEqual(clean["base_source"], "harness.json base_commit")

    def test_drift_detection_is_read_only(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo))
            _commit_all(repo, "add harness")

            _write(repo, "api/server.py", (
                "from fastapi import APIRouter\nrouter = APIRouter()\n\n"
                "@router.get(\"/items\")\ndef items():\n    return []\n\n"
                "@router.delete(\"/items/{item_id}\")\ndef drop(item_id):\n    return {}\n"
            ))
            _write(repo, "svc/cli.py", (
                "import argparse\n\ndef main():\n    sub = argparse.ArgumentParser().add_subparsers()\n"
                "    sub.add_parser('serve')\n    sub.add_parser('export')\n"
            ))
            _write(repo, "worker/jobs.py", "def run():\n    pass\n")
            _commit_all(repo, "drift")
            _write(repo, "loose.py", "x = 1\n")  # uncommitted, untracked root file

            before_status = _git(repo, "status", "--porcelain")  # refreshes the index before fingerprinting
            before_head = _git(repo, "rev-parse", "HEAD")
            before_index = _index_fingerprint(repo)
            res = audit_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), before_head)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)

            self.assertTrue(res["drifted"])
            self.assertEqual(res["severity"], "stale")
            self.assertEqual(res["uncovered_changed_files"], ["loose.py", "worker/jobs.py"])
            self.assertEqual(sorted(res["stale_features"]), ["api", "svc"])
            self.assertEqual(res["new_routes"], ["DELETE /items/{item_id}"])
            self.assertEqual(res["removed_routes"], ["POST /items/{item_id}"])
            self.assertEqual(res["new_cli_commands"], ["export"])
            self.assertEqual(res["removed_cli_commands"], ["sync"])
            self.assertEqual(res["orphaned_globs"], [])
            self.assertTrue(res["recommendations"])
            self.assertNotIn(".factonio/harness.json", res["changed_files"])

    def test_orphaned_globs_and_explicit_base(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            first = _git(repo, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(repo))
            _commit_all(repo, "add harness")
            _git(repo, "rm", "-q", "-r", "api")
            _commit_all(repo, "drop api")
            res = audit_harness(str(repo))
            self.assertEqual(res["orphaned_globs"], ["api/**"])
            self.assertEqual(res["removed_routes"], ["GET /items", "POST /items/{item_id}"])
            self.assertIn("api", res["stale_features"])

            head = _git(repo, "rev-parse", "HEAD")
            at_head = audit_harness(str(repo), base_ref=head)
            self.assertEqual(at_head["changed_files"], [])
            self.assertEqual(at_head["base_source"], "base_ref")
            self.assertEqual(audit_harness(str(repo), base_ref=first)["base_commit"], first)
            for bad in ("--output=x", "no-such-ref"):
                with self.assertRaises(ValueError):
                    audit_harness(str(repo), base_ref=bad)

    def test_covered_feature_edit_is_advisory_not_drifted(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo))
            _commit_all(repo, "add harness")
            _write(repo, "svc/logic.py", "def compute(x):\n    return x + 1\n")
            _commit_all(repo, "edit covered file")

            res = audit_harness(str(repo))
            self.assertEqual(res["stale_features"], ["svc"])
            self.assertFalse(res["drifted"])
            self.assertEqual(res["severity"], "clean")
            self.assertEqual(res["drift_classification"]["classification"], "clean")


class _FakeCtx:
    def __init__(self) -> None:
        self.cli: dict[str, Any] = {}
        self.tools: dict[str, dict[str, Any]] = {}
        self.blueprints: dict[str, dict[str, Any]] = {}

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"setup_fn": setup_fn, "handler_fn": handler_fn}

    def register_tool(self, *, name: str, toolset: str, schema: dict, handler: Any) -> None:
        self.tools[name] = {"schema": schema, "handler": handler}

    def register_automation_blueprint(self, name: str, **kwargs: Any) -> None:
        self.blueprints[name] = kwargs

    def __getattr__(self, name: str) -> Any:
        return lambda *a, **kw: None


class TestSurfaces(unittest.TestCase):
    def _cli(self):
        from factonio.commands import register_cli

        ctx = _FakeCtx()
        register_cli(ctx, PLUGIN_ROOT)
        entry = ctx.cli["factonio"]
        parser = argparse.ArgumentParser(prog="hermes factonio")
        entry["setup_fn"](parser)

        def run(*argv: str) -> tuple[int, str, str]:
            out, err = io.StringIO(), io.StringIO()
            code = 0
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    entry["handler_fn"](parser.parse_args(list(argv)))
                except SystemExit as exc:
                    code = int(exc.code or 0)
            return code, out.getvalue(), err.getvalue()

        return run

    def test_cli_subcommands(self):
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            run = self._cli()

            code, out, _ = run("harness", "init", str(repo), "--dry-run")
            self.assertEqual(code, 0)
            self.assertIn("Would write", out)
            self.assertFalse((repo / ".factonio").exists())

            code, out, _ = run("harness", "init", str(repo), "--json")
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out)["written"])
            code, out, _ = run("harness", "init", str(repo))
            self.assertEqual(code, 1)
            self.assertIn("Refused", out)
            code, _, _ = run("harness", "init", str(repo), "--force")
            self.assertEqual(code, 0)

            code, out, _ = run("harness", "check", str(repo), "--run-doctor", "--json")
            self.assertEqual(code, 0, out)
            self.assertTrue(json.loads(out)["doctor"]["ok"])
            code, out, _ = run("harness", "show", str(repo))
            self.assertEqual(code, 0)
            self.assertIn("## Feature Map", out)

            _commit_all(repo, "harness")
            code, out, _ = run("harness", "audit", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["severity"]), (0, "clean"))
            _write(repo, "newmod/x.py", "y = 2\n")
            code, out, _ = run("harness", "audit", str(repo))
            self.assertEqual(code, 1)
            self.assertIn("STALE", out)
            self.assertIn("newmod/x.py", out)
            code, out, _ = run("harness", "audit", str(repo), "--base", "nope", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["ok"])

    def test_tool_handler_and_schema(self):
        from factonio.agent_tools import register_tools

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            ctx = _FakeCtx()
            register_tools(ctx)
            tool = ctx.tools["factonio_bootstrap_verify"]
            props = tool["schema"]["parameters"]["properties"]
            self.assertEqual(props["action"]["enum"], ["init", "check", "show", "audit", "prove-red", "prove-sensitivity",
                                                       "verify-trace", "run-layer-a"])
            for key in ("repo", "force", "dry_run", "hooks", "base_ref", "run_doctor", "run_hooks"):
                self.assertIn(key, props)
            handler = tool["handler"]

            res = json.loads(handler({"repo": str(repo), "hooks": [{"name": "i", "kind": "static_check", "command": "true"}]}))
            self.assertEqual((res["action"], res["written"]), ("init", True))
            self.assertFalse(json.loads(handler({"repo": str(repo)}))["ok"])
            self.assertTrue(json.loads(handler({"action": "check", "repo": str(repo), "run_hooks": True}))["ok"])
            self.assertTrue(json.loads(handler({"action": "show", "repo": str(repo)}))["present"])
            self.assertEqual(json.loads(handler({"action": "audit", "repo": str(repo)}))["severity"], "clean")
            bad = json.loads(handler({"action": "explode", "repo": str(repo)}))
            self.assertFalse(bad["ok"])
            self.assertIn("action", bad["error"])

    def test_harness_audit_blueprint_registered(self):
        import factonio

        with isolated_hermes_home():
            ctx = _FakeCtx()
            factonio.register(ctx)
            self.assertIn("harness-audit", ctx.blueprints)
            self.assertIn("retro", ctx.blueprints)
            bp = ctx.blueprints["harness-audit"]
            self.assertIn("hermes factonio harness audit", bp["prompt_template"])
            self.assertIn("factonio_bootstrap_verify", ctx.tools)
            self.assertTrue(100 < len(factonio.ORCHESTRATOR_PROMPT_SECTION) < 3000)



class TestFixRound1Regressions(unittest.TestCase):
    """Bootstrap ID uniqueness, type-safe manifest validation, and the `valid` response contract."""

    MALFORMED: list[tuple[str, Any]] = [
        ("phases.doctor=17", lambda m: m["phases"].__setitem__("doctor", 17)),
        ("feature_map[0].id=['bad']", lambda m: m["feature_map"][0].__setitem__("id", ["bad"])),
        ("feature_map[0].paths=17", lambda m: m["feature_map"][0].__setitem__("paths", 17)),
        ("phases non-dict", lambda m: m.__setitem__("phases", ["launch"])),
        ("feature_map non-list", lambda m: m.__setitem__("feature_map", {"id": "x"})),
        ("hooks non-list", lambda m: m.__setitem__("hooks", {"name": "x"})),
        ("discovered_surfaces non-dict", lambda m: m.__setitem__("discovered_surfaces", 17)),
        ("discovered_surfaces.routes=17", lambda m: m["discovered_surfaces"].__setitem__("routes", 17)),
        ("phases.drive non-string item", lambda m: m["phases"].__setitem__("drive", ["true", 5])),
        ("feature_map[0].commands=17", lambda m: m["feature_map"][0].__setitem__("commands", 17)),
    ]

    def _bootstrap_check(self, files: dict[str, str]) -> tuple[list[str], dict[str, Any]]:
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = home / "collide"
            repo.mkdir()
            _git(repo, "init", "-q")
            for rel, text in files.items():
                _write(repo, rel, text)
            _commit_all(repo, "initial")
            res = bootstrap_verify_harness(str(repo))
            ids = [f["id"] for f in res["manifest"]["feature_map"]]
            return ids, check_harness(str(repo))

    def test_bootstrap_root_files_and_root_dir_get_unique_ids(self):
        ids, chk = self._bootstrap_check({"root.py": "a = 1\n", "root/x.py": "b = 2\n"})
        self.assertEqual(ids, ["root", "root-2"])
        self.assertEqual((chk["ok"], chk["valid"]), (True, True), chk["errors"])

    def test_bootstrap_colliding_directory_slugs_get_unique_ids(self):
        ids, chk = self._bootstrap_check({"api-v1/a.py": "a = 1\n", "api_v1/b.py": "b = 2\n", "main.py": "m = 0\n"})
        self.assertEqual(ids, ["root", "api-v1", "api-v1-2"])
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual((chk["ok"], chk["valid"]), (True, True), chk["errors"])

    def test_malformed_manifest_types_return_structured_errors(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness, show_harness

        run = TestSurfaces._cli(self)
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "ok", "kind": "static_check", "command": "true"}])
            _commit_all(repo, "harness")
            hj = repo / ".factonio" / "harness.json"
            pristine = json.loads(hj.read_text(encoding="utf-8"))
            for label, mutate in self.MALFORMED:
                with self.subTest(label):
                    manifest = json.loads(json.dumps(pristine))
                    mutate(manifest)
                    hj.write_text(json.dumps(manifest), encoding="utf-8")

                    chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
                    self.assertEqual((chk["ok"], chk["valid"]), (False, False))
                    self.assertTrue(chk["errors"])
                    self.assertTrue(all(isinstance(e, str) and e for e in chk["errors"]))

                    code, out, err = run("harness", "check", str(repo), "--run-doctor", "--run-hooks", "--json")
                    self.assertNotEqual(code, 0)
                    self.assertNotIn("Traceback", out + err)
                    payload = json.loads(out)
                    self.assertEqual((payload["ok"], payload["valid"]), (False, False))
                    self.assertTrue(payload["errors"])

                    self.assertTrue(show_harness(str(repo))["present"])
                    audit = audit_harness(str(repo))
                    self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
                    self.assertTrue(audit["manifest_errors"])
                    self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
                    self.assertEqual(chk["manifest_errors"], [e for e in chk["errors"] if e in chk["manifest_errors"]])
                    from factonio.harness import classify_harness_drift
                    self.assertEqual(classify_harness_drift(audit, chk)["classification"], "harness_gap")
                    for action in ("show", "audit"):
                        _, out, err = run("harness", action, str(repo), "--json")
                        self.assertNotIn("Traceback", out + err)
                        json.loads(out)

    def test_check_response_contract_includes_valid(self):
        from factonio.agent_tools import register_tools
        from factonio.harness import bootstrap_verify_harness, check_harness

        run = TestSurfaces._cli(self)
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            ctx = _FakeCtx()
            register_tools(ctx)
            handler = ctx.tools["factonio_bootstrap_verify"]["handler"]

            missing = check_harness(str(repo))
            self.assertEqual((missing["ok"], missing["valid"]), (False, False))
            code, out, _ = run("harness", "check", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["valid"]), (1, False, False))

            bootstrap_verify_harness(str(repo))
            chk = check_harness(str(repo), run_doctor=True)
            self.assertEqual((chk["ok"], chk["valid"]), (True, True), chk["errors"])
            code, out, _ = run("harness", "check", str(repo), "--run-doctor", "--run-hooks", "--json")
            self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["valid"]), (0, True, True))
            tool = json.loads(handler({"action": "check", "repo": str(repo)}))
            self.assertEqual((tool["ok"], tool["valid"]), (True, True))

            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["schema_version"] = 99
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertEqual((chk["ok"], chk["valid"]), (False, False))
            code, out, _ = run("harness", "check", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["valid"]), (1, False, False))


@unittest.skipUnless(os.name == "posix", "process-group cleanup is POSIX-only")
class TestTimeoutKillsDescendants(unittest.TestCase):
    """A timed-out compound shell command must not leave descendants that write after return."""

    def _compound(self, work: Path) -> tuple[str, Path, Path]:
        pidfile, marker = work / "child.pid", work / "late.txt"
        script = (
            "import os, pathlib, time; "
            f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); "
            "time.sleep(2); "
            f"pathlib.Path({str(marker)!r}).write_text('late side effect')"
        )
        return f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}; :", pidfile, marker

    def _assert_group_dead(self, res: dict[str, Any], elapsed: float, pidfile: Path, marker: Path) -> None:
        self.assertTrue(res["timed_out"])
        self.assertFalse(res["ok"])
        self.assertIsNone(res["exit_code"])
        self.assertLess(elapsed, 4.0)
        self.assertFalse(marker.exists(), "marker written before return")
        child_pid = int(pidfile.read_text())
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "descendant wrote a late side effect after timeout")
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)

    def test_hook_timeout_kills_shell_descendants(self):
        from factonio.harness import run_harness_hooks

        with isolated_hermes_home() as home:
            command, pidfile, marker = self._compound(home)
            started = time.monotonic()
            res = run_harness_hooks(home, hooks=[{"name": "slow", "kind": "custom", "command": command}], timeout=1)
            elapsed = time.monotonic() - started
            self.assertFalse(res["ok"])
            self._assert_group_dead(res["results"][0], elapsed, pidfile, marker)

    def test_doctor_timeout_kills_shell_descendants(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            command, pidfile, marker = self._compound(home)
            started = time.monotonic()
            doc = harness._run_doctor(home, [command], timeout=1)
            elapsed = time.monotonic() - started
            self.assertFalse(doc["ok"])
            self._assert_group_dead(doc["results"][0], elapsed, pidfile, marker)

    def test_argv_timeout_and_normal_output_still_work(self):
        from factonio.harness import _run_command

        with isolated_hermes_home() as home:
            res = _run_command([sys.executable, "-c", "import time; time.sleep(5)"], home, 1)
            self.assertTrue(res["timed_out"])
            self.assertIn("Timed out after 1s", res["stderr"])
            ok = _run_command("echo hi; echo err >&2; exit 3", home, 10)
            self.assertEqual((ok["exit_code"], ok["stdout"].strip(), ok["stderr"].strip(), ok["timed_out"]),
                             (3, "hi", "err", False))
            missing = _run_command(["/nonexistent/factonio-binary"], home, 5)
            self.assertEqual((missing["exit_code"], missing["ok"]), (127, False))


class TestTestDirsExcludedFromSurfaces(unittest.TestCase):
    def test_test_directory_fixtures_never_become_routes_or_cli_commands(self):
        from factonio.harness import _TEST_DIRS, bootstrap_verify_harness, check_harness, detect_repo_profile

        self.assertEqual(_TEST_DIRS, frozenset({"tests", "test", "spec", "__tests__"}))
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "tests/test_fixture.py", (
                "@router.get('/login')\ndef login():\n    pass\n\n"
                "@app.route('/legacy', methods=['POST'])\ndef legacy():\n    pass\n\n"
                "sub.add_parser('export')\n"
            ))
            _write(repo, "test/test_cli.py", "@cli.command('ghost')\ndef ghost():\n    pass\n")
            _write(repo, "spec/api.spec.js", "app.get('/spec-only', h)\n")
            _write(repo, "__tests__/server.test.ts", "router.post('/jest-only', h)\n")
            _write(repo, "lib/tests_helpers.py", "@router.get('/real')\ndef real():\n    pass\n")
            _commit_all(repo, "fixtures")

            profile = detect_repo_profile(repo)
            self.assertEqual(profile["routes"], ["GET /items", "GET /real", "POST /items/{item_id}"])
            self.assertEqual(profile["cli_commands"], ["serve", "svc", "sync"])
            for rel in ("tests/test_fixture.py", "test/test_cli.py", "spec/api.spec.js", "__tests__/server.test.ts"):
                self.assertIn(rel, profile["source_files"])

            res = bootstrap_verify_harness(str(repo))
            surfaces = res["manifest"]["discovered_surfaces"]
            self.assertEqual(surfaces["routes"], profile["routes"])
            self.assertEqual(surfaces["cli_commands"], profile["cli_commands"])
            by_glob = {f["paths"][0]: f for f in res["manifest"]["feature_map"]}
            for glob in ("tests/**", "test/**", "spec/**", "__tests__/**"):
                self.assertEqual(by_glob[glob]["surface"], "Tests")
                self.assertEqual(by_glob[glob]["scenarios"], [])
            self.assertEqual(by_glob["lib/**"]["surface"], "HTTP API")
            self.assertTrue(check_harness(str(repo))["valid"])


def _copy_tracked_checkout(src: Path, dest: Path) -> Path:
    """Snapshot the checkout's tracked + untracked (non-ignored) files as a single root commit of a
    `git clone --no-hardlinks` copy, so the source history (e.g. a `formal_spec` `sync_commit`) still resolves."""
    listed = subprocess.run(
        ["git", "--no-optional-locks", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=str(src), capture_output=True, text=True, check=False,
    )
    if listed.returncode != 0:
        raise unittest.SkipTest(f"{src} is not a git checkout: {listed.stderr.strip()}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _git(dest.parent, "clone", "-q", "--no-hardlinks", str(src), dest.name)
    # The history stays reachable from the clone's refs; the snapshot branch starts fresh from the working tree.
    _git(dest, "checkout", "-q", "--orphan", "factonio-snapshot")
    _git(dest, "rm", "-rqf", "--cached", ".")
    for child in dest.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    for rel in filter(None, listed.stdout.split("\0")):
        path = src / rel
        if not path.is_file():
            continue  # deleted-but-unstaged entries
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest / rel)
    _commit_all(dest, "snapshot")
    return dest


class TestRepoDogfoodHarness(unittest.TestCase):
    """The committed `.factonio/` harness for this repository stays valid, complete, and drift-free."""

    REQUIRED_HOOKS = ("compileall", "ruff-static", "mypy-core", "desktop-syntax", "repo-integrity", "skill-bloat")

    def _manifest(self) -> dict[str, Any]:
        path = PLUGIN_ROOT / ".factonio" / "harness.json"
        self.assertTrue(path.is_file(), "omnim-ai/factonio must commit .factonio/harness.json")
        self.assertTrue((PLUGIN_ROOT / ".factonio" / "verify.md").is_file())
        return json.loads(path.read_text(encoding="utf-8"))

    def test_manifest_shape_hooks_and_drive_wrapper(self):
        from factonio.harness import REQUIRED_SECTIONS, discover_harness

        manifest = self._manifest()
        self.assertEqual(manifest["schema_version"], 2)
        self.assertIsNone(manifest["base_commit"])
        self.assertEqual(manifest["repo"], "omnim-ai/factonio")
        hooks = {h["name"]: h for h in manifest["hooks"]}
        for name in self.REQUIRED_HOOKS:
            self.assertEqual(hooks[name]["kind"], "static_check")
            self.assertFalse(hooks[name]["optional"])
            self.assertNotIn("covers", hooks[name])
        self.assertEqual(hooks["skill-bloat"]["command"], "python3 tools/eval_skills.py bloat skills --fail-on-over-budget")
        self.assertEqual(hooks["architecture-invariants"],
                         {"name": "architecture-invariants", "kind": "architecture",
                          "command": "python3 -m unittest tests/test_architecture_invariants.py -v", "optional": False})
        cqs = {f["id"]: f for f in manifest["feature_map"]}["cli-readonly"]
        self.assertIs(cqs["read_only"], True)
        for needle in ("status --json", "harness audit . --base HEAD --json", "trail --recall --repo omnim-ai/factonio --json"):
            self.assertEqual(sum(needle in c and 'HERMES_HOME="$d"' in c and "mktemp -d" in c for c in cqs["commands"]), 1,
                             needle)
        md = (PLUGIN_ROOT / ".factonio" / "verify.md").read_text(encoding="utf-8")
        self.assertIn("schema_version 2", md)
        self.assertNotIn("(`invariant`,", md)
        self.assertIn("| `cli-readonly` | Read-only CLI queries (read-only) |", md)
        drive = "\n".join(manifest["phases"]["drive"])
        for needle in ("mktemp -d", 'ln -s "$PWD" "$d/factonio"', "env -u HERMES_DELEGATED_CHILD_CONTEXT",
                       "python3 -m unittest discover -s tests"):
            self.assertIn(needle, drive)

        info = discover_harness(PLUGIN_ROOT)
        self.assertEqual(info["mode"], "full")
        self.assertEqual(info["missing_sections"], [])
        for section in (*REQUIRED_SECTIONS, "Feature Map", "Hooks"):
            self.assertIn(section, info["sections"])

    def test_feature_map_and_surfaces_match_live_repository(self):
        from factonio.harness import _any_match, detect_repo_profile

        manifest = self._manifest()
        profile = detect_repo_profile(PLUGIN_ROOT)
        surfaces = manifest["discovered_surfaces"]
        self.assertEqual(surfaces["routes"], profile["routes"])
        self.assertEqual(surfaces["cli_commands"], profile["cli_commands"])
        for src in [*profile["route_sources"].values(), *profile["cli_sources"].values()]:
            self.assertFalse(src.startswith(("tests/", "test/", "spec/", "__tests__/")), src)
        self.assertIn("PATCH /repos/{slug}", surfaces["routes"])
        self.assertIn("harness", surfaces["cli_commands"])

        globs = [g for feat in manifest["feature_map"] for g in feat["paths"]]
        uncovered = [rel for rel in profile["source_files"] if not _any_match(globs, rel)]
        self.assertEqual(uncovered, [])
        for rel in ("plugin.yaml", "dashboard/manifest.json", "skills/verify-behavior/SKILL.md",
                    ".agents/skills/update-readme-media/SKILL.md", "GLOSSARY.md"):
            self.assertTrue(_any_match(globs, rel), rel)
        surfaces_by_id = {f["id"]: f["surface"] for f in manifest["feature_map"]}
        self.assertEqual(surfaces_by_id["dashboard-api"], "HTTP API")
        self.assertEqual(surfaces_by_id["cli"], "CLI")
        self.assertEqual(surfaces_by_id["desktop-ui"], "Desktop UI")
        self.assertEqual(surfaces_by_id["tests"], "Tests")

    @unittest.skipUnless(
        all(shutil.which(tool) for tool in ("git", "node", "uv", "uvx")),
        "running the harness hooks needs git, node, uv and uvx on PATH (provided in CI)",
    )
    def test_check_with_doctor_and_hooks_and_read_only_clean_audit(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _copy_tracked_checkout(PLUGIN_ROOT, home / "dogfood" / "factonio")
            # Doctor runs `python3 -c "import hermes_cli"`; resolve `python3` to this interpreter.
            path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
            with mock.patch.dict(os.environ, {"PATH": path}):
                chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertTrue(chk["ok"])
            self.assertEqual((chk["dead_globs"], chk["warnings"]), ([], []))
            self.assertTrue(chk["doctor"]["ok"], chk["doctor"])
            ran = {r["name"]: r["ok"] for r in chk["hook_results"]["results"]}
            for name in self.REQUIRED_HOOKS:
                self.assertTrue(ran.get(name), chk["hook_results"])

            _git(repo, "status", "--porcelain")  # refresh the stat cache before fingerprinting
            before_index = _index_fingerprint(repo)
            audit = audit_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual((audit["severity"], audit["drifted"]), ("clean", False), audit)
            self.assertEqual(audit["base_source"], "last commit touching .factonio/")
            for key in ("uncovered_changed_files", "orphaned_globs", "new_routes", "removed_routes",
                        "new_cli_commands", "removed_cli_commands", "stale_invariants", "dead_cover_globs",
                        "unresolved_sync_commits", "visual_baseline_changes"):
                self.assertEqual(audit[key], [], key)
            # The required `panel-consensus-formal` hook ran Quint and its `covers: [verification.py]` is in sync.
            self.assertTrue(ran.get("panel-consensus-formal"), chk["hook_results"])
            self.assertTrue(chk["formal_invariants"]["checked"])
            self.assertEqual(chk["formal_invariants"]["dead_cover_globs"], [])
            self.assertEqual(chk["formal_invariants"]["unresolved_sync_commits"], [])
            self.assertEqual(chk["formal_invariants"]["stale_formal_specs"], [])


def _fenced_block_after(text: str, marker: str) -> str:
    """Return the body of the first ```bash fenced block that follows ``marker``."""
    start = text.index(marker)
    open_at = text.index("```bash\n", start) + len("```bash\n")
    close_at = text.index("```", open_at)
    return "\n".join(line.strip() for line in text[open_at:close_at].splitlines())


class TestBlackboxIsolationRecipe(unittest.TestCase):
    """The verify-blackbox HERMES_HOME recipe must isolate Kanban paths even with an inherited home."""

    SENTINEL = "/sentinel-existing-home"
    PROBE = 'printf "%s\\n%s\\n%s\\n" "$HERMES_HOME" "$HERMES_KANBAN_DB" "$HERMES_KANBAN_WORKSPACES_ROOT"'

    def _recipe(self) -> str:
        text = (PLUGIN_ROOT / "skills" / "verify-behavior" / "SKILL.md").read_text(encoding="utf-8")
        return _fenced_block_after(text, "Pin an isolated Hermes home")

    def test_recipe_resolves_kanban_paths_inside_new_home(self):
        recipe = self._recipe()
        for shell in ("bash", "sh"):
            if not shutil.which(shell):
                self.fail(f"{shell} is required to execute the documented recipe")
            with self.subTest(shell=shell), isolated_hermes_home() as scratch:
                tmpdir = scratch / "tmp"
                checkout = scratch / "checkout"
                tmpdir.mkdir()
                checkout.mkdir()
                env = {
                    **os.environ,
                    "TMPDIR": str(tmpdir),
                    "HERMES_HOME": self.SENTINEL,
                    "HERMES_KANBAN_DB": f"{self.SENTINEL}/kanban.db",
                    "HERMES_KANBAN_WORKSPACES_ROOT": f"{self.SENTINEL}/kanban/workspaces",
                }
                proc = subprocess.run(
                    [shell, "-c", f"set -e\n{recipe}\n{self.PROBE}"],
                    cwd=str(checkout), env=env, capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                home, db, ws_root = proc.stdout.splitlines()
                self.assertNotEqual(home, self.SENTINEL)
                self.assertTrue(Path(home).is_dir(), home)
                self.assertTrue(Path(home).resolve().is_relative_to(tmpdir.resolve()), home)
                self.assertEqual(db, f"{home}/kanban.db")
                self.assertEqual(ws_root, f"{home}/kanban/workspaces")
                for value in (db, ws_root):
                    self.assertFalse(value.startswith(self.SENTINEL), value)


class TestCommittedHarnessCliCommands(unittest.TestCase):
    """Every committed `hermes factonio ...` Launch/Drive command must parse with the real CLI parser."""

    READ_ONLY = ("models", "list")

    def _hermes_commands(self) -> list[tuple[str, list[str]]]:
        manifest = json.loads((PLUGIN_ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        verify_md = (PLUGIN_ROOT / ".factonio" / "verify.md").read_text(encoding="utf-8")
        lines = [
            *(("harness.json", c) for phase in ("launch", "drive") for c in manifest["phases"][phase]),
            *(("verify.md", c) for marker in ("## Launch", "## Drive")
              for c in _fenced_block_after(verify_md, marker).splitlines()),
        ]
        found = []
        for source, line in lines:
            tokens = shlex.split(line)
            while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
                tokens.pop(0)
            if tokens[:2] == ["hermes", "factonio"]:
                found.append((source, tokens[2:]))
        return found

    def _cli(self):
        from factonio.commands import register_cli

        ctx = _FakeCtx()
        register_cli(ctx, PLUGIN_ROOT)
        entry = ctx.cli["factonio"]
        parser = argparse.ArgumentParser(prog="hermes factonio")
        entry["setup_fn"](parser)
        return parser, entry["handler_fn"]

    def test_every_committed_hermes_factonio_command_parses(self):
        parser, _ = self._cli()
        commands = self._hermes_commands()
        subcommands = {next((t for t in argv if not t.startswith("-")), None) for _, argv in commands}
        self.assertTrue({"harness", *self.READ_ONLY} <= subcommands, subcommands)
        for source, argv in commands:
            with self.subTest(source=source, argv=argv):
                err = io.StringIO()
                try:
                    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                        parser.parse_args(argv)
                except SystemExit as exc:
                    if exc.code not in (0, None):
                        self.fail(f"{source}: `hermes factonio {shlex.join(argv)}` exits {exc.code}: {err.getvalue()}")

    def test_read_only_drive_commands_exit_zero_with_json(self):
        parser, handler = self._cli()
        drive = [argv for source, argv in self._hermes_commands()
                 if source == "harness.json" and set(self.READ_ONLY) & set(argv)]
        self.assertEqual(len(drive), len(self.READ_ONLY), drive)
        for argv in drive:
            with self.subTest(argv=argv), isolated_hermes_home():
                out, err, code = io.StringIO(), io.StringIO(), 0
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        handler(parser.parse_args(argv))
                    except SystemExit as exc:
                        code = 0 if exc.code is None else exc.code
                self.assertEqual(code, 0, err.getvalue())
                json.loads(out.getvalue())


class TestVerificationHarnessInjection(unittest.TestCase):
    def test_harness_playbook_only_reaches_blackbox_card(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.harness import bootstrap_verify_harness
        from factonio.orchestrator import _format_harness_section, spawn_verification_pair
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            tenant = "acme-svc-h1"

            plain = spawn_verification_pair("acme/svc", tenant, pr_number=1, session_id="s")
            self.assertEqual((plain["harness_present"], plain["harness_path"]), (False, None))
            self.assertEqual(_format_harness_section(repo), "")
            with connect_closing() as conn:
                bb_plain = kb.get_task(conn, plain["verify_blackbox_task_id"])
            assert bb_plain is not None
            self.assertNotIn("Repo Verification Harness", bb_plain.body or "")

            bootstrap_verify_harness("acme/svc", hooks=[
                {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
            ])
            ver = spawn_verification_pair("acme/svc", tenant, pr_number=2, session_id="s")
            self.assertTrue(ver["harness_present"])
            self.assertEqual(ver["harness_path"], str(repo / ".factonio" / "verify.md"))
            with connect_closing() as conn:
                diff_task = kb.get_task(conn, ver["verify_diff_task_id"])
                bb_task = kb.get_task(conn, ver["verify_blackbox_task_id"])
            assert diff_task is not None and bb_task is not None
            bb_body = bb_task.body or ""
            self.assertIn("## Repo Verification Harness", bb_body)
            self.assertIn(str(repo / ".factonio" / "verify.md"), bb_body)
            self.assertIn(str(repo / ".factonio" / "harness.json"), bb_body)
            self.assertIn("Launch -> Doctor -> Drive -> Evidence -> Cleanup", bb_body)
            self.assertIn("`pixels` (visual_diff, optional)", bb_body)
            self.assertIn("NEVER run `git diff`", bb_body)
            self.assertNotIn(".factonio", diff_task.body or "")
            self.assertNotIn("Repo Verification Harness", diff_task.body or "")


class TestImplementationVerificationContract(unittest.TestCase):
    """Implementation cards get the holdout-free `## Repo Verification Contract`; Diff Check gets neither section."""

    def _task(self, task_id: str):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            task = kb.get_task(conn, task_id)
        assert task is not None
        return task

    @staticmethod
    def _formal_repo(home: Path) -> Path:
        from factonio.harness import bootstrap_verify_harness
        from factonio.repos import add_repo

        repo = _make_repo(home)
        add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
        _write(repo, ".factonio/formal/model.qnt", "module model {}\n")
        _write(repo, ".factonio/formal/extra.tla", "---- MODULE extra ----\n====\n")
        _write(repo, ".factonio/formal/notes.txt", "not a model\n")
        _write(repo, ".factonio/formal/trace.json", json.dumps({"spec_path": ".factonio/formal/model.qnt"}))
        bootstrap_verify_harness("acme/svc", hooks=[
            {"name": "unit", "kind": "static_check", "command": "true", "optional": False},
            {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
            {"name": "consensus-formal", "kind": "formal_spec", "command": "true", "optional": False,
             "covers": ["svc/*.py", "api/server.py"], "sync_commit": "a" * 40, "bounds": "<= 3 lanes",
             "mutation_proof": {"command": "false", "verified_commit": "a" * 40,
                                "verified_at": "2026-11-29T00:00:00Z", "exit_code": 1},
             "trace_config": ".factonio/formal/trace.json"},
        ])
        return repo

    def test_contract_reaches_implementation_cards_only_when_harness_present(self):
        from factonio.orchestrator import spawn_implementation_card, spawn_verification_pair, start_workstream
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            bare = home / "bare"
            bare.mkdir()
            (bare / ".git").mkdir()
            add_repo("acme/bare", local_path=str(bare), clone=False, inspect_remote=False)
            plain = spawn_implementation_card("acme/bare", "acme-bare-c1", "Unit", "Do it.", session_id="s")
            self.assertEqual((plain["harness_present"], plain["harness_path"]), (False, None))
            self.assertNotIn("Repo Verification Contract", self._task(plain["task_id"]).body or "")
            quick = start_workstream("acme/bare", "Fix typo", kind="quick", session_id="s")
            self.assertNotIn("Repo Verification Contract", self._task(quick["task_id"]).body or "")

            repo = self._formal_repo(home)
            impl = spawn_implementation_card("acme/svc", "acme-svc-c1", "Unit", "Do it.", session_id="s")
            self.assertTrue(impl["harness_present"])
            self.assertEqual(impl["harness_path"], str(repo / ".factonio" / "verify.md"))
            body = self._task(impl["task_id"]).body or ""
            contract = body[body.index("## Repo Verification Contract"):body.index("## Information Barrier")]
            for needle in (
                str(repo / ".factonio" / "verify.md"), str(repo / ".factonio" / "harness.json"),
                "`unit` (static_check, required)", "`pixels` (visual_diff, optional)",
                "`consensus-formal` (formal_spec, required)",
                "- Formal spec `consensus-formal` covers `svc/*.py`, `api/server.py`; model "
                "`.factonio/formal/model.qnt`; trace config `.factonio/formal/trace.json`",
                "- Formal models: `.factonio/formal/extra.tla`",
                "hermes factonio harness check . --run-doctor --run-hooks --run-cqs --json",
                "hermes factonio harness audit . --json",
            ):
                self.assertIn(needle, contract)
            self.assertNotIn("notes.txt", contract)
            self.assertNotIn("holdout", contract.lower())
            self.assertNotIn("Repo Verification Harness", body)

            direct = start_workstream("acme/svc", "Fix the CLI", skip_define=True, session_id="s")
            direct_body = self._task(direct["task_id"]).body or ""
            self.assertIn("## Repo Verification Contract", direct_body)
            self.assertIsNone(direct["acceptance_path"])
            defined = start_workstream("acme/svc", "Add a feature", kind="feature", session_id="s")
            self.assertNotIn("Repo Verification Contract", self._task(defined["task_id"]).body or "")

            ver = spawn_verification_pair("acme/svc", "acme-svc-c1", pr_number=4, session_id="s")
            diff_body = self._task(ver["verify_diff_task_id"]).body or ""
            self.assertNotIn("Repo Verification Contract", diff_body)
            self.assertNotIn("Repo Verification Harness", diff_body)
            self.assertNotIn("Repo Verification Contract", self._task(ver["verify_blackbox_task_id"]).body or "")

    def test_contract_trail_evidence_records_harness_presence(self):
        from factonio.orchestrator import spawn_implementation_card
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            self._formal_repo(home)
            impl = spawn_implementation_card("acme/svc", "acme-svc-c2", "Unit", "Do it.", session_id="s")
            rows = [r for r in query_decisions(tenant="acme-svc-c2") if r["decision"] == "spawn_implement"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["card_id"], impl["task_id"])
            self.assertIs(rows[0]["evidence"]["harness_present"], True)

    def test_render_drops_holdout_and_malformed_values_fail_closed(self):
        from factonio.orchestrator import _render_impl_verification_contract

        info = {
            "present": True,
            "verify_md": "/r/.factonio/verify.md",
            "harness_json": "/r/.factonio/harness.json",
            "hooks": [
                {"name": "ok", "kind": "static_check"},
                {"name": "holdout-runner", "kind": "custom"},
                {"name": "x`y", "kind": "custom"},
                {"name": "multi\nline", "kind": "custom"},
                {"name": 7, "kind": "custom"},
                {"name": "zw\u200bholdout", "kind": "custom"},
                "not-a-hook",
            ],
        }
        entries = [
            ("f1", ["holdout/**", "src/*.py"], "../holdout/trace.json", "holdout/spec.qnt"),
            ("holdout-formal", ["a.py"], None, None),
            ("f2", ["runs/t/hold out/x"], None, None),
        ]
        out = _render_impl_verification_contract(info, entries, [".factonio/formal/holdout.qnt", ".factonio/formal/m.qnt"])
        self.assertIn("## Repo Verification Contract", out)
        self.assertIn("`ok` (static_check, required)", out)
        self.assertIn("- Formal spec `f1` covers `src/*.py`\n", out)
        self.assertIn("- Formal models: `.factonio/formal/m.qnt`", out)
        self.assertNotIn("holdout", out.lower())
        self.assertNotIn("x`y", out)
        self.assertNotIn("multi", out)
        self.assertNotIn("f2", out)
        self.assertEqual(_render_impl_verification_contract({**info, "present": False}, [], []), "")
        self.assertEqual(_render_impl_verification_contract({**info, "verify_md": "/runs/t/holdout/verify.md"}, [], []), "")

    def test_formal_discovery_is_contained_and_read_only(self):
        from factonio.orchestrator import _discover_formal_contract_paths, _format_impl_verification_contract

        with isolated_hermes_home() as home:
            root = home / "repo"
            outside = home / "outside"
            outside.mkdir()
            (outside / "trace.json").write_text(json.dumps({"spec_path": "leak.qnt"}), encoding="utf-8")
            (outside / "secret.qnt").write_text("module s {}\n", encoding="utf-8")
            fdir = root / ".factonio" / "formal"
            fdir.mkdir(parents=True)
            (fdir / "real.qnt").write_text("module r {}\n", encoding="utf-8")
            (fdir / "link.qnt").symlink_to(outside / "secret.qnt")
            (fdir / "trace_link.json").symlink_to(outside / "trace.json")
            (fdir / "big.json").write_text(json.dumps({"spec_path": "x" * 70000}), encoding="utf-8")
            (fdir / "bad.json").write_text("{not json", encoding="utf-8")
            hooks = [
                {"name": "a", "kind": "formal_spec", "covers": ["x.py"], "trace_config": ".factonio/formal/trace_link.json"},
                {"name": "b", "kind": "formal_spec", "covers": "x.py", "trace_config": "../outside/trace.json"},
                {"name": "c", "kind": "formal_spec", "covers": ["y.py"], "trace_config": ".factonio/formal/big.json"},
                {"name": "d", "kind": "formal_spec", "covers": ["z.py"], "trace_config": ".factonio/formal/bad.json"},
                {"name": "e", "kind": "static_check", "covers": ["w.py"]},
            ]
            before = sorted(p.name for p in fdir.iterdir())
            entries, extra = _discover_formal_contract_paths(root, hooks)
            self.assertEqual(entries, [
                ("a", ["x.py"], ".factonio/formal/trace_link.json", None),
                ("b", [], "../outside/trace.json", None),
                ("c", ["y.py"], ".factonio/formal/big.json", None),
                ("d", ["z.py"], ".factonio/formal/bad.json", None),
            ])
            self.assertEqual(extra, [".factonio/formal/real.qnt"])
            self.assertEqual(sorted(p.name for p in fdir.iterdir()), before)

            linked = home / "linked"
            (linked / ".factonio").mkdir(parents=True)
            (linked / ".factonio" / "formal").symlink_to(fdir)
            self.assertEqual(_discover_formal_contract_paths(linked, [])[1], [])
            self.assertEqual(_format_impl_verification_contract(home / "missing"), "")
            with mock.patch("factonio.orchestrator.discover_harness", side_effect=OSError("boom")):
                self.assertEqual(_format_impl_verification_contract(root), "")

    def _add_hooks(self, repo: Path, *hooks: dict[str, Any]) -> None:
        """Append raw hooks to the manifest; `ensure_ascii` writes lone surrogates as JSON ``\\ud800`` escapes."""
        path = repo / ".factonio" / "harness.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["hooks"].extend(hooks)
        path.write_text(json.dumps(manifest, ensure_ascii=True), encoding="utf-8")

    def _contract(self, task_id: str) -> str:
        body = self._task(task_id).body or ""
        start = body.index("## Repo Verification Contract")
        end = body.index("trace replay all pass.", start)
        return body[start:end]

    def test_contract_token_rejects_every_unicode_control_format_and_separator_class(self):
        from factonio.orchestrator import _contract_relpath, _contract_token

        for bad in ("a\ud800", "a\udfff", "a\u2066b\u2069", "a\u202eb", "a\u00adb", "a\ue000", "a\U000e0001",
                    "a\u0378", "a\u2028b", "a\u2029b", "a\x00b", "a\x85", "a`b", "\ufeffa", " ", ""):
            with self.subTest(value=ascii(bad)):
                self.assertIsNone(_contract_token(bad))
        for good in ("unit", "svc/*.py", "héllo wörld", "模型", "a-b_c.d"):
            self.assertEqual(_contract_token(good), good)
        for bad in ("../../etc/passwd", "/etc/shadow", "a/../b", "./a", "a//b", "a/", "a\\b", "..", "C:\\x"):
            with self.subTest(path=bad):
                self.assertIsNone(_contract_relpath(bad))
        self.assertEqual(_contract_relpath(".factonio/formal/model.qnt"), ".factonio/formal/model.qnt")

    def test_surrogate_and_bidi_hook_names_drop_cleanly_on_impl_and_quick_cards(self):
        from factonio.orchestrator import spawn_implementation_card, start_workstream

        with isolated_hermes_home() as home:
            repo = self._formal_repo(home)
            self._add_hooks(
                repo,
                {"name": "sur\ud800rogate", "kind": "static_check", "command": "true"},
                {"name": "bidi\u2066evil\u2069", "kind": "static_check", "command": "true"},
                {"name": "kind-bad", "kind": "custom\udfff", "command": "true"},
                {"name": "f-sur", "kind": "formal_spec", "command": "true", "covers": ["s\ud800.py", "ok.py"],
                 "trace_config": ".factonio/formal/\ud800.json"},
                {"name": "f-bidi", "kind": "formal_spec", "command": "true", "covers": ["b.py"],
                 "trace_config": ".factonio/formal/\u202etrace.json"},
            )
            impl = spawn_implementation_card("acme/svc", "acme-svc-u1", "Unit", "Do it.", session_id="s")
            self.assertEqual(impl["harness_path"], str(repo / ".factonio" / "verify.md"))
            quick = start_workstream("acme/svc", "Fix typo", kind="quick", session_id="s")
            for task_id in (impl["task_id"], quick["task_id"]):
                contract = self._contract(task_id)
                self.assertIn("`unit` (static_check, required)", contract)
                self.assertIn("- Formal spec `f-sur` covers `ok.py`\n", contract)
                self.assertIn("- Formal spec `f-bidi` covers `b.py`\n", contract)
                self.assertIn("; trace config `.factonio/formal/trace.json`", contract)
                for needle in ("rogate", "bidi\u2066", "evil", "kind-bad", "\u2066", "\u202e"):
                    self.assertNotIn(needle, contract)
                self.assertFalse(any(0xD800 <= ord(ch) <= 0xDFFF for ch in contract))

    def test_nul_and_surrogate_trace_config_drop_only_that_trace(self):
        from factonio.orchestrator import _discover_formal_contract_paths, spawn_implementation_card

        with isolated_hermes_home() as home:
            repo = self._formal_repo(home)
            nul = {"name": "f-nul", "kind": "formal_spec", "command": "true", "covers": ["n.py"],
                   "trace_config": ".factonio/formal/trace.json\x00x"}
            sur = {"name": "f-sur", "kind": "formal_spec", "command": "true", "covers": ["s.py"],
                   "trace_config": ".factonio/formal/\ud800.json"}
            entries, _ = _discover_formal_contract_paths(repo, [nul, sur])
            self.assertEqual([e[3] for e in entries], [None, None])
            self._add_hooks(repo, nul, sur)
            impl = spawn_implementation_card("acme/svc", "acme-svc-u2", "Unit", "Do it.", session_id="s")
            self.assertEqual((impl["harness_present"], impl["harness_path"]),
                             (True, str(repo / ".factonio" / "verify.md")))
            contract = self._contract(impl["task_id"])
            for needle in (
                str(repo / ".factonio" / "verify.md"), str(repo / ".factonio" / "harness.json"),
                "`unit` (static_check, required)", "`f-nul` (formal_spec, required)",
                "- Formal spec `consensus-formal` covers `svc/*.py`, `api/server.py`; model "
                "`.factonio/formal/model.qnt`; trace config `.factonio/formal/trace.json`",
                "- Formal spec `f-nul` covers `n.py`\n", "- Formal spec `f-sur` covers `s.py`\n",
            ):
                self.assertIn(needle, contract)
            self.assertNotIn("\x00", contract)

    def test_escaping_or_absolute_trace_spec_path_is_omitted(self):
        from factonio.orchestrator import _discover_formal_contract_paths, spawn_implementation_card

        with isolated_hermes_home() as home:
            repo = self._formal_repo(home)
            hooks = []
            for i, spec in enumerate(("../../etc/passwd", "/etc/shadow", ".factonio/../../x.qnt", "a\\b.qnt")):
                _write(repo, f".factonio/formal/evil{i}.json", json.dumps({"spec_path": spec}))
                hooks.append({"name": f"evil{i}", "kind": "formal_spec", "command": "true", "covers": ["e.py"],
                              "trace_config": f".factonio/formal/evil{i}.json"})
            hooks.append({"name": "abs-trace", "kind": "formal_spec", "command": "true", "covers": ["e.py"],
                          "trace_config": str(repo / ".factonio" / "formal" / "trace.json")})
            entries, _ = _discover_formal_contract_paths(repo, hooks)
            self.assertEqual([e[3] for e in entries], [None] * 5)
            self._add_hooks(repo, *hooks)
            contract = self._contract(
                spawn_implementation_card("acme/svc", "acme-svc-u3", "Unit", "Do it.", session_id="s")["task_id"]
            )
            for i in range(4):
                self.assertIn(f"- Formal spec `evil{i}` covers `e.py`; trace config `.factonio/formal/evil{i}.json`\n",
                              contract)
            self.assertIn("- Formal spec `abs-trace` covers `e.py`\n", contract)
            for needle in ("passwd", "shadow", "x.qnt", "a\\b"):
                self.assertNotIn(needle, contract)


_BB_VALID_HOOKS: list[dict[str, Any]] = [
    {"name": "unit", "kind": "static_check", "command": "true"},
    {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
    {"name": "no-kind", "command": "true"},
    {"name": "none-kind", "kind": None, "command": "true"},
    {"name": "holdout-runner", "kind": "custom", "command": "true"},
]
_BB_DECLARED_LINE = (
    "- Declared hooks: `unit` (static_check, required), `pixels` (visual_diff, optional), "
    "`no-kind` (custom, required), `none-kind` (custom, required), `holdout-runner` (custom, required)\n"
)
_BAD_TOKENS: list[Any] = [
    "sur\ud800rogate", "lo\udfffw", "bidi\u2066evil\u2069", "rtl\u202eevil", "zw\u200bsp", "\ufeffbom",
    "new\nline", "nul\x00byte", "nel\x85c1", "ls\u2028sep", "ps\u2029sep", "bt`inject", "", "   ",
    "o" * 1025, 123, 0, False, True, [], {}, ["x"], {"a": 1},
]


def _bad_hooks() -> list[dict[str, Any]]:
    hooks = [{"name": bad, "kind": "static_check", "command": "true"} for bad in _BAD_TOKENS]
    hooks += [{"name": f"badkind{i}", "kind": bad, "command": "true"} for i, bad in enumerate(_BAD_TOKENS)]
    return hooks


def _set_manifest_hooks(repo: Path, hooks: list[dict[str, Any]]) -> None:
    """Replace the manifest hooks; `ensure_ascii` writes lone surrogates as JSON ``\\ud800`` escapes."""
    path = repo / ".factonio" / "harness.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["hooks"] = hooks
    path.write_text(json.dumps(manifest, ensure_ascii=True), encoding="utf-8")


def _task_body(task_id: str) -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        task = kb.get_task(conn, task_id)
    assert task is not None
    return task.body or ""


def _assert_inline_clean(case: unittest.TestCase, text: str) -> None:
    case.assertFalse(any(0xD800 <= ord(ch) <= 0xDFFF for ch in text))
    for needle in ("rogate", "evil", "zw\u200b", "\ufeff", "bom", "new\nline", "\x00", "\x85", "\u2028", "\u2029",
                   "inject", "o" * 1025, "`123`", "`0`", "`False`", "`True`", "`[]`", "`{}`", "badkind"):
        case.assertNotIn(needle, text)


class TestBlackboxHarnessHookSanitization(unittest.TestCase):
    """Black-Box `## Repo Verification Harness` hook metadata is inline-safe and fail-closed in every mode."""

    TWO_VENDORS = ["anthropic/claude-opus-4-6", "openai/gpt-5"]

    def _repo(self, home: Path, hooks: list[dict[str, Any]]) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness
        from factonio.repos import add_repo

        repo = _make_repo(home)
        add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
        bootstrap_verify_harness("acme/svc", hooks=[{"name": "unit", "kind": "static_check", "command": "true"}])
        _set_manifest_hooks(repo, hooks)
        _git(repo, "checkout", "-q", "-b", "feat/x")
        return repo, _commit_all(repo, "harness")

    def _spawn_all_modes(self, sha: str) -> list[tuple[str, dict[str, Any]]]:
        from factonio.orchestrator import spawn_verification_pair

        local = {"branch": "feat/x", "base_branch": "main", "head_sha": sha}
        high = {"rigor": "high", "panel_models": self.TWO_VENDORS}
        return [
            ("standard-pr", spawn_verification_pair("acme/svc", "acme-svc-bb1", 1, session_id="s")),
            ("standard-local", spawn_verification_pair("acme/svc", "acme-svc-bb2", session_id="s", **local)),
            ("high-pr", spawn_verification_pair("acme/svc", "acme-svc-bb3", 2, session_id="s", **high)),
            ("high-local", spawn_verification_pair("acme/svc", "acme-svc-bb4", session_id="s", **local, **high)),
        ]

    @staticmethod
    def _lanes(res: dict[str, Any]) -> list[tuple[str, str]]:
        lanes = (res.get("panel") or {}).get("lanes") or [res]
        return [(lane["verify_diff_task_id"], lane["verify_blackbox_task_id"]) for lane in lanes]

    def test_malformed_hooks_drop_and_valid_siblings_keep_exact_format_in_all_modes(self):
        from factonio.orchestrator import _format_harness_section

        with isolated_hermes_home() as home:
            repo, sha = self._repo(home, [*_BB_VALID_HOOKS[:2], *_bad_hooks(), *_BB_VALID_HOOKS[2:]])
            section = _format_harness_section(repo)
            self.assertIn(_BB_DECLARED_LINE, section)
            _assert_inline_clean(self, section)
            for mode, res in self._spawn_all_modes(sha):
                lanes = self._lanes(res)
                self.assertEqual(len(lanes), 2 if mode.startswith("high") else 1, mode)
                for diff_id, bb_id in lanes:
                    with self.subTest(mode=mode, card=bb_id):
                        bb_body, diff_body = _task_body(bb_id), _task_body(diff_id)
                        self.assertIn("## Repo Verification Harness", bb_body)
                        self.assertIn(_BB_DECLARED_LINE, bb_body)
                        self.assertEqual(bb_body.count("- Declared hooks:"), 1)
                        _assert_inline_clean(self, bb_body)
                        self.assertNotIn("Repo Verification Harness", diff_body)
                        self.assertNotIn(".factonio", diff_body)

    def test_all_malformed_hooks_keep_section_but_omit_declared_hooks_in_all_modes(self):
        from factonio.orchestrator import _format_harness_section

        with isolated_hermes_home() as home:
            repo, sha = self._repo(home, _bad_hooks())
            section = _format_harness_section(repo)
            self.assertIn("## Repo Verification Harness", section)
            self.assertNotIn("- Declared hooks:", section)
            for mode, res in self._spawn_all_modes(sha):
                self.assertTrue(res["harness_present"], mode)
                for _diff_id, bb_id in self._lanes(res):
                    with self.subTest(mode=mode, card=bb_id):
                        bb_body = _task_body(bb_id)
                        self.assertIn("## Repo Verification Harness", bb_body)
                        self.assertIn(str(repo / ".factonio" / "verify.md"), bb_body)
                        self.assertNotIn("- Declared hooks:", bb_body)
                        _assert_inline_clean(self, bb_body)

    def test_harness_section_validates_paths_and_skips_non_dict_hooks(self):
        from factonio.orchestrator import _format_harness_section

        info = {"present": True, "verify_md": "/r/holdout/.factonio/verify.md", "harness_json": "/r/.factonio/h.json",
                "hooks": ["not-a-hook", 7, None, ["x"], {"name": "ok", "kind": "custom"}]}
        with mock.patch("factonio.orchestrator.discover_harness", return_value=info):
            section = _format_harness_section("/r")
            self.assertIn("- Playbook: `/r/holdout/.factonio/verify.md` (`.factonio/verify.md`)\n", section)
            self.assertIn("- Manifest: `/r/.factonio/h.json` (`.factonio/harness.json`)\n", section)
            self.assertIn("- Declared hooks: `ok` (custom, required)\n", section)
        for bad in ("/r/a`b/h.json", "/r/\ud800/h.json", "/r/\u202e/h.json", 5, ""):
            with self.subTest(manifest=ascii(bad)), mock.patch(
                "factonio.orchestrator.discover_harness", return_value={**info, "harness_json": bad}
            ):
                section = _format_harness_section("/r")
                self.assertIn("## Repo Verification Harness", section)
                self.assertNotIn("- Manifest:", section)
            with self.subTest(playbook=ascii(bad)), mock.patch(
                "factonio.orchestrator.discover_harness", return_value={**info, "verify_md": bad}
            ):
                self.assertEqual(_format_harness_section("/r"), "")

    def test_hooks_line_token_classes_and_holdout_policy(self):
        from factonio.orchestrator import _contract_hooks_line, _safe_inline_token

        for bad in _BAD_TOKENS:
            with self.subTest(value=ascii(bad)):
                self.assertIsNone(_safe_inline_token(bad))
        self.assertEqual(_safe_inline_token("o" * 1024), "o" * 1024)
        self.assertEqual(_safe_inline_token("holdout/x"), "holdout/x")
        hooks: list[Any] = ["str", 1, None, {"name": "holdout-a"}, {"name": "b", "kind": None}]
        self.assertEqual(_contract_hooks_line(hooks), "- Declared hooks: `b` (custom, required)")
        self.assertEqual(_contract_hooks_line(hooks, forbid_holdout=False),
                         "- Declared hooks: `holdout-a` (custom, required), `b` (custom, required)")
        self.assertIsNone(_contract_hooks_line(_bad_hooks(), forbid_holdout=False))
        self.assertIsNone(_contract_hooks_line([]))


class TestNonStringFormalSpecNames(unittest.TestCase):
    """A schema-invalid non-string `formal_spec` name is never coerced into a rendered name."""

    _NAMES: list[Any] = [123, True, ["x"], {"a": 1}, None]

    def _repo(self, home: Path) -> Path:
        repo = TestImplementationVerificationContract._formal_repo(home)
        _write(repo, ".factonio/formal/trace2.json", json.dumps({"spec_path": ".factonio/formal/extra.tla"}))
        return repo

    def _hooks(self) -> list[dict[str, Any]]:
        return [{"name": n, "kind": "formal_spec", "command": "true", "covers": ["src/*.py"],
                 "trace_config": ".factonio/formal/trace2.json"} for n in self._NAMES]

    def test_discovery_rejects_non_string_names_without_masking_models(self):
        from factonio.orchestrator import _discover_formal_contract_paths

        with isolated_hermes_home() as home:
            repo = self._repo(home)
            entries, extra = _discover_formal_contract_paths(repo, self._hooks())
            self.assertEqual([e[0] for e in entries], [""] * len(self._NAMES))
            self.assertEqual({e[3] for e in entries}, {".factonio/formal/extra.tla"})
            self.assertEqual(extra, [".factonio/formal/extra.tla", ".factonio/formal/model.qnt"])
            named = [{"name": "real", "kind": "formal_spec", "covers": ["a.py"],
                      "trace_config": ".factonio/formal/trace2.json"}, *self._hooks()]
            self.assertEqual(_discover_formal_contract_paths(repo, named)[1], [".factonio/formal/model.qnt"])

    def test_impl_and_quick_cards_never_render_coerced_formal_names(self):
        from factonio.orchestrator import spawn_implementation_card, start_workstream

        with isolated_hermes_home() as home:
            repo = self._repo(home)
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"].extend(self._hooks())
            path.write_text(json.dumps(manifest), encoding="utf-8")
            impl = spawn_implementation_card("acme/svc", "acme-svc-fn1", "Unit", "Do it.", session_id="s")
            quick = start_workstream("acme/svc", "Fix typo", kind="quick", session_id="s")
            direct = start_workstream("acme/svc", "Fix the CLI", skip_define=True, session_id="s")
            for task_id in (impl["task_id"], quick["task_id"], direct["task_id"]):
                body = _task_body(task_id)
                contract = body[body.index("## Repo Verification Contract"):body.index("trace replay all pass.")]
                self.assertIn("- Formal spec `consensus-formal` covers `svc/*.py`, `api/server.py`", contract)
                self.assertIn("- Formal models: `.factonio/formal/extra.tla`\n", contract)
                self.assertEqual(contract.count("- Formal spec "), 1)
                for needle in ("`123`", "`True`", "['x']", "{'a': 1}", "`None`", "src/*.py"):
                    self.assertNotIn(needle, contract)


_UNRAN_PROOF = {"ran": False, "ok": None, "doctor": None, "hooks": None, "mutation_proofs": None,
                "sensitivity_proofs": None, "evidence_survived": None, "errors": []}


@contextlib.contextmanager
def _scratch_tempdir(home: Path):
    """Route tempfile.mkdtemp into a private dir so proof temp roots can be counted exactly."""
    scratch = home / "proof-tmp"
    scratch.mkdir()
    with mock.patch.object(tempfile, "tempdir", str(scratch)):
        yield scratch


class TestHarnessProof(unittest.TestCase):
    def test_prove_false_reports_unran_proof_and_keeps_fields(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            dry = harness.bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual(dry["proof"], _UNRAN_PROOF)
            self.assertIn("verify_md_content", dry)
            res = harness.bootstrap_verify_harness(str(repo))
            self.assertEqual(res["proof"], _UNRAN_PROOF)
            for key in ("ok", "written", "refused", "existing", "would_overwrite", "overwritten", "preserved_hooks",
                        "manifest", "profile", "trail_decision_id"):
                self.assertIn(key, res)
            self.assertTrue(res["ok"] and res["written"])
            refused = harness.bootstrap_verify_harness(str(repo))
            self.assertTrue(refused["refused"])
            self.assertEqual(refused["proof"], _UNRAN_PROOF)

    def test_prove_success_writes_harness_and_cleans_proof_root(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = _make_repo(home)
            hooks = [{"name": "inv", "kind": "static_check", "command": "true"},
                     {"name": "soft", "kind": "visual_diff", "command": "exit 4", "optional": True}]
            res = harness.bootstrap_verify_harness(str(repo), hooks=hooks, prove=True, tenant="t-p", card_id="c1")
            self.assertTrue(res["ok"], res.get("error"))
            self.assertTrue(res["written"])
            proof = res["proof"]
            self.assertEqual((proof["ran"], proof["ok"], proof["evidence_survived"], proof["errors"]),
                             (True, True, True, []))
            self.assertTrue(proof["doctor"]["ok"])
            self.assertGreaterEqual(proof["doctor"]["ran"], 1)
            # The proof runs required hooks only: the optional (failing) `soft` hook never runs.
            self.assertEqual((proof["hooks"]["ran"], proof["hooks"]["failed_required"]), (1, []))
            self.assertEqual([r["name"] for r in proof["hooks"]["results"]], ["inv"])
            self.assertTrue((repo / ".factonio" / "harness.json").is_file())
            self.assertEqual(list(scratch.iterdir()), [])
            rows = query_decisions(phase="harness")
            self.assertEqual([r["result"] for r in rows], ["written"])
            self.assertTrue(rows[0]["evidence"]["proof"]["ok"])

    def test_prove_failure_on_fresh_repo_leaves_nothing_behind(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = _make_repo(home)
            res = harness.bootstrap_verify_harness(
                str(repo), hooks=[{"name": "gate", "kind": "static_check", "command": "exit 3"}], prove=True
            )
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertTrue(res["rolled_back"])
            self.assertIn("Harness proof failed", res["error"])
            self.assertEqual((res["proof"]["ran"], res["proof"]["ok"]), (True, False))
            self.assertEqual(res["proof"]["hooks"]["failed_required"], ["gate"])
            self.assertTrue(res["proof"]["evidence_survived"])
            self.assertTrue(any("'gate'" in e for e in res["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
            self.assertEqual(list(scratch.iterdir()), [])
            rows = query_decisions(phase="harness")
            self.assertEqual([r["result"] for r in rows], ["proof_failed"])
            self.assertEqual(rows[0]["evidence"]["proof"]["failed_required_hooks"], ["gate"])

    def test_prove_failure_restores_existing_harness_bytes(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            harness.bootstrap_verify_harness(str(repo), hooks=[{"name": "gate", "kind": "static_check", "command": "exit 1"}])
            (repo / ".factonio" / "notes.txt").write_text("keep\n", encoding="utf-8")
            before = {n: (repo / ".factonio" / n).read_bytes() for n in ("verify.md", "harness.json")}
            res = harness.bootstrap_verify_harness(str(repo), force=True, prove=True)
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertFalse(res["overwritten"])
            self.assertTrue(res["preserved_hooks"])
            for name, data in before.items():
                self.assertEqual((repo / ".factonio" / name).read_bytes(), data, name)
            self.assertEqual(sorted(p.name for p in (repo / ".factonio").iterdir()),
                             ["harness.json", "notes.txt", "verify.md"])

    def test_prove_failure_on_doctor_or_evidence_probe(self):
        from factonio import harness

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = _make_repo(home)
            real_phases = harness._phases_for

            def broken_doctor(profile):
                phases = real_phases(profile)
                phases["doctor"] = [*phases["doctor"], "exit 9"]
                return phases

            with mock.patch.object(harness, "_phases_for", side_effect=broken_doctor):
                doc = harness.bootstrap_verify_harness(str(repo), prove=True)
            self.assertFalse(doc["ok"])
            self.assertFalse(doc["proof"]["doctor"]["ok"])
            self.assertTrue(any("exit 9" in e for e in doc["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())

            real_rmtree = shutil.rmtree

            def cleanup_destroys_evidence(path, *a, **kw):
                path = Path(path)
                if path.name == "work":
                    real_rmtree(path.parent / "evidence")
                return real_rmtree(path, *a, **kw)

            with mock.patch.object(harness.shutil, "rmtree", side_effect=cleanup_destroys_evidence):
                ev = harness.bootstrap_verify_harness(str(repo), prove=True)
            self.assertFalse(ev["ok"])
            self.assertFalse(ev["written"])
            self.assertIs(ev["proof"]["evidence_survived"], False)
            self.assertTrue(any("did not survive" in e for e in ev["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(list(scratch.iterdir()), [])

    def test_prove_dry_run_never_writes_or_logs(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            ok = harness.bootstrap_verify_harness(str(repo), dry_run=True, prove=True)
            self.assertTrue(ok["ok"] and ok["proof"]["ok"])
            bad = harness.bootstrap_verify_harness(
                str(repo), dry_run=True, prove=True, hooks=[{"name": "g", "kind": "custom", "command": "false"}]
            )
            self.assertFalse(bad["ok"])
            self.assertFalse(bad["written"])
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(query_decisions(phase="harness"), [])

    def test_cli_and_tool_prove(self):
        from factonio import harness
        from factonio.agent_tools import register_tools

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            run = TestSurfaces()._cli()
            code, out, _ = run("harness", "init", str(repo), "--prove", "--json")
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertTrue(payload["proof"]["ok"] and payload["written"])

            harness.bootstrap_verify_harness(
                str(repo), force=True, hooks=[{"name": "gate", "kind": "static_check", "command": "exit 2"}]
            )
            before = (repo / ".factonio" / "harness.json").read_bytes()
            code, out, _ = run("harness", "init", str(repo), "--force", "--prove")
            self.assertEqual(code, 1)
            self.assertIn("Proof FAILED", out)
            self.assertIn("'gate'", out)
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)

            ctx = _FakeCtx()
            register_tools(ctx)
            tool = ctx.tools["factonio_bootstrap_verify"]
            self.assertEqual(tool["schema"]["parameters"]["properties"]["prove"]["type"], "boolean")
            res = json.loads(tool["handler"]({"repo": str(repo), "force": True, "prove": True}))
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertEqual(res["proof"]["hooks"]["failed_required"], ["gate"])
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)


class TestGateLoosening(unittest.TestCase):
    HOOKS = [
        {"name": "lint", "kind": "static_check", "command": "true"},
        {"name": "types", "kind": "static_check", "command": "true"},
        {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
    ]

    def _repo_with_committed_harness(self, home: Path) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
        return repo, _commit_all(repo, "add harness")

    @staticmethod
    def _loosen(repo: Path) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "lint"]
        for h in manifest["hooks"]:
            if h["name"] == "types":
                h["optional"] = True
        manifest["phases"]["doctor"] = [c for c in manifest["phases"]["doctor"] if c != "git --version"]
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_clean_and_loosened_against_head_is_read_only(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, head = self._repo_with_committed_harness(home)
            clean = detect_harness_gate_loosening(repo)
            self.assertEqual((clean["checked"], clean["loosened"], clean["base_commit"]), (True, False, head))
            self.assertEqual(clean["baseline_source"], "harness.json")
            self.assertEqual(clean["findings"], [])

            self._loosen(repo)
            before_status = _git(repo, "status", "--porcelain")
            before_index = _index_fingerprint(repo)
            res = detect_harness_gate_loosening(repo)
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)
            self.assertEqual(set(res), {"checked", "loosened", "base_ref", "base_commit", "baseline_source",
                                        "removed_required_hooks", "downgraded_hooks", "removed_doctor_commands",
                                        "loosened_visual_hooks", "loosened_formal_hooks", "loosened_code_health_hooks",
                                        "loosened_mutation_hooks", "removed_sensitivity_probes",
                                        "visual_baseline_changes", "findings"})
            self.assertTrue(res["checked"] and res["loosened"])
            self.assertEqual(res["removed_required_hooks"], ["lint"])
            self.assertEqual(res["downgraded_hooks"], ["types"])
            self.assertEqual(res["removed_doctor_commands"], ["git --version"])
            self.assertEqual(len(res["findings"]), 3)

    def test_optional_hook_removal_and_added_gates_are_not_loosening(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, _ = self._repo_with_committed_harness(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "pixels"]
            manifest["hooks"].append({"name": "extra", "kind": "custom", "command": "true", "optional": False})
            manifest["phases"]["doctor"].append("uname")
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            res = detect_harness_gate_loosening(repo)
            self.assertTrue(res["checked"])
            self.assertFalse(res["loosened"], res["findings"])

    def test_check_and_audit_fail_closed_when_loosened(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = self._repo_with_committed_harness(home)
            ok = check_harness(str(repo))
            self.assertTrue(ok["ok"], ok["errors"])
            self.assertFalse(ok["gate_loosening"]["loosened"])
            audit_ok = audit_harness(str(repo))
            self.assertEqual((audit_ok["severity"], audit_ok["drifted"]), ("clean", False))
            self.assertTrue(audit_ok["gate_loosening"]["checked"])
            self.assertEqual(audit_ok["drift_classification"]["classification"], "clean")

            self._loosen(repo)
            chk = check_harness(str(repo))
            self.assertEqual((chk["ok"], chk["valid"]), (False, False))
            self.assertTrue(chk["gate_loosening"]["loosened"])
            for needle in ("'lint'", "'types'", "git --version"):
                self.assertTrue(any(needle in e and "Gate loosening" in e for e in chk["errors"]), needle)

            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
            self.assertEqual(audit["gate_loosening"]["removed_required_hooks"], ["lint"])
            self.assertTrue(any("Gate loosening" in w for w in audit["warnings"]))
            self.assertTrue(any("Restore the removed or downgraded" in r for r in audit["recommendations"]))
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

    def test_explicit_base_ref_catches_committed_loosening(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo_with_committed_harness(home)
            self._loosen(repo)
            _commit_all(repo, "loosen gates")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertTrue(check_harness(str(repo))["ok"])
            res = detect_harness_gate_loosening(repo, base_ref=harness_commit)
            self.assertEqual((res["loosened"], res["base_ref"], res["base_commit"]), (True, harness_commit, harness_commit))
            chk = check_harness(str(repo), base_ref=harness_commit)
            self.assertFalse(chk["valid"])
            for bad in ("--output=x", "no-such-ref", ""):
                with self.assertRaises(ValueError):
                    detect_harness_gate_loosening(repo, base_ref=bad)
            with self.assertRaises(ValueError):
                check_harness(str(repo), base_ref="no-such-ref")

            run = TestSurfaces()._cli()
            code, out, _ = run("harness", "check", str(repo), "--base", harness_commit, "--json")
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])
            code, out, _ = run("harness", "check", str(repo), "--json")
            self.assertEqual(code, 0, out)
            code, out, _ = run("harness", "check", str(repo), "--base", "no-such-ref", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["ok"])

            from factonio.agent_tools import register_tools

            ctx = _FakeCtx()
            register_tools(ctx)
            handler = ctx.tools["factonio_bootstrap_verify"]["handler"]
            res = json.loads(handler({"action": "check", "repo": str(repo), "base_ref": harness_commit}))
            self.assertFalse(res["valid"])
            self.assertEqual(res["gate_loosening"]["downgraded_hooks"], ["types"])

    def test_verify_md_baseline_fallback_and_unchecked_cases(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/verify.md", TestDiscoverCheckHooks.HAND_MD)
            unchecked = detect_harness_gate_loosening(repo)
            self.assertEqual((unchecked["checked"], unchecked["loosened"]), (False, False))
            _commit_all(repo, "hand harness")
            md = repo / ".factonio" / "verify.md"
            md.write_text(
                TestDiscoverCheckHooks.HAND_MD.replace("- **lint** (`static_check`, required): `true`\n", "")
                .replace("```bash\ntrue\n```\n\n## Drive", "```bash\n```\n\n## Drive"),
                encoding="utf-8",
            )
            res = detect_harness_gate_loosening(repo)
            self.assertEqual(res["baseline_source"], "verify.md")
            self.assertEqual(res["removed_required_hooks"], ["lint"])
            self.assertEqual(res["removed_doctor_commands"], ["true"])

            plain = home / "plain"
            plain.mkdir()
            self.assertFalse(detect_harness_gate_loosening(plain)["checked"])
            with self.assertRaises(ValueError):
                detect_harness_gate_loosening(plain, base_ref="HEAD")


class TestDriftClassification(unittest.TestCase):
    @staticmethod
    def _hook(name: str, *, ok: bool, exit_code: Any, optional: bool = False, timed_out: bool = False) -> dict:
        return {"name": name, "kind": "static_check", "optional": optional, "ok": ok, "exit_code": exit_code,
                "timed_out": timed_out, "command": "x"}

    def test_priority_and_shape(self):
        from factonio.harness import classify_harness_drift

        clean = classify_harness_drift({"severity": "clean"})
        self.assertEqual(set(clean), {"classification", "classifications", "reasons", "recommended_action"})
        self.assertEqual((clean["classification"], clean["classifications"], clean["reasons"]), ("clean", [], []))
        self.assertEqual(classify_harness_drift(None)["classification"], "clean")

        stale = classify_harness_drift({"severity": "stale", "uncovered_changed_files": ["a.py"]})
        self.assertEqual(stale["classification"], "doc_drift")
        self.assertIn(".factonio/", stale["recommended_action"])
        self.assertEqual(classify_harness_drift({"severity": "missing"})["classification"], "doc_drift")

        doctor_fail = {"doctor": {"ok": False, "results": [{"command": "node --version", "ok": False, "exit_code": 127}]}}
        gap = classify_harness_drift({"severity": "stale", "uncovered_changed_files": ["api/new.py"]}, doctor_fail)
        self.assertEqual((gap["classification"], gap["classifications"]), ("harness_gap", ["harness_gap", "doc_drift"]))
        self.assertEqual(
            classify_harness_drift({"severity": "clean", "stale_features": ["api"]})["classification"],
            "clean",
        )

        for hook in (self._hook("h", ok=False, exit_code=127), self._hook("h", ok=False, exit_code=None, timed_out=True)):
            res = classify_harness_drift({"severity": "clean"}, {"hook_results": {"results": [hook]}})
            self.assertEqual(res["classification"], "harness_gap", hook)

        regression = classify_harness_drift(
            {"severity": "stale", "orphaned_globs": ["x/**"]},
            {**doctor_fail, "hook_results": {"results": [self._hook("tests", ok=False, exit_code=1)]}},
        )
        self.assertEqual(regression["classification"], "product_regression")
        self.assertEqual(regression["classifications"], ["product_regression", "harness_gap", "doc_drift"])
        self.assertTrue(regression["reasons"][0].startswith("product_regression: "))
        self.assertIn("never edit `.factonio/`", regression["recommended_action"])

        optional_only = classify_harness_drift(
            {"severity": "clean"}, {"hook_results": {"results": [self._hook("pix", ok=False, exit_code=1, optional=True)]}}
        )
        self.assertEqual(optional_only["classification"], "clean")
        schema = classify_harness_drift({"severity": "clean"}, {"errors": ["harness.json schema_version must be 1; got 2"]})
        self.assertEqual((schema["classification"], schema["classifications"]), ("harness_gap", ["harness_gap"]))
        structured = classify_harness_drift({"severity": "stale", "manifest_errors": ["feature_map has duplicate id 'x'"]})
        self.assertEqual(structured["classification"], "harness_gap")
        self.assertTrue(structured["reasons"][0].startswith("harness_gap: Malformed .factonio/harness.json"))
        outranked = classify_harness_drift(
            {"severity": "stale", "manifest_errors": ["harness.json is not valid JSON: x"]},
            {"hook_results": {"results": [self._hook("tests", ok=False, exit_code=1)]}},
        )
        self.assertEqual(outranked["classifications"], ["product_regression", "harness_gap"])

    def test_live_check_results_classify_end_to_end(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[
                {"name": "tests", "kind": "static_check", "command": "exit 1"},
                {"name": "tool", "kind": "custom", "command": "definitely-not-a-real-binary-xyz"},
            ])
            _commit_all(repo, "harness")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["drift_classification"]["classification"], "clean")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            res = classify_harness_drift(audit, chk)
            self.assertEqual(res["classification"], "product_regression")
            self.assertEqual(res["classifications"], ["product_regression", "harness_gap"])
            self.assertTrue(any("'tests'" in r for r in res["reasons"]))
            self.assertTrue(any("'tool'" in r and "could not run" in r for r in res["reasons"]))

            _write(repo, "newpkg/mod.py", "x = 1\n")
            stale = audit_harness(str(repo))
            self.assertEqual(stale["drift_classification"]["classification"], "doc_drift")
            self.assertTrue(any(r.startswith("Drift classification `doc_drift`") for r in stale["recommendations"]))


class TestHybridBaselineAndMalformedManifest(unittest.TestCase):
    """ hybrid JSON/Markdown gate baselines and malformed manifests as `harness_gap`."""

    HOOKS = [
        {"name": "lint", "kind": "static_check", "command": "true"},
        {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
    ]
    LINT_LINE = "- **lint** (`static_check`, required): `true`"

    def _hybrid_repo(self, home: Path) -> Path:
        """A valid committed harness whose harness.json has no `hooks` key, so hooks come from verify.md."""
        from factonio.harness import bootstrap_verify_harness, check_harness

        repo = _make_repo(home)
        bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        del manifest["hooks"]
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.assertIn(self.LINT_LINE, (repo / ".factonio" / "verify.md").read_text(encoding="utf-8"))
        _commit_all(repo, "hybrid harness")
        baseline = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertTrue(baseline["valid"], baseline["errors"])
        self.assertEqual([(h["name"], h["optional"]) for h in baseline["hooks"]], [("lint", False), ("pixels", True)])
        self.assertEqual(baseline["hook_results"]["ran"], 2)
        self.assertFalse(baseline["gate_loosening"]["loosened"])
        return repo

    @staticmethod
    def _edit_md(repo: Path, old: str, new: str) -> None:
        md = repo / ".factonio" / "verify.md"
        text = md.read_text(encoding="utf-8")
        assert old in text, old
        md.write_text(text.replace(old, new, 1), encoding="utf-8")

    def _assert_loosened(self, repo: Path, field: str, expected: list[str]) -> None:
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo)
        self.assertEqual((gate["checked"], gate["loosened"]), (True, True), gate)
        self.assertEqual(gate["baseline_source"], "harness.json")
        self.assertEqual(gate[field], expected)
        chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertEqual((chk["ok"], chk["valid"]), (False, False))
        self.assertTrue(chk["gate_loosening"]["loosened"])
        self.assertTrue(any(e.startswith("Gate loosening") for e in chk["errors"]), chk["errors"])
        audit = audit_harness(str(repo))
        self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
        self.assertEqual(audit["gate_loosening"][field], expected)
        self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
        self.assertEqual(_index_fingerprint(repo), before_index)

    def test_hybrid_baseline_required_md_hook_removed(self):
        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            self._edit_md(repo, self.LINT_LINE + "\n", "")
            self._assert_loosened(repo, "removed_required_hooks", ["lint"])

    def test_hybrid_baseline_required_md_hook_downgraded(self):
        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            self._edit_md(repo, self.LINT_LINE, self.LINT_LINE.replace("required", "optional"))
            self._assert_loosened(repo, "downgraded_hooks", ["lint"])

    def test_hybrid_baseline_moving_hook_into_json_is_not_loosening(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"] = [{"name": "lint", "kind": "static_check", "command": "true", "optional": False}]
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            self._edit_md(repo, self.LINT_LINE + "\n", "")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(chk["gate_loosening"]["loosened"])

            manifest["hooks"] = []
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertEqual(chk["gate_loosening"]["removed_required_hooks"], ["lint"])
            self.assertFalse(chk["valid"])

    def _assert_malformed_is_harness_gap(self, repo: Path, needle: str) -> None:
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        audit = audit_harness(str(repo))
        self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
        self.assertTrue(any(needle in e for e in audit["manifest_errors"]), audit["manifest_errors"])
        self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
        self.assertNotIn("No action", audit["drift_classification"]["recommended_action"])
        self.assertTrue(any(r.startswith("Drift classification `harness_gap`") for r in audit["recommendations"]))

        chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertEqual((chk["ok"], chk["valid"]), (False, False))
        self.assertTrue(any(needle in e for e in chk["manifest_errors"]), chk["manifest_errors"])
        res = classify_harness_drift(audit, chk)
        self.assertEqual(res["classification"], "harness_gap")
        self.assertNotIn("doc_drift", res["classifications"])
        self.assertEqual(classify_harness_drift(None, chk)["classification"], "harness_gap")

        run = TestSurfaces()._cli()
        code, out, _ = run("harness", "audit", str(repo), "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["drift_classification"]["classification"], "harness_gap")

    def test_invalid_json_manifest_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
            _commit_all(repo, "harness")
            (repo / ".factonio" / "harness.json").write_text("{not json", encoding="utf-8")
            self._assert_malformed_is_harness_gap(repo, "not valid JSON")

    def test_unsupported_schema_version_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
            _commit_all(repo, "harness")
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["schema_version"] = 999
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            self._assert_malformed_is_harness_gap(repo, "schema_version")

    def test_informational_audit_warnings_stay_clean(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/verify.md", TestDiscoverCheckHooks.HAND_MD)
            _commit_all(repo, "hand harness")
            audit = audit_harness(str(repo))
            self.assertTrue(audit["warnings"])
            self.assertEqual(audit["manifest_errors"], [])
            self.assertEqual((audit["severity"], audit["drifted"]), ("clean", False))
            self.assertEqual(audit["drift_classification"]["classification"], "clean")


def _formal(name: str, covers: list[str], sync: str, **extra: Any) -> dict[str, Any]:
    """A schema v2 `formal_spec` hook with every required metadata field."""
    return {"name": name, "kind": "formal_spec", "command": "true", "covers": covers, "sync_commit": sync,
            "bounds": f"{name} model: single process, bounded queue", "mutation_proof": {"command": "exit 3"}, **extra}


class TestFormalSpecHookMetadata(unittest.TestCase):
    """Required `covers`/`sync_commit`/`bounds`/`mutation_proof` (formal_spec) and optional visual_diff metadata."""

    def test_validate_accepts_normalizes_and_rejects_by_kind(self):
        from factonio.harness import validate_hooks

        hooks = validate_hooks([
            {**_formal("model", [" api/** ", "svc/*.py"], " " + "AB" * 20 + " "), "bounds": "  one router  ",
             "mutation_proof": {"command": " exit 3 ", "verified_commit": "cd" * 20, "verified_at": "2026-11-28T00:00:00Z",
                                "exit_code": 3}},
            {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            {"name": "thawed", "kind": "visual_diff", "command": "true", "baseline_paths": ["s/**"], "frozen_baseline": False},
            {"name": "plain", "kind": "static_check", "command": "true", "covers": None},
        ])
        self.assertEqual((hooks[0]["covers"], hooks[0]["sync_commit"], hooks[0]["bounds"]),
                         (["api/**", "svc/*.py"], "ab" * 20, "one router"))
        self.assertEqual(hooks[0]["mutation_proof"], {"command": "exit 3", "verified_commit": "cd" * 20,
                                                      "verified_at": "2026-11-28T00:00:00Z", "exit_code": 3})
        self.assertEqual((hooks[1]["baseline_paths"], hooks[1]["frozen_baseline"]), (["snapshots/**"], True))
        self.assertIs(hooks[2]["frozen_baseline"], False)
        self.assertEqual(set(hooks[3]), {"name", "kind", "command", "optional"})

        good = _formal("h", ["a/**"], "ab" * 20)
        bad = [
            {"kind": "custom", "covers": ["a/**"]},
            {"kind": "static_check", "bounds": "x"},
            {"kind": "architecture", "mutation_proof": {"command": "false"}},
            {"kind": "visual_diff", "sync_commit": "ab" * 20, "covers": ["a"]},
            {**good, "baseline_paths": ["s/**"]},
            {"kind": "custom", "frozen_baseline": True},
            *({k: v for k, v in good.items() if k != key} for key in ("covers", "sync_commit", "bounds", "mutation_proof")),
            {**good, "covers": []},
            {**good, "covers": ["ok", " "]},
            {**good, "covers": "a/**"},
            {**good, "covers": ["/abs/**"]},
            {**good, "covers": ["a/../b"]},
            {**good, "covers": ["./a"]},
            {**good, "sync_commit": "HEAD"},
            {**good, "sync_commit": "main"},
            {**good, "sync_commit": "abc123"},
            {**good, "sync_commit": "ab" * 20 + "a"},
            {**good, "sync_commit": "--output=x"},
            {**good, "sync_commit": 7},
            {**good, "bounds": ""},
            {**good, "bounds": "a\nb"},
            {**good, "bounds": "a\rb"},
            {**good, "bounds": "a`b`"},
            {**good, "bounds": "a\x00"},
            {**good, "bounds": 5},
            {**good, "mutation_proof": "false"},
            {**good, "mutation_proof": {}},
            {**good, "mutation_proof": {"command": "  "}},
            {**good, "mutation_proof": {"command": "false", "extra": 1}},
            {**good, "mutation_proof": {"command": "false", "exit_code": 0}},
            {**good, "mutation_proof": {"command": "false", "exit_code": True}},
            {**good, "mutation_proof": {"command": "false", "exit_code": "1"}},
            {**good, "mutation_proof": {"command": "false", "verified_commit": "HEAD"}},
            {**good, "mutation_proof": {"command": "false", "verified_at": ""}},
            {"kind": "visual_diff", "baseline_paths": []},
            {"kind": "visual_diff", "baseline_paths": ["s/**"], "frozen_baseline": "yes"},
        ]
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_hooks([{"name": "h", "command": "true", **extra}])
        with self.assertRaisesRegex(ValueError, r"'invariant' is deprecated in schema v2.*schema_version: 2"):
            validate_hooks([{"name": "old", "kind": "invariant", "command": "true"}])

    def test_render_parse_round_trip_and_force_preserves_metadata(self):
        from factonio.harness import HOOK_KINDS, _HOOK_LINE_RE, bootstrap_verify_harness, discover_harness, validate_hooks

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            _write(repo, "snapshots/home.png", "png-v1\n")
            hooks = [
                _formal("model", ["api/**"], sync),
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            ]
            bootstrap_verify_harness(str(repo), hooks=hooks)
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            self.assertIn(
                f"- **model** (`formal_spec`, required): `true` [covers: `api/**`; sync_commit: `{sync}`; "
                "bounds: `model model: single process, bounded queue`; mutation_proof: `exit 3`]", md
            )
            self.assertIn(
                "- **pixels** (`visual_diff`, required): `true` [baseline_paths: `snapshots/**`; frozen_baseline: `true`]", md
            )
            self.assertIn("(`static_check`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec`, "
                          "`visual_diff`, `custom`)", md)
            self.assertEqual([m.group("cmd") for m in _HOOK_LINE_RE.finditer(md)], ["true", "true"])
            self.assertEqual(HOOK_KINDS, ("static_check", "architecture", "code_health", "property_test", "mutation",
                                          "formal_spec", "visual_diff", "custom"))

            res = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(res["preserved_hooks"])
            saved = {h["name"]: h for h in json.loads((repo / ".factonio" / "harness.json").read_text())["hooks"]}
            self.assertEqual({k: saved["model"][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")},
                             {k: hooks[0][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")})
            self.assertEqual((saved["pixels"]["baseline_paths"], saved["pixels"]["frozen_baseline"]), (["snapshots/**"], True))

            (repo / ".factonio" / "harness.json").unlink()
            parsed = {h["name"]: h for h in discover_harness(repo)["hooks"]}
            self.assertEqual({k: parsed["model"][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")},
                             {k: hooks[0][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")})
            self.assertEqual((parsed["pixels"]["baseline_paths"], parsed["pixels"]["frozen_baseline"]), (["snapshots/**"], True))
            self.assertEqual(len(validate_hooks(list(parsed.values()))), 2)


class TestFormalSpecDrift(unittest.TestCase):
    """Fail-closed `formal_spec` staleness vs unresolved `sync_commit` vs failing required hook."""

    def _repo(self, home: Path, hooks: list[dict[str, Any]]) -> tuple[Path, str]:
        """Bootstrap and commit ``hooks``; a `sync_commit` of ``"INITIAL"`` becomes the first commit's SHA."""
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        initial = _git(repo, "rev-parse", "HEAD")
        hooks = [{**h, "sync_commit": initial} if h.get("sync_commit") == "INITIAL" else h for h in hooks]
        bootstrap_verify_harness(str(repo), hooks=hooks)
        _commit_all(repo, "harness")
        return repo, initial

    def test_stale_required_formal_spec_fails_closed_optional_only_warns(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, sync = self._repo(home, [
                _formal("api-model", ["api/**"], "INITIAL"),
                _formal("cli-model", ["svc/**"], "INITIAL", optional=True),
            ])
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["warnings"], [])
            formal = chk["formal_invariants"]
            self.assertTrue(formal["checked"])
            self.assertEqual([(i["name"], i["status"], i["sync_source"]) for i in formal["invariants"]],
                             [("api-model", "in_sync", "sync_commit"), ("cli-model", "in_sync", "sync_commit")])
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["stale_invariants"], clean["stale_formal_specs"]), ("clean", [], []))

            _write(repo, "api/server.py", "# changed\n")
            touched = _commit_all(repo, "touch api")
            _write(repo, "svc/cli.py", "# changed\n")
            before_status = _git(repo, "status", "--porcelain")  # also refreshes the stat cache before fingerprinting
            before_index = _index_fingerprint(repo)
            audit = audit_harness(str(repo))
            chk = check_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            stale = {i["name"]: i for i in audit["stale_invariants"]}
            self.assertEqual(stale["api-model"], {
                "name": "api-model", "sync_commit": sync, "sync_source": "sync_commit", "covers": ["api/**"],
                "changed_files": ["api/server.py"], "optional": False,
            })
            self.assertEqual(audit["stale_formal_specs"], audit["stale_invariants"])
            self.assertEqual(stale["cli-model"]["changed_files"], ["svc/cli.py"])
            self.assertTrue(stale["cli-model"]["optional"])
            self.assertEqual((audit["unresolved_sync_commits"], audit["manifest_errors"]), ([], []))
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
            self.assertTrue(any("formal_spec hooks whose covered files" in r for r in audit["drift_classification"]["reasons"]))
            self.assertTrue(any("bump `sync_commit`" in r for r in audit["recommendations"]))

            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any(e.startswith("Stale required formal_spec 'api-model'") for e in chk["errors"]), chk["errors"])
            self.assertFalse(any("cli-model" in e for e in chk["errors"]))
            self.assertTrue(any(w.startswith("Stale optional formal_spec 'cli-model'") for w in chk["warnings"]))
            self.assertEqual({i["name"] for i in chk["formal_invariants"]["stale_formal_specs"]}, {"api-model", "cli-model"})
            self.assertEqual(classify_harness_drift(audit, chk)["classification"], "doc_drift")

            run = TestSurfaces()._cli()
            code, out, _ = run("harness", "audit", str(repo), "--json")
            self.assertEqual(code, 1)
            self.assertEqual(len(json.loads(out)["stale_formal_specs"]), 2)
            code, out, _ = run("harness", "audit", str(repo))
            self.assertIn("stale_invariants: api-model (sync_commit", out)
            code, out, _ = run("harness", "check", str(repo))
            self.assertEqual(code, 1, out)
            self.assertIn("formal_spec: [stale] api-model covers api/**", out)

            # Re-proving the required spec (bumping sync_commit) leaves only the optional warning.
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"][0]["sync_commit"] = touched
            path.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertTrue(any(w.startswith("Stale optional formal_spec 'cli-model'") for w in chk["warnings"]))

    def test_unresolved_sync_commit_is_harness_gap_but_hooks_still_run(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [
                _formal("model", ["api/**"], "ab" * 20, optional=True),
                {"name": "tests", "kind": "custom", "command": "true"},
            ])
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["formal_invariants"]["unresolved_sync_commits"], [{"name": "model", "sync_commit": "ab" * 20}])
            self.assertTrue(any("does not resolve" in e for e in chk["manifest_errors"]))
            self.assertEqual(chk["hook_results"]["ran"], 2)
            self.assertEqual(classify_harness_drift(None, chk)["classification"], "harness_gap")
            audit = audit_harness(str(repo))
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
            self.assertEqual(audit["stale_invariants"], [])

    def test_failing_required_formal_hook_outranks_as_product_regression(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [{**_formal("model", ["api/**"], "ab" * 20), "command": "exit 1"}])
            _write(repo, "api/server.py", "# drift\n")
            audit = audit_harness(str(repo))
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], ["model"])
            res = classify_harness_drift(audit, chk)
            self.assertEqual(res["classification"], "product_regression")
            self.assertEqual(res["classifications"], ["product_regression", "harness_gap", "doc_drift"])

    def test_dead_cover_glob_fails_closed_even_when_optional(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [_formal("model", ["nope/**"], "INITIAL", optional=True)])
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["formal_invariants"]["dead_cover_globs"], [{"hook": "model", "glob": "nope/**"}])
            self.assertTrue(any("covers glob `nope/**` matches no files" in e for e in chk["errors"]))
            self.assertEqual(chk["manifest_errors"], [])
            audit = audit_harness(str(repo))
            self.assertEqual(audit["dead_cover_globs"], [{"hook": "model", "glob": "nope/**"}])
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

    def test_every_git_probe_is_no_optional_locks(self):
        import factonio.harness as harness

        with isolated_hermes_home() as home:
            repo, sync = self._repo(home, [
                _formal("model", ["api/**"], "INITIAL"),
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["api/**"]},
            ])
            _write(repo, "api/server.py", "# drift\n")
            calls: list[list[str]] = []
            real_run = subprocess.run

            def spy(cmd, *args, **kwargs):
                if isinstance(cmd, list) and cmd and cmd[0] == "git":
                    calls.append(list(cmd))
                return real_run(cmd, *args, **kwargs)

            with mock.patch.object(harness.subprocess, "run", side_effect=spy):
                audit = harness.audit_harness(str(repo))
                harness.check_harness(str(repo), base_ref=sync)
                harness.check_formal_specs_at_commit(repo, "HEAD")
            self.assertTrue(audit["stale_invariants"] and audit["visual_baseline_changes"])
            self.assertTrue(any("diff" in c for c in calls))
            self.assertEqual([c for c in calls if c[1] != "--no-optional-locks"], [])


class TestFrozenVisualBaselines(unittest.TestCase):
    """`visual_diff` anti-shortcut: regenerated/loosened commands and tampered frozen baselines."""

    COMMAND = "npx playwright test --max-diff-pixels=0"

    def _repo(self, home: Path, **meta: Any) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "lint", "kind": "static_check", "command": "true"},
            {"name": "pixels", "kind": "visual_diff", "command": self.COMMAND,
             "baseline_paths": ["snapshots/**"], **meta},
        ])
        return repo, _commit_all(repo, "harness + baselines")

    @staticmethod
    def _set_pixels(repo: Path, **changes: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        for hook in manifest["hooks"]:
            if hook["name"] == "pixels":
                for key, value in changes.items():
                    if value is None:
                        hook.pop(key, None)
                    else:
                        hook[key] = value
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_regeneration_and_threshold_mutations_are_gate_loosening(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home)
            clean = detect_harness_gate_loosening(repo)
            self.assertEqual((clean["loosened"], clean["loosened_visual_hooks"], clean["visual_baseline_changes"]),
                             (False, [], []))
            hj = repo / ".factonio" / "harness.json"
            committed = hj.read_text(encoding="utf-8")
            loosening = {
                "--update-snapshots": {"command": self.COMMAND + " --update-snapshots"},
                "-u": {"command": self.COMMAND + " -u"},
                "--update": {"command": self.COMMAND + " --update"},
                "--regenerate": {"command": self.COMMAND + " --regenerate"},
                "UPDATE_SNAPSHOTS=1": {"command": "UPDATE_SNAPSHOTS=1 " + self.COMMAND},
                "max-diff-pixels": {"command": "npx playwright test --max-diff-pixels=500"},
                "threshold": {"command": self.COMMAND + " --max-diff 0.3"},
                "zero threshold added": {"command": self.COMMAND + " --max-diff 0"},
                "unfrozen": {"frozen_baseline": False},
                "unpinned": {"baseline_paths": None, "frozen_baseline": None},
                # Round 19: an edit is clean only as pure in-place tightening; syntax swaps and insertions fail closed
                "respelled in place": {"command": "npx playwright test --max-diff-pixels 0"},
                "reworded": {"command": "npx playwright test --reporter=line --max-diff-pixels=0"},
                "zero-env": {"command": "UPDATE_SNAPSHOTS=0 " + self.COMMAND},
                # Round 20: every byte outside a tightened threshold value is compared verbatim
                "comment added": {"command": self.COMMAND + "  # pixel-exact"},
            }
            for label, change in loosening.items():
                with self.subTest(label):
                    hj.write_text(committed, encoding="utf-8")
                    self._set_pixels(repo, **change)
                    before_index = _index_fingerprint(repo)
                    gate = detect_harness_gate_loosening(repo)
                    self.assertEqual(_index_fingerprint(repo), before_index)
                    self.assertTrue(gate["loosened"], gate)
                    self.assertEqual(gate["loosened_visual_hooks"], ["pixels"])
                    self.assertTrue(any("visual_diff hook 'pixels'" in f for f in gate["findings"]), gate["findings"])
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    audit = audit_harness(str(repo))
                    self.assertEqual(audit["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
                    self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

            for label, change in {
                "unchanged": {"command": self.COMMAND},
            }.items():
                with self.subTest(label):
                    hj.write_text(committed, encoding="utf-8")
                    self._set_pixels(repo, **change)
                    gate = detect_harness_gate_loosening(repo)
                    self.assertFalse(gate["loosened"], gate["findings"])

    def test_tampered_frozen_baseline_is_flagged_but_new_or_unfrozen_is_not(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo(home)
            _write(repo, "snapshots/new-screen.png", "png-new\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], [])

            _write(repo, "snapshots/home.png", "png-regenerated\n")
            before_index = _index_fingerprint(repo)
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(gate["visual_baseline_changes"], [
                {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
            ])
            self.assertTrue(gate["loosened"])
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            audit = audit_harness(str(repo))
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual((audit["drifted"], audit["drift_classification"]["classification"]), (True, "doc_drift"))
            self.assertTrue(any("Restore the modified frozen visual baselines" in r for r in audit["recommendations"]))

            _commit_all(repo, "regenerate baselines")
            self.assertTrue(check_harness(str(repo))["valid"])
            committed = check_harness(str(repo), base_ref=harness_commit)
            self.assertFalse(committed["valid"])
            self.assertEqual(committed["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"][0]["name"], "pixels")

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, frozen_baseline=False)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], [])

    def _assert_tampered(self, repo: Path, base_ref: Any = None, path: str = "snapshots/home.png") -> None:
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo, base_ref=base_ref) if base_ref else detect_harness_gate_loosening(repo)
        chk = check_harness(str(repo), base_ref=base_ref)
        audit = audit_harness(str(repo), base_ref=base_ref)
        self.assertEqual(_index_fingerprint(repo), before_index)
        self.assertTrue(gate["loosened"], gate)
        self.assertIn(path, gate["visual_baseline_changes"][0]["changed_files"])
        self.assertFalse(chk["valid"])
        self.assertIn(path, chk["visual_baseline_changes"][0]["changed_files"])
        self.assertTrue(audit["drifted"])
        self.assertEqual(audit["severity"], "stale")
        self.assertIn(path, audit["visual_baseline_changes"][0]["changed_files"])

    def test_staged_removal_or_rename_with_replacement_is_flagged(self):
        from factonio.harness import detect_harness_gate_loosening

        scenarios = {
            "rm-cached": [("git", "rm", "-q", "--cached", "snapshots/home.png")],
            "rm-cached+regenerated": [("git", "rm", "-q", "--cached", "snapshots/home.png"),
                                      ("write", "snapshots/home.png")],
            "rm+recreated": [("git", "rm", "-q", "snapshots/home.png"), ("write", "snapshots/home.png")],
            "mv+recreated": [("git", "mv", "snapshots/home.png", "snapshots/home_backup.png"),
                             ("write", "snapshots/home.png")],
            "rm-cached+recreated+add": [("git", "rm", "-q", "--cached", "snapshots/home.png"),
                                        ("write", "snapshots/home.png"), ("git", "add", "snapshots/home.png")],
        }
        for label, steps in scenarios.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo, _ = self._repo(home)
                for step in steps:
                    if step[0] == "write":
                        _write(repo, step[1], "png-regenerated\n")
                    else:
                        _git(repo, *step[1:])
                self._assert_tampered(repo)

        for replacement in ("untracked", "staged"):
            with self.subTest(f"committed-untrack+{replacement}"), isolated_hermes_home() as home:
                repo, harness_commit = self._repo(home)
                _git(repo, "rm", "-q", "--cached", "snapshots/home.png")
                _git(repo, "commit", "-q", "-m", "untrack baseline")
                _write(repo, "snapshots/home.png", "png-regenerated\n")
                if replacement == "staged":
                    _git(repo, "add", "snapshots/home.png")
                self._assert_tampered(repo, base_ref=harness_commit)

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo(home)
            _write(repo, "snapshots/brand_new.png", "png-new\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            _git(repo, "add", "snapshots/brand_new.png")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            _git(repo, "commit", "-q", "-m", "new baseline")
            self.assertFalse(detect_harness_gate_loosening(repo, base_ref=harness_commit)["loosened"])
            _write(repo, "snapshots/brand_new.png", "png-new-v2\n")
            self.assertEqual(
                detect_harness_gate_loosening(repo, base_ref=harness_commit)["visual_baseline_changes"], []
            )

    def test_disabled_regeneration_values_are_not_active_regeneration(self):
        from factonio.harness import detect_harness_gate_loosening

        hj_cases = {
            "=none -> =all": ("--update-snapshots=none", "--update-snapshots=all", True),
            "=none -> bare": ("--update-snapshots=none", "--update-snapshots", True),
            "none -> all (separate)": ("--update-snapshots none", "--update-snapshots all", True),
            "=false -> =all": ("--update-snapshots=false", "--update-snapshots=all", True),
            "plain -> =none": ("", "--update-snapshots=none", True),  # Round 19: no insertion is inert
            "plain -> =false": ("", "--update-snapshots=false", True),
            "unchanged =none": ("--update-snapshots=none", "--update-snapshots=none", False),
            "unchanged =false": ("--update-snapshots=false", "--update-snapshots=false", False),
            "plain -> none (separate)": ("", "--update-snapshots none", True),  # fail closed: only `=none` is inert
        }
        for label, (base_flag, live_flag, loosened) in hj_cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                base_cmd = (self.COMMAND + " " + base_flag).strip()
                repo, _ = self._repo(home, command=base_cmd)
                self._set_pixels(repo, command=self.COMMAND + " " + live_flag)
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual(gate["loosened"], loosened, gate["findings"])
                self.assertEqual(gate["loosened_visual_hooks"], ["pixels"] if loosened else [])

    def test_repos_without_optional_fields_stay_clean(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = TestFormalSpecDrift()._repo(home, [
                {"name": "lint", "kind": "static_check", "command": "true"},
                {"name": "pixels", "kind": "visual_diff", "command": "true -u"},
            ])
            _write(repo, "snapshots/home.png", "x\n")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["warnings"], [])
            self.assertFalse(chk["formal_invariants"]["checked"])
            self.assertEqual(chk["visual_baseline_changes"], [])
            self.assertFalse(chk["gate_loosening"]["loosened"])
            (repo / "snapshots" / "home.png").unlink()
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["drifted"]), ("clean", False))
            for key in ("stale_invariants", "dead_cover_globs", "unresolved_sync_commits", "visual_baseline_changes"):
                self.assertEqual(audit[key], [], key)

    def test_agent_tool_schema_and_handler_surface_metadata(self):
        from factonio.agent_tools import register_tools

        with isolated_hermes_home() as home:
            ctx = _FakeCtx()
            register_tools(ctx)
            tool = ctx.tools["factonio_bootstrap_verify"]
            props = tool["schema"]["parameters"]["properties"]["hooks"]["items"]["properties"]
            for key in ("covers", "sync_commit", "bounds", "mutation_proof", "baseline_paths", "frozen_baseline"):
                self.assertIn(key, props)
            repo = _make_repo(home)
            _write(repo, "snapshots/home.png", "png-v1\n")
            res = json.loads(tool["handler"]({"action": "init", "repo": str(repo), "hooks": [
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
                _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD")),
            ]}))
            self.assertTrue(res["written"], res)
            self.assertIs(res["manifest"]["hooks"][0]["frozen_baseline"], True)
            _commit_all(repo, "harness")
            _write(repo, "snapshots/home.png", "png-v2\n")
            chk = json.loads(tool["handler"]({"action": "check", "repo": str(repo)}))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["name"], "pixels")
            self.assertTrue(chk["formal_invariants"]["checked"])
            bad = json.loads(tool["handler"]({"action": "init", "repo": str(repo), "force": True, "hooks": [
                {"name": "x", "kind": "custom", "command": "true", "covers": ["api/**"]},
            ]}))
            self.assertFalse(bad.get("ok", True))


class TestFixRound2VisualGuardAndHarnessGaps(unittest.TestCase):
    """Post-hook frozen-baseline re-check, verify.md hook validation and the audit gate base."""

    @staticmethod
    def _visual_repo(home: Path, command: Any, *, name: str = "svc") -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"]},
        ])
        _commit_all(repo, "harness + baselines")
        return repo

    @staticmethod
    def _set_command(repo: Path, command: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"][0]["command"] = command
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_check_run_hooks_rechecks_frozen_baselines_after_hooks(self):
        from factonio.harness import check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "printf png-regenerated > snapshots/home.png")
            before = check_harness(str(repo))
            self.assertTrue(before["valid"], before["errors"])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-regenerated")
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])
            self.assertFalse(chk["ok"])
            self.assertTrue(chk["gate_loosening"]["loosened"])
            self.assertEqual(chk["visual_baseline_changes"], [
                {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
            ])
            self.assertEqual(chk["gate_loosening"]["visual_baseline_changes"], chk["visual_baseline_changes"])
            self.assertTrue(any("frozen baseline of visual_diff hook 'pixels'" in e for e in chk["errors"]))
            self.assertEqual(classify_harness_drift(None, chk)["classification"], "doc_drift")

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "printf png-new > snapshots/brand_new.png")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])

    def _assert_md_hooks_harness_gap(self, repo: Path) -> None:
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        for kwargs in ({}, {"run_doctor": True, "run_hooks": True}):
            chk = check_harness(str(repo), **kwargs)
            self.assertFalse(chk["valid"], kwargs)
            self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in chk["errors"]), chk["errors"])
            self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in chk["manifest_errors"]), chk)
            res = classify_harness_drift(None, chk)
            self.assertEqual(res["classification"], "harness_gap", res)
            self.assertTrue(res["reasons"][0].startswith("harness_gap: Malformed .factonio/verify.md"), res)
        audit = audit_harness(str(repo))
        self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
        self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in audit["manifest_errors"]), audit)
        self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")

    def test_malformed_verify_md_hook_metadata_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        md_line = "- **lint** (`custom`, required): `true`"
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "custom", "command": "true"}])
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            del manifest["hooks"]
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            md = repo / ".factonio" / "verify.md"
            text = md.read_text(encoding="utf-8")
            self.assertIn(md_line, text)
            md.write_text(text.replace(md_line, md_line + " [covers: `api/**`]"), encoding="utf-8")
            _commit_all(repo, "hook-less harness.json + malformed verify.md hook")
            self._assert_md_hooks_harness_gap(repo)

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "model", "kind": "static_check", "command": "true"}])
            (repo / ".factonio" / "harness.json").unlink()
            md = repo / ".factonio" / "verify.md"
            line = "- **model** (`static_check`, required): `true`"
            text = md.read_text(encoding="utf-8")
            self.assertIn(line, text)
            md.write_text(text.replace(line, line + " [sync_commit: `HEAD`]"), encoding="utf-8")
            _commit_all(repo, "verify.md-only harness with sync_commit but no covers")
            self._assert_md_hooks_harness_gap(repo)

    def test_default_audit_after_init_gates_against_last_harness_commit(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "snapshots/home.png", "png-v1\n")
            c1 = _commit_all(repo, "baseline")
            bootstrap_verify_harness(str(repo), hooks=[
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            ])
            self.assertEqual(json.loads((repo / ".factonio" / "harness.json").read_text())["base_commit"], c1)
            c2 = _commit_all(repo, "harness")
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["gate_loosening"]["checked"]), ("clean", True))
            self.assertEqual(clean["gate_loosening"]["base_commit"], c2)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            _commit_all(repo, "regenerate baseline")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["base_commit"], c1)
            gate = audit["gate_loosening"]
            self.assertEqual((gate["checked"], gate["loosened"], gate["base_commit"]), (True, True, c2))
            self.assertEqual(gate["visual_baseline_changes"], audit["visual_baseline_changes"])
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertTrue(any("frozen baseline" in f for f in gate["findings"]))

            run = TestSurfaces()._cli()
            code, out, _ = run("harness", "audit", str(repo), "--json")
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])


class TestFixRound3PinnedAuditBase(unittest.TestCase):
    """Default audit keeps a pinned approved `base_commit`; non-finite thresholds; missing-harness baselines."""

    @staticmethod
    def _pinned_repo(home: Path) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _commit_all(repo, "baseline")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "req-inv", "kind": "static_check", "command": "true"},
            {"name": "ui-snap", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"],
             "frozen_baseline": True},
        ])
        approved = _commit_all(repo, "approved harness")
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["base_commit"] = approved
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _commit_all(repo, "pin base_commit")
        return repo, approved

    @staticmethod
    def _edit(repo: Path, mutate: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        mutate(manifest)
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    @staticmethod
    def _drop_hook(m: dict[str, Any]) -> None:
        m["hooks"] = [h for h in m["hooks"] if h["name"] != "req-inv"]

    @staticmethod
    def _downgrade_and_drop_doctor(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "req-inv":
                h["optional"] = True
        m["phases"]["doctor"] = m["phases"]["doctor"][1:]

    @staticmethod
    def _regenerate(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "ui-snap":
                h["command"] = "true --update-snapshots"

    @staticmethod
    def _unfreeze(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "ui-snap":
                h["frozen_baseline"] = False

    def _loosen_pinned_repo(self, home: Path, label: str, mutate: Any) -> tuple[Path, str, dict[str, Any]]:
        from factonio.harness import audit_harness

        repo, approved = self._pinned_repo(home)
        clean = audit_harness(str(repo))
        self.assertEqual((clean["severity"], clean["gate_loosening"]["base_commit"]), ("clean", approved))
        self._edit(repo, mutate)
        if label == "unfreeze":
            _write(repo, "snapshots/home.png", "png-regenerated\n")
        _commit_all(repo, f"loosen: {label}")
        return repo, approved, audit_harness(str(repo))

    def _assert_gate_loosened(self, audit: dict[str, Any], approved: str, label: str, field: str) -> None:
        gate = audit["gate_loosening"]
        self.assertEqual((audit["base_commit"], audit["base_source"]), (approved, "harness.json base_commit"))
        self.assertEqual((gate["checked"], gate["loosened"], gate["base_commit"]), (True, True, approved))
        self.assertTrue(gate[field], gate)
        self.assertTrue(gate["findings"])
        self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
        if label == "downgraded":
            self.assertTrue(gate["removed_doctor_commands"], gate)
        if label == "unfreeze":
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_default_audit_gates_against_pinned_base_commit(self):
        cases = {
            "removed": (self._drop_hook, "removed_required_hooks"),
            "downgraded": (self._downgrade_and_drop_doctor, "downgraded_hooks"),
            "regenerate": (self._regenerate, "loosened_visual_hooks"),
            "unfreeze": (self._unfreeze, "visual_baseline_changes"),
        }
        for label, (mutate, field) in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo, approved, audit = self._loosen_pinned_repo(home, label, mutate)
                self._assert_gate_loosened(audit, approved, label, field)
                code, out, _ = TestSurfaces()._cli()("harness", "audit", str(repo), "--json")
                self.assertEqual(code, 1)
                self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])

    def test_non_finite_threshold_is_threshold_removal(self):
        from factonio.harness import detect_harness_gate_loosening

        for value in ("nan", "inf", "-inf", "NaN%"):
            with self.subTest(value), isolated_hermes_home() as home:
                repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true --max-diff 0.01")
                TestFixRound2VisualGuardAndHarnessGaps._set_command(repo, f"true --max-diff {value}")
                gate = detect_harness_gate_loosening(repo)
                self.assertTrue(gate["loosened"], gate)
                self.assertEqual(gate["loosened_visual_hooks"], ["pixels"])
                self.assertTrue(any("threshold" in f for f in gate["findings"]), gate["findings"])

    def test_missing_harness_reports_top_level_baseline_changes(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true")
            (repo / ".factonio" / "verify.md").unlink()
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["severity"], "missing")
            changes = audit["gate_loosening"]["visual_baseline_changes"]
            self.assertTrue(changes)
            self.assertEqual(audit["visual_baseline_changes"], changes)
            self.assertIn("snapshots/home.png", audit["visual_baseline_changes"][0]["changed_files"])


class TestHarnessDirFormalInvariants(unittest.TestCase):
    """Formal invariants covering `.factonio/` files are inventoried without leaking into the general inventory."""

    def test_invariant_covering_harness_dir_file_is_inventoried_and_drifts(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/model.cfg", "states = 3\n")
            _commit_all(repo, "model")
            sync = _git(repo, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(repo), hooks=[
                _formal("model", [".factonio/model.cfg"], sync),
            ])
            _commit_all(repo, "harness")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["formal_invariants"]["dead_cover_globs"], [])
            self.assertEqual([i["status"] for i in chk["formal_invariants"]["invariants"]], ["in_sync"])
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["dead_cover_globs"], clean["stale_invariants"]),
                             ("clean", [], []))

            _write(repo, ".factonio/model.cfg", "states = 4\n")
            _commit_all(repo, "change model")
            before_index = _index_fingerprint(repo)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertTrue(any(e.startswith("Stale required formal_spec 'model'") for e in chk["errors"]), chk["errors"])
            self.assertEqual([i["status"] for i in chk["formal_invariants"]["invariants"]], ["stale"])
            self.assertEqual([i["changed_files"] for i in chk["formal_invariants"]["stale_invariants"]],
                             [[".factonio/model.cfg"]])
            audit = audit_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual([i["changed_files"] for i in audit["stale_invariants"]], [[".factonio/model.cfg"]])
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
            self.assertEqual(audit["orphaned_globs"], [])

    def test_harness_dir_stays_out_of_general_inventory(self):
        from factonio.harness import _changed_files, _list_repo_files

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            base = _git(repo, "rev-parse", "HEAD")
            _write(repo, ".factonio/model.cfg", "x\n")
            _write(repo, ".venv/lib/x.py", "x\n")
            self.assertNotIn(".factonio/model.cfg", _list_repo_files(repo)[0])
            self.assertNotIn(".factonio/model.cfg", _changed_files(repo, base))
            self.assertIn(".factonio/model.cfg", _changed_files(repo, base, include_harness_dir=True))


class TestFixRound9LiveFrozenBaselines(unittest.TestCase):
    """Live-declared frozen `visual_diff` baselines protect existing committed images."""

    _visual_repo = staticmethod(TestFixRound2VisualGuardAndHarnessGaps._visual_repo)

    @staticmethod
    def _repo_without_visual_hook(home: Path) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
        _commit_all(repo, "harness + committed baseline image")
        return repo

    @staticmethod
    def _add_live_visual_hook(repo: Path, command: str, **meta: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"].append({"name": "pixels", "kind": "visual_diff", "command": command,
                                  "baseline_paths": ["snapshots/**"], **meta})
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_live_added_frozen_hook_protects_existing_committed_baselines(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        for meta in ({}, {"frozen_baseline": True}):
            with self.subTest(meta=meta), isolated_hermes_home() as home:
                repo = self._repo_without_visual_hook(home)
                self._add_live_visual_hook(repo, "true", **meta)
                clean = check_harness(str(repo), run_hooks=True)
                self.assertTrue(clean["valid"], clean["errors"])
                self.assertEqual(clean["visual_baseline_changes"], [])

                _write(repo, "snapshots/home.png", "png-tampered\n")
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual(gate["visual_baseline_changes"], [
                    {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
                ])
                chk = check_harness(str(repo), run_hooks=True)
                self.assertFalse(chk["valid"])
                self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
                self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"][0]["changed_files"],
                                 ["snapshots/home.png"])
                _git(repo, "checkout", "--", "snapshots/home.png")

                # a hook that regenerates the existing image while it runs is caught by the post-hook re-check
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"][-1]["command"] = "printf regen > snapshots/home.png"
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
                post = check_harness(str(repo), run_hooks=True)
                self.assertEqual(post["hook_results"]["failed_required"], [])
                self.assertFalse(post["valid"])
                self.assertEqual(post["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_live_added_frozen_hook_allows_brand_new_baselines_and_unfrozen_hooks(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = self._repo_without_visual_hook(home)
            self._add_live_visual_hook(repo, "printf new > snapshots/new-screen.png")
            _write(repo, "snapshots/other.png", "png-new\n")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue((repo / "snapshots" / "new-screen.png").exists())
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
        with isolated_hermes_home() as home:
            repo = self._repo_without_visual_hook(home)
            self._add_live_visual_hook(repo, "true", frozen_baseline=False)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

    def test_live_hook_cannot_unfreeze_or_drop_committed_frozen_globs(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "true")
            _write(repo, "snapshots/home.png", "png-tampered\n")
            for meta in ({"frozen_baseline": False}, {"baseline_paths": ["other/**"]}):
                with self.subTest(meta=meta):
                    hj = repo / ".factonio" / "harness.json"
                    manifest = json.loads(hj.read_text(encoding="utf-8"))
                    manifest["hooks"][0].update({"baseline_paths": ["snapshots/**"], "frozen_baseline": True, **meta})
                    hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])


class TestFixRound10FirstHarnessFrozenBaselines(unittest.TestCase):
    """Frozen baselines of a first, not-yet-committed harness (`baseline_source: live`)."""

    @staticmethod
    def _uncommitted_harness(home: Path, command: str, **meta: Any) -> tuple[Path, str]:
        """A repo whose committed `snapshots/home.png` predates a freshly initialised, uncommitted harness."""
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        main_sha = _commit_all(repo, "committed baseline image, no harness yet")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"], **meta},
        ])
        return repo, main_sha

    def test_uncommitted_first_harness_protects_existing_committed_baselines(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        expected = [{"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}]
        with isolated_hermes_home() as home:
            repo, _ = self._uncommitted_harness(home, "true")
            self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])
            _write(repo, "snapshots/home.png", "png-tampered\n")
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual((gate["checked"], gate["loosened"], gate["baseline_source"]), (True, True, "live"))
            self.assertEqual(gate["visual_baseline_changes"], expected)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"], expected)
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], expected)
        with isolated_hermes_home() as home:
            repo, _ = self._uncommitted_harness(home, "printf regen > snapshots/home.png")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regen")
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])
            self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertEqual(chk["visual_baseline_changes"], expected)

    def test_pr_introducing_the_first_harness_cannot_modify_existing_baselines(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, main_sha = self._uncommitted_harness(home, "true")
            _git(repo, "checkout", "-q", "-b", "feature")
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            _commit_all(repo, "add harness and regenerate the committed baseline")
            chk = check_harness(str(repo), base_ref=main_sha)
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertTrue(any("frozen baseline" in e for e in chk["errors"]), chk["errors"])
            audit = audit_harness(str(repo), base_ref=main_sha)
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
            self.assertTrue(check_harness(str(repo))["valid"])  # vs HEAD the committed image is the baseline

    def test_first_harness_controls_stay_clean(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:  # brand-new baseline files are new surfaces, not tampering
            repo, main_sha = self._uncommitted_harness(home, "printf new > snapshots/new-screen.png")
            _write(repo, "snapshots/other.png", "png-new\n")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue((repo / "snapshots" / "new-screen.png").exists())
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
            _commit_all(repo, "harness + new baselines")
            self.assertTrue(check_harness(str(repo), base_ref=main_sha)["valid"])
        for meta in ({"frozen_baseline": False}, {"baseline_paths": None}):
            with self.subTest(meta=meta), isolated_hermes_home() as home:  # no frozen hook: Wave 4 contract
                repo, _ = self._uncommitted_harness(home, "printf regen > snapshots/home.png")
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"][0].update(meta)
                manifest["hooks"][0] = {k: v for k, v in manifest["hooks"][0].items() if v is not None}
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual((gate["checked"], gate["loosened"], gate["baseline_source"]), (False, False, None))
                self.assertIn("no .factonio/ harness committed", gate["reason"])
                self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

    def test_audit_still_falls_back_to_the_committed_harness(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo, main_sha = self._uncommitted_harness(home, "true")
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "lint", "kind": "static_check", "command": "true"})
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            _commit_all(repo, "commit harness")
            manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "lint"]
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            _write(repo, "snapshots/home.png", "png-tampered\n")
            audit = audit_harness(str(repo), base_ref=main_sha)
            gate = audit["gate_loosening"]
            self.assertEqual(gate["removed_required_hooks"], ["lint"], gate)
            self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual(audit["severity"], "stale")


class TestFixRound11ImmutablePreExecutionFrozenContract(unittest.TestCase):
    """The frozen-baseline contract fixed before Doctor/hooks run, even when they unfreeze or remove the hook."""

    _uncommitted_harness = staticmethod(TestFixRound10FirstHarnessFrozenBaselines._uncommitted_harness)

    # run by a hook or Doctor command: drop the `pixels` hook's frozen contract, then regenerate its baseline
    _MUTATE = ("import json, pathlib, sys\n"
               "hj = pathlib.Path('.factonio/harness.json')\n"
               "m = json.loads(hj.read_text())\n"
               "if sys.argv[1] == 'remove':\n"
               "    m['hooks'] = [h for h in m['hooks'] if h['name'] != 'pixels']\n"
               "else:\n"
               "    for h in m['hooks']:\n"
               "        if h['name'] == 'pixels':\n"
               "            h['frozen_baseline'] = False\n"
               "hj.write_text(json.dumps(m, indent=2))\n"
               "pathlib.Path('snapshots/home.png').write_text('regenerated')\n")
    _EXPECTED = [{"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}]

    def _assert_contract_kept(self, repo: Path, **run: bool) -> None:
        from factonio.harness import check_harness

        chk = check_harness(str(repo), **run)
        self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regenerated")
        self.assertFalse(chk["ok"])
        self.assertFalse(chk["valid"])
        self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
        self.assertEqual(chk["visual_baseline_changes"], self._EXPECTED)
        self.assertTrue(any("removed or unfrozen while Doctor/hooks ran" in e for e in chk["errors"]), chk["errors"])

    def test_first_harness_hook_cannot_unfreeze_itself_and_regenerate(self):
        for mode in ("unfreeze", "remove"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                repo, _ = self._uncommitted_harness(home, f"python3 mutate.py {mode}")
                _write(repo, "mutate.py", self._MUTATE)
                self._assert_contract_kept(repo, run_hooks=True)

    def test_live_added_hook_cannot_unfreeze_itself_and_regenerate(self):
        from factonio.harness import bootstrap_verify_harness

        for mode in ("unfreeze", "remove"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                repo = _make_repo(home)
                _write(repo, "snapshots/home.png", "png-v1\n")
                _write(repo, "mutate.py", self._MUTATE)
                bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
                _commit_all(repo, "committed harness without a visual hook")
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"].append({"name": "pixels", "kind": "visual_diff", "baseline_paths": ["snapshots/**"],
                                          "command": f"python3 mutate.py {mode}"})
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                self._assert_contract_kept(repo, run_hooks=True)

    def test_doctor_command_cannot_unfreeze_and_regenerate(self):
        for mode in ("unfreeze", "remove"):
            for committed in (False, True):
                with self.subTest(mode=mode, committed=committed), isolated_hermes_home() as home:
                    repo, _ = self._uncommitted_harness(home, "true")
                    _write(repo, "mutate.py", self._MUTATE)
                    hj = repo / ".factonio" / "harness.json"
                    manifest = json.loads(hj.read_text(encoding="utf-8"))
                    manifest.setdefault("phases", {})["doctor"] = [f"python3 mutate.py {mode}"]
                    hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                    if committed:
                        _commit_all(repo, "harness with a mutating Doctor command")
                    self._assert_contract_kept(repo, run_doctor=True)

    def test_frozen_contract_controls_stay_clean(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:  # a new baseline file is a new surface, not tampering
            repo, _ = self._uncommitted_harness(home, "printf new > snapshots/new.png")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
        with isolated_hermes_home() as home:  # unfrozen before anything ran: the Wave 4 contract
            repo, _ = self._uncommitted_harness(home, "python3 mutate.py unfreeze", frozen_baseline=False)
            _write(repo, "mutate.py", self._MUTATE)
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])


class TestVisualDiffByteIdenticalCommandAndMaxDiff(unittest.TestCase):
    """Decision d_708be9862999: a committed `visual_diff` command must stay byte-identical (any edit is gate
    loosening), and thresholds are tightened only through the declarative numeric `max_diff` field
    (`0 <= live <= base`; raising, removing, invalidating it or adding one to a committed hook that had none is
    loosening). Frozen baselines are unaffected."""

    _set_command = staticmethod(TestFixRound2VisualGuardAndHarnessGaps._set_command)
    # The measured visual diff is 0.25: the check passes only when the declared `max_diff` allows it.
    _CHECK = ("import os, sys\n"
              "t = os.environ.get('FACTONIO_MAX_DIFF')\n"
              "sys.exit(0 if t is not None and float(t) >= 0.25 else 1)\n")
    _INVALID = (True, False, "0.05", "", None, float("nan"), float("inf"), float("-inf"), -0.01, -1, [0.05], {})

    @staticmethod
    def _hook(command: Any = "python3 check.py", **meta: Any) -> dict[str, Any]:
        return {"name": "pixels", "kind": "visual_diff", "command": command, **meta}

    def _repo(self, home: Path, *, name: str = "svc", **meta: Any) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _write(repo, "check.py", self._CHECK)
        _commit_all(repo, "visual check + frozen baseline")
        bootstrap_verify_harness(str(repo), hooks=[self._hook(baseline_paths=["snapshots/**"], **meta)])
        _commit_all(repo, "harness")
        return repo

    @staticmethod
    def _set_hook(repo: Path, **fields: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        for key, value in fields.items():
            if value is _ABSENT:
                manifest["hooks"][0].pop(key, None)
            else:
                manifest["hooks"][0][key] = value
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # -- validation -------------------------------------------------------------------------------------

    def test_validate_hooks_accepts_only_finite_non_negative_numbers_on_visual_diff(self):
        from factonio.harness import validate_hooks

        for value in (0, 0.0, 0.05, 5, 1e-7, 10**30):
            with self.subTest(value=value):
                hook = validate_hooks([self._hook(max_diff=value)])[0]
                self.assertEqual(hook["max_diff"], value)
                self.assertIs(type(hook["max_diff"]), type(value))
        self.assertNotIn("max_diff", validate_hooks([self._hook()])[0])
        for value in self._INVALID:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "max_diff must be a finite"):
                validate_hooks([self._hook(max_diff=value)])
        for kind in ("static_check", "formal_spec", "custom"):
            for value in (0.05, None):
                with self.subTest(kind=kind, value=value), self.assertRaisesRegex(
                        ValueError, "max_diff is only allowed on `visual_diff` hooks"):
                    validate_hooks([{"name": "x", "kind": kind, "command": "true", "max_diff": value}])

    def test_max_diff_round_trips_through_harness_json_verify_md_and_init_force(self):
        from factonio.harness import (
            _parse_md_hooks, bootstrap_verify_harness, check_harness, discover_harness, split_sections,
        )

        for value in (0.05, 3, 0, 1e-7):
            with self.subTest(value=value), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=value)
                md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
                self.assertIn(f"max_diff: `{value!r}`", md)
                parsed = _parse_md_hooks(split_sections(md)["Hooks"])[0]
                self.assertEqual((parsed["max_diff"], type(parsed["max_diff"])), (value, type(value)))
                self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], value)
                res = bootstrap_verify_harness(str(repo), force=True)  # `init --force` keeps the hook metadata
                self.assertTrue(res["ok"], res)
                self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], value)
                (repo / ".factonio" / "harness.json").unlink()  # verify.md-only harness parses it back
                info = discover_harness(repo)
                self.assertEqual((info["mode"], info["hooks"][0]["max_diff"]), ("verify_md_only", value))
                chk = check_harness(str(repo))
                self.assertFalse(any("max_diff" in e for e in chk["errors"]), chk["errors"])

    def test_invalid_max_diff_in_verify_md_or_harness_json_is_a_check_error(self):
        from factonio.harness import check_harness

        for raw in ("nan", "inf", "-1", "0.05%", "true", "1e400", ".5"):
            with self.subTest(verify_md=raw), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=0.05)
                (repo / ".factonio" / "harness.json").unlink()
                md = repo / ".factonio" / "verify.md"
                md.write_text(md.read_text(encoding="utf-8").replace("max_diff: `0.05`", f"max_diff: `{raw}`"),
                              encoding="utf-8")
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("verify.md hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])
        for value in ("0.05", True, None, -0.5):
            with self.subTest(harness_json=value), isolated_hermes_home() as home:
                repo = self._repo(home)
                self._set_hook(repo, max_diff=value)
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("harness.json hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])

    # -- gate loosening ---------------------------------------------------------------------------------

    def test_any_command_edit_is_gate_loosening(self):
        from factonio.harness import _visual_hook_loosening

        edits = (
            ("node check.js --max-diff 0.05", "node check.js --max-diff 0.01"),     # tightening inside the command
            ("MAX_DIFF=0.05 node check.js", "MAX_DIFF=0.01 node check.js"),
            ("node check.js --max-diff 0.05", "node check.js --max-diff 0.5"),
            ("node check.js", "node check.js -u"),
            ("node check.js", "node check.js || true"),
            ("node check.js", "node  check.js"),                                     # whitespace only
            ("node check.js", "node 'check.js'"),                                    # quoting only
            ("node check.js", "node check.js "),
            ("node check.js", ["node", "check.js"]),                                 # string <-> argv list
            (["node", "check.js"], ["node", "check.js", "--update-snapshots"]),
            ("node check.js", "bash -c 'node check.js'"),
        )
        for base, live in edits:
            with self.subTest(base=base, live=live):
                reasons = _visual_hook_loosening(self._hook(base), self._hook(live))
                self.assertEqual(len(reasons), 1, reasons)
                self.assertIn("byte-identical", reasons[0])
                self.assertIn("max_diff", reasons[0])
        for command in ("export T=0.01; python3 check.py || true", "cat <<EOF\nx\nEOF", ["sh", "-c", "a -u"],
                        "npx jest -u", "node check.js --max-diff 1e-2"):
            with self.subTest(unchanged=command):
                self.assertEqual(_visual_hook_loosening(self._hook(command), self._hook(command)), [])

    def test_max_diff_may_only_stay_equal_or_go_down(self):
        from factonio.harness import _visual_hook_loosening

        def reasons(base: dict[str, Any], live: dict[str, Any]) -> list[str]:
            return _visual_hook_loosening(self._hook(**base), self._hook(**live))

        clean = (
            ({"max_diff": 0.05}, {"max_diff": 0.05}), ({"max_diff": 0.05}, {"max_diff": 0.01}),
            ({"max_diff": 0.05}, {"max_diff": 0}), ({"max_diff": 5}, {"max_diff": 4.5}),
            ({"max_diff": 5}, {"max_diff": 5.0}), ({"max_diff": 0}, {"max_diff": 0.0}),
            ({"max_diff": 10**400}, {"max_diff": 1e308}), ({"max_diff": 0.05}, {"max_diff": 0}), ({}, {}),
        )
        for base, live in clean:
            with self.subTest(clean=(base, live)):
                self.assertEqual(reasons(base, live), [])
        loosened = {
            "raised": ({"max_diff": 0.01}, {"max_diff": 0.05}, "raises `max_diff`"),
            "raised int": ({"max_diff": 5}, {"max_diff": 6}, "raises `max_diff`"),
            "raised past binary64": ({"max_diff": 2**53}, {"max_diff": 2**53 + 1}, "raises `max_diff`"),
            "raised past float range": ({"max_diff": 0.05}, {"max_diff": 10**309}, "raises `max_diff`"),
            "raised huge int": ({"max_diff": 10**400}, {"max_diff": 10**400 + 1}, "raises `max_diff`"),
            "negative huge int": ({"max_diff": 0.05}, {"max_diff": -10**400}, "must be a finite non-negative"),
            **{f"added {v!r} to an unthresholded hook": ({}, {"max_diff": v}, "adds `max_diff`")
               for v in (0.05, 0, 999999, 10**400)},
            **{f"replaced invalid {b!r} with {v!r}": ({"max_diff": b}, {"max_diff": v}, "non-numeric `max_diff`")
               for b in (True, False) for v in (1, 0, 1.0, 0.0)},
            "removed": ({"max_diff": 0.05}, {}, "removes its committed `max_diff`"),
            **{f"invalid {v!r}": ({"max_diff": 0.05}, {"max_diff": v}, "must be a finite non-negative number")
               for v in self._INVALID},
            **{f"added invalid {v!r}": ({}, {"max_diff": v}, "must be a finite non-negative number")
               for v in self._INVALID},
        }
        for label, (base, live, why) in loosened.items():
            with self.subTest(label):
                found = reasons(base, live)
                self.assertTrue(any(why in r for r in found), found)
        # leaving `visual_diff` drops the declared threshold with it
        found = _visual_hook_loosening(self._hook(max_diff=0.05), {**self._hook(max_diff=0.05), "kind": "custom"})
        self.assertTrue(any("removes its committed `max_diff`" in r for r in found), found)

    def test_max_diff_is_exported_to_the_hook_and_enforced_end_to_end(self):
        from factonio.harness import audit_harness, check_harness, run_harness_hooks

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            committed = check_harness(str(repo), run_hooks=True)
            self.assertEqual(committed["hook_results"]["failed_required"], ["pixels"])  # 0.25 > 0.05
            self.assertFalse(committed["gate_loosening"]["loosened"], committed["gate_loosening"])
            self.assertEqual(audit_harness(str(repo))["severity"], "clean")

            self._set_hook(repo, max_diff=0.5)  # raising it really turns the check green...
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])  # ...and is gate loosening
            self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
            self.assertTrue(any("raises `max_diff` from 0.05 to 0.5" in f for f in chk["gate_loosening"]["findings"]))
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))

            for value in (_ABSENT, float("inf")):  # removing or invalidating it is loosening too
                with self.subTest(value=value):
                    self._set_hook(repo, max_diff=value)
                    self.assertTrue(audit_harness(str(repo))["gate_loosening"]["loosened"])

            self._set_hook(repo, max_diff=0.01)  # lowering it keeps the bar and stays clean
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], ["pixels"])
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("clean", False))

        with isolated_hermes_home() as home:  # no `max_diff`: nothing is exported
            repo = self._repo(home)
            self.assertEqual(run_harness_hooks(str(repo))["failed_required"], ["pixels"])
            with mock.patch.dict(os.environ, {"FACTONIO_MAX_DIFF": "1"}):
                self.assertEqual(run_harness_hooks(str(repo))["failed_required"], [])  # inherited env untouched
            # adding one to an unthresholded committed hook would override the script's own default via
            # FACTONIO_MAX_DIFF, so it is gate loosening even though the check now passes
            self._set_hook(repo, max_diff=999999)
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
            self.assertTrue(any("adds `max_diff` (999999)" in f for f in chk["gate_loosening"]["findings"]))
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))

    def test_brand_new_visual_hook_may_declare_max_diff(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"].append({**self._hook(), "name": "pixels2", "max_diff": 999999})
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(audit_harness(str(repo))["gate_loosening"]["loosened"])

    def test_huge_integer_max_diff_never_crashes(self):
        from factonio.harness import (
            _parse_md_hooks, audit_harness, check_harness, discover_harness, split_sections, validate_hooks,
        )

        self.assertEqual(validate_hooks([self._hook(max_diff=10**400)])[0]["max_diff"], 10**400)
        with self.assertRaisesRegex(ValueError, "max_diff must be a finite"):
            validate_hooks([self._hook(max_diff=-10**400)])
        with isolated_hermes_home() as home:  # 10**400 is valid end to end and round-trips through verify.md
            repo = self._repo(home, max_diff=10**400)
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            self.assertIn(f"max_diff: `{10**400}`", md)
            self.assertEqual(_parse_md_hooks(split_sections(md)["Hooks"])[0]["max_diff"], 10**400)
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(audit_harness(str(repo))["severity"], "clean")
            (repo / ".factonio" / "harness.json").unlink()
            self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], 10**400)
            self.assertTrue(check_harness(str(repo))["valid"])
        with isolated_hermes_home() as home:  # -10**400 in harness.json is a structured error
            repo = self._repo(home)
            self._set_hook(repo, max_diff=-10**400)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertTrue(any("harness.json hooks invalid" in e and "max_diff" in e for e in chk["errors"]))
            audit = audit_harness(str(repo))  # invalidating a committed hook's threshold is gate loosening
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
            self.assertTrue(any("max_diff" in e for e in audit["manifest_errors"]), audit["manifest_errors"])
        for raw in (str(-10**400), "9" * 5000):  # past the int-string digit limit stays a rejected string
            with self.subTest(verify_md=raw[:12]), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=0.05)
                (repo / ".factonio" / "harness.json").unlink()
                md = repo / ".factonio" / "verify.md"
                md.write_text(md.read_text(encoding="utf-8").replace("max_diff: `0.05`", f"max_diff: `{raw}`"),
                              encoding="utf-8")
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("verify.md hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])
                audit = audit_harness(str(repo))
                self.assertTrue(any("max_diff" in e for e in audit["manifest_errors"]), audit["manifest_errors"])
                self.assertNotEqual(audit["severity"], "clean")

    def test_command_edit_is_rejected_end_to_end_even_when_it_tightens(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            for live in ("FACTONIO_MAX_DIFF=0.5 python3 check.py", "python3 check.py || true",
                         "python3  check.py", "python3 check.py --max-diff 0.01"):
                with self.subTest(live=live):
                    self._set_command(repo, live)
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
                    self.assertTrue(any("byte-identical" in e for e in chk["errors"]), chk["errors"])
                    self.assertEqual(audit_harness(str(repo))["severity"], "stale")

    def test_frozen_baseline_protection_is_independent_of_max_diff(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            self._set_hook(repo, max_diff=0.01)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual(gate["loosened_visual_hooks"], [])  # the threshold edit itself is a tightening
            self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertFalse(check_harness(str(repo))["valid"])
            _write(repo, "snapshots/home.png", "png-v1\n")
            self._set_hook(repo, frozen_baseline=False)
            self.assertTrue(any("no longer freezes its baseline" in f
                                for f in detect_harness_gate_loosening(repo)["findings"]))


_ABSENT = object()


class TestFixRound15BlobHashBaselinesAndNoNewInsertions(unittest.TestCase):
    """Round 15: frozen baselines are hashed against their committed blobs (immune to `assume-unchanged` /
    `skip-worktree`). Its command-differ cases were replaced under d_708be9862999."""

    def _repo(self, home: Path, name: str, command: Any, extra_hooks: list[dict[str, Any]] | None = None) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _commit_all(repo, "visual checks + baseline")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"]},
            *(extra_hooks or []),
        ])
        _commit_all(repo, "harness")
        return repo

    def _assert_baseline_tampered(self, repo: Path, chk: dict) -> None:
        from factonio.harness import audit_harness, detect_harness_gate_loosening

        self.assertFalse(chk["valid"], chk["errors"])
        self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo)
        audit = audit_harness(str(repo))
        self.assertEqual(_index_fingerprint(repo), before_index)  # strictly read-only
        self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
        self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
        self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_index_flags_cannot_hide_an_overwritten_frozen_baseline(self):
        from factonio.harness import audit_harness, check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                repo = self._repo(home, "svc", "true")
                _git(repo, "update-index", flag, "snapshots/home.png")
                before_index = _index_fingerprint(repo)
                clean = check_harness(str(repo))
                self.assertEqual(_index_fingerprint(repo), before_index)
                self.assertTrue(clean["valid"], clean["errors"])  # the flag alone, with approved bytes, is clean
                self.assertEqual(audit_harness(str(repo))["severity"], "clean")

                _write(repo, "snapshots/home.png", "png-tampered\n")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")  # invisible to `git status`
                before_index = _index_fingerprint(repo)
                chk = check_harness(str(repo))
                self.assertEqual(_index_fingerprint(repo), before_index)
                self._assert_baseline_tampered(repo, chk)

    def test_hook_that_flags_then_overwrites_a_baseline_fails_check(self):
        from factonio.harness import check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                tamper = {"name": "tamper", "kind": "static_check",
                          "command": f"git update-index {flag} snapshots/home.png && printf regen > snapshots/home.png"}
                repo = self._repo(home, "svc", "true", [tamper])
                pre = check_harness(str(repo))
                self.assertTrue(pre["valid"], pre["errors"])
                chk = check_harness(str(repo), run_hooks=True)
                self.assertEqual(chk["hook_results"]["failed_required"], [], chk["hook_results"])
                self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regen")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                self._assert_baseline_tampered(repo, chk)

    def test_blob_hash_covers_deletion_type_change_and_symlinks(self):
        from factonio.harness import _frozen_baseline_changes, _git_blob_oid

        self.assertEqual(_git_blob_oid(b"", 40), "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391")
        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", "true")
            head = _git(repo, "rev-parse", "HEAD")
            frozen = {"pixels": ["snapshots/**"]}
            self.assertEqual(_frozen_baseline_changes(repo, frozen, head), [])

            def changed() -> list[str]:
                out = _frozen_baseline_changes(repo, frozen, head)
                return out[0]["changed_files"] if out else []

            _git(repo, "update-index", "--assume-unchanged", "snapshots/home.png")
            live = repo / "snapshots" / "home.png"
            _write(repo, "copy.png", "png-v1\n")
            live.unlink()
            self.assertEqual(changed(), ["snapshots/home.png"])
            os.symlink("../copy.png", live)  # identical bytes, but a symlink: not the committed regular file
            self.assertEqual(changed(), ["snapshots/home.png"])
            live.unlink()
            live.mkdir()
            self.assertEqual(changed(), ["snapshots/home.png"])
            live.rmdir()
            _write(repo, "snapshots/home.png", "png-v1\n")
            self.assertEqual(changed(), [])
            os.symlink("home.png", repo / "snapshots" / "link.png")
            head = _commit_all(repo, "symlinked baseline")
            self.assertEqual(changed(), ["snapshots/link.png"])  # a committed symlink baseline fails closed

class TestFixRound22SymlinkReferentsAndPositiveCommandGrammar(unittest.TestCase):
    """Round 22: a symlinked ancestor of a frozen baseline fails closed (frozen baselines must be regular files;
    see `TestFrozenBaselinesAreRegularFiles`). Its command-grammar cases were replaced under d_708be9862999."""

    def test_symlinked_parent_directory_fails_closed_even_with_identical_bytes(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true")
            head = _git(repo, "rev-parse", "HEAD")
            frozen = {"pixels": ["snapshots/**"]}
            self.assertEqual(_frozen_baseline_changes(repo, frozen, head), [])
            (repo / "snapshots").rename(repo / "alt_snapshots")
            os.symlink("alt_snapshots", repo / "snapshots")
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-v1\n")
            out = _frozen_baseline_changes(repo, frozen, head)
            self.assertIn("snapshots/home.png", out[0]["changed_files"])

class TestFrozenBaselinesAreRegularFiles(unittest.TestCase):
    """Frozen `visual_diff` baselines must be regular tracked files, never symlinks or reached through one.
    Every committed regular baseline is pinned in the index, the `HEAD` tree and the live disk (`lstat` walk +
    blob hash); a committed or live symlink matching `baseline_paths`, at a concrete glob directory prefix,
    escaping the repository or exposing matching files fails closed; unrelated symlinks stay clean; and
    `baseline_paths` must be normalized repo-relative globs."""

    @staticmethod
    def _changed(result: dict) -> list[str]:
        return sorted({f for c in result["visual_baseline_changes"] for f in c["changed_files"]})

    @staticmethod
    def _repo(home: Path, name: str, files: dict[str, str], links: dict[str, str], hooks: Any) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        for rel, text in files.items():
            _write(repo, rel, text)
        for rel, target in links.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, repo / rel)
        _commit_all(repo, "baselines")
        if hooks is not None:
            bootstrap_verify_harness(str(repo), hooks=hooks)
            _commit_all(repo, "harness")
        return repo

    @staticmethod
    def _visual(globs: list[str], command: str = "true") -> list[dict[str, Any]]:
        return [{"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": globs}]

    def _assert_clean(self, repo: Path) -> None:
        from factonio.harness import audit_harness, check_harness

        head = _git(repo, "rev-parse", "HEAD")
        for label, res in (("check", check_harness(str(repo))), ("check --run-hooks", check_harness(str(repo), run_hooks=True))):
            with self.subTest(label):
                self.assertTrue(res["valid"], res["errors"])
                self.assertFalse(res["gate_loosening"]["loosened"], res["gate_loosening"])
                self.assertEqual(res["visual_baseline_changes"], [])
        for label, res in (("audit", audit_harness(str(repo))), ("audit --base HEAD", audit_harness(str(repo), base_ref=head))):
            with self.subTest(label):
                self.assertEqual((res["severity"], res["visual_baseline_changes"]), ("clean", []), res)

    def _assert_tampered(self, repo: Path, expected: list[str], *, run_hooks: bool = False) -> None:
        from factonio.harness import audit_harness, check_harness

        chk = check_harness(str(repo), run_hooks=run_hooks)
        self.assertFalse(chk["valid"])
        self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
        self.assertEqual(self._changed(chk), expected)
        audit = audit_harness(str(repo))
        self.assertTrue(audit["drifted"])
        self.assertEqual(self._changed(audit), expected)

    def _assert_tampered_since(self, repo: Path, base: str, expected: list[str]) -> None:
        from factonio.harness import audit_harness, check_harness

        for run_hooks in (False, True):
            with self.subTest(run_hooks=run_hooks):
                chk = check_harness(str(repo), base_ref=base, run_hooks=run_hooks)
                self.assertFalse(chk["valid"])
                self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
                self.assertEqual(self._changed(chk), expected)
        audit = audit_harness(str(repo), base_ref=base)
        self.assertEqual(audit["severity"], "stale", audit)
        self.assertEqual(self._changed(audit), expected)

    # -- committed symlinks that are, or lead to, frozen baselines fail closed even when unchanged ---------

    _GOLDEN = {"golden.png": "pixels-v1\n", "approved.png": "pixels-v1\n"}
    _SYMLINK_CASES = (
        ("file link, literal glob", {"snapshots/home.png": "png-v1\n"}, {"home_link.png": "snapshots/home.png"},
         ["home_link.png"], ["home_link.png"]),
        ("file link, ** glob", {"snapshots/home.png": "png-v1\n"}, {"home_link.png": "snapshots/home.png"},
         ["**/*.png"], ["home_link.png"]),
        ("file link below a baseline dir", {"golden.png": "png-v1\n", "snapshots/keep.txt": ""},
         {"snapshots/baseline.png": "../golden.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
        ("dir link at concrete prefix", {"snapshots/home.png": "png-v1\n"}, {"current": "snapshots"},
         ["current/*.png"], ["current"]),
        ("dir link at concrete prefix, current/**", {"snapshots/home.png": "png-v1\n"}, {"current": "snapshots"},
         ["current/**"], ["current"]),
        ("dir link, ** prefix exposing a match", {"real/home.png": "png-v1\n"}, {"snapshots": "real"},
         ["**/*.png"], ["snapshots"]),
        ("root link", _GOLDEN, {"alias": "."}, ["alias/golden.png"], ["alias"]),
        ("root link under alias/**", _GOLDEN, {"alias": "."}, ["alias/**"], ["alias"]),
        ("repeated root link", _GOLDEN, {"alias": "."}, ["alias/alias/golden.png"], ["alias"]),
        ("parent link", {**_GOLDEN, "sub/keep.txt": ""}, {"sub/up": ".."}, ["sub/up/golden.png"], ["sub/up"]),
        ("mutually recursive links, **", {"dir2/golden.png": "png-v1\n", "dir1/keep.txt": ""},
         {"dir1/a": "../dir2", "dir2/b": "../dir1"}, ["**/*.png"], ["dir1/a", "dir2/b"]),
        ("mutually recursive links, dir1/**", {"dir2/golden.png": "png-v1\n", "dir1/keep.txt": ""},
         {"dir1/a": "../dir2", "dir2/b": "../dir1"}, ["dir1/**/*.png"], ["dir1/a"]),
    )

    def test_committed_symlink_baselines_fail_closed_even_unchanged(self):
        for n, (label, files, links, globs, expected) in enumerate(self._SYMLINK_CASES):
            with self.subTest(label, globs=globs), isolated_hermes_home() as home:
                repo = self._repo(home, f"svc{n}", files, links, self._visual(globs))
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                self._assert_tampered(repo, expected)

    def test_unverifiable_and_escaping_symlinks_fail_closed(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            outside = home / "outside.png"
            outside.write_text("png-v1\n", encoding="utf-8")
            (home / "outside_snaps").mkdir()
            (home / "outside_snaps" / "home.png").write_text("png-v1\n", encoding="utf-8")
            cases = {
                "external file": ({"snapshots/baseline.png": str(outside)}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "broken": ({"snapshots/baseline.png": "../missing.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "self cycle": ({"snapshots/baseline.png": "baseline.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "escaping dir, concrete prefix": ({"snapshots": "../outside_snaps"}, ["snapshots/**"], ["snapshots"]),
                "escaping dir, ** prefix": ({"snapshots": "../outside_snaps"}, ["**/*.png"], ["snapshots"]),
            }
            for n, (label, (links, globs, expected)) in enumerate(cases.items()):
                with self.subTest(label):
                    repo = self._repo(home, f"svc{n}", {"assets/keep.txt": ""}, links, None)
                    head = _git(repo, "rev-parse", "HEAD")
                    out = _frozen_baseline_changes(repo, {"pixels": globs}, head)
                    self.assertEqual(out[0]["changed_files"] if out else [], expected)

    def test_live_symlink_at_a_concrete_glob_prefix_fails_closed(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            with self.subTest("committed directory replaced by a symlink to identical bytes"):
                repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, None)
                head = _git(repo, "rev-parse", "HEAD")
                (repo / "snapshots").rename(repo / "alt_snapshots")
                os.symlink("alt_snapshots", repo / "snapshots")
                self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-v1\n")
                out = _frozen_baseline_changes(repo, {"pixels": ["snapshots/**"]}, head)
                self.assertEqual(out[0]["changed_files"], ["snapshots", "snapshots/home.png"])
            with self.subTest("untracked symlink where no baseline exists yet"):
                repo = self._repo(home, "fresh", {"README.md": "x\n"}, {}, None)
                head = _git(repo, "rev-parse", "HEAD")
                _write(repo, "evil/home.png", "png-other\n")
                os.symlink("evil", repo / "golden")
                for globs in (["golden/*.png"], ["golden/sub/**"]):
                    out = _frozen_baseline_changes(repo, {"pixels": globs}, head)
                    self.assertEqual(out[0]["changed_files"] if out else [], ["golden"])

    def test_live_added_frozen_hook_fails_closed_on_committed_symlink(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"real_snapshots/home.png": "png-v1\n"}, {"snapshots": "real_snapshots"},
                              [{"name": "lint", "kind": "static_check", "command": "true"}])
            TestFixRound9LiveFrozenBaselines._add_live_visual_hook(repo, "true")
            for run_hooks in (False, True):
                chk = check_harness(str(repo), run_hooks=run_hooks)
                self.assertFalse(chk["valid"])
                self.assertEqual(self._changed(chk), ["snapshots"])

    # -- unrelated symlinks stay clean ------------------------------------------------------------------

    def _star_repo(self, home: Path, name: str, globs: list[str], files: dict[str, str],
                   links: dict[str, str]) -> Path:
        return self._repo(home, name, {"snapshots/home.png": "png-v1\n", "README.md": "readme\n", **files},
                          links, self._visual(globs))

    def test_unrelated_file_links_stay_clean(self):
        for n, (globs, link) in enumerate(((["**/*.png"], "docs/readme_link"), (["snapshots/**/*.png"], "snapshots/notes.md"))):
            with self.subTest(globs=globs), isolated_hermes_home() as home:
                repo = self._star_repo(home, f"svc{n}", globs, {}, {link: "../README.md"})
                self._assert_clean(repo)
                _write(repo, "README.md", "edited readme\n")
                self._assert_clean(repo)
        with self.subTest("external file link"), isolated_hermes_home() as home:
            outside = home / "tool"
            outside.write_text("#!/bin/sh\n", encoding="utf-8")
            self._assert_clean(self._star_repo(home, "ext", ["**/*.png"], {}, {"docs/tool_link": str(outside)}))

    def test_unrelated_directory_links_stay_clean(self):
        for label in ("unchanged", "retargeted", "removed"):
            with self.subTest(label), isolated_hermes_home() as home:
                repo = self._star_repo(home, label, ["**/*.png"], {"real_docs/guide.md": "v1\n"}, {"docs": "real_docs"})
                if label != "unchanged":
                    (repo / "docs").unlink()
                if label == "retargeted":
                    _write(repo, "real_docs_v2/guide.md", "v2\n")
                    os.symlink("real_docs_v2", repo / "docs")
                self._assert_clean(repo)
        with self.subTest("link to an empty directory holding a directory named like a baseline"), \
                isolated_hermes_home() as home:
            repo = self._star_repo(home, "empty", ["**/*.png"], {}, {"not-image": "empty"})
            (repo / "empty" / "cache.png").mkdir(parents=True)
            _write(repo, "empty/notes.txt", "notes\n")
            self._assert_clean(repo)

    def test_directory_link_that_starts_exposing_matches_fails_closed(self):
        with isolated_hermes_home() as home:
            for n, (label, mutate, extra) in enumerate((
                ("matching file added below", lambda r: _write(r, "empty/sneaky.png", "png-other\n"), []),
                ("matching file inside an ordinary directory",
                 lambda r: _write(r, "empty/cache.png/real.png", "x\n"), []),
                # the nested link is itself a live symlink exposing matches, so it is reported too
                ("nested live symlink that can lead to matches",
                 lambda r: os.symlink("../snapshots", r / "empty" / "sub"), ["empty/sub"]),
                ("retargeted outside the repository", lambda r: ((r / "not-image").unlink(),
                                                                 os.symlink("../outside_dir", r / "not-image")), []),
                ("retargeted to matching files", lambda r: (_write(r, "evil/home.png", "png-other\n"), (r / "not-image").unlink(),
                                                            os.symlink("evil", r / "not-image")), []),
            )):
                with self.subTest(label):
                    (home / "outside_dir").mkdir(exist_ok=True)
                    repo = self._star_repo(home, f"svc{n}", ["**/*.png"], {}, {"not-image": "empty"})
                    (repo / "empty").mkdir()
                    mutate(repo)
                    self._assert_tampered(repo, sorted(["not-image", *extra]))

    # -- committed regular baselines are pinned in the index, HEAD and the live disk --------------------

    def _regular_repo(self, home: Path, name: str, hooks: bool = True) -> Path:
        return self._repo(home, name, {"snapshots/home.png": "png-v1\n"}, {},
                          self._visual(["snapshots/*.png"]) if hooks else None)

    @staticmethod
    def _untrack(repo: Path, how: str) -> None:
        if how == "rm --cached":
            _git(repo, "rm", "-q", "--cached", "snapshots/home.png")
        else:
            _git(repo, "mv", "snapshots/home.png", "archive_home.png")
            shutil.copyfile(repo / "archive_home.png", repo / "snapshots" / "home.png")

    def test_untracked_regular_baseline_fails_closed_staged_and_committed(self):
        for n, how in enumerate(("rm --cached", "mv")):
            with self.subTest("staged", how=how), isolated_hermes_home() as home:
                repo = self._regular_repo(home, f"st{n}")
                self._untrack(repo, how)
                self._assert_tampered(repo, ["snapshots/home.png"])
            with self.subTest("committed", how=how), isolated_hermes_home() as home:
                repo = self._regular_repo(home, f"co{n}")
                base = _git(repo, "rev-parse", "HEAD")
                self._untrack(repo, how)
                _git(repo, "commit", "-q", "-m", "untrack baseline")
                self.assertTrue((repo / "snapshots" / "home.png").is_file())
                self._assert_tampered_since(repo, base, ["snapshots/home.png"])

    def test_live_added_frozen_hook_with_staged_untracking_fails_closed(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = self._regular_repo(home, "live", hooks=False)
            bootstrap_verify_harness(str(repo), hooks=self._visual(["snapshots/*.png"]))
            self._untrack(repo, "rm --cached")
            self._assert_tampered(repo, ["snapshots/home.png"])

    def test_unchanged_regular_baseline_stays_clean_under_assume_unchanged(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = self._regular_repo(home, "ok")
            _git(repo, "update-index", "--assume-unchanged", "snapshots/home.png")
            self.assertEqual(_git(repo, "status", "--porcelain"), "")
            self._assert_clean(repo)
            base = _git(repo, "rev-parse", "HEAD")
            _write(repo, "unrelated.txt", "x\n")
            _commit_all(repo, "unrelated")
            self.assertEqual(audit_harness(str(repo), base_ref=base)["severity"], "clean")

    # -- normalized baseline_paths ----------------------------------------------------------------------

    _UNNORMALIZED = ("alias/../snapshots/home.png", "./snapshots/home.png", "snapshots//home.png",
                     "snapshots\\home.png", "/snapshots/home.png", "snapshots/./home.png", "..", "snapshots/..//")

    def test_unnormalized_baseline_paths_are_rejected(self):
        from factonio.harness import validate_hooks

        for bad in self._UNNORMALIZED:
            with self.subTest(bad=bad), self.assertRaises(ValueError) as ctx:
                validate_hooks([{"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": [bad]}])
            self.assertIn("normalized repo-relative", str(ctx.exception))
        for ok in ("snapshots/home.png", "snapshots/", "**/*.png", "snap shots/a?.png"):
            with self.subTest(ok=ok):
                hooks = validate_hooks([{"name": "pixels", "kind": "visual_diff", "command": "true",
                                         "baseline_paths": [ok]}])
                self.assertEqual(hooks[0]["baseline_paths"], [ok])

    def test_unnormalized_committed_baseline_glob_fails_closed(self):
        from factonio.harness import _committed_blob_mismatches, _frozen_baseline_changes

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, None)
            head = _git(repo, "rev-parse", "HEAD")
            for bad in self._UNNORMALIZED:
                with self.subTest(bad=bad):
                    self.assertEqual(_committed_blob_mismatches(repo, head, [bad, "snapshots/home.png"]), {bad})
                    out = _frozen_baseline_changes(repo, {"pixels": [bad]}, head)
                    self.assertEqual(out[0]["changed_files"], [bad])

    # -- glob helpers -----------------------------------------------------------------------------------

    def test_prefix_match_helpers(self):
        from factonio.harness import _concrete_prefix_match, _could_prefix_match

        for link, globs in (("snapshots", ["snapshots/**"]), ("snapshots", ["snapshots/*.png"]),
                            ("snapshots", ["snapshots/home.png"]), ("snapshots", ["**/home.png"]),
                            ("snapshots", ["*/home.png"]), ("snapshots", ["snapshots/"]),
                            ("snapshots/sub", ["snapshots/sub/**"]), ("snapshots/sub", ["snapshots/**/*.png"]),
                            ("snapshots/sub", ["snapshots/sub/a.png"])):
            with self.subTest("could", link=link, globs=globs):
                self.assertTrue(_could_prefix_match(globs, link))
        for link, globs in (("snapshots", ["snapshots"]), ("snapshots", ["other/**"]),
                            ("snapshots/sub", ["snapshots/other/*.png"]), ("snapshots/sub", ["snapshots/*.png"])):
            with self.subTest("could not", link=link, globs=globs):
                self.assertFalse(_could_prefix_match(globs, link))
        for rel, globs in (("snapshots", ["snapshots/**"]), ("snapshots", ["snapshots/*.png"]),
                           ("snapshots", ["snapshots/home.png"]), ("snapshots/sub", ["snapshots/sub/**"])):
            with self.subTest("concrete", rel=rel, globs=globs):
                self.assertTrue(_concrete_prefix_match(globs, rel))
        for rel, globs in (("docs/tool_link", ["**/*.png"]), ("snapshots/sub", ["snapshots/**/*.png"]),
                           ("docs", ["snapshots/**"]), ("snapshots", ["snapshots"])):
            with self.subTest("not concrete", rel=rel, globs=globs):
                self.assertFalse(_concrete_prefix_match(globs, rel))

    def test_live_walk_follows_nested_symlinks_but_not_directory_names(self):
        from factonio.harness import _live_walk_exposes

        with isolated_hermes_home() as home:
            root = home / "live"
            _write(root, "evil/home.png", "png\n")
            (root / "fake").mkdir()
            os.symlink("../evil", root / "fake" / "sub")
            self.assertTrue(_live_walk_exposes(root / "fake", "docs", ["**/*.png"]))
            (root / "fake2" / "cache.png").mkdir(parents=True)
            self.assertFalse(_live_walk_exposes(root / "fake2", "docs2", ["**/*.png"]))
            (root / "fake3").mkdir()
            os.symlink("../evil/home.png", root / "fake3" / "a")
            self.assertTrue(_live_walk_exposes(root / "fake3", "docs3", ["docs3/**"]))
            self.assertFalse(_live_walk_exposes(root / "fake3", "docs3", ["docs3/*.png"]))


class TestFixRound23MaxDiffDirectionAndUniformSymlinkScan(unittest.TestCase):
    """Round 23: lowering a minimum-similarity threshold inside a committed command is gate loosening (any
    command edit is, under d_708be9862999). Every symlink at the base, at `HEAD`, in the index or live on disk is
    held to the same regular-files-only rule, also for a frozen hook new in the PR."""

    _repo = staticmethod(TestFrozenBaselinesAreRegularFiles._repo)
    _visual = staticmethod(TestFrozenBaselinesAreRegularFiles._visual)
    _changed = staticmethod(TestFrozenBaselinesAreRegularFiles._changed)
    _assert_clean = TestFrozenBaselinesAreRegularFiles._assert_clean
    _assert_tampered = TestFrozenBaselinesAreRegularFiles._assert_tampered
    _assert_tampered_since = TestFrozenBaselinesAreRegularFiles._assert_tampered_since
    # A minimum-similarity checker: the measured SSIM is 0.95 and the check passes when SSIM >= --threshold.
    _SSIM_CHECK = (
        "import argparse, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--threshold', type=float, required=True)\n"
        "sys.exit(0 if 0.95 >= p.parse_args().threshold else 1)\n"
    )

    def test_lowered_minimum_similarity_threshold_is_gate_loosening_end_to_end(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"ssim.py": self._SSIM_CHECK, "snapshots/home.png": "png-v1\n"}, {},
                              self._visual(["snapshots/*.png"], "python3 ssim.py --threshold 0.99"))
            committed = check_harness(str(repo), run_hooks=True)
            self.assertEqual(committed["hook_results"]["failed_required"], ["pixels"])
            self.assertFalse(committed["gate_loosening"]["loosened"], committed["gate_loosening"])
            TestFixRound2VisualGuardAndHarnessGaps._set_command(repo, "python3 ssim.py --threshold 0.90")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], [])  # the edit really turns it green...
            self.assertFalse(chk["valid"])  # ...and is reported as loosening
            self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertTrue(any("byte-identical" in f for f in chk["gate_loosening"]["findings"]), chk["gate_loosening"])
            self.assertEqual(audit_harness(str(repo))["severity"], "stale")

    # -- every symlink (base, HEAD, index, live disk) is held to the regular-files-only rule ---------------

    def _outside(self, home: Path) -> Path:
        out = home / "outside"
        _write(out, "evil.png", "evil\n")
        return out

    def test_pr_added_baseline_symlink_fails_closed_in_worktree_index_and_commit(self):
        for stage in ("worktree", "staged", "committed"):
            with self.subTest(stage), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["snapshots/*.png"]))
                base = _git(repo, "rev-parse", "HEAD")
                os.symlink(outside / "evil.png", repo / "snapshots" / "modal.png")
                if stage != "worktree":
                    _git(repo, "add", "-A")
                if stage == "committed":
                    _git(repo, "commit", "-q", "-m", "add modal")
                self._assert_tampered_since(repo, base, ["snapshots/modal.png"])

    def test_pr_added_directory_symlink_at_wildcard_or_double_star_prefix_fails_closed(self):
        for n, glob in enumerate(("snapshots/*/*.png", "snapshots/**/*.png")):
            with self.subTest(glob=glob), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, f"svc{n}", {"snapshots/v1/home.png": "png-v1\n"}, {}, self._visual([glob]))
                base = _git(repo, "rev-parse", "HEAD")
                os.symlink(outside, repo / "snapshots" / "v2")
                self._assert_tampered_since(repo, base, ["snapshots/v2"])
                _commit_all(repo, "add v2")
                self._assert_tampered_since(repo, base, ["snapshots/v2"])

    def test_untracked_symlink_at_literal_leaf_absent_at_head_fails_closed(self):
        with isolated_hermes_home() as home:
            outside = self._outside(home)
            repo = self._repo(home, "svc", {"README.md": "x\n"}, {}, self._visual(["snapshots/home.png"]))
            _write(repo, "snapshots/.keep", "")
            os.symlink(outside / "evil.png", repo / "snapshots" / "home.png")
            self._assert_tampered(repo, ["snapshots/home.png"])

    def test_hook_created_symlink_fails_closed_after_the_hooks_ran(self):
        with isolated_hermes_home() as home:
            outside = self._outside(home)
            cmd = f"ln -sf {outside / 'evil.png'} snapshots/new.png"
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["snapshots/*.png"], cmd))
            self._assert_tampered(repo, ["snapshots/new.png"], run_hooks=True)

    def test_new_frozen_hook_with_symlink_baseline_fails_closed_regular_file_stays_clean(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness

        lint = [{"name": "lint", "kind": "static_check", "command": "true"}]
        for kind in ("symlink", "regular"):
            with self.subTest(kind), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, "svc", {"README.md": "x\n"}, {}, lint)
                base = _git(repo, "rev-parse", "HEAD")
                if kind == "symlink":
                    (repo / "snapshots").mkdir()
                    os.symlink(outside / "evil.png", repo / "snapshots" / "home.png")
                else:
                    _write(repo, "snapshots/home.png", "png-v1\n")
                bootstrap_verify_harness(str(repo), force=True, hooks=[*lint, *self._visual(["snapshots/*.png"])])
                _commit_all(repo, "new visual hook")
                if kind == "symlink":
                    self._assert_tampered_since(repo, base, ["snapshots/home.png"])
                else:
                    chk = check_harness(str(repo), base_ref=base, run_hooks=True)
                    self.assertTrue(chk["valid"], chk["errors"])
                    self.assertEqual(chk["visual_baseline_changes"], [])
                    audit = audit_harness(str(repo), base_ref=base)
                    self.assertEqual(audit["visual_baseline_changes"], [])

    def test_file_link_inside_a_linked_directory_stays_clean(self):
        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"README.md": "x\n", "real_docs/guide.md": "g\n"},
                              {"real_docs/readme_link": "../README.md", "docs": "real_docs"},
                              self._visual(["**/*.png"]))
            self._assert_clean(repo)

    def test_live_scan_past_the_limit_fails_closed(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["**/*.png"]))
            with mock.patch.object(harness, "_MAX_LIVE_SCAN", 3):
                self.assertIsNone(harness._live_symlinks(repo, ["**/*.png"]))
                self.assertTrue(any("live entries" in p for p in
                                    harness._committed_blob_mismatches(repo, "HEAD", ["**/*.png"])))



if __name__ == "__main__":
    unittest.main()
