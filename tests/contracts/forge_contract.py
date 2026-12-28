"""Shared `ports.ForgeAdapter` conformance contract, run against every built-in adapter by
`tests/test_forge_contracts.py`.

Mix `ForgeContract` into a ``unittest.TestCase`` and set ``spec`` (a valid repository spec), ``change_id`` (a valid
Change id) and ``bad_change_ids``, plus ``make_adapter()``. Every case is hermetic: a runner that fails the test
is installed, so no contract case may reach ``git`` / ``gh`` / ``glab``.
"""

from __future__ import annotations

import dataclasses
import re
import shlex
import subprocess
import sys
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

SHA = "ab" * 20
BAD_SPECS = ("", "a", "../x", "a/..", "./b", "-a/b", "a b/c", "a/b\n", "a//b", "holdout/x", "https://h.io/a",
             "https://user@h.io/a/b")


def _no_subprocess(argv: list[str], **_: Any) -> subprocess.CompletedProcess:
    raise AssertionError(f"contract cases must not spawn {argv!r}")


class ForgeContract:
    spec: str = ""
    change_id: Any = None
    bad_change_ids: tuple[Any, ...] = ()

    def make_adapter(self) -> Any:  # pragma: no cover - every subclass overrides it
        raise NotImplementedError

    def setUp(self) -> None:
        from factonio.foundation import git_cli

        self.adapter = self.make_adapter()
        self.repo = self.adapter.parse_spec(self.spec)
        guard = git_cli.use_runner(_no_subprocess)
        guard.__enter__()
        t: Any = self
        t.addCleanup(guard.__exit__, None, None, None)

    def test_satisfies_the_forge_adapter_protocol(self) -> None:
        from factonio.foundation.ports import ForgeAdapter
        from factonio.foundation.vocabulary import FORGE_IDS

        t: Any = self
        t.assertIsInstance(self.adapter, ForgeAdapter)
        t.assertIn(self.adapter.id, FORGE_IDS)
        t.assertIsInstance(self.adapter.workflow_globs, tuple)
        t.assertTrue(all(isinstance(g, str) and g for g in self.adapter.workflow_globs))
        t.assertTrue(self.adapter.default_host is None or isinstance(self.adapter.default_host, str))

    def test_is_registered_once_on_package_import(self) -> None:
        import factonio  # noqa: F401 - package import runs register_builtin_adapters()
        from factonio.adapters import register_builtin_adapters
        from factonio.foundation.registries import FORGE_REGISTRY

        t: Any = self
        before = FORGE_REGISTRY.ids()
        registered = FORGE_REGISTRY.get(self.adapter.id)
        register_builtin_adapters()
        t.assertIs(type(registered), type(self.adapter))
        t.assertIs(FORGE_REGISTRY.get(self.adapter.id), registered)
        t.assertEqual(FORGE_REGISTRY.ids(), before)
        t.assertEqual(sorted(before), ["github", "gitlab", "local"])

    def test_parse_spec_returns_an_immutable_normalized_identity(self) -> None:
        t: Any = self
        t.assertEqual(self.repo.forge, self.adapter.id)
        t.assertRegex(self.repo.slug, r"\A[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
        t.assertGreaterEqual(len(self.repo.path.split("/")), 2)
        t.assertNotEqual(self.repo.host, self.adapter.default_host or "")
        with t.assertRaises(dataclasses.FrozenInstanceError):
            self.repo.path = "x/y"
        t.assertEqual(self.adapter.parse_spec(self.spec), self.repo)

    def test_parse_spec_fails_closed(self) -> None:
        t: Any = self
        for bad in (*BAD_SPECS, None, 7):
            with t.subTest(spec=bad), t.assertRaises(ValueError):
                self.adapter.parse_spec(bad)

    def test_urls_are_forge_https_links_or_none(self) -> None:
        t: Any = self
        for url in (self.adapter.repo_url(self.repo), self.adapter.change_url(self.repo, self.change_id),
                    self.adapter.issue_url(self.repo, 3)):
            t.assertTrue(url is None or url.startswith(f"https://{self.repo.host or self.adapter.default_host}/"), url)
        if self.adapter.default_host is None:
            t.assertIsNone(self.adapter.change_url(self.repo, self.change_id))

    def test_invalid_change_ids_fail_closed(self) -> None:
        from factonio.foundation.ports import CloseChangeReq, LandReq

        t: Any = self
        for bad in self.bad_change_ids:
            with t.subTest(change_id=bad):
                land = self.adapter.land_change(LandReq(self.repo, bad, SHA, "merge", base_branch="main"))
                close = self.adapter.close_change(CloseChangeReq(self.repo, bad, "abandoned", delete_branch=True))
                t.assertEqual((land.ok, land.merged, close.ok, close.closed), (False, False, False, False))
                t.assertTrue(land.error and close.error)

    def test_land_rejects_invalid_requests_before_any_command(self) -> None:
        from factonio.foundation.ports import LandReq

        t: Any = self
        for sha, method in (("abc", "merge"), (SHA[:39], "squash"), (SHA, "octopus"), (SHA.upper() + " ", "merge")):
            with t.subTest(sha=sha, method=method):
                res = self.adapter.land_change(LandReq(self.repo, self.change_id, sha, method, base_branch="main"))
                t.assertFalse(res.ok)
                t.assertFalse(res.merged)
                t.assertIsNone(res.landed_sha)
                t.assertEqual(res.method, method)

    def test_close_rejects_unknown_reasons_before_any_command(self) -> None:
        from factonio.foundation.ports import CloseChangeReq

        t: Any = self
        for reason, sha in (("merged", None), ("", None), ("abandoned", "nope")):
            with t.subTest(reason=reason):
                res = self.adapter.close_change(CloseChangeReq(self.repo, self.change_id, reason,
                                                               expected_head_sha=sha, delete_branch=True))
                t.assertEqual((res.ok, res.closed, res.already_closed), (False, False, False))

    def test_refspec_targets_the_factonio_change_namespace_or_none(self) -> None:
        t: Any = self
        refspec = self.adapter.fetch_change_refspec(self.repo, self.change_id)
        if refspec is not None:
            t.assertRegex(refspec, rf"\A\+refs/[a-z-]+/{self.change_id}/head:refs/factonio/change/{self.change_id}/head\Z")

    def test_card_snippets_are_single_shell_quoted_lines(self) -> None:
        t: Any = self
        snippets = self.adapter.card_snippets(self.repo, change_id=self.change_id, branch="feat/it's",
                                              base_branch="main")
        for text in dataclasses.astuple(snippets):
            t.assertIsInstance(text, str)
            t.assertNotIn("\n", text)
            if text:
                t.assertIsInstance(shlex.split(text), list)
        t.assertEqual(dataclasses.astuple(self.adapter.card_snippets(self.repo)), ("", "", "", ""))

    def test_doctor_checks_name_a_tool_and_argv(self) -> None:
        t: Any = self
        names = [c.name for c in self.adapter.doctor_checks()]
        t.assertEqual(len(names), len(set(names)))
        for check in self.adapter.doctor_checks():
            t.assertRegex(check.tool, r"\A[a-z]+\Z")
            t.assertIsInstance(check.args, tuple)
            t.assertTrue(check.hint)

    def test_origin_url_of_a_filesystem_path_is_not_a_forge_identity(self) -> None:
        t: Any = self
        for url in ("/srv/x/y.git", "../a/b", "file:///srv/a/b.git", "", None):
            t.assertIsNone(self.adapter.parse_origin_url(url))
        t.assertIsNone(re.search(r"\s", self.repo.path))
