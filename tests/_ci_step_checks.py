"""What the required `ci.yml` steps run, and how the board opener reaches SQLite, for `test_architecture_invariants`.

Workflow text is data: nothing here runs or evaluates it. A required step is split into statements of words, without
comments and with quoting and spacing normalized, and must consist of its one accepted form plus the listed setup.
Any other statement is refused, so an unfamiliar spelling is reported instead of guessed.
"""

from __future__ import annotations

import ast
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qs

from tests.test_owner_release_workflows import WORKFLOWS, load_workflow

READY = "github.event_name != 'pull_request' || github.event.pull_request.draft == false"
FULL = "github.event_name == 'workflow_dispatch' && inputs.full_suite"
PR_BASE = "${{github.event.pull_request.base.sha}}"
PYTHON = '"${{github.workspace}}/hermes-agent/.venv/bin/python"'
COV_DIR = "${{runner.temp}}/factonio-coverage"

# --- shell words -------------------------------------------------------------------------------------------------

_EXPR = r"\$\{\{(?:(?!\}\}).)*\}\}"
_VAR = r"\$(?:\w+|[?#@*!])|\$\{[^{}\"'`\\]*\}"
_CALL = r"\$\((?:[^()\"'`\\#<]|\\.|'[^']*'|\"(?:[^\"\\$`]|\$\w+)*\")*\)"
_DOUBLE = rf"\"(?:[^\"\\$`]|\\.|{_EXPR}|{_VAR}|{_CALL}|\$(?![\w?#@*!{{(]))*\""
_PIECE = re.compile(
    rf"(?P<single>'[^']*')|(?P<double>{_DOUBLE})|\\(?P<escaped>[^\n])|(?P<expr>{_EXPR})"
    rf"|\$\{{(?P<name>\w+):\+(?P<alt>(?:[^{{}}\"'`\\]|{_DOUBLE})*)\}}|(?P<var>{_VAR})"
    rf"|(?P<call>{_CALL}|\$\([^()\"'`\\#<]*<<'(?P<tag>\w+)'\n(?:(?!(?P=tag)\n)[^\n]*\n)*(?P=tag)\n\s*\))"
    r"|(?P<plain>[^\s;&|()<>\"'`\\$]+)", re.DOTALL)
_WORD = re.sub(r"\?P<(?!tag)\w+>", "?:", _PIECE.pattern)
# One whole quoted heredoc, up to its first closing line; any other `<<` is unsupported.
_DATA = (r"<<[ \t]*(?P<quote>['\"])(?P<end>\w+)(?P=quote)(?:[ \t]+(?:#[^\n]*)?)?\n"
         r"(?:(?!(?P=end)\n)[^\n]*\n)*(?P=end)(?=\n|\Z)")
# In order: a `#` only starts a comment where a word could start; `opaque` is everything after unsupported text.
_TOKEN = re.compile(
    rf"(?P<gap>[ \t](?:[ \t]|\\\n)*)|(?P<comment>#[^\n]*)|(?P<data>{_DATA})"
    rf"|(?P<op>\n|&&|\|\||>>|<(?![<(])|>(?!\()|[;&|()])|(?P<word>(?:{_WORD})+)|(?P<opaque>.+)", re.DOTALL)
_KEYWORD_OR_ASSIGNMENT = re.compile(r"(?:if|then|elif|else|fi|for|do|done|while|until|case|esac)\Z|[A-Za-z_]\w*\+?=")
_STARTS = (";", "then", "do", "else", "{", "&&", "||", "|")  # a command, so a keyword, may follow
_TEST = {"[": "[[", "]": "]]", "=": "=="}


def _expressions(text: str) -> str:
    """``text`` without the optional spaces inside each ``${{ }}``; quoted literals keep theirs."""
    return re.sub(_EXPR, lambda m: re.sub(r"('[^']*')|\s+", lambda s: s[1] or "", m[0]), text, flags=re.DOTALL)


def _literal(text: str) -> str:
    return re.sub(r"[^\w./:=@%+,-]", lambda m: "\\" + m[0], text)


def _double(body: str) -> str:
    def piece(match: re.Match[str]) -> str:
        text = match[0]
        if text[0] == "$" and len(text) > 1:
            return '"' + re.sub(r"^\$\{(\w+)\}$", r"$\1", text) + '"'
        if text[0] == "\\":
            text = {"\n": ""}.get(text[1], text[1] if text[1] in '$`"\\' else text)
        return _literal(text)
    return re.sub(rf"{_EXPR}|{_VAR}|{_CALL}|\\.|.", piece, body, flags=re.DOTALL)


def _word(raw: str) -> str:
    """One spelling for equal words: literals unquoted (escaped where that matters), expansions quoted or not."""
    out = ""
    for m in _PIECE.finditer(raw):
        if m["single"] is not None:
            out += _literal(m["single"][1:-1])
        elif m["double"] is not None:
            out += _double(m["double"][1:-1])
        elif m["escaped"] is not None:
            out += _literal(m["escaped"])
        elif m["name"] is not None:
            out += f"${{{m['name']}:+{' '.join(w for s in statements(m['alt']) for w in s)}}}"
        else:
            out += re.sub(r"^\$\{(\w+)\}$", r"$\1", m[0])
    return out or '""'


def statements(run: str) -> list[list[str]]:
    """Top-level statements as words and operators; an `if`, loop or function stays one statement."""
    found: list[list[str]] = [[]]
    depth = 0
    for token in _TOKEN.finditer(_expressions(run)):
        kind, text, now = token.lastgroup, token[0], found[-1]
        start = not now or now[-1] in _STARTS or (text == "{" and now[-1] == ")")
        if token["word"] is not None:
            depth += start and text in ("if", "for", "while", "until", "case", "{")
            depth -= start and text in ("fi", "done", "esac", "}")
            word = _word(text)
            special = _KEYWORD_OR_ASSIGNMENT.match(word) if start or _KEYWORD_OR_ASSIGNMENT.match(now[-1]) else None
            now.append("\\" + word if special and not text.startswith(special[0]) else word)  # quoted, so an ordinary word
        elif kind == "op" and text in "\n;":
            if not depth:
                found.append([])
            elif not start:
                now.append(";")
        elif kind not in ("gap", "comment"):
            now.append(text)
    return [[_TEST.get(w, w) for w in s] if s[0] == "if" else s for s in found if s]


_ARGS = r"(?!.*\$\{\w+:?=)(?:\\.|[^;&|()<>`\n\\])*"  # plain words: no operator, substitution or `${NAME:=...}`
_SETUP = (rf"echo {_ARGS}", rf"mkdir {_ARGS}")


def _prints(statement: list[str]) -> bool:
    return bool(re.fullmatch(rf"(?:echo|printf) {_ARGS}", " ".join(statement)))


def _mentions(run: Any, pattern: str) -> bool:
    """Whether shell text outside comments and plain output matches; quoted code and heredocs count."""
    return any(re.search(pattern, re.sub(r"[\\\"']", "", " ".join(s))) for s in statements(str(run)) if not _prints(s))


def _selection(before: list[list[str]], word: str) -> list[tuple[str, str]]:
    """The ``(test, arguments)`` choices behind ``${NAME:+...}``, or behind an array that ``before`` builds."""
    if inline := re.fullmatch(r"\$\{(\w+):\+(.*)\}", word):
        return [] if before else [(f'-n "${inline[1]}"', inline[2])]
    array = re.fullmatch(r'"\$\{([a-z_]+)\[@\]\}"', word)
    if not array or len(before) != 2 or before[0] != [f"{array[1]}=", "(", ")"]:
        return []
    choices = re.split(r"(?:^| ; el)if ", " ".join(before[1]).removesuffix(" ; fi"))[1:]
    parsed = [re.fullmatch(rf"\[\[ (.*) \]\] ; then {array[1]}\+?= \( (.*) \)", c) for c in choices]
    return [(m[1], m[2]) if m else ("unsupported", "") for m in parsed]


# --- workflow ----------------------------------------------------------------------------------------------------


def _condition(value: Any) -> str:
    text = str(value).strip()
    return _expressions(text if text.startswith("${{") else "${{" + text + "}}")


class Workflow:
    """`ci.yml` as data: only unconditional, blocking Bash steps of a job the required result depends on count."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.case = case
        folded = re.search(r"(?m)^\s*(?:- )?run:\s*>", (WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
        case.assertIsNone(folded, "a folded `run` can hide line breaks the workflow reader does not keep")
        self.doc = load_workflow("ci.yml")

    def steps(self, name: str, condition: str = READY) -> list[tuple[int, dict[str, Any]]]:
        job = self.doc["jobs"][name]
        self.case.assertEqual(_condition(job.get("if", "")), _condition(condition), f"{name}: job condition")
        self.case.assertIs(job.get("continue-on-error", False), False, f"{name}: advisory job")
        self.case.assertIn(name, self.doc["jobs"]["result"]["needs"], f"{name}: not part of the required result")
        self.case.assertFalse("defaults" in job or "defaults" in self.doc, f"{name}: run defaults")
        for step in job["steps"]:
            self.case.assertFalse(_mentions(step.get("run", ""), r"GITHUB_(?:ENV|PATH)\b|BASH_ENV"),
                                  f"{name}: {step.get('name')!r} can change a later step's environment")
        return [(n, s) for n, s in enumerate(job["steps"]) if "if" not in s
                and s.get("continue-on-error", False) is False and s.get("shell", "bash") == "bash"]

    def step(self, name: str, tool: str, *setup: str, cwd: str = "factonio", condition: str = READY,
             **env: str) -> tuple[int, list[list[str]]]:
        """Index and statements, less ``setup``, of the one step that runs ``tool`` in ``cwd`` with ``env``."""
        parsed = [(n, step, statements(str(step.get("run", "")))) for n, step in self.steps(name, condition)]
        ran = [p for p in parsed if any(f" {tool} " in f" {' '.join(s)} " and not _prints(s) for s in p[2])]
        self.case.assertEqual(len(ran), 1, f"{name}: effective blocking steps that run {tool!r}")
        n, step, lines = ran[0]
        self.case.assertNotIn("opaque", [t.lastgroup for t in _TOKEN.finditer(_expressions(str(step["run"])))],
                              f"{tool}: unsupported shell text can hide later statements")
        self.case.assertEqual(step.get("working-directory", "."), cwd, f"{tool}: directory")
        actual = {**self.doc.get("env", {}), **self.doc["jobs"][name].get("env", {}), **step.get("env", {})}
        self.case.assertEqual({k: _expressions(str(actual.get(k))) for k in env}, env, f"{tool}: step environment")
        python, left = '"$py"', []
        for line in lines:
            if len(line) == 1 and line[0].startswith("py="):
                python = line[0][3:]
                continue
            line = [python if w == '"$py"' else w for w in line]
            text = " ".join("<<" if w.startswith("<<") else w for w in line)  # setup patterns name a heredoc by `<<`
            if not any(re.fullmatch(p, text) for p in (*_SETUP, *setup)):
                left.append(line)
        self.case.assertTrue(left, f"{name}: {tool!r} never runs")
        return n, left


def check_static_floor(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    for tool, command in (("ruff", "uvx ruff check ."), ("mypy", "uvx mypy")):
        case.assertEqual(ci.step("lint", tool, cwd=".")[1], statements(command), "full scope, no extra options")


def _check_suite(ci: Workflow) -> int:
    """The index of the suite step, once its environment, selection and other arguments are as required."""
    index, [*before, suite] = ci.step("tests", "tools/run_tests.py", COV_DIR=COV_DIR, COVERAGE_CORE="ctrace",
                                      FULL_SUITE=_condition(FULL), BASE=PR_BASE.replace("}}", "||github.event.before}}"))
    ci.case.assertEqual([suite[:2] + suite[3:]], statements(
        f'{PYTHON} tools/run_tests.py --shard "${{{{matrix.shard}}}}/${{{{strategy.job-total}}}}" --coverage-dir "$COV_DIR"'
        ' --coverage-shard "$COV_DIR/coverage.shard-${{matrix.shard}}" -v --timings "$COV_DIR/timing-${{matrix.shard}}.json"'))
    ci.case.assertEqual(_selection(before, suite[2]), [('"$FULL_SUITE" == true', "--full"),
                                                       ('-n "$BASE"', '--affected-base "$BASE"')], (before, suite[2]))
    return index


def check_full_verification(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    for name, job in ci.doc["jobs"].items():
        for step in job.get("steps", []):
            case.assertFalse(_mentions(step.get("run", ""), r"\bdesktop:test\b"),
                             f"{name}: {step.get('name')!r} repeats desktop:test, which the required Harness runs")
    _check_suite(ci)
    program = re.escape(_word(PYTHON))
    _, probes = ci.step(
        "benchmarks", "tools/journeys/cold_sidebar_probe.py", rf"contracts \( \) \{{ {program} - {_ARGS}<< ; \}}",
        r"(?:cold|history)=\$\(contracts [\w./-]+\)", f"{program} - <<",
        condition=FULL, REPORTS="${{runner.temp}}/sidebar-reports")
    case.assertEqual(probes, statements(
        f'FACTONIO_JOURNEY_CONTRACTS="$cold" {PYTHON} tools/journeys/cold_sidebar_probe.py --scale proposal'
        ' --out "$REPORTS/cold.json"\n'
        f'FACTONIO_JOURNEY_CONTRACTS="$history" {PYTHON} tools/journeys/sidebar_history_probe.py measure --scale contract'
        ' --out "$REPORTS/history.json"'), "both benchmark scales, cold sidebar first")


def _limits(call: str) -> tuple[list[str], dict[str, str]]:
    """The setup of the evaluated `code-health` program, and the expression behind each text it prints."""
    program = re.fullmatch(r"thresholds=\$\(python3 - <<'(\w+)'\n(.*)\n\1\n\s*\)", call, re.DOTALL)
    setup: list[str] = []
    prints: dict[str, str] = {}
    for node in ast.parse(program[2] if program else "").body:
        match node:
            case ast.Expr(ast.Call(ast.Name("print"), [ast.JoinedStr([ast.Constant(str(text)),
                                                                       ast.FormattedValue(value, -1, None)])], [])):
                prints[text] = ast.unparse(value)
            case _:
                setup.append(ast.unparse(node))
    return setup, prints


def check_coverage_reaches_code_health(case: unittest.TestCase) -> None:
    ci = Workflow(case)
    installed, install = ci.step("tests", "pip install", cwd=".")
    case.assertEqual(install, statements(f"uv pip install --python {PYTHON} coverage==7.18.0"))
    case.assertLess(installed, _check_suite(ci), "coverage is installed before the suite")

    case.assertIn("tests", ci.doc["jobs"]["code-health"].get("needs", []))
    fetched = [(n, s["with"]) for n, s in ci.steps("code-health")
               if str(s.get("uses", "")).startswith("actions/download-artifact@")]
    case.assertEqual([_expressions(str(w["path"])) for _, w in fetched], [COV_DIR], "one blocking shard download")
    case.assertTrue(str(fetched[0][1]["pattern"]).startswith("coverage-shard-*"), fetched)
    combined, combine = ci.step("code-health", "tools/run_tests.py", rf"for shard in {_ARGS} ; do test {_ARGS} ; done",
                                rf"python3 - {_ARGS}<<", COV_DIR=COV_DIR)
    case.assertEqual(combine, statements(
        "uv run --no-project --with coverage==7.18.0 python tools/run_tests.py"
        ' --combine-coverage-dir "$COV_DIR" --coverage-json "$COV_DIR/coverage.json"'))
    checked, [limits, *health] = ci.step("code-health", "tools/code_health_check.py", COV_DIR=COV_DIR, BASE=PR_BASE)
    case.assertEqual(_limits(" ".join(limits)), (
        ["import json, shlex",
         "hook = {h['name']: h for h in json.load(open('.factonio/harness.json'))['hooks']}['code-health']"],
        {"export FACTONIO_MAX_CRAP=": "shlex.quote(repr(hook['max_crap']))",
         "export FACTONIO_MAX_CLONE_PERCENT=": "shlex.quote(repr(hook['max_clone_percent']))",
         "export FACTONIO_CHANGED_ONLY=": "'1' if hook.get('changed_only', True) else '0'"}), "limits of the Harness hook")
    before = 'eval "$thresholds"\nif [ -n "$BASE" ]; then export FACTONIO_BASE_REF="$BASE"; fi\n'
    report, command = 'FACTONIO_COVERAGE_JSON="$COV_DIR/coverage.json"', "python3 tools/code_health_check.py --json"
    case.assertIn(health, [statements(f"{before}{report} {command}"), statements(f"{before}export {report}\n{command}")],
                  "code health reads the combined report and compares with the PR base")
    case.assertTrue(fetched[0][0] < combined < checked, "download, combine, then code health")
    check_harness_base(case)


def check_harness_base(case: unittest.TestCase) -> None:
    kept_status = re.escape(_literal("rc=$?;")) + r"(?:(?!rc=|exit).)*" + re.escape(_literal("; exit $rc"))
    _, [*before, command] = Workflow(case).step(
        "harness", "hermes factonio harness check",
        re.escape(" ".join(statements('export PATH="${{github.workspace}}/hermes-agent/.venv/bin:$PATH"')[0])),
        r"d=\$\(mktemp -d\)", rf"trap {kept_status} EXIT", rf"mkdir {_ARGS} && ln {_ARGS}", rf"printf {_ARGS}> {_ARGS}",
        rf"python3 tools/formal_trace_check\.py {_ARGS}", rf"(?:HERMES_\w+=\S+ )*hermes factonio harness approve {_ARGS}",
        BASE=PR_BASE)
    while re.match(r"(?:FACTONIO_FORMAL_TRACE_JSONL|HERMES_HOME|HERMES_KANBAN_DB)=", command[0]):
        command = command[1:]
    case.assertEqual(command[:5], ["hermes", "factonio", "harness", "check", "."])
    flags = ["--json", "--parallel-hooks", "--run-doctor", "--run-hooks", "--run-read-only-probes"]
    optional = [w for w in command[5:] if w not in flags]
    case.assertEqual(sorted(w for w in command[5:] if w in flags), flags, "harness flags, each once")
    case.assertEqual([_selection(before, w) for w in optional], [[('-n "$BASE"', '--base "$BASE"')]],
                     f"one base pair exactly when BASE is set: {before} {optional}")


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
