"""Shared `ports.FormalBackend` conformance contract, self-tested by `tests/test_formal_backend_contracts.py` and run
against every built-in backend.

Mix `FormalContractTests` into a ``unittest.TestCase`` and set ``backend_id``, ``valid_configs`` (canonical
`ports.FormalBackendConfig.to_dict` objects, ``backend`` key included) and ``invalid_configs``; implement
``passing_request`` / ``unrunnable_request`` and, when the backend needs fake executables, ``toolchain``. The
backend is looked up in `registries.FORMAL_BACKEND_REGISTRY` at call time, so a self-test may patch in a fresh
registry. Every ``verify`` runs in a sandbox whose temp root and working directory must both stay empty.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import registries
from factonio.foundation.ports import (
    FormalBackend, FormalBackendConfig, FormalBackendError, FormalStep, FormalVerifyRequest, FormalVerifyResult,
)

SPEC_SUFFIX_RE = re.compile(r"\.[a-z0-9]+")


class FormalContractTests:
    backend_id: str
    valid_configs: tuple[dict[str, Any], ...]
    invalid_configs: tuple[Any, ...] = ()

    # Provided by unittest.TestCase.
    assertEqual: Any
    assertFalse: Any
    assertIsInstance: Any
    assertIsNot: Any
    assertRaises: Any
    assertRegex: Any
    assertTrue: Any
    subTest: Any

    def toolchain(self) -> contextlib.AbstractContextManager[Any]:
        """Fake or real tools ``verify`` needs, entered around every ``verify`` (none by default)."""
        return contextlib.nullcontext()

    def passing_request(self) -> FormalVerifyRequest:
        raise NotImplementedError

    def unrunnable_request(self) -> FormalVerifyRequest:
        raise NotImplementedError

    @property
    def backend(self) -> Any:
        return registries.FORMAL_BACKEND_REGISTRY.get(self.backend_id)

    @contextlib.contextmanager
    def sandbox(self) -> Iterator[None]:
        """Point the temp root and the working directory at fresh empty directories; both must stay empty."""
        with tempfile.TemporaryDirectory(prefix="factonio-formal-contract-") as base:
            tmp, checkout = Path(base) / "tmp", Path(base) / "checkout"
            tmp.mkdir()
            checkout.mkdir()
            cwd = os.getcwd()
            os.chdir(checkout)
            try:
                with mock.patch.object(tempfile, "tempdir", str(tmp)):
                    yield
            finally:
                os.chdir(cwd)
                leftovers = sorted(os.listdir(tmp)) + sorted(os.listdir(checkout))
                self.assertEqual(leftovers, [], "verify must remove its temp dir and never write the working directory")

    def verify(self, request: FormalVerifyRequest) -> Any:
        with self.toolchain(), self.sandbox():
            return self.backend.verify(request)

    def test_registered_once_and_conforms_to_the_port(self) -> None:
        self.assertIsInstance(self.backend, FormalBackend)
        self.assertEqual(self.backend.id, self.backend_id)
        self.assertEqual(registries.FORMAL_BACKEND_REGISTRY.ids().count(self.backend_id), 1)
        self.assertTrue(isinstance(self.backend.engine, str) and self.backend.engine)
        self.assertRegex(self.backend.spec_suffix, SPEC_SUFFIX_RE)

    def test_valid_configs_round_trip_canonically(self) -> None:
        self.assertTrue(self.valid_configs, "the contract needs at least one valid config")
        for raw in self.valid_configs:
            with self.subTest(raw=raw):
                config = registries.validate_formal_config(raw)
                self.assertIsInstance(config, FormalBackendConfig)
                self.assertEqual(config.backend, self.backend_id)
                self.assertEqual(config.to_dict(), raw)
                self.assertIsNot(config.to_dict(), config.to_dict())
                options = {k: v for k, v in raw.items() if k != "backend"}
                self.assertEqual(self.backend.validate_config(options), config)
                if self.backend_id == registries.DEFAULT_FORMAL_BACKEND:
                    self.assertEqual(registries.validate_formal_config(options), config)

    def test_invalid_configs_fail_closed(self) -> None:
        common = (None, [], "x", {"backend": None}, {"backend": 1}, {"backend": self.backend_id.upper()},
                  {**self.valid_configs[0], "factonio_contract_unknown": 1})
        for raw in (*common, *self.invalid_configs):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                registries.validate_formal_config(raw)
        options = {k: v for k, v in self.valid_configs[0].items() if k != "backend"}
        with self.assertRaises(ValueError):
            self.backend.validate_config({**options, "backend": self.backend_id})

    def test_a_passing_run_reports_this_backend(self) -> None:
        result = self.verify(self.passing_request())
        self.assertIsInstance(result, FormalVerifyResult)
        self.assertEqual((result.ok, result.unrunnable, result.errors), (True, False, ()), result)
        self.assertEqual((result.backend, result.engine), (self.backend_id, self.backend.engine))
        self.assertTrue(result.steps and all(isinstance(s, FormalStep) and s.ok for s in result.steps), result)

    def test_unrunnable_tooling_fails_closed(self) -> None:
        result = self.verify(self.unrunnable_request())
        self.assertIsInstance(result, FormalVerifyResult)
        self.assertEqual((result.ok, result.unrunnable, result.backend), (False, True, self.backend_id), result)

    def test_verify_refuses_foreign_or_unvalidated_configs(self) -> None:
        request = self.passing_request()
        foreign = "factonio-contract-other"
        options = dict(request.config.options)
        for config in (FormalBackendConfig(foreign, options),
                       FormalBackendConfig(self.backend_id, {**options, "factonio_contract_unknown": 1})):
            with self.subTest(config=config), self.assertRaises(FormalBackendError):
                self.verify(dataclasses.replace(request, config=config))
