"""Owner-only integration fork settings: registration, audited edits and fork destination checks on real Git remotes,
offline. ``-k ForkRegistrationFlow`` is normal use, ``-k ForkRegistrationGuard`` refusal and rollback."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests import test_cli_and_tools as cli_tests
from tests._env import WORKER_ORIGINS, isolated_hermes_home, worker_origin

from factonio.foundation.git_cli import clean_git_env

FIELDS = ("integration_remote", "integration_repo", "integration_publish_policy", "integration_merge_policy")
PAIR = {"integration_remote": "fork", "integration_repo": "me/app"}
URL = "/api/plugins/factonio/repos/acme-app"
SECRET = "ghp_topsecret"


def _git(checkout: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True, env=clean_git_env())


class _Fork:
    """A registered upstream whose real checkout has an ``origin`` and a ``fork`` remote."""

    def __init__(self, home: Path, upstream: str, origin: str, fork: str, **add: Any) -> None:
        from factonio.repos import add_repo

        self.home, self.upstream, self.add_args = home, upstream, add
        self.checkout = home / "dev" / "app"
        self.checkout.mkdir(parents=True)
        _git(self.checkout, "init", "-q")
        _git(self.checkout, "remote", "add", "origin", origin)
        _git(self.checkout, "remote", "add", "fork", fork)
        self.slug = add_repo(upstream, local_path=str(self.checkout), clone=False, inspect_remote=False,
                             **add)["repo"]["slug"]

    def git(self, *args: str) -> None:
        _git(self.checkout, *args)

    def readd(self, **fields: Any) -> dict[str, Any]:
        from factonio.repos import add_repo

        return add_repo(self.upstream, local_path=str(self.checkout), clone=False, inspect_remote=False,
                        **self.add_args, **fields)["repo"]

    def update(self, **fields: Any) -> dict[str, Any]:
        from factonio.repos import update_repo

        return update_repo(self.slug, actor="cli", **fields)["repo"]

    def resolve(self) -> Any:
        from factonio.repos import get_repo, resolve_integration_fork

        return resolve_integration_fork(get_repo(self.slug))

    @property
    def store(self) -> Path:
        return self.home / "plugin-data" / "factonio" / "repos.json"

    def saved(self) -> dict[str, Any]:
        entry = json.loads(self.store.read_text(encoding="utf-8"))[self.slug]
        return {f: entry[f] for f in FIELDS if f in entry}

    def rows(self) -> list[tuple[str, list[str]]]:
        from factonio import trail

        rows = [r for r in trail.query_decisions(limit=100) if r["decision"] == "update_repo"]
        return [(r["actor"], r["evidence"]["updated_fields"]) for r in reversed(rows)]


@contextlib.contextmanager
def _fork(upstream: str = "acme/app", origin: str = "https://github.com/acme/app.git",
          fork: str = "git@github.com:me/app.git", **add: Any) -> Iterator[_Fork]:
    with isolated_hermes_home() as home, mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1"}):
        yield _Fork(home, upstream, origin, fork, **add)


def _client() -> tuple[Any, dict[str, str]]:
    """The plugin router behind the Hermes host's own session-token middleware, and the signed-in header."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from hermes_cli import web_server

    from dashboard import plugin_api

    app = FastAPI()
    app.middleware("http")(web_server.auth_middleware)
    app.include_router(plugin_api.router, prefix="/api/plugins/factonio")
    return TestClient(app, raise_server_exceptions=False), {
        web_server._SESSION_HEADER_NAME: web_server._SESSION_TOKEN}


class TestForkRegistrationFlow(unittest.TestCase):
    def test_owner_cli_adds_updates_and_clears_with_one_audit_row_each(self) -> None:
        with _fork() as fx:
            run = cli_tests.TestUpdateCli()._cli()
            add = ("add", "acme/app", "--path", str(fx.checkout), "--no-clone")
            info = {"repo": "acme/app", "url": "u", "default_branch": "main", "required_checks": [],
                    "has_required_checks": False}
            with mock.patch("factonio.repos.inspect_github_repo", return_value=info):
                code, out, err = run(*add, "--publish-policy", "auto", "--merge-policy", "auto",
                                     "--integration-remote", "fork", "--integration-repo", "me/app")
                self.assertEqual(code, 0, out + err)
                self.assertIn("  Integration fork: me/app (remote fork) | Publish: ask | Merge: ask\n", out)
                self.assertEqual(fx.saved(), PAIR)
                self.assertEqual(run(*add)[0], 0)
            self.assertEqual(fx.saved(), PAIR, "re-registration keeps omitted settings")
            code, out, err = run("update", "acme/app", "--integration-publish-policy", " AUTO ")
            self.assertEqual(code, 0, out + err)
            self.assertIn("| Publish: auto | Merge: ask\n", out)
            code, out, _ = run("--json", "update", "acme/app", "--integration-merge-policy", "auto", "--max-retries", "4")
            self.assertEqual((code, json.loads(out)["repo"]["max_retries"]), (0, 4), out)
            for flag, left in (("--clear-integration-publish-policy", {**PAIR, "integration_merge_policy": "auto"}),
                               ("--clear-integration", {"integration_merge_policy": "auto"}),
                               ("--clear-integration-merge-policy", {})):
                self.assertEqual(run("update", "acme/app", flag)[0], 0)
                self.assertEqual(fx.saved(), left, flag)
            pair = ["integration_remote", "integration_repo"]
            self.assertEqual(fx.rows(), [("cli", fields) for fields in (
                pair, ["integration_publish_policy"], ["integration_merge_policy", "max_retries"],
                ["integration_publish_policy"], pair, ["integration_merge_policy"])])

    def test_signed_in_dashboard_owner_patches_and_reads_the_saved_repository(self) -> None:
        with _fork(publish_policy="auto", merge_policy="auto") as fx:
            client, auth = _client()
            unset = dict.fromkeys(FIELDS[:2]) | dict.fromkeys(FIELDS[2:], "ask")
            repo = client.get(URL, headers=auth).json()["repo"]
            self.assertEqual({f: repo[f] for f in FIELDS}, unset)
            for body, want in (
                ({**PAIR, "integration_merge_policy": "auto"}, {**PAIR, "integration_publish_policy": "ask",
                                                                "integration_merge_policy": "auto"}),
                ({"integration_merge_policy": None}, {**PAIR, "integration_publish_policy": "ask",
                                                      "integration_merge_policy": "ask"}),
                ({"integration_repo": None}, unset),
            ):
                res = client.patch(URL, headers=auth, json={"confirmed": True, **body})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual({f: res.json()["repo"][f] for f in FIELDS}, want)
                self.assertEqual(client.get(URL, headers=auth).json()["repo"], res.json()["repo"])
            self.assertEqual([actor for actor, _ in fx.rows()], ["human"] * 3)

    def test_equivalent_remote_urls_resolve_to_one_fork_identity(self) -> None:
        for url in ("https://github.com/Me/App", f"https://me:{SECRET}@github.com/me/app.git",
                    "ssh://git@github.com:22/me/app.git", "https://GitHub.com:443/me/app/"):
            with self.subTest(url=url), _fork(fork=url) as fx:
                fx.update(**PAIR)
                fork = fx.resolve()
                self.assertEqual((fork.forge, fork.host, fork.path, fork.slug), ("github", None, "me/app", "me-app"))

    def test_nested_gitlab_fork_on_a_registered_port(self) -> None:
        base = "https://gitlab.internal:8443"
        with _fork("acme/core/app", f"{base}/acme/core/app.git", f"{base}/me/forks/app.git", forge="gitlab",
                   host="gitlab.internal:8443") as fx:
            fx.update(integration_remote="fork", integration_repo="me/forks/app")
            fork = fx.resolve()
            self.assertEqual((fork.forge, fork.host, fork.path), ("gitlab", "gitlab.internal:8443", "me/forks/app"))
            for other in ("https://gitlab.internal/me/forks/app.git", "https://gitlab.internal:9443/me/forks/app.git"):
                fx.git("remote", "set-url", "fork", other)
                with self.subTest(other=other), self.assertRaisesRegex(ValueError, "integration_remote must be"):
                    fx.resolve()

    def test_one_name_can_change_against_the_stored_other(self) -> None:
        with _fork() as fx:
            fx.update(**PAIR)
            fx.git("remote", "add", "second", "https://github.com/me/app")
            self.assertEqual(fx.update(integration_remote="second")["integration_repo"], "me/app")
            with self.assertRaises(ValueError):
                fx.update(integration_repo="you/app")
            self.assertEqual(fx.saved(), {**PAIR, "integration_remote": "second"})

    def test_effective_rewrites_decide_the_destination(self) -> None:
        with _fork(fork="mine:app.git") as fx:
            with self.assertRaises(ValueError):
                fx.update(**PAIR)
            fx.git("config", "url.https://github.com/me/.insteadOf", "mine:")
            fx.update(**PAIR)
            self.assertEqual(fx.saved(), PAIR)

    def test_an_accepted_remote_pushes_only_to_the_fork(self) -> None:
        for name in ("fork", "my_fork", "my.fork"):
            with self.subTest(name), _fork() as fx:
                if name != "fork":
                    fx.git("remote", "rename", "fork", name)
                fx.git("config", "remotes.everything", "origin")  # a group with another name redirects neither remote
                fx.update(**{**PAIR, "integration_remote": name})
                self.assertEqual(fx.resolve().path, "me/app")
                upstream, fork = fx.home / "upstream.git", fx.home / "fork.git"
                for bare in (upstream, fork):
                    _git(fx.home, "init", "-q", "--bare", str(bare))
                fx.git("-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-q", "--allow-empty", "-m", "x")
                fx.git("-c", f"url.{upstream}.insteadOf=https://github.com/acme/app.git",
                       "-c", f"url.{fork}.insteadOf=git@github.com:me/app.git", "push", "-q", name, "HEAD:refs/heads/x")
                self.assertFalse((upstream / "refs" / "heads" / "x").exists())
                self.assertTrue((fork / "refs" / "heads" / "x").exists())

    def test_a_mirror_setting_git_reads_as_false_is_accepted(self) -> None:
        with _fork() as fx:
            for value in ("no", "off", "0", "FALSE"):
                with self.subTest(value):
                    fx.git("config", "remote.fork.mirror", value)
                    fx.update(**PAIR)
                    self.assertEqual(fx.resolve().path, "me/app")

    def test_a_new_repository_is_cloned_and_registered_with_its_fork(self) -> None:
        from factonio.repos import add_repo

        def clone(args: list[str], **_: Any) -> Any:
            checkout = Path(args[-1])
            checkout.mkdir()
            _git(checkout, "init", "-q")
            _git(checkout, "remote", "add", "origin", "https://github.com/acme/z.git")
            _git(checkout, "remote", "add", "fork", "https://github.com/me/z.git")
            return subprocess.CompletedProcess(args, 0, "", "")

        with _fork() as fx, mock.patch("factonio.repos._run_gh", side_effect=clone) as gh:
            entry = add_repo("acme/z", local_path=str(fx.home / "dev" / "z"), inspect_remote=False,
                             **{**PAIR, "integration_repo": "me/z"})["repo"]
            self.assertEqual((entry["integration_repo"], gh.call_count), ("me/z", 1))


class TestForkRegistrationGuard(unittest.TestCase):
    def _unchanged(self, fx: _Fork, call: Any, *args: Any, **kwargs: Any) -> str:
        """``call`` is refused as a ``ValueError`` with no registry or Trail write; returns its message."""
        before, rows = fx.store.read_bytes(), fx.rows()
        with self.assertRaises(ValueError) as caught:
            call(*args, **kwargs)
        self.assertEqual((fx.store.read_bytes(), fx.rows()), (before, rows))
        self.assertNotIn(SECRET, str(caught.exception))
        return str(caught.exception)

    def test_malformed_values_are_refused_without_echo_or_write(self) -> None:
        names = ("", " fork", "fork ", "fork\n", "fo\x00rk", "-fork", "--upload-pack=x", "origin", "ORIGIN", "HEAD",
                 "refs/heads/x", "a..b", "a.lock", "fork.", "fork~1", ".", "f\u00f6rk", "x" * 101, 1, True, ["fork"],
                 f"https://{SECRET}@github.com/me/app", f"git@{SECRET}:me/app")
        repos = ("", "app", " me/app", "me/app ", "me/app\n", "me//app", "/me/app", "me/../app", "-me/app", "local/app",
                 "me/app\x00", 1, ["me/app"], f"https://{SECRET}@github.com/me/app", f"git@{SECRET}:me/app")
        policies = ("", "yes", "inherit", "default", "none", "null", "au to", "auto\x00", True, 1, ["ask"])
        cases = [("integration_remote", v) for v in names] + [("integration_repo", v) for v in repos]
        cases += [(f, v) for f in FIELDS[2:] for v in policies]
        with _fork() as fx:
            fx.update(**PAIR, integration_merge_policy="auto")
            for field, value in cases:
                for call in (fx.update, fx.readd):
                    with self.subTest(field=field, value=value, call=call.__name__):
                        self.assertIn(field, self._unchanged(fx, call, **{field: value}, max_retries=9))

    def test_incomplete_and_contradictory_pairs_are_refused(self) -> None:
        with _fork() as fx:
            for call in (fx.update, fx.readd):
                for fields in ({"integration_remote": "fork"}, {"integration_repo": "me/app"}):
                    self.assertIn("together", self._unchanged(fx, call, **fields))
            fx.update(**PAIR)
            for fields in ({**PAIR, "integration_remote": None}, {**PAIR, "integration_repo": None}):
                self.assertIn("together", self._unchanged(fx, fx.update, **fields))
            run = cli_tests.TestUpdateCli()._cli()
            before = fx.store.read_bytes()
            for argv in (("--clear-integration", "--integration-repo", "me/app"),
                         ("--clear-integration-merge-policy", "--integration-merge-policy", "auto")):
                code, out, _ = run("--json", "update", "acme/app", *argv)
                self.assertEqual((code, json.loads(out)["ok"]), (1, False), out)
            self.assertEqual(fx.store.read_bytes(), before)

    def test_unsafe_destinations_are_refused_at_registration_and_at_every_recheck(self) -> None:
        setups: dict[str, tuple[tuple[str, ...], ...]] = {
            "missing remote": (("remote", "remove", "fork"),),
            "upstream": (("remote", "set-url", "fork", "https://github.com/ACME/App"),),
            "another repository": (("remote", "set-url", "fork", f"https://x:{SECRET}@github.com/you/app"),),
            "another host": (("remote", "set-url", "fork", "https://ghe.example.com/me/app"),),
            "lookalike host": (("remote", "set-url", "fork", "https://github.com.evil.io/me/app"),),
            "another port": (("remote", "set-url", "fork", "https://github.com:8443/me/app"),),
            "local path": (("remote", "set-url", "fork", "/srv/me/app"),),
            "upstream push URL": (("remote", "set-url", "--push", "fork", "https://github.com/acme/app"),),
            "second push URL": (("remote", "set-url", "--push", "fork", "https://github.com/me/app"),
                                ("remote", "set-url", "--add", "--push", "fork", "https://github.com/acme/app")),
            "second fetch URL": (("remote", "set-url", "--add", "fork", "https://github.com/you/app"),),
            "rewritten to upstream": (("config", "url.https://github.com/acme/.insteadOf", "git@github.com:me/"),),
            "push rewritten": (("config", "url.https://github.com/acme/.pushInsteadOf", "git@github.com:me/"),),
            "mirror": (("config", "remote.fork.mirror", "true"),),
            "mirror yes": (("config", "remote.fork.mirror", "yes"),),
            "mirror not a boolean": (("config", "remote.fork.mirror", "notabool"),),
            "mirror false and true": (("config", "remote.fork.mirror", "false"),
                                      ("config", "--add", "remote.fork.mirror", "true")),
            "remote helper": (("config", "remote.fork.vcs", "elsewhere"),),
            "remote group to upstream": (("config", "remotes.fork", "origin"),),
            "remote group with no value": (("config", "remotes.fork", ""),),
            "origin group to fork": (("config", "remotes.origin", "fork"),),
            "origin remote helper": (("config", "remote.origin.vcs", "elsewhere"),),
            "origin moved": (("remote", "set-url", "origin", "https://github.com/me/app"),),
            "origin pushes elsewhere": (("remote", "set-url", "--push", "origin", "https://github.com/me/app"),),
            "no origin": (("remote", "remove", "origin"),),
        }
        for name, commands in setups.items():
            with self.subTest(name), _fork() as fx:
                fx.update(**PAIR)
                for command in commands:
                    fx.git(*command)
                self._unchanged(fx, fx.resolve)
                self._unchanged(fx, fx.update, **PAIR)
                if name != "origin moved":  # registration itself refuses a checkout of another repository
                    self.assertEqual(fx.readd()["integration_repo"], "me/app", "an unrelated re-add keeps the pair")
                fx.update(integration_remote=None)
                self.assertEqual(fx.saved(), {}, "a broken fork can always be cleared")
                with mock.patch("factonio.repos.registry._ensure_hermes_project") as project:
                    self._unchanged(fx, fx.readd, **PAIR)
                project.assert_not_called()

    def test_dashboard_refuses_a_remote_group_named_like_either_remote(self) -> None:
        for name, group in (("fork", "origin"), ("origin", "fork")):
            with self.subTest(name), _fork() as fx:
                client, auth = _client()
                fx.git("config", f"remotes.{name}", group)
                before = fx.store.read_bytes()
                res = client.patch(URL, headers=auth, json={"confirmed": True, **PAIR})
                self.assertEqual(res.status_code, 422, res.text)
                self.assertEqual((fx.store.read_bytes(), fx.rows()), (before, []))

    def test_an_unreadable_group_or_mirror_setting_is_not_taken_as_unset(self) -> None:
        from factonio.repos import repo_origin

        real = repo_origin.run_git_ro
        for key in ("remotes.fork", "remote.fork.mirror"):
            def failing(args: list[str], key: str = key, **kwargs: Any) -> Any:
                proc = real(args, **kwargs)
                return subprocess.CompletedProcess(args, 128, b"", b"") if args[-1] == key else proc

            with self.subTest(key), _fork() as fx, \
                    mock.patch.object(repo_origin, "run_git_ro", side_effect=failing):
                self._unchanged(fx, fx.update, **PAIR)

    def test_an_invalid_pair_is_refused_before_the_repository_is_cloned(self) -> None:
        from factonio.repos import add_repo

        with _fork() as fx, mock.patch("factonio.repos._run_gh") as gh:
            missing = fx.home / "dev" / "z"
            for fields, message in (({"integration_remote": "fork"}, "together"), ({"integration_repo": "me/z"}, "together"),
                                    ({**PAIR, "integration_repo": "ACME/Z"}, "upstream")):
                with self.subTest(fields=fields):
                    self.assertIn(message, self._unchanged(fx, add_repo, "acme/z", local_path=str(missing), **fields))
            gh.assert_not_called()
            self.assertFalse(missing.exists())

    def test_upstream_alias_is_refused_whatever_the_case(self) -> None:
        with _fork(fork="https://github.com/ACME/App") as fx:
            self.assertIn("upstream", self._unchanged(fx, fx.update, integration_remote="fork",
                                                      integration_repo="Acme/APP"))

    def test_a_checkout_is_never_read_from_an_enclosing_repository(self) -> None:
        import shutil

        with _fork() as fx:
            shutil.copytree(fx.checkout / ".git", fx.checkout.parent / ".git")
            shutil.rmtree(fx.checkout / ".git")
            self.assertIn("missing", self._unchanged(fx, fx.update, **PAIR))
            (fx.checkout / ".git").mkdir()
            self._unchanged(fx, fx.update, **PAIR)
            with mock.patch.dict(os.environ, {"GIT_DIR": str(fx.checkout.parent / ".git")}):
                self._unchanged(fx, fx.update, **PAIR)

    def test_local_repositories_have_no_fork_settings(self) -> None:
        from factonio.repos import add_repo, update_repo

        with _fork() as fx:
            local = fx.home / "dev" / "solo"
            local.mkdir()
            _git(local, "init", "-q")
            for fields in (PAIR, {"integration_publish_policy": "ask"}, {"integration_merge_policy": "auto"}):
                self._unchanged(fx, add_repo, local_path=str(local), local_only=True, **fields)
            add_repo(local_path=str(local), local_only=True)
            for fields in (PAIR, {"integration_publish_policy": "ask"}, {"integration_merge_policy": "auto"}):
                self._unchanged(fx, update_repo, "local-solo", actor="cli", **fields)

    def test_workers_and_agent_tools_are_refused_before_any_read_or_write(self) -> None:
        from factonio.repos import OwnerOnlyFieldError, add_repo, update_repo

        flags = {"integration_remote": "--clear-integration", "integration_repo": "--clear-integration",
                 "integration_publish_policy": "--clear-integration-publish-policy",
                 "integration_merge_policy": "--clear-integration-merge-policy"}
        with _fork() as fx:
            fx.update(**PAIR, integration_publish_policy="auto")
            client, auth = _client()
            tools = cli_tests.TestUpdateRepoTool()._tools()
            run = cli_tests.TestUpdateCli()._cli()
            before, rows = fx.store.read_bytes(), fx.rows()
            for field in FIELDS:
                for value in ("auto", None):
                    for tool in ("factonio_update_repo", "factonio_add_repo"):
                        res = json.loads(tools[tool]["handler"]({"repo": "acme/app", field: value, "max_retries": 9}))
                        self.assertEqual((res["ok"], f"Owner-only field(s) {field}" in res["error"]), (False, True), res)
                    for origin in WORKER_ORIGINS:
                        with self.subTest(field=field, value=value, origin=origin), worker_origin(origin), \
                                mock.patch("factonio.repos.registry.list_repos", side_effect=AssertionError("read")):
                            for call in (update_repo, add_repo):
                                with self.assertRaises(OwnerOnlyFieldError):
                                    call("acme/app", max_retries=9, **{field: value})
                            res = client.patch(URL, headers=auth, json={field: value, "max_retries": 9})
                            self.assertEqual((res.status_code, field in res.json()["detail"]), (403, True), res.text)
                            opts = [flags[field]] if value is None else [f"--{field.replace('_', '-')}", value]
                            for command in ("update", "add"):
                                code, out, _ = run("--json", command, "acme/app", *opts, "--max-retries", "9")
                                self.assertEqual((code, json.loads(out)["ok"]), (1, False), out)
                                self.assertIn("Owner-only field(s) integration_", json.loads(out)["error"])
            self.assertEqual((fx.store.read_bytes(), fx.rows()), (before, rows))

    def test_dashboard_refuses_unsigned_unconfirmed_invalid_and_missing(self) -> None:
        with _fork() as fx:
            client, auth = _client()
            fx.git("remote", "set-url", "fork", f"https://x:{SECRET}@github.com/you/app")
            before = fx.store.read_bytes()
            good = {"confirmed": True, **PAIR}
            self.assertEqual(client.patch(URL, json=good).status_code, 401)
            for body in (PAIR, {**PAIR, "confirmed": "true"}, good, {**good, "integration_remote": None},
                         {"confirmed": True, "integration_publish_policy": "maybe"},
                         {"confirmed": True, "integration_branch": "x"}):
                res = client.patch(URL, headers=auth, json=body)
                self.assertEqual(res.status_code, 422, res.text)
                self.assertNotIn(SECRET, res.text)
                self.assertNotIn(str(fx.home), res.text)
            self.assertEqual(client.patch(URL + "-none", headers=auth, json=good).status_code, 404)
            self.assertEqual((fx.store.read_bytes(), fx.rows()), (before, []))
            fx.store.write_text("{not json", encoding="utf-8")
            self.assertEqual(client.patch(URL, headers=auth, json=good).status_code, 503)

    def test_an_unrecorded_change_is_rolled_back_on_every_surface(self) -> None:
        from factonio import trail

        with _fork() as fx:
            client, auth = _client()
            run = cli_tests.TestUpdateCli()._cli()
            before = fx.store.read_bytes()
            db = trail.trail_db_path()
            db.unlink()
            db.mkdir()
            res = client.patch(URL, headers=auth, json={"confirmed": True, **PAIR, "max_retries": 9})
            self.assertEqual(res.status_code, 503, res.text)
            self.assertIn("rolled back", res.json()["detail"])
            self.assertNotIn(str(fx.home), res.text)
            self.assertEqual(fx.store.read_bytes(), before)
            code, out, _ = run("--json", "update", "acme/app", "--integration-merge-policy", "auto")
            self.assertEqual((code, "rolled back" in json.loads(out)["error"]), (1, True), out)
            info = {"repo": "acme/app", "url": "u", "default_branch": "main", "required_checks": [],
                    "has_required_checks": False}
            with mock.patch("factonio.repos.inspect_github_repo", return_value=info):
                code, out, _ = run("--json", "add", "acme/app", "--path", str(fx.checkout), "--no-clone",
                                   "--integration-merge-policy", "auto")
            self.assertEqual((code, "rolled back" in json.loads(out)["error"]), (1, True), out)
            self.assertEqual(fx.store.read_bytes(), before)

    def test_a_failed_audit_of_any_kind_is_never_reported_as_saved(self) -> None:
        from factonio.repos import RegistryUnavailableError

        with _fork() as fx:
            before = fx.store.read_bytes()
            for error, raised in ((RuntimeError("x"), RegistryUnavailableError), (KeyboardInterrupt(), KeyboardInterrupt)):
                with self.subTest(raised=raised), mock.patch("factonio.trail.log_decision", side_effect=error), \
                        self.assertRaises(raised):
                    fx.update(**PAIR)
                self.assertEqual(fx.store.read_bytes(), before)

    def test_a_saved_registry_that_cannot_be_read_back_is_rolled_back(self) -> None:
        from factonio.config import config
        from factonio.repos import RegistryUnavailableError

        with _fork() as fx:
            before, real, broken = fx.store.read_bytes(), config._read_repos_store, []

            def read() -> Any:
                if broken or fx.store.read_bytes() != before:  # reads keep failing once the new registry is in place
                    broken.append(True)
                    raise ValueError("unreadable")
                return real()

            with mock.patch.object(config, "_read_repos_store", side_effect=read), \
                    self.assertRaisesRegex(RegistryUnavailableError, "unreadable.*rolled back"):
                fx.update(**PAIR)
            self.assertTrue(broken)
            self.assertEqual((fx.store.read_bytes(), fx.rows()), (before, []))

    def test_damaged_stored_settings_never_read_as_auto_or_leak(self) -> None:
        from factonio.repos import integration_view

        self.assertEqual(integration_view({"integration_publish_policy": None, "integration_merge_policy": "bogus",
                                           "integration_remote": f"https://{SECRET}@github.com/me/app",
                                           "integration_repo": "me/app"}), dict.fromkeys(FIELDS))
        self.assertEqual(integration_view({"integration_remote": "fork", "publish_policy": "auto"}),
                         {**dict.fromkeys(FIELDS[:2]), **dict.fromkeys(FIELDS[2:], "ask")})


if __name__ == "__main__":
    unittest.main()
