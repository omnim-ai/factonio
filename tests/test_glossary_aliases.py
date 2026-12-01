"""Additive `max_retries` / `--max-retries` alias, canonical `models --phase`, and GLOSSARY.md copy on every surface."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import re
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

RETIRED = ("Implementation", "Definition", "Diff Check", "Black-Box", "Phase 1b", "Phase 3a", "Phase 3b",
           "fix round", "repair loop", "work unit", "verify panel", "decision trail")
INVALID = (None, True, False, 0, -1, 1.5, "3", "abc", [3])


class _FakeCtx:
    def __init__(self) -> None:
        self.cli: dict[str, Any] = {}
        self.tools: dict[str, dict[str, Any]] = {}

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"help": help, "setup_fn": setup_fn, "handler_fn": handler_fn}

    def register_tool(self, *, name: str, toolset: str, schema: dict, handler: Any) -> None:
        self.tools[name] = {"schema": schema, "handler": handler}


def _local(home: Path, name: str = "sample") -> Path:
    local = home / "dev" / name
    (local / ".git").mkdir(parents=True, exist_ok=True)
    return local


def _register(home: Path, **kw: Any) -> dict:
    from factonio.repos import add_repo

    return add_repo("acme/sample", local_path=str(_local(home)), clone=False, inspect_remote=False, **kw)


def _store_path(home: Path) -> Path:
    return home / "plugin-data" / "factonio" / "repos.json"


def _store_bytes(home: Path) -> bytes:
    path = _store_path(home)
    return path.read_bytes() if path.exists() else b""


def _entry(home: Path) -> dict:
    return json.loads(_store_path(home).read_text(encoding="utf-8"))["acme-sample"]


def _seed_shadow(home: Path, max_retries: int = 9) -> None:
    """Simulate an external edit that left a stale higher-precedence `max_retries` in repos.json."""
    data = json.loads(_store_path(home).read_text(encoding="utf-8"))
    data["acme-sample"]["max_retries"] = max_retries
    _store_path(home).write_text(json.dumps(data), encoding="utf-8")


def _no_gh(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError(f"gh must not run: {args}")


class TestRegistryAlias(unittest.TestCase):
    def test_update_accepts_either_alias_and_pops_shadow(self):
        from factonio.config import resolve_repo_max_retries
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home)
            for kwargs, expected in (({"max_retries": 5}, 5), ({"max_fix_rounds": 6}, 6),
                                     ({"max_fix_rounds": 7, "max_retries": 7}, 7)):
                with self.subTest(kwargs=kwargs):
                    _seed_shadow(home)
                    res = update_repo("acme/sample", **kwargs)
                    self.assertEqual(res["updated_fields"], ["max_fix_rounds"])
                    entry = _entry(home)
                    self.assertEqual(entry["max_fix_rounds"], expected)
                    self.assertNotIn("max_retries", entry)
                    self.assertNotIn("max_retries", res["repo"])
                    self.assertEqual(resolve_repo_max_retries(entry), expected)

    def test_update_fails_closed_with_zero_writes(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home)
            before = _store_bytes(home)
            cases = [{"max_retries": bad} for bad in INVALID] + [{"max_fix_rounds": bad} for bad in INVALID]
            cases += [{"max_fix_rounds": 2, "max_retries": 3}, {"max_fix_rounds": 2, "max_retries": None},
                      {"merge_policy": "ask", "max_fix_rounds": 2, "max_retries": 4}]
            for kwargs in cases:
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError) as ctx:
                    update_repo("acme/sample", **kwargs)
                self.assertTrue(re.search(r"max_fix_rounds|max_retries", str(ctx.exception)))
            self.assertEqual(_store_bytes(home), before)

    def test_conflict_message_names_both_fields(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home)
            with self.assertRaisesRegex(ValueError, r"max_fix_rounds \(2\) and max_retries \(3\) conflict"):
                update_repo("acme/sample", max_fix_rounds=2, max_retries=3)

    def test_add_accepts_alias_and_persists_canonical_key(self):
        with isolated_hermes_home() as home:
            res = _register(home, max_retries=4)
            self.assertEqual(res["repo"]["max_fix_rounds"], 4)
            self.assertNotIn("max_retries", _entry(home))
            _seed_shadow(home)
            _register(home, max_fix_rounds=5, max_retries=5)
            entry = _entry(home)
            self.assertEqual(entry["max_fix_rounds"], 5)
            self.assertNotIn("max_retries", entry)

    def test_add_without_alias_inherits_existing_limit(self):
        with isolated_hermes_home() as home:
            _register(home, max_fix_rounds=6)
            self.assertEqual(_register(home)["repo"]["max_fix_rounds"], 6)
            self.assertEqual(_register(home, merge_policy="ask")["repo"]["max_fix_rounds"], 6)

    def test_add_fails_closed_before_any_gh_call_or_write(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home, mock.patch("factonio.repos._run_gh", side_effect=_no_gh):
            local = _local(home)
            cases = [{"max_retries": bad} for bad in INVALID] + [{"max_fix_rounds": bad} for bad in INVALID]
            cases.append({"max_fix_rounds": 2, "max_retries": 3})
            for kwargs in cases:
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    add_repo("acme/sample", local_path=str(local), clone=True, inspect_remote=True, **kwargs)
            self.assertFalse(_store_path(home).exists())

    def test_editable_fields_include_alias(self):
        from factonio.repos import EDITABLE_REPO_FIELDS

        self.assertIn("max_retries", EDITABLE_REPO_FIELDS)
        self.assertIn("max_fix_rounds", EDITABLE_REPO_FIELDS)


def _tools() -> dict[str, dict[str, Any]]:
    from factonio.agent_tools import register_tools

    ctx = _FakeCtx()
    register_tools(ctx)
    return ctx.tools


def _call(tools: dict, name: str, args: dict) -> dict:
    return json.loads(tools[name]["handler"](args))


class TestAgentToolAlias(unittest.TestCase):
    def test_tool_names_are_stable(self):
        try:
            import hermes_yaml as yaml
        except ImportError:
            import yaml
        manifest = yaml.safe_load((PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["provides_tools"]), 17)
        self.assertEqual(sorted(_tools()), sorted(manifest["provides_tools"]))

    def test_schemas_expose_alias(self):
        tools = _tools()
        for name in ("factonio_add_repo", "factonio_update_repo"):
            props = tools[name]["schema"]["parameters"]["properties"]
            self.assertEqual(props["max_retries"]["type"], "integer")
            self.assertEqual(props["max_retries"]["minimum"], 1)
            self.assertIn("max_fix_rounds", props["max_retries"]["description"])

    def test_update_tool_alias_and_fail_closed(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home)
            _seed_shadow(home)
            res = _call(tools, "factonio_update_repo", {"repo": "acme/sample", "max_retries": 4})
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["updated_fields"], ["max_fix_rounds"])
            self.assertEqual(_entry(home)["max_fix_rounds"], 4)
            self.assertNotIn("max_retries", _entry(home))
            before = _store_bytes(home)
            cases = [{key: bad} for key in ("max_retries", "max_fix_rounds") for bad in INVALID]
            cases += [{"max_fix_rounds": 2, "max_retries": 3}, {"max_fix_rounds": 4, "max_retries": None}]
            for extra in cases:
                with self.subTest(extra=extra):
                    res = _call(tools, "factonio_update_repo", {"repo": "acme/sample", **extra})
                    self.assertFalse(res["ok"])
                    self.assertTrue(res["error"])
            self.assertEqual(_store_bytes(home), before)

    def test_add_tool_forwards_by_key_presence(self):
        tools = _tools()
        with isolated_hermes_home() as home, mock.patch("factonio.repos._run_gh", side_effect=_no_gh):
            local = str(_local(home))
            cases = [{"max_retries": bad} for bad in INVALID] + [{"max_fix_rounds": bad} for bad in INVALID]
            cases.append({"max_fix_rounds": 2, "max_retries": 3})
            for extra in cases:
                with self.subTest(extra=extra):
                    res = _call(tools, "factonio_add_repo", {"repo": "acme/sample", "local_path": local, **extra})
                    self.assertFalse(res["ok"])
            self.assertFalse(_store_path(home).exists())

        with isolated_hermes_home() as home, mock.patch("factonio.repos.inspect_github_repo", return_value={
            "repo": "acme/sample", "url": "https://github.com/acme/sample", "default_branch": "main",
            "required_checks": [], "has_required_checks": False,
        }):
            res = _call(tools, "factonio_add_repo",
                        {"repo": "acme/sample", "local_path": str(_local(home)), "clone": False, "max_retries": 2})
            self.assertTrue(res["ok"], res)
            self.assertEqual(_entry(home)["max_fix_rounds"], 2)

    def test_tool_copy_uses_glossary_terms(self):
        def texts(node: Any) -> list[str]:
            if isinstance(node, dict):
                own = [node["description"]] if isinstance(node.get("description"), str) else []
                return own + [t for v in node.values() for t in texts(v)]
            if isinstance(node, list):
                return [t for v in node for t in texts(v)]
            return []

        for name, tool in _tools().items():
            for text in texts(tool["schema"]):
                for retired in RETIRED:
                    self.assertNotIn(retired, text, f"{name}: retired {retired!r} in {text!r}")
        descriptions = " ".join(t["schema"]["description"] for t in _tools().values())
        for term in ("Build Card", "Code Check", "Behavior Check", "Verification Panel", "Workstream", "Unit"):
            self.assertIn(term, descriptions)


class _Cli:
    def __init__(self) -> None:
        from factonio.commands import register_cli

        ctx = _FakeCtx()
        register_cli(ctx, PLUGIN_ROOT)
        self.entry = ctx.cli["factonio"]
        self.parser = argparse.ArgumentParser(prog="hermes factonio")
        self.entry["setup_fn"](self.parser)

    def __call__(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.entry["handler_fn"](self.parser.parse_args(list(argv)))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    def subcommands(self) -> list[str]:
        action = next(a for a in self.parser._actions if isinstance(a, argparse._SubParsersAction))
        return sorted(action.choices)


class TestCliAlias(unittest.TestCase):
    def test_update_and_edit_accept_alias(self):
        with isolated_hermes_home() as home:
            _register(home)
            run = _Cli()
            _seed_shadow(home)
            code, out, err = run("update", "acme/sample", "--max-retries", "5")
            self.assertEqual(code, 0, err)
            self.assertIn("Max retries: 5", out)
            self.assertNotIn("fix rounds", out)
            self.assertEqual(_entry(home)["max_fix_rounds"], 5)
            self.assertNotIn("max_retries", _entry(home))
            code, out, _ = run("--json", "edit", "acme-sample", "--max-retries", "6", "--max-fix-rounds", "6")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["updated_fields"], ["max_fix_rounds"])
            code, out, _ = run("list")
            self.assertIn("max_retries=6", out)

    def test_invalid_or_conflicting_exit_1_with_zero_writes(self):
        with isolated_hermes_home() as home, mock.patch("factonio.repos._run_gh", side_effect=_no_gh):
            _register(home)
            run = _Cli()
            before = _store_bytes(home)
            bad_flags = [["--max-retries", v] for v in ("0", "-1", "abc", "1.5", "")]
            bad_flags += [["--max-fix-rounds", "x"], ["--max-fix-rounds", "2", "--max-retries", "3"]]
            for cmd in ("update", "edit"):
                for flags in bad_flags:
                    with self.subTest(cmd=cmd, flags=flags):
                        code, out, _ = run("--json", cmd, "acme/sample", *flags)
                        self.assertEqual(code, 1)
                        res = json.loads(out)
                        self.assertFalse(res["ok"])
                        self.assertRegex(res["error"], r"max_fix_rounds|max_retries")
                        code, _, err = run(cmd, "acme/sample", *flags)
                        self.assertEqual(code, 1)
                        self.assertIn("Error:", err)
            self.assertEqual(_store_bytes(home), before)

    def test_add_alias_and_fail_closed(self):
        with isolated_hermes_home() as home, mock.patch("factonio.repos._run_gh", side_effect=_no_gh):
            run = _Cli()
            local = str(_local(home))
            for flags in (["--max-retries", "0"], ["--max-retries", "two"], ["--max-fix-rounds", "2", "--max-retries", "3"]):
                with self.subTest(flags=flags):
                    code, out, _ = run("--json", "add", "acme/sample", "--path", local, *flags)
                    self.assertEqual(code, 1)
                    self.assertFalse(json.loads(out)["ok"])
            self.assertFalse(_store_path(home).exists())

        with isolated_hermes_home() as home, mock.patch("factonio.repos.inspect_github_repo", return_value={
            "repo": "acme/sample", "url": "https://github.com/acme/sample", "default_branch": "main",
            "required_checks": [], "has_required_checks": False,
        }):
            code, out, err = _Cli()("add", "acme/sample", "--path", str(_local(home)), "--no-clone", "--max-retries", "4")
            self.assertEqual(code, 0, err)
            self.assertIn("Max retries: 4", out)
            self.assertEqual(_entry(home)["max_fix_rounds"], 4)

    def test_subcommands_are_stable(self):
        expected = {"add", "update", "edit", "remove", "list", "models", "trail", "eval", "metrics", "status", "verify"}
        self.assertTrue(expected <= set(_Cli().subcommands()))
        source = (PLUGIN_ROOT / "commands.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"\badd_parser\(", source)), 23)

    def test_help_text_uses_glossary_terms(self):
        cli = _Cli()
        action = next(a for a in cli.parser._actions if isinstance(a, argparse._SubParsersAction))
        for retired in RETIRED:
            self.assertNotIn(retired, cli.parser.format_help(), f"root help: retired {retired!r}")
        for name, sub in action.choices.items():
            text = sub.format_help()
            for retired in RETIRED:
                self.assertNotIn(retired, text, f"{name}: retired {retired!r}")
        update_help = action.choices["update"].format_help()
        self.assertIn("--max-retries", update_help)
        self.assertIn("--max-fix-rounds", action.choices["add"].format_help())
        trail_help = next(a.help for a in action.choices["trail"]._actions if a.dest == "phase")
        for name in ("build", "verify-code", "verify-behavior"):
            self.assertIn(name, trail_help)


class TestModelsPhase(unittest.TestCase):
    def test_models_human_output_shows_build(self):
        with isolated_hermes_home():
            code, out, _ = _Cli()("models")
            self.assertEqual(code, 0)
            labels = [line.split("->")[0].strip() for line in out.splitlines() if "->" in line and "(" in line]
            self.assertIn("build", labels)
            self.assertNotIn("implement", labels)

    def test_models_json_without_phase_keeps_contract(self):
        with isolated_hermes_home():
            code, out, _ = _Cli()("--json", "models")
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(set(payload), {"models", "warning", "verify_panel", "default_rigor"})
            self.assertEqual(list(payload["models"]), ["define", "design", "implement", "verify", "watchdog", "summary"])

    def test_models_phase_accepts_canonical_and_legacy(self):
        cli = _Cli()
        with isolated_hermes_home():
            for raw, key, label in (("build", "implement", "build"), ("implement", "implement", "build"),
                                    ("verify-code", "verify", "verify-code"), ("verify-diff", "verify", "verify-code"),
                                    ("verify-behavior", "verify", "verify-behavior"),
                                    ("verify-blackbox", "verify", "verify-behavior"),
                                    ("define", "define", "define"), ("watchdog", "watchdog", "watchdog")):
                with self.subTest(raw=raw):
                    code, out, _ = cli("--json", "models", "--phase", raw)
                    self.assertEqual(code, 0)
                    payload = json.loads(out)
                    self.assertEqual(list(payload["models"]), [key])
                    self.assertEqual(payload["phase"], label)
                    code, out, _ = cli("models", "--phase", raw)
                    self.assertEqual(code, 0)
                    rows = [line for line in out.splitlines() if "->" in line and "(" in line]
                    self.assertEqual(rows[0].split("->")[0].strip(), label)

    def test_models_phase_subphase_reads_repo_override(self):
        cli = _Cli()
        with isolated_hermes_home() as home:
            _register(home)
            data = json.loads(_store_path(home).read_text(encoding="utf-8"))
            data["acme-sample"]["models"] = {"verify_diff": "acme/coder-1", "verify": "acme/generic-1"}
            _store_path(home).write_text(json.dumps(data), encoding="utf-8")
            for raw in ("verify-code", "verify-diff"):
                code, out, _ = cli("--json", "models", "--repo", "acme-sample", "--phase", raw)
                self.assertEqual(code, 0)
                self.assertIn("coder-1", json.loads(out)["models"]["verify"]["model"])
            code, out, _ = cli("--json", "models", "--repo", "acme-sample", "--phase", "verify-behavior")
            self.assertIn("generic-1", json.loads(out)["models"]["verify"]["model"])

    def test_models_warnings_use_glossary_terms(self):
        cases = (
            ({"factonio_implement": {"provider": "anthropic", "model": "claude-x"},
              "factonio_verify": {"provider": "anthropic", "model": "claude-x"}}, "Verify uses the same model as Build"),
            ({"factonio_implement": {"provider": "anthropic", "model": "claude-x"},
              "factonio_verify": {"provider": "anthropic", "model": "claude-y"}}, "Build (anthropic/claude-x) use the same"),
        )
        for aux, expected in cases:
            with self.subTest(expected=expected), isolated_hermes_home() as home:
                (home / "config.yaml").write_text(json.dumps({"auxiliary": aux}), encoding="utf-8")
                code, out, _ = _Cli()("models")
                self.assertEqual(code, 0)
                self.assertIn(expected, out)
                for retired in RETIRED:
                    self.assertNotIn(retired, out)

    def test_models_unknown_phase_fails_closed(self):
        cli = _Cli()
        with isolated_hermes_home():
            for raw in ("nope", "verify-formal", "", "gate"):
                with self.subTest(raw=raw):
                    code, out, _ = cli("--json", "models", "--phase", raw)
                    self.assertEqual(code, 1)
                    self.assertFalse(json.loads(out)["ok"])
                    code, _, err = cli("models", "--phase", raw)
                    self.assertEqual(code, 1)
                    self.assertIn("Unknown phase", err)


class TestConfigAndEvalCopy(unittest.TestCase):
    def test_aux_task_specs_copy(self):
        from factonio.config import AUX_TASK_SPECS

        self.assertEqual([s["key"] for s in AUX_TASK_SPECS],
                         ["factonio_define", "factonio_design", "factonio_implement", "factonio_verify",
                          "factonio_watchdog", "factonio_summary"])
        self.assertEqual([s["phase"] for s in AUX_TASK_SPECS],
                         ["define", "design", "implement", "verify", "watchdog", "summary"])
        self.assertEqual([s["display_name"] for s in AUX_TASK_SPECS],
                         ["Factonio: Define", "Factonio: Design", "Factonio: Build", "Factonio: Verify",
                          "Factonio: Watchdog", "Factonio: Summary"])
        for spec in AUX_TASK_SPECS:
            for retired in RETIRED:
                self.assertNotIn(retired, spec["description"])

    def test_eval_phase_help_and_render(self):
        from factonio import eval_skills

        parser = argparse.ArgumentParser()
        eval_skills.add_eval_arguments(parser)
        text = next(a.help for a in parser._actions if a.dest == "phase")
        for name in ("build", "verify-code", "verify-behavior", "implement", "verify-diff", "verify-blackbox"):
            self.assertIn(name, text)

    def test_eval_render_shows_canonical_phase(self):
        from factonio import eval_skills

        with isolated_hermes_home() as home:
            transcript = home / "t.jsonl"
            transcript.write_text(json.dumps({"role": "assistant", "content": "done"}) + "\n", encoding="utf-8")
            for phase in ("build", "implement"):
                parser = argparse.ArgumentParser()
                eval_skills.add_eval_arguments(parser)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = eval_skills.run_eval_cli(parser.parse_args(["audit", str(transcript), "--phase", phase]))
                self.assertIn("(build,", out.getvalue())
                self.assertNotIn("(implement,", out.getvalue())
                self.assertEqual(code, 0)
            res = eval_skills.audit_barrier_leaks([], phase="build")
            self.assertEqual(res["phase"], "implement")


class TestDashboardPatchAlias(unittest.TestCase):
    def _client(self) -> Any:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        spec = importlib.util.spec_from_file_location("factonio_alias_plugin_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        app = FastAPI()
        app.include_router(mod.router, prefix="/api/plugins/factonio")
        return TestClient(app)

    def test_patch_accepts_alias_and_fails_closed(self):
        with isolated_hermes_home() as home:
            _register(home)
            client = self._client()
            url = "/api/plugins/factonio/repos/acme-sample"
            keys_before = set(client.get("/api/plugins/factonio/repos").json())
            _seed_shadow(home)
            for body, expected in (({"max_retries": 5}, 5), ({"max_fix_rounds": 6, "max_retries": 6}, 6)):
                r = client.patch(url, json=body)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["repo"]["max_fix_rounds"], expected)
                self.assertNotIn("max_retries", _entry(home))
            before = _store_bytes(home)
            bodies = [{key: bad} for key in ("max_retries", "max_fix_rounds") for bad in INVALID]
            for body in bodies + [{"max_fix_rounds": 2, "max_retries": 3}, {"max_fix_rounds": 5, "max_retries": None}]:
                with self.subTest(body=body):
                    r = client.patch(url, json=body)
                    self.assertEqual(r.status_code, 422, r.text)
            self.assertEqual(_store_bytes(home), before)
            listing = client.get("/api/plugins/factonio/repos").json()
            self.assertEqual(set(listing), keys_before)
            self.assertIn("max_fix_rounds", listing["defaults"])


if __name__ == "__main__":
    unittest.main()
