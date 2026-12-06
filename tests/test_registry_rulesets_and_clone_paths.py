"""Repository Rulesets required-checks lookup and collision-safe default clone paths (`repos/registry.py`)."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home


def _proc(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def _git_checkout(path: Path, origin: str | None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if origin is not None:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)


def _store(home: Path) -> dict[str, Any]:
    path = home / "plugin-data" / "factonio" / "repos.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return data.get("repos", data) if isinstance(data, dict) else {}


class TestExtractRequiredChecks(unittest.TestCase):
    def test_legacy_first_then_rulesets_deduped(self):
        from factonio.repos.registry import extract_required_checks

        protection = {"contexts": ["ci/a", "ci/b"], "checks": [{"context": "ci/b"}, {"context": "ci/c"}]}
        rules = [
            {"type": "pull_request", "parameters": {"required_status_checks": [{"context": "ignored"}]}},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [
                {"context": "ci/d"}, {"context": "ci/a"}, {"context": "ci/e", "integration_id": 1},
            ]}},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci/f"}]}},
        ]
        self.assertEqual(
            extract_required_checks(protection, rules), ["ci/a", "ci/b", "ci/c", "ci/d", "ci/e", "ci/f"]
        )

    def test_rulesets_only_and_legacy_only(self):
        from factonio.repos.registry import extract_required_checks

        rules = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "x"}]}}]
        self.assertEqual(extract_required_checks({}, rules), ["x"])
        self.assertEqual(extract_required_checks({"contexts": ["y"]}, {}), ["y"])

    def test_malformed_shapes_contribute_nothing(self):
        from factonio.repos.registry import extract_required_checks

        for protection, rules in (
            (None, None), ([], {}), ("ci", "ci"), ({"contexts": "ci", "checks": {"context": "ci"}}, [None, 1, "x"]),
            ({"contexts": [None, "", "  ", 3, ["a"]], "checks": [{"context": ""}, {"context": 5}, "ci", None]},
             [{"type": "required_status_checks"}, {"type": "required_status_checks", "parameters": []},
              {"type": "required_status_checks", "parameters": {"required_status_checks": "ci"}},
              {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": None}, "x"]}},
              {"type": "REQUIRED_STATUS_CHECKS", "parameters": {"required_status_checks": [{"context": "x"}]}}]),
        ):
            with self.subTest(protection=protection, rules=rules):
                self.assertEqual(extract_required_checks(protection, rules), [])


class TestFetchRequiredChecks(unittest.TestCase):
    def _run(self, responses: dict[str, subprocess.CompletedProcess[str]]) -> tuple[list[str], list[list[str]]]:
        from factonio.repos.registry import _fetch_required_checks

        calls: list[list[str]] = []

        def fake(args, **_kw):
            calls.append(list(args))
            return responses[args[1].rsplit("/", 2)[-2]]

        with mock.patch("factonio.repos._run_gh", side_effect=fake):
            return _fetch_required_checks("o/r", "main"), calls

    def test_queries_both_endpoints(self):
        names, calls = self._run({
            "protection": _proc(json.dumps({"contexts": ["legacy"]})),
            "branches": _proc(json.dumps([{"type": "required_status_checks",
                                            "parameters": {"required_status_checks": [{"context": "ruleset"}]}}])),
        })
        self.assertEqual(names, ["legacy", "ruleset"])
        self.assertEqual(calls, [
            ["api", "repos/o/r/branches/main/protection/required_status_checks"],
            ["api", "repos/o/r/rules/branches/main"],
        ])

    def test_either_endpoint_failing_degrades_gracefully(self):
        ruleset = _proc(json.dumps([{"type": "required_status_checks",
                                     "parameters": {"required_status_checks": [{"context": "rs"}]}}]))
        names, _ = self._run({"protection": _proc(returncode=1), "branches": ruleset})
        self.assertEqual(names, ["rs"])
        names, _ = self._run({"protection": _proc(json.dumps({"contexts": ["lg"]})), "branches": _proc("<html>")})
        self.assertEqual(names, ["lg"])
        names, _ = self._run({"protection": _proc("not json"), "branches": _proc(returncode=1)})
        self.assertEqual(names, [])

    def test_inspect_github_repo_reports_ruleset_checks(self):
        from factonio import repos

        def fake(args, **_kw):
            if args[:2] == ["repo", "view"]:
                return _proc(json.dumps({"defaultBranchRef": {"name": "trunk"}, "url": "https://github.com/o/r"}))
            if args[1].endswith("/rules/branches/trunk"):
                return _proc(json.dumps([{"type": "required_status_checks",
                                          "parameters": {"required_status_checks": [{"context": "build"}]}}]))
            return _proc(returncode=1)

        with mock.patch("factonio.repos._run_gh", side_effect=fake):
            info = repos.inspect_github_repo("o/r")
        self.assertEqual(info["required_checks"], ["build"])
        self.assertTrue(info["has_required_checks"])

    def test_untrusted_remote_default_branch_is_validated_before_any_api_call(self):
        from factonio import repos

        for name in ("main:refs/heads/evil", "-x", "+main", "a..b", "main\n", "a b", "../../x", " main ", " main",
                     "main\u00a0"):
            calls: list[list[str]] = []

            def fake(args, _name=name, _calls=calls, **_kw):
                _calls.append(list(args))
                return _proc(json.dumps({"defaultBranchRef": {"name": _name}, "url": "https://github.com/o/r"}))

            with self.subTest(name=name), mock.patch("factonio.repos._run_gh", side_effect=fake):
                with self.assertRaises(ValueError):
                    repos.inspect_github_repo("o/r")
                self.assertEqual([c[:2] for c in calls], [["repo", "view"]])


class TestParseGithubOrigin(unittest.TestCase):
    def test_standard_remote_forms(self):
        from factonio.repos.registry import _parse_github_origin

        for url in (
            "https://github.com/Org/App", "https://github.com/Org/App.git", "https://github.com/Org/App/\n",
            "git@github.com:Org/App.git", "git@github.com:Org/App", "ssh://git@github.com/Org/App.git",
            "SSH://git@GitHub.com/Org/App", "  http://github.com/Org/App.git  ",
        ):
            with self.subTest(url=url):
                self.assertEqual(_parse_github_origin(url), "Org/App")

    def test_non_github_or_malformed(self):
        from factonio.repos.registry import _parse_github_origin

        for url in ("", "Org/App", "/srv/git/Org/App", "https://gitlab.com/Org/App", "git@gitlab.com:Org/App",
                    "https://github.com/Org", "https://github.com/Org/App/tree/main", "ssh://github.com/Org/App",
                    "https://github.com.evil/Org/App", None, 5):
            with self.subTest(url=url):
                self.assertIsNone(_parse_github_origin(url))


class TestChooseDefaultCheckoutPath(unittest.TestCase):
    ROOT = Path("/srv/dev")

    def _choose(self, full_repo: str = "org-a/app", **kw: Any) -> Path:
        from factonio.repos.registry import choose_default_checkout_path

        return choose_default_checkout_path(full_repo, self.ROOT, **kw)

    def test_default_is_org_qualified(self):
        self.assertEqual(self._choose("org-a/app"), self.ROOT / "org-a" / "app")
        self.assertEqual(self._choose("org-b/app"), self.ROOT / "org-b" / "app")

    def test_rejects_traversal_components(self):
        for full in ("../app", "./app", "org/..", "org/.", "/app", "org/", "org/a/b"):
            with self.subTest(full=full), self.assertRaises(ValueError):
                self._choose(full)
        with self.assertRaises(ValueError):
            self._choose("../app", explicit_local_path="/tmp/x")

    def test_explicit_local_path(self):
        with isolated_hermes_home() as home:
            target = (home / "x").resolve()
            self.assertEqual(self._choose(explicit_local_path=str(target)), target)
            with self.assertRaisesRegex(ValueError, "already registered"):
                self._choose(explicit_local_path=str(target), other_registered_paths={target})

    def test_saved_path_preserved_unless_claimed(self):
        saved = Path("/srv/dev/app").resolve()
        entry = {"path": str(saved)}
        self.assertEqual(self._choose(existing_entry=entry), saved)
        self.assertEqual(self._choose(existing_entry=entry, other_registered_paths={saved}),
                         self.ROOT / "org-a" / "app")
        self.assertEqual(self._choose(existing_entry={"path": "  "}), self.ROOT / "org-a" / "app")
        self.assertEqual(self._choose(existing_entry={"path": None}), self.ROOT / "org-a" / "app")

    def test_legacy_reuse_requires_matching_origin_and_no_claim(self):
        legacy = self.ROOT / "app"
        qualified = self.ROOT / "org-a" / "app"
        self.assertEqual(self._choose(legacy_exists=True, legacy_origin="ORG-A/App"), legacy)
        self.assertEqual(self._choose(legacy_exists=True, legacy_origin="org-b/app"), qualified)
        self.assertEqual(self._choose(legacy_exists=True, legacy_origin=None), qualified)
        self.assertEqual(self._choose(legacy_exists=False, legacy_origin="org-a/app"), qualified)
        self.assertEqual(
            self._choose(legacy_exists=True, legacy_origin="org-a/app", other_registered_paths={legacy}), qualified
        )

    def test_qualified_fails_closed_when_claimed_or_occupied(self):
        qualified = self.ROOT / "org-a" / "app"
        with self.assertRaisesRegex(ValueError, "already registered"):
            self._choose(other_registered_paths={qualified})
        for origin in (None, "org-b/app"):
            with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, "occupied"):
                self._choose(qualified_exists=True, qualified_origin=origin)
        self.assertEqual(self._choose(qualified_exists=True, qualified_origin="Org-A/APP"), qualified)


class TestAddRepoCloneSafety(unittest.TestCase):
    """End-to-end through `add_repo` with real git checkouts and a fake `gh repo clone`."""

    def _fake_gh(self, gh_calls: list[list[str]], on_clone: Any = None):
        def fake(args, **_kw):
            gh_calls.append(list(args))
            if args[:2] == ["repo", "clone"]:
                if on_clone is not None:
                    on_clone()
                _git_checkout(Path(args[3]), f"https://github.com/{args[2]}.git")
            return _proc()
        return fake

    def test_same_name_repos_in_different_orgs_never_collide(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            gh_calls: list[list[str]] = []
            with mock.patch("factonio.repos._run_gh", side_effect=self._fake_gh(gh_calls)):
                a = add_repo("org-a/app", inspect_remote=False)
                b = add_repo("org-b/app", inspect_remote=False)
                again = add_repo("org-a/app", inspect_remote=False)
            root = (home.parent / "dev").resolve()
            self.assertEqual(a["repo"]["path"], str(root / "org-a" / "app"))
            self.assertEqual(b["repo"]["path"], str(root / "org-b" / "app"))
            self.assertTrue(a["cloned"] and b["cloned"])
            self.assertFalse(again["cloned"])
            self.assertEqual(again["repo"]["path"], a["repo"]["path"])
            self.assertEqual([c for c in gh_calls if c[:2] == ["repo", "clone"]], [
                ["repo", "clone", "org-a/app", str(root / "org-a" / "app")],
                ["repo", "clone", "org-b/app", str(root / "org-b" / "app")],
            ])
            self.assertFalse((root / "app").exists())

    def test_existing_legacy_checkout_with_matching_origin_is_reused(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            legacy = (home.parent / "dev").resolve() / "app"
            _git_checkout(legacy, "git@github.com:Org-A/App.git")
            gh_calls: list[list[str]] = []
            with mock.patch("factonio.repos._run_gh", side_effect=self._fake_gh(gh_calls)):
                a = add_repo("org-a/app", inspect_remote=False)
                b = add_repo("org-b/app", inspect_remote=False)
            self.assertEqual(a["repo"]["path"], str(legacy))
            self.assertFalse(a["cloned"])
            self.assertEqual(b["repo"]["path"], str(legacy.parent / "org-b" / "app"))
            self.assertEqual([c[2] for c in gh_calls if c[:2] == ["repo", "clone"]], ["org-b/app"])

    def test_occupied_or_claimed_target_fails_closed_before_side_effects(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            occupants = {
                "file": lambda p: (p.parent.mkdir(parents=True), p.write_text("x")),
                "dir": lambda p: p.mkdir(parents=True),
                "foreign": lambda p: _git_checkout(p, "https://github.com/someone/else.git"),
                "no-origin": lambda p: _git_checkout(p, None),
            }
            for label, make in occupants.items():
                with self.subTest(label=label):
                    target = root / label / "app"
                    make(target)
                    before = _store(home)
                    with mock.patch("factonio.repos._run_gh") as gh, mock.patch(
                        "factonio.repos.inspect_github_repo"
                    ) as inspect, self.assertRaisesRegex(ValueError, "occupied"):
                        add_repo(f"{label}/app")
                    gh.assert_not_called()
                    inspect.assert_not_called()
                    self.assertEqual(_store(home), before)

            stub = root / "stub"
            _git_checkout(stub, None)
            add_repo("org-a/stub", local_path=str(stub), clone=False, inspect_remote=False)
            before = _store(home)
            with mock.patch("factonio.repos._run_gh") as gh, self.assertRaisesRegex(ValueError, "already registered"):
                add_repo("org-b/stub", local_path=str(stub), inspect_remote=False)
            gh.assert_not_called()
            self.assertEqual(_store(home), before)

    def test_registration_racing_into_the_same_path_is_rejected_under_lock(self):
        from factonio.config.config import list_repos, repos_store_lock, save_settings
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            target = (home.parent / "dev").resolve() / "org-a" / "app"

            def racer() -> None:
                with repos_store_lock():
                    repos = list_repos()
                    repos["intruder"] = {"slug": "intruder", "repo": "x/intruder", "path": str(target)}
                    save_settings({"repos": repos})

            with mock.patch("factonio.repos._run_gh", side_effect=self._fake_gh([], on_clone=racer)), \
                    self.assertRaisesRegex(ValueError, "already registered"):
                add_repo("org-a/app", inspect_remote=False)
            self.assertEqual(sorted(_store(home)), ["intruder"])


class TestAddRepoSymlinkAliases(unittest.TestCase):
    """Symlinked owner directories / legacy paths must not alias around another Repository's claim."""

    def _register_other(self, target: Path) -> None:
        from factonio.config.config import list_repos, repos_store_lock, save_settings

        with repos_store_lock():
            repos = list_repos()
            repos["other-app"] = {"slug": "other-app", "repo": "other/app", "path": str(target)}
            save_settings({"repos": repos})

    def _assert_refused_without_side_effects(self, home: Path, full_repo: str, watched: list[Path], **kw: Any):
        from factonio.repos import add_repo

        before_store = _store(home)
        before_fs = [(p, p.exists(), p.is_symlink()) for p in watched]
        with mock.patch("factonio.repos._run_gh") as gh, mock.patch(
            "factonio.repos.inspect_github_repo"
        ) as inspect, mock.patch("factonio.repos.registry._ensure_hermes_project") as project, \
                self.assertRaisesRegex(ValueError, "already registered"):
            add_repo(full_repo, **kw)
        gh.assert_not_called()
        inspect.assert_not_called()
        project.assert_not_called()
        self.assertEqual(_store(home), before_store)
        self.assertEqual([(p, p.exists(), p.is_symlink()) for p in watched], before_fs)

    def test_symlinked_owner_dir_to_absent_registered_target_is_refused_before_clone(self):
        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            real = root / "real"
            real.mkdir(parents=True)
            (root / "org-a").symlink_to(real, target_is_directory=True)
            claimed = real / "app"
            self._register_other(claimed)
            self._assert_refused_without_side_effects(home, "org-a/app", [claimed, root / "app"])
            self.assertEqual(sorted(_store(home)), ["other-app"])

    def test_dangling_owner_symlink_to_registered_target_is_refused_before_clone(self):
        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            root.mkdir(parents=True)
            real = root / "not-yet"
            (root / "org-a").symlink_to(real, target_is_directory=True)
            self._register_other(real / "app")
            self._assert_refused_without_side_effects(home, "org-a/app", [real, real / "app"])

    def test_symlinked_repos_root_alias_cannot_bypass_claim(self):
        from factonio.config.config import save_settings

        with isolated_hermes_home() as home:
            real_root = (home.parent / "real-dev").resolve()
            real_root.mkdir(parents=True)
            alias_root = home.parent / "alias-dev"
            alias_root.symlink_to(real_root, target_is_directory=True)
            save_settings({"repos_root": str(alias_root)})
            claimed = real_root / "org-a" / "app"
            self._register_other(claimed)
            self._assert_refused_without_side_effects(home, "org-a/app", [claimed, real_root / "app"])

    def test_symlinked_legacy_alias_of_claimed_checkout_is_not_reused(self):
        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            claimed = root / "real" / "app"
            _git_checkout(claimed, "https://github.com/org-a/app.git")
            self._register_other(claimed)
            (root / "app").symlink_to(claimed, target_is_directory=True)
            (root / "org-a").symlink_to(root / "real", target_is_directory=True)
            self._assert_refused_without_side_effects(home, "org-a/app", [claimed / "README", root / "org-a" / "app"])

    def test_symlinked_legacy_alias_falls_back_to_unclaimed_qualified_path(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            claimed = root / "real" / "app"
            _git_checkout(claimed, "https://github.com/org-a/app.git")
            self._register_other(claimed)
            (root / "app").symlink_to(claimed, target_is_directory=True)
            gh_calls: list[list[str]] = []
            with mock.patch("factonio.repos._run_gh", side_effect=TestAddRepoCloneSafety()._fake_gh(gh_calls)):
                out = add_repo("org-a/app", inspect_remote=False)
            self.assertEqual(out["repo"]["path"], str(root / "org-a" / "app"))
            self.assertEqual([c[3] for c in gh_calls if c[:2] == ["repo", "clone"]], [str(root / "org-a" / "app")])

    def test_explicit_and_saved_alias_paths_are_refused(self):
        from factonio.config.config import list_repos, repos_store_lock, save_settings

        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            claimed = root / "real" / "app"
            claimed.parent.mkdir(parents=True)
            self._register_other(claimed)
            alias = root / "alias"
            alias.symlink_to(root / "real", target_is_directory=True)
            self._assert_refused_without_side_effects(
                home, "org-a/app", [claimed], local_path=str(alias / "app"), inspect_remote=False
            )
            (root / "org-a").symlink_to(root / "real", target_is_directory=True)
            with repos_store_lock():
                repos = list_repos()
                repos["org-a-app"] = {"slug": "org-a-app", "repo": "org-a/app", "path": str(alias / "app")}
                save_settings({"repos": repos})
            self._assert_refused_without_side_effects(home, "org-a/app", [claimed])

    def test_symlink_loop_in_candidate_fails_closed_without_clone(self):
        from factonio.repos.registry import _canonical_path, choose_default_checkout_path

        with isolated_hermes_home() as home:
            root = (home.parent / "dev").resolve()
            root.mkdir(parents=True)
            (root / "org-a").symlink_to(root / "loop-b")
            (root / "loop-b").symlink_to(root / "org-a")
            self.assertIsInstance(_canonical_path(root / "org-a" / "app"), Path)
            with self.assertRaisesRegex(ValueError, "already registered"):
                choose_default_checkout_path(
                    "org-a/app", root, other_registered_paths={_canonical_path(root / "org-a" / "app")}
                )


if __name__ == "__main__":
    unittest.main()


class TestAddRepoRegistryIdentity(unittest.TestCase):
    """A shared normalized slug never proves ``owner/repo`` identity; collisions fail closed before side effects."""

    def _fake_gh(self, gh_calls: list[list[str]]):
        def fake(args, **_kw):
            gh_calls.append(list(args))
            if args[:2] == ["repo", "clone"]:
                _git_checkout(Path(args[3]), f"https://github.com/{args[2]}.git")
            return _proc()
        return fake

    def _snapshot(self, root: Path) -> list[str]:
        return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []

    def _assert_refused(self, home: Path, full_repo: str, pattern: str, **kw: Any) -> None:
        from factonio.repos import add_repo

        root = (home.parent / "dev").resolve()
        before_store, before_fs = _store(home), self._snapshot(root)
        with mock.patch("factonio.repos._run_gh") as gh, mock.patch(
            "factonio.repos.inspect_github_repo"
        ) as inspect, mock.patch("factonio.repos.registry._ensure_hermes_project") as project, \
                self.assertRaisesRegex(ValueError, pattern):
            add_repo(full_repo, **kw)
        gh.assert_not_called()
        inspect.assert_not_called()
        project.assert_not_called()
        self.assertEqual(_store(home), before_store)
        self.assertEqual(self._snapshot(root), before_fs)

    def _register(self, full_repo: str) -> dict[str, Any]:
        from factonio.repos import add_repo

        gh_calls: list[list[str]] = []
        with mock.patch("factonio.repos._run_gh", side_effect=self._fake_gh(gh_calls)), \
                mock.patch("factonio.repos.registry._ensure_hermes_project", return_value=None):
            return add_repo(full_repo, inspect_remote=False)

    def test_colliding_slug_from_a_different_repository_is_refused(self):
        from factonio.repos import normalize_repo

        self.assertEqual(normalize_repo("a-b/c")[1], normalize_repo("a/b-c")[1])
        with isolated_hermes_home() as home:
            first = self._register("a-b/c")
            for spec in ("a/b-c", "A/B-C", "a.b/c"):
                with self.subTest(spec=spec):
                    self._assert_refused(home, spec, "already registered to 'a-b/c'")
                    self._assert_refused(home, spec, "already registered to 'a-b/c'", clone=False, inspect_remote=False)
            self.assertEqual(_store(home), {"a-b-c": first["repo"]})
            origin = subprocess.check_output(
                ["git", "-C", first["repo"]["path"], "remote", "get-url", "origin"], text=True
            ).strip()
            self.assertEqual(origin, "https://github.com/a-b/c.git")

    def test_truncated_long_slug_collision_is_refused(self):
        from factonio.repos import normalize_repo

        owner = "o" * 40
        first, second = f"{owner}/{'n' * 30}-one", f"{owner}/{'n' * 30}-two"
        self.assertEqual(normalize_repo(first)[1], normalize_repo(second)[1])
        with isolated_hermes_home() as home:
            self._register(first)
            self._assert_refused(home, second, "already registered to")

    def test_case_insensitive_same_repository_re_add_reuses_checkout(self):
        with isolated_hermes_home() as home:
            gh_calls: list[list[str]] = []
            with mock.patch("factonio.repos._run_gh", side_effect=self._fake_gh(gh_calls)), \
                    mock.patch("factonio.repos.registry._ensure_hermes_project", return_value=None):
                from factonio.repos import add_repo

                a = add_repo("org-a/app", inspect_remote=False)
                again = add_repo("Org-A/App", inspect_remote=False)
            self.assertFalse(again["cloned"])
            self.assertEqual(again["repo"]["path"], a["repo"]["path"])
            self.assertEqual(again["repo"]["repo"], "Org-A/App")
            self.assertEqual(list(_store(home)), ["org-a-app"])
            self.assertEqual(len([c for c in gh_calls if c[:2] == ["repo", "clone"]]), 1)

    def test_unidentifiable_or_duplicate_registrations_fail_closed(self):
        from factonio.config.config import list_repos, repos_store_lock, save_settings

        corrupt = {"missing": {"path": "/x"}, "blank": {"repo": ""}, "non-str": {"repo": 7}, "non-dict": ["org-a/app"]}
        for label, value in corrupt.items():
            with self.subTest(label=label), isolated_hermes_home() as home:
                with repos_store_lock():
                    save_settings({"repos": {"org-a-app": value}})
                self._assert_refused(home, "org-a/app", "unidentifiable")
        with isolated_hermes_home() as home:
            with repos_store_lock():
                repos = list_repos()
                repos["legacy-key"] = {"slug": "legacy-key", "repo": "ORG-A/app", "path": "/somewhere"}
                save_settings({"repos": repos})
            self._assert_refused(home, "org-a/app", "already registered under slug 'legacy-key'")

    def test_saved_path_repointed_to_another_repository_is_not_adopted(self):
        from factonio.config.config import list_repos, repos_store_lock, save_settings

        with isolated_hermes_home() as home:
            entry = self._register("org-a/app")["repo"]
            foreign = (home.parent / "dev").resolve() / "elsewhere"
            _git_checkout(foreign, "git@github.com:org-b/other.git")
            with repos_store_lock():
                repos = list_repos()
                repos["org-a-app"] = {**entry, "path": str(foreign)}
                save_settings({"repos": repos})
            self._assert_refused(home, "org-a/app", "has origin org-b/other")
            self._assert_refused(home, "org-a/app", "has origin org-b/other", local_path=str(foreign))

    def test_slug_taken_by_another_repository_during_clone_is_rejected_under_lock(self):
        from factonio.config.config import list_repos, repos_store_lock, save_settings
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            def racer(args, **_kw):
                if args[:2] == ["repo", "clone"]:
                    _git_checkout(Path(args[3]), f"https://github.com/{args[2]}.git")
                    with repos_store_lock():
                        repos = list_repos()
                        repos["a-b-c"] = {"slug": "a-b-c", "repo": "a/b-c", "path": "/racer"}
                        save_settings({"repos": repos})
                return _proc()

            with mock.patch("factonio.repos._run_gh", side_effect=racer), \
                    mock.patch("factonio.repos.registry._ensure_hermes_project", return_value=None), \
                    self.assertRaisesRegex(ValueError, "already registered to 'a/b-c'"):
                add_repo("a-b/c", inspect_remote=False)
            self.assertEqual(_store(home)["a-b-c"]["repo"], "a/b-c")
