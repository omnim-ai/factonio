"""The ``quint`` Formal Backend (the default): `formal_verification` validates the trace config, parses the JSONL
trace and generates the replay module; this adapter stages the files in a throwaway ``factonio-quint-*`` temp dir and
runs the pinned ``npx --yes @informalsystems/quint@0.35.0`` (``--backend typescript``) ``parse`` -> ``typecheck`` ->
``run`` (model check) -> ``test`` (trace replay), stopping at the first failed step; the trace is validated only once
the requested earlier steps pass, so it never masks their (possibly unrunnable) failure."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

from ...verification.formal import (
    QUINT_BACKEND,
    generate_quint_trace_replay,
    parse_and_validate_trace,
    quint_argv,
    validate_trace_config,
)
from ...foundation.git_cli import run_process_captured
from ...foundation.ports import FormalBackendConfig, FormalBackendError, FormalStep, FormalVerifyRequest, FormalVerifyResult

REPLAY_MODULE = "_factonio_trace_replay.qnt"
OUTPUT_TAIL = 2000
UNRUNNABLE_EXIT_CODES = (126, 127)


def _step(name: str, res: Mapping[str, Any]) -> FormalStep:
    code, timed_out = res["exit_code"], bool(res["timed_out"])
    unrunnable = timed_out or code in UNRUNNABLE_EXIT_CODES
    return FormalStep(name, code, code == 0 and not unrunnable, timed_out, unrunnable, res["stdout"], res["stderr"])


def _step_error(step: FormalStep, timeout: float) -> str:
    detail = f"timed out after {timeout:g}s" if step.timed_out else (step.stdout + step.stderr)[-OUTPUT_TAIL:]
    return f"quint {step.name} failed (exit {step.exit_code}): {detail.strip()}"


def _check(steps: list[FormalStep], name: str) -> Optional[bool]:
    """``ok`` of the step ``name`` (``None``: it did not run)."""
    return next((s.ok for s in steps if s.name == name), None)


class QuintFormalBackend:
    id = "quint"
    engine = QUINT_BACKEND
    spec_suffix = ".qnt"

    def validate_config(self, raw: Mapping[str, Any]) -> FormalBackendConfig:
        """`formal_verification.validate_trace_config` of ``raw`` (which must not repeat ``backend``)."""
        if not isinstance(raw, Mapping):
            raise ValueError("quint trace config must be a mapping")
        if "backend" in raw:
            raise ValueError("quint trace config options must not repeat `backend`")
        return FormalBackendConfig(self.id, validate_trace_config(dict(raw)))

    def _checked(self, config: FormalBackendConfig) -> dict[str, Any]:
        """The plain trace config of ``config``; `FormalBackendError` unless it is this backend's validated config."""
        if not isinstance(config, FormalBackendConfig) or config.backend != self.id:
            raise FormalBackendError("the quint backend refuses a config for another backend")
        options = {k: v for k, v in config.to_dict().items() if k != "backend"}
        try:
            valid = self.validate_config(options) == config
        except ValueError:
            valid = False
        if not valid:
            raise FormalBackendError("the quint backend refuses an unvalidated trace config")
        return options

    def verify(self, request: FormalVerifyRequest) -> FormalVerifyResult:
        """Run the requested ``parse`` / ``typecheck`` / ``run`` steps first (legacy order: a failed or unrunnable
        step ends the run with the trace unevaluated); only then validate the trace and generate its replay module,
        so an invalid trace never spawns ``test``. The steps run in a temp dir that is always removed."""
        config = self._checked(request.config)
        spec = config["spec_path"].rpartition("/")[2]
        if spec not in request.sources:
            return self._result((), None, None, (0, 0), (f"spec {spec} is not among the staged sources",))
        tmp = Path(tempfile.mkdtemp(prefix="factonio-quint-"))
        try:
            for name, text in request.sources.items():
                (tmp / name).write_text(text, encoding="utf-8")
            steps = self._run(self._plan(config, spec, request), tmp, request)
            if not all(s.ok for s in steps) or request.trace_text is None:
                return self._finish(steps, (0, 0), request.timeout)
            replay, counts, error = self._replay(config, request.trace_text)
            if error is not None:
                return self._result(tuple(steps), _check(steps, "run"), False, counts, (error,))
            (tmp / REPLAY_MODULE).write_text(replay, encoding="utf-8")
            steps += self._run([("test", quint_argv("test", REPLAY_MODULE))], tmp, request)
            return self._finish(steps, counts, request.timeout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @staticmethod
    def _replay(config: dict[str, Any], text: str) -> tuple[str, tuple[int, int], Optional[str]]:
        """``(replay module, (trace_count, record_count), error)`` of the JSONL ``text``."""
        counts = (0, 0)
        try:
            parsed = parse_and_validate_trace(text, allowed_events=config["event_actions"],
                                              state_vars=config["state_vars"])
            counts = (parsed["trace_count"], parsed["record_count"])
            return generate_quint_trace_replay(parsed, config), counts, None
        except ValueError as exc:
            return "", counts, f"invalid trace: {exc}"

    @staticmethod
    def _plan(config: dict[str, Any], spec: str, request: FormalVerifyRequest) -> list[tuple[str, list[str]]]:
        plan = [(sub, quint_argv(sub, spec)) for sub in ("parse", "typecheck") if request.syntax_check]
        if request.model_check:
            plan.append(("run", quint_argv("run", spec, invariants=config["invariants"],
                                           max_samples=config["max_samples"], max_steps=config["max_steps"],
                                           seed=config["seed"])))
        return plan

    @staticmethod
    def _run(plan: list[tuple[str, list[str]]], tmp: Path, request: FormalVerifyRequest) -> list[FormalStep]:
        """The steps of ``plan``, stopping at the first failed one."""
        steps: list[FormalStep] = []
        for name, argv in plan:
            steps.append(_step(name, run_process_captured(argv, tmp, request.timeout, request.env)))
            if not steps[-1].ok:
                break
        return steps

    def _finish(self, steps: list[FormalStep], counts: tuple[int, int], timeout: float) -> FormalVerifyResult:
        errors = tuple(_step_error(s, timeout) for s in steps if not s.ok)
        return self._result(tuple(steps), _check(steps, "run"), _check(steps, "test"), counts, errors)

    def _result(self, steps: tuple[FormalStep, ...], model_check_ok: Optional[bool], trace_ok: Optional[bool],
                counts: tuple[int, int], errors: tuple[str, ...]) -> FormalVerifyResult:
        unrunnable = any(s.unrunnable for s in steps)
        return FormalVerifyResult(not errors, self.id, self.engine, steps, model_check_ok, trace_ok, *counts, errors,
                                  unrunnable)
