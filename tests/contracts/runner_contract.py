"""Shared `ports.EnvRunner` conformance contract, run against every built-in runner by `tests/test_runner_contracts.py`.

Mix `EnvRunnerContract` into a ``unittest.TestCase`` and set ``runner_id``, ``valid_configs`` (canonical runtime
objects), ``invalid_configs`` and ``tools`` (fake executables `fake_toolchain` puts first on ``PATH``). Every case
is hermetic: fake ``mise`` / ``devcontainer`` / ``docker`` executables record their argv and environment in a
JSON-lines log inside a temporary directory; nothing touches the network, a container engine or the checkout.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import EnvCommandResult, EnvRunner, EnvRunnerConfig, EnvRunnerError, EnvSession  # noqa: E402
from factonio.foundation.registries import ENV_RUNNER_REGISTRY, validate_runtime_config  # noqa: E402

RESULT_KEYS = ("command", "exit_code", "ok", "timed_out", "duration_s", "stdout", "stderr", "stdout_sha256",
               "stderr_sha256")
SYSTEM_PATH = "/usr/bin:/bin"

# One fake for every tool: log `{"tool", "argv", "env"}`, then act on the per-tool `behavior` in `fake.json`.
_FAKE = '''#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
tool, args = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": tool, "argv": args, "env": dict(os.environ)}}) + "\\n")
with open(os.path.join(here, "fake.json"), encoding="utf-8") as fh:
    behavior = json.load(fh).get(tool + " " + (args[0] if args else ""), {{}})
if behavior.get("exec_after_dashdash"):
    rest = args[args.index("--") + 1:]
    os.execvp(rest[0], rest)
sys.stdout.write(behavior.get("stdout", ""))
sys.exit(behavior.get("exit", 0))
'''

DEFAULT_BEHAVIOR: dict[str, Any] = {
    "mise exec": {"exec_after_dashdash": True},
    "devcontainer up": {"stdout": 'log line\n{"outcome": "success", "containerId": "c0ffee", '
                                  '"remoteWorkspaceFolder": "/workspaces/repo"}\n'},
    "devcontainer exec": {"stdout": "in-container\n"},
    "docker ps": {"stdout": "dead1\ndead2\n"},
}


class FakeTools:
    """A temporary ``bin`` directory of fake executables plus their call log."""

    def __init__(self, bindir: Path) -> None:
        self.bindir = bindir

    def set_behavior(self, **changes: Any) -> None:
        behavior = {**DEFAULT_BEHAVIOR, **{k.replace("_", " "): v for k, v in changes.items()}}
        (self.bindir / "fake.json").write_text(json.dumps(behavior), encoding="utf-8")

    def calls(self, tool: str | None = None) -> list[dict[str, Any]]:
        log = self.bindir / "calls.jsonl"
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return [r for r in rows if tool is None or r["tool"] == tool]


@contextlib.contextmanager
def fake_toolchain(tools: tuple[str, ...], *, system_path: bool = True) -> Iterator[tuple[Path, FakeTools]]:
    """``(repo, fakes)``: an empty real-path repository directory and fake ``tools`` first on ``PATH``."""
    with tempfile.TemporaryDirectory(prefix="factonio-runner-") as tmp:
        base = Path(os.path.realpath(tmp))
        bindir, repo = base / "bin", base / "repo"
        bindir.mkdir(mode=0o700)
        repo.mkdir(mode=0o700)
        for name in tools:
            exe = bindir / name
            exe.write_text(_FAKE.format(python=sys.executable), encoding="utf-8")
            exe.chmod(0o700)
        fakes = FakeTools(bindir)
        fakes.set_behavior()
        path = f"{bindir}:{SYSTEM_PATH}" if system_path else str(bindir)
        with mock.patch.dict(os.environ, {"PATH": path}):
            yield repo, fakes


def write_repo_file(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


class EnvRunnerContract:
    runner_id: str
    valid_configs: tuple[dict[str, Any], ...]
    invalid_configs: tuple[Any, ...]
    tools: tuple[str, ...] = ()

    # Provided by unittest.TestCase.
    assertEqual: Any
    assertIs: Any
    assertIsInstance: Any
    assertIsNot: Any
    assertRaises: Any
    assertTrue: Any
    subTest: Any

    def prepare_repo(self, repo: Path) -> None:
        """Files the runner's default config needs (overridden by runners that read repository files)."""

    @property
    def runner(self) -> Any:
        return ENV_RUNNER_REGISTRY.get(self.runner_id)

    def test_registered_once_under_its_id_and_conforms_to_the_port(self) -> None:
        self.assertIsInstance(self.runner, EnvRunner)
        self.assertEqual(self.runner.id, self.runner_id)
        self.assertEqual(ENV_RUNNER_REGISTRY.ids().count(self.runner_id), 1)

    def test_valid_configs_round_trip_canonically(self) -> None:
        for raw in self.valid_configs:
            with self.subTest(raw=raw):
                config = validate_runtime_config(raw)
                self.assertIsInstance(config, EnvRunnerConfig)
                self.assertEqual(config.runner, self.runner_id)
                self.assertEqual(config.to_dict(), raw)
                self.assertEqual(self.runner.validate_config(config.to_dict()), config)
                self.assertIsNot(config.to_dict(), config.to_dict())

    def test_invalid_configs_fail_closed(self) -> None:
        common = (None, [], "host", {}, {"runner": None}, {"runner": self.runner_id.upper()},
                  {"runner": self.runner_id, "extra": 1}, {"runner": self.runner_id, "image": "x"})
        for raw in (*common, *self.invalid_configs):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.runner.validate_config(raw)

    def test_open_session_refuses_foreign_or_unvalidated_configs(self) -> None:
        other = "mise" if self.runner_id == "host" else "host"
        for config in (EnvRunnerConfig(other), EnvRunnerConfig(self.runner_id, {"bogus": 1}), {"runner": "host"}):
            with self.subTest(config=config), fake_toolchain(self.tools) as (repo, fakes):
                with self.assertRaises(EnvRunnerError), self.runner.open_session(repo, config):
                    pass
                self.assertEqual(fakes.calls(), [])

    def test_session_runs_shell_and_argv_commands_with_the_result_shape(self) -> None:
        with fake_toolchain(self.tools) as (repo, _):
            self.prepare_repo(repo)
            with self.runner.open_session(repo, validate_runtime_config(self.valid_configs[0])) as session:
                self.assertIsInstance(session, EnvSession)
                self.assertEqual(session.runner_id, self.runner_id)
                for command in ("echo ok", ["echo", "ok"]):
                    result = session.run(command, cwd=repo, timeout=60)
                    self.assertIsInstance(result, EnvCommandResult)
                    self.assertEqual(tuple(result.to_dict()), RESULT_KEYS)
                    self.assertEqual(result.to_dict()["command"], command)
                    self.assertTrue(result.ok, result)

    def test_session_rejects_empty_or_nul_commands(self) -> None:
        with fake_toolchain(self.tools) as (repo, _):
            self.prepare_repo(repo)
            with self.runner.open_session(repo, validate_runtime_config(self.valid_configs[0])) as session:
                for command in ("", "  ", [], ["echo", "a\0b"], "echo \0", b"echo", ("echo", 1)):
                    with self.subTest(command=command), self.assertRaises(ValueError):
                        session.run(command, cwd=repo, timeout=5)
