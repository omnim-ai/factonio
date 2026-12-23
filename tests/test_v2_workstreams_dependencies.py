"""`/v2` Unit dependency plans and Queued reasons (`projections/dependencies.py` pure core, the per-workstream
`spec.md` input of `workstream_grains.spec_input` and both `GET /v2/workstreams` reads): the Task DAG contract, the
Build-slug-only matching, fail-closed plans, first-proven reasons, schema invariants, list/detail parity, warm
freshness and read-only reads."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import summaries  # noqa: E402
from factonio.projections import dependencies as deps  # noqa: E402
from factonio.projections import memo  # noqa: E402
from factonio.projections import workstreams as ws  # noqa: E402
from tests.test_v2_workstreams import (  # noqa: E402
    API, T0, _card, _changed, _client, _facts, _fixtures, _home, _pr, _schemas, enrichment_snapshot,
)

DAG = ("# T\n## Goals\n- [ ] x\n## Task DAG\n1. `core`: the core (depends on: none)\n"
       "2. `cli`: the CLI; rigor: high recommended (depends on: 1)\n\n"
       "3. `docs`: the docs (depends on: `core`)\n4. `later`: never spawned (depends on: 2, docs)\n## After\nprose\n")
# Reviewers' malformed entries: each, appended to `DAG`'s four nodes, leaves four parsable nodes; the last five lack
# a valid list marker. `NOT_ENTRIES` are lines the strict format rejects although no entry in them looks broken.
MALFORMED_FIFTH = ("   5. extra: missing backticks and dependency clause", "   - extra: missing backticks and dependency clause",
                   "   5. `extra` missing colon and dependency clause",
                   "   5. extra: broken dependency clause (depends on 1)",
                   "   `extra`: fifth deliverable (depends on: 1)", "   5 `extra`: fifth deliverable (depends on: 1)",
                   "   5: `extra`: fifth deliverable (depends on: 1)", "   `extra`: fifth deliverable",
                   "   5 `extra`: fifth deliverable (depends 1)")
NOT_ENTRIES = ("   plain prose under the last item", "   - a sub-bullet under the last item", "Top-level prose",
               "   ## An indented heading under the last item")
# A fence inside the section is no entry either, so a node or prose it hides rejects the plan.
FENCED = ("```\n5. `hidden`: fifth deliverable (depends on: missing)\n```",
          "~~~\n5. `hidden`: fifth deliverable (depends on: missing)\n~~~", "```\nfenced prose\n```")
MIXED_BULLETS = DAG.replace("1. `core`", "- `core`").replace("2. `cli`", "* `cli`").replace("3. `docs`", "+ `docs`") \
    .replace("4. `later`", "- `later`")
ONE, MANY = "Waiting for this Unit to finish its Build:", "Waiting for these Units to finish their Build:"
VERIFY, UNKNOWN = "Its Build passed. Verify hasn't started yet.", "We don't know why this Unit is queued."


def _dag(*items: str, head: str = "## Task DAG\n") -> str:
    return head + "".join(f"{item}\n" for item in items)


def _detail(cards: list[dict[str, Any]], spec: Optional[str] = DAG, planned: Any = 4) -> dict[str, Any]:
    return ws.project_workstream(_facts(cards, spec_text=spec, meta={"planned_units": planned}))


def _units(detail: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {u["title"]: u for u in detail["units"]}


def _reasons(detail: dict[str, Any]) -> dict[str, Any]:
    return {u["title"]: u["queue_reason"] for u in detail["units"]}


def _four() -> list[dict[str, Any]]:
    """``core`` building, ``cli`` a todo Build waiting on it, ``docs`` a finished Build no Verify picked up and a
    follow-up outside the plan titled like the planned ``cli`` Unit."""
    return [_card("t_core", "build", "running", T0, unit="core", pr=_pr(1), title="Core"),
            _card("t_cli", "build", "todo", T0 + 1, unit="cli", parents=["t_core"], title="Cli"),
            _card("t_docs", "build", "done", T0 + 2, unit="docs", pr=_pr(3), title="Docs"),
            _card("t_more", "build", "ready", T0 + 3, unit="follow-up", parents=["t_core"], title="Cli")]


class TestTaskDag(unittest.TestCase):
    def test_numbered_mixed_bullets_refs_and_fenced_examples_outside(self):
        self.assertEqual(deps.parse_task_dag(DAG), [(1, "core", []), (2, "cli", [1]), (3, "docs", [1]),
                                                    (4, "later", [2, 3])])
        bullets = _dag("- `a`: x (depends on: none)", "- `b`: y (Depends on: `a`, 1, a)")
        self.assertEqual(deps.parse_task_dag(bullets), [(1, "a", []), (2, "b", [1])])
        self.assertEqual(deps.parse_task_dag(MIXED_BULLETS), deps.parse_task_dag(DAG))
        stars = _dag("* `a`: x (depends on: none)", "* `b`: y (depends on: none)", head="  ## Task DAG (v2)\n")
        self.assertEqual(deps.parse_task_dag(stars), [(1, "a", []), (2, "b", [])])
        explicit = _dag("  3. `a`: x (depends on: none)", "  7. `b`: y (depends on: 3)")
        self.assertEqual(deps.parse_task_dag(explicit), [(3, "a", []), (7, "b", [3])])
        fenced_heading = "```\n## Task DAG\n- `z`: q (depends on: none)\n```\n" + _dag("- `a`: x (depends on: none)")
        self.assertEqual(deps.parse_task_dag(fenced_heading), [(1, "a", [])])
        fenced_after = _dag("- `a`: x (depends on: none)") + "## After\n```\n## Task DAG\n- `z`: q\n```\n"
        self.assertEqual(deps.parse_task_dag(fenced_after), [(1, "a", [])])
        self.assertEqual(deps.parse_task_dag(DAG.replace("\n", "\r\n")), deps.parse_task_dag(DAG))
        self.assertEqual(deps.parse_task_dag(_dag("1. `a`: x (depends on: none)", "10. `b`: y (depends on: 1)")),
                         [(1, "a", []), (10, "b", [1])])

    def test_any_doubt_rejects_the_whole_plan(self):
        ok = "1. `a`: x (depends on: none)"
        bad = {
            "no section": "# T\n- `a`: x (depends on: none)\n",
            "level-three heading": _dag(ok, head="### Task DAG\n"),
            "two sections": _dag(ok) + _dag(ok),
            "empty section": _dag("", "") + "## Next\n",
            "prose": _dag("The Units:", ok),
            "missing clause": _dag(ok, "2. `b`: y"),
            "no deliverable": _dag(ok, "2. `b`: (depends on: 1)"),
            "two clauses": _dag(ok, "2. `b`: y (depends on: 1) (depends on: 1)"),
            "upper-case slug": _dag(ok, "2. `B`: y (depends on: 1)"),
            "holdout slug": _dag(ok, "2. `holdout`: y (depends on: 1)"),
            "unquoted slug": _dag(ok, "2. b: y (depends on: 1)"),
            "numbers mixed with bullets": _dag(ok, "- `b`: y (depends on: 1)"),
            "indented prose": _dag(ok, "   a note (depends on: 1)", "2. `b`: y (depends on: 1)"),
            "tabbed prose": _dag(ok, "\ta tabbed note"),
            "indented heading": _dag(ok, "  ### an indented note"),
            "trailing prose": _dag(ok, "That is all."),
            "dedented item": _dag("  " + ok, "2. `b`: y (depends on: 1)"),
            "indented broken entry": _dag(ok, " 2. `b`: y (depends on: missing)"),
            "indented valid entry": _dag(ok, " 2. `b`: y (depends on: 1)"),
            "nested valid entry": _dag(ok, "   2. `b`: y (depends on: 1)"),
            "nested entry shape": _dag(ok, "   - `b`: y"),
            "nested clause": _dag(ok, "   - a note (depends on: 1)"),
            "indented sub-bullet": _dag(ok, "   - a sub-bullet", "2. `b`: y (depends on: 1)"),
            "indented star and plus": _dag(ok, "   * a note", "   + a note"),
            "indented numbered note": _dag(ok, "   1) a numbered note"),
            "tabbed bullet": _dag(ok, "\t- a tabbed note"),
            **{f"fifth line: {tail}": DAG.replace("## After\n", f"{tail}\n## After\n")
               for tail in (*MALFORMED_FIFTH, *NOT_ENTRIES, *FENCED)},
            "fenced only": _dag("```", ok, "```"),
            "note short of the content column": _dag(ok, "  a lazy note", "2. `b`: y (depends on: 1)"),
            "duplicate number": _dag(ok, "1. `b`: y (depends on: none)"),
            "leading zero": _dag(ok, "02. `b`: y (depends on: 1)"),
            "duplicate slug": _dag(ok, "2. `a`: y (depends on: none)"),
            "dangling number": _dag(ok, "2. `b`: y (depends on: 3)"),
            "dangling slug": _dag(ok, "2. `b`: y (depends on: c)"),
            "empty reference": _dag(ok, "2. `b`: y (depends on: 1,)"),
            "bad reference": _dag(ok, "2. `b`: y (depends on: #1)"),
            "self loop": _dag(ok, "2. `b`: y (depends on: 2)"),
            "cycle": _dag("1. `a`: x (depends on: c)", "2. `b`: y (depends on: 1)", "3. `c`: z (depends on: b)"),
            "ambiguous number": _dag("1. `2`: x (depends on: none)", "2. `b`: y (depends on: none)",
                                     "3. `c`: z (depends on: 2)"),
            "unclosed fence": _dag(ok, "```", "2. `b`: y (depends on: 1)"),
            "indented level-two heading between entries": _dag(ok, "   ## Notes", "2. `b`: y (depends on: 1)"),
            "indented level-one heading between entries": _dag(ok, " # Notes", "2. `b`: y (depends on: 1)"),
            "NUL": _dag(ok + "\0"),
            "too many": _dag(*(f"{i}. `n{i}`: x (depends on: none)" for i in range(1, deps.MAX_NODES + 2))),
        }
        for name, text in bad.items():
            with self.subTest(name):
                self.assertIsNone(deps.parse_task_dag(text))
        self.assertIsNone(deps.parse_task_dag(None))
        self.assertEqual(deps.parse_task_dag(_dag(ok, "2. `2`: y (depends on: 1)")), [(1, "a", []), (2, "2", [1])])


class TestDependencyPlan(unittest.TestCase):
    def test_plan_matches_build_slugs_and_keeps_every_unit_once(self):
        detail = _detail(_four())
        units = _units(detail)
        plan = detail["dependency_plan"]
        planned = [n["unit_key"] for n in plan["nodes"] if n["unit_key"] is not None]
        self.assertNotEqual([u["key"] for u in detail["units"] if u["key"] in planned], planned)  # served order differs
        self.assertEqual(plan["nodes"], [
            {"number": 1, "title": "Core", "unit_key": units["Core"]["key"], "depends_on": []},
            {"number": 2, "title": "Cli", "unit_key": "card:t_cli", "depends_on": [1]},
            {"number": 3, "title": "Docs", "unit_key": units["Docs"]["key"], "depends_on": [1]},
            {"number": 4, "title": "Later", "unit_key": None, "depends_on": [2, 3]}])
        self.assertEqual(plan["outside_unit_keys"], ["card:t_more"])  # same title as a planned Unit, still outside
        schemas = _schemas()
        schemas.WorkstreamDetailResponse.model_validate(detail)
        summary = ws.summary_of(detail, [])
        schemas.WorkstreamSummaryV2.model_validate(summary)
        self.assertEqual((summary["dependency_plan"], [u["queue_reason"] for u in summary["units"]]),
                         (plan, [u["queue_reason"] for u in detail["units"]]))

    def test_a_retried_unit_matches_once_and_unspawned_nodes_are_planned(self):
        cards = [_card("t_b1", "build", "done", T0, unit="core", pr=_pr(1)),
                 _card("t_v1", "verify-code", "done", T0 + 5, pr=_pr(1), parents=["t_b1"], verdict="reject"),
                 _card("t_b2", "build", "done", T0 + 10, unit="core", pr=_pr(1), parents=["t_v1"])]
        plan = _detail(cards)["dependency_plan"]
        self.assertEqual([n["unit_key"] for n in plan["nodes"]], ["pr:acme/api#1", None, None, None])
        self.assertEqual([n["title"] for n in plan["nodes"]][1:], ["Cli", "Docs", "Later"])
        self.assertEqual(plan["outside_unit_keys"], [])
        before_any_card = _detail([_card("t_d", "define", "done", T0)])
        self.assertEqual([n["unit_key"] for n in before_any_card["dependency_plan"]["nodes"]], [None] * 4)

    def test_ambiguous_identity_serves_no_plan(self):
        base = _four()
        cases = {
            "two Units share a slug": base + [_card("t_x", "build", "running", T0 + 4, unit="core", pr=_pr(9))],
            "one Unit's Builds disagree": [*base[:2], _card("t_d2", "build", "done", T0 + 4, unit="later",
                                                            pr=_pr(3), parents=["t_docs"]), *base[2:]],
            "an unstamped Build while a node is unmatched": base + [_card("t_x", "build", "running", T0 + 4)],
        }
        for name, cards in cases.items():
            with self.subTest(name):
                detail = _detail(cards)
                self.assertIsNone(detail["dependency_plan"])
                self.assertEqual(_reasons(detail)["Cli"]["kind"], "upstream_unit")  # reasons never need a plan

    def test_only_build_stamps_match_and_an_unstamped_build_stays_outside_a_full_match(self):
        spec = _dag("1. `core`: a (depends on: none)", "2. `cli`: b (depends on: 1)")
        cards = [_card("t_core", "build", "done", T0, unit="core", pr=_pr(1)),
                 _card("t_cli", "build", "running", T0 + 1, unit="cli", pr=_pr(2)),
                 _card("t_vc", "verify-code", "running", T0 + 2, pr=_pr(5), unit="core"),
                 _card("t_x", "build", "running", T0 + 3, pr=_pr(4), title="Cli")]
        plan = _detail(cards, spec, planned=2)["dependency_plan"]
        self.assertEqual([n["unit_key"] for n in plan["nodes"]], ["pr:acme/api#1", "pr:acme/api#2"])
        self.assertEqual(sorted(plan["outside_unit_keys"]), ["pr:acme/api#4", "pr:acme/api#5"])
        verify_only = [_card("t_core", "build", "done", T0, unit="core", pr=_pr(1)),
                       _card("t_vc", "verify-code", "running", T0 + 2, pr=_pr(5), unit="cli")]
        self.assertEqual([n["unit_key"] for n in _detail(verify_only, spec, planned=2)["dependency_plan"]["nodes"]],
                         ["pr:acme/api#1", None])

    def test_the_plan_never_reads_planned_units(self):
        cards = [_card("t_a", "build", "running", T0, unit="a", title="A"),
                 _card("t_b", "build", "todo", T0 + 1, unit="b", parents=["t_a"], title="B")]
        valid = _dag("1. `a`: first deliverable (depends on: none)", "2. `b`: second deliverable (depends on: 1)")
        reasons = _reasons(_detail(cards, valid, planned=2))
        for planned in (2, None, 1, 3, True, "2"):
            with self.subTest(planned=planned):
                detail = _detail(cards, valid, planned=planned)
                plan = detail["dependency_plan"]
                self.assertEqual(([n["unit_key"] for n in plan["nodes"]], plan["outside_unit_keys"]),
                                 (["card:t_a", "card:t_b"], []))
                self.assertEqual(ws.summary_of(detail, [])["dependency_plan"], plan)
                self.assertEqual(_reasons(detail), reasons)
        dropped = _dag("1. `a`: first deliverable (depends on: none)", "   2. b: second deliverable")
        for planned in (1, 2, None):
            with self.subTest(dropped=planned):
                self.assertIsNone(_detail(cards, dropped, planned=planned)["dependency_plan"])

    def test_no_or_broken_spec_serves_null_plans_and_the_same_reasons(self):
        reasons = _reasons(_detail(_four()))
        for spec in (None, "", "# T\nno dag\n", DAG.replace("(depends on: 1)", "(depends on: 9)")):
            with self.subTest(spec=spec):
                detail = _detail(_four(), spec)
                self.assertIsNone(detail["dependency_plan"])
                self.assertEqual(_reasons(detail), reasons)

    def test_card_order_never_changes_identity(self):
        cards = _four()
        first = _detail(cards)
        for order in itertools.permutations(cards):
            detail = _detail([dict(c) for c in order])
            self.assertEqual((detail["dependency_plan"], detail["units"]), (first["dependency_plan"], first["units"]))


class TestQueueReasons(unittest.TestCase):
    def test_first_proven_case_wins(self):
        detail = _detail(_four())
        core = _units(detail)["Core"]
        self.assertEqual((core["badge"], core["queue_reason"]), ("Building", None))
        self.assertEqual({u["key"]: u["queue_reason"] for u in detail["units"] if u["badge"] == "Queued"}, {
            "card:t_cli": {"kind": "upstream_unit", "sentence": ONE, "on": [core["key"]]},
            _units(detail)["Docs"]["key"]: {"kind": "verify_not_started", "sentence": VERIFY, "on": []},
            "card:t_more": {"kind": "unknown", "sentence": UNKNOWN, "on": []},  # ready, planned edge or not: no wait
        })

    def test_two_parents_in_one_unit_are_one_key_and_two_units_are_plural_in_served_order(self):
        cards = [_card("t_a", "build", "blocked", T0, unit="core", pr=_pr(1)),
                 _card("t_a2", "build", "running", T0 + 1, unit="core", pr=_pr(1), parents=["t_a"]),
                 _card("t_b", "build", "running", T0 + 2, unit="docs", pr=_pr(3)),
                 _card("t_w", "build", "todo", T0 + 3, unit="cli", parents=["t_a", "t_a2"])]
        detail = _detail(cards, "## Task DAG\n- broken\n")
        self.assertIsNone(detail["dependency_plan"])
        self.assertEqual(_reasons(detail)["t_w"], {"kind": "upstream_unit", "sentence": ONE, "on": ["pr:acme/api#1"]})
        cards[-1]["parents"] = ["t_b", "t_a2", "t_a"]
        detail = _detail(cards)
        order = [u["key"] for u in detail["units"]]
        reason = _reasons(detail)["t_w"]
        self.assertEqual((reason["sentence"], reason["on"]),
                         (MANY, sorted(["pr:acme/api#1", "pr:acme/api#3"], key=order.index)))

    def test_done_missing_same_unit_and_framing_parents_prove_nothing(self):
        cards = [_card("t_d", "define", "running", T0),
                 _card("t_a", "build", "done", T0 + 1, unit="core", pr=_pr(1)),
                 _card("t_w1", "build", "blocked", T0 + 2, unit="cli"),
                 _card("t_w", "build", "todo", T0 + 3, unit="cli", parents=["t_d", "t_a", "t_w1", "t_gone"])]
        unit = _units(_detail(cards))["t_w1"]
        self.assertEqual((unit["badge"], unit["queue_reason"]), ("Queued", {"kind": "unknown", "sentence": UNKNOWN,
                                                                            "on": []}))

    def test_a_retry_whose_build_passed_without_a_verify_in_its_round(self):
        cards = [_card("t_b1", "build", "done", T0, unit="core", pr=_pr(1)),
                 _card("t_v1", "verify-code", "done", T0 + 5, pr=_pr(1), parents=["t_b1"], verdict="reject"),
                 _card("t_v2", "verify-behavior", "done", T0 + 6, pr=_pr(1), parents=["t_b1"], verdict="pass"),
                 _card("t_b2", "build", "done", T0 + 10, unit="core", pr=_pr(1), parents=["t_v1"]),
                 _card("t_late", "verify-code", "done", T0 + 11, pr=_pr(1), parents=["t_b1"], verdict="reject"),
                 _card("t_o", "build", "running", T0 + 12, unit="cli", pr=_pr(2))]
        unit = _units(_detail(cards))["t_b1"]
        self.assertEqual((unit["badge"], unit["queue_reason"]),
                         ("Queued", {"kind": "verify_not_started", "sentence": VERIFY, "on": []}))
        cards.append(_card("t_v3", "verify-code", "todo", T0 + 13, pr=_pr(1), parents=["t_b2"]))
        self.assertEqual(_units(_detail(cards))["t_b1"]["queue_reason"],  # any Verify Card counts, not yet running
                         {"kind": "unknown", "sentence": UNKNOWN, "on": []})

    def test_the_current_card_of_a_same_second_round_is_the_last_inserted(self):
        cards = [_card("t_up", "build", "running", T0 - 1, seq=1, unit="up", pr=_pr(2)),
                 _card("t_zbuild", "build", "done", T0, seq=2, unit="child", pr=_pr(1)),
                 _card("t_averify", "verify-code", "todo", T0, seq=3, pr=_pr(1), parents=["t_zbuild", "t_up"])]
        unit = next(u for u in _detail(cards)["units"] if u["key"] == "pr:acme/api#1")
        self.assertEqual((unit["badge"], unit["queue_reason"]),
                         ("Queued", {"kind": "upstream_unit", "sentence": ONE, "on": ["pr:acme/api#2"]}))

    def test_a_same_second_tie_without_insertion_order_proves_no_wait(self):
        cards = [_card("t_up", "build", "running", T0 - 1, unit="up", pr=_pr(2)),
                 _card("t_abuild", "build", "done", T0, unit="child", pr=_pr(1)),  # an ID order is no proof
                 _card("t_zverify", "verify-code", "todo", T0, pr=_pr(1), parents=["t_abuild", "t_up"])]
        for order in (cards, cards[::-1]):
            unit = next(u for u in _detail(order)["units"] if u["key"] == "pr:acme/api#1")
            self.assertEqual(unit["queue_reason"], {"kind": "unknown", "sentence": UNKNOWN, "on": []})

    def test_an_unproven_tie_of_cards_without_seq_is_unknown(self):
        up = _card("t_up", "build", "running", T0 - 1, unit="up")
        build = _card("t_abuild", "build", "done", T0, unit="child")
        verify = _card("t_zverify", "verify-code", "todo", T0, parents=["t_abuild", "t_up"])
        for rnd in ([build, verify], [verify, build]):
            self.assertEqual(deps.queue_reasons(["k:up", "k:child"], ["Building", "Queued"], [[up], rnd],
                                                [[[up]], [rnd]]),
                             [None, {"kind": "unknown", "sentence": UNKNOWN, "on": []}])
        for partial in ([{**build, "seq": 2}, verify], [build, {**verify, "seq": 3}]):  # one seq proves no order
            self.assertEqual(deps.queue_reasons(["k:up", "k:child"], ["Building", "Queued"], [[up], partial],
                                                [[[up]], [partial]])[1],
                             {"kind": "unknown", "sentence": UNKNOWN, "on": []})
        ordered = [{**build, "seq": 2}, {**verify, "seq": 3}]  # control: insertion order proves the wait
        self.assertEqual(deps.queue_reasons(["k:up", "k:child"], ["Building", "Queued"], [[up], ordered],
                                            [[[up]], [ordered]])[1],
                         {"kind": "upstream_unit", "sentence": ONE, "on": ["k:up"]})

    def test_sentences_are_literal(self):
        for reason in (r for r in _reasons(_detail(_four())).values() if r is not None):
            self.assertIn(reason["sentence"], (ONE, MANY, VERIFY, UNKNOWN))
            self.assertNotRegex(reason["sentence"], r"#|Core|Docs|Cli|[0-9]")


class TestSchemas(unittest.TestCase):
    def test_invariants_and_legacy_payloads(self):
        schemas = _schemas()
        detail = _detail(_four())
        cli = next(i for i, u in enumerate(detail["units"]) if u["key"] == "card:t_cli")
        plan = detail["dependency_plan"]

        def unit(**over: Any) -> dict[str, Any]:
            return {**detail, "units": [{**u, **over} if i == cli else u for i, u in enumerate(detail["units"])]}

        broken = {
            "wrong sentence": unit(queue_reason={"kind": "unknown", "sentence": "Queued.", "on": []}),
            "plural for one": unit(queue_reason={"kind": "upstream_unit", "sentence": MANY, "on": ["card:t_more"]}),
            "upstream without on": unit(queue_reason={"kind": "upstream_unit", "sentence": ONE, "on": []}),
            "unknown with on": unit(queue_reason={"kind": "unknown", "sentence": UNKNOWN, "on": ["card:t_more"]}),
            "itself": unit(queue_reason={"kind": "upstream_unit", "sentence": ONE, "on": ["card:t_cli"]}),
            "a stranger": unit(queue_reason={"kind": "upstream_unit", "sentence": ONE, "on": ["card:t_zz"]}),
            "unknown kind": unit(queue_reason={"kind": "stack_hold", "sentence": UNKNOWN, "on": []}),
            "a Unit missing": {**detail, "dependency_plan": {**plan, "outside_unit_keys": []}},
            "a Unit twice": {**detail, "dependency_plan": {**plan, "outside_unit_keys": ["card:t_more", "card:t_cli"]}},
            "dangling edge": {**detail, "dependency_plan": {**plan, "nodes": [*plan["nodes"][:3], {
                **plan["nodes"][3], "depends_on": [9]}]}},
            "duplicate number": {**detail, "dependency_plan": {**plan, "nodes": [*plan["nodes"][:3], {
                **plan["nodes"][3], "number": 1}]}},
            "no nodes": {**detail, "dependency_plan": {"nodes": [], "outside_unit_keys": []}},
        }
        building = next(i for i, u in enumerate(detail["units"]) if u["badge"] == "Building")
        broken["reason off Queued"] = {**detail, "units": [
            {**u, "queue_reason": {"kind": "unknown", "sentence": UNKNOWN, "on": []}} if i == building else u
            for i, u in enumerate(detail["units"])]}
        for name, body in broken.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    schemas.WorkstreamDetailResponse.model_validate(body)
        legacy = {k: v for k, v in detail.items() if k != "dependency_plan"}
        legacy["units"] = [{k: v for k, v in u.items() if k != "queue_reason"} for u in detail["units"]]
        parsed = schemas.WorkstreamDetailResponse.model_validate(legacy)
        self.assertEqual((parsed.dependency_plan, {u.queue_reason for u in parsed.units}), (None, {None}))


def _build(cid: str, unit: Optional[str], status: str, offset: int, **meta: Any) -> dict[str, Any]:
    stamp = f"- Unit: `{unit}`\n" if unit else ""
    return {"id": cid, "title": f"[build] {cid}", "status": status, "skill": "factonio:build", "offset": offset,
            "body": f"## Factonio Build Card\n- Repository: `acme/api`\n{stamp}\n## Unit\n- Unit: `forged`\n",
            "meta": meta or None}


def _spec_path(home: Path, workstream: str) -> Path:
    return home / "plugin-data" / "factonio" / "runs" / workstream / "spec.md"


@contextlib.contextmanager
def _seeded(define: bool = True) -> Iterator[tuple[Path, Any]]:
    """``ws-dag`` (a done Define planning four Units unless ``define`` is false) with `DAG`, and ``ws-other``."""
    with _home() as home:
        insert = _fixtures()[1]._insert_cards
        plan = [{"id": "t_def", "title": "[define] Plan", "status": "done", "skill": "factonio:define", "offset": -9,
                 "meta": {"planned_units": 4}}] if define else []
        insert(home / "kanban.db", "ws-dag", [
            *plan, _build("t_core", "core", "running", 0, repo="acme/api", pr_number=1),
            _build("t_cli", "cli", "todo", 1),
            _build("t_docs", "docs", "done", 2, repo="acme/api", pr_number=3)],
            links=[("t_def", "t_core"), ("t_core", "t_cli"), ("t_def", "t_cli")] if define else [("t_core", "t_cli")])
        insert(home / "kanban.db", "ws-other", [_build("t_o", "core", "todo", 3)])
        path = _spec_path(home, "ws-dag")
        path.parent.mkdir(parents=True)
        path.write_text(DAG, encoding="utf-8")
        yield home, _client()[1]


def _both(client: Any, workstream: str = "ws-dag") -> tuple[dict[str, Any], dict[str, Any]]:
    listing = client.get(f"{API}/v2/workstreams", params={"scope": "global"})
    detail = client.get(f"{API}/v2/workstreams/{workstream}")
    assert listing.status_code == detail.status_code == 200, (listing.text, detail.text)
    schemas = _schemas()
    schemas.WorkstreamListResponse.model_validate(listing.json())
    schemas.WorkstreamDetailResponse.model_validate(detail.json())
    return next(w for w in listing.json()["workstreams"] if w["workstream"] == workstream), detail.json()


def _agree(test: unittest.TestCase, summary: dict[str, Any], detail: dict[str, Any]) -> None:
    test.assertEqual(summary["dependency_plan"], detail["dependency_plan"])
    test.assertEqual([(u["key"], u["queue_reason"]) for u in summary["units"]],
                     [(u["key"], u["queue_reason"]) for u in detail["units"]])


class TestRoutes(unittest.TestCase):
    def test_list_and_detail_agree_and_only_the_own_spec_counts(self):
        with _seeded() as (home, client):
            summary, detail = _both(client)
            _agree(self, summary, detail)
            plan = detail["dependency_plan"]
            self.assertEqual([(n["number"], n["unit_key"] is None, n["depends_on"]) for n in plan["nodes"]],
                             [(1, False, []), (2, False, [1]), (3, False, [1]), (4, True, [2, 3])])
            self.assertEqual(plan["outside_unit_keys"], [])
            reasons = {u["key"]: u["queue_reason"] for u in detail["units"]}
            self.assertEqual(reasons[plan["nodes"][1]["unit_key"]],
                             {"kind": "upstream_unit", "sentence": ONE, "on": [plan["nodes"][0]["unit_key"]]})
            self.assertEqual(reasons[plan["nodes"][2]["unit_key"]]["kind"], "verify_not_started")
            other_summary, other = _both(client, "ws-other")
            _agree(self, other_summary, other)
            self.assertIsNone(other["dependency_plan"])
            self.assertEqual(other["units"][0]["queue_reason"]["kind"], "unknown")
            text = json.dumps([summary, detail])
            for leak in (str(home), "spec.md", "the CLI", "rigor", "forged"):
                self.assertNotIn(leak, text)
            missing = client.get(f"{API}/v2/workstreams/ws-none")
            self.assertEqual((missing.status_code, missing.json()["detail"]["code"]), (404, "not_found"))

    def test_a_spec_only_change_or_removal_shows_on_the_next_warm_read(self):
        with _seeded() as (home, client):
            path = _spec_path(home, "ws-dag")
            self.assertEqual(len(_both(client)[1]["dependency_plan"]["nodes"]), 4)
            other = _both(client, "ws-other")[1]
            path.write_text(_dag("1. `core`: a (depends on: none)", "2. `cli`: b (depends on: none)",
                                 "3. `docs`: c (depends on: cli)", "4. `later`: d (depends on: 1)"), encoding="utf-8")
            summary, detail = _both(client)
            _agree(self, summary, detail)
            self.assertEqual([n["depends_on"] for n in detail["dependency_plan"]["nodes"]], [[], [], [2], [1]])
            self.assertEqual(_both(client, "ws-other")[1]["version"], other["version"])
            path.write_text(_dag("1. `core`: a (depends on: none)", "   2. cli: b"), encoding="utf-8")
            summary, detail = _both(client)  # a malformed second line
            self.assertEqual((summary["dependency_plan"], detail["dependency_plan"]), (None, None))
            path.write_text(DAG.replace("(depends on: 1)", "(depends on: 2)"), encoding="utf-8")
            self.assertIsNone(_both(client)[0]["dependency_plan"])
            path.unlink()
            summary, detail = _both(client)
            self.assertEqual((summary["dependency_plan"], detail["dependency_plan"]), (None, None))
            path.write_text(DAG, encoding="utf-8")
            self.assertEqual(len(_both(client)[0]["dependency_plan"]["nodes"]), 4)

    def test_the_strict_list_rule_through_both_reads(self):
        with _seeded() as (home, client):
            path = _spec_path(home, "ws-dag")
            full = _both(client)[1]["dependency_plan"]
            for tail in (*MALFORMED_FIFTH, *NOT_ENTRIES, *FENCED):
                with self.subTest(tail):
                    path.write_text(DAG.replace("## After\n", f"{tail}\n## After\n"), encoding="utf-8")
                    summary, detail = _both(client)  # four nodes survive, four planned: the rule alone rejects
                    self.assertEqual((summary["dependency_plan"], detail["dependency_plan"]), (None, None))
            path.write_text(MIXED_BULLETS, encoding="utf-8")
            summary, detail = _both(client)
            _agree(self, summary, detail)
            self.assertEqual(detail["dependency_plan"], full)
            self.assertEqual(len(full["nodes"]), 4)

    def test_a_valid_plan_needs_no_define_count(self):
        with _seeded(define=False) as (_home_dir, client):
            summary, detail = _both(client)
            _agree(self, summary, detail)
            self.assertIsNone(detail["planned_units"])
            plan = detail["dependency_plan"]
            self.assertEqual([(n["number"], n["unit_key"] is None, n["depends_on"]) for n in plan["nodes"]],
                             [(1, False, []), (2, False, [1]), (3, False, [1]), (4, True, [2, 3])])
            self.assertEqual(plan["outside_unit_keys"], [])

    def test_outside_units_follow_the_served_activity_order(self):
        with _seeded() as (home, client):
            _fixtures()[1]._insert_cards(home / "kanban.db", "ws-dag", [
                _build("t_a", "aa", "running", 4), _build("t_b", "bb", "done", 5)])
            _spec_path(home, "ws-dag").write_text(_dag("1. `core`: a (depends on: none)", "2. `cli`: b (depends on: 1)",
                                                       "3. `docs`: c (depends on: 1)"), encoding="utf-8")
            summary, detail = _both(client)  # the running outside Unit is served before the done one
            _agree(self, summary, detail)
            outside = detail["dependency_plan"]["outside_unit_keys"]
            self.assertEqual(sorted(outside), ["card:t_a", "card:t_b"])
            self.assertEqual(outside, [u["key"] for u in detail["units"] if u["key"] in outside])

    def test_upstream_reasons_name_their_units_in_the_served_activity_order(self):
        dag = _dag("1. `first`: a (depends on: none)", "2. `second`: b (depends on: none)",
                   "3. `child`: c (depends on: 1, 2)")
        for spec in (None, dag):
            with self.subTest(plan=spec is not None), _home() as home:
                _fixtures()[1]._insert_cards(home / "kanban.db", "ws-o", [
                    _build("t_first", "first", "running", 0), _build("t_second", "second", "ready", 1),
                    _build("t_child", "child", "todo", 2)], links=[("t_first", "t_child"), ("t_second", "t_child")])
                if spec is not None:
                    _spec_path(home, "ws-o").parent.mkdir(parents=True)
                    _spec_path(home, "ws-o").write_text(spec, encoding="utf-8")
                summary, detail = _both(_client()[1], "ws-o")
                _agree(self, summary, detail)
                self.assertEqual(detail["dependency_plan"] is not None, spec is not None)
                served = [u["key"] for u in detail["units"]]
                on = next(u["queue_reason"]["on"] for u in detail["units"] if u["key"] == "card:t_child")
                self.assertEqual(sorted(on), ["card:t_first", "card:t_second"])
                self.assertEqual(on, [k for k in served if k in on])

    def test_a_same_second_current_card_follows_insertion_order_not_ids(self):
        for build, verify in (("t_zzzz", "t_aaaa"), ("t_aaaa", "t_zzzz")):
            with self.subTest(build=build, verify=verify), _home() as home:
                _fixtures()[1]._insert_cards(home / "kanban.db", "ws-q", [
                    _build("t_up", "up", "running", 0, repo="acme/api", pr_number=2),
                    _build(build, "child", "done", 5, repo="acme/api", pr_number=1),  # inserted first, same second
                    {"id": verify, "title": "[verify:code] acme/api#1", "status": "todo",
                     "skill": "factonio:verify-code", "offset": 5}], links=[(build, verify), ("t_up", verify)])
                summary, detail = _both(_client()[1], "ws-q")
                _agree(self, summary, detail)
                self.assertEqual({u["key"]: u["queue_reason"] for u in detail["units"]},
                                 {"pr:acme/api#1": {"kind": "upstream_unit", "sentence": ONE, "on": ["pr:acme/api#2"]},
                                  "pr:acme/api#2": None})

    def test_unsafe_inputs_are_absent(self):
        with _seeded() as (home, client):
            path = _spec_path(home, "ws-dag")
            real = home / "elsewhere.md"
            real.write_text(DAG, encoding="utf-8")
            path.unlink()
            os.symlink(real, path)
            self.assertIsNone(_both(client)[1]["dependency_plan"])
            path.unlink()
            path.write_bytes(DAG.encode("utf-8").replace(b"none", b"\xff\xfe"))
            self.assertIsNone(_both(client)[1]["dependency_plan"])
            path.unlink()
            path.mkdir()
            self.assertIsNone(_both(client)[1]["dependency_plan"])
            path.rmdir()
            folder = path.parent
            folder.rmdir()
            elsewhere = home / "run-elsewhere"
            elsewhere.mkdir()
            (elsewhere / "spec.md").write_text(DAG, encoding="utf-8")
            os.symlink(elsewhere, folder)
            self.assertIsNone(_both(client)[1]["dependency_plan"])
            folder.unlink()
            elsewhere.rename(folder)
            self.assertIsNotNone(_both(client)[1]["dependency_plan"])
            runs = folder.parent
            outside = home / "external-runs"
            runs.rename(outside)
            os.symlink(outside, runs)
            summary, detail = _both(client)
            self.assertEqual((summary["dependency_plan"], detail["dependency_plan"]), (None, None))
            runs.unlink()
            outside.rename(runs)
            self.assertIsNotNone(_both(client)[1]["dependency_plan"])
            plugin_data, data = home / "plugin-data", home / "plugin-data-elsewhere"
            plugin_data.rename(data)
            os.symlink(data, plugin_data)
            self.assertIsNone(_both(client)[1]["dependency_plan"])

    def test_repeated_reads_write_nothing(self):
        with _seeded() as (home, client):
            _both(client)
            before = enrichment_snapshot(home)
            for _ in range(3):
                _both(client)
                _both(client, "ws-other")
            self.assertEqual(_changed(before, enrichment_snapshot(home)), set())


class TestWarmReuse(unittest.TestCase):
    """Reads of ``ws-dag`` while an earlier one is paused inside its projection (it already took its own plan)."""

    def _plan(self, home: Path, units: int) -> None:
        _spec_path(home, "ws-dag").write_text(_dag(*(f"{n}. `unit-{n}`: x (depends on: none)"
                                                     for n in range(1, units + 1))), encoding="utf-8")

    def _read(self, client: Any) -> tuple[dict[str, Any], int]:
        """The detail and how many Workstreams its read projected."""
        with mock.patch.object(ws, "project_view", side_effect=ws.project_view) as project:
            response = client.get(f"{API}/v2/workstreams/ws-dag")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), project.call_count

    def _overlap(self, home: Path, client: Any, meanwhile: Callable[[], None] = lambda: None
                 ) -> tuple[dict[str, Any], dict[str, Any], int]:
        """``(late detail, current detail, projections)``: a read of plan 1 finishing after a whole read of plan 2."""
        entered, release, calls, real = threading.Event(), threading.Event(), list[str](), ws.project_view

        def project(facts: Any) -> Any:
            calls.append(facts.workstream)
            if len(calls) == 1:
                entered.set()
                self.assertTrue(release.wait(15))
            return real(facts)

        def get() -> dict[str, Any]:
            response = client.get(f"{API}/v2/workstreams/ws-dag")
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        with mock.patch.object(ws, "project_view", project), ThreadPoolExecutor(2) as pool:
            self._plan(home, 1)
            late = pool.submit(get)
            try:
                self.assertTrue(entered.wait(10))
                self._plan(home, 2)
                current = pool.submit(get).result(10)
                meanwhile()
            finally:
                release.set()
            return late.result(10), current, len(calls)

    def test_warm_reuse_after_overlap_projects_only_new_plans(self):
        with _seeded() as (home, client):
            self._read(client)
            late, current, work = self._overlap(home, client)
            (first, n1), (quiet, n2) = self._read(client), self._read(client)
            self._plan(home, 3)
            (changed, n3), (again, n4) = self._read(client), self._read(client)
            self.assertEqual([work, n1, n2, n3, n4], [2, 0, 0, 1, 0])
            self.assertEqual((first, quiet, again), (current, current, changed))
            for units, body in enumerate((late, current, changed), 1):
                self.assertEqual(len(body["dependency_plan"]["nodes"]), units)
                memo.clear()
                self._plan(home, units)
                self.assertEqual(self._read(client), (body, 1))

    def _name(self, card: str) -> None:
        """A first `summaries.db` row for ``card``, which must move the store; ``ws-dag`` reads only ``t_docs``."""
        before = ws._stat_token(summaries.summaries_db_path())
        summaries.put_ready_sync("card_name", card, {"title": f"[build] {card}"}, {"name": f"Named {card}"})
        self.assertNotEqual(ws._stat_token(summaries.summaries_db_path()), before)

    def test_warm_reuse_after_overlap_outlives_unrelated_summary_writes_only(self):
        def write() -> None:
            self._name("t_x")

        def nothing() -> None:
            pass

        for during, after in ((write, nothing), (nothing, write)):
            with self.subTest(during=during.__name__), _seeded() as (home, client):
                self._name("t_w")  # creating the store re-keys every view
                self._read(client)
                _, current, _ = self._overlap(home, client, during)
                after()
                self.assertEqual([self._read(client) for _ in range(2)], [(current, 0)] * 2)
                self._name("t_y")  # the evidence of the current plan is checked again, not trusted
                self.assertEqual(self._read(client), (current, 0))
                self._name("t_docs")
                changed, work = self._read(client)
                self.assertEqual((work, self._read(client)), (1, (changed, 0)))
                memo.clear()
                self.assertEqual(self._read(client), (changed, 1))

    def test_warm_reuse_after_overlap_never_serves_a_raced_projection(self):
        with _seeded() as (home, client):
            self._read(client)
            self._overlap(home, client, lambda: self._name("t_docs"))
            for units in (2, 1):  # the write landed after plan 2 was read and while plan 1 was projecting
                self._plan(home, units)
                body, work = self._read(client)
                self.assertEqual((work, self._read(client)), (1, (body, 0)))
                memo.clear()
                self.assertEqual(self._read(client), (body, 1))


if __name__ == "__main__":
    unittest.main()
