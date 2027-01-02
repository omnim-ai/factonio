"""Formal Backend conformance suite: the shared `tests/contracts/formal_contract.py` contract self-tested against an
in-test fake backend (and shown to catch a backend that leaks its temp dir), plus the fail-closed rules of
`registries.validate_formal_config`; the built-in ``quint`` backend runs the contract against a fake
`git_cli.run_process_captured` spawn seam (real Quint runs live in `tests/test_formal_verification.py`) and the opt-in
``tlc`` backend against a fake ``java`` executable (a real TLC smoke runs only with ``$FACTONIO_TLA2TOOLS_JAR`` set
and ``java`` on ``PATH``)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator, Mapping
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo, _write, harness_cli
from tests.contracts.formal_contract import FormalContractTests

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import formal as formal_verification
from factonio.foundation import registries
from factonio.adapters.formal import quint, tlc
from factonio.adapters.formal.quint import REPLAY_MODULE, QuintFormalBackend
from factonio.adapters.formal.tlc import TlcFormalBackend
from factonio.foundation.ports import (
    FormalBackendConfig, FormalBackendError, FormalStep, FormalVerifyRequest, FormalVerifyResult,
)
from factonio.foundation.registries import Registry, validate_formal_config


class FakeFormalBackend:
    """Config ``{"spec_path": "<x>.fk"}``; ``verify`` stages the sources in a temp dir and passes when the spec text
    says ``ok``; without ``FAKE_TOOL`` in the request env its tool is unrunnable."""

    id = "fake"
    engine = "fake-engine"
    spec_suffix = ".fk"

    def validate_config(self, raw: Mapping[str, Any]) -> FormalBackendConfig:
        spec = raw.get("spec_path") if isinstance(raw, Mapping) else None
        if set(raw or ()) != {"spec_path"} or not isinstance(spec, str) or not spec.endswith(self.spec_suffix):
            raise ValueError("fake trace config needs exactly a .fk spec_path")
        return FormalBackendConfig(self.id, {"spec_path": spec})

    def _checked(self, config: FormalBackendConfig) -> str:
        try:
            valid = config.backend == self.id and self.validate_config(config.options) == config
        except ValueError:
            valid = False
        if not valid:
            raise FormalBackendError("fake backend refuses a foreign or unvalidated config")
        return Path(config.options["spec_path"]).name

    def stage(self, request: FormalVerifyRequest, tmp: str) -> FormalStep:
        spec = self._checked(request.config)
        for name, text in request.sources.items():
            Path(tmp, name).write_text(text, encoding="utf-8")
        if "FAKE_TOOL" not in (request.env or {}):
            return FormalStep("check", 127, False, False, True, "", "fake tool not found")
        ok = Path(tmp, spec).read_text(encoding="utf-8") == "ok"
        return FormalStep("check", 0 if ok else 1, ok, False, False, "", "")

    def verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        with tempfile.TemporaryDirectory(prefix="factonio-fake-") as tmp:
            step = self.stage(request, tmp)
        checked = None if step.unrunnable else step.ok
        return FormalVerifyResult(step.ok, self.id, self.engine, (step,), checked, None, 0, 0,
                                  () if step.ok else ("check failed",), step.unrunnable)


class LeakyFormalBackend(FakeFormalBackend):
    """A defective backend: it never removes its temp dir."""

    def verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        step = self.stage(request, tempfile.mkdtemp(prefix="factonio-fake-"))
        return FormalVerifyResult(step.ok, self.id, self.engine, (step,), step.ok, None, 0, 0, (), step.unrunnable)


def install_backends(test: unittest.TestCase, *backends: Any) -> None:
    """Patch a fresh `registries.FORMAL_BACKEND_REGISTRY` holding only ``backends`` for the duration of ``test``."""
    registry: Registry[Any] = Registry("formal_backend")
    for backend in backends:
        registry.register(backend.id, backend)
    patcher = mock.patch.object(registries, "FORMAL_BACKEND_REGISTRY", registry)
    patcher.start()
    test.addCleanup(patcher.stop)


def fake_request(env: Mapping[str, str] | None) -> FormalVerifyRequest:
    config = validate_formal_config({"backend": "fake", "spec_path": "specs/m.fk"})
    return FormalVerifyRequest(config, {"m.fk": "ok", "lib.fk": "x"}, None, True, True, 30, env)


class TestFakeFormalBackendContract(FormalContractTests, unittest.TestCase):
    backend_id = "fake"
    valid_configs = ({"backend": "fake", "spec_path": "specs/m.fk"}, {"backend": "fake", "spec_path": "x.fk"})
    invalid_configs = ({"backend": "fake"}, {"backend": "fake", "spec_path": "m.qnt"}, {"spec_path": "m.fk"})

    def setUp(self) -> None:
        install_backends(self, FakeFormalBackend())

    def passing_request(self) -> FormalVerifyRequest:
        return fake_request({"FAKE_TOOL": "1"})

    def unrunnable_request(self) -> FormalVerifyRequest:
        return fake_request(None)


class TestFormalContractCatchesDefects(unittest.TestCase):
    def test_a_backend_leaking_its_temp_dir_fails_the_contract(self) -> None:
        class Defective(TestFakeFormalBackendContract):
            def setUp(self) -> None:
                install_backends(self, LeakyFormalBackend())

        for name in ("test_a_passing_run_reports_this_backend", "test_unrunnable_tooling_fails_closed"):
            result = unittest.TestResult()
            Defective(name).run(result)
            self.assertEqual(len(result.failures), 1, (name, result.errors))
            self.assertIn("verify must remove its temp dir", result.failures[0][1])


class _Liar(FakeFormalBackend):
    def __init__(self, backend_id: str, returned: Any) -> None:
        self.id = backend_id
        self.returned = returned
        self.seen: list[Any] = []

    def validate_config(self, raw: Mapping[str, Any]) -> Any:
        self.seen.append(raw)
        return self.returned


class TestValidateFormalConfig(unittest.TestCase):
    def test_the_backend_key_defaults_to_quint_and_is_popped_before_delegation(self) -> None:
        quint = _Liar("quint", FormalBackendConfig("quint", {"spec_path": "a.qnt"}))
        install_backends(self, quint, FakeFormalBackend())
        raw = {"spec_path": "a.qnt"}
        self.assertEqual(validate_formal_config(raw), FormalBackendConfig("quint", {"spec_path": "a.qnt"}))
        self.assertEqual(validate_formal_config({"backend": "quint", **raw}).backend, "quint")
        self.assertEqual(quint.seen, [raw, raw])
        self.assertEqual(validate_formal_config({"backend": "fake", "spec_path": "a.fk"}).options,
                         {"spec_path": "a.fk"})
        source = {"backend": "fake", "spec_path": "a.fk"}
        validate_formal_config(source)
        self.assertEqual(source, {"backend": "fake", "spec_path": "a.fk"})

    def test_invalid_configs_and_lying_backends_fail_closed(self) -> None:
        install_backends(self, FakeFormalBackend(), _Liar("liar", FormalBackendConfig("fake", {"spec_path": "a.fk"})),
                         _Liar("plain", {"backend": "plain"}))
        for raw in (None, [], "fake", ("backend", "fake"), {"spec_path": "a.fk"}, {"backend": None},
                    {"backend": 1}, {"backend": "FAKE"}, {"backend": "sarif"}, {"backend": "fake"}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_formal_config(raw)
        for backend_id in ("liar", "plain"):
            with self.subTest(backend=backend_id), self.assertRaisesRegex(ValueError, "for another backend"):
                validate_formal_config({"backend": backend_id})
        install_backends(self)
        with self.assertRaisesRegex(RuntimeError, "no formal_backend adapter is registered"):
            validate_formal_config({"backend": "fake", "spec_path": "a.fk"})


QUINT_RAW = {"schema_version": 1, "spec_path": "specs/counter.qnt", "module": "counter", "invariants": ["safe"],
             "stutter_action": "stutter", "state_vars": ["n"], "event_actions": {"init": [], "inc": []}}
QUINT_SPEC = "module counter { var n: int }"
QUINT_TRACE = "".join(json.dumps(r) + "\n" for r in ({"seq": 1, "event": "init", "state": {"n": 0}},
                                                      {"seq": 2, "event": "inc", "state": {"n": 1}}))


def _canonical(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {"backend": "quint", **formal_verification.validate_trace_config(dict(raw))}


class FakeQuint:
    """A stand-in for the backend's `git_cli.run_process_captured` spawn seam: records every spawn (argv, staged
    files, timeout, env) and answers per ``FAKE_QUINT`` in the child env: ``ok``, ``missing`` (exit 127), ``denied`` (exit 126), ``slow`` (timeout) or
    ``fail:<subcommand>`` (exit 1 on that Quint subcommand)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, command: Any, cwd: Any, timeout: Any, env: Any = None, **_: Any) -> dict[str, Any]:
        sub = command[3]
        self.calls.append({"command": command, "cwd": Path(cwd).name, "timeout": timeout, "env": env, "sub": sub,
                           "files": {p.name: p.read_text(encoding="utf-8") for p in Path(cwd).iterdir()}})
        mode = (env or {}).get("FAKE_QUINT", "missing")
        if mode == "slow":
            return {"exit_code": None, "timed_out": True, "stdout": "partial", "stderr": ""}
        code = {"ok": 0, "missing": 127, "denied": 126}.get(mode, 1 if mode == f"fail:{sub}" else 0)
        return {"exit_code": code, "timed_out": False, "stdout": f"{sub} out", "stderr": f"{sub} err"}


def quint_request(mode: str, *, trace: Any = QUINT_TRACE, model_check: bool = True, syntax_check: bool = True,
                  sources: Any = None) -> FormalVerifyRequest:
    config = validate_formal_config(dict(QUINT_RAW))
    return FormalVerifyRequest(config, {"counter.qnt": QUINT_SPEC, "lib.qnt": "module lib {}"}
                               if sources is None else sources, trace, model_check, syntax_check, 5,
                               {"FAKE_QUINT": mode})


class TestQuintFormalBackendContract(FormalContractTests, unittest.TestCase):
    backend_id = "quint"
    valid_configs = (_canonical(QUINT_RAW), _canonical({**QUINT_RAW, "set_vars": ["n"], "max_samples": 3,
                                                        "max_steps": 2, "seed": 0}))
    invalid_configs = ({"backend": "quint"}, {**QUINT_RAW, "spec_path": "specs/counter.tla"},
                       {**QUINT_RAW, "module": "bad-module"}, {**QUINT_RAW, "invariants": []},
                       {**QUINT_RAW, "schema_version": 2}, {**QUINT_RAW, "max_steps": 0})

    def setUp(self) -> None:
        self.fake = FakeQuint()

    def toolchain(self) -> contextlib.AbstractContextManager[Any]:
        return mock.patch.object(quint, "run_process_captured", self.fake)

    def passing_request(self) -> FormalVerifyRequest:
        return quint_request("ok")

    def unrunnable_request(self) -> FormalVerifyRequest:
        return quint_request("missing")


class TestQuintFormalBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeQuint()

    @contextlib.contextmanager
    def _sandbox(self) -> Iterator[Path]:
        with tempfile.TemporaryDirectory(prefix="factonio-quint-test-") as tmp, \
                mock.patch.object(tempfile, "tempdir", tmp), mock.patch.object(quint, "run_process_captured", self.fake):
            yield Path(tmp)
            self.assertEqual(os.listdir(tmp), [], "the factonio-quint-* temp dir is removed")

    def _verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        with self._sandbox():
            return registries.FORMAL_BACKEND_REGISTRY.get("quint").verify(request)

    def test_quint_is_the_registered_default_backend(self) -> None:
        backend = registries.FORMAL_BACKEND_REGISTRY.get(registries.DEFAULT_FORMAL_BACKEND)
        self.assertIsInstance(backend, QuintFormalBackend)
        self.assertEqual((backend.id, backend.engine, backend.spec_suffix), ("quint", "typescript", ".qnt"))
        self.assertEqual(validate_formal_config(dict(QUINT_RAW)), validate_formal_config({"backend": "quint",
                                                                                          **QUINT_RAW}))
        for given, shown in (("apalache", "'apalache'"), ("QUINT", "'QUINT'"), (1, "1"), ("", "''"),
                             ("holdout/s1.md", "'[withheld: barrier]'")):
            with self.subTest(backend=given), self.assertRaises(ValueError) as err:
                validate_formal_config({"backend": given, **QUINT_RAW})
            self.assertEqual(str(err.exception), f"formal trace config backend must be one of quint, tlc; got {shown}")

    def test_steps_spawn_pinned_argv_lists_in_a_staged_temp_dir(self) -> None:
        result = self._verify(quint_request("ok"))
        self.assertEqual((result.ok, result.model_check_ok, result.trace_ok, result.trace_count, result.record_count),
                         (True, True, True, 1, 2))
        self.assertEqual([s.name for s in result.steps], ["parse", "typecheck", "run", "test"])
        self.assertEqual([c["command"] for c in self.fake.calls], [
            formal_verification.quint_argv("parse", "counter.qnt"),
            formal_verification.quint_argv("typecheck", "counter.qnt"),
            formal_verification.quint_argv("run", "counter.qnt", invariants=["safe"], max_samples=500, max_steps=8,
                                           seed=42),
            formal_verification.quint_argv("test", REPLAY_MODULE)])
        replay = formal_verification.generate_quint_trace_replay(
            formal_verification.parse_and_validate_trace(QUINT_TRACE), formal_verification.validate_trace_config(
                dict(QUINT_RAW)))
        sources = {"counter.qnt": QUINT_SPEC, "lib.qnt": "module lib {}"}
        for call in self.fake.calls:
            self.assertTrue(call["cwd"].startswith("factonio-quint-"), call)
            self.assertEqual((call["timeout"], dict(call["env"])), (5, {"FAKE_QUINT": "ok"}))
            self.assertEqual(call["files"], {**sources, REPLAY_MODULE: replay} if call["sub"] == "test" else sources)
        self.assertEqual(result.steps[0], FormalStep("parse", 0, True, False, False, "parse out", "parse err"))

    def test_requested_checks_select_the_steps(self) -> None:
        replay_only = self._verify(quint_request("ok", model_check=False, syntax_check=False))
        self.assertEqual(([s.name for s in replay_only.steps], replay_only.model_check_ok), (["test"], None))
        no_trace = self._verify(quint_request("ok", trace=None, model_check=False))
        self.assertEqual(([s.name for s in no_trace.steps], no_trace.trace_ok, no_trace.ok),
                         (["parse", "typecheck"], None, True))
        self.assertNotIn(REPLAY_MODULE, self.fake.calls[-1]["files"])

    def test_invalid_traces_fail_only_after_the_requested_steps_and_never_spawn_test(self) -> None:
        bad = {"out of order": '{"seq": 2, "event": "init", "state": {"n": 0}}\n', "empty": "",
               "unknown event": QUINT_TRACE.replace('"inc"', '"dec"'), "unknown state": QUINT_TRACE.replace('"n"', '"m"')}
        for why, trace in bad.items():
            with self.subTest(why=why):
                self.fake.calls.clear()
                result = self._verify(quint_request("ok", trace=trace))
                self.assertEqual([s.name for s in result.steps], ["parse", "typecheck", "run"])
                self.assertEqual((result.ok, result.unrunnable, result.trace_ok, result.model_check_ok),
                                 (False, False, False, True), result)
                self.assertEqual(len(result.errors), 1)
                self.assertTrue(result.errors[0].startswith("invalid trace: "), result.errors)
                self.assertEqual([c["sub"] for c in self.fake.calls], ["parse", "typecheck", "run"])
                self.fake.calls.clear()
                replay_only = self._verify(quint_request("ok", trace=trace, model_check=False, syntax_check=False))
                self.assertEqual((replay_only.ok, replay_only.steps, replay_only.trace_ok), (False, (), False))
                self.assertEqual(self.fake.calls, [])
        self.fake.calls.clear()
        missing = self._verify(quint_request("ok", sources={"lib.qnt": "module lib {}"}))
        self.assertEqual((missing.ok, missing.steps, missing.trace_ok), (False, (), None))
        self.assertIn("counter.qnt", missing.errors[0])
        self.assertEqual(self.fake.calls, [])

    def test_an_unrunnable_step_takes_precedence_over_an_invalid_trace(self) -> None:
        for mode in ("missing", "slow", "fail:parse"):
            with self.subTest(mode=mode):
                result = self._verify(quint_request(mode, trace=""))
                self.assertEqual(([s.name for s in result.steps], result.trace_ok, result.trace_count),
                                 (["parse"], None, 0))
                self.assertEqual(result.unrunnable, mode != "fail:parse")
                self.assertTrue(result.errors[0].startswith("quint parse failed"), result.errors)

    def test_a_failed_step_stops_the_run_and_is_a_violation(self) -> None:
        for sub, checks in (("parse", (None, None)), ("run", (False, None)), ("test", (True, False))):
            with self.subTest(sub=sub):
                self.fake.calls.clear()
                result = self._verify(quint_request(f"fail:{sub}"))
                self.assertEqual([c["sub"] for c in self.fake.calls][-1], sub)
                self.assertEqual((result.ok, result.unrunnable, (result.model_check_ok, result.trace_ok)),
                                 (False, False, checks))
                self.assertEqual(result.errors, (f"quint {sub} failed (exit 1): {sub} out{sub} err",))

    def test_missing_tools_and_timeouts_are_unrunnable(self) -> None:
        missing = self._verify(quint_request("missing"))
        self.assertEqual((missing.ok, missing.unrunnable, len(missing.steps)), (False, True, 1))
        self.assertEqual((missing.steps[0].exit_code, missing.steps[0].unrunnable, missing.steps[0].timed_out),
                         (127, True, False))
        slow = self._verify(quint_request("slow"))
        self.assertEqual((slow.ok, slow.unrunnable, slow.steps[0].timed_out, slow.steps[0].exit_code),
                         (False, True, True, None))
        self.assertEqual(slow.errors, ("quint parse failed (exit None): timed out after 5s",))
        denied = self._verify(quint_request("denied"))
        self.assertEqual((denied.unrunnable, denied.steps[0].exit_code, denied.steps[0].unrunnable), (True, 126, True))

    def test_validate_config_rejects_a_repeated_backend_and_non_mappings(self) -> None:
        backend = QuintFormalBackend()
        raws: tuple[Any, ...] = ({**QUINT_RAW, "backend": "quint"}, None, [("module", "m")])
        for raw in raws:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                backend.validate_config(raw)
        self.assertEqual(backend.validate_config(QUINT_RAW).to_dict(), _canonical(QUINT_RAW))


TLC_RAW: dict[str, Any] = {"spec_path": "specs/Counter.tla", "module": "Counter", "invariants": ["Safe"],
                           "state_vars": ["n", "seen"], "set_vars": ["seen"],
                           "event_actions": {"init": [], "Inc": ["by"]}}
TLC_SPEC = """---- MODULE Counter ----
EXTENDS Naturals
VARIABLES n, seen
Init == n = 0 /\\ seen = {}
Inc(by) == n' = n + by /\\ seen' = seen \\cup {by}
Next == \\E b \\in 1..2 : Inc(b)
Safe == n >= 0
====
"""
TLC_SOURCES = {"Counter.tla": TLC_SPEC, "Lib.tla": "---- MODULE Lib ----\n====\n"}


def _jsonl(*records: Mapping[str, Any]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


TLC_TRACE = _jsonl({"seq": 1, "event": "init", "state": {"n": 0, "seen": []}},
                   {"seq": 2, "event": "Inc", "args": {"by": 2}, "state": {"n": 2, "seen": [2]}},
                   {"seq": 3, "event": "Inc", "args": {"by": 1}, "state": {"n": 3, "seen": [2, 1]}})
TLC_TWO_TRACES = TLC_TRACE + _jsonl({"seq": 1, "trace_id": "b", "event": "init", "state": {"n": 0}},
                                    {"seq": 2, "trace_id": "b", "event": "Inc", "args": {"by": 1},
                                     "state": {"n": 1}})

FAKE_JAVA = """#!{python}
import json, os, re, sys, time
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
step = "sany" if "tla2sany.SANY" in argv else "tlc" if "_ft_sim.cfg" in argv else "replay"
texts = {{n: open(n, encoding="utf-8").read() for n in sorted(os.listdir("."))}}
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"step": step, "argv": argv, "cwd": os.getcwd(), "files": texts,
                         "fake": os.environ.get("FAKE_PASSTHROUGH")}}) + "\\n")
with open(os.path.join(here, "behavior.json"), encoding="utf-8") as fh:
    spec = json.load(fh).get(step, "auto" if step == "replay" else 0)
if spec == "sleep":
    time.sleep(30)
if spec == "auto":
    n = len(re.findall(r"i = [0-9]+ ->", texts[argv[-1]]))
    spec = {{"exit": 0, "stdout": f"{{n}} states generated, {{n}} distinct states found, 0 states left on queue."}}
if isinstance(spec, int):
    spec = {{"exit": spec}}
sys.stdout.write(spec.get("stdout", step + " out"))
sys.stderr.write(spec.get("stderr", ""))
sys.exit(spec["exit"])
"""


class FakeJava:
    """A real ``java`` executable in its own ``bin`` dir: it logs every call (step, argv, cwd, staged file texts) to
    ``calls.jsonl`` and answers per ``behavior.json`` (step -> exit code, ``{"exit", "stdout"}``, ``"sleep"`` or
    ``"auto"``: a replay printing one distinct state per record of its replay module)."""

    def __init__(self, root: Path) -> None:
        self.bin = root / "bin"
        self.bin.mkdir()
        self.java = self.bin / "java"
        self.java.write_text(FAKE_JAVA.format(python=sys.executable), encoding="utf-8")
        self.java.chmod(0o755)
        self.jar = root / "tla2tools.jar"
        self.jar.write_bytes(b"PK")
        self.behave()

    def behave(self, **steps: Any) -> None:
        (self.bin / "behavior.json").write_text(json.dumps(steps), encoding="utf-8")
        (self.bin / "calls.jsonl").write_text("", encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        text = (self.bin / "calls.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def env(self, **extra: str) -> dict[str, str]:
        return {"PATH": str(self.bin), "FACTONIO_TLA2TOOLS_JAR": str(self.jar), **extra}


def _fake_java(test: unittest.TestCase) -> FakeJava:
    root = tempfile.TemporaryDirectory(prefix="factonio-fake-java-")
    test.addCleanup(root.cleanup)
    return FakeJava(Path(root.name))


def tlc_request(env: Mapping[str, str] | None, *, trace: Any = TLC_TRACE, model_check: bool = True,
                syntax_check: bool = True, sources: Any = None, timeout: float = 30,
                raw: Mapping[str, Any] = TLC_RAW) -> FormalVerifyRequest:
    config = validate_formal_config({"backend": "tlc", **raw})
    return FormalVerifyRequest(config, TLC_SOURCES if sources is None else sources, trace, model_check,
                               syntax_check, timeout, env)


class TestTlcFormalBackendContract(FormalContractTests, unittest.TestCase):
    backend_id = "tlc"
    valid_configs = ({"backend": "tlc", **tlc.validate_tlc_config(TLC_RAW)},
                     {"backend": "tlc", **tlc.validate_tlc_config({**TLC_RAW, "init": "Start", "next": "Step",
                                                                   "max_samples": 3, "max_steps": 2, "seed": 0})})
    invalid_configs = ({"backend": "tlc"}, {**TLC_RAW, "backend": "tlc", "stutter_action": "stutter"},
                       {**TLC_RAW, "backend": "tlc", "spec_path": "specs/Other.tla"},
                       {**TLC_RAW, "backend": "tlc", "spec_path": "specs/Counter.qnt"},
                       {**TLC_RAW, "backend": "tlc", "module": "MODULE"})

    def setUp(self) -> None:
        self.fake = _fake_java(self)

    def passing_request(self) -> FormalVerifyRequest:
        return tlc_request(self.fake.env())

    def unrunnable_request(self) -> FormalVerifyRequest:
        return tlc_request({"PATH": str(self.fake.bin)})


class TestTlcConfigAndGeneration(unittest.TestCase):
    def test_the_registry_holds_quint_and_tlc(self) -> None:
        self.assertEqual(registries.FORMAL_BACKEND_REGISTRY.ids(), ("quint", "tlc"))
        backend = registries.FORMAL_BACKEND_REGISTRY.get("tlc")
        self.assertIsInstance(backend, TlcFormalBackend)
        self.assertEqual((backend.id, backend.engine, backend.spec_suffix), ("tlc", "tlc", ".tla"))

    def test_config_defaults_and_canonical_options(self) -> None:
        config = validate_formal_config({"backend": "tlc", **TLC_RAW}).to_dict()
        self.assertEqual(config, {"backend": "tlc", "schema_version": 1, "spec_path": "specs/Counter.tla",
                                  "module": "Counter", "init": "Init", "next": "Next", "invariants": ["Safe"],
                                  "state_vars": ["n", "seen"], "set_vars": ["seen"],
                                  "event_actions": {"init": [], "Inc": ["by"]}, "max_samples": 500,
                                  "max_steps": 8, "seed": 42})
        self.assertEqual(tlc.validate_tlc_config({**TLC_RAW, "spec_path": "Counter.tla", "set_vars": []})["set_vars"],
                         [])
        self.assertEqual(tlc.validate_tlc_config({**TLC_RAW, "spec_path": ".factonio/formal/Counter.tla"})
                         ["spec_path"], ".factonio/formal/Counter.tla")

    def test_invalid_configs_are_rejected(self) -> None:
        bad: dict[str, Any] = {
            "stutter_action": {"stutter_action": "Stutter"}, "unknown key": {"extra": 1},
            "repeated backend": {"backend": "tlc"}, "schema_version": {"schema_version": 2},
            "stem != module": {"spec_path": "specs/counter.tla"}, "qnt spec": {"spec_path": "specs/Counter.qnt"},
            "absolute spec": {"spec_path": "/specs/Counter.tla"}, "dotdot": {"spec_path": "../Counter.tla"},
            "glob": {"spec_path": "s*/Counter.tla"}, "space": {"spec_path": "my specs/Counter.tla"},
            "backslash": {"spec_path": "specs\\Counter.tla"}, "empty segment": {"spec_path": "specs//Counter.tla"},
            "reserved module": {"module": "MODULE", "spec_path": "MODULE.tla"},
            "invalid module": {"module": "Counter-1", "spec_path": "Counter-1.tla"},
            "digit-only": {"module": "123", "spec_path": "123.tla"},
            "null init": {"init": None}, "null next": {"next": None}, "reserved init": {"init": "ReplayInit"},
            "fairness next": {"next": "WF_vars"}, "reserved invariant": {"invariants": ["TRUE"]},
            "empty invariants": {"invariants": []}, "duplicate invariants": {"invariants": ["Safe", "Safe"]},
            "internal state var": {"state_vars": ["_ft_k"]}, "Match state var": {"state_vars": ["n", "Match"]},
            "empty state vars": {"state_vars": []}, "unhashable state var": {"state_vars": [{"n": 1}]},
            "null set vars": {"set_vars": None}, "set var not a state var": {"set_vars": ["m"]},
            "event map": {"event_actions": ["init"]}, "no init": {"event_actions": {"Inc": ["by"]}},
            "init args": {"event_actions": {"init": ["x"], "Inc": []}},
            "reserved action": {"event_actions": {"init": [], "UNCHANGED": []}},
            "{action, args}": {"event_actions": {"init": [], "Inc": {"action": "Inc", "args": ["by"]}}},
            "bad arg": {"event_actions": {"init": [], "Inc": ["by-1"]}},
            "duplicate arg": {"event_actions": {"init": [], "Inc": ["by", "by"]}},
            "bool samples": {"max_samples": True}, "zero steps": {"max_steps": 0}, "null seed": {"seed": None},
            "negative seed": {"seed": -1}, "float samples": {"max_samples": 2.0},
            "unknown mode": {"mode": "bfs"}, "mode case": {"mode": "Check"}, "null mode": {"mode": None},
            "list mode": {"mode": ["check"]}, "null specification": {"specification": None},
            "reserved specification": {"specification": "SPECIFICATION"},
            "fairness specification": {"specification": "WF_vars"}, "bad specification": {"specification": "S-1"},
            "properties by default": {"properties": ["Live"]},
            "simulated properties": {"mode": "simulate", "properties": ["Live"]},
            "empty properties": {"mode": "check", "properties": []},
            "duplicate properties": {"mode": "check", "properties": ["Live", "Live"]},
            "reserved property": {"mode": "check", "properties": ["TRUE"]},
            "string properties": {"mode": "check", "properties": "Live"},
            "int deadlock": {"check_deadlock": 0}, "one deadlock": {"check_deadlock": 1},
            "string deadlock": {"check_deadlock": "false"}, "null deadlock": {"check_deadlock": None},
        }
        for why, over in bad.items():
            with self.subTest(why=why), self.assertRaises(ValueError):
                tlc.validate_tlc_config({**TLC_RAW, **over})
        for missing in ("spec_path", "module", "invariants", "state_vars", "event_actions"):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                tlc.validate_tlc_config({k: v for k, v in TLC_RAW.items() if k != missing})
        for raw in (None, [], "Counter"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                TlcFormalBackend().validate_config(raw)

    def test_model_check_options_default_to_the_legacy_canonical_config(self) -> None:
        legacy = tlc.validate_tlc_config(TLC_RAW)
        defaulted = tlc.validate_tlc_config({**TLC_RAW, "mode": "simulate", "check_deadlock": True})
        self.assertEqual(json.dumps(defaulted), json.dumps(legacy))
        self.assertFalse({"mode", "specification", "properties", "check_deadlock"} & set(legacy))
        full = tlc.validate_tlc_config({**TLC_RAW, "mode": "check", "specification": "Spec",
                                        "properties": ["Live", "Done"], "check_deadlock": False})
        self.assertEqual(full, {**legacy, "mode": "check", "specification": "Spec", "properties": ["Live", "Done"],
                                "check_deadlock": False})
        for over in ({"mode": "check"}, {"specification": "Spec"}, {"check_deadlock": False}):
            with self.subTest(over=over):
                self.assertEqual(tlc.validate_tlc_config({**TLC_RAW, **over}), {**legacy, **over})
        with self.assertRaisesRegex(ValueError, 'properties .* need mode "check"'):
            tlc.validate_tlc_config({**TLC_RAW, "properties": ["Live"]})
        backend = TlcFormalBackend()
        config = backend.validate_config({**TLC_RAW, "mode": "check", "properties": ["Live"]})
        self.assertEqual(backend.validate_config({k: v for k, v in config.to_dict().items() if k != "backend"}),
                         config)

    def test_model_cfg_uses_specification_properties_and_deadlock_only_for_the_model_check(self) -> None:
        legacy = tlc.validate_tlc_config({**TLC_RAW, "invariants": ["Safe", "Typed"]})
        self.assertEqual(tlc.tlc_model_cfg(legacy), tlc.tla_cfg("Init", "Next", ["Safe", "Typed"]))
        self.assertEqual(tlc.tlc_model_cfg({**legacy, "specification": "Spec"}),
                         "SPECIFICATION Spec\nINVARIANT Safe\nINVARIANT Typed\n")
        full = {**legacy, "init": "Start", "mode": "check", "specification": "Spec", "properties": ["Live", "Done"],
                "check_deadlock": False}
        self.assertEqual(tlc.tlc_model_cfg(full), "SPECIFICATION Spec\nINVARIANT Safe\nINVARIANT Typed\n"
                                                  "PROPERTY Live\nPROPERTY Done\nCHECK_DEADLOCK FALSE\n")
        self.assertEqual(tlc.tlc_model_cfg({**legacy, "mode": "check", "properties": ["Live"]}),
                         "INIT Init\nNEXT Next\nINVARIANT Safe\nINVARIANT Typed\nPROPERTY Live\n")
        self.assertEqual(tlc.tlc_model_cfg({**legacy, "check_deadlock": False}),
                         "INIT Init\nNEXT Next\nINVARIANT Safe\nINVARIANT Typed\nCHECK_DEADLOCK FALSE\n")
        files, _, _ = tlc.tlc_replay_files(TLC_TWO_TRACES, full)
        for name in ("_ft_replay_1.cfg", "_ft_replay_2.cfg"):
            self.assertEqual(files[name], "INIT ReplayInit\nNEXT ReplayNext\nINVARIANT Safe\nINVARIANT Typed\n")
        self.assertIn("ReplayInit == Start /\\ _ft_k = 1", files["_ft_replay_1.tla"])

    def test_tla_identifiers(self) -> None:
        for ok in ("Init", "x", "x_1", "_x", "1x", "Safe2", "a" * 64):
            self.assertTrue(tlc.is_tla_identifier(ok), ok)
        for bad in ("", "1", "_", "a" * 65, "x-y", "x y", "é", "TRUE", "EXTENDS", "INVARIANT", "WF_x", "SF_x",
                    "_ft_k", "_ft_trace", "Match", "ReplayInit", "ReplayNext", None, 1):
            self.assertFalse(tlc.is_tla_identifier(bad), bad)

    def test_tla_literals(self) -> None:
        cases: tuple[tuple[Any, bool, str], ...] = (
            (True, False, "TRUE"), (False, False, "FALSE"), (0, False, "0"), (-7, False, "-7"),
            (2 ** 31 - 1, False, "2147483647"), ("a b:c", False, '"a b:c"'), ("", False, '""'),
            ([1, [True, "x"]], False, '<<1, <<TRUE, "x">>>>'), ([], False, "<<>>"),
            ([3, 1, 3], True, "{1, 3}"), (["b", "a"], True, '{"a", "b"}'), ([], True, "{}"),
            ([True, False], True, "{FALSE, TRUE}"))
        for value, is_set, want in cases:
            self.assertEqual(tlc.tla_literal(value, is_set=is_set), want, value)
        for value, is_set in ((1.5, False), (None, False), ({"a": 1}, False), ('a"b', False), ("a\\b", False),
                              ("a\nb", False), ("a\x7fb", False), ("é", False), (2 ** 31, False),
                              (-(2 ** 31) - 1, False), ([1.0], False), (1, True), ([1, "a"], True),
                              ([[1]], True), ([True, 1], True), ([None], True)):
            with self.subTest(value=value, is_set=is_set), self.assertRaises(ValueError):
                tlc.tla_literal(value, is_set=is_set)

    def test_replay_module_and_cfg_text(self) -> None:
        config = tlc.validate_tlc_config(TLC_RAW)
        files, records, counts = tlc.tlc_replay_files(TLC_TWO_TRACES, config)
        self.assertEqual((records, counts), ([3, 2], (2, 5)))
        self.assertEqual(sorted(files), ["_ft_replay_1.cfg", "_ft_replay_1.tla", "_ft_replay_2.cfg",
                                         "_ft_replay_2.tla"])
        self.assertEqual(files["_ft_replay_1.cfg"], "INIT ReplayInit\nNEXT ReplayNext\nINVARIANT Safe\n")
        self.assertEqual(files["_ft_replay_1.tla"], (
            "---- MODULE _ft_replay_1 ----\n\\* Generated by factonio (trace default, schema v1); do not edit.\n"
            "EXTENDS Counter, Integers, Sequences\n\nVARIABLE _ft_k\n\nMatch(i) ==\n"
            "    CASE i = 1 -> n = 0 /\\ seen = {}\n    [] i = 2 -> n = 2 /\\ seen = {2}\n"
            "    [] i = 3 -> n = 3 /\\ seen = {1, 2}\n    [] OTHER -> FALSE\n\n"
            "ReplayInit == Init /\\ _ft_k = 1 /\\ Match(1)\n\nReplayNext ==\n"
            "  \\/ /\\ _ft_k = 1\n     /\\ Inc(2)\n     /\\ _ft_k' = 2\n     /\\ Match(2)'\n"
            "  \\/ /\\ _ft_k = 2\n     /\\ Inc(1)\n     /\\ _ft_k' = 3\n     /\\ Match(3)'\n"
            "  \\/ /\\ _ft_k = 3\n     /\\ UNCHANGED <<n, seen, _ft_k>>\n====\n"))
        self.assertIn("(trace b,", files["_ft_replay_2.tla"])
        self.assertIn("CASE i = 1 -> n = 0\n", files["_ft_replay_2.tla"])
        start = tlc.validate_tlc_config({**TLC_RAW, "init": "Start", "invariants": ["Safe", "Typed"],
                                         "event_actions": {"init": [], "Inc": ["by"], "Reset": []}})
        files, _, _ = tlc.tlc_replay_files(_jsonl({"seq": 1, "event": "init", "state": {}},
                                                  {"seq": 2, "event": "Reset", "state": {"n": 0}}), start)
        self.assertIn("CASE i = 1 -> TRUE\n", files["_ft_replay_1.tla"])
        self.assertIn("ReplayInit == Start /\\ _ft_k = 1", files["_ft_replay_1.tla"])
        self.assertIn("     /\\ Reset\n", files["_ft_replay_1.tla"])
        self.assertEqual(files["_ft_replay_1.cfg"], "INIT ReplayInit\nNEXT ReplayNext\nINVARIANT Safe\nINVARIANT Typed\n")
        self.assertEqual(tlc.tla_cfg("Init", "Next", ["A", "B"]), "INIT Init\nNEXT Next\nINVARIANT A\nINVARIANT B\n")

    def test_argv_builders_and_distinct_states(self) -> None:
        config = tlc.validate_tlc_config({**TLC_RAW, "max_samples": 9, "max_steps": 4, "seed": 7})
        base = ["java", "-cp", "/j.jar"]
        self.assertEqual(tlc.tlc_argv("/j.jar", "sany", "Counter.tla", config), [*base, "tla2sany.SANY",
                                                                                "Counter.tla"])
        self.assertEqual(tlc.tlc_argv("/j.jar", "tlc", "Counter.tla", config), [
            *base, "tlc2.TLC", "-workers", "1", "-cleanup", "-simulate", "num=9", "-depth", "4", "-seed", "7",
            "-config", "_ft_sim.cfg", "Counter.tla"])
        self.assertEqual(tlc.tlc_argv("/j.jar", "replay", "_ft_replay_2.tla", config), [
            *base, "tlc2.TLC", "-workers", "1", "-cleanup", "-config", "_ft_replay_2.cfg", "_ft_replay_2.tla"])
        check = tlc.validate_tlc_config({**TLC_RAW, "mode": "check", "max_samples": 9, "max_steps": 4, "seed": 7})
        self.assertEqual(tlc.tlc_argv("/j.jar", "tlc", "Counter.tla", check), [
            *base, "tlc2.TLC", "-workers", "1", "-cleanup", "-config", "_ft_sim.cfg", "Counter.tla"])
        self.assertEqual(tlc.tlc_argv("/j.jar", "replay", "_ft_replay_2.tla", check),
                         tlc.tlc_argv("/j.jar", "replay", "_ft_replay_2.tla", config))
        self.assertEqual(tlc.distinct_states("3 states generated, 3 distinct states found, 0 states left"), 3)
        self.assertEqual(tlc.distinct_states("x 1 distinct states found\n1,234 distinct states found."), 1234)
        self.assertIsNone(tlc.distinct_states("Model checking completed. No error has been found."))

    def test_invalid_traces_and_literals_raise(self) -> None:
        config = tlc.validate_tlc_config(TLC_RAW)
        init = {"seq": 1, "event": "init", "state": {"n": 0}}
        for why, trace in _invalid_tlc_traces(init).items():
            with self.subTest(why=why), self.assertRaises(ValueError):
                tlc.tlc_replay_files(trace, config)
        unvalidated = {"unknown state": [{**init, "args": {}, "state": {"m": 1}}],
                       "undeclared args": [{**init, "args": {}}, {"event": "Inc", "args": {"to": 1}, "state": {}}]}
        for why, records in unvalidated.items():
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, "state_vars|declared"):
                tlc.tla_replay_module("_ft_replay_1", "t", records, config)

    def test_resolve_jar(self) -> None:
        with tempfile.TemporaryDirectory(prefix="factonio-jar-") as tmp:
            jar = Path(tmp) / "tla2tools.jar"
            jar.write_bytes(b"PK")
            link = Path(tmp) / "link.jar"
            link.symlink_to(jar)
            self.assertEqual(tlc.resolve_jar({"FACTONIO_TLA2TOOLS_JAR": str(jar)}), (str(jar), None))
            self.assertEqual(tlc.resolve_jar({"FACTONIO_TLA2TOOLS_JAR": str(link)})[0], str(link))
            for value in (None, "", "tla2tools.jar", "./x.jar", f"{jar}\0", str(Path(tmp) / "none.jar"), tmp):
                env = {} if value is None else {"FACTONIO_TLA2TOOLS_JAR": value}
                with self.subTest(value=value):
                    found, error = tlc.resolve_jar(env)
                    self.assertIsNone(found)
                    self.assertIn("FACTONIO_TLA2TOOLS_JAR", str(error))


def _invalid_tlc_traces(init: Mapping[str, Any]) -> dict[str, str]:
    def step(**over: Any) -> dict[str, Any]:
        return {"seq": 2, "event": "Inc", "args": {"by": 1}, "state": {"n": 1}, **over}

    return {
        "empty": "", "not json": "{\n", "out of order": _jsonl({**init, "seq": 2}),
        "unknown event": _jsonl(init, step(event="Dec")), "unknown state": _jsonl(init, step(state={"m": 1})),
        "missing args": _jsonl(init, step(args={})), "no init": _jsonl({**step(), "seq": 1}),
        "init twice": _jsonl(init, {**init, "seq": 2}),
        "float literal": _jsonl(init, step(state={"n": 1.5})), "null literal": _jsonl(init, step(state={"n": None})),
        "object literal": _jsonl(init, step(state={"n": {"a": 1}})),
        "quote literal": _jsonl(init, step(args={"by": 'a"b'})),
        "backslash literal": _jsonl(init, step(args={"by": "a\\b"})),
        "control literal": _jsonl(init, step(args={"by": "a\tb"})),
        "huge int": _jsonl(init, step(args={"by": 2 ** 40})),
        "set not a list": _jsonl({**init, "state": {"seen": 1}}),
        "mixed set": _jsonl({**init, "state": {"seen": [1, "a"]}}),
    }


class TestTlcFormalBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = _fake_java(self)

    @contextlib.contextmanager
    def _sandbox(self) -> Iterator[Path]:
        with tempfile.TemporaryDirectory(prefix="factonio-tlc-test-") as tmp, mock.patch.object(tempfile, "tempdir",
                                                                                                 tmp):
            yield Path(tmp)
            self.assertEqual(os.listdir(tmp), [], "the factonio-tlc-* temp dir is removed")

    def _verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        with self._sandbox():
            return registries.FORMAL_BACKEND_REGISTRY.get("tlc").verify(request)

    def test_a_passing_run_spawns_sany_tlc_and_one_replay_per_trace(self) -> None:
        result = self._verify(tlc_request(self.fake.env(FAKE_PASSTHROUGH="1"), trace=TLC_TWO_TRACES))
        self.assertEqual((result.ok, result.unrunnable, result.errors, result.model_check_ok, result.trace_ok,
                          result.trace_count, result.record_count), (True, False, (), True, True, 2, 5), result)
        self.assertEqual((result.backend, result.engine), ("tlc", "tlc"))
        self.assertEqual([s.name for s in result.steps], ["sany", "tlc", "replay", "replay"])
        self.assertEqual(result.steps[2].stdout, "3 states generated, 3 distinct states found, 0 states left on "
                                                 "queue.")
        calls, jar = self.fake.calls(), str(self.fake.jar)
        config = tlc.validate_tlc_config(TLC_RAW)
        self.assertEqual([c["argv"] for c in calls], [
            tlc.tlc_argv(jar, "sany", "Counter.tla", config)[1:], tlc.tlc_argv(jar, "tlc", "Counter.tla", config)[1:],
            tlc.tlc_argv(jar, "replay", "_ft_replay_1.tla", config)[1:],
            tlc.tlc_argv(jar, "replay", "_ft_replay_2.tla", config)[1:]])
        generated, _, _ = tlc.tlc_replay_files(TLC_TWO_TRACES, config)
        staged = {**TLC_SOURCES, **generated, "_ft_sim.cfg": "INIT Init\nNEXT Next\nINVARIANT Safe\n"}
        for call in calls:
            self.assertTrue(Path(call["cwd"]).name.startswith("factonio-tlc-"), call["cwd"])
            self.assertEqual((call["files"], call["fake"]), (staged, "1"))

    def test_exhaustive_check_is_judged_by_its_exit_code_alone(self) -> None:
        raw = {**TLC_RAW, "mode": "check", "specification": "Spec", "properties": ["Live"], "check_deadlock": False}
        config = tlc.validate_tlc_config(raw)
        result = self._verify(tlc_request(self.fake.env(), raw=raw))
        self.assertEqual((result.ok, [s.name for s in result.steps], result.model_check_ok, result.trace_ok),
                         (True, ["sany", "tlc", "replay"], True, True), result)
        calls, jar = self.fake.calls(), str(self.fake.jar)
        self.assertEqual(calls[1]["argv"], tlc.tlc_argv(jar, "tlc", "Counter.tla", config)[1:])
        self.assertFalse({"-simulate", "-depth", "-seed"} & set(calls[1]["argv"]))
        files = calls[1]["files"]
        self.assertEqual(files["_ft_sim.cfg"], "SPECIFICATION Spec\nINVARIANT Safe\nPROPERTY Live\nCHECK_DEADLOCK FALSE\n")
        self.assertEqual(files["_ft_replay_1.cfg"], "INIT ReplayInit\nNEXT ReplayNext\nINVARIANT Safe\n")
        for code in (11, 12, 13, 1):
            with self.subTest(code=code):
                self.fake.behave(tlc={"exit": code, "stdout": "Model checking completed. No error has been found."})
                failed = self._verify(tlc_request(self.fake.env(), raw=raw))
                self.assertEqual((failed.ok, failed.model_check_ok, [s.name for s in failed.steps]),
                                 (False, False, ["sany", "tlc"]), failed)
                self.assertTrue(failed.errors[0].startswith(f"tlc tlc failed (exit {code}): "), failed.errors)
        self.fake.behave(tlc={"exit": 0, "stdout": "Error: Temporal properties were violated."})
        self.assertTrue(self._verify(tlc_request(self.fake.env(), raw=raw, trace=None)).model_check_ok)

    def test_requested_checks_select_the_steps(self) -> None:
        replay_only = self._verify(tlc_request(self.fake.env(), model_check=False, syntax_check=False))
        self.assertEqual(([s.name for s in replay_only.steps], replay_only.model_check_ok, replay_only.ok),
                         (["replay"], None, True))
        self.assertNotIn("_ft_sim.cfg", self.fake.calls()[0]["files"])
        self.fake.behave()
        no_trace = self._verify(tlc_request(self.fake.env(), trace=None))
        self.assertEqual(([s.name for s in no_trace.steps], no_trace.trace_ok, no_trace.ok),
                         (["sany", "tlc"], None, True))
        self.assertEqual(sorted(self.fake.calls()[0]["files"]), ["Counter.tla", "Lib.tla", "_ft_sim.cfg"])

    def test_failed_steps_reject_and_stop_the_run(self) -> None:
        cases = {"sany parse error": ({"sany": 255}, ["sany"], (None, None)),
                 "simulation invariant": ({"tlc": 12}, ["sany", "tlc"], (False, None)),
                 "replay deadlock": ({"replay": 11}, ["sany", "tlc", "replay"], (True, False)),
                 "replay invariant": ({"replay": 12}, ["sany", "tlc", "replay"], (True, False)),
                 "replay other exit": ({"replay": 1}, ["sany", "tlc", "replay"], (True, False))}
        for why, (behavior, steps, checks) in cases.items():
            with self.subTest(why=why):
                self.fake.behave(**behavior)
                result = self._verify(tlc_request(self.fake.env(), trace=TLC_TWO_TRACES))
                self.assertEqual([s.name for s in result.steps], steps)
                self.assertEqual((result.ok, result.unrunnable, (result.model_check_ok, result.trace_ok)),
                                 (False, False, checks), result)
                self.assertEqual(len(result.errors), 1)
                code = next(iter(behavior.values()))
                self.assertTrue(result.errors[0].startswith(f"tlc {steps[-1]} failed (exit {code}): "), result.errors)
                self.assertEqual(len(self.fake.calls()), len(steps))

    def test_a_vacuous_replay_is_a_rejected_trace(self) -> None:
        for stdout in ("0 states generated, 0 distinct states found, 0 states left on queue.",
                       "2 states generated, 2 distinct states found, 0 states left on queue.",
                       "Model checking completed. No error has been found."):
            with self.subTest(stdout=stdout):
                self.fake.behave(replay={"exit": 0, "stdout": stdout})
                result = self._verify(tlc_request(self.fake.env(), trace=TLC_TWO_TRACES))
                self.assertEqual([s.name for s in result.steps], ["sany", "tlc", "replay"])
                self.assertEqual((result.ok, result.unrunnable, result.trace_ok, result.model_check_ok),
                                 (False, False, False, True))
                replay = result.steps[-1]
                self.assertEqual((replay.exit_code, replay.ok, replay.unrunnable), (0, False, False))
                self.assertIn("distinct states found", result.errors[0])
                self.assertIn("3 records", result.errors[0])
        self.fake.behave(replay={"exit": 0, "stdout": "3 distinct states found"})
        self.assertTrue(self._verify(tlc_request(self.fake.env())).ok)

    def test_invalid_traces_are_rejected_before_any_spawn_or_jar_check(self) -> None:
        init = {"seq": 1, "event": "init", "state": {"n": 0}}
        for why, trace in _invalid_tlc_traces(init).items():
            for env in (self.fake.env(), {"PATH": str(self.fake.bin)}):
                with self.subTest(why=why, jar="FACTONIO_TLA2TOOLS_JAR" in env):
                    result = self._verify(tlc_request(env, trace=trace))
                    self.assertEqual((result.ok, result.unrunnable, result.steps, result.trace_ok,
                                      result.model_check_ok), (False, False, (), False, None), result)
                    self.assertTrue(result.errors[0].startswith("invalid trace: "), result.errors)
        self.assertEqual(self.fake.calls(), [])

    def test_a_missing_spec_or_clashing_source_fails_without_spawning(self) -> None:
        missing = self._verify(tlc_request(self.fake.env(), sources={"Lib.tla": "x"}))
        self.assertEqual((missing.ok, missing.unrunnable, missing.steps, missing.trace_ok), (False, False, (), None))
        self.assertIn("Counter.tla", missing.errors[0])
        for name in ("_ft_replay_1.tla", "_ft_sim.cfg"):
            with self.subTest(name=name):
                clash = self._verify(tlc_request(self.fake.env(), sources={**TLC_SOURCES, name: "x"}))
                self.assertEqual((clash.ok, clash.unrunnable, clash.steps, clash.trace_count), (False, False, (), 1))
                self.assertIn(name, clash.errors[0])
        self.assertEqual(self.fake.calls(), [])

    def test_an_unusable_jar_is_unrunnable_without_spawning(self) -> None:
        jars: dict[str, Any] = {"unset": None, "empty": "", "relative": "tla2tools.jar",
                                "missing": str(self.fake.jar) + ".none", "directory": str(self.fake.bin)}
        for why, jar in jars.items():
            env = {"PATH": str(self.fake.bin)} if jar is None else self.fake.env(FACTONIO_TLA2TOOLS_JAR=jar)
            with self.subTest(why=why):
                result = self._verify(tlc_request(env))
                self.assertEqual((result.ok, result.unrunnable, result.steps, result.trace_ok, result.record_count),
                                 (False, True, (), None, 3), result)
                self.assertIn("$FACTONIO_TLA2TOOLS_JAR", result.errors[0])
        self.assertEqual(self.fake.calls(), [])

    def test_the_jar_falls_back_to_the_process_environment_only_without_a_request_env(self) -> None:
        with mock.patch.dict(os.environ, {"FACTONIO_TLA2TOOLS_JAR": str(self.fake.jar),
                                          "PATH": str(self.fake.bin)}):
            result = self._verify(tlc_request(None))
            self.assertEqual((result.ok, [s.name for s in result.steps]), (True, ["sany", "tlc", "replay"]), result)
            explicit = self._verify(tlc_request({"PATH": str(self.fake.bin)}))
        self.assertEqual((explicit.ok, explicit.unrunnable, explicit.steps), (False, True, ()))

    def test_a_missing_or_non_executable_java_and_a_timeout_are_unrunnable(self) -> None:
        empty = self.fake.bin.parent / "empty-bin"
        empty.mkdir()
        self.fake.java.chmod(0o644)
        denied = self._verify(tlc_request(self.fake.env()))
        self.fake.java.chmod(0o755)
        missing = self._verify(tlc_request(self.fake.env(PATH=str(empty))))
        for result, code in ((missing, 127), (denied, 126)):
            with self.subTest(code=code):
                self.assertEqual((result.ok, result.unrunnable, [s.name for s in result.steps]),
                                 (False, True, ["sany"]), result)
                self.assertEqual((result.steps[0].exit_code, result.steps[0].unrunnable), (code, True))
                self.assertTrue(result.errors[0].startswith(f"tlc sany failed (exit {code})"), result.errors)
        self.fake.behave(replay="sleep")
        slow = self._verify(tlc_request(self.fake.env(), timeout=1))
        self.assertEqual((slow.ok, slow.unrunnable, [s.name for s in slow.steps], slow.trace_ok),
                         (False, True, ["sany", "tlc", "replay"], False))
        self.assertEqual((slow.steps[-1].timed_out, slow.steps[-1].exit_code), (True, None))
        self.assertEqual(slow.errors, ("tlc replay failed (exit None): timed out",))


def _tlc_repo(root: Path, fake: FakeJava) -> Path:
    """A checkout with the TLC spec, a sibling module, a TLC trace config and passing / diverging traces."""
    repo = _make_repo(root)
    _write(repo, ".factonio/formal/Counter.tla", TLC_SPEC)
    _write(repo, ".factonio/formal/Lib.tla", TLC_SOURCES["Lib.tla"])
    _write(repo, ".factonio/formal/counter_tlc.json", json.dumps({
        "backend": "tlc", **TLC_RAW, "spec_path": ".factonio/formal/Counter.tla"}))
    _write(repo, "traces/real.jsonl", TLC_TRACE)
    _write(repo, "traces/bad.jsonl", TLC_TRACE.replace('"by": 1', '"by": 1.5'))
    _commit_all(repo, "tlc model")
    return repo


class TestTlcShells(unittest.TestCase):
    """`tools/formal_trace_check.py` and `harness verify-trace` run a ``backend: "tlc"`` config end to end against a
    fake ``java`` found on ``PATH`` with the jar from the process environment."""

    def setUp(self) -> None:
        self.fake = _fake_java(self)
        patcher = mock.patch.dict(os.environ, {"PATH": f"{self.fake.bin}{os.pathsep}{os.environ.get('PATH', '')}",
                                               "FACTONIO_TLA2TOOLS_JAR": str(self.fake.jar)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _tool(self, repo: Path, *argv: str) -> tuple[int, dict[str, Any]]:
        tool = _load_formal_tool()
        cwd = os.getcwd()
        os.chdir(repo)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = tool.main(["--config", ".factonio/formal/counter_tlc.json", "--json", *argv])
        finally:
            os.chdir(cwd)
        return code, json.loads(out.getvalue())

    def test_formal_trace_check_maps_tlc_results_onto_the_receipt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="factonio-tlc-cli-") as tmp:
            repo = _tlc_repo(Path(tmp), self.fake)
            before = _git(repo, "status", "--porcelain")
            code, receipt = self._tool(repo, "--trace", "traces/real.jsonl")
            self.assertEqual((code, receipt["ok"], receipt["backend"], receipt["formal_backend"], receipt["module"]),
                             (0, True, "tlc", "tlc", "Counter"), receipt)
            self.assertEqual(receipt["steps"], [{"name": n, "exit_code": 0, "ok": True}
                                                for n in ("sany", "tlc", "replay")])
            self.assertEqual(receipt["model_check"], {"ran": True, "ok": True, "exit_code": 0, "invariants": ["Safe"]})
            self.assertEqual({k: receipt["trace_validation"][k] for k in ("ran", "ok", "exit_code", "trace_count",
                                                                         "record_count")},
                             {"ran": True, "ok": True, "exit_code": 0, "trace_count": 1, "record_count": 3})
            self.assertEqual(sorted(self.fake.calls()[0]["files"]), ["Counter.tla", "Lib.tla", "_ft_replay_1.cfg",
                                                                     "_ft_replay_1.tla", "_ft_sim.cfg"])
            self.fake.behave(replay=11)
            code, receipt = self._tool(repo, "--trace", "traces/real.jsonl")
            self.assertEqual((code, receipt["ok"], receipt["trace_validation"]["exit_code"]), (1, False, 11))
            self.fake.behave(tlc=12)
            code, receipt = self._tool(repo, "--trace", "traces/real.jsonl")
            self.assertEqual((code, receipt["model_check"]["ok"], receipt["model_check"]["exit_code"]),
                             (1, False, 12))
            self.fake.behave()
            code, receipt = self._tool(repo, "--trace", "traces/bad.jsonl", "--skip-model-check")
            self.assertEqual((code, receipt["steps"], receipt["trace_validation"]["ok"]), (1, [], False))
            self.assertTrue(receipt["errors"][0].startswith("invalid trace traces/bad.jsonl: "), receipt["errors"])
            self.assertEqual(self.fake.calls(), [])
            with mock.patch.dict(os.environ, {"FACTONIO_TLA2TOOLS_JAR": "relative.jar"}):
                code, receipt = self._tool(repo, "--trace", "traces/real.jsonl")
            self.assertEqual((code, receipt["ok"], receipt["steps"]), (2, False, []))
            self.fake.behave(replay="sleep")
            code, receipt = self._tool(repo, "--trace", "traces/real.jsonl", "--timeout", "1")
            self.assertEqual((code, receipt["steps"][-1]), (2, {"name": "replay", "exit_code": None, "ok": False}))
            self.assertEqual(_git(repo, "status", "--porcelain"), before)

    def test_harness_verify_trace_replays_tlc_traces(self) -> None:
        from factonio.harness import verify_formal_trace

        with isolated_hermes_home() as home:
            os.environ["PATH"] = f"{self.fake.bin}{os.pathsep}{os.environ['PATH']}"
            repo = _tlc_repo(home, self.fake)
            cfg = ".factonio/formal/counter_tlc.json"
            ok = verify_formal_trace(str(repo), config_path=cfg, trace_path="traces/real.jsonl")
            self.assertEqual({k: ok[k] for k in ("ok", "backend", "formal_backend", "exit_code", "trace_count",
                                                 "record_count", "unrunnable", "errors")},
                             {"ok": True, "backend": "tlc", "formal_backend": "tlc", "exit_code": 0, "trace_count": 1,
                              "record_count": 3, "unrunnable": False, "errors": []}, ok)
            self.assertEqual([c["step"] for c in self.fake.calls()], ["replay"])
            code, out, _ = harness_cli()("harness", "verify-trace", str(repo), "--config", cfg, "--trace",
                                         "traces/real.jsonl", "--json")
            self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["formal_backend"]), (0, True, "tlc"))
            self.fake.behave(replay={"exit": 0, "stdout": "0 distinct states found"})
            vacuous = verify_formal_trace(str(repo), config_path=cfg, trace_path="traces/real.jsonl")
            self.assertEqual((vacuous["ok"], vacuous["unrunnable"], vacuous["exit_code"]), (False, False, 0))
            self.assertEqual(vacuous["errors"], ["tlc replay rejected the trace (exit 0)"])
            code, out, _ = harness_cli()("harness", "verify-trace", str(repo), "--config", cfg, "--trace",
                                         "traces/real.jsonl")
            self.assertEqual(code, 1)
            self.assertIn("FAIL", out)
            self.fake.behave()
            bad = verify_formal_trace(str(repo), config_path=cfg, trace_path="traces/bad.jsonl")
            self.assertEqual((bad["ok"], bad["unrunnable"], bad["exit_code"]), (False, False, None))
            self.assertTrue(bad["errors"][0].startswith("invalid trace: "), bad["errors"])
            os.environ.pop("FACTONIO_TLA2TOOLS_JAR")
            no_jar = verify_formal_trace(str(repo), config_path=cfg, trace_path="traces/real.jsonl")
            self.assertEqual((no_jar["ok"], no_jar["unrunnable"], no_jar["exit_code"]), (False, True, None))
            self.assertIn("$FACTONIO_TLA2TOOLS_JAR", no_jar["errors"][0])
            self.assertEqual(self.fake.calls(), [])


def _load_formal_tool() -> Any:
    spec = importlib.util.spec_from_file_location("_formal_trace_check_tlc", PLUGIN_ROOT / "tools" /
                                                  "formal_trace_check.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REAL_JAR = os.environ.get("FACTONIO_TLA2TOOLS_JAR", "")
# A bounded Counter whose fair `Spec` always reaches `Done`; it deadlocks at n = 3.
TLC_BOUNDED_SPEC = TLC_SPEC.replace("Inc(by) == n' = n + by", "Inc(by) == n + by <= 3 /\\ n' = n + by").replace(
    "Safe ==", "Spec == Init /\\ [][Next]_<<n, seen>> /\\ WF_<<n, seen>>(Next)\nDone == <>(n >= 2)\n"
               "Never == <>(n > 5)\nSafe ==")


@unittest.skipUnless(REAL_JAR and shutil.which("java"), "opt-in: needs $FACTONIO_TLA2TOOLS_JAR and java on PATH")
class TestRealTlcSmoke(unittest.TestCase):
    def _verify(self, trace: str) -> FormalVerifyResult:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
               "FACTONIO_TLA2TOOLS_JAR": REAL_JAR}
        request = tlc_request(env, trace=trace, timeout=300, raw={**TLC_RAW, "max_samples": 50})
        return registries.FORMAL_BACKEND_REGISTRY.get("tlc").verify(request)

    def test_real_tlc_accepts_a_matching_trace_and_rejects_divergence_and_init_mismatch(self) -> None:
        ok = self._verify(TLC_TRACE)
        self.assertEqual((ok.ok, [s.name for s in ok.steps]), (True, ["sany", "tlc", "replay"]), ok)
        diverging = self._verify(TLC_TRACE.replace('"n": 3', '"n": 4'))
        self.assertEqual((diverging.ok, diverging.trace_ok, diverging.steps[-1].exit_code), (False, False, 11),
                         diverging)
        mismatch = self._verify(TLC_TRACE.replace('"n": 0', '"n": 9'))
        self.assertEqual((mismatch.ok, mismatch.trace_ok, mismatch.unrunnable), (False, False, False), mismatch)

    def _check(self, **over: Any) -> FormalVerifyResult:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
               "FACTONIO_TLA2TOOLS_JAR": REAL_JAR}
        raw = {**TLC_RAW, "mode": "check", "specification": "Spec", "properties": ["Done"], "check_deadlock": False,
               **over}
        request = tlc_request(env, timeout=300, raw={k: v for k, v in raw.items() if v is not None},
                              sources={"Counter.tla": TLC_BOUNDED_SPEC})
        return registries.FORMAL_BACKEND_REGISTRY.get("tlc").verify(request)

    def test_real_exhaustive_check_verifies_fair_liveness_and_opt_out_deadlock(self) -> None:
        ok = self._check()
        self.assertEqual((ok.ok, [s.name for s in ok.steps], ok.trace_ok), (True, ["sany", "tlc", "replay"], True), ok)
        for why, (over, code) in {"deadlock checked by default": ({"check_deadlock": None}, 11),
                                  "liveness needs the fair specification": ({"specification": None}, 13),
                                  "violated property": ({"properties": ["Never"]}, 13)}.items():
            with self.subTest(why=why):
                failed = self._check(**over)
                self.assertEqual((failed.ok, failed.model_check_ok, failed.unrunnable, failed.steps[-1].exit_code),
                                 (False, False, False, code), failed)


if __name__ == "__main__":
    unittest.main()
