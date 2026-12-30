"""One typed `definition.json` decides every outcome, kind, owner and dependency (`verification.definition`); its documents
are exact views that nothing reads back (`tools/define_outcomes.py`). Expected documents and ID sets are written out here,
never computed with the code under test."""

from __future__ import annotations

import ast
import copy
import fcntl
import importlib.util
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_architecture_invariants as arch
from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.run_files import DOCUMENT_MAX_BYTES  # noqa: E402  (path set above)
from factonio.foundation.vocabulary import DEFERRED_CRITERIA_KINDS  # noqa: E402  (path set above)
from factonio.projections.dependencies import parse_task_dag  # noqa: E402  (path set above)
from factonio.verification import definition as typed  # noqa: E402  (path set above)
from factonio.verification.definition.model import FORGE_OUTCOMES  # noqa: E402  (path set above)
from factonio.verification.definition.views import combined_acceptance_view  # noqa: E402  (path set above)

TOOL = PLUGIN_ROOT / "tools" / "define_outcomes.py"
RECEIPT = (
    '{"schema_version":1,"title":"Receipt","has_ui":false,"units":[{"id":"print","title":"Show receipt","depends_on":[]}],'
    '"criteria":[{"id":"visible","kind":"local","outcome":"The receipt is visible.","scope":{"units":["print"]},"cases":'
    '[{"start":"A saved order.","action":"Open the order.","expected":"One receipt appears."}],"checks":["Open a saved '
    'order."]}],"non_goals":["Refunds."],"approach":"Keep the existing layout."}')
RECEIPT_CONTRACT = """\
## Goals and acceptance criteria

### `visible`

- [ ] `The receipt is visible.`
- Kind: `local`
- Scope: Unit

#### Use cases

- Starting state: `A saved order.` Action: `Open the order.` Expected: `One receipt appears.`

## Non-goals

- `Refunds.`

## Verification commands

### `visible`

- `Open a saved order.`
"""
CHECKS_PASS = "At least one check succeeds at the exact head and none fail or remain pending."
REVIEW_PASSES = ("At the exact head the Change is not a draft, has no unresolved review thread or outstanding change request, "
                 "and satisfies the forge review rules.")


def _criterion(name: str, outcome: str, scope: dict[str, Any], kind: str = "local") -> dict[str, Any]:
    return {"id": name, "kind": kind, "outcome": outcome, "scope": scope, "checks": [f"run {name}"],
            "cases": [{"start": f"{name} start", "action": f"{name} action", "expected": f"{name} expected"}]}


def _plan() -> dict[str, Any]:
    """Three Units with one title: `save` depends on `load`, they share `pair`, `help` is unaffected."""
    return {
        "schema_version": 1, "title": "Plan", "has_ui": True,
        "units": [{"id": "save", "title": "Deliver", "depends_on": ["load"]}, {"id": "load", "title": "Deliver", "depends_on": []},
                  {"id": "help", "title": "Deliver", "depends_on": []}],
        "criteria": [_criterion("pair", "Both agree.", {"units": ["load", "save"]}),
                     _criterion("saves", "It saves.", {"units": ["save"]}), _criterion("helps", "It helps.", {"units": ["help"]}),
                     _criterion("quiet", "Nothing is logged.", {"workstream": True}),
                     _criterion("ci", CHECKS_PASS, {"workstream": True}, "forge_checks")],
        "non_goals": ["Undo."], "approach": "Secret plan.",
    }


PLAN_SPEC_TAIL = """\
## Technical approach

UI change: yes

### Assignments

| Criterion | Scope |
| --- | --- |
| `pair` | Shared by `save`, `load` |
| `saves` | Owned by `save` |
| `helps` | Owned by `help` |
| `quiet` | Workstream |
| `ci` | Workstream |

### Approach

```text
Secret plan.
```

## Verification commands

### `pair`

- `run pair`

### `saves`

- `run saves`

### `helps`

- `run helps`

### `quiet`

- `run quiet`

### `ci`

Read from the forge at the exact head, not run locally:

- `run ci`

## Task DAG

1. `save`: `Deliver` (depends on: `load`)
2. `load`: `Deliver` (depends on: none)
3. `help`: `Deliver` (depends on: none)
"""


def _decode(plan: Any) -> typed.Definition:
    return typed.decode_definition(json.dumps(plan).encode())


def _views(plan: Any) -> dict[str, str]:
    """The contract of each Unit of `_plan`, and the two documents of the whole plan."""
    found = _decode(plan)
    return {**{unit: typed.unit_acceptance_view(found, unit) for unit in ("save", "load", "help")},
            "spec": typed.specification_view(found), "all": typed.acceptance_view(found)}


def _edited(edit: Callable[[dict[str, Any]], Any], plan: Any = None) -> dict[str, Any]:
    plan = copy.deepcopy(plan or _plan())
    edit(plan)
    return plan


def _tokens(text: str, kind: str) -> list[Any]:
    from markdown_it import MarkdownIt

    return [token for token in MarkdownIt("commonmark").parse(text) if token.type == kind]


def _headings(text: str) -> list[tuple[str, str]]:
    """``(tag, source)`` of each heading a CommonMark reader sees."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(text)
    return [(token.tag, tokens[i + 1].content) for i, token in enumerate(tokens) if token.type == "heading_open"]


def _code(text: str) -> list[str]:
    """The content of each code span a CommonMark reader sees."""
    return [child.content for token in _tokens(text, "inline") for child in token.children if child.type == "code_inline"]


class TestViews(unittest.TestCase):
    def test_the_documented_example(self):
        found = typed.decode_definition(RECEIPT.encode())
        self.assertEqual(typed.unit_acceptance_view(found, "print"), RECEIPT_CONTRACT)
        self.assertEqual(typed.acceptance_view(found), RECEIPT_CONTRACT)

    def test_each_unit_gets_its_own_shared_and_global_criteria_once(self):
        views = _views(_plan())
        for unit, applicable, others in (("save", ["pair", "saves", "quiet", "ci"], ["help"]),
                                         ("load", ["pair", "quiet", "ci"], ["save", "help"]),
                                         ("help", ["helps", "quiet", "ci"], ["save", "load", "pair"])):
            with self.subTest(unit=unit):
                text = views[unit]
                expected = [("h2", "Goals and acceptance criteria")]
                for name in applicable:
                    expected += [("h3", f"`{name}`"), ("h4", "Use cases")]
                expected += [("h2", "Non-goals"), ("h2", "Verification commands"), *(("h3", f"`{name}`") for name in applicable)]
                self.assertEqual(_headings(text), expected)
                code = _code(text)
                for name in applicable:
                    self.assertEqual([code.count(f"{name} {part}") for part in ("start", "action", "expected")], [1, 1, 1])
                    self.assertEqual(code.count(f"run {name}"), 1)
                self.assertEqual(text.count("Scope: every delivery of the Workstream"), 2)
                for hidden in (*(f"`{other}`" for other in others), "Secret", "Deliver", "depends", "Shared", "Owned", "Plan"):
                    self.assertNotIn(hidden, text)
        self.assertNotIn("Secret", views["all"])
        self.assertNotRegex(views["all"], r"`(save|load|help)`|depends|Shared|Owned")

    def test_a_combined_delivery_gets_each_criterion_of_its_units_once(self):
        definition = typed.decode_definition(json.dumps(_plan()).encode())
        for units, applicable in (({"save", "load"}, ["pair", "saves", "quiet", "ci"]), ({"load", "help"}, ["pair", "helps", "quiet", "ci"]),
                                  ({"help"}, ["helps", "quiet", "ci"])):
            with self.subTest(units=units):
                text = combined_acceptance_view(definition, units)
                named = [name for level, name in _headings(text) if level == "h3"]
                self.assertEqual(named, [f"`{name}`" for name in applicable] * 2)
        self.assertEqual(combined_acceptance_view(definition, {"help"}), typed.unit_acceptance_view(definition, "help"))
        for units in (set(), {"save", "other"}):
            with self.subTest(units=units), self.assertRaisesRegex(typed.DefinitionRefused, "^unit_unknown: "):
                combined_acceptance_view(definition, units)

    def test_the_specification_shows_every_assignment_and_dependency(self):
        views = _views(_plan())
        public, commands = views["all"].split("## Verification commands\n")
        self.assertEqual(views["spec"], f"# `Plan`\n\n{public}{PLAN_SPEC_TAIL}")
        self.assertIn(f"## Verification commands\n{commands}", views["spec"])
        modes = _edited(lambda p: p.update(regression="Test R.", gap_analysis="Gap G.", synthesis="Both S."))
        spec = _views(modes)["spec"]
        for title, text in (("Failing Regression Test", "Test R."), ("Verification Gap Analysis", "Gap G."),
                            ("Arena Synthesis", "Both S.")):
            self.assertIn(f"\n## {title}\n\n```text\n{text}\n```\n", spec)
        self.assertEqual({k: v for k, v in _views(modes).items() if k != "spec"}, {k: v for k, v in views.items() if k != "spec"})

    def test_owned_shared_and_workstream_scope_stay_distinct(self):
        def scoped(scope: dict[str, Any]) -> str:
            text = _views(_edited(lambda p: p["criteria"][0].update(scope=scope)))["spec"]
            return next(line for line in text.splitlines() if line.startswith("| `pair` |"))

        self.assertEqual(scoped({"units": ["load"]}), "| `pair` | Owned by `load` |")
        self.assertEqual(scoped({"units": ["help", "load", "save"]}), "| `pair` | Shared by `save`, `load`, `help` |")
        self.assertEqual(scoped({"workstream": True}), "| `pair` | Workstream |")

    def test_rewording_never_moves_a_criterion_and_reassigning_moves_only_it(self):
        before = _views(_plan())
        for words in ("The forge review and every check of help pass.", "## Unit `help`", "Owned by `help`: global, Workstream",
                      "- [ ] forge_review (depends on: help)", "both   agree"):
            with self.subTest(words=words):
                after = _views(_edited(lambda p, words=words: p["criteria"][0].update(outcome=words)))
                self.assertEqual(after, {name: text.replace("Both agree.", words) for name, text in before.items()}
                                 if "`" not in words else {**after, "help": before["help"]})
                self.assertIn(words, _code(after["save"]))
                self.assertIn("- Kind: `local`\n- Scope: Unit", after["load"])
        moved = _views(_edited(lambda p: p["criteria"][0].update(scope={"units": ["save", "help"]})))
        self.assertEqual((moved["save"], moved["all"]), (before["save"], before["all"]))
        self.assertNotIn("Both agree.", moved["load"])
        self.assertIn("Both agree.", moved["help"])
        self.assertEqual(moved["spec"], before["spec"].replace("Shared by `save`, `load`", "Shared by `save`, `help`"))

    def test_a_dependency_or_title_assigns_nothing(self):
        before = _views(_plan())
        after = _views(_edited(lambda p: (p["units"][2].update(depends_on=["save", "load"], title="pair"),
                                          p["units"][0].update(depends_on=[]))))
        self.assertEqual({**after, "spec": ""}, {**before, "spec": ""})
        self.assertIn("3. `help`: `pair` (depends on: `save`, `load`)", after["spec"])

    def test_checked_facts_cannot_be_changed(self):
        found = _decode(_plan())
        for record, name in ((found, "criteria"), (found.units[0], "depends_on"), (found.criteria[0], "scope"),
                             (found.criteria[0].scope, "units"), (found.criteria[3].scope, "units"),
                             (found.criteria[0].cases[0], "start")):
            with self.subTest(record=type(record).__name__), self.assertRaises(FrozenInstanceError):
                setattr(record, name, None)

    def test_array_order_of_a_set_is_no_difference(self):
        self.assertEqual(_decode(_plan()), _decode(_edited(lambda p: p["criteria"][0]["scope"]["units"].reverse())))

    def test_an_unknown_unit_has_no_view(self):
        found = _decode(_plan())
        for unit in ("", "pair", "Save", "save ", "1", "Deliver"):
            with self.subTest(unit=unit), self.assertRaisesRegex(typed.DefinitionRefused, "^unit_unknown: "):
                typed.unit_acceptance_view(found, unit)

    def test_authored_text_is_shown_exactly_and_stays_inert(self):
        plain = _views(_plan())
        for text in ("# Title", "- [ ] fake", "`tick", "tick`", "a ``b`` c", "```", "``` sh", " padded ", "x | y", "<!-- hide",
                     "</details><h1>x</h1>", "R&amp;D < 3", "[a](b)", "**bold**", "\\", "Action: x. Expected: y.", "é 漢 🧾"):
            def fill(plan: dict[str, Any], text: str = text) -> None:
                first = plan["criteria"][0]
                first.update(outcome=text, checks=[text], cases=[{"start": f"{text} s", "action": f"{text} a", "expected": f"{text} e"}])
                plan.update(title=text, non_goals=[text], approach=f"{text}\n{text}\n\n## Task DAG\n~~~\n{text}")
                plan["units"][1]["title"] = text

            with self.subTest(text=text):
                views = _views(_edited(fill))
                for name, view in views.items():
                    self.assertEqual([h for h in _headings(view) if h[0] != "h1"], [h for h in _headings(plain[name]) if h[0] != "h1"])
                    self.assertEqual(_tokens(view, "html_block"), [])
                    self.assertEqual(len(_tokens(view, "list_item_open")), len(_tokens(plain[name], "list_item_open")))
                self.assertEqual(_code(views["save"]).count(text), 3)
                self.assertEqual([c for c in _code(views["save"]) if c.startswith(text) and c != text], [f"{text} s", f"{text} a", f"{text} e"])
                [fence] = _tokens(views["spec"], "fence")
                self.assertEqual(fence.content, f"{text}\n{text}\n\n## Task DAG\n~~~\n{text}\n")


def _set(*path: Any) -> Callable[[dict[str, Any]], None]:
    """Sets the member at ``path[:-1]`` of a plan to ``path[-1]``."""
    def edit(plan: Any) -> None:
        for step in path[:-2]:
            plan = plan[step]
        plan[path[-2]] = path[-1]

    return edit


def _drop(*path: Any) -> Callable[[dict[str, Any]], None]:
    def edit(plan: Any) -> None:
        for step in path[:-1]:
            plan = plan[step]
        del plan[path[-1]]

    return edit


C, U = "criteria", "units"
OBJECTS: tuple[tuple[Any, ...], ...] = ((), (U, 0), (C, 0), (C, 0, "cases", 0))
STRINGS: tuple[tuple[Any, ...], ...] = (
    ("title",), (U, 0, "title"), (C, 0, "outcome"), (C, 0, "cases", 0, "start"), (C, 0, "cases", 0, "action"),
    (C, 0, "cases", 0, "expected"), (C, 0, "checks", 0), ("non_goals", 0))
TEXTS: tuple[tuple[Any, ...], ...] = (("approach",), ("regression",), ("gap_analysis",), ("synthesis",))
IDS: tuple[tuple[Any, ...], ...] = ((U, 2, "id"), (C, 0, "id"), (C, 0, "scope", "units", 0), (U, 0, "depends_on", 0))


class TestRefusals(unittest.TestCase):
    def refused(self, plan: Any, code: str, *, raw: bool = False) -> str:
        with self.assertRaises(typed.DefinitionRefused) as stop:
            typed.decode_definition(plan if raw else json.dumps(plan).encode())
        reason = str(stop.exception)
        self.assertEqual(reason.partition(":")[0], code, reason)
        return reason

    def test_every_field_is_required_and_no_other_is_known(self):
        for path in OBJECTS:
            target: Any = _plan()
            for step in path:
                target = target[step]
            for name in target:
                with self.subTest(path=path, missing=name):
                    self.assertIn(f"must declare `{name}`", self.refused(_edited(_drop(*path, name)), "definition_field"))
                with self.subTest(path=path, null=name):
                    self.refused(_edited(_set(*path, name, None)), "definition_field")
            with self.subTest(path=path, unknown=True):
                self.assertNotIn("sidecar", self.refused(_edited(_set(*path, "sidecar", "x")), "definition_field"))
        for name in ("regression", "gap_analysis", "synthesis"):
            self.refused(_edited(_set(name, None)), "definition_field")

    def test_wrong_types_are_never_coerced(self):
        for version in (True, 1.0, "1", 2, 0, -1, [1]):
            with self.subTest(version=version):
                self.refused(_edited(_set("schema_version", version)), "definition_field")
        for value in (0, 1, "true", [], {}):
            with self.subTest(has_ui=value):
                self.refused(_edited(_set("has_ui", value)), "definition_field")
        for path in ((U,), (C,), ("non_goals",), (C, 0, "cases"), (C, 0, "checks"), (C, 0, "scope", "units")):
            for value in ([], {}, "save", {"0": "save"}):
                with self.subTest(array=path, value=value):
                    self.refused(_edited(_set(*path, value)), "definition_field")
        for value in ("load", {}, "", [["load"]]):
            with self.subTest(depends_on=value):
                self.refused(_edited(_set(U, 0, "depends_on", value)), "definition_field")
        for whole in ([], [_plan()], "x", 1):
            self.refused(whole, "definition_field")

    def test_strings_are_visible_valid_and_on_one_line(self):
        for path in (*STRINGS, *TEXTS):
            for value in (1, True, ["x"], {"x": "y"}, "", " \t ", "\u200b\u2060", "a\0b", "a\x1b[31mb", "a\ud800b"):
                with self.subTest(path=path, value=value):
                    self.refused(_edited(_set(*path, value)), "definition_field")
        for path in STRINGS:
            for value in ("a\nb", "a\rb", "a\r\nb", "a\u2028b", "a\u2029b", "a\x85b", "a\vb", "a\fb", "a\x1eb", "a\n"):
                with self.subTest(path=path, value=value):
                    self.assertIn("single line", self.refused(_edited(_set(*path, value)), "definition_field"))
        self.refused(_edited(_set(C, 0, "cases", 0, "expected", "...")), "definition_field")
        _decode(_edited(_set("approach", "a\r\n\tb\n")))

    def test_ids_are_canonical_slugs(self):
        for path in IDS:
            for value in ("Save", " save", "save ", "sa_ve", "-save", "save-", "s" * 65, "sáve", "a/b", 1):
                with self.subTest(path=path, value=value):
                    self.refused(_edited(_set(*path, value)), "definition_field")
        self.assertIn("### `7`", typed.acceptance_view(_decode(_edited(_set(C, 0, "id", "7")))))

    def test_scope_is_declared_exactly_once(self):
        for scope in ({}, {"units": ["load"], "workstream": True}, {"workstream": False}, {"workstream": 1}, {"workstream": "true"},
                      {"units": ["load"], "note": "x"}, {"unit": "load"}, {"units": ["load", "load"]}, {"units": []}, "load", ["load"]):
            with self.subTest(scope=scope):
                self.assertIn("criteria[0].scope", self.refused(_edited(_set(C, 0, "scope", scope)), "definition_field"))
        apparent = _edited(lambda p: (p[C][1].update(outcome="Unit save owns this."), p[C][1].pop("scope")))
        self.refused(apparent, "definition_field")

    def test_kinds_are_closed_and_forge_outcomes_fixed(self):
        self.assertEqual(FORGE_OUTCOMES, {"forge_checks": CHECKS_PASS, "forge_review": REVIEW_PASSES})
        self.assertEqual(set(FORGE_OUTCOMES), set(DEFERRED_CRITERIA_KINDS))
        for kind in ("forge", "Local", "local ", "forge_checks:lint", 1, []):
            with self.subTest(kind=kind):
                self.refused(_edited(_set(C, 0, "kind", kind)), "definition_field")
        for kind, outcome in FORGE_OUTCOMES.items():
            for other in ("lint passes", outcome.lower(), outcome[:-1], outcome + " "):
                with self.subTest(kind=kind, outcome=other):
                    self.assertIn(outcome, self.refused(_edited(lambda p, k=kind, o=other: p[C][4].update(kind=k, outcome=o)),
                                                        "definition_field"))
        review = _views(_edited(lambda p: p[C][4].update(kind="forge_review", outcome=REVIEW_PASSES)))["help"]
        self.assertIn(f"- [ ] `{REVIEW_PASSES}`\n- Kind: `forge_review`\n", review)

    def test_identities_and_outcomes_are_never_repeated(self):
        for path, value in (((U, 2, "id"), "save"), ((C, 2, "id"), "pair"), ((C, 2, "outcome"), "Both agree."),
                            ((C, 3, "outcome"), "It helps.")):
            with self.subTest(path=path):
                self.refused(_edited(_set(*path, value)), "definition_duplicate")
        _decode(_edited(_set(C, 2, "outcome", "both agree.")))  # another text: equality is exact, never a judgment

    def test_references_resolve_and_dependencies_end(self):
        self.refused(_edited(_set(C, 0, "scope", {"units": ["load", "gone"]})), "definition_reference")
        self.refused(_edited(_set(U, 0, "depends_on", ["gone"])), "definition_reference")
        self.refused(_edited(_set(U, 0, "depends_on", ["load", "load"])), "definition_field")
        for needs in (["save"], ["save", "load", "help"]):
            self.refused(_edited(_set(U, 0, "depends_on", needs)), "definition_cycle")
        self.refused(_edited(_set(U, 1, "depends_on", ["save"])), "definition_cycle")

    def test_every_graph_of_three_units(self):
        ids = ("save", "load", "help")
        edges = [(a, b) for a in ids for b in ids if a != b]
        for chosen in itertools.chain.from_iterable(itertools.combinations(edges, n) for n in range(7)):
            # Acyclic exactly when some order of the three lists every prerequisite first.
            ends = any(all(order.index(b) < order.index(a) for a, b in chosen) for order in itertools.permutations(ids))
            plan = _edited(lambda p, chosen=chosen: [u.update(depends_on=[b for a, b in chosen if a == u["id"]]) for u in p[U]])
            with self.subTest(edges=chosen):
                if ends:
                    _decode(plan)
                else:
                    self.refused(plan, "definition_cycle")

    def test_a_task_dag_and_a_definition_accept_the_same_graphs(self):
        ids, accepted = ("save", "load", "help"), 0
        for chosen in itertools.product((False, True), repeat=9):
            needs = {a: [b for b, edge in zip(ids, chosen[3 * i:3 * i + 3], strict=True) if edge] for i, a in enumerate(ids)}
            ends = any(all(order.index(b) < order.index(a) for a in ids for b in needs[a]) for order in itertools.permutations(ids))
            accepted += ends
            plan = _edited(lambda p, needs=needs: [u.update(depends_on=needs[u["id"]]) for u in p[U]])
            dag = "## Task DAG\n" + "".join(f"- `{a}`: x (depends on: {', '.join(needs[a]) or 'none'})\n" for a in ids)
            with self.subTest(needs=needs):
                if ends:
                    self.assertEqual({u.id: u.depends_on for u in _decode(plan).units}, {a: frozenset(needs[a]) for a in ids})
                    self.assertEqual(parse_task_dag(dag), [(n, a, [ids.index(b) + 1 for b in needs[a]]) for n, a in enumerate(ids, 1)])
                else:
                    self.refused(plan, "definition_cycle")
                    self.assertIsNone(parse_task_dag(dag))
        self.assertEqual(accepted, 25)

    def test_unit_limit_and_a_long_chain(self):
        def chain(count: int) -> dict[str, Any]:
            return {**_plan(), "criteria": [_criterion("all", "Done.", {"workstream": True})],
                    "units": [{"id": f"u{i}", "title": "x", "depends_on": [f"u{i + 1}"] if i + 1 < count else []} for i in range(count)]}

        self.assertEqual(len(_decode(chain(200)).units), 200)
        self.refused(chain(201), "definition_units")

    def test_every_unit_has_a_local_outcome(self):
        def only_forge(plan: dict[str, Any]) -> None:
            del plan[C][2:4]

        self.assertIn("units[2]", self.refused(_edited(only_forge), "definition_unit_empty"))
        self.refused(_edited(lambda p: (only_forge(p), p[C][2].update(scope={"units": ["help"]}))), "definition_unit_empty")
        _decode(_edited(lambda p: p[C].pop(2)))  # the local Workstream constraint applies to `help` too

    def test_ambiguous_or_unreadable_json(self):
        text = RECEIPT.encode()
        twice = text.replace(b'"units":["print"]', b'"units":["print"],"units":["print"]')
        for name, raw, code in (
                ("empty", b"", "definition_unreadable"), ("blank", b" \n", "definition_unreadable"),
                ("utf-8", text + b"\xff", "definition_unreadable"), ("large", text + b" " * DOCUMENT_MAX_BYTES, "definition_unreadable"),
                ("cut short", text[:-1], "definition_json"), ("trailing", text + b"{}", "definition_json"),
                ("byte order mark", b"\xef\xbb\xbf" + text, "definition_json"), ("same member twice", twice, "definition_json"),
                ("deep", b"[" * 200_000, "definition_json"), ("raw NUL", text.replace(b"Receipt", b"Rec\0ipt"), "definition_json"),
                *((number, text.replace(b'"schema_version":1', b'"schema_version":' + number.encode()), "definition_json")
                  for number in ("NaN", "Infinity", "-Infinity", "9" * 5000, "01"))):
            with self.subTest(name):
                self.refused(raw, code, raw=True)

    def test_private_verification_material_is_refused_everywhere_and_never_repeated(self):
        for path in (*STRINGS, *TEXTS, (C, 0, "id")):
            for value in ("see-holdout-late", "hold\u200bout/late"):
                with self.subTest(path=path, value=value):
                    reason = self.refused(_edited(_set(*path, value)), "definition_references_private_material")
                    self.assertNotIn("late", reason)


class TestLineage(unittest.TestCase):
    def test_an_outcome_keeps_its_id_and_a_retired_id_stays_retired(self):
        first = _decode(_plan())
        reworded = _decode(_edited(_set(C, 0, "outcome", "They agree.")))
        dropped = _decode(_edited(_drop(C, 0)))
        rekeyed = _decode(_edited(_set(C, 0, "id", "couple")))
        added = _decode(_edited(_set(C, 0, _criterion("new", "Another promise.", {"units": ["load"]}))))
        for name, new, earlier in (("first version", first, []), ("unchanged", first, [first]), ("reworded", reworded, [first]),
                                   ("dropped", dropped, [first, reworded]), ("added", added, [first, dropped]),
                                   ("worded back", first, [first, reworded])):
            with self.subTest(name):
                typed.check_lineage(new, earlier)
        for name, new, earlier in (("another ID", rekeyed, [first]), ("another ID later", rekeyed, [first, dropped]),
                                   ("retired ID", reworded, [first, dropped]), ("retired whole", first, [first, dropped])):
            with self.subTest(name), self.assertRaisesRegex(typed.DefinitionRefused, "^definition_lineage: "):
                typed.check_lineage(new, earlier)


def _command() -> Any:
    spec = importlib.util.spec_from_file_location("define_outcomes_typed", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COMMAND = _command()
BUSY = "views_busy: another command is writing the documents of this directory. Nothing was changed; try again when it is done."


class TestCommand(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "secret-run"
        self.dir.mkdir()
        self.write(_plan())

    def write(self, plan: Any) -> None:
        (self.dir / "definition.json").write_text(json.dumps(plan))

    def run_command(self, *argv: str, stdin: bytes = b"") -> tuple[int, str, str]:
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8") for _ in range(2))
        with mock.patch.multiple(sys, stdin=io.TextIOWrapper(io.BytesIO(stdin)), stdout=out, stderr=err):
            code = COMMAND.main(list(argv))
        texts = []
        for stream in (out, err):
            stream.flush()
            texts.append(stream.buffer.getvalue().decode())
        return code, texts[0], texts[1]

    def state(self) -> dict[str, Any]:
        return {p.name: (p.lstat().st_mtime_ns, p.lstat().st_ino, p.lstat().st_nlink, p.read_bytes() if p.is_file() else None)
                for p in self.dir.iterdir()}

    def refused(self, action: str, needle: str) -> None:
        before = self.state()
        code, out, err = self.run_command(action, str(self.dir))
        self.assertEqual((code, out, needle in err, err.startswith("refused: ")), (1, "", True, True), err)
        self.assertNotIn("secret", err)
        self.assertEqual(self.state(), before, "a refusal changes nothing and leaves no other file")

    def test_the_public_commands_in_fresh_processes(self):
        def run(*argv: str, stdin: str = "") -> tuple[int, str, str]:
            done = subprocess.run([sys.executable, "-B", str(TOOL), *argv], input=stdin, capture_output=True, text=True, timeout=60)
            return done.returncode, done.stdout, done.stderr

        self.assertEqual(run("validate", stdin=RECEIPT), (0, "valid\n", ""))
        self.assertEqual(run("public", "print", stdin=RECEIPT), (0, RECEIPT_CONTRACT, ""))
        (self.dir / "definition.json").write_text(RECEIPT)
        self.assertEqual(run("render-definition", str(self.dir))[::2], (0, ""))
        self.assertEqual(run("check-definition", str(self.dir))[::2], (0, ""))
        self.assertEqual((self.dir / "acceptance.md").read_text(), RECEIPT_CONTRACT)
        code, out, err = run("validate", stdin=RECEIPT.replace('"scope":{"units":["print"]},', ""))
        self.assertEqual((code, out, err), (1, "", "refused: definition_field: criteria[0] must declare `scope`.\n"))

    def test_stdin_refusals_print_no_result_and_repeat_nothing(self):
        plan = json.dumps(_plan()).encode()
        for argv, stdin in ((("validate",), b""), (("validate",), plan.replace(b'"saves"', b'"/secret/X"')),
                            (("public", "secret"), plan), (("public", "save"), plan.replace(b'"has_ui"', b'"secret"')),
                            (("public", "save"), plan + b" " * DOCUMENT_MAX_BYTES)):
            with self.subTest(argv=argv):
                code, out, err = self.run_command(*argv, stdin=stdin)
                self.assertEqual((code, out, err.startswith("refused: "), "secret" in err), (1, "", True, False), err)

    def test_a_unit_contract_is_printed_whole_up_to_the_document_limit(self):
        def receipt(outcome: str) -> bytes:
            return RECEIPT.replace("The receipt is visible.", outcome).encode()

        too_large = (1, "", "refused: view_too_large: the contract of this Unit would be larger than 1 MiB.\n")
        self.assertEqual(self.run_command("public", "print", stdin=receipt("Receipt " + "`" * 400_000)), too_large)
        for wide, ticks in ((0, 340_000), (100_000, 280_000)):  # quoting repeats the run of ticks before and after the text
            def contract(fill: int, wide: int = wide, ticks: int = ticks) -> tuple[str, str]:
                text, quote = "a" + "é" * wide + "`" * ticks + "a" * fill, "`" * (ticks + 1)
                return text, RECEIPT_CONTRACT.replace("`The receipt is visible.`", f"{quote}{text}{quote}")

            for size in (1_048_575, 1_048_576, 1_048_577):
                text, expected = contract(size - len(contract(0)[1].encode()))
                with self.subTest(wide=wide, size=size):
                    self.assertEqual(len(expected.encode()), size)
                    found = self.run_command("public", "print", stdin=receipt(text))
                    self.assertTrue(found == ((0, expected, "") if size <= 1_048_576 else too_large), found[::2])

    def test_only_the_documents_a_command_generates_count_for_its_limit(self):
        self.run_command("render-definition", str(self.dir))
        plan = _edited(_set(C, 2, "outcome", "`" * 400_000))  # of `help` alone
        self.write(plan)
        for action in ("render-definition", "check-definition"):
            self.refused(action, "view_too_large: spec.md would be larger than 1 MiB.")
        stdin, small = json.dumps(plan).encode(), _views(_plan())
        self.assertEqual(self.run_command("validate", stdin=stdin), (0, "valid\n", ""))
        for unit in ("save", "load"):
            self.assertEqual(self.run_command("public", unit, stdin=stdin), (0, small[unit], ""))
        self.assertEqual(self.run_command("public", "help", stdin=stdin)[:2], (1, ""))

    def test_render_and_check_follow_the_definition_only(self):
        self.refused("check-definition", "view_differs: spec.md")
        for _ in range(2):
            self.assertEqual(self.run_command("render-definition", str(self.dir))[0], 0)
        expected = _views(_plan())
        self.assertEqual({p.name: p.read_text() for p in self.dir.glob("*.md")}, {"spec.md": expected["spec"], "acceptance.md": expected["all"]})
        self.assertEqual(len(self.state()), 3)
        before = self.state()
        self.assertEqual(self.run_command("check-definition", str(self.dir))[0], 0)
        self.assertEqual(self.state(), before)
        for name in ("spec.md", "acceptance.md"):
            whole = (self.dir / name).read_bytes()
            for edited in (whole + b"\n", whole.replace(b"Both agree.", b"Both agree!"), whole.replace(b"\n", b"\r\n"), b""):
                with self.subTest(name=name, edited=edited[-20:]):
                    (self.dir / name).write_bytes(edited)
                    self.refused("check-definition", f"view_differs: {name}")
            (self.dir / name).write_bytes(whole)
        self.write(_edited(_set(C, 0, "scope", {"units": ["load"]})))  # assignment only: the public text stays
        self.refused("check-definition", "view_differs: spec.md")

    def test_invalid_or_unsafe_input_keeps_the_last_good_views(self):
        self.run_command("render-definition", str(self.dir))
        source = self.dir / "definition.json"
        self.write(_edited(_drop(C, 0, "scope")))
        self.refused("render-definition", "definition_field: criteria[0] must declare `scope`")
        source.write_bytes(b"\xff")
        self.refused("render-definition", "definition.json is not valid UTF-8")
        self.write(_edited(_set("approach", "`" * (DOCUMENT_MAX_BYTES // 2))))
        self.refused("render-definition", "view_too_large: spec.md")
        elsewhere = self.dir.parent / "elsewhere.json"
        elsewhere.write_text(json.dumps(_plan()))
        for make in (lambda: None, lambda: source.symlink_to(elsewhere), lambda: os.mkfifo(source)):
            source.unlink(missing_ok=True)
            make()
            for action in ("render-definition", "check-definition"):
                self.refused(action, "definition_unreadable: definition.json ")

    def test_one_unusable_view_leaves_the_other_alone(self):
        self.run_command("render-definition", str(self.dir))
        self.write(_edited(_set(C, 0, "outcome", "They agree.")))
        for name in ("spec.md", "acceptance.md"):
            view = self.dir / name
            good = view.read_bytes()
            view.unlink()
            view.symlink_to(self.dir / "definition.json")
            self.refused("render-definition", "views_unwritable")
            view.unlink()
            view.write_bytes(good)

    def test_a_failure_at_any_write_restores_both_views(self):
        for existing in (True, False):
            for call, failing in itertools.product(("fsync", "replace", "link"), (1, 2)):
                real = getattr(os, call)
                calls: list[Any] = []

                def fail(*args: Any, real: Any = real, calls: list[Any] = calls, failing: int = failing, **kw: Any) -> Any:
                    calls.append(args)
                    if len(calls) == failing:
                        raise OSError(28, "secret")
                    return real(*args, **kw)

                with self.subTest(existing=existing, call=call, failing=failing):
                    for view in self.dir.glob("*.md"):
                        view.unlink()
                    self.write(_plan())
                    if existing:
                        self.run_command("render-definition", str(self.dir))
                    self.write(_edited(_set(C, 0, "outcome", "They agree.")))
                    with mock.patch.object(os, call, fail):
                        self.refused("render-definition", "views_unwritable")
                    self.assertGreaterEqual(len(calls), failing)

    def reworded(self, *existing: str) -> None:
        """Only the views ``existing`` are there, from `_plan`; the definition now words an outcome otherwise."""
        self.write(_plan())
        self.run_command("render-definition", str(self.dir))
        for name in {"spec.md", "acceptance.md"} - set(existing):
            (self.dir / name).unlink()
        self.write(_edited(_set(C, 0, "outcome", "They agree.")))

    def test_a_refusal_after_the_views_moved_restores_both(self):
        files = COMMAND._load("foundation.run_files")
        real, replace, source = files.observe_public_document, os.replace, self.dir / "definition.json"
        for existing in ((), ("spec.md",), ("acceptance.md",), ("spec.md", "acceptance.md")):
            for nth, name, needle in ((1, "spec.md", "view_differs: spec.md"), (1, "acceptance.md", "view_differs: acceptance.md"),
                                      (3, "definition.json", "definition_changed: ")):
                reads: list[str] = []

                def fail_once(directory: Path, read: str, reads: list[str] = reads, name: str = name, nth: int = nth) -> Any:
                    reads.append(read)
                    if read == name and reads.count(name) == nth:
                        raise OSError(5, "secret")
                    return real(directory, read)

                with self.subTest(existing=existing, unreadable=name):
                    self.reworded(*existing)
                    with mock.patch.object(files, "observe_public_document", fail_once):
                        self.refused("render-definition", needle)
                    self.assertGreaterEqual(reads.count(name), nth)
            for nth in (1, 2):
                moves: list[Any] = []

                def invalidate(*args: Any, moves: list[Any] = moves, nth: int = nth, **kw: Any) -> None:
                    replace(*args, **kw)
                    moves.append(args)
                    if len(moves) == nth:
                        source.write_bytes(b"{")

                with self.subTest(existing=existing, invalid_after_move=nth):
                    self.reworded(*existing)
                    before = self.state()
                    with mock.patch.object(os, "replace", invalidate):
                        code, out, err = self.run_command("render-definition", str(self.dir))
                    self.assertEqual((code, out, err), (1, "", "refused: definition_changed: definition.json changed meanwhile.\n"))
                    self.assertEqual(source.read_bytes(), b"{")
                    after = self.state()
                    self.assertEqual({**after, source.name: None}, {**before, source.name: None})

    def test_a_refusal_never_undoes_another_writer(self):
        replace, theirs = os.replace, b"written meanwhile"

        def in_place(view: Path) -> None:
            view.write_bytes(theirs)

        def new_file(view: Path) -> None:
            (self.dir / "other").write_bytes(theirs)
            replace(self.dir / "other", view)

        def same_text(view: Path) -> None:
            (self.dir / "other").write_bytes(view.read_bytes())
            replace(self.dir / "other", view)

        for existing in ((), ("spec.md", "acceptance.md")):
            for edited, at, write in itertools.chain(
                    itertools.product(("spec.md", "acceptance.md"), (2,), (in_place, new_file, same_text, Path.unlink)),
                    (("acceptance.md", 1, new_file),)):
                moves: list[Any] = []
                kept: list[Any] = []
                view = self.dir / edited

                def meddle(*args: Any, moves: list[Any] = moves, kept: list[Any] = kept, view: Path = view, at: int = at,
                           write: Callable[[Path], None] = write, **kw: Any) -> None:
                    replace(*args, **kw)
                    moves.append(args)
                    if len(moves) == at:
                        write(view)
                        kept.append(self.state().get(view.name))
                        (self.dir / "definition.json").write_bytes(b"{")

                with self.subTest(existing=existing, edited=edited, at=at, write=write.__name__):
                    self.reworded(*existing)
                    other = ({"spec.md", "acceptance.md"} - {edited}).pop()
                    before = self.state()
                    with mock.patch.object(os, "replace", meddle):
                        self.assertEqual(self.run_command("render-definition", str(self.dir))[0], 1)
                    after = self.state()
                    self.assertEqual((after.get(edited), after.get(other)), (kept[0], before.get(other)))
                    self.assertLessEqual(set(after), {"definition.json", "spec.md", "acceptance.md"})

    def test_no_other_render_writes_until_a_render_is_done_or_undone(self):
        replace, unlink, newer = os.replace, os.unlink, _edited(_set(C, 0, "outcome", "Newer."))
        views = ("spec.md", "acceptance.md")

        def in_process() -> tuple[int, str, str]:
            with mock.patch.multiple(os, replace=replace, unlink=unlink):
                return self.run_command("render-definition", str(self.dir))

        def in_new_process() -> tuple[int, str, str]:
            done = subprocess.run([sys.executable, "-B", str(TOOL), "render-definition", str(self.dir)], capture_output=True,
                                  text=True, timeout=60)
            return done.returncode, done.stdout, done.stderr

        for existing, overtaken in itertools.product(((), ("spec.md",), ("acceptance.md",), views), (True, False)):
            steps: list[str] = []
            peers: list[tuple[int, str, str]] = []

            def step(name: str, steps: list[str] = steps, peers: list[Any] = peers, overtaken: bool = overtaken) -> None:
                """Before each view is moved (1, 2) or undone (3, 4), which is after the check that it may be undone."""
                if name in views:
                    steps.append(name)
                    if len(steps) == 2 and overtaken:
                        self.write(newer)
                    peers.append(in_new_process() if len(steps) == 3 else in_process())

            def move(source: str, name: str, step: Callable[[str], None] = step, **kw: Any) -> None:
                step(name)
                replace(source, name, **kw)

            def remove(name: str, step: Callable[[str], None] = step, **kw: Any) -> None:
                step(name)
                unlink(name, **kw)

            with self.subTest(existing=existing, overtaken=overtaken):
                self.reworded(*existing)
                before = self.state()
                with mock.patch.multiple(os, replace=move, unlink=remove):
                    code, _, err = self.run_command("render-definition", str(self.dir))
                self.assertEqual(peers, [(1, "", f"refused: {BUSY}\n")] * len(steps))
                self.assertEqual((code, steps), (1, [*views, *views]) if overtaken else (0, [*views]), err)
                if overtaken:
                    self.assertEqual({**self.state(), "definition.json": None}, {**before, "definition.json": None})
                    self.assertEqual(self.run_command("render-definition", str(self.dir))[0], 0, "a later attempt succeeds")
                self.assertEqual(self.run_command("check-definition", str(self.dir))[0], 0)
                self.assertEqual(set(self.state()), {"definition.json", *views})

    def test_only_a_render_that_can_undo_excludes_others_and_only_in_its_directory(self):
        self.run_command("render-definition", str(self.dir))
        other = self.dir.parent / "other"
        other.mkdir()
        (other / "definition.json").write_text(json.dumps(_plan()))
        held = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        for action in ("render-definition", "render"):
            self.refused(action, BUSY)
        self.assertEqual(self.run_command("check-definition", str(self.dir))[0], 0)
        self.assertEqual(self.run_command("render-definition", str(other))[0], 0)
        fcntl.flock(held, fcntl.LOCK_SH)  # as `render` does: it undoes nothing, so two of them may overlap
        self.refused("render-definition", BUSY)
        self.assertEqual(self.run_command("render", str(self.dir))[::2], (0, ""))

    def undo_fails(self, stuck: tuple[str, ...], second_move: bool) -> str:
        """The diagnostic of a render refused after its first or second move, when the views ``stuck`` cannot be undone."""
        replace, unlink = os.replace, os.unlink

        def move(source: str, name: str, **kw: Any) -> None:
            if source.endswith(".previous") and name in stuck or name == "acceptance.md" and not second_move:
                raise OSError(5, "secret")
            replace(source, name, **kw)
            (self.dir / "definition.json").write_bytes(b"{")

        def remove(name: str, **kw: Any) -> None:
            if name in stuck:
                raise OSError(5, "secret")
            unlink(name, **kw)

        with mock.patch.multiple(os, replace=move, unlink=remove):
            code, out, err = self.run_command("render-definition", str(self.dir))
        self.assertEqual((code, out, "secret" in err, "definition_changed: " in err), (1, "", False, second_move), err)
        return err

    def test_what_cannot_be_undone_is_reported_as_it_is(self):
        views = ("spec.md", "acceptance.md")
        for existing, (stuck, second_move) in itertools.product(
                ((), ("spec.md",), ("acceptance.md",), views), ((("spec.md",), False), (("spec.md",), True), (views, True))):
            with self.subTest(existing=existing, stuck=stuck, second_move=second_move):
                self.reworded(*existing)
                before = {name: (self.dir / name).read_bytes() for name in existing}
                err = self.undo_fails(stuck, second_move)
                self.assertEqual(err.count("views_unrestored"), len(stuck), err)
                for name in stuck:
                    self.assertIn("They agree.", (self.dir / name).read_text())
                    backups = list(self.dir.glob(f".{name}.*"))
                    self.assertEqual([p.read_bytes() for p in backups], [before[name]] if name in before else [])
                    what = f"put back. Its previous version is kept beside it as {backups[0].name}." if backups else \
                        "removed. There was no such document before, so there is no backup."
                    self.assertIn(f"refused: views_unrestored: {name} could not be {what}\n", err)
                undone = {p.name: p.read_bytes() for p in self.dir.glob("*.md") if p.name not in stuck}
                self.assertEqual(undone, {name: raw for name, raw in before.items() if name not in stuck}, "the other is undone")
                for left in self.dir.iterdir():
                    left.unlink()

    def test_a_definition_that_changes_meanwhile_is_refused(self):
        files = COMMAND._load("foundation.run_files")
        real, newer = files.read_public_document, json.dumps(_edited(_set("title", "Newer")))
        self.run_command("render-definition", str(self.dir))
        for action, at, needle in (("render-definition", 2, "views_unwritable"), ("check-definition", 4, "definition_changed")):
            reads: list[str] = []

            def overtaken(directory: Path, name: str, reads: list[str] = reads, at: int = at) -> Any:
                reads.append(name)
                return (newer, "") if len(reads) == at else real(directory, name)

            with self.subTest(action), mock.patch.object(files, "read_public_document", overtaken):
                self.refused(action, needle)

    def test_private_scenario_names_are_refused_and_never_named(self):
        private = self.dir / "holdout" / "group"
        private.mkdir(parents=True)
        (private / "secret-late.md").write_text("x")
        self.assertEqual(self.run_command("render-definition", str(self.dir))[0], 0)
        self.write(_edited(_set("approach", "Covers secret-late.md too.")))
        for action in ("render-definition", "check-definition"):
            self.refused(action, "definition_references_private_material")
        self.write(_plan())
        (private / "link").symlink_to(self.dir)
        self.refused("render-definition", "documents_unverifiable")

    def test_usage_errors_never_quote_the_arguments(self):
        for argv in (["validate", "/secret"], ["public"], ["render-definition"], ["check-definition", "/a", "/secret"]):
            err = io.StringIO()
            with mock.patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as stop:
                COMMAND.main(argv)
            self.assertEqual((stop.exception.code, "secret" in err.getvalue()), (2, False), argv)


PACKAGE = "verification.definition"
RECORDS = frozenset({"Definition", "Unit", "UnitScope", "WorkstreamScope", "UseCase", "Criterion"})
# What each module may import: no Markdown reader, legacy document rule, model, store or process, and no pattern matching.
ALLOWED = {
    "__init__": {".assignment", ".decode", ".model", ".rules", ".submission", ".views"},
    "model": {"dataclasses", "typing"},
    "decode": {"json", "unicodedata", "collections.abc", "typing", "...foundation.run_files", "...foundation.validators",
               "...foundation.vocabulary", ".model", ".rules"},
    "rules": {"collections.abc", "...foundation.validators", ".model"},
    "views": {"collections.abc", "itertools", ".model"},
    "submission": {"collections.abc", "dataclasses", "hashlib", "json", "typing", "...foundation.run_files", ".decode", ".model",
                   ".rules", ".views"},
    "assignment": {"collections.abc", "dataclasses", "enum", "hashlib", "typing", ".model", ".submission", ".views"},
}


def _imported(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return found - {"__future__"}


def _built_records(source: str) -> list[str]:
    """Calls that make a definition record without `decode_definition`: its class by any imported name, or a copy."""
    aliases = {local: name for local, name in arch._import_aliases(ast.parse(source)).items()
               if "definition" in name.split(".") or name.startswith(".model.")}
    built = []
    for call, name in arch._resolved_calls(source):
        head, last = arch._dotted(call.func).partition(".")[0], name.rsplit(".", 1)[-1]
        if head in aliases and last in RECORDS or aliases and (name in {"dataclasses.replace", "copy.replace"} or last == "__new__"):
            built.append(f"{call.lineno}: {last}")
    return built


class TestBoundary(unittest.TestCase):
    """A decision takes checked facts: only `decode` makes them and no view or narrative is read to decide."""

    def test_the_package_imports_nothing_that_could_guess_read_or_run(self):
        folder = arch.SRC_PKG / "verification" / "definition"
        self.assertEqual({p.stem: _imported(p.read_text()) for p in folder.glob("*.py")}, ALLOWED)
        for path in folder.glob("*.py"):
            self.assertEqual(arch._report_io_calls(path.read_text()), [])
        self.assertNotEqual(_imported("def f():\n    from ..use_cases import has_use_cases\n") - ALLOWED["views"], set())

    def test_the_initializer_only_re_exports(self):
        # It has no mutation target, so it may hold nothing a mutant could change.
        def others(source: str) -> list[str]:
            tree = ast.parse(source)
            return [ast.unparse(node) for node in tree.body[ast.get_docstring(tree) is not None:]
                    if not (isinstance(node, ast.ImportFrom) and (node.module == "__future__" or node.level == 1 and all(
                        name.asname == name.name for name in node.names)))]

        source = arch._source(PACKAGE)
        self.assertEqual(others(source), [])
        exports = "from .decode import decode_definition as decode_definition\nfrom .model import Unit as Unit\n"
        for head in ("", '"""Doc."""\n', "from __future__ import annotations\n", '"""Doc."""\nfrom __future__ import annotations\n'):
            with self.subTest(head=head):
                self.assertEqual(others(head + exports), [])
            for extra in ("STRICT = True", "def admit(d):\n    return d is not None", "from .decode import T", "import json", "1", "b'x'"):
                for text in (f"{head}{extra}\n{exports}", f"{head}{exports}{extra}\n", f"{head}{exports}{extra}\n{exports}"):
                    with self.subTest(text=text):
                        self.assertEqual(others(text), [ast.unparse(ast.parse(extra))])

    def test_only_the_decoder_builds_records(self):
        users = {name for name, scan in arch.SCANS.items() if any(dep.startswith(PACKAGE) for dep in scan.top | scan.lazy)}
        self.assertIn(f"{PACKAGE}.views", users)
        found = {name: _built_records(arch._source(name)) for name in users - {f"{PACKAGE}.decode"}}
        self.assertEqual({name: calls for name, calls in found.items() if calls}, {})
        self.assertEqual(_built_records(TOOL.read_text()), [])
        self.assertTrue(_built_records(arch._source(f"{PACKAGE}.decode")))

    def test_the_scan_catches_unchecked_facts_and_admits_a_renderer(self):
        for caller in ("from .definition.model import Definition\nadmit(Definition(**yaml))\n",
                       "from .definition import model as m\nm.UnitScope(frozenset(text.split()))\n",
                       "from .model import Criterion as C\nC('a', *guess(spec))\n",
                       "import dataclasses\nfrom .definition import decode_definition\ndataclasses.replace(d, units=())\n"):
            with self.subTest(caller=caller):
                self.assertEqual(len(_built_records(caller)), 1)
        for renderer in ("from .definition import Definition\ndef show(d: Definition) -> str:\n    return str(d.title)\n",
                         "from .other import Unit\nUnit('x')\n"):
            self.assertEqual(_built_records(renderer), [])


if __name__ == "__main__":
    unittest.main()
