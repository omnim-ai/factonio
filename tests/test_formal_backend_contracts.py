"""Formal Backend conformance suite: the shared `tests/contracts/formal_contract.py` contract self-tested against an
in-test fake backend (and shown to catch a backend that leaks its temp dir), plus the fail-closed rules of
`registries.validate_formal_config`; the built-in ``quint`` backend runs the contract against a fake
`git_cli.run_process_captured` spawn seam (real Quint runs live in `tests/test_formal_verification.py`)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator, Mapping
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests.contracts.formal_contract import FormalContractTests

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio import formal_verification, registries
from factonio.adapters.formal import quint
from factonio.adapters.formal.quint import REPLAY_MODULE, QuintFormalBackend
from factonio.ports import (
    FormalBackendConfig, FormalBackendError, FormalStep, FormalVerifyRequest, FormalVerifyResult,
)
from factonio.registries import Registry, validate_formal_config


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
                             ("holdout/s1.md", "'[redacted]'")):
            with self.subTest(backend=given), self.assertRaises(ValueError) as err:
                validate_formal_config({"backend": given, **QUINT_RAW})
            self.assertEqual(str(err.exception), f"formal trace config backend must be one of quint; got {shown}")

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


if __name__ == "__main__":
    unittest.main()
