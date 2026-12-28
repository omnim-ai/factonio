"""What `ci.yml` steps effectively run, and how the board opener reaches SQLite, for `test_architecture_invariants`.

Workflow text is data: nothing here starts a shell. `Script` follows only the constructs those steps use (words and
quoting, arrays, `if` on string tests, `${NAME:+...}`) and raises `Unsupported` for anything that could change what
runs, so an unfamiliar spelling is reported instead of guessed.
"""

from __future__ import annotations

import ast
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, NamedTuple
from unittest import mock
from urllib.parse import parse_qs

from tests.test_owner_release_workflows import WORKFLOWS, load_workflow

READY = "github.event_name != 'pull_request' || github.event.pull_request.draft == false"
FULL = "github.event_name == 'workflow_dispatch' && inputs.full_suite"
PR_BASE = "github.event.pull_request.base.sha"
PYTHON = "${{github.workspace}}/hermes-agent/.venv/bin/python"
COV_DIR = "${{runner.temp}}/factonio-coverage"
AWKWARD = "base sha *"  # splits into several arguments unless the step quotes it

# The one program whose output a step may `eval`: the `code-health` limits from the manifest.
THRESHOLDS = """
import json, shlex
hook = {h["name"]: h for h in json.load(open(".factonio/harness.json"))["hooks"]}["code-health"]
print(f"export FACTONIO_MAX_CRAP={shlex.quote(repr(hook['max_crap']))}")
print(f"export FACTONIO_MAX_CLONE_PERCENT={shlex.quote(repr(hook['max_clone_percent']))}")
print(f"export FACTONIO_CHANGED_ONLY={'1' if hook.get('changed_only', True) else '0'}")
"""

_NAME = r"[A-Za-z_]\w*"
_ASSIGN = re.compile(rf"({_NAME})(\+?)=")
_COMPOUND = frozenset("then elif else fi do done while until case esac select function time coproc { } ! ((".split())
_STATEFUL = frozenset(
    "exec source . alias unalias shopt enable unset read declare typeset local readonly let builtin command kill wait "
    "return break continue hash mapfile readarray getopts cd pushd popd disown suspend logout".split())
_SAFE_TRAP = re.compile(r"rc=\$\?;(?:(?!\brc=|\bexit\b).)*; exit \$rc", re.DOTALL)
_OPERATORS = ("&&", "||", ";;", "|&", "&>", ">>", ">&", "<&", ";", "&", "|", "<", ">", "(", ")", "\n")


class Unsupported(ValueError):
    """Shell or workflow text outside the checked subset."""


class Part(NamedTuple):
    kind: str  # "text", "var" or "alt" (`${NAME:+inner}`)
    text: str
    quoted: bool
    inner: tuple[Part, ...] = ()


class Token(NamedTuple):
    kind: str  # "word", "array", "op" or "end"
    text: str = ""
    parts: tuple[Part, ...] = ()
    items: tuple[tuple[Part, ...], ...] = ()


class Command(NamedTuple):
    argv: list[str]
    env: dict[str, str]
    step: int = -1
    cwd: str = "."


def expressions(text: str) -> str:
    """``text`` without the optional spaces inside each ``${{ }}``; quoted literals keep theirs."""
    def tight(match: re.Match[str]) -> str:
        return "${{" + re.sub(r"('[^']*')|\s+", lambda m: m[1] or "", match[1]) + "}}"
    return re.sub(r"\$\{\{(.*?)\}\}", tight, text, flags=re.DOTALL)


class _Lexer:
    def __init__(self, text: str) -> None:
        self.text, self.i = text, 0
        self.heredocs: list[str] = []

    def tokens(self, closer: str = "") -> list[Token]:
        """Tokens up to the end of the text, or up to an unmatched ``closer``."""
        out: list[Token] = []
        depth = 0
        while True:
            self._blanks()
            if self.i >= len(self.text):
                if closer or self.heredocs:
                    raise Unsupported("unterminated construct")
                return [*out, Token("end")]
            if re.match(r"[0-9][<>]", self.text[self.i:self.i + 2]):
                self.i += 1  # a redirected file descriptor, not an argument
            if self.text.startswith("<<", self.i):
                self._heredoc()
                continue
            op = next((o for o in _OPERATORS if self.text.startswith(o, self.i)), "")
            if not op:
                out.append(self._word())
                continue
            if op == closer and not depth:
                return out
            depth += (op == "(") - (op == ")")
            self.i += len(op)
            if op == "\n":
                self._bodies()
            out.append(Token("op", op))

    def _blanks(self) -> None:
        match = re.compile(r"(?:[ \t]|\\\n)*(?:#[^\n]*)?").match(self.text, self.i)
        self.i = match.end() if match else self.i

    def _heredoc(self) -> None:
        match = re.compile(r"<<\s*'(\w+)'").match(self.text, self.i)
        if not match:
            raise Unsupported("only a quoted heredoc is plain data")
        self.heredocs.append(match[1])
        self.i = match.end()

    def _bodies(self) -> None:
        for name in self.heredocs:
            end = re.compile(rf"^{name}$", re.MULTILINE).search(self.text, self.i)
            if not end:
                raise Unsupported(f"unterminated heredoc {name}")
            self.i = min(end.end() + 1, len(self.text))
        self.heredocs = []

    def _word(self) -> Token:
        start, parts = self.i, []
        while self.i < len(self.text) and self.text[self.i] not in " \t\n;&|<>()":
            parts.extend(self._piece(False))
        raw = self.text[start:self.i]
        if self.text.startswith("(", self.i) and _ASSIGN.fullmatch(raw):
            self.i += 1
            items = [t for t in self.tokens(")") if t != Token("op", "\n")]
            if any(t.kind != "word" for t in items):
                raise Unsupported(f"array {raw}")
            self.i += 1
            return Token("array", raw, items=tuple(t.parts for t in items))
        return Token("word", raw, tuple(parts))

    def _piece(self, quoted: bool) -> list[Part]:
        ch = self.text[self.i]
        if ch == "$":
            return [self._dollar(quoted)]
        if ch == "`":
            raise Unsupported("backquotes")
        if ch == "\\":
            self.i += 2
            following = self.text[self.i - 1:self.i]
            if following == "\n":
                return []
            return [Part("text", following if not quoted or following in '$`"\\' else ch + following, True)]
        if quoted or ch not in "'\"":
            self.i += 1
            return [Part("text", ch, quoted)]
        self.i += 1
        if ch == "'":
            end = self.text.find("'", self.i)
            if end < 0:
                raise Unsupported("unterminated quote")
            body, self.i = self.text[self.i:end], end + 1
            return [Part("text", body, True)]
        return self._until('"', True) or [Part("text", "", True)]

    def _until(self, closer: str, quoted: bool) -> list[Part]:
        parts: list[Part] = []
        while self.i < len(self.text) and self.text[self.i] != closer:
            parts.extend(self._piece(quoted))
        if self.i >= len(self.text):
            raise Unsupported(f"unterminated {closer}")
        self.i += 1
        return parts

    def _dollar(self, quoted: bool) -> Part:
        rest = self.text[self.i:]
        if match := re.match(r"\$\{\{.*?\}\}", rest, re.DOTALL):
            self.i += match.end()
            return Part("text", match[0], True)
        if rest.startswith("$("):
            start = self.i
            self.i += 2
            _Lexer.tokens(self, ")")
            self.i += 1
            return Part("text", self.text[start:self.i], True)
        if match := re.match(rf"\$\{{({_NAME}):\+", rest):
            self.i += match.end()
            return Part("alt", match[1], quoted, tuple(self._until("}", False)))
        match = re.match(rf"\$(?:({_NAME}|[0-9?#])|\{{({_NAME}(?:\[@\])?)\}})", rest)
        if not match:
            raise Unsupported(f"expansion {rest[:12]!r}")
        self.i += match.end()
        return Part("var", match[1] or match[2], quoted)


class Script:
    """The commands a blocking ``bash -e`` step reaches at its top level, each with its arguments and environment.

    Commands inside ``&&``, ``||``, pipes, background jobs, loops or functions are left out: their failure need not
    fail the step. A variable the step did not define stays symbolic (``$NAME``); a condition on one is refused.
    """

    def __init__(self, text: str, env: dict[str, str]) -> None:
        self.vars: dict[str, str | list[str]] = dict(env)
        self.exported = set(env)
        self.functions: set[str] = set()
        self.commands: list[Command] = []
        self.stopped = False
        self.tokens, self.i = _Lexer(expressions(text)).tokens(), 0
        self._block((), True, False)

    # --- words

    def _value(self, name: str) -> str | list[str]:
        if name.endswith("[@]"):
            value = self.vars.get(name[:-3])
            if not isinstance(value, list):
                raise Unsupported(f"{name} is not an array the step built")
            return value
        value = self.vars.get(name, f"${name}")
        if isinstance(value, list):
            raise Unsupported(f"array {name} used as one value")
        return value

    def _fields(self, parts: tuple[Part, ...]) -> list[str]:
        """Arguments after expansion: only unquoted text splits, and only an unquoted empty value disappears."""
        done: list[str] = []
        current: str | None = None
        for part in parts:
            if part.kind == "alt":
                fields = self._fields(part.inner) if self._value(part.text) else []
                value: str | list[str] = " ".join(fields) if part.quoted else fields
            else:
                value = part.text if part.kind == "text" else self._value(part.text)
            split = isinstance(value, list) or not part.quoted
            if isinstance(value, str):
                pieces = re.split(r"\s+", value) if split else [value]
            else:
                pieces = value if part.quoted or part.kind == "alt" else [w for v in value for w in v.split()]
            for n, piece in enumerate(pieces):
                if n and current is not None:
                    done.append(current)
                    current = None
                if piece or not split or isinstance(value, list):
                    current = (current or "") + piece
        return done if current is None else [*done, current]

    def _joined(self, parts: tuple[Part, ...]) -> str:
        return "".join(self._fields(tuple(p._replace(quoted=True) for p in parts)))

    # --- statements

    def _peek(self) -> Token:
        return self.tokens[self.i]

    def _next(self) -> Token:
        self.i += 1
        return self.tokens[self.i - 1]

    def _is_op(self, *ops: str) -> bool:
        return self._peek().kind == "op" and self._peek().text in ops

    def _block(self, stops: tuple[str, ...], live: bool, nested: bool) -> str:
        while True:
            while self._is_op("\n", ";"):
                self._next()
            token = self._peek()
            if token.kind == "end":
                if stops:
                    raise Unsupported(f"missing {stops}")
                return ""
            if token.text in stops:
                return self._next().text
            if token.text in ("if", "for"):
                self._next()
                (self._if if token.text == "if" else self._for)(live, nested)
                self._separator(token.text)
            else:
                self._chain(live, nested)

    def _separator(self, after: str) -> None:
        if not self._is_op("\n", ";") and self._peek().kind != "end":
            raise Unsupported(f"{self._peek().text!r} after {after}")

    def _until_keyword(self, keyword: str) -> list[Token]:
        words = []
        while not self._is_op("\n", ";"):
            words.append(self._next())
            if words[-1].kind != "word":
                raise Unsupported(f"{words[-1].text!r} before {keyword}")
        while self._is_op("\n", ";"):
            self._next()
        if self._next().text != keyword:
            raise Unsupported(f"expected {keyword}")
        return words

    def _if(self, live: bool, nested: bool) -> None:
        taken, stop = False, "elif"
        while stop == "elif":
            words = self._until_keyword("then")
            chosen = live and not self.stopped and not taken and self._condition(words)
            taken = taken or chosen
            stop = self._block(("elif", "else", "fi"), chosen, nested)
        if stop == "else":
            self._block(("fi",), live and not taken, nested)

    def _for(self, live: bool, nested: bool) -> None:
        words = self._until_keyword("do")
        if len(words) < 3 or words[1].text != "in" or not re.fullmatch(_NAME, words[0].text):
            raise Unsupported("for loop")
        self.vars.pop(words[0].text, None)
        self._block(("done",), live, True)

    def _condition(self, words: list[Token]) -> bool:
        closer = {"[[": "]]", "[": "]"}.get(words[0].text) if words else None
        if closer is None or words[-1].text != closer:
            raise Unsupported("condition is not a string test")
        inner = [w.parts for w in words[1:-1]]
        args = [self._joined(p) for p in inner] if closer == "]]" else [f for p in inner for f in self._fields(p)]
        if any("$" in a for a in args):
            raise Unsupported(f"condition on an unknown value: {args}")
        if len(args) == 2 and args[0] in ("-n", "-z"):
            return bool(args[1]) == (args[0] == "-n")
        if len(args) == 3 and args[1] in ("=", "==", "!=") and not re.search(r"[*?\[]", args[2]):
            return (args[0] == args[2]) == (args[1] != "!=")
        raise Unsupported(f"condition {args}")

    def _chain(self, live: bool, nested: bool) -> None:
        found = [self._simple()]
        while self._is_op("&&", "||", "|", "&"):
            nested = True
            if self._next().text == "&":
                break
            while self._is_op("\n"):
                self._next()
            found.append(self._simple())
        else:
            if self._is_op("("):
                self._function(found)
                return
            self._separator("command")
        for words in found:
            if live and not self.stopped:
                self._run(words, nested)

    def _simple(self) -> list[Token]:
        words: list[Token] = []
        while self._peek().kind in ("word", "array") or self._is_op(">", ">>", "<", ">&"):
            token = self._next()
            if token.kind != "op":
                words.append(token)
                continue
            if self._next().kind != "word":
                raise Unsupported("redirection")
        if not words or words[0].text in _COMPOUND | {"if", "for"}:
            raise Unsupported(f"statement at {self._peek().text!r}")
        return words

    def _function(self, found: list[list[Token]]) -> None:
        opened = [self._next().text for _ in range(3)]
        if len(found) != 1 or len(found[0]) != 1 or opened != ["(", ")", "{"]:
            raise Unsupported("subshell or function")
        self.functions.add(found[0][0].text)
        self._block(("}",), False, True)
        self._separator("function")

    def _assign(self, token: Token, into: dict[str, str | list[str]]) -> str:
        match = _ASSIGN.match(token.text)
        if not match:
            raise Unsupported(f"assignment {token.text!r}")
        name, plus = match.groups()
        if token.kind == "array":
            before = self._value(f"{name}[@]") if plus else []
            into[name] = [*before, *(f for item in token.items for f in self._fields(item))]
        elif plus:
            raise Unsupported(f"append to {name}")
        else:
            into[name] = self._joined(token.parts)[match.end():]
        return name

    def _run(self, words: list[Token], nested: bool) -> None:
        local: dict[str, str | list[str]] = {}
        while words and _ASSIGN.match(words[0].text):
            self._assign(words[0], local)
            words = words[1:]
        if not words:
            self._keep(local, nested)
            return
        if any(w.kind == "array" for w in words):
            raise Unsupported("array argument")
        argv = [f for w in words for f in self._fields(w.parts)]
        name = argv[0] if argv else ""
        if not name or name in _STATEFUL | self.functions or argv[:2] == ["printf", "-v"]:
            raise Unsupported(f"command {name!r}")
        if name in ("exit", "export", "set", "trap", "eval"):
            if nested or local:
                raise Unsupported(f"conditional {name}")
            self._builtin(name, argv, words)
        elif not nested and name not in ("echo", "printf", ":", "true"):
            env = {**{k: self.vars[k] for k in self.exported if k in self.vars}, **local}
            self.commands.append(Command(argv, {k: v for k, v in env.items() if isinstance(v, str)}))

    def _keep(self, values: dict[str, str | list[str]], nested: bool) -> None:
        if nested:
            raise Unsupported(f"conditional assignment {sorted(values)}")
        self.vars.update(values)

    def _builtin(self, name: str, argv: list[str], words: list[Token]) -> None:
        if name == "exit":
            self.stopped = True
        elif name == "export":
            for word in words[1:]:
                bare = re.fullmatch(_NAME, word.text)
                self.exported.add(word.text if bare else self._assign(word, self.vars))
        elif name == "set":
            if not set(argv[1:]) <= {"-e", "-u", "-x", "-o", "pipefail", "-eu", "-euo"}:
                raise Unsupported(f"{argv} can stop failures from blocking")
        elif name == "trap":
            if len(argv) != 3 or argv[2] != "EXIT" or not _SAFE_TRAP.fullmatch(argv[1]):
                raise Unsupported("trap does not keep the exit status")
        elif len(argv) != 2 or not _prints_thresholds(argv[1]):
            raise Unsupported("eval of anything but the code-health limits")


def _prints_thresholds(value: str) -> bool:
    match = re.fullmatch(r"\$\(\s*python3 - <<\s*'(\w+)'\n(.*)\n\1\n\s*\)", value, re.DOTALL)
    if not match:
        return False
    try:
        return ast.dump(ast.parse(match[2])) == ast.dump(ast.parse(THRESHOLDS))
    except SyntaxError:
        return False


# --- workflow ----------------------------------------------------------------------------------------------------


def _condition_text(value: Any) -> str:
    wrapped = re.fullmatch(r"\$\{\{(.*)\}\}", str(value).strip(), re.DOTALL)
    return expressions("${{" + (wrapped[1] if wrapped else str(value)) + "}}")


def _blocking(node: dict[str, Any]) -> bool:
    return node.get("continue-on-error", False) is False


class Workflow:
    """`ci.yml` as the runner would see it: only unconditional, blocking steps of an enforced job count."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.case = case
        folded = re.search(r"(?m)^\s*(?:- )?run:\s*>", (WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
        case.assertIsNone(folded, "a folded `run` can hide line breaks the workflow reader does not keep")
        self.doc = load_workflow("ci.yml")

    def job(self, name: str, condition: str = READY) -> dict[str, Any]:
        job = self.doc["jobs"][name]
        self.case.assertEqual(_condition_text(job.get("if", "")), _condition_text(condition), f"{name}: job condition")
        self.case.assertTrue(_blocking(job), f"{name}: advisory job")
        self.case.assertIn(name, self.doc["jobs"]["result"]["needs"], f"{name}: not part of the required result")
        self.case.assertFalse("defaults" in job or "defaults" in self.doc, f"{name}: run defaults")
        for step in job["steps"]:
            self.case.assertNotRegex(str(step.get("run", "")), r"GITHUB_(?:ENV|PATH)\b|BASH_ENV", f"{name}: hidden environment")
        return job

    def steps(self, name: str, condition: str = READY) -> list[tuple[int, dict[str, Any]]]:
        return [(n, s) for n, s in enumerate(self.job(name, condition)["steps"])
                if "if" not in s and _blocking(s) and s.get("shell", "bash") == "bash"]

    def env(self, name: str, step: dict[str, Any]) -> dict[str, str]:
        merged = {**self.doc.get("env", {}), **self.doc["jobs"][name].get("env", {}), **step.get("env", {})}
        return {k: expressions(str(v)) for k, v in merged.items()}

    def commands(self, name: str, *words: str, condition: str = READY, **values: str) -> list[Command]:
        """Effective commands of a job with every one of ``words`` among their arguments. ``values`` replace step
        variables, whose real sources the caller checks separately."""
        found: list[Command] = []
        refused: list[str] = []
        for n, step in self.steps(name, condition):
            if "run" not in step:
                continue
            env = self.env(name, step)
            env.update({k: v for k, v in values.items() if k in env})
            try:
                script = Script(str(step["run"]), env)
            except Unsupported as exc:
                refused.append(f"{step.get('name')}: {exc}")
                continue
            found += [c._replace(step=n, cwd=str(step.get("working-directory", "."))) for c in script.commands
                      if set(words) <= set(c.argv)]
        self.case.assertTrue(found, f"{name}: no effective blocking {' '.join(words)!r}; unsupported steps: {refused}")
        return found

    def one(self, name: str, *words: str, condition: str = READY, **values: str) -> Command:
        found = self.commands(name, *words, condition=condition, **values)
        self.case.assertEqual(len(found), 1, f"{name}: {' '.join(words)!r} runs more than once: {[c.argv for c in found]}")
        return found[0]

    def source(self, name: str, command: Command, variable: str) -> str:
        """The workflow value a step variable of ``command`` comes from, before any substitution."""
        return self.env(name, self.doc["jobs"][name]["steps"][command.step]).get(variable, "")


def check_static_floor(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    for tool, argv in (("ruff", ["uvx", "ruff", "check", "."]), ("mypy", ["uvx", "mypy"])):
        command = ci.one("lint", tool)
        case.assertEqual((command.argv, command.cwd), (argv, "."), f"{tool}: full configured scope, no extra options")


def _suite(ci: Workflow, full: str, base: str) -> Command:
    return ci.one("tests", "tools/run_tests.py", FULL_SUITE=full, BASE=base)


def check_full_verification(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    suite = _suite(ci, "true", "")
    case.assertEqual(ci.source("tests", suite, "FULL_SUITE"), expressions("${{ " + FULL + " }}"))
    case.assertEqual(ci.source("tests", suite, "BASE"), expressions("${{ " + PR_BASE + " || github.event.before }}"))
    tail = ["--shard", "${{matrix.shard}}/${{strategy.job-total}}", "--coverage-dir", COV_DIR, "--coverage-shard",
            COV_DIR + "/coverage.shard-${{matrix.shard}}", "-v", "--timings", COV_DIR + "/timing-${{matrix.shard}}.json"]
    for full, base, selection in (("true", "", ["--full"]), ("true", AWKWARD, ["--full"]),
                                  ("false", AWKWARD, ["--affected-base", AWKWARD]),
                                  ("", AWKWARD, ["--affected-base", AWKWARD]), ("false", "", []), ("", "", [])):
        command = _suite(ci, full, base)
        case.assertEqual((command.argv, command.cwd), ([PYTHON, "tools/run_tests.py", *selection, *tail], "factonio"),
                         f"suite arguments for FULL_SUITE={full!r} BASE={base!r}")
    probes = []
    for script, scale, out in (("cold_sidebar_probe.py", ["--scale", "proposal"], "cold"),
                               ("sidebar_history_probe.py", ["measure", "--scale", "contract"], "history")):
        probe = ci.one("benchmarks", f"tools/journeys/{script}", condition=FULL)
        report = "${{runner.temp}}/sidebar-reports/" + out + ".json"
        case.assertEqual((probe.argv, probe.cwd),
                         ([PYTHON, f"tools/journeys/{script}", *scale, "--out", report], "factonio"), f"{out} benchmark")
        probes.append(probe)
    ran = [c.argv for c in ci.commands("benchmarks", "--scale", condition=FULL)]
    case.assertEqual(ran, [p.argv for p in probes], "cold sidebar runs before history")
    for name, job in ci.doc["jobs"].items():
        for step in job.get("steps", []):
            run = re.sub(r"\\\n|[\"']", "", str(step.get("run", "")))
            case.assertNotRegex(run, r"\bbun\b[^\n;&|]*\bdesktop:test\b", f"{name}: the required Harness runs desktop:test")


def check_coverage_reaches_code_health(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    suite = _suite(ci, "", "")
    install = ci.one("tests", "pip", "install")
    case.assertEqual(install.argv, ["uv", "pip", "install", "--python", suite.argv[0], "coverage==7.18.0"])
    case.assertLess(install.step, suite.step, "coverage is installed before the suite")
    case.assertEqual(suite.env.get("COVERAGE_CORE"), "ctrace", "the suite uses the compiled tracer")

    case.assertIn("tests", ci.job("code-health").get("needs", []))
    fetched = [(n, s["with"]) for n, s in ci.steps("code-health")
               if str(s.get("uses", "")).startswith("actions/download-artifact@")]
    case.assertEqual([expressions(str(w["path"])) for _, w in fetched], [COV_DIR], "one blocking shard download")
    case.assertTrue(str(fetched[0][1]["pattern"]).startswith("coverage-shard-*"), fetched)
    combine = ci.one("code-health", "tools/run_tests.py")
    report = f"{COV_DIR}/coverage.json"
    case.assertEqual((combine.argv, combine.cwd), (
        ["uv", "run", "--no-project", "--with", "coverage==7.18.0", "python", "tools/run_tests.py",
         "--combine-coverage-dir", COV_DIR, "--coverage-json", report], "factonio"))
    health = ci.one("code-health", "tools/code_health_check.py", BASE=AWKWARD)
    case.assertEqual((health.argv, health.cwd), (["python3", "tools/code_health_check.py", "--json"], "factonio"))
    case.assertEqual(health.env.get("FACTONIO_COVERAGE_JSON"), report, "code health reads the combined report")
    case.assertEqual(ci.source("code-health", health, "BASE"), "${{" + PR_BASE + "}}")
    case.assertEqual(health.env.get("FACTONIO_BASE_REF"), AWKWARD, "code health compares with the PR base")
    case.assertTrue(fetched[0][0] < combine.step < health.step, "download, combine, then code health")
    case.assertIn("--run-hooks", ci.one("harness", "hermes", "factonio", "harness", "check").argv)


def check_harness_base(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    flags = ["--json", "--parallel-hooks", "--run-doctor", "--run-hooks", "--run-read-only-probes"]
    for base in (AWKWARD, ""):
        command = ci.one("harness", "hermes", "factonio", "harness", "check", BASE=base)
        case.assertEqual(ci.source("harness", command, "BASE"), "${{" + PR_BASE + "}}")
        case.assertEqual((command.argv[:5], command.cwd), (["hermes", "factonio", "harness", "check", "."], "factonio"))
        rest = command.argv[5:]
        pair = []
        if "--base" in rest:
            at = rest.index("--base")
            pair, rest = rest[at:at + 2], rest[:at] + rest[at + 2:]
        case.assertEqual(pair, ["--base", base] if base else [], f"harness base arguments for BASE={base!r}")
        case.assertEqual(sorted(rest), flags, f"harness flags for BASE={base!r}")


# --- board -------------------------------------------------------------------------------------------------------


def check_board_opener(case: unittest.TestCase) -> None:
    """`open_kanban_ro` gives SQLite the resolved, escaped URI of the board itself, and SQLite refuses the write."""
    from factonio.foundation.store_kanban import open_kanban_ro

    insert = "INSERT INTO cards VALUES ('b', 'second')"
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve() / "100%25 board?mode=rwc#x y"
        home.mkdir()
        board = home / "kanban.db"
        writable = sqlite3.connect(board)
        case.addCleanup(writable.close)
        writable.execute("CREATE TABLE cards (id TEXT, title TEXT)")
        writable.execute("INSERT INTO cards VALUES ('a', 'first')")
        writable.commit()
        writable.execute(insert)  # the statement itself is valid
        writable.rollback()
        link = Path(tmp) / "link"
        link.symlink_to(home)
        before = board.read_bytes()
        for immutable, query in ((False, {"mode": ["ro"]}), (True, {"mode": ["ro"], "immutable": ["1"]})):
            with mock.patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
                conn = open_kanban_ro(link / board.name, immutable=immutable)
            assert conn is not None
            case.addCleanup(conn.close)
            case.assertEqual(connect.call_count, 1, "one open per read")
            opened = connect.call_args
            uri = opened.args[0] if opened.args else opened.kwargs.get("database")
            target, _, options = str(uri).partition("?")
            case.assertEqual((target, parse_qs(options, strict_parsing=True)), (board.as_uri(), query))
            case.assertIs(opened.kwargs.get("uri"), True)
            case.assertEqual([row["file"] for row in conn.execute("PRAGMA database_list")], [str(board)])
            case.assertEqual([tuple(row) for row in conn.execute("SELECT id, title FROM cards")], [("a", "first")])
            with case.assertRaises(sqlite3.OperationalError) as refused:
                conn.execute(insert)
            case.assertEqual(refused.exception.sqlite_errorname, "SQLITE_READONLY")
        case.assertIsNone(open_kanban_ro(home / "missing.db"))
        case.assertEqual(board.read_bytes(), before)
        case.assertEqual(sorted(p.name for p in home.iterdir()), ["kanban.db"])
        case.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), sorted([home.name, "link"]), "no stray database")
