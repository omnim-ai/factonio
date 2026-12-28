"""How `metrics/` submodules reach their patchable seams, read from the source (for `test_metrics_history`)."""

from __future__ import annotations

import ast
from typing import Collection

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
