"""How `metrics/` submodules reach their patchable seams: read from the source, and seen in what a snapshot does
(for `test_metrics_history`)."""

from __future__ import annotations

import ast
import contextlib
import logging
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any, Collection, Iterator
from unittest import mock

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_facade(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_facade" and not node.args


def facade_seams(tree: ast.Module, seams: Collection[str], originals: Collection[str]) -> tuple[set[str], list[str]]:
    """``(names read from the facade, what may bypass or outlive it)``.

    A facade read is an attribute of a ``_facade()`` call made while a function runs, or of a plain local variable that
    holds one. Any other use of the facade, a seam read from anything else, and an import of a seam (or of the function
    behind one, ``originals``) or a use of one beyond a comparison are reported. This accepts these forms only; it is no
    data-flow analysis, so the caller also rebinds the seams and checks what each consumer then returns."""
    via: set[str] = set()
    odd: list[str] = []
    allowed: set[int] = set()  # the nodes understood as facade reads
    for function in (n for n in ast.walk(tree) if isinstance(n, _FUNCTIONS)):
        body = [n for statement in function.body for n in ast.walk(statement)]
        shared = {name for n in body if isinstance(n, (ast.Global, ast.Nonlocal)) for name in n.names}
        held = {target.id: (target, n.value) for n in body if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None
                for target in (n.targets if isinstance(n, ast.Assign) else [n.target])
                if isinstance(target, ast.Name) and _is_facade(n.value) and target.id not in shared}
        reads = {n for n in body if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)
                 and (_is_facade(n.value) or isinstance(n.value, ast.Name) and n.value.id in held)}
        via |= {n.attr for n in reads}
        allowed |= {id(n) for n in reads} | {id(n.value) for n in reads} | {id(call) for _, call in held.values()}
        for name, (target, _) in held.items():  # it holds the facade and nothing else, and goes nowhere else
            odd += [f"line {n.lineno}: {name}" for n in body if isinstance(n, ast.Name) and n.id == name
                    and n is not target and id(n) not in allowed]
    aliases = {a.asname for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names if a.asname and a.name in seams}
    compared = {id(side) for n in ast.walk(tree) if isinstance(n, ast.Compare) for side in (n.left, *n.comparators)}
    calls = {id(n.func) for n in ast.walk(tree) if _is_facade(n) and id(n) in allowed}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == "_facade" and id(n) not in calls:
            odd.append(f"line {n.lineno}: _facade")
        elif isinstance(n, ast.Name) and n.id in aliases and id(n) not in compared:  # an unpatched seam in use
            odd.append(f"line {n.lineno}: {n.id}")
        elif isinstance(n, ast.Attribute) and n.attr in {*seams, *originals} and id(n) not in allowed:
            odd.append(f"line {n.lineno}: {ast.unparse(n)}")
        elif isinstance(n, ast.ImportFrom):
            odd += [f"import {a.name} as {a.asname or a.name}" for a in n.names if a.name in {*seams, *originals}]
    return via, sorted(odd)


def check_snapshot_capture(case: unittest.TestCase, metrics: ModuleType, home: Path, binding: int, error: Exception | None) -> None:
    """One capture must use the seams bound now, all of them distinct per ``binding``, inside one lock budget.

    It writes once and returns what was stored. If the metrics fail with ``error`` it returns and writes nothing and logs that once."""
    board, trail_db, logger = home / f"board-{binding}.db", home / f"trail-{binding}.db", logging.getLogger(f"snapshot-{binding}")
    measured, stored = {"totals": {"cards": binding}}, {"id": f"m_{binding}"}
    tags = {"source": f"s{binding}", "range_key": "7d", "repo_slug": f"acme/r{binding}", "workstream": f"w{binding}", "extra": {"n": binding}}
    effects: list[tuple[Any, ...]] = []

    @contextlib.contextmanager
    def budget(seconds: float) -> Iterator[None]:
        effects.append(("budget opens", seconds))
        try:
            yield
        finally:
            effects.append(("budget closes",))

    def compute(db_path: Path, *, trail_db: Path, **scope: Any) -> dict[str, Any]:
        effects.append(("compute", db_path, trail_db, scope))
        if error is not None:
            raise error
        return measured

    def record(snapshot: dict[str, Any], *, db_path: Path, **tagged: Any) -> dict[str, Any]:
        effects.append(("record", snapshot, db_path, tagged))
        return stored

    logs = case.assertNoLogs(logger) if error is None else case.assertLogs(logger)
    with mock.patch.multiple(metrics, best_effort=budget, logger=logger, compute_metrics=compute, record_metric_snapshot=record,
                             default_kanban_db_path=lambda: board), logs as logged:
        result = metrics.capture_metrics_snapshot(trail_db=trail_db, lock_budget_s=binding / 10, **tags)
    case.assertEqual(result, stored if error is None else None)
    written = [("record", measured, trail_db, tags)] if error is None else []
    case.assertEqual(effects, [("budget opens", binding / 10), ("compute", board, trail_db, {"range_key": "7d", "workstream": None}),
                               *written, ("budget closes",)])
    if error is not None:
        case.assertEqual([(r.levelname, str(error) in r.getMessage()) for r in logged.records], [("WARNING", True)])
