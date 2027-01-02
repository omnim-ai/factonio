"""Bounded local data flow. Follow expression aliases and same-file helper returns, not arbitrary heap effects."""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import re

from .syntax import Node

PROSE = set("title comment prose message msg stderr error exception exc reason explanation note wording".split())
NAMES = set("name label context tenant workstream ws login".split())
CLASSIFIERS = set("cause refused refusal retry failure loosening status action phase gate owner target count classify decide".split())
DECISIONS = CLASSIFIERS | set(
    "state role kind mode type total retries repo repository unit key fingerprint repeat dedup identity id route "
    "allowed approval duplicate linked blocked eligible verdict waiting links duplicates returncode pin".split()
)
DISPLAY = set(
    "print log render display show highlight search filter quarantine redact sanitize scrub escape validate valid confirm confirmation format".split()
)
SEARCH = set(
    "startswith endswith includes find index indexof lastindexof search match matchall test exec findall finditer count fullmatch split splitlines rsplit partition rpartition similarity similar sequencematcher ratio distance levenshtein jaccard".split()
)
MASK = set("scrub redact sanitize mask truncate clip shorten excerpt masked truncated shortened redacted".split())
COMPARE = {"Eq", "NotEq", "==", "===", "!=", "!=="}


def words(s: str) -> set[str]:
    return set(re.sub("([a-z])([A-Z])", r"\1_\2", s).lower().split("_"))


def field(n: Node) -> str:
    if n.op == "call" and n.name == "get" and len(n.args) > 1:
        return n.args[1].name.strip("'\"")
    return n.name


def walk(n: Node) -> Iterator[Node]:
    yield n
    if n.op != "function":
        for a in n.args:
            yield from walk(a)


def source(n: Node) -> set[str]:
    name = field(n)
    if n.op not in {"ref", "field", "call"} or name.isupper():
        return set()
    parts = words(name)
    last = re.sub("([a-z])([A-Z])", r"\1_\2", name).lower().split("_")[-1]
    if last in {"reply", "output", "detail", "summary", "failure", "said", "blockers", "blocker"}:
        return {"ambiguous"}
    if last in {"id", "slug"} and parts & {"workstream", "tenant"}:
        return {"identifier"}
    if last == "text" and parts & PROSE:
        return {"prose"}
    if last in {"text", "why"}:
        return {"generic"}
    if last in {"body", "header"}:
        return {"document"}
    if last in PROSE:
        return {"prose"}
    if last in NAMES:
        return {"identifier"} if parts & {"tenant", "ws", "workstream", "login", "check", "job"} else {"name"}
    if parts & MASK:
        return {"display"}
    return set()


def operation(n: Node) -> str:
    if n.op == "binary" and n.name in COMPARE | {"In", "NotIn"}:
        return n.name
    if n.op == "field" and len(n.args) == 2 and n.args[1].op == "Slice" and not n.name:
        return "extract"
    if n.op != "call":
        return ""
    if (
        n.name.lower() in SEARCH | {"slice", "substring", "substr"}
        or words(n.name) & {"digest", "hash", "sha256", "similarity"}
        or n.name in MASK
    ):
        return n.name
    if n.name.lstrip("_") in {
        "header_stamp", "header_stamps", "card_header_block", "header_once",
        "parse_unit_slug",
        "parse_panel_tag",
        "parse_arena_tag",
        "parse_workstream_mode",
        "classify_phase",
        "parse_mandatory_findings",
        "parse_repeated_blockers",
    }:
        return n.name
    return ""


def sources(n: Node, env: dict[str, Node], depth: int = 0) -> set[str]:
    if depth > 8:
        return set()
    if n.op == "JoinedStr":
        return {"prose"} if any(source(x) == {"prose"} for x in walk(n)) else set()
    if n.op == "ref" and n.name in env:
        if env[n.name].op == "mapping" or env[n.name].name in {"loads", "require_json_object", "parse", "dict"}:
            return set()
        return source(n) | sources(env[n.name], env, depth + 1)
    if n.op == "field" and len(n.args) == 2 and not n.name and n.args[1].op == "literal":
        return source(n.args[0]) & {"ambiguous"}
    if n.op == "field" and n.name or n.op == "call" and n.name == "get":
        return set() if n.name == "get" and len(n.args) > 1 and n.args[1].op != "literal" else source(n)
    if n.op == "call" and n.name.lower() not in {
        "str",
        "string",
        "lower",
        "upper",
        "strip",
        "trim",
        "casefold",
        "lstrip",
        "rstrip",
        "tolowercase",
        "touppercase",
        "replace",
        "join",
        "sub",
        "split",
        "splitlines",
        "slice",
        "substring",
        "normalize",
        "dedent",
        "decode",
        "encode",
        "norm_token_text",
    }:
        return source(n) & {"display"} or (
            {"prose"} if words(n.name) & {"error", "message", "explanation", "reason"} else set()
        )
    if n.op in {
        "function",
        "binary",
        "if",
        "UnaryExpression",
        "Dict",
        "Tuple",
        "Set",
        "List",
        "ArrayExpression",
        "ObjectExpression",
        "ListComp",
        "GeneratorExp",
        "SetComp",
        "DictComp",
        "JSXElement",
    }:
        return set()
    return source(n).union(*(sources(a, env, depth + 1) for a in n.args))


def comparison(args: tuple[Node, ...], inputs: set[str], decision: bool) -> bool:
    if decision and "display" in inputs:
        return True
    for a in args:
        if a.op == "literal" and a.name[:1] in {"'", '"'} and a.name[1:-1].strip():
            if any("reason" in words(field(x)) for x in args) and (
                re.fullmatch("[a-z]+(_[a-z]+)+", a.name[1:-1]) or not decision and a.name[1:-1].isidentifier()
            ):
                continue
            return "prose" in inputs
    return False


def operands(n: Node, op: str, env: dict[str, Node], decision: bool) -> set[str]:
    args = n.args
    if op in {"In", "NotIn"}:
        if n.args[0].name in {repr(c) for c in "\0\r\n\t"}:
            return set()
        args = args[1:]
    elif op.lower() in {
        "startswith",
        "endswith",
        "includes",
        "split",
        "splitlines",
        "partition",
        "rsplit",
        "find",
        "index",
        "count",
    }:
        args = args[1:] if args and args[0].name == "re" else args[:1]
    inputs = set().union(*(sources(a, env) for a in args))
    if "document" in inputs and (decision or op not in {"match", "find", "findall", "finditer"}):
        inputs.add("prose")
    if decision and "generic" in inputs and op in {"In", "NotIn", "includes", "finditer"}:
        inputs.add("prose")
    if decision and "ambiguous" in inputs and op not in {"count", "splitlines", "extract", "split", "fullmatch"}:
        inputs.add("prose")
    return inputs


def suspect(n: Node, op: str, env: dict[str, Node], decision: bool) -> bool:
    inputs = operands(n, op, env, decision)
    if op in COMPARE:
        return comparison(n.args, inputs, decision)
    if words(op) & {"digest", "hash", "sha256"}:
        return decision and any(
            words(field(a)) & {"reply", "message", "error", "reason", "stderr", "msg"} for a in n.args
        )
    if words(op) & MASK or op in {"slice", "substring", "substr", "extract"}:
        return decision and bool(inputs & {"identifier", "name", "prose", "display"})
    if (
        op == "fullmatch"
        and "name" in inputs
        or op in {"fullmatch", "splitlines", "split", "partition", "rsplit"}
        and not decision
    ):
        return False
    return (
        "prose" in inputs
        or (decision and "display" in inputs)
        or (
            "identifier" in inputs
            and op.lower() in {"startswith", "endswith", "includes", "in", "notin"}
            and n.args[0].name != repr("/")
        )
        or ("name" in inputs and decision)
    )


def mapping_access(a: Node) -> bool:
    if not a.args or a.args[0].op != "ref":
        return False
    return (a.op == "call" and a.name in {"items", "keys", "get"}) or (
        a.op == "field" and len(a.args) == 2 and bool(a.name)
    )


def is_decision(name: str) -> bool:
    parts = words(name)
    return bool(parts & DECISIONS) and not parts & {"file", "dir", "path", "changes", "command", "url", "raw", "decode"}


def branch_sink(n: Node, scope: str) -> str:
    if n.op != "if" or is_decision(scope):
        return scope
    effects = {x.name for branch in n.args[1:] for x in walk(branch) if x.op in {"call", "set"}}
    if any(words(name) & CLASSIFIERS for name in effects):
        return "action"
    if effects and all(words(name) & DISPLAY for name in effects):
        return "display"
    return scope


class Scan:
    def __init__(self, path: str, tree: Node):
        self.path = path
        self.helpers = {f.name: f for f in walk(tree) if f.op == "function"}
        self.found: dict[tuple, tuple[str, int]] = {}
        self.scope("<module>", tree.args)

    def scope(self, scope: str, body: tuple[Node, ...], params: tuple[Node, ...] = ()) -> None:
        env = {a.args[0].name: Node("mapping", "", 0, ()) for stmt in body for a in walk(stmt) if mapping_access(a)}
        env.update({a.name: a for a in params if a.op == "mapping"})
        # A generic text parameter alone doesn't distinguish a parser from a classifier.
        if words(scope) & CLASSIFIERS and "parse" not in words(scope):
            for param in params:
                if "generic" in source(param):
                    env[param.name] = Node("ref", "prose", 0, ())
        for stmt in body:
            for n in walk(stmt):
                if n.op == "function":
                    self.scope(n.name, n.args[1:], n.args[0].args)
                elif n.op == "set" and n.args:
                    self.check(scope, n.name, n.args[0], env)
                    env[n.name] = n.args[0]
                elif n.op in {"return", "if", "For"} and n.args:
                    self.check(scope, branch_sink(n, scope), n.args[1 if n.op == "For" else 0], env)
                elif n.op == "call" and words(n.name) & DECISIONS:
                    self.check(scope, n.name, n, env)

    def check(self, scope: str, sink: str, expr: Node, env: dict[str, Node]) -> None:
        parts = words(sink)
        decision = is_decision(sink) and not sink.endswith("_name")
        if not decision and (parts | words(scope)) & DISPLAY:
            return
        if (
            parts & {"key", "fingerprint", "identity", "repeat"}
            and expr.op in {"ref", "field"}
            and sources(expr, env) & {"prose", "display"}
        ):
            self.record(expr, scope, "identity", env, ())
        self.trace(scope, expr, env, decision, (), 0)

    def trace(self, scope: str, n: Node, env: dict[str, Node], decision: bool, chain: tuple, depth: int) -> None:
        if depth > 10 or n.op in {"function", "literal", "JoinedStr", "JSXElement", "format"}:
            return
        if n.op == "ref" and n.name in env and decision and not chain:
            self.trace(scope, env[n.name], env, decision, chain, depth + 1)
        op = operation(n)
        if op and suspect(n, op, env, decision):
            self.record(n, scope, op, env, chain)
        if (
            n.op == "call"
            and n.name in self.helpers
            and not chain
            and (decision or "reason" in words(n.name) or {"name", "matches"} <= words(n.name))
        ):
            self.helper(scope, n, env, depth)
        if n.op == "call" and (words(n.name) & DISPLAY and not decision or "served" in words(n.name)):
            return
        for a in n.args:
            self.trace(scope, a, env, decision, chain, depth + 1)

    def record(self, n: Node, scope: str, op: str, env: dict[str, Node], chain: tuple) -> None:
        refs = {a.name for a in walk(n) if a.op == "ref"}
        bindings = [(k, env[k].key()) for k in sorted(refs & env.keys())]
        key = (n.key(), bindings, chain[1:])
        digest = hashlib.sha256(repr(key).encode()).hexdigest()[:20]
        self.found.setdefault((id(n), *chain[:1]), (f"{self.path}:{scope}:{op}:{digest}", n.line))

    def helper(self, scope: str, call: Node, env: dict[str, Node], depth: int) -> None:
        f = self.helpers[call.name]
        if (
            words(f.name) & {"valid", "validate", "confirm", "confirmation", "sentence"}
            or f.name == scope
            or not any(sources(a, env) & {"prose", "identifier", "name", "document"} for a in call.args)
        ):
            return
        local = env.copy()
        assigned = set()
        for param, arg in zip(f.args[0].args, call.args, strict=False):
            local[param.name] = arg
        for stmt in f.args[1:]:
            for n in walk(stmt):
                if n.op == "set" and n.args:
                    local[n.name] = n.args[0]
                    assigned.add(n.name)
                if n.op == "return" and n.args:
                    value = n.args[0]
                    if value.op == "ref" and value.name in assigned:
                        value = local[value.name]
                    self.trace(f"{scope}>{f.name}", value, local, True, (id(call), call.key()), depth + 1)