"""Polyglot adaptability: Tier-2 stacks (JVM, .NET, Ruby, PHP, Elixir, C/C++), split-folder subprojects,
multiline CI / GitLab / justfile commands and richer HTTP route / CLI discovery through `detect_repo_profile` and
`harness init` (clean-room `HERMES_HOME`, never the operator's real `~/.hermes`)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo, _write, start_approval_stub

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

setUpModule = start_approval_stub


def _repo(root: Path, name: str, files: dict[str, str], *, git: bool = True) -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    if git:
        _git(repo, "init", "-q")
    for rel, text in files.items():
        _write(repo, rel, text)
    if git:
        _commit_all(repo, "initial")
    return repo


def _profile(repo: Path) -> dict[str, Any]:
    from factonio.harness import detect_repo_profile

    with mock.patch("shutil.which", return_value=None):
        return detect_repo_profile(repo)


OPTIONAL_HOOK_STACK_REPOS: dict[str, tuple[dict[str, str], str, list[str], dict[str, list[str]]]] = {
    "jvm": ({"pom.xml": "<project/>", "mvnw": "#!/bin/sh\n", "src/main/java/A.java": "class A {}\n"}, "jvm",
            ["pom.xml"], {"build": ["./mvnw -B -DskipTests package"], "test": ["./mvnw -B test"]}),
    "gradle": ({"build.gradle.kts": "plugins {}\n", "gradlew": "#!/bin/sh\n"}, "jvm", ["build.gradle.kts", "gradlew"],
               {"build": ["./gradlew assemble"], "test": ["./gradlew test"]}),
    "dotnet": ({"App.sln": "", "src/App/App.csproj": "<Project/>", "src/App/Program.cs": "class P {}\n"}, "dotnet",
               ["App.sln"], {"setup": ["dotnet restore"], "test": ["dotnet test"],
                             "lint": ["dotnet format --verify-no-changes"]}),
    "ruby": ({"Gemfile": "source 'https://rubygems.org'\n", "Gemfile.lock": "", ".rspec": "", "lib/a.rb": "x = 1\n"},
             "ruby", ["Gemfile", "Gemfile.lock"], {"setup": ["bundle install"], "test": ["bundle exec rspec"]}),
    "php": ({"composer.json": "{}", "composer.lock": "{}", "phpunit.xml": "<phpunit/>", "src/A.php": "<?php\n"},
            "php", ["composer.json", "composer.lock"], {"setup": ["composer install"], "test": ["vendor/bin/phpunit"]}),
    "elixir": ({"mix.exs": "defmodule A.MixProject do\nend\n", "lib/a.ex": "defmodule A do\nend\n"}, "elixir",
               ["mix.exs"], {"setup": ["mix deps.get"], "test": ["mix test"]}),
    "cmake": ({"CMakeLists.txt": "project(a)\n", "src/a.cpp": "int main(){}\n"}, "cpp", ["CMakeLists.txt"],
              {"setup": ["cmake -S . -B build"], "build": ["cmake --build build"], "test": ["ctest --test-dir build --output-on-failure"]}),
    "meson": ({"meson.build": "project('a', 'c')\n", "a.c": "int main(){}\n"}, "cpp", ["meson.build"],
              {"build": ["meson compile -C build"], "test": ["meson test -C build"]}),
}


class TestOptionalHookStacks(unittest.TestCase):
    def test_tier2_manifests_profiles_and_commands(self) -> None:
        with isolated_hermes_home() as home:
            for name, (files, stack, manifests, commands) in OPTIONAL_HOOK_STACK_REPOS.items():
                with self.subTest(repo=name):
                    profile = _profile(_repo(home, name, files))
                    self.assertEqual(profile["stack_profiles"], [stack])
                    self.assertIn(stack, profile["stack"])
                    self.assertEqual(profile["manifests"], manifests)
                    for kind, expected in commands.items():
                        self.assertEqual(profile["commands"][kind], expected, kind)

    def test_tier2_capabilities_from_manifests(self) -> None:
        files = {
            "pom.xml": "<plugin><artifactId>spotbugs-maven-plugin</artifactId></plugin><dependency>jqwik</dependency>"
                       "<plugin>pitest-maven</plugin>",
            "composer.json": json.dumps({"require-dev": {"phpstan/phpstan": "^1", "infection/infection": "^0.27"}}),
            "vendor/bin/phpstan": "#!/bin/sh\n",
            "mix.exs": "{:credo, \"~> 1.7\", only: :dev}, {:dialyxir, \"~> 1.4\"}",
            "Gemfile": "gem 'rubocop', require: false\n",
            "App.csproj": '<PackageReference Include="FsCheck.Xunit" />',
            ".config/dotnet-tools.json": '{"tools": {"dotnet-stryker": {"version": "4"}}}',
            ".clang-tidy": "Checks: '*'\n", "CMakeLists.txt": "project(a)\n",
        }
        with isolated_hermes_home() as home:
            caps = _profile(_repo(home, "caps", files, git=False))["capabilities"]
        found = {(c, e["name"]): (e["configured"], e["installed"]) for c, entries in caps.items() for e in entries}
        for key in (("code_health_tools", "spotbugs"), ("property_frameworks", "jqwik"), ("mutation_tools", "pitest"),
                    ("mutation_tools", "infection"), ("code_health_tools", "credo"), ("typecheckers", "dialyzer"),
                    ("code_health_tools", "rubocop"), ("property_frameworks", "fscheck"),
                    ("mutation_tools", "stryker-net"), ("code_health_tools", "clang-tidy")):
            self.assertEqual(found.get(key), (True, False), key)
        self.assertEqual(found[("typecheckers", "phpstan")], (True, True))  # vendor/bin/phpstan local install
        self.assertEqual(sorted(caps), sorted(["typecheckers", "db_schemas", "architecture_linters",
                                               "property_frameworks", "code_health_tools", "formal_verifiers",
                                               "mutation_tools", "linters", "test_runners", "tracing_sdks"]))

    def test_init_scaffolds_optional_tier2_hooks_and_proves_without_toolchains(self) -> None:
        from factonio import harness

        never_runs = mock.patch.object(harness, "_toolchain_prober",
                                       return_value=(lambda argv: False, ["java -version", "cc --version"]))
        with isolated_hermes_home() as home:
            for name in ("jvm", "dotnet", "ruby", "php", "elixir", "cmake"):
                repo = _repo(home, f"init-{name}", OPTIONAL_HOOK_STACK_REPOS[name][0])
                with self.subTest(repo=name), never_runs:
                    dry = harness.bootstrap_verify_harness(str(repo), dry_run=True)
                    hooks = dry["manifest"]["hooks"]
                    self.assertTrue(dry["ok"], dry.get("error"))
                    self.assertTrue(hooks and all(h["optional"] for h in hooks), hooks)
                    self.assertEqual(dry["manifest"]["phases"]["doctor"], ["git --version"])
                    proved = harness.bootstrap_verify_harness(str(repo), prove=True)
                    self.assertTrue(proved["ok"], proved.get("error"))
                    self.assertEqual(proved["unrunnable_toolchains"], ["cc --version", "java -version"])
            names = {h["name"] for h in harness.bootstrap_verify_harness(
                str(home / "init-elixir"), dry_run=True, force=True)["manifest"]["hooks"]}
        self.assertTrue({"lint-elixir", "typecheck-elixir", "code-health", "mutation"} <= names)

    def test_declared_rspec_rubocop_phpstan_phpunit_credo_reach_commands_and_drive(self) -> None:
        from factonio import harness
        from factonio.harness.detect import phases_for

        repos = {
            "rspec": ({"Gemfile": "source 'https://rubygems.org'\ngem 'rspec', group: :test\ngem \"rubocop\"\n",
                       "lib/a.rb": "x = 1\n"}, {"test": ["bundle exec rspec"], "lint": ["bundle exec rubocop"]}),
            "spec-dir": ({"Gemfile": "gem 'rails'\n", "spec/a_spec.rb": "x\n"}, {"test": ["bundle exec rspec"]}),
            "phpstan": ({"composer.json": json.dumps({"require-dev": {"phpstan/phpstan": "^1",
                                                                      "phpunit/phpunit": "^10"}})},
                        {"test": ["vendor/bin/phpunit"], "lint": ["vendor/bin/phpstan analyse"]}),
            "credo": ({"mix.exs": "defp deps, do: [{:credo, \"~> 1.7\", only: :dev}]\n"},
                      {"test": ["mix test"], "lint": ["mix format --check-formatted", "mix credo"]}),
        }
        with isolated_hermes_home() as home:
            for name, (files, commands) in repos.items():
                with self.subTest(repo=name):
                    repo = _repo(home, name, files)
                    profile = _profile(repo)
                    for kind, expected in commands.items():
                        self.assertEqual(profile["commands"][kind], expected, kind)
                    drive = phases_for(profile)["drive"]
                    self.assertTrue(all(c in drive for cmds in commands.values() for c in cmds), drive)
                    self.assertNotIn("bundle exec rake test", drive)
                    with mock.patch("shutil.which", return_value=None):
                        hooks = harness.bootstrap_verify_harness(str(repo), dry_run=True)["manifest"]["hooks"]
                    self.assertTrue(hooks and all(h["optional"] for h in hooks), hooks)

    def test_doctor_checks_per_tier2_stack(self) -> None:
        from factonio.harness.detect import DOCTOR_TOOL_CHECKS, phases_for

        self.assertEqual({k: DOCTOR_TOOL_CHECKS[k] for k in ("jvm", "dotnet", "ruby", "php", "elixir", "cpp")},
                         {"jvm": "java -version", "dotnet": "dotnet --version", "ruby": "ruby --version",
                          "php": "php --version", "elixir": "elixir --version", "cpp": "cc --version"})
        profile = {"stack": ["php", "cpp"], "commands": {k: [] for k in ("setup", "build", "test", "lint", "start")},
                   "ci_commands": []}
        self.assertEqual(phases_for(profile)["doctor"], ["git --version", "php --version", "cc --version"])


class TestSplitFolderPolyglot(unittest.TestCase):
    def test_backend_frontend_lockfiles(self) -> None:
        files = {
            "README.md": "# app\n", "backend/uv.lock": "", "backend/pyproject.toml": "[project]\nname = 'b'\n",
            "backend/app.py": "x = 1\n", "frontend/pnpm-lock.yaml": "",
            "frontend/package.json": json.dumps({"name": "f", "scripts": {"build": "vite build", "test": "vitest"},
                                                 "bin": {"fe-cli": "cli.js"}}),
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "split", files))
        self.assertEqual(profile["stack_profiles"], ["python", "js_ts"])
        self.assertEqual(profile["commands"]["setup"],
                         ["cd backend && uv sync", "cd frontend && pnpm install --frozen-lockfile"])
        self.assertIn("cd frontend && pnpm test", profile["commands"]["test"])
        self.assertIn("cd frontend && pnpm run build", profile["commands"]["build"])
        self.assertEqual([e["dir"] for e in profile["polyglot_subdirs"]], ["backend", "frontend"])
        self.assertIn("frontend/pnpm-lock.yaml", profile["manifests"])
        self.assertEqual(profile["cli_sources"], {"fe-cli": "frontend/package.json"})

    def test_go_api_and_web_package_scaffold_and_prove(self) -> None:
        from factonio import harness

        files = {"api/go.mod": "module example.com/api\n", "api/main.go": "package main\n",
                 "web/package.json": json.dumps({"name": "web", "scripts": {"lint": "eslint ."}})}
        with isolated_hermes_home() as home, mock.patch.object(
                harness, "_toolchain_prober", return_value=(lambda argv: True, [])):
            repo = _repo(home, "goweb", files)
            profile = _profile(repo)
            self.assertEqual(profile["stack_profiles"], ["js_ts", "go"])
            self.assertEqual(profile["commands"]["test"], ["cd api && go test ./..."])
            self.assertEqual(profile["commands"]["lint"], ["cd web && npm run lint"])
            res = harness.bootstrap_verify_harness(str(repo), prove=True)
        self.assertTrue(res["ok"], res.get("error"))
        self.assertTrue(all(h["optional"] for h in res["manifest"]["hooks"]))

    def test_unsafe_subdir_names_are_skipped(self) -> None:
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "unsafe", {"-rf/go.mod": "module x\n", "ok dir/go.mod": "module y\n",
                                                      "pyproject.toml": "[project]\nname='r'\n"}, git=False))
        self.assertEqual([e["dir"] for e in profile["polyglot_subdirs"]], ["ok dir"])
        self.assertIn("cd 'ok dir' && go test ./...", profile["commands"]["test"])
        self.assertFalse(any("-rf" in c for cmds in profile["commands"].values() for c in cmds))

    def test_root_python_tests_survive_frontend_and_backend_subprojects(self) -> None:
        from factonio.harness.detect import phases_for

        files = {
            "pyproject.toml": "[project]\nname = 'root'\n", "tests/test_root.py": "import unittest\n",
            "frontend/package.json": json.dumps({"name": "f", "scripts": {"test": "vitest"}}),
            "backend/pyproject.toml": "[project]\nname = 'b'\n", "backend/uv.lock": "",
            "backend/tests/test_b.py": "import unittest\n",
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "rootpy", files))
        self.assertEqual(profile["commands"]["test"],
                         ["cd backend && python3 -m unittest discover -s tests -q", "cd frontend && npm test",
                          "python3 -m unittest discover -s tests -q"])
        self.assertIn("python3 -W error -m compileall -q .", profile["commands"]["build"])
        drive = phases_for(profile)["drive"]
        self.assertIn("python3 -m unittest discover -s tests -q", drive)
        self.assertIn("cd frontend && npm test", drive)

    def test_workspace_package_bin_entries(self) -> None:
        files = {
            "package.json": json.dumps({"name": "root", "private": True, "workspaces": ["packages/*"]}),
            "packages/cli/package.json": json.dumps({"name": "@acme/tool", "bin": "bin/tool.js"}),
            "packages/multi/package.json": json.dumps({"name": "m", "bin": {"m1": "a.js", "m2": "b.js"}}),
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "ws", files))
        self.assertEqual(profile["cli_commands"], ["m1", "m2", "tool"])
        self.assertEqual(profile["cli_sources"]["tool"], "packages/cli/package.json")


MULTILINE_WORKFLOW = """jobs:
  test:
    steps:
      - uses: actions/checkout@v4
      - run: sudo apt-get update
      - run: |
          set -euo pipefail
          python3 -m pytest -q
          uvx ruff check \\
            --select E9 .
      - run: |-
          cargo test --workspace
      - run: |+
          go vet ./...
      - run: >
          npm run
          lint
      - run: >-
          bundle install
      - run: >+
          mix test
      - run: curl -sSf https://example.com/install.sh
      - run: ${{ matrix.command }}
"""
GITLAB_CI = """before_script:
  - composer install
test:
  script:
    - vendor/bin/phpunit
    - |
      dotnet test
      mix deps.get
  after_script:
    - ctest --test-dir build
"""
JUSTFILE = """set shell := ["bash", "-c"]
alias t := test
build:
    cargo build
test: build
    cargo test
_private:
    echo
lint:
    cargo clippy
"""


SCOPED_WORKFLOW = """jobs:
  test:
    steps:
      - name: backend suite
        run: |
          set -e
          cd backend
          python3 tools/verify.py
      - run: python3 tools/verify.py
        working-directory: backend
"""
SCOPED_GITLAB = """test:
  script:
    - cd backend
    - python3 tools/verify.py
"""
UNSAFE_SCOPES = (
    ".github/workflows/ci.yml", "jobs:\n  t:\n    steps:\n      - run: |\n          cd ${{ matrix.dir }}\n"
    "          python3 tools/verify.py\n      - run: |\n          if true; then cd backend; fi\n"
    "          python3 tools/verify.py\n      - run: |\n          cd ../backend\n          python3 tools/verify.py\n"
    "      - working-directory: ${{ matrix.dir }}\n        run: python3 tools/verify.py\n",
)


def _verify_drive(files: dict[str, str], ci_script: str = "") -> tuple[list[str], list[str], str, int]:
    """``(Drive commands running tools/verify.py, their stdout, stdout and exit code of ``ci_script`` run by
    ``sh -ec`` as CI would)`` for a scratch repo holding ``files``."""
    import subprocess

    from factonio.harness.detect import phases_for

    with isolated_hermes_home() as home:
        repo = _repo(home, "scoped", files, git=False)
        drive = [c for c in phases_for(_profile(repo))["drive"] if "tools/verify.py" in c]
        outputs = [subprocess.run(["sh", "-c", cmd], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
                   for cmd in drive]
        ci = subprocess.run(["sh", "-ec", ci_script], cwd=repo, capture_output=True, text=True, check=False)
    return drive, outputs, ci.stdout.strip(), ci.returncode


class TestCiWorkingDirectoryScope(unittest.TestCase):
    """Negative control: a CI step that verifies `backend/` must never be relocated to the root suite."""

    SUITES = {"tools/verify.py": "print('ROOT_TEST_SUITE')\n", "backend/tools/verify.py": "print('BACKEND_TEST_SUITE')\n"}

    def _drive_outputs(self, files: dict[str, str]) -> tuple[list[str], list[str]]:
        return _verify_drive({**self.SUITES, **files})[:2]

    def test_multiline_cd_and_working_directory_target_backend(self) -> None:
        defaults = ("defaults:\n  run:\n    working-directory: backend\njobs:\n  t:\n    steps:\n"
                    "      - run: python3 tools/verify.py\n")
        for name, files in (("github", {".github/workflows/ci.yml": SCOPED_WORKFLOW}),
                            ("github defaults", {".github/workflows/ci.yml": defaults}),
                            ("gitlab", {".gitlab-ci.yml": SCOPED_GITLAB})):
            with self.subTest(ci=name):
                drive, outputs = self._drive_outputs(files)
                self.assertEqual(drive, ["cd backend && python3 tools/verify.py"])
                self.assertEqual(outputs, ["BACKEND_TEST_SUITE"])

    def test_unsafe_or_dynamic_scope_extracts_nothing(self) -> None:
        drive, outputs = self._drive_outputs(dict([UNSAFE_SCOPES]))
        self.assertEqual((drive, outputs), ([], []))
        before = "default:\n  before_script:\n    - cd backend\ntest:\n  script:\n    - python3 tools/verify.py\n"
        self.assertEqual(self._drive_outputs({".gitlab-ci.yml": before}), ([], []))
        dynamic = ("defaults:\n  run:\n    working-directory: ${{ matrix.dir }}\njobs:\n  t:\n    steps:\n"
                   "      - run: python3 tools/verify.py\n")
        self.assertEqual(self._drive_outputs({".github/workflows/ci.yml": dynamic}), ([], []))

    def test_gitlab_before_script_context_change_fails_closed(self) -> None:
        """A sourced setup script or a quote-split ``c""d`` in ``before_script`` moves the real CI job into the failing
        backend suite, so Drive must not run the passing root suite instead."""
        suites = {"tools/verify.py": "print('ROOT_SUITE')\n", "backend/tools/verify.py": "raise SystemExit('BACKEND_FAIL')\n",
                  "ci/enter.sh": "cd backend\n"}
        script = "test:\n  script:\n    - python3 tools/verify.py\n"
        for before, ci in (("before_script:\n  - . ci/enter.sh\n", ". ci/enter.sh"),
                           ("before_script:\n  - 'c\"\"d backend'\n", 'c""d backend'),
                           ("default:\n  before_script:\n    - . ci/enter.sh\n", ". ci/enter.sh")):
            with self.subTest(before=before):
                files = {**suites, ".gitlab-ci.yml": before + script}
                drive, outputs, _, ci_code = _verify_drive(files, f"{ci}\npython3 tools/verify.py\n")
                self.assertEqual(ci_code, 1)
                self.assertEqual((drive, outputs), ([], []))

    def test_gitlab_safe_install_before_script_keeps_script_commands(self) -> None:
        from factonio.harness.profiles import extract_gitlab_ci_commands

        text = ("before_script:\n  - pip install -r requirements.txt\n  - bundle install\n"
                "test:\n  script:\n    - python3 tools/verify.py\n")
        self.assertEqual(extract_gitlab_ci_commands(text), ["python3 tools/verify.py"])
        self.assertEqual(self._drive_outputs({".gitlab-ci.yml": text}), (["python3 tools/verify.py"], ["ROOT_TEST_SUITE"]))

    def test_non_string_shell_or_working_directory_skips_steps(self) -> None:
        """A list / mapping ``shell:`` or ``working-directory:`` at step, job or workflow level never raises: only the
        affected steps are skipped (fail closed)."""
        from factonio.harness.profiles import extract_workflow_run_commands

        for key, value in (("shell", "[bash]"), ("shell", "{name: bash}"), ("working-directory", "[backend]")):
            step = (f"jobs:\n  t:\n    steps:\n      - {key}: {value}\n        run: python3 tools/verify.py\n"
                    "      - run: make test\n")
            job = f"jobs:\n  t:\n    defaults:\n      run:\n        {key}: {value}\n    steps:\n      - run: VERIFY\n"
            workflow = f"defaults:\n  run:\n    {key}: {value}\njobs:\n  t:\n    steps:\n      - run: VERIFY\n"
            for level, text, kept in (("step", step, ["make test"]), ("job", job, []), ("workflow", workflow, [])):
                text = text.replace("VERIFY", "python3 tools/verify.py")
                with self.subTest(key=key, value=value, level=level):
                    self.assertEqual(extract_workflow_run_commands(text), kept)
                    self.assertEqual(self._drive_outputs({".github/workflows/ci.yml": text}), ([], []))


MULTILINE_TEXT_SCRIPTS = {
    "heredoc": "cat > generated.sh <<EOF\npython3 tools/verify.py\nEOF\necho GENERATED_ONLY\n",
    "quoted heredoc": "cat > generated.sh <<'EOF'\npython3 tools/verify.py\nEOF\necho GENERATED_ONLY\n",
    "tab heredoc": "cat > generated.sh <<-\"EOF\"\npython3 tools/verify.py\nEOF\necho GENERATED_ONLY\n",
    "unclosed quote": "echo \"GENERATED_ONLY\npython3 tools/verify.py\n\"\n",
    "uncalled function": "verify_later() {\n  python3 tools/verify.py\n}\necho GENERATED_ONLY\n",
    "skipped group": "true || {\n  python3 tools/verify.py\n}\necho GENERATED_ONLY\n",
    "skipped subshell": "true || (\n  python3 tools/verify.py\n)\necho GENERATED_ONLY\n",
    "conditional": "if false; then\n  python3 tools/verify.py\nfi\necho GENERATED_ONLY\n",
    "early exit": "echo GENERATED_ONLY\nexit 0\npython3 tools/verify.py\n",
}


def _ci_files(script: str) -> dict[str, dict[str, str]]:
    body = "".join(f"          {line}\n" for line in script.splitlines())
    gitlab = "".join(f"      {line}\n" for line in script.splitlines())
    return {"github": {".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: |\n" + body},
            "gitlab": {".gitlab-ci.yml": "test:\n  script:\n    - |\n" + gitlab}}


class TestCiMultilineShellText(unittest.TestCase):
    """Negative control: heredoc / quoted text, uncalled function bodies, skipped groups and dead code after ``exit``
    are never run by CI, so they never reach Drive."""

    SUITES = {"tools/verify.py": "print('VERIFY_SUITE_RAN')\n"}

    def test_dormant_shell_text_never_reaches_drive(self) -> None:
        for name, script in MULTILINE_TEXT_SCRIPTS.items():
            for ci, files in _ci_files(script).items():
                with self.subTest(script=name, ci=ci):
                    drive, outputs, ci_stdout, ci_code = _verify_drive({**self.SUITES, **files}, script)
                    self.assertEqual(ci_code, 0)
                    self.assertIn("GENERATED_ONLY", ci_stdout)
                    self.assertNotIn("VERIFY_SUITE_RAN", ci_stdout)
                    self.assertEqual((drive, outputs), ([], []))

    def test_plain_multiline_block_still_extracts_verification(self) -> None:
        script = "set -e\necho start\npython3 tools/verify.py \\\n  --quiet\n"
        for ci, files in _ci_files(script).items():
            with self.subTest(ci=ci):
                drive, outputs, ci_stdout, ci_code = _verify_drive({**self.SUITES, **files}, script)
                self.assertEqual((ci_code, ci_stdout), (0, "start\nVERIFY_SUITE_RAN"))
                self.assertEqual((drive, outputs), (["python3 tools/verify.py --quiet"], ["VERIFY_SUITE_RAN"]))

    def test_unsafe_backslash_continuations_fail_closed(self) -> None:
        """POSIX ``sh`` drops a backslash-newline without inserting a blank, so only a ``<blank>\\`` continuation
        followed by another line is joined; adjacent-token, escaped and dangling ``\\`` end the block."""
        for script, ci_result in (
                ("python3 tools/verify.py\\\n--quiet\n", (2, "")),
                ("echo ok \\\\\npython3 tools/verify.py\n", (0, "ok \\\nVERIFY_SUITE_RAN")),
                ("python3 tools/verify.py \\\n", (0, "VERIFY_SUITE_RAN"))):
            for ci, files in _ci_files(script).items():
                with self.subTest(script=script, ci=ci):
                    drive, outputs, ci_stdout, ci_code = _verify_drive({**self.SUITES, **files}, script)
                    self.assertEqual((ci_code, ci_stdout), ci_result)
                    self.assertEqual((drive, outputs), ([], []))

    def test_wrapped_plain_scalars_keep_every_argument(self) -> None:
        """Negative control: YAML folds a wrapped plain scalar into one command, so Drive must run it with every
        argument CI runs (never a truncated ``python3 tools/verify.py``); malformed YAML extracts nothing."""
        suites = {"tools/verify.py": "import sys\nprint('STRICT' if '--strict' in sys.argv else 'DEFAULT')\n"}
        wrapped = {"github": {".github/workflows/ci.yml": "on: push\njobs:\n  t:\n    steps:\n"
                              "      - run: python3 tools/verify.py\n          --strict\n"},
                   "gitlab": {".gitlab-ci.yml": "test:\n  script:\n    - python3 tools/verify.py\n      --strict\n"}}
        from ruamel.yaml import YAML

        decoded = {"github": lambda doc: doc["jobs"]["t"]["steps"][0]["run"], "gitlab": lambda doc: doc["test"]["script"][0]}
        for ci, files in wrapped.items():
            with self.subTest(ci=ci):
                ci_script = decoded[ci](YAML(typ="safe", pure=True).load(next(iter(files.values()))))
                drive, outputs, ci_stdout, ci_code = _verify_drive({**suites, **files}, ci_script)
                self.assertEqual((ci_code, ci_stdout), (0, "STRICT"))
                self.assertEqual((drive, outputs), (["python3 tools/verify.py --strict"], ["STRICT"]))
        malformed = {"github": {".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: python3 tools/verify.py\n"
                                "     bad: [\n"},
                     "gitlab": {".gitlab-ci.yml": "test:\n  script:\n    - python3 tools/verify.py\n"
                                "test:\n  script: [make\n"}}
        for ci, files in malformed.items():
            with self.subTest(ci=ci, malformed=True):
                self.assertEqual(_verify_drive({**suites, **files})[:2], ([], []))

    def test_non_posix_line_separators_never_split_commands(self) -> None:
        """Negative control: an escaped CR, NEL or U+2028 inside a decoded YAML string is ordinary word text to POSIX
        ``sh`` (it only echoes ``DATA...``), so it is never a command boundary and Drive stays empty."""
        from ruamel.yaml import YAML

        decoded = {"github": lambda doc: doc["jobs"]["t"]["steps"][0]["run"], "gitlab": lambda doc: doc["test"]["script"][0]}
        for escape in ("\\r", "\\N", "\\L", "\\u0085", "\\u2028"):
            scalar = f'"echo DATA{escape}python3 tools/verify.py"'
            files = {"github": {".github/workflows/ci.yml": f"jobs:\n  t:\n    steps:\n      - run: {scalar}\n"},
                     "gitlab": {".gitlab-ci.yml": f"test:\n  script:\n    - {scalar}\n"}}
            for ci, ci_files in files.items():
                with self.subTest(escape=escape, ci=ci):
                    ci_script = decoded[ci](YAML(typ="safe", pure=True).load(next(iter(ci_files.values()))))
                    self.assertNotIn("\n", ci_script)
                    drive, outputs, ci_stdout, ci_code = _verify_drive({**self.SUITES, **ci_files}, ci_script)
                    self.assertEqual(ci_code, 0)
                    self.assertTrue(ci_stdout.startswith("DATA"))
                    self.assertNotIn("VERIFY_SUITE_RAN", ci_stdout)
                    self.assertEqual((drive, outputs), ([], []))

    def test_shell_controls_and_unknown_commands_end_the_block(self) -> None:
        """``set -n`` (noexec), ``false`` under errexit and an unknown command keep CI from running the suite, so
        the strict allowlist stops extraction there and Drive stays empty."""
        for script, ci_exit in (("set -n\npython3 tools/verify.py\n", 0), ("false\npython3 tools/verify.py\n", 1),
                                ("unknown_guard_cmd\npython3 tools/verify.py\n", 127)):
            for ci, files in _ci_files(script).items():
                with self.subTest(script=script, ci=ci):
                    drive, outputs, ci_stdout, ci_code = _verify_drive({**self.SUITES, **files}, script)
                    self.assertEqual((ci_code, ci_stdout), (ci_exit, ""))
                    self.assertEqual((drive, outputs), ([], []))

    def test_assignment_or_quoted_first_word_ends_the_block(self) -> None:
        """``pytest=1 cd backend`` is an assignment before the ``cd`` / ``.`` / ``set`` / ``exit`` builtin the shell
        really runs, and ``py""test`` is an obfuscated name: none may count as a verification command that lets the
        next line reach Drive from the wrong directory or from dead code."""
        suites = {"tools/verify.py": "print('ROOT_SUITE')\n", "backend/tools/verify.py": "raise SystemExit('BACKEND_FAIL')\n",
                  "ci/enter.sh": "cd backend\n"}
        for first, ci_exit in (("pytest=1 cd backend", 1), ("pytest=1 . ci/enter.sh", 1), ("pytest=1 set -n", 0),
                               ("pytest=1 exit 0", 0), ('py""test -q', None)):
            script = f"{first}\npython3 tools/verify.py\n"
            for ci, files in _ci_files(script).items():
                with self.subTest(first=first, ci=ci):
                    drive, outputs, ci_stdout, ci_code = _verify_drive({**suites, **files}, script)
                    if ci_exit is not None:
                        self.assertEqual((ci_code, ci_stdout), (ci_exit, ""))
                    self.assertEqual((drive, outputs), ([], []))


class TestCiCommandExtraction(unittest.TestCase):
    def test_multiline_github_gitlab_and_justfile(self) -> None:
        from factonio.harness.detect import phases_for

        files = {".github/workflows/ci.yml": MULTILINE_WORKFLOW, ".gitlab-ci.yml": GITLAB_CI, "justfile": JUSTFILE,
                 "README.md": "# x\n"}
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "ci", files))
        self.assertIn("gitlab-ci", profile["stack"])
        self.assertIn("just", profile["stack"])
        self.assertIn("justfile", profile["manifests"])
        self.assertEqual(profile["commands"]["build"], ["just build"])
        self.assertEqual(profile["commands"]["test"], ["just test"])
        self.assertEqual(profile["commands"]["lint"], ["just lint"])
        drive = phases_for(profile)["drive"]
        for cmd in ("python3 -m pytest -q", "uvx ruff check --select E9 .", "cargo test --workspace", "go vet ./...",
                    "npm run lint", "mix test", "vendor/bin/phpunit", "dotnet test"):
            self.assertIn(cmd, drive)
        for cmd in ("sudo apt-get update", "bundle install", "composer install", "mix deps.get",
                    "ctest --test-dir build", "set -euo pipefail", "curl -sSf https://example.com/install.sh"):
            self.assertNotIn(cmd, drive)
        self.assertNotIn("ctest --test-dir build", profile["ci_commands"])
        self.assertFalse(any("${{" in c for c in profile["ci_commands"]))

    def test_tier2_verification_vs_setup_allowlist(self) -> None:
        from factonio.harness import _is_ci_verification_command

        for cmd in ("./mvnw -B verify", "./gradlew check", "dotnet test", "dotnet format --verify-no-changes",
                    "bundle exec rspec", "rubocop", "vendor/bin/phpstan analyse", "composer test", "mix test",
                    "mix credo --strict", "cmake --build build", "ctest --output-on-failure", "meson test -C build",
                    "cppcheck --error-exitcode=1 .", "clang-tidy a.cpp", "ktlint", "cd backend && make verify"):
            with self.subTest(cmd=cmd):
                self.assertTrue(_is_ci_verification_command(cmd))
        for cmd in ("bundle install", "composer install", "composer update", "mix deps.get", "dotnet restore",
                    "dotnet tool restore", "apt-get install -y cmake", "sudo apt install x", "brew install cmake",
                    "curl -sSf https://x", "wget https://x", "gem install bundler", "go mod download",
                    "cargo install cargo-mutants", "make test && curl https://x", "bundle exec rake && gem install x",
                    "cd .. && make verify", "cd $X && pytest", "cd backend && curl https://x", "cd backend && ls"):
            with self.subTest(cmd=cmd):
                self.assertFalse(_is_ci_verification_command(cmd))


class TestSurfaceDiscovery(unittest.TestCase):
    def test_framework_routes(self) -> None:
        files = {
            "mysite/urls.py": "urlpatterns = [\n    path('articles/<int:year>/', v),\n    re_path(r'^api/$', v),\n]\n",
            "notes/helpers.py": "path('not/a/route', v)\n",
            "web/app/api/users/[id]/route.ts": "export async function GET() {}\n",
            "web/app/(shop)/cart/route.js": "export function POST() {}\n",
            "web/pages/api/index.ts": "export default h\n", "web/pages/api/items/[id].ts": "export default h\n",
            "kit/src/routes/health/+server.ts": "export function GET() {}\n",
            "svc/main.go": 'r := gin.Default()\nr.GET("/ping", ping)\ne.POST("/users", create)\nr.Get("/chi", h)\n',
            "rs/src/main.rs": '#[get("/hello")]\nfn hello() {}\nlet app = Router::new().route("/axum", post(h));\n'
                              '.route("/actix", web::put().to(h))\n',
            "config/routes.rb": "Rails.application.routes.draw do\n  resources :photos\n  resource :profile\n"
                                "  match 'exit', to: 'sessions#destroy', via: :all\n  get '/status', to: 's#s'\nend\n",
            "src/main/java/Api.java": '@GetMapping("/greet")\n@PostMapping(value = "orders")\n'
                                      '@RequestMapping(path = {"/any"})\n@Path("/jaxrs")\n',
            "src/main/kotlin/K.kt": '@DeleteMapping("/k/{id}")\n',
            "tests/app/x/route.ts": "x\n", "spec/routes.rb": "resources :hidden\n",
            "tests/urls.py": "urlpatterns = [path('hidden/', v)]\n",
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "routes", files, git=False))
        expected = {
            "ANY /articles/<int:year>/": "mysite/urls.py", "ANY /api/": "mysite/urls.py",
            "ANY /api/users/[id]": "web/app/api/users/[id]/route.ts", "ANY /cart": "web/app/(shop)/cart/route.js",
            "ANY /api": "web/pages/api/index.ts", "ANY /api/items/[id]": "web/pages/api/items/[id].ts",
            "ANY /health": "kit/src/routes/health/+server.ts", "GET /ping": "svc/main.go", "POST /users": "svc/main.go",
            "GET /chi": "svc/main.go", "GET /hello": "rs/src/main.rs", "POST /axum": "rs/src/main.rs",
            "PUT /actix": "rs/src/main.rs", "ANY /photos": "config/routes.rb", "ANY /profile": "config/routes.rb",
            "ANY /exit": "config/routes.rb", "GET /status": "config/routes.rb", "GET /greet": "src/main/java/Api.java",
            "POST /orders": "src/main/java/Api.java", "ANY /any": "src/main/java/Api.java",
            "ANY /jaxrs": "src/main/java/Api.java", "DELETE /k/{id}": "src/main/kotlin/K.kt",
        }
        self.assertEqual(profile["route_sources"], dict(sorted(expected.items())))

    def test_cli_frameworks(self) -> None:
        files = {
            "app/cli.py": "app = typer.Typer()\n\n@app.command()\ndef sync_all():\n    pass\n\n"
                          "@app.command()\n@other\nasync def serve():\n    pass\n",
            "cmd/root.go": 'var rootCmd = &cobra.Command{\n\tUse: "deploy [flags]",\n}\n',
            "src/main.rs": '#[derive(Parser)]\n#[command(version, name = "rtool", about)]\nstruct Cli {}\n'
                           'let sh = Command::new("/bin/sh");\nlet m = Command::new("legacy");\n'
                           '.subcommand(clap::Command::new("sub"))\n.subcommand(SubCommand::with_name("old"))\n'
                           '.subcommand(Command::new("-bad"))\n#[command(name = "a b")]\n',
            "tests/test_cli.py": "@app.command()\ndef hidden():\n    pass\n",
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "clis", files, git=False))
        self.assertEqual(profile["cli_commands"], ["deploy", "old", "rtool", "serve", "sub", "sync-all"])


    def test_js_template_interpolated_routes_are_dropped(self) -> None:
        files = {"server.ts": "app.get(`/users/${id}`, h)\nrouter.post(`${base}/x`, h)\napp.get(`/ok`, h)\n"
                              "app.delete('/items/:id', h)\n"}
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "tpl", files, git=False))
        self.assertEqual(profile["routes"], ["DELETE /items/:id", "GET /ok"])

    def test_go_cmd_dirs_with_package_main_are_cli_commands(self) -> None:
        main = "// Command x.\npackage main\n\nfunc main() {}\n"
        files = {
            "go.mod": "module example.com/x\n", "cmd/tzs/flags.go": "package main\n", "cmd/tzs/a_test.go": main,
            "cmd/lib/lib.go": "package lib\n", "cmd/onlytest/x_test.go": main, "cmd/deep/sub/main.go": main,
            "cmd/README.md": "package main\n", "cmd/-bad/main.go": main, "internal/cmd/inner/main.go": main,
            "go.work": "go 1.22\n\nuse (\n\t.\n\t./svc\n)\n", "svc/go.mod": "module example.com/svc\n",
            "svc/cmd/svcctl/main.go": main, "other/cmd/stray/main.go": main,
            "cmd/library/doc.go": "/* Example:\npackage main\n*/\npackage library\n",
            "cmd/indented/main.go": "  \tpackage main\n", "cmd/tool.v2/main.go": main, "cmd/a+b~c/main.go": main,
            "cmd/mainlib/x.go": "package mainlib\n", "cmd/open/x.go": "/* package main\n",
            "cmd/_skip/main.go": main, "cmd/testdata/main.go": main, "cmd/trail./main.go": main,
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "gocmd", files))
            no_root = _profile(_repo(home, "work", {k: v for k, v in files.items() if k != "go.mod"}))
        self.assertEqual(profile["cli_sources"], {
            "a+b~c": "cmd/a+b~c/main.go", "indented": "cmd/indented/main.go", "svcctl": "svc/cmd/svcctl/main.go",
            "tool.v2": "cmd/tool.v2/main.go", "tzs": "cmd/tzs/flags.go"})
        self.assertEqual(no_root["cli_sources"], {"svcctl": "svc/cmd/svcctl/main.go"})

    def test_go_package_main_reads_only_the_package_clause(self) -> None:
        from factonio.harness.detect import go_declares_package_main as is_main
        for text in ("package main", "\ufeffpackage main\n", " \t\r\npackage main;", "// c\npackage main\n",
                     "/* a */ /**/package /* b */ main // x", "package//c\nmain", "package\tmain/*x*/",
                     "//\n//\n\npackage main", "/* x */\npackage main"):
            self.assertTrue(is_main(text), repr(text))
        for text in ("", "package", "package main2", "package mainlib", "packagemain", "package_main",
                     "/* package main", "/* x */ package /* main", "package lib\npackage main",
                     "/* Example:\npackage main\n*/\npackage library\n", "// package main", "x\ufeffpackage main",
                     "\ufeff\ufeffpackage main", "package mai", "Package main", "package\u00a0main", "package mainé",
                     "/* package main */", "/*/ package main", "func main() {}\npackage main"):
            self.assertFalse(is_main(text), repr(text))

    def test_hidden_directory_files_never_add_stacks_routes_or_cli_commands(self) -> None:
        from factonio.harness import bootstrap_verify_harness, detect_repo_profile
        from factonio.harness.detect import is_hidden_scan_path, split_extension_stacks

        for rel, hidden in ((".agents/x.py", True), ("a/.hermes/b/c.go", True), (".gitlab-ci.yml", False),
                            ("src/.eslintrc.js", False), ("src/a.py", False), ("..x/y.rs", True)):
            self.assertIs(is_hidden_scan_path(rel), hidden, rel)
        self.assertEqual(split_extension_stacks(["go", "make"], ["python", "go", "python"]),
                         (["go", "make"], ["python"]))
        self.assertEqual(split_extension_stacks(["make", "github-actions"], ["python", "cpp"]),
                         (["make", "github-actions", "python", "cpp"], []))
        hidden_files = {
            ".agents/skills/x/s.py": "@app.get('/hidden')\ndef h():\n    pass\n\nsub.add_parser('bogus')\n",
            ".hermes/plugins/p/server.ts": "app.post('/ts-hidden', h)\n", ".config/y/h.c": "int x;\n",
            "svc/.claude/tool.rs": '#[command(name = "rhidden")]\n', ".web/app/api/z/route.ts": "export {}\n",
            ".codex/main.go": 'var c = &cobra.Command{Use: "gohidden"}\n',
        }
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            base = detect_repo_profile(repo)
            for rel, text in hidden_files.items():
                _write(repo, rel, text)
            _commit_all(repo, "hidden")
            profile = detect_repo_profile(repo)
            for key in ("stack", "secondary_stacks", "routes", "route_sources", "cli_commands", "cli_sources"):
                self.assertEqual(profile[key], base[key], key)
            for rel in hidden_files:
                self.assertIn(rel, profile["source_files"])
            manifest = bootstrap_verify_harness(str(repo), dry_run=True)["manifest"]
        scenarios = [s for f in manifest["feature_map"] for s in f["scenarios"]]
        self.assertFalse([s for s in scenarios if "hidden" in s or "bogus" in s], scenarios)
        self.assertEqual(manifest["stack"], ["python", "github-actions"])

    def test_test_source_files_never_add_routes(self) -> None:
        from factonio.harness.detect import build_feature_map, is_test_source_path

        cases = {
            "m/src/test/kotlin/a/AnnotationRuleTest.kt": True, "m/src/testFixtures/kotlin/F.kt": True,
            "m/src/testDebug/A.kt": True, "m/src/it/java/A.java": True, "m/src/jvmTest/A.kt": True,
            "m/src/commonTest/A.kt": True, "m/src/androidUnitTest/A.kt": True, "m/src/androidTestDebug/A.kt": True,
            "a/integrationTest/A.kt": True, "a/testdata/x.go": True, "a/fixtures/app.py": True,
            "a/test/x.rb": True, "a/__tests__/x.ts": True, "lib/FooTests.java": True, "lib/FooIT.kt": True,
            "lib/FooTest.java": True, "web/a.test.ts": True, "web/a.spec.js": True, "svc/h_test.go": True,
            "app/test_api.py": True, "app/api_test.py": True, "app/api_spec.rb": True,
            "m/src/main/kotlin/com/acme/testing/Api.kt": False, "m/src/main/kotlin/ContestController.kt": False,
            "m/src/main/kotlin/LatestApi.kt": False, "m/src/main/java/Api.java": False, "src/Test/A.kt": False,
            "src/contest/A.kt": False, "src/jvmtest/A.kt": False, "src/it.kt": False, "lib/Testing.kt": False,
            "lib/FooTestHelper.kt": False, "lib/FooIT.py": False, "web/contest.ts": False, "web/spec.ts": False,
            "svc/test.go": False, "app/tests.py": False, "app/attest_x.py": False, "app/spec_helper.rb": False,
            "a/src/main/test.kt": False, "fixture/app.py": False, "app.py": False,
            "lib/Order2IT.java": True, "lib/user_IT.kt": True, "web/a.test.mts": True, "web/a.spec.cjs": True,
            "web/a.spec.tsx": True, "lib/EDIT.kt": False, "lib/AUDIT.java": False, "lib/SPLIT.kt": False,
            "lib/IT.kt": False, "svc/api.spec.rb": False, "svc/api.test.py": False, "svc/api.spec.kt": False,
            "web/a.spec.vue": False,
        }
        for rel, expected in cases.items():
            with self.subTest(rel=rel):
                self.assertIs(is_test_source_path(rel), expected)
        test_kt = 'class AnnotationRuleTest {\n    @Path("/bar")\n    val x = route("/fooId") { }\n}\n'
        files = {
            "ktlint-ruleset-standard/src/test/kotlin/com/x/AnnotationRuleTest.kt": test_kt,
            "ktlint-ruleset-standard/src/main/kotlin/com/x/Rule.kt": "class Rule\n",
            "web/src/commonTest/kotlin/Fake.kt": '@GetMapping("/fake")\n', "web/routes.test.ts": "app.get('/t', h)\n",
            "api/src/main/kotlin/com/acme/testing/ContestController.kt": '@GetMapping("/contest")\n',
            "api/src/main/kotlin/LatestApi.kt": 'routing {\n    get("/latest") { }\n}\n',
            "tool/src/test/kotlin/cli_test.py": "@app.command()\ndef hidden():\n    pass\n",
            "tool/app_test.py": "@app.command()\ndef kept():\n    pass\n",
            "api/src/main/kotlin/EDIT.kt": '@GetMapping("/edit")\n',
            "api/src/main/kotlin/FooIT.kt": '@GetMapping("/foo-it")\n',
            "service/api.spec.rb": 'get "/production" do\nend\n',
            "app/routes.test.ts": "app.get('/ts-test', h)\n", "app/routes.spec.js": "app.get('/js-spec', h)\n",
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "testsrc", files, git=False))
        self.assertEqual(profile["route_sources"], {
            "GET /latest": "api/src/main/kotlin/LatestApi.kt",
            "GET /contest": "api/src/main/kotlin/com/acme/testing/ContestController.kt",
            "GET /edit": "api/src/main/kotlin/EDIT.kt", "GET /production": "service/api.spec.rb",
        })
        self.assertEqual(profile["cli_sources"], {"hidden": "tool/src/test/kotlin/cli_test.py",
                                                  "kept": "tool/app_test.py"})
        surfaces = {f["id"]: f["surface"] for f in build_feature_map(profile)}
        self.assertEqual(surfaces["ktlint-ruleset-standard"], "Module")
        self.assertEqual(surfaces["web"], "Module")
        self.assertEqual(surfaces["api"], "HTTP API")

    def test_hidden_workspace_packages_never_add_cli_commands_manifests_or_entrypoints(self) -> None:
        from factonio.harness import bootstrap_verify_harness
        from factonio.harness.detect import is_hidden_scan_path

        files = {
            "package.json": json.dumps({"name": "m", "workspaces": ["packages/*", ".tools", "crates/*"]}),
            "packages/.tools/package.json": json.dumps({"bin": {"secret": "bin/secret.js"}}),
            ".tools/package.json": json.dumps({"bin": {"dotsecret": "x.js"}}),
            "packages/visible/package.json": json.dumps({"bin": {"vis": "bin/vis.js"}}),
            "Cargo.toml": "[workspace]\nmembers = [\"crates/*\", \".hidden/*\"]\n",
            ".hidden/c/Cargo.toml": "[package]\nname = \"c\"\n", ".agents/x/main.py": "x = 1\n",
        }
        with isolated_hermes_home() as home:
            repo = _repo(home, "ws", files)
            profile = _profile(repo)
            manifest = bootstrap_verify_harness(str(repo), dry_run=True)["manifest"]
        self.assertEqual(profile["cli_commands"], ["vis"])
        self.assertEqual(profile["workspaces"], ["packages/visible"])
        self.assertEqual(manifest["discovered_surfaces"]["cli_commands"], ["vis"])
        for rel in (*profile["manifests"], *profile["entrypoints"]):
            self.assertFalse(is_hidden_scan_path(rel), rel)
        scenarios = [s for f in manifest["feature_map"] for s in f["scenarios"]]
        self.assertEqual([s for s in scenarios if "secret" in s], [])
        self.assertFalse([f["id"] for f in manifest["feature_map"] if "tools" in f["id"] or "hidden" in f["id"]])


class TestUncappedGitDiscovery(unittest.TestCase):
    """`list_repo_files` / `detect_repo_profile`: the full Git inventory past `MAX_SCAN_FILES` / `MAX_DEPTH`, pruned
    by `SKIP_DIRS` and effective `regenerable_dirs` (single-segment names at any depth, nested paths at the root)."""

    def test_git_inventory_lifts_the_file_and_depth_caps(self) -> None:
        from factonio.harness import runtime

        deep = "/".join(f"d{i}" for i in range(12)) + "/leaf.py"
        with isolated_hermes_home() as home, mock.patch.object(runtime, "MAX_SCAN_FILES", 3), \
                mock.patch.object(runtime, "MAX_DEPTH", 2):
            repo = _repo(home, "big", {f"src/m{i}.py": "x = 1\n" for i in range(5)} | {deep: "y = 2\n"})
            _write(repo, "untracked.py", "z = 3\n")
            files, truncated = runtime.list_repo_files(repo)
            self.assertEqual((len(files), truncated), (7, False))
            self.assertIn(deep, files)
            self.assertIn("untracked.py", files)
            walked, walk_truncated = runtime.list_repo_files(_repo(home, "plain", {deep: ""}, git=False))
            self.assertEqual((walked, walk_truncated), ([], True))

    def test_regenerable_dirs_prune_single_segment_names_anywhere_and_nested_paths_at_the_root(self) -> None:
        from factonio.harness import runtime

        files = {"keep/a.py": "", "out/x.js": "", "pkg/out/y.js": "", "gen/proto/z.py": "", "gen/other/w.py": "",
                 "sub/gen/proto/v.py": "", "node_modules/m.js": ""}
        want = ["gen/other/w.py", "keep/a.py", "sub/gen/proto/v.py"]
        with isolated_hermes_home() as home:
            for git in (True, False):
                repo = _repo(home, f"r{git}", files, git=git)
                with self.subTest(git=git):
                    listed = runtime.list_repo_files(repo, regenerable_dirs=["out", "gen/proto"])
                    self.assertEqual(listed, (want, False))
                    self.assertEqual(len(runtime.list_repo_files(repo)[0]), 6)

    def test_detect_repo_profile_applies_pack_and_manifest_metadata(self) -> None:
        manifest = {"schema_version": 2, "regenerable_dirs": ["gen"], "cache_env": {"UV_CACHE_DIR": "{cache_dir}/u"}}
        with isolated_hermes_home() as home:
            repo = _repo(home, "py", {"pyproject.toml": "[project]\nname = 'p'\n", "app/main.py": "x = 1\n",
                                      "htmlcov/index.py": "", "gen/g.py": "", ".factonio/harness.json": json.dumps(manifest)})
            profile = _profile(repo)
        self.assertEqual(profile["stack_profiles"], ["python"])
        self.assertEqual(profile["effective_regenerable_dirs"],
                         sorted([".mypy_cache", ".nox", ".pytest_cache", ".ruff_cache", ".tox", "build", "dist", "gen",
                                 "htmlcov"]))
        self.assertEqual(profile["effective_cache_env"]["UV_CACHE_DIR"], "{cache_dir}/u")
        self.assertEqual(profile["effective_cache_env"]["PIP_CACHE_DIR"], "{cache_dir}/pip")
        self.assertEqual(profile["source_files"], ["app/main.py"])

    def test_detect_repo_profile_prunes_pack_dirs_of_stacks_matched_without_a_root_manifest(self) -> None:
        from factonio.harness.detect import build_feature_map

        cases = {
            # python matched only by the `.py` extension scan, no packaging manifest
            "ext": ({"app.py": "x = 1\n", "htmlcov/generated.py": "y = 2\n"}, "htmlcov", ["app.py"]),
            # ruby matched only through a nested workspace package (no `.rb` file, no 1-level Gemfile)
            "workspace": ({"package.json": json.dumps({"name": "m", "workspaces": ["packages/*"]}),
                           "packages/core/package.json": "{}", "packages/core/Gemfile": "source 'x'\n",
                           "index.js": "", "tmp/gen.sh": "echo\n"}, "tmp", ["index.js"]),
        }
        for name, (files, generated_dir, sources) in cases.items():
            with isolated_hermes_home() as home, self.subTest(name=name):
                profile = _profile(_repo(home, name, files))
                self.assertIn(generated_dir, profile["effective_regenerable_dirs"])
                self.assertEqual(profile["source_files"], sources)
                self.assertFalse([f for f in profile["route_sources"].values() if f.startswith(generated_dir)])
                paths = [p for feature in build_feature_map(profile) for p in feature["paths"]]
                self.assertNotIn(f"{generated_dir}/**", paths)

    def test_detect_repo_profile_fails_closed_on_invalid_manifest_metadata(self) -> None:
        for bad in ({"regenerable_dirs": [".git"]}, {"regenerable_dirs": None}, {"cache_env": {"PATH": "{cache_dir}"}}):
            with isolated_hermes_home() as home, self.subTest(bad=bad):
                repo = _repo(home, "bad", {"a.py": "", ".factonio/harness.json": json.dumps(bad)})
                with self.assertRaises(ValueError):
                    _profile(repo)


class TestKtorRouteDiscovery(unittest.TestCase):
    def test_ktor_routing_dsl_in_kotlin_files_only(self) -> None:
        files = {
            "app/src/main/kotlin/App.kt": 'routing {\n  get("/hello") { call.respondText("x") }\n'
                                          '  route("/api") {\n    post("/users/{id}") {}\n  }\n'
                                          '  put("/p"){}\n  patch( "/pa" ) {\n  }\n  delete("/d")\n  {\n  }\n'
                                          '  head("/h") {}\n  options("/o") {}\n}\n',
            "app/src/main/kotlin/Spring.kt": '@GetMapping("/spring")\n@Path("/kjaxrs")\n',
            "build.gradle.kts": 'routing { get("/script") {} }\n@PostMapping("/kts-spring")\n',
            "src/main/java/Api.java": '@GetMapping("/greet")\n@Path("/jaxrs")\nget("/java") {}\nroute("/jr") {}\n',
            "app/src/main/kotlin/Neg.kt": 'client.get("/recv") { header() }\nval v = map.get("/mapget")\n'
                                          'get("/nolambda", handler)\nget("/noparen")\nget("relative") {}\n'
                                          'get("/u/$id") {}\nget("${base}/x") {}\nget("""/raw""") {}\n'
                                          'GET("/upper") {}\nforget("/forget") {}\nmyroute("/mine") {}\n'
                                          'Routing::get("/ref") {}\n$get("/dollar") {}\nget("/esc\\n") {}\n',
        }
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "ktor", files, git=False))
        kt = "app/src/main/kotlin/App.kt"
        expected = {
            "GET /hello": kt, "ANY /api": kt, "POST /users/{id}": kt, "PUT /p": kt, "PATCH /pa": kt,
            "DELETE /d": kt, "HEAD /h": kt, "OPTIONS /o": kt,
            "GET /spring": "app/src/main/kotlin/Spring.kt", "ANY /kjaxrs": "app/src/main/kotlin/Spring.kt",
            "GET /script": "build.gradle.kts", "POST /kts-spring": "build.gradle.kts",
            "GET /greet": "src/main/java/Api.java", "ANY /jaxrs": "src/main/java/Api.java",
        }
        self.assertEqual(profile["route_sources"], dict(sorted(expected.items())))
        self.assertEqual(profile["routes"], sorted(expected))

    def test_ktor_scanner_rejects_receivers_templates_and_identifiers(self) -> None:
        from factonio.harness.detect import routes_in

        for text in ('client.get("/x") {}', 'call.route("/x") {}', 'get("/u/$id") {}', 'get("${b}/x") {}',
                     'get("""/x""") {}', 'GET("/x") {}', 'forget("/x") {}', 'get("x") {}', 'get("/x")',
                     'get("/x", h) {}', 'get(path) {}', 'get(\n"/a\nb") {}'):
            with self.subTest(text=text):
                self.assertEqual(routes_in(text, ".kt"), [])
        self.assertEqual(routes_in('route("/r") { get("/g") {} }', ".kts"), ["ANY /r", "GET /g"])
        self.assertEqual(routes_in('route("/r") { get("/g") {} }', ".java"), [])

    def test_ktor_scanner_rejects_receivers_with_whitespace_after_dot(self) -> None:
        from factonio.harness.detect import routes_in

        for ext in (".kt", ".kts"):
            for text in ('client. get("/outbound") {}', 'client.\n    get("/outbound") {}',
                         'client?. route("/o") {}', 'Routing ::\n get("/o") {}', 'x.\n\t\r\n post("/o") {}'):
                with self.subTest(ext=ext, text=text):
                    self.assertEqual(routes_in(text, ext), [])
            with self.subTest(ext=ext, case="bare calls after receiver lines"):
                self.assertEqual(routes_in('client.call()\n  get("/a") {}\nval x = 1\n route("/b") {}', ext),
                                 ["GET /a", "ANY /b"])


class TestGradleKotlinJvm(unittest.TestCase):
    """Gradle-vs-Maven resolved JVM capabilities and hooks, the version catalog and the `.kotlin` cache dir."""

    GRADLE = {"settings.gradle.kts": 'rootProject.name = "k"\n', "gradlew": "#!/bin/sh\n",
              "build.gradle.kts": 'plugins { id("io.gitlab.arturbosch.detekt") }\n',
              "gradle/libs.versions.toml": 'kotest = "io.kotest:kotest-property:5.9"\npit = "info.solidsoft.pitest"\n',
              "src/main/kotlin/App.kt": "fun main() {}\n", ".kotlin/sessions/gen.kt": "fun gen() {}\n"}

    def _dry(self, repo: Path) -> dict[str, Any]:
        from factonio import harness

        with mock.patch("shutil.which", return_value=None):
            return harness.bootstrap_verify_harness(str(repo), dry_run=True)

    def test_gradle_repository_never_gets_maven_commands(self) -> None:
        with isolated_hermes_home() as home:
            repo = _repo(home, "gradle-kt", self.GRADLE, git=False)
            profile, dry = _profile(repo), self._dry(repo)
        caps = {e["name"]: e for entries in profile["capabilities"].values() for e in entries}
        self.assertEqual({n: (caps[n]["command"], caps[n]["configured"], caps[n]["installed"])
                          for n in ("detekt", "kotest-property", "pitest")},
                         {"detekt": ("./gradlew detekt", True, True), "kotest-property": ("./gradlew test", True, True),
                          "pitest": ("./gradlew pitest", True, True)})
        self.assertFalse({"ktlint", "ktlint-gradle", "konsist", "spotless", "archunit"} & set(caps))
        hooks = {h["name"]: h for h in dry["manifest"]["hooks"]}
        self.assertEqual({n: (hooks[n]["command"], hooks[n]["optional"])
                          for n in ("lint-jvm", "property-tests-jvm", "mutation")},
                         {"lint-jvm": ("./gradlew detekt", True),
                          "property-tests-jvm": ("./gradlew test", True), "mutation": ("./gradlew pitest", True)})
        self.assertNotIn("mvn", json.dumps([profile["capabilities"], profile["commands"], dry["manifest"]["hooks"]]))
        self.assertIn(".kotlin", profile["effective_regenerable_dirs"])
        self.assertEqual(profile["source_files"], ["build.gradle.kts", "settings.gradle.kts", "src/main/kotlin/App.kt"])

    def test_maven_repository_keeps_maven_commands_and_oversized_catalog_reads_empty(self) -> None:
        from factonio.harness.detect import CAPABILITY_TEXT_BYTES

        files = {"pom.xml": "<project/>", "build.gradle": "", "gradlew": "#!/bin/sh\n",
                 "gradle/libs.versions.toml": "detekt = 1\n" + "#" * CAPABILITY_TEXT_BYTES}
        with isolated_hermes_home() as home:
            repo = _repo(home, "maven", files, git=False)
            profile, dry = _profile(repo), self._dry(repo)
        hooks = {h["name"]: h["command"] for h in dry["manifest"]["hooks"]}
        self.assertEqual((hooks["lint-jvm"], hooks["property-tests-jvm"], hooks["mutation"]),
                         ("mvn -B checkstyle:check", "mvn -B test", "mvn -B org.pitest:pitest-maven:mutationCoverage"))
        self.assertEqual((profile["commands"]["build"], profile["commands"]["test"]),
                         (["mvn -B -DskipTests package"], ["mvn -B test"]))
        self.assertNotIn("detekt", [e["name"] for e in profile["capabilities"]["code_health_tools"]])
        with isolated_hermes_home() as home:
            small = _profile(_repo(home, "small", files | {"gradle/libs.versions.toml": "detekt = 1\n"}, git=False))
        self.assertEqual([e["command"] for e in small["capabilities"]["code_health_tools"] if e["name"] == "detekt"],
                         ["detekt --report sarif:build/reports/detekt/detekt.sarif"])

    def test_catalog_byte_cap_counts_raw_bytes_not_decoded_replacements(self) -> None:
        from factonio.harness.detect import CAPABILITY_TEXT_BYTES

        head = b"detekt = 1\n"
        files = {"build.gradle": "", "gradlew": "#!/bin/sh\n"}
        for size, detected in ((CAPABILITY_TEXT_BYTES, True), (CAPABILITY_TEXT_BYTES + 1, False)):
            with self.subTest(size=size), isolated_hermes_home() as home:
                repo = _repo(home, "invalid-utf8", files, git=False)
                (repo / "gradle").mkdir()
                (repo / "gradle/libs.versions.toml").write_bytes(head + b"\xff" * (size - len(head)))
                names = [e["name"] for e in _profile(repo)["capabilities"]["code_health_tools"]]
                self.assertEqual("detekt" in names, detected)


class TestGradleMultiModuleWorkspaces(unittest.TestCase):
    MODULES = {"app/build.gradle.kts": "plugins {}\n", "lib/core/build.gradle": "apply plugin: 'java'\n",
               "app/gradle.lockfile": "# lock\n", "docs/README.md": "# no build file\n",
               "app/src/main/kotlin/App.kt": "fun main() {}\n"}

    def test_kotlin_and_groovy_settings_make_module_workspaces_without_polyglot_subprojects(self) -> None:
        settings = {
            "settings.gradle.kts": ('rootProject.name = "r"\ninclude(\n  ":app", // c\n  ":lib:core",\n)\n'
                                    'include(":docs")\nincludeBuild("../x")\n'),
            "settings.gradle": "include ':app',\n  ':lib:core'\ninclude ':docs'\n",
        }
        for name, text in settings.items():
            with isolated_hermes_home() as home, self.subTest(settings=name):
                files = {name: text, "build.gradle.kts": "plugins {}\n", "gradle.lockfile": "", **self.MODULES}
                profile = _profile(_repo(home, name.replace(".", "-"), files))
                self.assertEqual(profile["workspaces"], ["app", "lib/core"])
                self.assertIn("app/build.gradle.kts", profile["manifests"])
                self.assertIn("lib/core/build.gradle", profile["manifests"])
                self.assertEqual(profile["polyglot_subdirs"], [])
                self.assertFalse([c for kind in profile["commands"].values() for c in kind if c.startswith("cd ")])

    def test_projectdir_remapping_fails_closed(self) -> None:
        files = {"build.gradle.kts": "", "app/build.gradle.kts": "", "app/gradle.lockfile": "",
                 "custom-app/build.gradle.kts": "", "ok/build.gradle.kts": ""}
        for name, text, expected in (
            ("settings.gradle.kts", 'include(":app", ":ok")\nproject(":app").projectDir = file("custom-app")\n', ["ok"]),
            ("settings.gradle", "include ':app', ':ok'\nproject(':app').projectDir = file('custom-app')\n", ["ok"]),
            ("settings.gradle.kts", 'include(":app", ":ok")\n'
             'rootProject.children.forEach { it.projectDir = file("other/${it.name}") }\n', []),
        ):
            with isolated_hermes_home() as home, self.subTest(settings=text):
                profile = _profile(_repo(home, "remap", {name: text, **files}))
                self.assertEqual(profile["workspaces"], expected)
                self.assertNotIn("app/build.gradle.kts", profile["manifests"])
        text = '// project(":app").projectDir = file("custom-app")\ninclude(":app")\n'
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "commented", {"settings.gradle.kts": text, **files}))
        self.assertEqual(profile["workspaces"], ["app"])
        self.assertIn("app/build.gradle.kts", profile["manifests"])

    def test_nested_comments_and_escaped_quotes_add_no_phantom_manifests(self) -> None:
        text = '/* outer\n/* inner */\ninclude(":phantom")\n*/\nval m = "\\"/*"\ninclude(":bad\\"", ":app")\n'
        files = {"settings.gradle.kts": text, "build.gradle.kts": "", "phantom/build.gradle.kts": "", **self.MODULES}
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "nested-comment", files))
        self.assertEqual(profile["workspaces"], ["app"])
        self.assertIn("app/build.gradle.kts", profile["manifests"])
        self.assertNotIn("phantom/build.gradle.kts", profile["manifests"])

    def test_fail_closed_includes_and_independent_nested_build(self) -> None:
        files = {"settings.gradle.kts": 'include("$m", "../app", ":lib::core")\ninclude(":app"\n',
                 "build.gradle.kts": "", **self.MODULES}
        with isolated_hermes_home() as home:
            self.assertEqual(_profile(_repo(home, "bad", files))["workspaces"], [])
        phantom = {"phantom/build.gradle.kts": "", "build.gradle.kts": "", **self.MODULES}
        for name, text in {
            "settings.gradle": "include moduleNames(':a', ':phantom', ':c')\ndef s = '''\ninclude ':phantom'\n'''\n",
            "settings.gradle.kts": 'val example = """\ninclude(":phantom")\n"""\ninclude(":app")\nval s = """\n',
        }.items():
            with isolated_hermes_home() as home, self.subTest(settings=name):
                profile = _profile(_repo(home, name.replace(".", "-"), {name: text, **phantom}))
                self.assertEqual(profile["workspaces"], [] if name == "settings.gradle" else ["app"])
                self.assertNotIn("phantom/build.gradle.kts", profile["manifests"])
        files = {"package.json": json.dumps({"name": "web"}), "tool/settings.gradle": "include ':x'\n",
                 "tool/build.gradle": "", "tool/gradle.lockfile": "", "tool/x/build.gradle": ""}
        with isolated_hermes_home() as home:
            profile = _profile(_repo(home, "nested", files))
        self.assertEqual(profile["workspaces"], [])
        self.assertEqual([e["dir"] for e in profile["polyglot_subdirs"]], ["tool"])
        self.assertIn("cd tool && gradle test", profile["commands"]["test"])


if __name__ == "__main__":
    unittest.main()
