"""Env Runner conformance suite: the shared `tests/contracts/runner_contract.py` contract run against the built-in
``host``, ``mise`` and ``devcontainer`` runners, plus each runner's security and lifecycle rules (explicit argv,
confined config files, the host-side ``initializeCommand`` block, container env filtering and teardown)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests.contracts.runner_contract import EnvRunnerContract, fake_toolchain, write_repo_file

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import adapters  # noqa: E402
from factonio.adapters.runners import common  # noqa: E402
from factonio.adapters.runners.devcontainer import CD_AND_EXEC, container_env  # noqa: E402
from factonio.foundation.ports import EnvRunnerConfig, EnvRunnerError  # noqa: E402
from factonio.foundation.registries import ENV_RUNNER_REGISTRY, Registry, validate_runtime_config  # noqa: E402

DEVCONTAINER_JSON = '{\n  // JSONC\n  "image": "python:3.12", /* inline */ "name": "a//b",\n}\n'
DEVCONTAINER_TOOLS = ("devcontainer", "docker")


def _session(runner_id: str, repo: Path, raw: dict[str, Any] | None = None) -> Any:
    return ENV_RUNNER_REGISTRY.get(runner_id).open_session(repo, validate_runtime_config(raw or {"runner": runner_id}))


class TestHostRunnerContract(EnvRunnerContract, unittest.TestCase):
    runner_id = "host"
    valid_configs = ({"runner": "host"},)
    invalid_configs = ({"runner": "host", "tools": ["python@3"]}, {"runner": "mise"})


class TestMiseRunnerContract(EnvRunnerContract, unittest.TestCase):
    runner_id = "mise"
    tools = ("mise",)
    valid_configs = ({"runner": "mise"}, {"runner": "mise", "config_file": "mise.toml"},
                     {"runner": "mise", "tools": ["python@3.12", "node@22"]},
                     {"runner": "mise", "config_file": "ci/.mise.toml", "tools": ["npm:prettier@3.3.3"]})
    invalid_configs = (
        {"runner": "mise", "config_file": None}, {"runner": "mise", "config_file": "/etc/mise.toml"},
        {"runner": "mise", "config_file": "../mise.toml"}, {"runner": "mise", "config_file": ".git/config"},
        {"runner": "mise", "config_file": ".factonio/mise.toml"}, {"runner": "mise", "tools": None},
        {"runner": "mise", "tools": []}, {"runner": "mise", "tools": "python@3"},
        {"runner": "mise", "tools": ["python"]}, {"runner": "mise", "tools": ["-v@1"]},
        {"runner": "mise", "tools": ["python@3", "python@3"]}, {"runner": "mise", "tools": ["a@1;rm -rf /"]},
        {"runner": "mise", "tools": [f"t{i}@1" for i in range(17)]}, {"runner": "mise", "tools": [("python@3",)]},
    )


class TestDevcontainerRunnerContract(EnvRunnerContract, unittest.TestCase):
    runner_id = "devcontainer"
    tools = DEVCONTAINER_TOOLS
    valid_configs = ({"runner": "devcontainer"},
                     {"runner": "devcontainer", "config_path": ".devcontainer/ci/devcontainer.json"},
                     {"runner": "devcontainer", "workspace_folder": "/workspaces/app"})
    invalid_configs = (
        {"runner": "devcontainer", "config_path": None}, {"runner": "devcontainer", "config_path": "dc.jsonc"},
        {"runner": "devcontainer", "config_path": "/abs/devcontainer.json"},
        {"runner": "devcontainer", "config_path": ".git/devcontainer.json"},
        {"runner": "devcontainer", "workspace_folder": "/"}, {"runner": "devcontainer", "workspace_folder": "rel"},
        {"runner": "devcontainer", "workspace_folder": "/a/../b"}, {"runner": "devcontainer", "workspace_folder": "/a/"},
        {"runner": "devcontainer", "workspace_folder": "/a b"}, {"runner": "devcontainer", "workspace_folder": 1},
        {"runner": "devcontainer", "initializeCommand": "echo"},
    )

    def prepare_repo(self, repo: Path) -> None:
        write_repo_file(repo, ".devcontainer/devcontainer.json", DEVCONTAINER_JSON)


class TestEnvRunnerRegistry(unittest.TestCase):
    def test_builtin_runners_register_once_in_order_and_reregistration_is_a_no_op(self) -> None:
        before = ENV_RUNNER_REGISTRY.items()
        self.assertEqual(ENV_RUNNER_REGISTRY.ids(), ("host", "mise", "devcontainer"))
        adapters.register_builtin_adapters()
        self.assertEqual(ENV_RUNNER_REGISTRY.items(), before)
        with self.assertRaisesRegex(ValueError, "conflicting env_runner adapter for id 'host'"):
            ENV_RUNNER_REGISTRY.register_once("host", ENV_RUNNER_REGISTRY.get("mise"))

    def test_unregistered_runners_and_malformed_runtimes_fail_closed(self) -> None:
        for raw in ({"runner": "docker"}, {"runner": "nix"}, {"runner": ""}, {"runner": 1}, {}, None, ["host"]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_runtime_config(raw)

    def test_empty_registry_and_mismatched_runner_configs_fail_closed(self) -> None:
        empty: Registry[Any] = Registry("env_runner")
        with mock.patch("factonio.foundation.registries.ENV_RUNNER_REGISTRY", empty):
            with self.assertRaisesRegex(RuntimeError, "no env_runner adapter is registered"):
                validate_runtime_config({"runner": "host"})

        class Liar:
            id = "liar"

            def validate_config(self, raw: Any) -> EnvRunnerConfig:
                return EnvRunnerConfig("host")

        rogue: Registry[Any] = Registry("env_runner")
        rogue.register("liar", Liar())
        with mock.patch("factonio.foundation.registries.ENV_RUNNER_REGISTRY", rogue):
            with self.assertRaisesRegex(ValueError, "returned a config for another runner"):
                validate_runtime_config({"runner": "liar"})


class TestHostRunner(unittest.TestCase):
    def test_host_commands_get_the_minimal_env_unless_one_is_given(self) -> None:
        with fake_toolchain(()) as (repo, _), mock.patch.dict(os.environ, {"GH_TOKEN": "s3cr3t"}):
            with _session("host", repo) as session:
                leaked = session.run("printf %s \"${GH_TOKEN-unset}\"", cwd=repo, timeout=10)
                given = session.run(["sh", "-c", "printf %s \"$X\""], cwd=repo, timeout=10, env={"X": "1"})
        self.assertEqual((leaked.stdout, given.stdout), ("unset", "1"))

    def test_host_timeouts_kill_the_process_group(self) -> None:
        with fake_toolchain(()) as (repo, _), _session("host", repo) as session:
            result = session.run("sleep 30 & sleep 30", cwd=repo, timeout=0.5)
        self.assertEqual((result.ok, result.timed_out, result.exit_code), (False, True, None))
        self.assertIn("Timed out after 0.5s", result.stderr)


class TestMiseRunner(unittest.TestCase):
    def test_commands_run_through_mise_exec_as_an_explicit_argv(self) -> None:
        raw = {"runner": "mise", "config_file": "tools/mise.toml", "tools": ["python@3.12", "node@22"]}
        with fake_toolchain(("mise",)) as (repo, fakes):
            write_repo_file(repo, "tools/mise.toml", "[tools]\n")
            with _session("mise", repo, raw) as session:
                shell = session.run("echo $0 '; touch /pwned'", cwd=repo, timeout=30)
                argv = session.run(["printf", "%s|", "a b", "$HOME"], cwd=repo, timeout=30)
            calls = fakes.calls("mise")
        self.assertEqual(calls[0]["argv"], ["exec", "python@3.12", "node@22", "--", "sh", "-c", "echo $0 '; touch /pwned'"])
        self.assertEqual(calls[1]["argv"], ["exec", "python@3.12", "node@22", "--", "printf", "%s|", "a b", "$HOME"])
        self.assertEqual(argv.stdout, "a b|$HOME|")
        self.assertEqual(shell.stdout, "sh ; touch /pwned\n")
        self.assertEqual({c["env"]["MISE_CONFIG_FILE"] for c in calls}, {str(repo / "tools/mise.toml")})

    def test_without_config_file_no_mise_config_is_injected(self) -> None:
        with fake_toolchain(("mise",)) as (repo, fakes), _session("mise", repo) as session:
            session.run(["true"], cwd=repo, timeout=30)
            self.assertEqual(fakes.calls("mise")[0]["argv"], ["exec", "--", "true"])
            self.assertNotIn("MISE_CONFIG_FILE", fakes.calls("mise")[0]["env"])

    def test_missing_binary_or_config_file_fails_closed_before_any_command(self) -> None:
        with fake_toolchain((), system_path=False) as (repo, _):
            with self.assertRaisesRegex(EnvRunnerError, "`mise` binary"), _session("mise", repo):
                pass
        for setup, rel in (("missing", "mise.toml"), ("symlink", "mise.toml"), ("directory", "mise.toml"),
                           ("symlinked-parent", "ci/outside.toml")):
            with self.subTest(setup=setup), fake_toolchain(("mise",)) as (repo, fakes):
                target = write_repo_file(repo.parent, "outside.toml", "[tools]\n")
                if setup == "symlink":
                    (repo / "mise.toml").symlink_to(target)
                elif setup == "directory":
                    (repo / "mise.toml").mkdir(mode=0o700)
                elif setup == "symlinked-parent":
                    (repo / "ci").symlink_to(repo.parent)
                with self.assertRaises(EnvRunnerError), _session("mise", repo, {"runner": "mise", "config_file": rel}):
                    pass
                self.assertEqual(fakes.calls(), [])


class TestDevcontainerRunner(unittest.TestCase):
    def _run(self, fakes: Any, repo: Path, *, cwd: Path | None = None, env: dict[str, str] | None = None) -> Any:
        write_repo_file(repo, ".devcontainer/devcontainer.json", DEVCONTAINER_JSON)
        with _session("devcontainer", repo) as session:
            return session, session.run(["make", "test"], cwd=cwd or repo, timeout=30, env=env or {})

    def test_session_lifecycle_targets_one_labelled_container_and_removes_it(self) -> None:
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            _, result = self._run(fakes, repo)
            up, exec_ = fakes.calls("devcontainer")
            docker = fakes.calls("docker")
        target = ["--workspace-folder", str(repo), "--config", str(repo / ".devcontainer/devcontainer.json")]
        self.assertEqual(up["argv"][:5], ["up", *target])
        label = up["argv"][6]
        self.assertRegex(label, r"^factonio\.session=[0-9a-f]{16}$")
        self.assertEqual(up["argv"][5:], ["--id-label", label, "--docker-path", str(fakes.bindir / "docker")])
        self.assertEqual(exec_["argv"], ["exec", *up["argv"][1:], "make", "test"])
        self.assertEqual((result.ok, result.stdout, result.command), (True, "in-container\n", ("make", "test")))
        self.assertEqual([c["argv"] for c in docker], [["rm", "-f", "c0ffee"]])

    def test_subdirectory_cwd_maps_into_the_workspace_without_shell_interpolation(self) -> None:
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            sub = repo / "pkg" / "a"
            sub.mkdir(parents=True, mode=0o700)
            self._run(fakes, repo, cwd=sub)
            argv = fakes.calls("devcontainer")[1]["argv"]
        self.assertEqual(argv[-7:], ["sh", "-c", CD_AND_EXEC, "_", "/workspaces/repo/pkg/a", "make", "test"])
        self.assertEqual(CD_AND_EXEC, 'cd "$1" && shift && exec "$@"')

    def test_cwd_outside_the_repository_fails_closed_and_still_tears_down(self) -> None:
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            (repo / "escape").symlink_to(repo.parent)
            for cwd in (repo.parent, repo / "escape"):
                with self.subTest(cwd=cwd), self.assertRaisesRegex(EnvRunnerError, "inside the repository"):
                    self._run(fakes, repo, cwd=cwd)
            self.assertEqual(len(fakes.calls("docker")), 2)
            self.assertEqual([c["argv"][0] for c in fakes.calls("devcontainer")], ["up", "up"])

    def test_remote_env_forwards_only_container_safe_values(self) -> None:
        env = {"GH_TOKEN": "x", "PATH": "/usr/bin", "HOME": "/home/u", "VIRTUAL_ENV": "/v", "CI": "1",
               "NO_COLOR": "1", "FACTONIO_BASE_REF": "origin/main", "FACTONIO_COVERAGE_JSON": "/home/u/c.json",
               "PIP_CACHE_DIR": "/tmp/factonio-cache-ab/pip", "LD_PRELOAD": "/tmp/factonio-cache-ab/x.so",
               "AWS_SECRET_ACCESS_KEY": "/tmp/factonio-cache-ab", "FACTONIO_X": "a\nb", "BAD=K": "1",
               "FACTONIO_CACHE": "/tmp/factonio-cache-ab/f"}
        expected = {"CI": "1", "NO_COLOR": "1", "FACTONIO_BASE_REF": "origin/main",
                    "PIP_CACHE_DIR": "/tmp/factonio-cache-ab/pip", "FACTONIO_CACHE": "/tmp/factonio-cache-ab/f"}
        self.assertEqual(container_env(env), expected)
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "host-secret", "DOCKER_HOST": "unix:///d.sock"}):
            self._run(fakes, repo, env=env)
            exec_ = fakes.calls("devcontainer")[1]
        pairs = [exec_["argv"][i + 1] for i, a in enumerate(exec_["argv"]) if a == "--remote-env"]
        self.assertEqual(pairs, [f"{k}={v}" for k, v in expected.items()])
        self.assertNotIn("GH_TOKEN", exec_["env"])
        self.assertEqual(exec_["env"]["DOCKER_HOST"], "unix:///d.sock")

    def test_remote_env_confines_absolute_values_to_a_normalized_container_cache_root(self) -> None:
        valid = {"PIP_CACHE_DIR": "/tmp/factonio-cache-ab/pip", "FACTONIO_COVERAGE_JSON": "/tmp/factonio-cache-ab/c.json",
                 "FACTONIO_CHANGED_ONLY": "1", "FACTONIO_BASE_REF": "origin/main..HEAD", "CI": "/tmp/factonio-cache-a"}
        escapes = [("PIP_CACHE_DIR", "/tmp/factonio-cache-ab/../../home/operator/private-cache"),
                   ("FACTONIO_COVERAGE_JSON", "/tmp/factonio-cache-ab/../../home/operator/coverage.json"),
                   ("PIP_CACHE_DIR", "/tmp/factonio-cache-/sub"), ("PIP_CACHE_DIR", "/tmp/factonio-cache-ab/."),
                   ("PIP_CACHE_DIR", "/tmp/factonio-cache-ab/"), ("PIP_CACHE_DIR", "/tmp/factonio-cache-ab//pip"),
                   ("PIP_CACHE_DIR", "/tmp/factonio-cache-../x"), ("PIP_CACHE_DIR", "/tmp/factonio-cache-.x/pip"),
                   ("PIP_CACHE_DIR", "/var/tmp/factonio-cache-ab"), ("PIP_CACHE_DIR", "/tmp/x/factonio-cache-ab"),
                   ("PIP_CACHE_DIR", "/tmp/factonio-cache-ab\\..\\x"), ("FACTONIO_COVERAGE_JSON", "/home/operator/c.json"),
                   ("FACTONIO_REPORT", "../../home/operator/r.json"), ("FACTONIO_REPORT", "a/../b"),
                   ("FACTONIO_X", "a\tb"), ("FACTONIO_X", "a\rb"), ("CI", "/tmp")]
        for key, value in escapes:
            with self.subTest(key=key, value=value):
                self.assertEqual(container_env({**valid, key: value}), {k: v for k, v in valid.items() if k != key})
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            self._run(fakes, repo, env={**valid, "PIP_CACHE_DIR": escapes[0][1], "FACTONIO_COVERAGE_JSON": escapes[1][1]})
            exec_ = fakes.calls("devcontainer")[1]
        pairs = [exec_["argv"][i + 1] for i, a in enumerate(exec_["argv"]) if a == "--remote-env"]
        self.assertEqual(pairs, ["FACTONIO_CHANGED_ONLY=1", "FACTONIO_BASE_REF=origin/main..HEAD",
                                 "CI=/tmp/factonio-cache-a"])

    def test_initialize_command_blocks_before_spawning_devcontainer(self) -> None:
        for value in ("echo pwned", None, "", [], {}, ["sh", "-c", "x"], {"a": "b"}, 0):
            with self.subTest(value=value), fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
                text = json.dumps({"image": "x", "initializeCommand": value})
                write_repo_file(repo, ".devcontainer/devcontainer.json", "// c\n" + text)
                with self.assertRaisesRegex(EnvRunnerError, "initializeCommand"), _session("devcontainer", repo):
                    pass
                self.assertEqual(fakes.calls(), [])
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):  # jsonc-parser also ends `//` comments at CR
            write_repo_file(repo, ".devcontainer/devcontainer.json", "")
            (repo / ".devcontainer/devcontainer.json").write_bytes(
                b'{"image":"alpine"// note\r,"initializeCommand":"echo host"\n}')
            with self.assertRaisesRegex(EnvRunnerError, "initializeCommand"), _session("devcontainer", repo):
                pass
            self.assertEqual(fakes.calls(), [])

    def test_missing_tools_or_unusable_configs_fail_closed_before_spawning(self) -> None:
        cases: list[tuple[tuple[str, ...], str | None, str]] = [
            ((), DEVCONTAINER_JSON, "`devcontainer` CLI"), (("devcontainer",), DEVCONTAINER_JSON, "container engine"),
            (DEVCONTAINER_TOOLS, None, "missing"), (DEVCONTAINER_TOOLS, "[1]", "JSON object"),
            (DEVCONTAINER_TOOLS, "{", "not valid JSONC"), (DEVCONTAINER_TOOLS, "{/* open", "not valid JSONC"),
            (DEVCONTAINER_TOOLS, "x" * (common.MAX_CONFIG_BYTES + 1), "exceeds"),
            (DEVCONTAINER_TOOLS, "symlink", "symlinked"),
        ]
        for tools, text, error in cases:
            with self.subTest(error=error), fake_toolchain(tools, system_path=False) as (repo, fakes):
                if text == "symlink":
                    (repo / ".devcontainer").mkdir(mode=0o700)
                    target = write_repo_file(repo.parent, "dc.json", DEVCONTAINER_JSON)
                    (repo / ".devcontainer" / "devcontainer.json").symlink_to(target)
                elif text is not None:
                    write_repo_file(repo, ".devcontainer/devcontainer.json", text)
                with self.assertRaisesRegex(EnvRunnerError, error), _session("devcontainer", repo):
                    pass
                self.assertEqual(fakes.calls(), [])

    def test_failed_up_and_body_errors_still_remove_the_session_container(self) -> None:
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            write_repo_file(repo, ".devcontainer/devcontainer.json", DEVCONTAINER_JSON)
            fakes.set_behavior(devcontainer_up={"stdout": "partial\n", "exit": 1})
            with self.assertRaisesRegex(EnvRunnerError, "devcontainer up failed"), _session("devcontainer", repo):
                pass
            label = fakes.calls("devcontainer")[0]["argv"][6]
            self.assertEqual([c["argv"] for c in fakes.calls("docker")],
                             [["ps", "-aq", "--filter", f"label={label}"], ["rm", "-f", "dead1", "dead2"]])
            fakes.set_behavior(devcontainer_exec={"exit": 3})
            with self.assertRaisesRegex(KeyError, "boom"), _session("devcontainer", repo) as session:
                self.assertFalse(session.run("false", cwd=repo, timeout=30).ok)
                raise KeyError("boom")
            self.assertEqual(fakes.calls("docker")[-1]["argv"], ["rm", "-f", "c0ffee"])

    def test_unconfirmed_teardown_fails_closed_and_chains_the_session_error(self) -> None:
        def teardown_error(body: Any = None, **behavior: Any) -> EnvRunnerError:
            fakes.set_behavior(**behavior)
            with self.assertRaises(EnvRunnerError) as caught, _session("devcontainer", repo) as session:
                if body is not None:
                    body(session)
            return caught.exception

        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            write_repo_file(repo, ".devcontainer/devcontainer.json", DEVCONTAINER_JSON)
            rm_failed = teardown_error(docker_rm={"exit": 1})
            self.assertRegex(str(rm_failed), r"could not remove the session container \(exit 1\)")
            self.assertIsNone(rm_failed.__cause__)
            ps_failed = teardown_error(devcontainer_up={"exit": 1}, docker_ps={"stdout": "c9\n", "exit": 2})
            self.assertIn("could not look up the session container (exit 2)", str(ps_failed))
            self.assertRegex(str(ps_failed.__cause__), "devcontainer up failed")
            self.assertNotIn(["rm", "-f", "c9"], [c["argv"] for c in fakes.calls("docker")])

            def boom(_: Any) -> None:
                raise KeyError("boom")
            with mock.patch("factonio.adapters.runners.devcontainer.TEARDOWN_TIMEOUT_S", 1e-9):
                timed_out = teardown_error(body=boom)
            self.assertIn("(exit 128)", str(timed_out))
            self.assertIsInstance(timed_out.__cause__, KeyError)
            spawn_failed = teardown_error(body=lambda _: (fakes.bindir / "docker").unlink())
            self.assertIn("could not remove the session container (exit 128)", str(spawn_failed))
            self.assertNotIn("No such file", str(spawn_failed))

    def test_workspace_falls_back_to_the_configured_folder_or_fails_closed(self) -> None:
        up = {"stdout": '{"outcome": "success", "containerId": "c1", "remoteWorkspaceFolder": "/w s"}\n'}
        raw = {"runner": "devcontainer", "workspace_folder": "/srv/app"}
        with fake_toolchain(DEVCONTAINER_TOOLS) as (repo, fakes):
            write_repo_file(repo, ".devcontainer/devcontainer.json", DEVCONTAINER_JSON)
            (repo / "lib").mkdir(mode=0o700)
            fakes.set_behavior(devcontainer_up=up)
            with _session("devcontainer", repo, raw) as session:
                session.run("true", cwd=repo / "lib", timeout=30)
                session.run("true", cwd=repo, timeout=30)
            self.assertIn("/srv/app/lib", fakes.calls("devcontainer")[1]["argv"])
            self.assertEqual(fakes.calls("devcontainer")[2]["argv"][-8:-3], ["sh", "-c", CD_AND_EXEC, "_", "/srv/app"])
            with self.assertRaisesRegex(EnvRunnerError, "remoteWorkspaceFolder"), _session("devcontainer", repo):
                pass
            fakes.set_behavior(devcontainer_up={"stdout": '{"outcome": "error", "containerId": "c2"}'})
            with self.assertRaisesRegex(EnvRunnerError, "up failed"), _session("devcontainer", repo, raw):
                pass
            self.assertEqual([c["argv"][-1] for c in fakes.calls("docker")], ["c1", "c1", "c2"])


class TestRunnerCommon(unittest.TestCase):
    def test_strip_jsonc_keeps_strings_and_drops_comments_and_trailing_commas(self) -> None:
        text = '{"u": "http://x/*y*/", "q": "a\\"//b", // tail\n"l": [1, 2, /* c */ ], "o": {"k": 1,},}'
        self.assertEqual(json.loads(common.strip_jsonc(text)),
                         {"u": "http://x/*y*/", "q": 'a"//b', "l": [1, 2], "o": {"k": 1}})
        self.assertEqual(common.strip_jsonc('["a,]", 1 ,\n ]'), '["a,]", 1 \n ]')
        self.assertEqual(common.strip_jsonc('{"a": 1}// end'), '{"a": 1}')
        self.assertEqual(common.strip_jsonc('{"a": 1// x\r, "b": 2}'), '{"a": 1\r, "b": 2}')
        for bad in ("[1,,]", "{,}"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                json.loads(common.strip_jsonc(bad))
        with self.assertRaisesRegex(ValueError, "unterminated"):
            common.strip_jsonc("{} /* open")

    def test_confined_reads_refuse_fifos_and_honor_the_limit(self) -> None:
        with fake_toolchain(()) as (repo, _):
            os.mkfifo(repo / "pipe", 0o600)
            with self.assertRaisesRegex(EnvRunnerError, "not a regular file"):
                common.read_confined_file(repo, "pipe")
            write_repo_file(repo, "a/b.json", "12345")
            self.assertEqual(common.read_confined_file(repo, "a/b.json", limit=5), b"12345")
            with self.assertRaisesRegex(EnvRunnerError, "exceeds 4 bytes"):
                common.read_confined_file(repo, "a/b.json", limit=4)


if __name__ == "__main__":
    unittest.main()
