"""Per-Repository `merge_method` (strict, clearable, fail-closed `merge_pr`) and safe `ask` global defaults,
with backward compatibility for Repositories that already persist an explicit `auto`."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

REPO = "acme/sample"
SHA = "a" * 40
CORRUPT_CONFIGS = ("plugins: [\n", "plugins: 3\n", "plugins:\n  entries:\n    factonio:\n      settings: x\n")
BAD_METHODS: tuple[Any, ...] = (None, "", "  ", "default", "inherit", "octopus", 1, True, ["squash"], {"m": "merge"})
FLAGS = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}


@contextlib.contextmanager
def _no_worker_env() -> Iterator[None]:
    saved = {k: os.environ.pop(k, None) for k in ("HERMES_TENANT", "HERMES_KANBAN_TASK")}
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def _register(home: Path, spec: str = REPO, **kw: Any) -> dict[str, Any]:
    from factonio.repos import add_repo

    local = home / "dev" / spec.split("/")[1]
    (local / ".git").mkdir(parents=True, exist_ok=True)
    return add_repo(spec, local_path=str(local), clone=False, inspect_remote=False, **kw)


def _store(home: Path) -> dict[str, Any]:
    return json.loads((home / "plugin-data" / "factonio" / "repos.json").read_text(encoding="utf-8"))


def _set_raw(slug: str, **fields: Any) -> None:
    from factonio.config import list_repos, save_repos_store

    repos = list_repos()
    repos[slug].update(fields)
    save_repos_store(repos)


def _pr_node(number: int = 21) -> dict[str, Any]:
    page = {"pageInfo": {"hasNextPage": False, "endCursor": None}}
    ctx = [{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"}]
    return {
        "number": number, "url": f"https://github.com/{REPO}/pull/{number}", "title": "PR", "state": "OPEN",
        "isDraft": False, "headRefName": "feat/a", "headRefOid": SHA, "baseRefName": "main",
        "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED",
        "reviewThreads": {**page, "nodes": []},
        "commits": {"nodes": [{"commit": {"oid": SHA, "statusCheckRollup": {
            "state": "SUCCESS", "contexts": {**page, "nodes": ctx},
        }}}]},
    }


class FakeGh:
    """`factonio.repos._run_gh` stand-in: green PR #21 on main, merge, and a MERGED readback."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[:2] == ["api", "graphql"]:
            out: Any = {"data": {"repository": {"pullRequest": _pr_node(), "defaultBranchRef": {"name": "main"}}}}
        elif args[:2] == ["pr", "view"]:
            out = {"state": "MERGED", "mergedAt": "2026-12-01T12:00:00Z", "baseRefName": "main"}
        elif args[:2] == ["pr", "merge"]:
            out = ""
        else:
            raise AssertionError(f"unexpected gh call {args}")
        return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(out) if out != "" else "", "")

    def merge_flags(self) -> list[str]:
        return [a for c in self.calls if c[:2] == ["pr", "merge"] for a in c if a in FLAGS.values()]


class _Ctx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.cli: dict[str, Any] = {}

    def register_tool(self, **kw: Any) -> None:
        self.tools[kw["name"]] = kw

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"setup_fn": setup_fn, "handler_fn": handler_fn}


def _tool(name: str):
    from factonio.agent_tools import register_tools

    ctx = _Ctx()
    register_tools(ctx)
    handler = ctx.tools[name]["handler"]
    return lambda args: json.loads(handler(args))


def _cli(*argv: str) -> tuple[int, str, str]:
    from factonio.commands import register_cli

    ctx = _Ctx()
    register_cli(ctx, PLUGIN_ROOT)
    parser = argparse.ArgumentParser(prog="hermes factonio")
    ctx.cli["factonio"]["setup_fn"](parser)
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            ctx.cli["factonio"]["handler_fn"](parser.parse_args(list(argv)))
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


def _api_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location("factonio_test_merge_method_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/factonio")
    return TestClient(app)


def _merge_rows() -> list[dict[str, Any]]:
    from factonio import trail

    return list(reversed([r for r in trail.query_decisions(limit=500) if r["decision"] == "merge_pr"]))


class TestConfigResolution(unittest.TestCase):
    def test_vocabulary_and_defaults(self):
        from factonio import config, vocabulary

        self.assertEqual(vocabulary.MERGE_METHODS, ("squash", "merge", "rebase"))
        self.assertIs(config.MERGE_METHODS, vocabulary.MERGE_METHODS)
        self.assertEqual(
            {k: config.DEFAULT_SETTINGS[k] for k in ("default_merge_policy", "default_merge_method", "default_publish_policy")},
            {"default_merge_policy": "ask", "default_merge_method": "squash", "default_publish_policy": "ask"},
        )

    def test_strict_merge_method(self):
        from factonio.config import strict_merge_method

        for raw, want in (("squash", "squash"), (" MERGE ", "merge"), ("Rebase", "rebase")):
            self.assertEqual(strict_merge_method(raw, source="x"), want)
        for bad in BAD_METHODS:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^x must be one of squash, merge, rebase"):
                strict_merge_method(bad, source="x")

    def test_global_default_fails_closed(self):
        from factonio.config import resolve_default_merge_method, save_settings

        with isolated_hermes_home() as home:
            self.assertEqual(resolve_default_merge_method(), "squash")
            self.assertFalse((home / "config.yaml").exists())
            save_settings({"default_merge_method": "rebase"})
            self.assertEqual(resolve_default_merge_method(), "rebase")
            for bad in (None, "", "default", "inherit", "octopus", 1):
                with self.subTest(bad=bad):
                    save_settings({"default_merge_method": bad})
                    with self.assertRaisesRegex(ValueError, "settings.default_merge_method"):
                        resolve_default_merge_method()
            for corrupt in CORRUPT_CONFIGS:
                with self.subTest(corrupt=corrupt):
                    (home / "config.yaml").write_text(corrupt, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "unreadable or malformed"):
                        resolve_default_merge_method()

    def test_resolution_precedence(self):
        from factonio.config import resolve_merge_method, save_settings

        with isolated_hermes_home() as home:
            self.assertEqual(resolve_merge_method(), "squash")
            self.assertEqual(resolve_merge_method(repo={"slug": "legacy"}), "squash")
            save_settings({"default_merge_method": "merge"})
            self.assertEqual(resolve_merge_method(repo={"slug": "legacy"}), "merge")
            self.assertEqual(resolve_merge_method(repo={"merge_method": "rebase"}), "rebase")
            self.assertEqual(resolve_merge_method(repo={"merge_method": "rebase"}, override="squash"), "squash")
            _register(home, merge_method="rebase")
            self.assertEqual(resolve_merge_method(repo_slug=REPO), "rebase")
            self.assertEqual(resolve_merge_method(repo_slug="unknown/repo"), "merge")
            for bad in (None, "", "default"):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, r"repos\.acme-sample\.merge_method"):
                    resolve_merge_method(repo={"slug": "acme-sample", "merge_method": bad})
            with self.assertRaisesRegex(ValueError, "^method must be one of"):
                resolve_merge_method(repo={"merge_method": "rebase"}, override="")


class TestRegistryMergeMethod(unittest.TestCase):
    def test_editable_and_clearable(self):
        from factonio import repos
        from factonio.repos import registry

        self.assertIn("merge_method", repos.EDITABLE_REPO_FIELDS)
        self.assertIn("merge_method", registry.CLEARABLE_REPO_FIELDS)
        self.assertNotIn("merge_method", repos.__all__)

    def test_add_validates_before_side_effects_and_readd_preserves(self):
        with isolated_hermes_home() as home:
            for bad in ("", "default", "octopus", 1):
                with self.subTest(bad=bad), mock.patch("factonio.repos._run_gh") as gh:
                    with self.assertRaisesRegex(ValueError, "merge_method"):
                        _register(home, merge_method=bad)
                    gh.assert_not_called()
            self.assertFalse((home / "plugin-data" / "factonio" / "repos.json").exists())

            self.assertNotIn("merge_method", _register(home)["repo"])
            self.assertEqual(_register(home, merge_method="Rebase")["repo"]["merge_method"], "rebase")
            self.assertEqual(_register(home)["repo"]["merge_method"], "rebase")
            before = _store(home)
            with self.assertRaises(ValueError):
                _register(home, merge_method="")
            self.assertEqual(_store(home), before)

    def test_update_sets_clears_and_fails_closed(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home)
            res = update_repo(REPO, merge_method="merge")
            self.assertEqual((res["updated_fields"], _store(home)["acme-sample"]["merge_method"]), (["merge_method"], "merge"))
            for clear in (None, "inherit", " INHERIT "):
                with self.subTest(clear=clear):
                    update_repo(REPO, merge_method="rebase")
                    update_repo(REPO, merge_method=clear)
                    self.assertNotIn("merge_method", _store(home)["acme-sample"])
            update_repo(REPO, merge_method="merge")
            before = _store(home)
            for bad in ("", "  ", "default", "octopus", 1, True, ["merge"]):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "merge_method"):
                    update_repo(REPO, merge_method=bad)
            self.assertEqual(_store(home), before)


class TestAskDefaultsAndBackwardCompat(unittest.TestCase):
    def test_new_repositories_default_to_ask(self):
        with isolated_hermes_home() as home:
            r = _register(home)["repo"]
            self.assertEqual((r["merge_policy"], r["publish_policy"]), ("ask", "ask"))

    def test_global_override_still_applies(self):
        from factonio.config import save_settings

        with isolated_hermes_home() as home:
            save_settings({"default_merge_policy": "auto", "default_publish_policy": "auto"})
            r = _register(home)["repo"]
            self.assertEqual((r["merge_policy"], r["publish_policy"]), ("auto", "auto"))

    def test_persisted_explicit_auto_is_unaffected(self):
        from factonio.config import resolve_publish_policy
        from factonio.orchestrator import workstream_status

        with isolated_hermes_home() as home:
            _register(home, merge_policy="auto", publish_policy="auto")
            r = _register(home)["repo"]
            self.assertEqual((r["merge_policy"], r["publish_policy"]), ("auto", "auto"))
            stored = _store(home)["acme-sample"]
            self.assertEqual((stored["merge_policy"], stored["publish_policy"]), ("auto", "auto"))
            self.assertEqual(resolve_publish_policy(repo_slug=REPO), "auto")
            status = workstream_status(tenant="none")
            self.assertEqual((status["settings_merge_policy"], status["settings_publish_policy"]), ("ask", "ask"))
            self.assertEqual(status["settings_merge_method"], "squash")

            code, text, _ = _cli("list")
            self.assertEqual(code, 0)
            self.assertIn("merge=auto", text)
            self.assertIn("publish=auto", text)

    def test_legacy_entry_without_keys_inherits_ask(self):
        from factonio.config import list_repos, save_repos_store

        with isolated_hermes_home() as home:
            _register(home)
            repos = list_repos()
            for key in ("merge_policy", "publish_policy"):
                repos["acme-sample"].pop(key)
            save_repos_store(repos)
            code, text, _ = _cli("list")
            self.assertEqual(code, 0)
            self.assertIn("merge=ask", text)
            self.assertIn("publish=ask", text)
            body = _api_client().get("/api/plugins/factonio/repos").json()
            self.assertEqual((body["repos"][0]["merge_policy"], body["repos"][0]["publish_policy"]), ("ask", "ask"))


class TestMergePrMethod(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(_no_worker_env())
        _register(self.home)

    def _merge(self, **kw: Any) -> tuple[dict[str, Any], FakeGh]:
        from factonio.repos import merge_pr

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            res = merge_pr(REPO, 21, expected_head_sha=SHA, **kw)
        return res, gh

    def test_omitted_method_resolves_repo_then_settings_then_squash(self):
        from factonio.config import save_settings
        from factonio.repos import update_repo

        res, gh = self._merge()
        self.assertEqual((res["merged"], res["method"], gh.merge_flags()), (True, "squash", ["--squash"]))
        save_settings({"default_merge_method": "merge"})
        res, gh = self._merge(method=None)
        self.assertEqual((res["method"], gh.merge_flags()), ("merge", ["--merge"]))
        update_repo(REPO, merge_method="rebase")
        res, gh = self._merge()
        self.assertEqual((res["method"], gh.merge_flags()), ("rebase", ["--rebase"]))
        res, gh = self._merge(method="squash")
        self.assertEqual((res["method"], gh.merge_flags()), ("squash", ["--squash"]))
        self.assertEqual([r["evidence"]["method"] for r in _merge_rows()], ["squash", "merge", "rebase", "squash"])

    def test_invalid_explicit_method_fails_closed_without_gh(self):
        for bad in ("", "default", "inherit", "octopus; rm -rf", 1):
            with self.subTest(bad=bad):
                res, gh = self._merge(method=bad)
                self.assertEqual((res["ok"], res["merged"], res["queued"]), (False, False, False))
                self.assertIn("method must be one of squash, merge, rebase", res["error"])
                self.assertEqual(gh.calls, [])
                row = _merge_rows()[-1]
                self.assertEqual(row["result"], "refused")
                self.assertIsNone(row["evidence"]["method"])
                self.assertNotIn("octopus", json.dumps(row["evidence"]))

    def test_corrupt_stored_or_global_method_fails_closed_without_gh(self):
        from factonio.config import save_settings

        for bad in (None, "", "octopus"):
            with self.subTest(stored=bad):
                _set_raw("acme-sample", merge_method=bad)
                res, gh = self._merge()
                self.assertEqual((res["ok"], res["merged"], gh.calls), (False, False, []))
                self.assertIn("repos.acme-sample.merge_method", res["error"])
        _set_raw("acme-sample", merge_method="merge")
        res, gh = self._merge()
        self.assertEqual(gh.merge_flags(), ["--merge"], "a valid stored method bypasses the global default")
        from factonio.repos import update_repo

        update_repo(REPO, merge_method=None)
        save_settings({"default_merge_method": "fast-forward"})
        res, gh = self._merge()
        self.assertEqual((res["ok"], gh.calls), (False, []))
        self.assertIn("settings.default_merge_method", res["error"])
        (self.home / "config.yaml").write_text(CORRUPT_CONFIGS[0], encoding="utf-8")
        res, gh = self._merge()
        self.assertEqual((res["ok"], gh.calls), (False, []))
        self.assertIsNone(_merge_rows()[-1]["evidence"]["method"])

    def test_merge_tool_passes_method_raw(self):
        from factonio.repos import update_repo

        update_repo(REPO, merge_method="rebase")
        schema = _Ctx()
        from factonio.agent_tools import register_tools

        register_tools(schema)
        method_schema = schema.tools["factonio_merge_pr"]["schema"]["parameters"]["properties"]["method"]
        self.assertNotIn("default", method_schema)
        self.assertEqual(method_schema["enum"], ["squash", "merge", "rebase"])
        tool = _tool("factonio_merge_pr")
        for args, want in (({}, ["--rebase"]), ({"method": None}, ["--rebase"]), ({"method": "merge"}, ["--merge"])):
            with self.subTest(args=args):
                gh = FakeGh()
                with mock.patch("factonio.repos._run_gh", gh):
                    out = tool({"repo": REPO, "pr_number": 21, "expected_head_sha": SHA, **args})
                self.assertTrue(out["merged"], out)
                self.assertEqual(gh.merge_flags(), want)
        for bad in ("", 0, "octopus"):
            with self.subTest(bad=bad):
                gh = FakeGh()
                with mock.patch("factonio.repos._run_gh", gh):
                    out = tool({"repo": REPO, "pr_number": 21, "expected_head_sha": SHA, "method": bad})
                self.assertEqual((out["ok"], out["merged"], gh.calls), (False, False, []))


class TestAdapters(unittest.TestCase):
    def test_add_and_update_tools(self):
        add, update = _tool("factonio_add_repo"), _tool("factonio_update_repo")
        with isolated_hermes_home() as home:
            local = home / "dev" / "sample"
            (local / ".git").mkdir(parents=True)
            args = {"repo": REPO, "local_path": str(local), "clone": False}
            for bad in (None, "inherit", "", "octopus"):
                with self.subTest(bad=bad), mock.patch("factonio.repos._run_gh") as gh:
                    out = add({**args, "merge_method": bad})
                    self.assertFalse(out["ok"], out)
                    self.assertIn("merge_method", out["error"])
                    gh.assert_not_called()
            self.assertFalse((home / "plugin-data" / "factonio" / "repos.json").exists())
            with mock.patch("factonio.repos._run_gh", return_value=subprocess.CompletedProcess([], 1, "", "")):
                self.assertTrue(add({**args, "merge_method": "merge"})["ok"])
            self.assertEqual(_store(home)["acme-sample"]["merge_method"], "merge")

            self.assertTrue(update({"repo": REPO, "merge_method": "rebase"})["ok"])
            self.assertEqual(_store(home)["acme-sample"]["merge_method"], "rebase")
            self.assertTrue(update({"repo": REPO, "merge_method": "inherit"})["ok"])
            self.assertNotIn("merge_method", _store(home)["acme-sample"])
            before = _store(home)
            self.assertFalse(update({"repo": REPO, "merge_method": "default"})["ok"])
            self.assertEqual(_store(home), before)

    def test_cli_add_update_list_and_status(self):
        from factonio.config import save_settings

        with isolated_hermes_home() as home:
            local = home / "dev" / "sample"
            (local / ".git").mkdir(parents=True)
            code, text, _ = _cli("add", REPO, "--path", str(local), "--no-clone", "--merge-method", "merge")
            self.assertEqual(code, 0)
            self.assertIn("Merge policy: ask | Merge method: merge | Publish policy: ask", text)
            self.assertEqual(_store(home)["acme-sample"]["merge_method"], "merge")

            code, text, _ = _cli("update", REPO, "--merge-method", "inherit")
            self.assertEqual(code, 0)
            self.assertIn("Merge method: squash", text)
            self.assertNotIn("merge_method", _store(home)["acme-sample"])
            code, text, _ = _cli("update", REPO, "--merge-method", "rebase")
            self.assertEqual(code, 0)
            with self.assertRaises(SystemExit):
                _cli_parse_only("update", REPO, "--merge-method", "default")

            code, text, _ = _cli("--json", "list")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(text)["repos"]["acme-sample"]["effective_merge_method"], "rebase")
            code, text, _ = _cli("list")
            self.assertIn("merge_method=rebase", text)

            _set_raw("acme-sample", merge_method="octopus")
            code, text, err = _cli("--json", "list")
            payload = json.loads(text)
            self.assertEqual((code, payload["ok"]), (1, False))
            self.assertIsNone(payload["repos"]["acme-sample"]["effective_merge_method"])
            self.assertTrue(any("repos.acme-sample.merge_method" in e for e in payload["errors"]))
            code, text, err = _cli("list")
            self.assertEqual(code, 1)
            self.assertIn("merge_method=invalid", text)

            _set_raw("acme-sample", merge_method="rebase")
            save_settings({"default_merge_method": None})
            code, text, _ = _cli("status")
            self.assertEqual(code, 0)
            self.assertIn("Warning: settings.default_merge_method must be one of", text)
            code, text, _ = _cli("--json", "status")
            self.assertIsNone(json.loads(text)["settings_merge_method"])
            self.assertEqual(_cli("--json", "list")[0], 1, "an invalid global default also fails list closed")

    def test_dashboard_get_and_patch(self):
        from factonio.config import save_settings

        with isolated_hermes_home() as home:
            _register(home)
            client = _api_client()
            base = "/api/plugins/factonio/repos"
            body = client.get(base).json()
            self.assertEqual((body["defaults"]["merge_method"], body["defaults"]["merge_policy"]), ("squash", "ask"))
            item = body["repos"][0]
            self.assertEqual((item["merge_method"], item["effective_merge_method"]), (None, "squash"))

            r = client.patch(f"{base}/acme-sample", json={"merge_method": "rebase"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["repo"]["merge_method"], r.json()["repo"]["effective_merge_method"]),
                             ("rebase", "rebase"))
            one = client.get(f"{base}/acme-sample").json()["repo"]
            self.assertEqual((one["merge_method"], one["effective_merge_method"]), ("rebase", "rebase"))
            before = _store(home)
            for bad in ("", "default", "octopus", 1, True, ["merge"]):
                with self.subTest(bad=bad):
                    r = client.patch(f"{base}/acme-sample", json={"merge_method": bad})
                    self.assertEqual(r.status_code, 422, r.text)
            self.assertEqual(_store(home), before)
            r = client.patch(f"{base}/acme-sample", json={"merge_method": None})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["repo"]["effective_merge_method"], "squash")
            self.assertNotIn("merge_method", _store(home)["acme-sample"])

            save_settings({"default_merge_method": "octopus"})
            body = client.get(base).json()
            self.assertIsNone(body["defaults"]["merge_method"])
            self.assertIsNone(body["repos"][0]["effective_merge_method"])


def _cli_parse_only(*argv: str) -> None:
    from factonio.commands import register_cli

    ctx = _Ctx()
    register_cli(ctx, PLUGIN_ROOT)
    parser = argparse.ArgumentParser(prog="hermes factonio")
    ctx.cli["factonio"]["setup_fn"](parser)
    with contextlib.redirect_stderr(io.StringIO()):
        parser.parse_args(list(argv))


if __name__ == "__main__":
    unittest.main()
