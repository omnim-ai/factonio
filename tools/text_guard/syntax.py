"""Language front ends for the text-decision check."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import subprocess
from typing import NamedTuple


class Node(NamedTuple):
    op: str
    name: str
    line: int
    args: tuple[Node, ...]

    def key(self) -> tuple:
        return self.op, self.name, tuple(a.key() for a in self.args)


def label(n: ast.AST) -> str:
    match n:
        case ast.Name(id=s) | ast.Attribute(attr=s) | ast.arg(arg=s) | ast.Constant(value=str() as s):
            return s
        case ast.Subscript(slice=index):
            return label(index)
    return ""


def lower(n: ast.AST) -> Node:
    line = getattr(n, "lineno", 0)

    def node(op: str, name: str, *args: ast.AST | None) -> Node:
        return Node(op, name, line, tuple(lower(a) for a in args if a is not None))

    match n:
        case ast.arg(annotation=ast.Subscript(value=ast.Name(id="dict" | "Mapping"))):
            return node("mapping", n.arg)
        case ast.Name() | ast.arg():
            return node("ref", label(n))
        case ast.Constant():
            return node("literal", repr(n.value))
        case ast.Slice():
            return node("Slice", ast.unparse(n))
        case ast.Attribute(value=v):
            return node("field", n.attr, v)
        case ast.Subscript(value=v, slice=i):
            return node("field", label(i), v, i)
        case ast.Call(func=f):
            return node("call", label(f), f.value if isinstance(f, ast.Attribute) else None, *n.args, *n.keywords)
        case ast.Compare(left=x, ops=[op], comparators=[y]):
            return node("binary", type(op).__name__, x, y)
    return statement(n, line)


def preserves_text(raw: ast.expr, formatted: ast.expr) -> bool:
    """Optionally adding a literal prefix to the same display value isn't classification."""
    if not isinstance(formatted, ast.JoinedStr) or len(formatted.values) != 2:
        return False
    prefix, value = formatted.values
    return isinstance(prefix, ast.Constant) and isinstance(value, ast.FormattedValue) and ast.dump(raw) == ast.dump(value.value)


def statement(n: ast.AST, line: int) -> Node:
    match n:
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            return Node("function", n.name, line, (lower(n.args), *map(lower, n.body)))
        case ast.Assign(targets=[t], value=v) | ast.AnnAssign(target=t, value=v) | ast.NamedExpr(target=t, value=v):
            return Node("set", label(t), line, (lower(v),) if v else ())
        case ast.Return():
            op = "return"
        case ast.IfExp() if preserves_text(n.body, n.orelse) or preserves_text(n.orelse, n.body):
            op = "format"
        case ast.If() | ast.IfExp() | ast.While():
            op = "if"
        case _:
            op = type(n).__name__
    return Node(op, "", line, tuple(lower(a) for a in ast.iter_child_nodes(n)))


def unpack(raw: list) -> Node:
    op, name, line, args = raw
    return Node(op, str(name), line, tuple(map(unpack, args)))


def parse(files: dict[str, str]) -> dict[str, Node]:
    trees = {}
    desktop = {}
    for path, text in files.items():
        if path.endswith(".py"):
            trees[path] = lower(ast.parse(text, path))
        else:
            desktop[path] = text
    if desktop:
        output = subprocess.check_output(
            ["bun", str(Path(__file__).with_name("desktop.mjs"))], input=json.dumps(desktop), text=True
        )
        for row in output.splitlines():
            path, raw = json.loads(row)
            trees[path] = unpack(raw)
    if trees.keys() != files.keys():
        raise ValueError("incomplete source scan")
    return trees