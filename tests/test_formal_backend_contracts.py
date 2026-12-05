"""Formal Backend conformance suite: the shared `tests/contracts/formal_contract.py` contract self-tested against an
in-test fake backend (and shown to catch a backend that leaks its temp dir), plus the fail-closed rules of
`registries.validate_formal_config`. Built-in backends join as further `FormalContractTests` subclasses."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Mapping
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests.contracts.formal_contract import FormalContractTests

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio import registries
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


if __name__ == "__main__":
    unittest.main()
