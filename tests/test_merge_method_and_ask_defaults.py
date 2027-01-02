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
from tests._repo_fixtures import _set_repo_field, _store, seed_check, seed_panel, seed_review

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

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


def _register(home: Path, spec: str = REPO, *, checkout: bool = True, **kw: Any) -> dict[str, Any]:
    """Register ``spec`` at a stub checkout; ``checkout=False`` then drops its ``.git`` (no local checkout)."""
    from factonio.repos import add_repo

    local = home / "dev" / spec.split("/")[1]
    (local / ".git").mkdir(parents=True, exist_ok=True)
    res = add_repo(spec, local_path=str(local), clone=False, inspect_remote=False, **kw)
    if not checkout:
        (local / ".git").rmdir()
    return res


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
    from factonio.entrypoints.agent_tools import register_tools

    ctx = _Ctx()
    register_tools(ctx)
    handler = ctx.tools[name]["handler"]
    return lambda args: json.loads(handler(args, session_id="policy-test"))


def _cli(*argv: str) -> tuple[int, str, str]:
    from factonio.entrypoints.commands import register_cli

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

    return list(reversed(trail.landings()))


class TestConfigResolution(unittest.TestCase):
    def test_vocabulary_and_defaults(self):
        from factonio.config import config
        from factonio.foundation import vocabulary

        self.assertEqual(vocabulary.MERGE_METHODS, ("squash", "merge", "rebase"))
        self.assertIs(config.MERGE_METHODS, vocabulary.MERGE_METHODS)
        self.assertEqual(
            {k: config.DEFAULT_SETTINGS[k] for k in ("default_merge_policy", "default_merge_method", "default_publish_policy")},
            {"default_merge_policy": "ask", "default_merge_method": "squash", "default_publish_policy": "ask"},
        )

    def test_strict_merge_method(self):
        from factonio.config.config import strict_merge_method

        for raw, want in (("squash", "squash"), (" MERGE ", "merge"), ("Rebase", "rebase")):
            self.assertEqual(strict_merge_method(raw, source="x"), want)
        for bad in BAD_METHODS:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^x must be one of squash, merge, rebase"):
                strict_merge_method(bad, source="x")

    def test_global_default_fails_closed(self):
        from factonio.config.config import resolve_default_merge_method, save_settings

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
        from factonio.config.config import resolve_merge_method, save_settings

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
        from factonio.config.config import save_settings

        with isolated_hermes_home() as home:
            save_settings({"default_merge_policy": "auto", "default_publish_policy": "auto"})
            r = _register(home)["repo"]
            self.assertEqual((r["merge_policy"], r["publish_policy"]), ("auto", "auto"))

    def test_persisted_explicit_auto_is_unaffected(self):
        from factonio.config.config import resolve_publish_policy
        from factonio.orchestrator import workstream_status

        with isolated_hermes_home() as home:
            _register(home, merge_policy="auto", publish_policy="auto")
            r = _register(home)["repo"]
            self.assertEqual((r["merge_policy"], r["publish_policy"]), ("auto", "auto"))
            stored = _store(home)["acme-sample"]
            self.assertEqual((stored["merge_policy"], stored["publish_policy"]), ("auto", "auto"))
            self.assertEqual(resolve_publish_policy(repo_slug=REPO), "auto")
            status = workstream_status(workstream="none")
            self.assertEqual((status["settings_merge_policy"], status["settings_publish_policy"]), ("ask", "ask"))
            self.assertEqual(status["settings_merge_method"], "squash")

            code, text, _ = _cli("list")
            self.assertEqual(code, 0)
            self.assertIn("merge=auto", text)
            self.assertIn("publish=auto", text)

    def test_legacy_entry_without_keys_inherits_ask(self):
        from factonio.config.config import list_repos, save_repos_store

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
        TestMergePrMethod.setup_repo(self)
        for number in (21, 22, 23):
            stream = f"t-m-{number}"
            seed_review(stream, {"code": f"t_code{number}", "behavior": f"t_behavior{number}"}, repository=REPO,
                        change=number, head=SHA, verdicts={"code": "pass", "behavior": "pass"})

    def setup_repo(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        stack.enter_context(_no_worker_env())
        _register(self.home, checkout=False)  # formal_spec gate: TestMergePrHardening + test_pr_gate_and_git

    def _merge(self, **kw: Any) -> tuple[dict[str, Any], FakeGh]:
        from factonio.repos import merge_pr

        gh = FakeGh()
        # Each scenario supplies an independent open PR #21, not a replay of another fake forge.
        with mock.patch("factonio.repos._run_gh", gh), mock.patch("factonio.ledger.landings.previous", return_value=None):
            res = merge_pr(REPO, 21, expected_head_sha=SHA, **kw)
        return res, gh

    def test_omitted_method_resolves_repo_then_settings_then_squash(self):
        from factonio.config.config import save_settings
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
        from factonio.config.config import save_settings

        for bad in (None, "", "octopus"):
            with self.subTest(stored=bad):
                _set_repo_field("acme-sample", merge_method=bad)
                res, gh = self._merge()
                self.assertEqual((res["ok"], res["merged"], gh.calls), (False, False, []))
                self.assertIn("repos.acme-sample.merge_method", res["error"])
        _set_repo_field("acme-sample", merge_method="merge")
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

        update_repo(REPO, actor="human", merge_method="rebase", merge_policy="auto")
        schema = _Ctx()
        from factonio.entrypoints.agent_tools import register_tools

        register_tools(schema)
        method_schema = schema.tools["factonio_land_change"]["schema"]["parameters"]["properties"]["method"]
        self.assertNotIn("default", method_schema)
        self.assertEqual(method_schema["enum"], ["squash", "merge", "rebase", "fast-forward"])
        tool = _tool("factonio_land_change")
        numbers = iter(range(21, 28))
        for args, want in (({}, ["--rebase"]), ({"method": None}, ["--rebase"]), ({"method": "merge"}, ["--merge"])):
            with self.subTest(args=args):
                gh = FakeGh()
                with mock.patch("factonio.repos._run_gh", gh):
                    out = tool({"repo": REPO, "change_id": next(numbers), "expected_head_sha": SHA, **args})
                self.assertTrue(out["merged"], out)
                self.assertEqual(gh.merge_flags(), want)
        for bad in ("", 0, "octopus", "fast-forward"):  # fast-forward lands only a local-forge branch
            with self.subTest(bad=bad):
                gh = FakeGh()
                with mock.patch("factonio.repos._run_gh", gh):
                    out = tool({"repo": REPO, "change_id": next(numbers), "expected_head_sha": SHA, "method": bad})
                self.assertEqual((out["ok"], out["merged"], gh.calls), (False, False, []))


def _verify_card(kind: str, workstream: str = "t-m", panel: str = "") -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from tests._repo_fixtures import known_workstream
    known_workstream(workstream)
    with connect_closing() as conn:
        return kb.create_task(conn, title=f"[verify:{kind}] {REPO}#21", body=f"- Repository: `{REPO}`\n{panel}",
                              assignee="factonio", tenant=workstream, skills=[f"factonio:verify-{kind}"])


def _spawn_row(workstream: str = "t-m", repo_slug: str = "acme-sample", **evidence: Any) -> None:
    from factonio import trail

    trail.log_decision("spawn_verify", workstream=workstream, repo_slug=repo_slug, phase="verify", why="spawned",
                       evidence={"pr_number": 21, **evidence}, result="spawned")


def assert_merge_refused(case: unittest.TestCase, res: dict[str, Any], gh: FakeGh, needle: str) -> None:
    """``merge_pr`` refused with ``needle`` in its error and never ran ``gh pr merge``."""
    case.assertEqual((res["ok"], res["merged"], res.get("refused")), (False, False, True), res)
    case.assertIn(needle, res["error"])
    case.assertFalse([c for c in gh.calls if c[:2] == ["pr", "merge"]], gh.calls)


SPELLINGS = ("https://github.com/acme/sample", "acme/sample.git", "git@github.com:acme/sample.git", "ACME/Sample")


class TestMergePrHardening(unittest.TestCase):
    """Strict inputs, an always-pinned `gh pr merge`, and fail-closed Verify / Panel state for the PR."""

    setUp = TestMergePrMethod.setup_repo
    _merge = TestMergePrMethod._merge

    def _refused(self, res: dict[str, Any], gh: FakeGh, needle: str) -> None:
        assert_merge_refused(self, res, gh, needle)

    def test_strict_pr_number_and_expected_head_sha(self):
        from factonio.repos import merge_pr

        for bad in (True, 0, -3, "21", 21.0, None):
            with self.subTest(pr_number=bad), self.assertRaises(ValueError):
                merge_pr(REPO, bad, expected_head_sha=SHA)
        for bad in ("", "  ", SHA[:12], f" {SHA}", f"{SHA}\n", "g" * 40, "HEAD"):
            with self.subTest(expected_head_sha=bad):
                gh = FakeGh()
                with mock.patch("factonio.repos._run_gh", gh):
                    res = merge_pr(REPO, 21, expected_head_sha=bad)
                self.assertEqual((res["refused"], res["check"], gh.calls), (True, "expected_head_sha", []))
                self.assertIsNone(_merge_rows()[-1]["evidence"]["expected_head_sha"])
        gh = FakeGh()
        self._round_for(SHA)
        with mock.patch("factonio.repos._run_gh", gh):
            self.assertTrue(merge_pr(REPO, 21, expected_head_sha=SHA.upper())["merged"])  # case-insensitive full SHA
        tool = _tool("factonio_land_change")
        with mock.patch("factonio.repos._run_gh", FakeGh()), \
                mock.patch("factonio.entrypoints.agent_tools.effective_tool_policy", return_value="auto"):
            self.assertIn("boolean", tool({"repo": REPO, "change_id": True, "expected_head_sha": SHA})["error"])

    def test_gh_merge_is_always_pinned_to_the_live_full_head(self):
        from factonio.repos.publish_merge import _run_gh_merge

        self._round_for(SHA)
        res, gh = self._merge()
        self.assertTrue(res["merged"], res)
        merge = next(c for c in gh.calls if c[:2] == ["pr", "merge"])
        self.assertEqual(merge[merge.index("--match-head-commit") + 1], SHA)
        for head in (None, "", SHA[:7], "z" * 40):
            with self.subTest(head=head), mock.patch("factonio.repos._run_gh") as run_gh, \
                    self.assertRaisesRegex(ValueError, "live head_sha"):
                _run_gh_merge({"repo": REPO, "head_sha": head}, 21, "squash", True)
            run_gh.assert_not_called()

    def test_failing_pending_or_incomplete_verification_refuses_the_merge(self):
        from tests._repo_fixtures import seed_check

        code, behavior = _verify_card("code"), _verify_card("behavior")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, change=21, head=SHA)
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, f"missing a done explicit pass for {code}, {behavior}")
        seed_check("t-m", code, "pass")
        seed_check("t-m", behavior, "reject")
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, f"Verify card {behavior} is done with verdict reject")
        seed_review("t-m", {"code": _verify_card("code"), "behavior": "t_gone"}, repository=REPO, change=21,
                    head=SHA, verdicts={"code": "pass"})
        self._refused(*self._merge(), "missing a done explicit pass for t_gone")
        self._round_for(SHA)
        res, _ = self._merge(workstream="t-m")
        self.assertTrue(res["merged"], res)
        seed_review("t-m", {"code": _verify_card("code")}, repository=REPO, change=21, head=SHA,
                    mechanical_checks_receipt={"ran": True, "ok": True, "hooks_ok": True}, verdicts={"code": "pass"})
        self.assertTrue(self._merge(workstream="t-m")[0]["merged"])
        self.assertEqual([r["result"] for r in _merge_rows()], ["refused", "refused", "refused", "merged", "merged"])

    def test_panel_consensus_must_pass_over_its_recorded_roster(self):
        from factonio.ledger import LedgerUnavailable

        seed_panel("t-m", {"openai": "t_openai", "anthropic": "t_lost"}, "t_behavior", repository=REPO,
                   head=SHA, change=21, verdicts={"t_openai": "pass", "t_behavior": "pass"})
        self._refused(*self._merge(workstream="t-m"), "missing a done explicit pass for t_lost")
        seed_check("t-m", "t_lost", "pass")
        self.assertTrue(self._merge(workstream="t-m")[0]["merged"])
        with self.assertRaisesRegex(LedgerUnavailable, "panel"):
            seed_review("t-m", {"code": "t_code", "behavior": "t_behavior2"}, repository=REPO, head=SHA,
                        change=21, rigor="high", panel_id="vp_def456", panel_lanes=[])

    def _merge_as(self, spec: str) -> tuple[dict[str, Any], FakeGh]:
        from factonio.repos import merge_pr

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            return merge_pr(spec, 21, expected_head_sha=SHA), gh

    def _passing_then_incomplete_round(self) -> None:
        self._round_for(SHA)
        seed_review("t-m", {"code": _verify_card("code"), "behavior": "t_gone"}, repository=REPO, change=21,
                    head=SHA, verdicts={"code": "pass"})

    def test_unrelated_trail_volume_never_evicts_the_authoritative_round(self):
        from factonio import trail

        self._passing_then_incomplete_round()
        for i in range(1005):
            trail.log_decision("note", workstream="t-m", repo_slug="acme-sample", phase="verify", why=f"n{i}",
                               evidence={"pr_number": 21 + i % 2})
        res, gh = self._merge()
        self._refused(res, gh, "missing a done explicit pass for t_gone")
        self.assertEqual(res["check"], "verify_state")

    def test_every_repo_spelling_reaches_the_same_verify_state(self):
        self._passing_then_incomplete_round()
        for spec in SPELLINGS:
            with self.subTest(spec=spec):
                res, gh = self._merge_as(spec)
                self._refused(res, gh, "missing a done explicit pass for t_gone")
                self.assertEqual((res["check"], res["gate"]["repo"]), ("verify_state", REPO))
        self._panel("vp_url001", {"openai": "reject", "google": "pass"})
        for spec in SPELLINGS:
            with self.subTest(panel=spec):
                self._refused(*self._merge_as(spec), "Verification panel vp_url001 consensus is")

    def test_unregistered_repo_spellings_match_the_spawned_slug(self):
        from factonio.repos.registry import remove_repo

        self._round_for(SHA)
        _register(self.home, "org/plain", checkout=False)
        seed_review("t-plain", {"code": "t_missing", "behavior": "t_present"}, repository="org/plain",
                    change=21, head=SHA, verdicts={"behavior": "pass"})
        self.assertTrue(remove_repo("org/plain")["ok"])
        for spec in ("org/plain", "https://github.com/org/plain", "org/plain.git"):
            with self.subTest(spec=spec):
                res, gh = self._merge_as(spec)  # the acme/sample cards never satisfy an org/plain round
                self._refused(res, gh, "missing a done explicit pass for t_missing")
                self.assertEqual(res["gate"]["repo"], "org/plain")

    def test_every_repo_spelling_runs_the_pinned_formal_spec_gate(self):
        from factonio.repos import pr_gate

        (self.home / "dev" / "sample" / ".git").mkdir()
        with mock.patch.object(pr_gate, "verify_commit", return_value=None), \
                mock.patch.object(pr_gate, "check_formal_specs_at_commit", return_value={"formal_specs": ["f"]}), \
                mock.patch.object(pr_gate, "_fetch_gate_refs") as fetch:
            for spec in (REPO, *SPELLINGS):
                with self.subTest(spec=spec):
                    res, gh = self._merge_as(spec)
                    self.assertEqual((res["merged"], res.get("refused")), (False, True), res)
                    self.assertIn("required formal_spec hooks cannot be verified", json.dumps(res))
                    self.assertFalse([c for c in gh.calls if c[:2] == ["pr", "merge"]])
        self.assertEqual(fetch.call_count, 1 + len(SPELLINGS))

    def test_an_unreadable_registered_checkout_refuses_a_pinned_merge(self):
        from factonio.repos import pr_gate

        self._round_for(SHA)
        git_dir = self.home / "dev" / "sample" / ".git"
        for make, remove in ((git_dir.mkdir, git_dir.rmdir),
                             (lambda: git_dir.write_text("gitdir: /nonexistent\n"), git_dir.unlink)):
            make()
            with self.subTest(dir=git_dir.is_dir()), mock.patch.object(pr_gate, "_fetch_gate_refs"):
                res, gh = self._merge_as(REPO)
                self.assertEqual((res["merged"], res.get("refused")), (False, True), res)
                self.assertTrue(res["gate"]["formal_spec_gate"]["blocking"], res)
                self.assertFalse([c for c in gh.calls if c[:2] == ["pr", "merge"]])
            remove()
        res, _gh = self._merge_as(REPO)  # no checkout at all: remote-only, the gate is GitHub's
        self.assertTrue(res["merged"], res)

    def test_unreadable_verification_state_fails_closed(self):
        board = Path(os.environ["HERMES_KANBAN_DB"])
        board.unlink()
        board.mkdir()
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, "kanban.db is unreadable or corrupt")

    def test_a_non_regular_ledger_never_falls_back_to_older_passing_cards(self):
        from factonio import ledger
        from tests._repo_fixtures import _complete

        _complete(_verify_card("code"), "pass")
        _complete(_verify_card("behavior"), "pass")
        db = ledger.ledger_path()
        db.unlink(missing_ok=True)
        for make in (db.mkdir, lambda: db.symlink_to(db.with_name("missing-ledger.db"))):
            make()
            with self.subTest(kind="dir" if db.is_dir() else "dangling"):
                with self.assertRaises(ledger.LedgerUnavailable):
                    ledger.histories("round.opened")
                res, gh = self._merge(workstream="t-m")
                self._refused(res, gh, "Expected a regular ledger file.")
                self.assertEqual((res["check"], res["recorded"]), ("record_failed", False))
            db.rmdir() if db.is_dir() else db.unlink()

    def test_archiving_the_newer_round_does_not_undo_its_rejection(self):
        # #557: archiving the newer of two same-head rounds never hands the decision to the older pass
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing
        from tests._repo_fixtures import _complete

        def round_(verdict: str = "pass") -> list[str]:
            pair = [_verify_card("code"), _verify_card("behavior")]
            _complete(pair[0], verdict)
            _complete(pair[1], "pass")
            seed_review("t-m", {"code": pair[0], "behavior": pair[1]}, repository=REPO, head=SHA, change=21,
                        verdicts={"code": verdict, "behavior": "pass"})
            return pair

        def archive(*cards: str) -> None:
            with connect_closing() as conn:
                self.assertTrue(all([kb.archive_task(conn, c) for c in cards]))

        older, newer = round_(), round_("reject")
        archive(*newer)
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, f"Verify card {newer[0]} is done with verdict reject")
        self.assertEqual(res["check"], "verify_state")
        round_()  # the documented remedy: the newest round live, every older duplicate archived
        archive(*older)
        res, gh = self._merge(workstream="t-m")
        self.assertEqual((res["merged"], [c[:2] for c in gh.calls].count(["pr", "merge"])), (True, 1), res)

    def test_a_corrupt_kanban_db_refuses_while_an_empty_board_is_no_state(self):
        board = Path(os.environ["HERMES_KANBAN_DB"])
        board.write_bytes(b"definitely not sqlite" * 64)
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, "kanban.db is unreadable or corrupt")
        self.assertEqual(res["check"], "verify_state")
        board.unlink()
        import sqlite3

        with contextlib.closing(sqlite3.connect(board)) as conn:
            conn.execute("CREATE TABLE other (x)")
        self.assertTrue(self._merge(workstream="t-m")[0]["refused"], "an unrelated SQLite file is not a board")
        board.unlink()
        from hermes_cli.kanban_db_connect import connect_closing
        with connect_closing(db_path=board) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
        self._refused(*self._merge(workstream="t-m"), "no review was recorded")
        self._round_for(SHA)
        self.assertTrue(self._merge(workstream="t-m")[0]["merged"])

    def _round_for(self, head: str) -> None:
        from tests._repo_fixtures import _complete

        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, change=21, head=head,
                    verdicts={"code": "pass", "behavior": "pass"})

    def test_an_active_round_binds_its_verdict_to_the_live_pr_head(self):
        from factonio.repos import pr_gate, publish_verify

        self._round_for(SHA.upper())
        self.assertTrue(self._merge(workstream="t-m")[0]["merged"], "verified head == live head")
        self._round_for("b" * 40)
        for allow in (False, True):  # a different patch, or no checkout able to prove continuity
            with self.subTest(allow=allow):
                res, gh = self._merge(workstream="t-m", allow_patch_continuity=allow)
                self._refused(res, gh, f"recorded for head {'b' * 12} but the live PR head is {SHA[:12]}")
                self.assertEqual(res["check"], "verify_state")
        (self.home / "dev" / "sample" / ".git").mkdir()  # a checkout to prove continuity in (formal gate stubbed)
        for continuous, merged in ((True, True), (False, False)):
            proof = {"ok": True, "continuous": continuous, "reason": "patch-id mismatch"}
            with self.subTest(continuous=continuous), \
                    mock.patch.object(pr_gate, "_local_formal_spec_gate", return_value=None), \
                    mock.patch.object(publish_verify, "verify_patch_continuity", return_value=proof) as prove:
                res, _ = self._merge(workstream="t-m", allow_patch_continuity=True)
                self.assertEqual(res["merged"], merged, res)
                self.assertEqual(prove.call_args.args[1:], ("b" * 40, SHA))
                self.assertEqual(prove.call_args.kwargs, {"base_ref": "origin/main"})

    def test_a_pinned_merge_refuses_a_missing_pr_head_without_local_formal_hooks(self):
        from tests._repo_fixtures import _git_env, _make_origin

        (self.home / "git").mkdir()
        with _git_env():
            _, local, _seed = _make_origin(self.home / "git")
            _set_repo_field("acme-sample", path=str(local))  # a real checkout whose HEAD has no formal hooks
            res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, "required formal_spec hooks cannot be verified at PR head")

    def test_the_active_panel_row_alone_supplies_the_roster(self):
        from factonio import trail
        from factonio.repos.publish_merge import verify_state_refusal

        self._panel("vp_big001", {"openai": "pass", "google": "pass"})
        for i in range(505):
            trail.log_decision("note", workstream="t-m", repo_slug="acme-sample", phase="verify", why=f"n{i}")
        self.assertIsNone(verify_state_refusal(REPO, 21, head_sha=SHA))
        self.assertTrue(self._merge(workstream="t-m")[0]["merged"])
        self._panel("vp_big002", {"openai": "reject", "google": "pass"})
        newest = next(r for r in trail.query_decisions(limit=1000) if r["decision"] == "round.opened")
        with self.assertRaisesRegex(ValueError, "system events are reserved"):
            trail.log_decision("note", workstream="t-m", why="internal correction", supersedes_id=newest["id"])
        res, gh = self._merge(workstream="t-m")
        self._refused(res, gh, "Verification panel vp_big002 consensus is reject")
        self.assertEqual(res["check"], "verify_state")

    def _panel(self, panel_id: str, verdicts: dict[str, str]) -> None:
        codes = {vendor: _verify_card("code") for vendor in verdicts}
        behavior = _verify_card("behavior")
        reports = {codes[v]: verdict for v, verdict in verdicts.items()}
        seed_panel("t-m", codes, behavior, repository=REPO, head=SHA, change=21, panel_id=panel_id,
                   verdicts={**reports, behavior: "pass"})

    def test_a_mismatched_caller_workstream_never_hides_verify_or_panel_state(self):
        from tests._repo_fixtures import _complete

        code, behavior = _verify_card("code"), _verify_card("behavior")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, head=SHA, change=21)
        mismatch = "Workstream t-other has no Verification of this target; t-m/(no Unit) reviewed it"
        self._refused(*self._merge(workstream="t-other"), mismatch)
        self._refused(*self._merge(workstream="t-m"), f"missing a done explicit pass for {code}, {behavior}")
        _complete(code, "pass")
        _complete(behavior, "reject")
        seed_check("t-m", code, "pass")
        seed_check("t-m", behavior, "reject")
        self._refused(*self._merge(workstream="t-other"), mismatch)
        self._refused(*self._merge(workstream="t-m"), f"Verify card {behavior} is done with verdict reject")
        self._panel("vp_rej001", {"openai": "reject", "google": "pass"})
        self._refused(*self._merge(workstream="t-other"), mismatch)
        self._refused(*self._merge(workstream="t-m"), "Verification panel vp_rej001 consensus is")

    def test_one_behavior_check_panel_gates_the_change_as_a_whole(self):
        from factonio.repos.publish_merge import verify_state_outcome
        from tests._repo_fixtures import _complete

        for n, (verdict, want) in enumerate((("pass", None), ("reject", "reject"), ("inconclusive", "inconclusive"))):
            panel_id = f"vp_one00{n}"

            def card(role: str, vendor: str, panel_id: str = panel_id) -> str:
                return _verify_card(role, panel=f"- Verification panel: `{panel_id}` (rigor=`high`, vendor=`{vendor}`, "
                                                "model=`m`)\n")

            codes, behavior = [card("code", v) for v in ("openai", "google")], card("behavior", "unknown")
            seed_panel("t-m", {"openai": codes[0], "google": codes[1]}, behavior, repository=REPO, head=SHA,
                       change=21, panel_id=panel_id, verdicts={c: "pass" for c in codes})
            for code in codes:
                _complete(code, "pass")
            with self.subTest(verdict=verdict):
                self._refused(*self._merge(workstream="t-m"), f"missing a done explicit pass for {behavior}")
                self.assertFalse(verify_state_outcome(REPO, 21, head_sha=SHA).countersignable)
                _complete(behavior, verdict)
                seed_check("t-m", behavior, verdict)
                out = verify_state_outcome(REPO, 21, head_sha=SHA)
                # A failing Behavior Check is excepted as this panel only, never as a Card of its own.
                self.assertEqual((out.panel_consensus if want else out.refusal, out.failing_card_ids), (want, []))
                self.assertEqual(out.countersignable, want is not None)
                seed_panel("t-m", {"openai": _verify_card("code"), "google": f"t_lost{n}"}, _verify_card("behavior"),
                           repository=REPO, head=SHA, change=21)
                out = verify_state_outcome(REPO, 21, head_sha=SHA)
                self.assertIn(f"t_lost{n}", out.refusal)
                self.assertFalse(out.countersignable)

    def test_only_an_active_rounds_rejected_verdicts_carry_a_countersignable_failing_set(self):
        from factonio.repos.publish_merge import verify_state_outcome, verify_state_refusal
        from tests._repo_fixtures import _complete

        def outcome() -> Any:
            out = verify_state_outcome(REPO, 21, head_sha=SHA)
            self.assertEqual(out.refusal, verify_state_refusal(REPO, 21, head_sha=SHA))
            return out

        self.assertIn("no review was recorded", outcome().refusal)
        self.assertFalse(outcome().countersignable)
        code, behavior = _verify_card("code"), _verify_card("behavior")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, head=SHA.upper(), change=21)
        self.assertFalse(outcome().countersignable, "pending cards")
        _complete(code, "reject")
        _complete(behavior, "inconclusive")
        self.assertFalse(outcome().countersignable, "Card completion is not a handoff")
        seed_check("t-m", code, "reject")
        seed_check("t-m", behavior, "inconclusive")
        out = outcome()
        self.assertEqual(out.refusal, f"Verify card {code} is done with verdict reject")
        self.assertEqual((dict(out.verdicts), out.panel_id, out.round_head_sha, out.workstreams),
                         ({code: "reject", behavior: "inconclusive"}, None, SHA, ("t-m",)))
        from factonio.ledger import LedgerUnavailable

        code = _verify_card("code")
        with self.assertRaisesRegex(LedgerUnavailable, "Mechanical Checks"):
            seed_review("t-m", {"code": code}, repository=REPO, head=SHA, change=21)
        seed_review("t-m", {"code": code}, repository=REPO, head=SHA, change=21, verdicts={"code": "reject"},
                    mechanical_checks_receipt={"ran": True, "ok": True, "hooks_ok": True})
        self.assertEqual((dict(outcome().verdicts), outcome().round_head_sha), ({code: "reject"}, SHA))
        seed_review("t-m", {"code": _verify_card("code"), "behavior": "t_gone"}, repository=REPO, head=SHA,
                    change=21, verdicts={"code": "reject"})
        self.assertFalse(outcome().countersignable, "a missing card")
        self._panel("vp_rej001", {"openai": "reject", "google": "pass"})
        self.assertEqual((outcome().panel_id, outcome().panel_consensus, outcome().failing_card_ids),
                         ("vp_rej001", "reject", []))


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
        from factonio.config.config import save_settings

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

            _set_repo_field("acme-sample", merge_method="octopus")
            code, text, err = _cli("--json", "list")
            payload = json.loads(text)
            self.assertEqual((code, payload["ok"]), (1, False))
            self.assertIsNone(payload["repos"]["acme-sample"]["effective_merge_method"])
            self.assertTrue(any("repos.acme-sample.merge_method" in e for e in payload["errors"]))
            code, text, err = _cli("list")
            self.assertEqual(code, 1)
            self.assertIn("merge_method=invalid", text)

            _set_repo_field("acme-sample", merge_method="rebase")
            save_settings({"default_merge_method": None})
            code, text, _ = _cli("status")
            self.assertEqual(code, 0)
            self.assertIn("Warning: settings.default_merge_method must be one of", text)
            code, text, _ = _cli("--json", "status")
            self.assertIsNone(json.loads(text)["settings_merge_method"])
            self.assertEqual(_cli("--json", "list")[0], 1, "an invalid global default also fails list closed")

    def test_dashboard_get_and_patch(self):
        from factonio.config.config import save_settings

        with isolated_hermes_home() as home:
            _register(home)
            client = _api_client()
            base = "/api/plugins/factonio/repos"
            body = client.get(base).json()
            self.assertEqual((body["defaults"]["merge_method"], body["defaults"]["merge_policy"]), ("squash", "ask"))
            item = body["repos"][0]
            self.assertEqual((item["merge_method"], item["effective_merge_method"]), (None, "squash"))

            r = client.patch(f"{base}/acme-sample", json={"confirmed": True, "merge_method": "rebase"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["repo"]["merge_method"], r.json()["repo"]["effective_merge_method"]),
                             ("rebase", "rebase"))
            one = client.get(f"{base}/acme-sample").json()["repo"]
            self.assertEqual((one["merge_method"], one["effective_merge_method"]), ("rebase", "rebase"))
            before = _store(home)
            for bad in ("", "default", "octopus", 1, True, ["merge"]):
                with self.subTest(bad=bad):
                    r = client.patch(f"{base}/acme-sample", json={"confirmed": True, "merge_method": bad})
                    self.assertEqual(r.status_code, 422, r.text)
            self.assertEqual(_store(home), before)
            r = client.patch(f"{base}/acme-sample", json={"confirmed": True, "merge_method": None})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["repo"]["effective_merge_method"], "squash")
            self.assertNotIn("merge_method", _store(home)["acme-sample"])

            save_settings({"default_merge_method": "octopus"})
            body = client.get(base).json()
            self.assertIsNone(body["defaults"]["merge_method"])
            self.assertIsNone(body["repos"][0]["effective_merge_method"])


def _cli_parse_only(*argv: str) -> None:
    from factonio.entrypoints.commands import register_cli

    ctx = _Ctx()
    register_cli(ctx, PLUGIN_ROOT)
    parser = argparse.ArgumentParser(prog="hermes factonio")
    ctx.cli["factonio"]["setup_fn"](parser)
    with contextlib.redirect_stderr(io.StringIO()):
        parser.parse_args(list(argv))


class TestPolicyGate(unittest.TestCase):
    """Only a recorded owner answer can authorize either operation under ask."""

    def setUp(self) -> None:
        from factonio.entrypoints import agent_tools
        from factonio.repos import _run_gh

        self.run_gh = _run_gh

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        stack.enter_context(_no_worker_env())
        _register(self.home, checkout=False)  # formal_spec gate: TestMergePrHardening + test_pr_gate_and_git
        seed_review("t-m", {"code": "t_code", "behavior": "t_behavior"}, repository=REPO, change=21,
                    head=SHA, verdicts={"code": "pass", "behavior": "pass"})
        stack.enter_context(mock.patch("factonio.repos._run_gh", FakeGh()))  # a landing prompt reads the live branches
        self.gate = agent_tools
        self.hook = agent_tools.make_pre_tool_call_hook(None)
        self.merge_args = {"repo": REPO, "change_id": 21, "expected_head_sha": SHA}
        self.publish_args = {"repo": REPO, "branch": "feat/a", "expected_head_sha": SHA, "title": "Add a"}

    def _session(self, *, off: bool = False, yolo: bool = False, human: bool = True) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, {"HERMES_INTERACTIVE": "1" if human else "",
                                                         "HERMES_YOLO": "1" if yolo else "",
                                                         "HERMES_EXEC_ASK": "0" if off else "1"}))
        return stack

    def _merge_tool(self, args: dict[str, Any]) -> tuple[dict[str, Any], FakeGh]:
        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            return _tool("factonio_land_change")(args), gh

    def _answer_land(self, result: dict[str, Any], option: str = "land") -> int:
        from tests.test_target_consent import _answer
        return _answer(result, option)

    def _key(self, tool: str, args: dict[str, Any]) -> Any:
        """The consent identity the hook and the handler both resolve for one call (``None``: invalid arguments)."""
        decision = self.gate._resolved(tool, args).decision
        return decision

    def _refused_before_domain(self, tool: str, args: dict[str, Any]) -> None:
        domain = "land_change" if tool == "factonio_land_change" else "publish_pr"
        gh = FakeGh()
        with mock.patch(f"factonio.repos.{domain}") as spy, mock.patch("factonio.repos._run_gh", gh):
            res = _tool(tool)(args)
        self.assertEqual((res["ok"], gh.calls, spy.call_count), (False, [], 0), res)
        self.assertIn("refused", res["error"])

    def test_pure_decision_table(self):
        from factonio.verification.land_gate import needs_approval
        for policy in ("ask", "auto", "bogus", None):
            self.assertEqual(needs_approval(policy), policy != "auto")

    def test_every_repo_spelling_binds_the_same_policy_and_escalation(self):
        from factonio.repos import update_repo

        update_repo(REPO, actor="human", merge_policy="auto")
        want = self._key("factonio_land_change", self.merge_args)
        self.assertIsNotNone(want)
        for spec in SPELLINGS:
            with self.subTest(spec=spec):
                self.assertEqual(self.gate.effective_tool_policy("factonio_land_change", spec), "auto")
                key = self._key("factonio_land_change", {**self.merge_args, "repo": spec})
                self.assertEqual(key, want)

    def test_other_tools_fast_return_none_without_any_policy_work(self):
        with mock.patch.object(self.gate, "is_worker_profile", side_effect=AssertionError("not fast")):
            for name in ("terminal", "factonio_change_gate", "factonio_add_repo", ""):
                self.assertIsNone(self.hook(tool_name=name, args={"repo": REPO}, task_id="t", session_id="s"))

    def test_worker_profile_always_blocks_hook_and_handler(self):
        from factonio.repos import update_repo

        update_repo(REPO, actor="human", merge_policy="auto", publish_policy="auto")
        merge, gh = _tool("factonio_land_change"), FakeGh()  # an owner-registered handler still refuses in a worker
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}), self._session():
            for tool, args in (("factonio_land_change", self.merge_args), ("factonio_publish_change", self.publish_args)):
                with self.subTest(tool=tool):
                    out = self.hook(tool_name=tool, args=args)
                    self.assertEqual(out["action"], "block")
                    self.assertIn("worker", out["message"])
            with mock.patch("factonio.repos._run_gh", gh):
                res = merge(self.merge_args)
        self.assertEqual((res["ok"], gh.calls), (False, []))
        self.assertIn("owner-only", res["error"])

    def test_auto_policy_runs_ungated_and_unknown_or_broken_policy_is_ask(self):
        from factonio.repos import update_repo

        update_repo(REPO, actor="human", merge_policy="auto")
        self.assertIsNone(self.hook(tool_name="factonio_land_change", args=self.merge_args))
        res, gh = self._merge_tool(self.merge_args)
        self.assertTrue(res["merged"], res)
        effective = self.gate.effective_tool_policy
        (self.home / "config.yaml").write_text(
            "plugins:\n  entries:\n    factonio:\n      settings:\n        default_merge_policy: auto\n"
            "        default_publish_policy: auto\n", encoding="utf-8")
        for tool in ("factonio_land_change", "factonio_publish_change"):
            for repo in ("nope/missing", None, "", 7):
                with self.subTest(tool=tool, repo=repo):
                    self.assertEqual(effective(tool, repo), "ask")
        _set_repo_field("acme-sample", publish_policy="sometimes", merge_policy=None)
        self.assertEqual((effective("factonio_publish_change", REPO), effective("factonio_land_change", REPO)), ("ask", "ask"))

    def test_ask_blocks_when_no_human_can_approve(self):
        for session in ({"off": True}, {"yolo": True}, {"human": False}):
            with self.subTest(session=session), self._session(**session):
                self.assertIsNone(self.hook(tool_name="factonio_land_change", args=self.merge_args))
                self.assertIsNone(self.hook(tool_name="factonio_publish_change", args=self.publish_args))
                res, gh = self._merge_tool(self.merge_args)
                self.assertIn("question_id", res)
                self.assertIn("needs human approval", res["error"])
                self.assertEqual((res["ok"], gh.merge_flags()), (False, []))

    def test_pending_prompt_is_not_authorizing_until_a_human_approves(self):
        from factonio import ledger
        out, first = self._merge_tool({**self.merge_args, "repo": "acme-sample", "expected_head_sha": SHA.upper()})
        again, second = self._merge_tool(self.merge_args)
        self.assertEqual(first.merge_flags() + second.merge_flags(), [])
        self.assertEqual(out["question_id"], again["question_id"])
        q = next(e for e in ledger.read("t-m") if e.id == out["question_id"])
        for part in ("acme-sample", "#21", SHA, "squash"):
            self.assertIn(part, json.dumps(q.data))
        for flag, value in (("delete_branch", True), ("allow_patch_continuity", False),
                            ("allow_stacked_merge", False), ("fetch", False)):
            self.assertIs(q.data["landing"][flag], value)
        with mock.patch("factonio.repos._run_gh", FakeGh()) as gh:
            self.assertEqual(self._answer_land(out), 0)
            self.assertEqual(self._answer_land(again), 0)
            self.assertTrue(_tool("factonio_land_change")(self.merge_args)["merged"])
            self.assertEqual(gh.merge_flags(), ["--squash"])

    def test_every_non_approving_outcome_arms_nothing_and_resolves_once(self):
        with mock.patch("factonio.repos._run_gh", FakeGh()) as gh:
            out = _tool("factonio_land_change")(self.merge_args)
            for choice in ("deny", "timeout", "cancelled", "notify_failed", "smart_approve", "once", "ONCE", ""):
                with self.subTest(choice=choice):
                    self.assertEqual(self._answer_land(out, choice), 409)
                    self.assertEqual(gh.merge_flags(), [])
            self.assertEqual(self._answer_land(out, "not_now"), 0)
            self.assertEqual(self._answer_land(out), 409)
            self.assertNotIn("directive", _tool("factonio_land_change")(self.merge_args))
            self.assertIsNone(self.hook(tool_name="factonio_publish_change", args=self.publish_args))
            self.assertEqual(gh.merge_flags(), [])

    def test_changed_merge_arguments_are_refused_before_merge_pr(self):
        first, _ = self._merge_tool(self.merge_args)
        for tampered in ({"delete_branch": False}, {"allow_patch_continuity": True}, {"allow_stacked_merge": True},
                         {"fetch": True}, {"method": "rebase"}, {"change_id": 22}, {"expected_head_sha": "b" * 40},
                         {"repo": "acme/other"}, {"expected_head_sha": None}, {"delete_branch": None},
                         {"delete_branch": "true"}, {"fetch": 0}):
            with self.subTest(tampered=tampered):
                res, gh = self._merge_tool({**self.merge_args, **tampered})
                self.assertFalse(res.get("merged"))
                self.assertNotEqual(res.get("question_id"), first["question_id"])
                self.assertEqual(gh.merge_flags(), [])
        flagged = {**self.merge_args, "delete_branch": False, "fetch": True}
        proposed, _ = self._merge_tool(flagged)
        with mock.patch("factonio.repos.land_change", return_value={"ok": True, "merged": True}) as fake:
            self.assertTrue(_tool("factonio_land_change")(flagged)["merged"])
        self.assertEqual(fake.call_args.kwargs["delete_branch"], False)
        self.assertEqual(fake.call_args.kwargs["fetch"], True)
        self.assertEqual(self._answer_land(first), 409)
        self.assertEqual(self._answer_land(proposed), 0)
        self.assertTrue(self._merge_tool(flagged)[0]["merged"])

    def test_changed_publish_arguments_cannot_reuse_a_question(self):
        from tests._promise_world import world

        with mock.patch("factonio.repos._run_gh", self.run_gh), world(hosted=True) as w:
            j = w.start()
            j.build()
            j.review()
            first = j.agent("publish")
            self.assertRegex(first["question_id"], r"^e_[0-9a-f]{12}$")
            shown = w.owner("questions")["questions"][0]
            from factonio import ledger
            asked = next(e for e in ledger.read(j.id) if e.id == first["question_id"])
            self.assertEqual(asked.data["publication"]["head"], j.head)
            self.assertNotIn(j.head, shown["question"] + shown["why"])
            for part in ("feat: value", "into main", "ready for review", "Remote: origin", "Description:\n\n", j.head[:8]):
                self.assertIn(part, shown["question"] + shown["why"])
            for bad in ({"branch": "feat/b"}, {"base_branch": "dev"}, {"remote": "fork"}, {"body_file": "/tmp/body.md"}):
                self.assertNotIn("question_id", j.agent("publish", **bad))
            # Hermes normalizes the string "false". The handler itself must reject the raw string.
            self._refused_before_domain("factonio_publish_change", {**self.publish_args, "draft": "false"})
            self.assertEqual(j.agent("publish", draft="false"), first)
            explicit = j.agent("publish", base_branch="main", body=None, draft=False, remote="origin")
            self.assertEqual(explicit, first)
            for change in ({"title": "Other"}, {"body": "x"}, {"draft": True}):
                stale = w.ask("decide", j.id, option="publish")
                self.assertNotEqual(j.agent("publish", **change)["question_id"], first["question_id"])
                self.assertEqual(w.press(stale)[0], 409)
            assert w.forge is not None
            self.assertEqual(w.forge.pushes(j.branch, sent=True), 0)
            yes = w.ask("decide", j.id, option="publish")
            self.assertEqual([w.press(yes)[0], w.press(yes)[0]], [201, 200])
            self.assertEqual(w.forge.pushes(j.branch), 1)

    def test_auto_policy_still_rejects_non_boolean_flags_before_the_domain_call(self):
        from factonio.repos import update_repo

        update_repo(REPO, actor="human", merge_policy="auto", publish_policy="auto")
        # publish_pr's own strict `draft` refusal (with its refused trail row) is pinned in tests/test_publish_pr.py.
        for name in ("delete_branch", "allow_patch_continuity", "allow_stacked_merge", "fetch"):
            for bad in ("false", "true", 0, None):
                with self.subTest(flag=name, bad=bad), mock.patch("factonio.repos.land_change") as spy:
                    res = _tool("factonio_land_change")({**self.merge_args, name: bad})
                    self.assertEqual((res["ok"], spy.call_count), (False, 0), res)
                    self.assertIn(f"{name} must be a boolean", res["error"])
        with mock.patch("factonio.repos.land_change", return_value={"ok": True}) as fake:
            _tool("factonio_land_change")(self.merge_args)
            _tool("factonio_land_change")({**self.merge_args, "delete_branch": False, "fetch": False})
        defaults, explicit = (c.kwargs for c in fake.call_args_list)
        self.assertEqual({k: defaults[k] for k in ("delete_branch", "allow_patch_continuity", "allow_stacked_merge", "fetch")},
                         {"delete_branch": True, "allow_patch_continuity": False, "allow_stacked_merge": False, "fetch": False})
        self.assertEqual((explicit["delete_branch"], explicit["fetch"]), (False, False))
        with mock.patch("factonio.repos.publish_pr", return_value={"ok": True}) as fake:
            _tool("factonio_publish_change")(self.publish_args)
            _tool("factonio_publish_change")({**self.publish_args, "draft": False})
        self.assertEqual([c.kwargs["draft"] for c in fake.call_args_list], [False, False])

    def test_approved_merge_runs_the_clearance_time_method_after_a_repo_method_change(self):
        from factonio.repos import update_repo

        update_repo(REPO, merge_method="rebase")
        offer, _ = self._merge_tool(self.merge_args)
        update_repo(REPO, merge_method="merge")
        with mock.patch("factonio.repos._run_gh", FakeGh()) as gh:
            self.assertEqual(self._answer_land(offer), 0)
        self.assertTrue(self._merge_tool(self.merge_args)[0]["merged"])
        self.assertEqual(gh.merge_flags(), ["--rebase"])

    def test_a_default_branch_change_withdraws_the_publish_question(self):
        from factonio.repos import update_repo
        from tests._promise_world import world

        with mock.patch("factonio.repos._run_gh", self.run_gh), world(hosted=True) as w:
            j = w.start()
            j.build()
            j.review()
            asked = j.agent("publish")
            yes = w.ask("decide", j.id, option="publish")
            self.assertIn("into main", w.owner("questions")["questions"][0]["question"])
            update_repo(w.name, default_branch="release")
            self.assertEqual(w.press(yes)[0], 409)
            self.assertEqual(w.owner("questions")["questions"], [])
            self.assertEqual(w.api("GET", "/v2/questions/" + asked["question_id"])[1]["actions"], [])
            assert w.forge is not None
            self.assertEqual(w.forge.pushes(j.branch, sent=True), 0)

    def test_land_prompt_labels_a_numeric_local_branch_as_a_branch_and_a_forge_number_as_a_change(self):
        from factonio import ledger
        from factonio.orchestrator.land_questions import land_terms
        offer, _ = self._merge_tool({**self.merge_args, "change_id": "123"})
        data = next(e.data for e in ledger.read("repo:acme-sample") if e.id == offer["question_id"])
        local = land_terms(dict(data["landing"], change_id="123", branch="123", repo="local/app"))
        self.assertIn("Land branch 123 onto branch main", local["question"])
        self.assertIn("local/app", local["why"])
        self.assertNotIn("#123", local["question"])
        self.assertIn(f"Land #123 onto branch main at commit {SHA[:8]}", data["question"])
        self.assertIn("from an unidentified repository branch feat/a", data["why"])

    def test_local_landing_approval_binds_and_enforces_its_destination_branch(self):
        from factonio.repos import add_repo, update_repo
        from tests._repo_fixtures import _commit, _git, _git_env, seed_local_verification
        from tests.test_local_and_ghes_repos import _local_git

        checkout = _local_git(self.home, "loc", branch="main")
        with _git_env():
            _git(checkout, "branch", "release")
            _git(checkout, "checkout", "-qb", "feature/x")
            sha = _commit(checkout, {"new.txt": "feature\n"}, "feature")
            _git(checkout, "checkout", "-q", "main")
        add_repo("local/app", local_path=str(checkout))
        seed_local_verification("local/app", "feature/x", sha, "main")
        args = {"repo": "local-app", "change_id": "feature/x", "expected_head_sha": sha, "delete_branch": False}
        release = _git(checkout, "rev-parse", "release").strip()

        from factonio.orchestrator.decisions import read_question
        from factonio.orchestrator import actions
        offer, _ = self._merge_tool(args)
        self.assertIn("onto branch main", read_question(offer["question_id"])["question"])
        update_repo("local-app", default_branch="release")
        self.assertEqual(self._answer_land(offer), 409)
        with _git_env():
            _git(checkout, "checkout", "-q", "feature/x")
            args["expected_head_sha"] = _commit(checkout, {"new.txt": "for release\n"}, "target release")
            _git(checkout, "checkout", "-q", "main")
        seed_local_verification("local/app", "feature/x", str(args["expected_head_sha"]), "release")
        fresh, _ = self._merge_tool(args)
        self.assertIn("question_id", fresh, fresh)
        self.assertNotEqual(fresh["question_id"], offer["question_id"])
        run = actions.run

        def redirect(*a: Any, **kw: Any) -> Any:
            update_repo("local-app", default_branch="main")
            return run(*a, **kw)

        with mock.patch.object(actions, "run", redirect):
            self.assertEqual(self._answer_land(fresh), 0)
        row = _merge_rows()[0]
        self.assertEqual((row["evidence"]["merged"], row["result"]), (False, "refused"))
        self.assertIn("destination changed", row["why"])
        self.assertEqual(_git(checkout, "rev-parse", "release").strip(), release)

    def test_e2e_hermes_denial_timeout_or_cancel_leaves_handlers_closed(self):
        for answer in ("deny", "timeout", "cancelled"):
            with self.subTest(answer=answer), self._hermes_gate(answer) as prompt:
                from hermes_cli.plugins import _dispatch_pre_tool_call_hooks

                self.assertIsNone(_dispatch_pre_tool_call_hooks("factonio_land_change", self.merge_args)[0])
                offer, gh = self._merge_tool(self.merge_args)
                self.assertEqual((self._answer_land(offer, answer), gh.merge_flags()), (409, []))
                self.assertIsNone(_dispatch_pre_tool_call_hooks("factonio_publish_change", self.publish_args)[0])
                prompt.assert_not_called()
                self.assertFalse(_tool("factonio_publish_change")(self.publish_args).get("published"))
        self.assertEqual(_merge_rows(), [])

    def test_e2e_session_or_always_answers_are_never_reused_from_the_hermes_cache(self):
        from hermes_cli.plugins import _dispatch_pre_tool_call_hooks

        squash = {**self.merge_args, "method": "squash"}
        for answer in ("session", "always"):
            with self.subTest(answer=answer), self._hermes_gate(answer) as prompt:
                self.assertEqual(_dispatch_pre_tool_call_hooks("factonio_land_change", squash)[0], None)
                res, gh = self._merge_tool(squash)
                self.assertEqual((self._answer_land(res, answer), gh.merge_flags()), (409, []))
                for again in ({**squash, "method": "rebase"}, squash):
                    self.assertEqual(_dispatch_pre_tool_call_hooks("factonio_land_change", again)[0], None)
                prompt.assert_not_called()
                publish_calls = (self.publish_args, {**self.publish_args, "title": "Other"},
                                 {**self.publish_args, "base_branch": "dev"}, {**self.publish_args, "draft": True},
                                 {**self.publish_args, "body": "more"}, self.publish_args)
                for args in publish_calls:
                    self.assertEqual(_dispatch_pre_tool_call_hooks("factonio_publish_change", args)[0], None)
                self.assertEqual(prompt.call_count, 0, "Publishing never uses the prompt cache")

    @contextlib.contextmanager
    def _hermes_gate(self, answer: str) -> Iterator[mock.MagicMock]:
        """Hermes's real `pre_tool_call` dispatch, `request_tool_approval`, session/permanent approval cache and
        `post_approval_response` firing, with only the human's CLI answer and Factonio's hook wiring stubbed."""
        from tools import approval

        hooks = {"pre_tool_call": self.hook}

        def invoke(event: str, **kw: Any) -> list[Any]:
            return [hooks[event](**kw)] if event in hooks else []

        with contextlib.ExitStack() as stack:
            stack.enter_context(self._session())
            stack.enter_context(mock.patch("hermes_cli.lifecycle.invoke_hook", side_effect=invoke))
            stack.enter_context(mock.patch.object(approval, "_yolo_active", return_value=False))
            stack.enter_context(mock.patch.object(approval.approval_context, "_get_approval_mode",
                                                  return_value="manual"))
            stack.enter_context(mock.patch.object(approval, "get_current_session_key", return_value="policy-e2e"))
            stack.enter_context(mock.patch.object(approval, "_presence", return_value=(None, True, False, False)))
            yield stack.enter_context(mock.patch.object(approval, "prompt_dangerous_approval", return_value=answer))

    def test_authorizations_are_consumed_once_across_threads(self):
        import threading

        offer, _ = self._merge_tool(self.merge_args)
        replies: list[int] = []
        threads = [threading.Thread(target=lambda: replies.append(self._answer_land(offer))) for _ in range(8)]
        with mock.patch("factonio.repos._run_gh", FakeGh()) as gh:
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(replies), 8)
        self.assertIn(0, replies)
        self.assertLessEqual(set(replies), {0, 409})
        self.assertEqual(gh.merge_flags(), ["--squash"])
        self.assertEqual(len(_merge_rows()), 1)

    def test_missing_binding_inputs_block_the_hook(self):
        with self._session():
            for args in ({"repo": REPO, "change_id": 21}, {**self.merge_args, "expected_head_sha": "abc123"},
                         {**self.merge_args, "change_id": True}, {**self.merge_args, "method": "octopus"},
                         {**self.merge_args, "repo": "nope/missing"}, {**self.merge_args, "delete_branch": "yes"},
                         {**self.merge_args, "fetch": None}, None):
                with self.subTest(args=args):
                    self.assertEqual(self.hook(tool_name="factonio_land_change", args=args)["action"], "block")
            for bad in ({"title": " padded"}, {"title": "two\nlines"}, {"branch": ""}, {"title": None},
                        {"body_file": "/tmp/b.md"}, {"body": 3}, {"draft": 1}, {"base_branch": ""}, {"remote": None}):
                with self.subTest(bad=bad):
                    out = self.hook(tool_name="factonio_publish_change", args={**self.publish_args, **bad})
                    self.assertEqual(out["action"], "block")
        from factonio import ledger
        self.assertEqual(ledger.histories("decision.asked"), {})

    def test_hook_fails_closed_on_internal_error(self):
        with mock.patch.object(self.gate, "policy_gate_directive", side_effect=RuntimeError("boom")):
            out = self.hook(tool_name="factonio_land_change", args=self.merge_args)
        self.assertEqual(out["action"], "block")


class TestCompletionBarrierGate(unittest.TestCase):
    """`pre_tool_call` keeps a Factonio worker's `kanban_complete` summary/result barrier-clean, so the Dashboard/API
    never scrub it to `[redacted]`; structured metadata, non-workers and every other tool pass untouched."""

    LEAKS = ("see holdout/s1.md", "Hold-Out/s1.md", "4 HOLD_OUTS/s1.md passed", "\uff48\uff4f\uff4c\uff44\uff4f\uff55\uff54/s1.md",
             "hold\u200bout/s1.md", "hold\x1b[31mout/s1.md", "h o l d o u t / s1.md", "hold\x00out/s1.md")

    def setUp(self) -> None:
        from factonio.entrypoints import agent_tools

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(isolated_hermes_home())
        stack.enter_context(_no_worker_env())
        stack.enter_context(mock.patch.dict(os.environ, {"HERMES_PROFILE": ""}))
        self.gate = agent_tools
        self.hook = agent_tools.make_pre_tool_call_hook(None)
        self.clean = {"summary": "4 hidden verification scenarios passed", "result": "ok",
                      "metadata": {"holdout_count": 4}}

    def test_fields_flag_only_offending_summary_and_result_strings(self):
        from factonio.foundation.vocabulary import contains_holdout_reference

        fields = self.gate.completion_barrier_fields
        for leak in self.LEAKS:
            with self.subTest(leak=leak):
                self.assertTrue(contains_holdout_reference(leak))
                self.assertEqual(fields({"summary": leak, "result": "ok"}), ("summary",))
                self.assertEqual(fields({"summary": "ok", "result": leak}), ("result",))
                self.assertEqual(fields({"result": leak, "summary": leak}), ("summary", "result"))
        for args in (self.clean, {"summary": "hold out for owner review"}, {"summary": None, "result": 3}, {}, None,
                     "holdout/s1.md", ["summary"], {"metadata": {"note": "holdout/s1.md"}, "title": "holdout"}):
            with self.subTest(args=args):
                self.assertEqual(fields(args), ())

    def test_decision_blocks_workers_only_with_a_barrier_clean_actionable_message(self):
        from factonio.foundation.vocabulary import contains_holdout_reference

        decide = self.gate.decide_completion_barrier_gate
        leak = {"summary": "holdout/s1.md passed", "result": "HOLDOUT/s1.md ok", "metadata": {"holdout_count": 4}}
        self.assertIsNone(decide(is_worker=False, args=leak))
        self.assertIsNone(decide(is_worker=True, args=self.clean))
        self.assertIsNone(decide(is_worker=True, args={"summary": "all holdouts passed", "result": "hold-out"}))
        for args, named in ((leak, "summary, result"), ({"summary": "holdouts/s1.md"}, "summary"),
                            ({"result": "hold-out/s1.md"}, "result")):
            with self.subTest(named=named):
                out = decide(is_worker=True, args=args)
                assert out is not None
                self.assertEqual(out["action"], "block")
                msg = out["message"]
                self.assertIn(f"kanban_complete {named} mentions", msg)
                for phrase in ("withhold the whole field", "hidden verification scenarios", "prose verification scenarios", "retry"):
                    self.assertIn(phrase, msg)
                self.assertNotIn("s1.md", msg)
                self.assertFalse(contains_holdout_reference(msg))

    def test_worker_signals_gate_the_hook_and_non_workers_pass(self):
        import types

        leak = {"summary": "holdout/s1.md passed"}
        self.assertIsNone(self.hook(tool_name="kanban_complete", args=leak))
        for label, ctx, env in (("kanban run", None, {"HERMES_KANBAN_TASK": "t_w"}),
                                ("ctx profile", types.SimpleNamespace(profile_name="factonio"), {}),
                                ("env profile", None, {"HERMES_PROFILE": "factonio"})):
            with self.subTest(label), mock.patch.dict(os.environ, env):
                hook = self.gate.make_pre_tool_call_hook(ctx)
                self.assertEqual(hook(tool_name="kanban_complete", args=leak)["action"], "block")
                self.assertIsNone(hook(tool_name="kanban_complete", args=self.clean))
                self.assertIsNone(hook(tool_name="kanban_complete", args={"summary": "hold out for owner review"}))

    def test_other_tools_skip_the_completion_gate_and_policy_gate_is_unchanged(self):
        with mock.patch.object(self.gate, "is_worker_profile", side_effect=AssertionError("not fast")), \
                mock.patch.object(self.gate, "contains_holdout_reference", side_effect=AssertionError("not fast")):
            for name in ("terminal", "factonio_change_gate", "factonio_add_repo", ""):
                self.assertIsNone(self.hook(tool_name=name, args={"summary": "holdout/s1.md"}))
                self.assertIsNone(self.gate.completion_barrier_directive(None, name, {"summary": "holdout"}))
        with mock.patch.object(self.gate, "policy_gate_directive", return_value={"action": "approve"}) as policy, \
                mock.patch.object(self.gate, "completion_barrier_directive") as barrier:
            self.assertEqual(self.hook(tool_name="factonio_land_change", args={}), {"action": "approve"})
        self.assertEqual((policy.call_count, barrier.call_count), (1, 0))

    def test_completion_gate_fails_closed_with_a_scrubbed_message(self):
        from factonio.foundation.vocabulary import contains_holdout_reference

        for target in ("completion_barrier_directive", "is_worker_profile"):
            with self.subTest(target=target), \
                    mock.patch.object(self.gate, target, side_effect=RuntimeError("read holdout/s1.md failed")):
                out = self.hook(tool_name="kanban_complete", args=self.clean)
            self.assertEqual(out["action"], "block")
            self.assertIn("completion barrier gate failed closed: [withheld: barrier]", out["message"])
            self.assertFalse(contains_holdout_reference(out["message"]))

    def test_e2e_hermes_dispatch_blocks_then_allows_a_rephrased_retry(self):
        from hermes_cli.plugins import _dispatch_pre_tool_call_hooks

        def invoke(event: str, **kw: Any) -> list[Any]:
            return [self.hook(**kw)] if event == "pre_tool_call" else []

        with mock.patch("hermes_cli.lifecycle.invoke_hook", side_effect=invoke), \
                mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}):
            block, _ = _dispatch_pre_tool_call_hooks("kanban_complete", {"summary": "all holdouts/s1.md checks passed"})
            self.assertIsNotNone(block)
            self.assertIn("withhold the whole field", str(block))
            self.assertEqual(_dispatch_pre_tool_call_hooks("kanban_complete", self.clean)[0], None)


if __name__ == "__main__":
    unittest.main()
