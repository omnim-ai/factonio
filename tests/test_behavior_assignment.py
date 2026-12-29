"""Each Behavior Check is assigned one immutable public Acceptance Contract: its Card, its receipt and Trail history name
the same bytes, whatever happens to the working documents later."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import stat
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, _complete, _get_task, assigned_contract
from tests.test_v2_trail_ledger import API, _client, _insert, _row, _ts
from tests.test_verify_identity import HEAD
from tests.test_verify_panel import SPECIALISTS, TWO_VENDORS
from tests.test_verify_reuse import WS, _board, _cards, _created, _Rounds, _rows, _tool

DOCUMENT, GOALS = "acceptance_document", "spec_goals"
A = "## Goals and acceptance criteria\r\n- A keeps every row \u2713\r\n\r\n## Non-goals\n- none, and no final newline".encode()
B = b"## Goals and acceptance criteria\n- B keeps the header\n"
HEADING = b"## Goals and acceptance criteria\n"
SPEC_GOALS = HEADING + b"\n- The fixture's change behaves.\n"  # what `write_spec` writes below its title
RIGORS: dict[str, dict[str, Any]] = {"standard": {}, "high": {"rigor": "high", "panel_models": TWO_VENDORS}}
BODY = HEADING + b"- a\n\n### Use cases\n- b  \n\n"
TECHNICAL = b"## Technical approach\nsecret\n\n```python\n# x\nprint(1)\n```\n"
KEPT = {
    "a comment": b"<!-- note\nkept -->\n", "preformatted": b"<pre>\nrow 1\n</pre>\n",
    "shell": b"```sh\n#!/bin/sh\n#build\nmake\n```\n", "a lower heading": b"````markdown\n### Totals\n```sh\nx\n```\n````\n",
    "documents in YAML": b"```yaml\n- a\n---\n- b\n```\n", "indented text": b"```\n    # x\n```\n\n    ## y\n",
    "a rule below a list": b"1. a\n2. b\n---\n- c\n  wrapped\n  twice\n---\n", "a rule below a fence": b"```sh\nx\n```\n---\n",
    "a rule below an indented wrap": b"- a\n    wrapped\n---\n1. b\n   c\n\twrapped\n---\n> d\n    wrapped\n---\n",
    "a rule below indented code": b"- a\n\ntext\n\n    code\n---\n",
    "a rule below a nested wrap": b"- a\n  - b\n  wrapped\n  2. c\n---\n", "a rule below no title": b"- a\n[x]: /u\n---\n> b\n<span>\n---\n",
    "an indented fence": b"  ```text\n  - a\n    wrapped\n  b\n  ```\n", "a fence in a list": b"- a\n\n  ```text\n  - b\n  c\n  ```\n",
    "a list with loose lines": b"- a\nloose\n2. b\nloose\n\n> c\nloose\n"}
QUOTED = {  # examples whose own text reads like the next section, so nothing tells them from a swallowed one
    "fenced headings": b"````\n```\n## Next\n````\n",
    "shell comments": b"```sh\n# build it\n#!/bin/sh\nmake\n```\n", "front matter": b"```yaml\n---\na: b\n---\n```\n",
    "a quoted document": b"```markdown\n# Report\n\n## Totals\n```\n", "a longer fence": b"````\n## Technical approach\n```sh\nx\n```\n````\n",
    "a longer document fence": b"````markdown\n## Technical approach\n```sh\nx\n```\n````\n",
    "longer shell comments": b"````sh\n# build\nmake\n````\n", "a longer tilde fence": b"~~~~\n## Rollout\n~~~sh\nx\n~~~\n~~~~\n"}
HIDES = "may hold the start of the next section.*Supply the public contract as `acceptance.md`"
FULL = b"```sh\nls\n```\n"


def _hidden() -> list[bytes]:
    """Specifications whose Goals section swallows the start of the next one."""
    hidden = [BODY + opener + b"\nx\n\n" + section + b"secret\n\n" + closer + rollout
              for rollout in (b"", b"\n## Rollout\nsecret\n")
              for opener, section, closer in (
                  (b"```sh", b"## Technical approach\n", b"```python\nprint(1)\n```\n"),
                  (b"```sh", b"## Technical approach\n", b"```\n"), (b"```", b"## Design notes\n", b"```\n"),
                  (b"```sh", b"Technical approach\n---\n", b"```\n"), (b"```sh", b"# Appendix\n", b"```python\nprint(1)\n```\n"),
                  (b"```text", b"## Technical approach\n", b"```\n"), (b"````", b"## Design\n", b"````python\nprint(1)\n````\n"),
                  (b"````sh", b"## Technical approach\n", b"````\n"), (b"````", b"## Technical approach\n", b"````\n"),
                  (b"````sh", b"## Technical approach\n", b"```python\nprint(1)\n```\n````\n"),
                  (b"~~~~sh", b"## Design\n", b"~~~~\n"), (b"~~~", b"## Technical approach\n", b"~~~python\nprint(1)\n~~~\n"),
                  (b"~~~sh", b"## Technical approach\n", b"~~~\n"), (b"<!--", b"## Technical approach\n", b"-->\n"),
                  (b"<pre>", b"## Technical approach\n", b"</pre>\n"), (b"<!-- a", b"Technical approach\n---\n", b"-->\n"))]
    shorter = b"```sh\n"
    hidden += [BODY + opener + b"\n" + above + section + b"secret\n" + below + b"````\n"
               for opener in (b"````", b"````markdown", b"````text", b"````sh")
               for above, below in ((b"", shorter), (shorter, b""), (b"", FULL), (FULL, b""), (b"- a\n", b""), (b"<!--\n", b""))
               for section in (b"## Technical approach\n", b"# Appendix\n", b"Implementation details\n---\n", b"Appendix\n===\n",
                               b"Implementation\ndetails\n  ---\n", b"  ## Notes\n", b"##\n")]
    hidden += [HEADING + item + b"Implementation details\n" + line + b"\nsecret\n"  # absorbed by the item above it
               for item in (b"- a\n", b"1. a\n   b\n", b"> a\n", b"- a\nThe\n  ") for line in (b"---", b"===")]
    return hidden + [raw.replace(b"\n", b"\r\n") for raw in hidden]


def _wrapped_titles() -> list[bytes]:
    """Underlined titles with an indented last line, absorbed by the list or quote above them, bare or in an example."""
    return [BODY + opener + item + b"Implementation\n" + indent + b"details\n" + line + b"\nsecret\n" + closer
            for opener, closer in ((b"", b""), (b"```text\n", b"```\n"), (b"<!--\n", b"-->\n"))
            for item in (b"- item\n", b"> item\n") for indent in (b"    ", b"\t", b"  \t") for line in (b"---", b"===")]


WRAPPERS = {"bare": (b"", b""), "fence": (b"```text\n", b"```\n"), "comment": (b"<!--\n", b"-->\n"), "pre": (b"<pre>\n", b"</pre>\n"),
            "div": (b"<div>\n", b"</div>\n"), **{f"fence after {n}": (b"text\n\n" + b" " * n + b"```text\n", b" " * n + b"```\n") for n in (1, 2, 3)}}
ENDINGS = (b"2. details", b"<span>", b"[x]: /u")


def _absorbed(wrapper: str, item: bytes, more: tuple[bytes, ...], line: bytes) -> bytes:
    """A title of ``1 + len(more)`` lines, absorbed whole by the list or quote above it."""
    opener, closer = WRAPPERS[wrapper]
    return BODY + opener + item + b"\n".join((b"Implementation", *more, line, b"secret\n")) + closer


def _reported_titles() -> list[bytes]:
    return [_absorbed(wrapper, item, (ending,), b"---")
            for wrapper in ("bare", "fence", "comment") for item in (b"- item\n", b"> item\n") for ending in ENDINGS] + [
                _absorbed(f"fence after {n}", b"- item\n", (b"    - details",), b"---") for n in (1, 2, 3)]


def _titles_of_every_length() -> Iterator[bytes]:
    lines = (*ENDINGS, b"details", b"10) details", b"2.", b"    details", b"    - details")
    for length in range(5):
        tails = itertools.product(lines, repeat=length) if length < 3 else (
            tuple(lines[(first + step * at) % len(lines)] for at in range(length)) for first in range(len(lines)) for step in (0, 1, 2, 3))
        for more, wrapper, item, line in itertools.product(tails, WRAPPERS, (b"- item\n", b"> item\n"), (b"---", b"===")):
            yield _absorbed(wrapper, item, more, line)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run_dir() -> Path:
    from factonio.config.config import run_data_dir

    return run_data_dir(WS)


def _replace(name: str, data: bytes) -> None:
    """Swap a working document for another file, as an author's editor does."""
    draft = _run_dir() / f"{name}.new"
    draft.write_bytes(data)
    draft.replace(_run_dir() / name)


def _settle(result: dict[str, Any]) -> None:
    for card in _cards(result):
        _complete(card, "pass", head_sha=HEAD)


def _versions() -> dict[str, bytes]:
    folder = _run_dir() / "acceptance-versions"
    return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.is_dir() else {}


@contextlib.contextmanager
def _swapped_once_read(name: str, *drafts: bytes) -> Iterator[None]:
    """The author replaces the working document right after each read of it, so no two reads give the same bytes."""
    from factonio.orchestrator import run_documents

    read, path, later = run_documents._read_observed, _run_dir() / name, iter(drafts)

    def observed(where: Path, limit: int) -> Any:
        raw = read(where, limit)
        if where == path:
            _replace(name, next(later))
        return raw

    with mock.patch.object(run_documents, "_read_observed", observed):
        yield


LEAK, LOST = "/srv/private/PAYLOAD-7f3a", _sha(b"never stored")


def _assignment(sha: str, source: str = DOCUMENT, **over: Any) -> dict[str, Any]:
    return {"schema_version": 1, "role": "behavior", "card_id": "t_b", "source": source, "sha256": sha,
            "version": f"sha256:{sha}", **over}


def _receipt(**over: Any) -> dict[str, Any]:
    return {"rigor": "standard", "verify_code_task_id": "t_c", "verify_behavior_task_id": "t_b", **over}


def _receipts() -> dict[str, dict[str, dict[str, Any]]]:
    """``spawn_verify`` evidence by the state its history must show, then by what is special about it."""
    def made(assignment: Any, **over: Any) -> dict[str, Any]:
        return _receipt(**{"behavior_assignment": assignment, "acceptance_contract": True, **over})

    def off(**over: Any) -> dict[str, Any]:
        return made(_assignment(_sha(A), **over))

    good = _assignment(_sha(A))
    lanes = [{"verify_code_task_id": c, "verify_behavior_task_id": b} for c, b in (("t_c", None), ("t_d", None), (None, "t_b"))]
    panel = {"rigor": "high", "panel_id": "vp_1", "panel_lanes": lanes, "expected_lane_ids": ["t_c", "t_d", "t_b"]}
    paired = [{"verify_code_task_id": "t_c", "verify_behavior_task_id": "t_b"}]
    return {
        "assigned": {"document": made(good), "goals": _receipt(behavior_assignment=_assignment(_sha(B), GOALS)),
                     "panel": made(good, **panel), "alias": made(good, behavior_card_id="t_b")},
        "version_not_recorded": {
            "path": _receipt(acceptance_path=LEAK), "marker": _receipt(acceptance_contract=True),
            "old panel": _receipt(rigor="high", panel_id="vp_0", panel_lanes=paired)},
        "not_applicable": {mode: _receipt(verify_behavior_task_id=None, blackbox_mode=mode)
                           for mode in ("mechanical_only", "layer_a_deterministic")},
        "unavailable": {
            "lost": made(_assignment(LOST)), "null": made(None), "text": made(LEAK), "list": made([LEAK]),
            "extra": off(path=LEAK), "schema": off(schema_version=2), "bool schema": off(schema_version=True),
            "role": off(role="code"), "source": off(source=LEAK), "digest": made(_assignment(LEAK)),
            "upper": made(_assignment(_sha(A).upper())), "version": off(version=f"sha256:{_sha(B)}"),
            "card": off(card_id=LEAK), "both cards": made({**good, "card_id": LEAK}, verify_behavior_task_id=LEAK),
            "code card": off(card_id="t_c"), "no card": made(good, verify_behavior_task_id=None),
            "alias": made(good, behavior_card_id="t_x"), "both roles": made(good, verify_code_task_id="t_b"),
            "marker": made(good, acceptance_contract=None), "goals marker": made(_assignment(_sha(B), GOALS)),
            "mechanical": made(good, blackbox_mode="mechanical_only"), "panel without lanes": made(good, rigor="high"),
            "panel without behavior": made(good, **{**panel, "panel_lanes": lanes[:2]}),
            "unconfirmed panel": made(good, **{**panel, "expected_lane_ids": ["t_c", "t_d"]})}}


class _History:
    """Stored rounds of every state beside another decision, and each public read of them."""

    def __init__(self, case: unittest.TestCase) -> None:
        self.case, self.run, self.client = case, _cli(), _client()
        self.want: dict[str, tuple[str, dict[str, Any]]] = {}  # by row: what is special about it, the assignment served
        rows = [_row("d_note", _ts(0), evidence={"behavior_assignment": "kept"}, workstream=WS)]
        for state, receipts in _receipts().items():
            for name, evidence in receipts.items():
                known = evidence["behavior_assignment"] if state == "assigned" or name == "lost" else {}
                self.want[f"d_{len(rows)}"] = name, {**known, "state": state}
                rows.append(_row(f"d_{len(rows)}", _ts(len(rows)), "spawn_verify", evidence=evidence, workstream=WS))
        _insert(rows)

    def _pages(self) -> list[Any]:
        rows: list[Any] = []
        cursor, more = "", True
        while more:
            page = self.client.get(f"{API}/v2/trail?workstream={WS}&limit=4{cursor}")
            self.case.assertEqual((page.status_code, page.json()["total_count"]), (200, len(self.want) + 1), page.text)
            rows += page.json()["items"]
            cursor, more = f"&before={page.json()['next_cursor']}", page.json()["has_more"]
        return rows

    def _trail(self, *argv: str) -> str:
        code, out, err = self.run("trail", "--workstream", WS, "--limit", "100", *argv)
        self.case.assertEqual(code, 0, err)
        return out

    def _reads(self) -> dict[str, list[Any]]:
        served = self.client.get(f"{API}/trail?workstream={WS}&limit=100")
        self.case.assertEqual(served.status_code, 200, served.text)
        return {"cli": json.loads(self._trail("--json"))["decisions"], "trail": served.json()["decisions"], "v2": self._pages(),
                "one": [self.client.get(f"{API}/trail/{row}").json()["decision"] for row in ("d_note", *self.want)]}

    def _check_text(self, text: str, stamps: dict[str, str]) -> None:
        lines = text.replace("\n    ", " ").splitlines()
        for row, (name, found) in self.want.items():
            [line] = [line for line in lines if stamps[row] in line]
            self.case.assertIn(f"behavior_assignment={json.dumps(found, sort_keys=True)}", line, name)

    def check(self) -> None:
        """Every read serves the wanted state of each row, and none changes the store or the run's files."""
        from factonio.trail import query_decisions

        facts, files = query_decisions(workstream=WS, limit=100), sorted(_run_dir().rglob("*"))
        for read, rows in self._reads().items():
            served = {r["id"]: r["evidence"]["behavior_assignment"] for r in rows}
            self.case.assertEqual(served.pop("d_note"), "kept", read)  # any other decision keeps what it stores
            self.case.assertEqual({row: (self.want[row][0], found) for row, found in served.items()}, self.want, read)
        stamps = {row: _ts(int(row[2:])) for row in self.want}
        self._check_text(self._trail(), stamps)
        self._check_text(self._trail("--markdown"), stamps)
        self.case.assertEqual(self.client.get(f"{API}/trail/d_absent").status_code, 404)
        self.case.assertEqual(query_decisions(workstream=WS, limit=100), facts)
        self.case.assertEqual(sorted(_run_dir().rglob("*")), files)


class TestBehaviorAssignment(_Rounds):
    def test_delayed_open(self) -> None:
        targets = []
        for rigor, args in RIGORS.items():
            with self.subTest(rigor=rigor), self._home():
                _replace("acceptance.md", A)
                first = _tool(**args)
                _replace("acceptance.md", B)  # before the worker's first read
                target = assigned_contract(self, first, A, DOCUMENT)
                again = _tool(**args)
                self.assertIs(again["round_reused"], True)
                self.assertEqual(_created(again), _created(first))
                self.assertEqual((sorted(_board()), len(_rows())), (sorted(_cards(first)), 1))
                (_run_dir() / "acceptance.md").unlink()
                self.assertEqual(_created(_tool(**args)), _created(first))
                assigned_contract(self, first, A, DOCUMENT)

                _settle(first)
                _replace("acceptance.md", B)
                fresh = _tool(**args)
                self.assertNotIn("round_reused", fresh)
                self.assertNotEqual(assigned_contract(self, fresh, B, DOCUMENT), target)
                self.assertEqual(assigned_contract(self, first, A, DOCUMENT), target)

                _settle(fresh)
                _replace("acceptance.md", A)
                equal = _tool(**args)
                self.assertFalse(set(_cards(equal)) & set(_cards(first)))
                self.assertEqual(assigned_contract(self, equal, A, DOCUMENT), target)
                targets.append(target.name)

                _settle(equal)
                with _swapped_once_read("acceptance.md", B):
                    assigned_contract(self, _tool(**args), A, DOCUMENT)
                self.assertEqual((_run_dir() / "acceptance.md").read_bytes(), B)
        self.assertEqual(targets, [f"{_sha(A)}.md"] * 2)  # one identity for the same bytes at both rigors

    def test_source_boundaries(self) -> None:
        from factonio.orchestrator.run_documents import render_direct_spec
        from factonio.verification.use_cases import goals_span

        exact = {
            "next level two": (b"# T\n\n", BODY, b"## Technical approach\nsecret\n"),
            "next level one": (b"intro\n", BODY, b"# Appendix\nsecret\n"),
            "next underlined": (b"", BODY, b"Technical approach\n---\nsecret\n"),
            "end of file": (b"# T\n", HEADING + b"- no newline", b""),
            "carriage returns": (b"# T\r\n\r\n", HEADING.replace(b"\n", b"\r\n") + b"- a\r\n\r\n", b"## Next\r\nsecret\r\n"),
            "fenced headings": (b"~~~\n## Goals and acceptance criteria\n~~~\n", HEADING + b"````\n```\n### Next\n````\n", b"## Next\ns"),
            "the first of two": (b"", BODY, HEADING + b"- amended\n"),
            "next underlined on several lines": (b"", BODY, b"Implementation\n2. details\n---\nsecret\n"),
        }
        for case, (before, span, after) in exact.items():
            with self.subTest(case=case):
                self.assertEqual(goals_span(before + span + after), span)
        for case, block in KEPT.items():
            for later in (b"", b"\n## Rollout\nsecret\n", b"\n```sh\nnever closed\n", b"\n<pre>\nnever closed\n"):
                with self.subTest(kept=case, later=later):  # nothing past the section decides it
                    self.assertEqual(goals_span(BODY + block + TECHNICAL + later), BODY + block)
        coinciding = b"- a\n\n### factonio-end-of-section\n"
        self.assertEqual(goals_span(HEADING + coinciding + b"## Technical approach\nsecret\n"), HEADING + coinciding)
        unsafe = {
            "missing": b"# T\n- a\n", "fenced only": b"```\n" + BODY + b"```\n", "quoted only": b"> " + HEADING + b"> - a\n",
            "another level": b"#" + BODY, "empty": HEADING + b" \n\n## Next\nsecret\n", "nothing after": HEADING,
            "open fence": BODY + b"```\n## Technical approach\nsecret\n",
            "open fence after a coinciding heading": HEADING + coinciding + b"```\n## Technical approach\nsecret\n",
            "open fence holding the probe": BODY + b"```\n# End\n",
            "open comment": BODY + b"<!--\n## Technical approach\nsecret\n",
            "quoted end": BODY + b"> ## Technical approach\nsecret\n", "listed end": BODY + b"- ## Technical approach\nsecret\n",
            "end within an absorbed title": HEADING + b"- a\nImplementation\n2.\ndetails\n---\nsecret\n",
            "NUL": HEADING + b"- a\0\n", "not text": HEADING + b"- \xff\n",
        }
        for case, raw in unsafe.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                goals_span(raw)

        request = "Export reports.\n\n## Provenance\n- Keep `this`.\n\n```sh\n# End\nexport --all\n```\nKeep the final line."
        direct = render_direct_spec(request, title="Rows", mode="quick", workstream=WS).encode()
        goals = direct[direct.index(HEADING):direct.rindex(b"## Provenance\n")]
        self.assertIn(f"````text\n{request}\n````\n".encode(), goals)
        for plain in ("Export.\n\n## Technical approach\nkept\n\n# End", "Export.\r\n## Non-goals\r\n- none\r\n~~~sh\r\nx"):
            made = render_direct_spec(plain, title="Rows", mode="quick", workstream=WS).encode()  # in a fence of three
            self.assertEqual(goals_span(made), made[made.index(HEADING):made.rindex(b"## Provenance\n")])
            with self.assertRaises(ValueError):  # only the recorded request proves its own fence
                goals_span(made.replace(b"Export.", b"Import."))
        with self._home():
            for name, data, expected, source in (
                    ("acceptance.md", A, A, DOCUMENT), ("acceptance.md", b" \n", SPEC_GOALS, GOALS),
                    ("spec.md", direct, goals, GOALS), ("acceptance.md", B, B, DOCUMENT)):
                with self.subTest(source=source, name=name):
                    _replace(name, data)
                    result = _tool()
                    assigned_contract(self, result, expected, source)
                    _settle(result)
        self._refuses_ambiguous_sections(direct)

    def _refuses_ambiguous_sections(self, direct: bytes) -> None:
        from factonio.orchestrator.run_documents import render_direct_spec
        from factonio.verification.use_cases import goals_span

        fenced = b"~~~\n## Goals and acceptance criteria\n~~~\n" + HEADING + QUOTED["fenced headings"] + b"## Next\ns"
        with self.assertRaisesRegex(ValueError, HIDES):
            goals_span(fenced)
        for case, block in QUOTED.items():
            for later in (b"", TECHNICAL, TECHNICAL + b"\n## Rollout\nsecret\n", TECHNICAL + b"\n```sh\nnever closed\n",
                          TECHNICAL + b"\n<pre>\nnever closed\n"):
                with self.subTest(quoted=case, later=later), self.assertRaisesRegex(ValueError, HIDES):
                    goals_span(BODY + block + later)
        for raw in itertools.chain(_hidden(), _wrapped_titles(), _reported_titles(), _titles_of_every_length()):
            with self.subTest(hidden=raw), self.assertRaisesRegex(ValueError, HIDES):
                goals_span(raw)
        for edited in (direct.replace(b"Export reports", b"Import reports"), direct.replace(b"Export", b"Import").replace(b"````", b"``````")):
            with self.assertRaisesRegex(ValueError, HIDES):  # nor does a longer fence keep an edited request
                goals_span(edited)
        large = render_direct_spec("## Part\n- row {} [a](b) `c`\n".format("x" * 1000) * 1100, title="Rows", mode="quick", workstream=WS).encode()
        self.assertEqual(goals_span(large), large[large.index(HEADING):large.rindex(b"## Provenance\n")])
        with self.assertRaisesRegex(ValueError, HIDES):
            goals_span(large.replace(b"row", b"line", 1))
        with self._home():
            _replace("acceptance.md", b"")
            before = _board(), _rows(), _versions()
            longer = BODY + b"````sh\nls\n\n## Technical approach\nsecret\n````\n\n## Rollout\nsecret\n"
            swallowed = BODY + b"````markdown\n" + FULL + b"# Appendix\nsecret\n````\n"
            hidden = _hidden()
            for raw, reason in ((longer, HIDES), (BODY + b"```\n## Technical approach\nsecret\n", "leaves a code fence or HTML block open"), (hidden[0], HIDES),
                                (hidden[1], HIDES), (hidden[31], HIDES), (hidden[-1], HIDES), (swallowed, HIDES),
                                (direct.replace(b"Export reports", b"secret"), HIDES), *((BODY + q, HIDES) for q in QUOTED.values()),
                                *((raw, HIDES) for raw in _wrapped_titles() + _reported_titles())):
                _replace("spec.md", raw)
                for args in RIGORS.values():
                    refused = _tool(**args)
                    self.assertFalse(refused["ok"])
                    self.assertRegex(refused["error"], reason)
                    self.assertNotIn("secret", json.dumps(refused))
            self.assertEqual((_board(), _rows(), _versions()), before)
            for n, (case, block) in enumerate(QUOTED.items()):  # each example is still a contract through its own document
                with self.subTest(dedicated=case):
                    _replace("spec.md", BODY + block)
                    _replace("acceptance.md", BODY + block)
                    result = _tool(**list(RIGORS.values())[n % 2])
                    assigned_contract(self, result, BODY + block, DOCUMENT)
                    _settle(result)

    def test_a_long_list_is_read_a_fixed_number_of_times(self) -> None:
        from markdown_it import MarkdownIt

        from factonio.verification.use_cases import goals_span

        reads = []
        for repeat in (3, 4000):
            for body in (b"- item\n" * repeat, b"- item\n" + b"continuation\n" * repeat, b"- item\nloose\n" * repeat):
                with mock.patch.object(MarkdownIt, "parse", autospec=True, side_effect=MarkdownIt.parse) as parse:
                    self.assertEqual(goals_span(HEADING + body + TECHNICAL), HEADING + body)
                reads.append(parse.call_count)
        self.assertEqual(len(set(reads)), 1, reads)

    def test_version_reads_retain_no_descriptor(self) -> None:
        from factonio.foundation import confined_fs
        from factonio.foundation.run_files import intact_version
        from factonio.orchestrator.run_documents import capture_contract

        def held() -> int:
            return len(os.listdir("/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"))

        with self._home():
            good, bad = (capture_contract(WS, data, _run_dir() / "spec.md")[0].path for data in (A, B))
            bad.unlink()
            bad.mkdir()
            root, gone = good.parent, good.with_name(f"{LOST}.md")
            os.mkfifo(root / "pipe")
            refusals = {bad.name: (IsADirectoryError, False), gone.name: (FileNotFoundError, True),
                        "pipe": (confined_fs.NotRegularFile, True)}
            before = held()
            for _ in range(6):
                self.assertEqual([intact_version(root, p) for p in (good, bad, gone)], [True, False, False])
                self.assertEqual(confined_fs.read_confined(root, good.name, 5), A[:5])
                for name, (kind, absent) in refusals.items():
                    with self.assertRaises(OSError) as caught:
                        confined_fs.read_confined(root, name, 5)
                    self.assertEqual((type(caught.exception), confined_fs.observed_absent(caught.exception)), (kind, absent))
            for call in ("fdopen", "fstat"):  # wrapping or checking the opened file fails
                with mock.patch.object(os, call, side_effect=OSError(5, "I/O error")):
                    self.assertFalse(intact_version(root, good))
                    with self.assertRaises(OSError):
                        confined_fs.read_confined(root, good.name, 5)
            self.assertEqual(held(), before)

            (root / "pipe").unlink()
            _insert(_row(f"d_{n}", _ts(n), "spawn_verify", workstream=WS, evidence=_receipt(
                behavior_assignment=_assignment(sha), acceptance_contract=True)) for n, sha in enumerate((_sha(A), _sha(B), LOST)))
            client, files, counts = _client(), sorted(_run_dir().rglob("*")), []
            for _ in range(7):
                page = client.get(f"{API}/v2/trail?workstream={WS}")
                self.assertEqual(page.status_code, 200, page.text)
                self.assertEqual({r["id"]: r["evidence"]["behavior_assignment"]["state"] for r in page.json()["items"]},
                                 {"d_0": "assigned", "d_1": "unavailable", "d_2": "unavailable"})
                counts.append(held())
            self.assertEqual(counts[1:], counts[:1] * 6)
            self.assertEqual(sorted(_run_dir().rglob("*")), files)

    def test_assignment_history(self) -> None:
        from factonio.orchestrator.run_documents import capture_contract
        from factonio.projections import assignments

        with self._home():
            made = {data: capture_contract(WS, data, _run_dir() / "spec.md")[0] for data in (A, B)}
            history = _History(self)
            history.check()
            with mock.patch.object(assignments, "intact_version", wraps=assignments.intact_version) as observed:
                history.client.get(f"{API}/trail?workstream={WS}&limit=100")
            self.assertEqual(sorted(c.args[1].stem for c in observed.call_args_list), sorted([_sha(A), _sha(B), LOST]))

            _replace("acceptance.md", A)  # an intact current document never stands in for a damaged version
            made[A].path.chmod(0o600)
            made[A].path.write_bytes(A[:-1] + b"X")
            history.want = {row: (name, {**found, "state": "unavailable"} if found.get("sha256") == _sha(A) else found)
                            for row, (name, found) in history.want.items()}
            history.check()
        self._judges_only_the_returned_rows_of_a_valid_workstream()

    def _judges_only_the_returned_rows_of_a_valid_workstream(self) -> None:
        from factonio.orchestrator.run_documents import capture_contract
        from factonio.projections import assignments

        with self._home():
            for data in (A, B):
                capture_contract(WS, data, _run_dir() / "spec.md")
            bare = {"head_sha": HEAD, "pr_number": 7}  # an old row that names no lane tells nothing about a contract
            _insert([_row("d_bare", _ts(9), "spawn_verify", workstream=WS, evidence=bare)])
            self.assertEqual(_client().get(f"{API}/trail/d_bare").json()["decision"]["evidence"], bare)
            names = {"d_1": WS, "d_2": WS.upper(), "d_3": WS.replace("-", "/"), "d_4": f"{WS}/", "d_5": f" {WS}", "d_6": "", "d_7": WS}
            _insert(_row(row, _ts(10 + n), "spawn_verify", workstream=name, evidence=_receipt(
                behavior_assignment=_assignment(_sha(A if row != "d_7" else B)), acceptance_contract=True))
                for n, (row, name) in enumerate(names.items()))
            want = {row: "assigned" if row in ("d_1", "d_2", "d_7") else "unavailable" for row in names}
            client = _client()
            code, out, err = _cli()("trail", "--json")
            self.assertEqual(code, 0, err)
            reads = {"cli": json.loads(out)["decisions"], "trail": client.get(f"{API}/trail").json()["decisions"],
                     "v2": client.get(f"{API}/v2/trail").json()["items"],
                     "one": [client.get(f"{API}/trail/{row}").json()["decision"] for row in names]}
            for read, rows in reads.items():
                self.assertEqual({r["id"]: r["evidence"]["behavior_assignment"]["state"] for r in rows
                                  if r["id"] != "d_bare"}, want, read)
            for query in ("trail?limit=1", "v2/trail?limit=1", "trail/d_7"):
                with mock.patch.object(assignments, "intact_version", wraps=assignments.intact_version) as observed:
                    self.assertEqual(client.get(f"{API}/{query}").status_code, 200)
                self.assertEqual([c.args[1].stem for c in observed.call_args_list], [_sha(B)], query)  # none of another page

    def _faults(self) -> dict[str, Callable[[], Any]]:
        from factonio import trail
        from factonio.orchestrator import run_documents, verify

        create, write = verify.create_verify_card, trail.log_decision

        def no_behavior(*args: Any, **kw: Any) -> str:
            if kw["lane"].endswith("behavior"):
                raise ValueError("late lane")
            return create(*args, **kw)

        def refuse_round(decision: str, *args: Any, **kw: Any) -> Any:
            if decision == "spawn_verify":
                raise OSError(28, "No space left")
            return write(decision, *args, **kw)

        return {
            "publication": lambda: mock.patch.object(run_documents, "publish_new_file", side_effect=OSError(28, "No space left")),
            "unproven publication": lambda: mock.patch.object(run_documents, "intact_version", return_value=False),
            "lane": lambda: mock.patch.object(verify, "create_verify_card", no_behavior),
            "receipt": lambda: mock.patch.object(trail, "log_decision", refuse_round),
            "binding": lambda: mock.patch.object(verify, "assignment_evidence", side_effect=ValueError("no match")),
        }

    def test_recording_failure(self) -> None:
        for rigor, args in RIGORS.items():
            with self._home():
                _replace("acceptance.md", A)
                old_umask = os.umask(0)
                try:
                    first = _tool(**args)
                finally:
                    os.umask(old_umask)
                target = assigned_contract(self, first, A, DOCUMENT)
                info = target.stat()
                self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink, stat.S_IMODE(target.parent.stat().st_mode)),
                                 (0o400, 1, 0o700))
                _settle(first)
                _replace("acceptance.md", B)
                held = _board(), _rows()
                self.assertEqual(set(held[0].values()), {"done"})
                for fault, broken in self._faults().items():
                    with self.subTest(rigor=rigor, fault=fault):
                        with broken():
                            self.assertFalse(_tool(**args)["ok"])
                        self.assertEqual((_board(), _rows()), held)  # nothing of the failed round can run
                        assigned_contract(self, first, A, DOCUMENT)
                        self.assertEqual([n for n in _versions() if not n.endswith(".md")], [])  # no staging left
                assigned_contract(self, _tool(**args), B, DOCUMENT)  # a clean retry
        self._refuses_unsafe_entries()

    def _refuses_unsafe_entries(self) -> None:
        def plain(path: Path, data: bytes = B, mode: int = 0o400) -> None:
            path.write_bytes(data)
            path.chmod(mode)

        def aliased(path: Path) -> None:
            plain(path.parent.parent / "copy.md")
            os.link(path.parent.parent / "copy.md", path)

        def linked(path: Path) -> None:
            plain(path.parent.parent / "copy.md")
            path.symlink_to(path.parent.parent / "copy.md")

        def moved(path: Path) -> None:
            path.parent.rename(path.parent.parent / "elsewhere")
            path.parent.symlink_to(path.parent.parent / "elsewhere", target_is_directory=True)

        cases: dict[str, Callable[[Path], None]] = {
            "other bytes": lambda p: plain(p, A), "readable by others": lambda p: plain(p, mode=0o444),
            "executable": lambda p: plain(p, mode=0o500), "hard link": aliased, "symbolic link": linked,
            "directory": Path.mkdir, "open folder": lambda p: p.parent.chmod(0o755), "linked folder": moved}
        for case, make in cases.items():
            with self.subTest(case=case), self._home():
                folder = _run_dir() / "acceptance-versions"
                folder.mkdir(mode=0o700)
                _replace("acceptance.md", B)
                make(folder / f"{_sha(B)}.md")
                before = {p: p.lstat() for p in _run_dir().rglob("*")}
                refused = _tool()
                self.assertFalse(refused["ok"], refused)
                self.assertIn("Acceptance Contract of the Behavior Check could not be taken", refused["error"])
                self.assertEqual((_board(), _rows()), ({}, []))
                for path, info in before.items():  # never repaired, replaced or removed
                    self.assertEqual((path.lstat().st_ino, path.lstat().st_mode), (info.st_ino, info.st_mode))

        with self.subTest(case="changed while it was read"), self._home():
            _replace("acceptance.md", B)
            path, opened = _run_dir() / "acceptance.md", os.fdopen

            def grown(fd: int, *args: Any, **kw: Any) -> Any:
                if os.fstat(fd).st_ino == path.stat().st_ino:
                    with path.open("ab") as fh:
                        fh.write(b"- more\n")
                return opened(fd, *args, **kw)

            with mock.patch.object(os, "fdopen", grown):
                refused = _tool()
            self.assertIn("acceptance.md changed while it was read", refused["error"])
            self.assertEqual((_board(), _rows(), _versions()), ({}, [], {}))
            assigned_contract(self, _tool(), B + b"- more\n", DOCUMENT)

    def test_role_separation(self) -> None:
        from factonio.evals.barrier_argv import bb_readable, terminal_findings
        from tests.test_mechanical_verify_gate import _offline

        def pinned() -> tuple[Any, Any]:
            evidence = _rows()[-1]["evidence"]
            return evidence["review_key"], evidence["review_pins"]["inputs"]

        with self._home(specialists=SPECIALISTS):
            spec = _run_dir() / "spec.md"
            whole = {"specification": _sha(spec.read_bytes())}
            seen = []
            for name, data, expected, source in (("acceptance.md", A, A, DOCUMENT), ("acceptance.md", B, B, DOCUMENT),
                                                 ("acceptance.md", b"", SPEC_GOALS, GOALS)):
                _replace(name, data)
                result = _tool()
                target = assigned_contract(self, result, expected, source)
                self.assertEqual(len(result["specialist_cards"]), 2)
                for card in _cards(result):
                    if card != result["verify_behavior_task_id"]:
                        body = _get_task(card).body
                        self.assertIn(str(spec), body)
                        self.assertNotIn(target.parent.name, body)
                        self.assertNotIn("acceptance.md", body)
                seen.append(pinned())
                _settle(result)
            self.assertEqual(seen, [(seen[0][0], whole)] * 3)  # the contract is no part of review equivalence
            drafts = [b"# Draft\n\n" + HEADING + line for line in (b"- second\n", b"- third\n")]
            with _swapped_once_read("spec.md", *drafts):  # read for the pinned digest, then for the contract
                assigned_contract(self, _tool(), HEADING + b"- second\n", GOALS)
            self.assertEqual(spec.read_bytes(), drafts[1])
            self.assertEqual(pinned(), (seen[0][0], {"specification": _sha(drafts[0])}))  # what the contract was taken from

        with isolated_hermes_home(stores=True) as home, _offline():
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register_repo(repo, specs=(WS,))
            _replace("acceptance.md", A)
            request = ("verify", "acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head, "--no-ui", "--json")
            self.assertEqual(_cli()(*request, "--mechanical-only")[0], 0)
            self.assertEqual(_rows(), [])
            earned = json.loads(_cli()(*request)[1])
            self.assertEqual((earned["blackbox_mode"], earned["verify_behavior_task_id"]), ("mechanical_only", None))
            self.assertNotIn("acceptance_path", earned)
            [row] = _rows()
            self.assertFalse({"behavior_assignment", "acceptance_contract"} & set(row["evidence"]))
            self.assertEqual(_versions(), {})
            served = json.loads(_cli()("trail", "--workstream", WS, "--json")[1])["decisions"]
            self.assertEqual([d["evidence"]["behavior_assignment"] for d in served if d["decision"] == "spawn_verify"],
                             [{"state": "not_applicable"}])

        run, name = "/h/plugin-data/factonio/runs/w", "acceptance-versions/" + "0a" * 32
        self.assertTrue(bb_readable(f"{run}/{name}.md"))
        self.assertEqual(terminal_findings(f"sha256sum {run}/{name}.md", "verify-behavior"), [])
        for path in (f"{run}/acceptance-versions", f"{run}/{name}", f"{run}/{name}.py", f"{run}/{name}/x.md", f"{run}/x/{name}.md",
                     f"{run}/{name.upper()}.md", f"{run}/{name[:-1]}.md", f"{run}/acceptance-versions/notes.md", "src/app.py"):
            with self.subTest(path=path):
                self.assertFalse(bb_readable(path))
                self.assertEqual([f[0] for f in terminal_findings(f"sha256sum {path}", "verify-behavior")], ["source_read"])


if __name__ == "__main__":
    unittest.main()
