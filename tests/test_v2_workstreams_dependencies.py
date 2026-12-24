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
                             {"kind": "upstream_unit", "sentence": ONE, "on": [plan["nodes"][0]["unit_key"]], "parent": None})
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
                                 {"pr:acme/api#1": {"kind": "upstream_unit", "sentence": ONE, "on": ["pr:acme/api#2"],
                                                    "parent": None},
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


STACKED = "Its Build passed. It's stacked on {}, which hasn't landed yet."
HEAD = "a" * 40
GITHUB = ("acme/api", "https://github.com/acme/api/pull/{}", "github", "#{}")
GITLAB = ("group/sub/api", "https://gitlab.example.com:8443/group/sub/api/-/merge_requests/{}", "gitlab", "!{}")


def _stacked(cid: str, unit: str, parent: Optional[int], offset: int, repo: str = "acme/api", status: str = "done",
             **meta: Any) -> dict[str, Any]:
    """A Build Card whose header the product's own `stack_sections` stamps as stacked on ``parent`` (none: unstacked)."""
    from factonio.orchestrator.build import stack_sections

    row = _build(cid, unit, status, offset, **{"repo": repo, "head_sha": HEAD, **meta})
    lines = stack_sections(full_repo=repo, target_base="feature/parent", default_branch="main", stack_parent_pr=parent,
                           publish_policy="auto")[0] if parent is not None else ""
    return {**row, "body": f"## Factonio Build Card\n- Repository: `{repo}` (`/srv/checkout`)\n- Unit: `{unit}`\n"
                           f"{lines}\n## Unit\n- Stack parent Change: `{repo}#999`\n"}


class TestStackParent(unittest.TestCase):
    """`stack_parent` through the real routes: ``t_kid`` (passed Build, no Verify) stacks on a Change ``t_par`` serves."""

    def setUp(self) -> None:
        from datetime import datetime, timedelta, timezone
        from unittest import mock

        self.t0 = datetime.now(timezone.utc).replace(microsecond=0)
        self.after = lambda s: self.t0 + timedelta(seconds=s)
        self.now = self.after(1)
        clock = mock.patch("factonio.projections.ci_freshness.now_ms", lambda: int(self.now.timestamp() * 1000))
        clock.start()
        self.addCleanup(clock.stop)
        forge = mock.patch("factonio.repos.kick_gate_refresh_if_due", return_value=None)  # `/cards` refreshes nothing
        self.kick = forge.start()
        self.addCleanup(forge.stop)

    def _seed(self, home: Path, rows: list[dict[str, Any]], workstream: str = "ws-s", links: Any = ()) -> None:
        _fixtures()[1]._insert_cards(home / "kanban.db", workstream, rows, links=links)

    def _register(self, home: Path, target: Any = GITHUB) -> None:
        from factonio.repos import add_repo

        spec = target[0] if target is GITHUB else target[1].partition("/-/")[0]
        add_repo(spec, local_path=str(home / "dev" / "api"), clone=False, inspect_remote=False, forge=target[2])

    def _observe(self, number: int, target: Any = GITHUB, at: Any = None, state: str = "OPEN", ok: bool = True,
                 head: Optional[str] = HEAD) -> None:
        from factonio.trail.gate_snapshots import capture_gate_snapshot

        gate = {"ok": ok, "repo": target[0], "state": state, "head_sha": head, "head_rollup_state": "SUCCESS",
                "error": None if ok else "HTTP 502",
                "check_details": [{"name": "ci", "status": "pass", "optional": False, "duration_s": 1.0}] if ok else []}
        self.assertIsNotNone(capture_gate_snapshot(gate, repo_slug=target[0].replace("/", "-"), forge=target[2],
                                                   change_id=number, url=target[1].format(number), now=at or self.t0))

    def _land(self, number: int, slug: str, workstream: Optional[str]) -> None:
        from factonio import trail

        self.assertTrue(trail.log_decision("land_change", workstream=workstream, repo_slug=slug, phase="merge",
                                           why="Landed", result="merged", evidence={"change_id": number})["id"])

    def _reason(self, client: Any, workstream: str = "ws-s", title: str = "t_kid") -> dict[str, Any]:
        summary, detail = _both(client, workstream)
        _agree(self, summary, detail)
        reason: dict[str, Any] = next(u["queue_reason"] for u in detail["units"] if u["title"] == title)
        return reason

    def _linked(self, number: int, target: Any = GITHUB) -> dict[str, Any]:
        ref = target[3].format(number)
        return {"kind": "stack_parent", "sentence": STACKED.format(ref), "on": [],
                "parent": {"ref": ref, "url": target[1].format(number), "unit_key": None}}

    ORDINARY = {"kind": "verify_not_started", "sentence": VERIFY, "on": [], "parent": None}

    def _pair(self, home: Path, target: Any = GITHUB, parent: int = 568) -> None:
        self._register(home, target)
        self._seed(home, [_stacked("t_par", "par", None, 0, target[0], "running", pr_number=parent),
                          _stacked("t_kid", "kid", parent, 1, target[0], pr_number=700)])

    def test_an_open_github_parent_is_linked_in_every_scope_cold_warm_and_restarted(self):
        from factonio.projections import memo, stack_parent

        with _home() as home:
            self._pair(home)
            self._observe(568)
            client = _client()[1]
            self.assertEqual(self._reason(client), self._linked(568))
            for params in ({"scope": "session", "session_id": "sess_repro"}, {"scope": "global", "limit": 1},
                           {"scope": "global", "focus_session": "sess_repro"}, {"scope": "global", "repo": "acme-api"}):
                with self.subTest(params):
                    body = client.get(f"{API}/v2/workstreams", params=params).json()
                    self.assertIn(self._linked(568), [u["queue_reason"] for u in body["workstreams"][0]["units"]])
            memo.clear()  # a restarted process restores the persisted view
            self.assertEqual(self._reason(client), self._linked(568))
            self.now = self.after(180)  # restored and warm views expire at the gate deadline too, without a write
            self.assertEqual(self._reason(client), self.ORDINARY)
            self.assertEqual(stack_parent.at([], 0), {})

    def test_a_closed_gitlab_parent_on_a_custom_host_is_linked_until_a_landing_is_recorded_anywhere(self):
        for workstream in ("ws-s", "ws-elsewhere"):
            with self.subTest(landed_by=workstream), _home() as home:
                self._pair(home, GITLAB, 73)
                self._observe(73, GITLAB, state="CLOSED")
                client = _client()[1]
                self.assertEqual(self._reason(client), self._linked(73, GITLAB))
                self._land(74, "group-sub-api", workstream)
                self.assertEqual(self._reason(client), self._linked(73, GITLAB))
                self._land(73, "group-sub-api", workstream)
                self.assertEqual(self._reason(client), self.ORDINARY)

    def test_a_direct_upstream_wait_wins(self):
        with _home() as home:
            self._pair(home)
            self._seed(home, [{"id": "t_fix", "title": "[verify:code] acme/api#700", "status": "todo",
                               "skill": "factonio:verify-code", "offset": 2}], links=[("t_kid", "t_fix"), ("t_par", "t_fix")])
            self._observe(568)
            self.assertEqual(self._reason(_client()[1]), {"kind": "upstream_unit", "sentence": ONE,
                                                          "on": ["pr:acme/api#568"], "parent": None})

    def test_a_change_only_another_workstream_serves_is_never_named(self):
        with _home() as home:
            self._register(home)
            self._seed(home, [_stacked("t_par", "par", None, 0, status="running", pr_number=568)], "ws-other")
            self._seed(home, [_stacked("t_kid", "kid", 568, 1, pr_number=700),
                              _stacked("t_twin", "twin", 568, 2, status="todo")])  # its text alone names #568
            self._observe(568)
            self.assertEqual(self._reason(_client()[1]), self.ORDINARY)

    def _parent(self, home: Path, target: Any = GITHUB, number: int = 568, runs: Any = (), **row: Any) -> None:
        """``t_par`` (a done Build in the header shape of Factonio's Cards: its own ``- Pull Request:`` line) whose
        ``runs`` recorded these metadata (at `HEAD`, the observed head), oldest first, and ``t_kid`` stacked on ``number``."""
        self._register(home, target)
        par = _stacked("t_par", "par", None, 0, target[0])
        par["body"] = par["body"].replace("- Unit:", f"- Pull Request: `{target[0]}#{number}`\n- Unit:", 1)
        self._seed(home, [{**par, "meta": None, **row}, _stacked("t_kid", "kid", number, 1, target[0], pr_number=700)])
        self._record(home, runs)
        self._observe(number, target)

    def _record(self, home: Path, runs: Any) -> None:
        import sqlite3

        with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
            for meta in runs:
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                             "VALUES ('t_par', 'factonio', 'completed', 1, 2, 'completed', ?)",
                             (json.dumps({"head_sha": HEAD, **meta}),))
            conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_par', 'completed', 2)")

    def _reads(self, client: Any) -> list[dict[str, Any]]:
        return [self._reason(client), self._reason(client)]  # cold, then warm; each a list and a detail read

    def test_a_build_naming_its_own_recorded_change_still_serves_it(self):
        url, record = GITHUB[1].format(568), {"repo": "acme/api", "pr_number": 568}
        for name, row in {"its header": {}, "its title": {"title": "[build] acme/api#568"},
                          "its result": {"result": f"Published {url}"},
                          "another Change too": {"title": "[build] acme/api#570 follow-up"}}.items():
            with self.subTest(name), _home() as home:
                self._parent(home, runs=[record], **row)
                self.assertEqual(self._reads(_client()[1]), [self._linked(568)] * 2)
        for name, runs in {"its URL alone": [{"published_pr": url}], "every field": [{**record, "published_pr": url, "pr_url": url}],
                           "its registry slug": [{"repo": "acme-api", "pr_number": 568, "published_pr": url}],
                           "a newest run without a repository": [record, {"pr_number": 568}],
                           "a Retry that corrected it": [{**record, "pr_number": 570}, record]}.items():
            with self.subTest(name), _home() as home:
                self._parent(home, runs=runs)
                self.assertEqual(self._reads(_client()[1]), [self._linked(568)] * 2)
        with _home() as home:  # a self-hosted forge
            self._parent(home, GITLAB, 73, [{"repo": GITLAB[0], "pr_number": 73, "published_pr": GITLAB[1].format(73)}])
            self.assertEqual(self._reads(_client()[1]), [self._linked(73, GITLAB)] * 2)

    def test_a_build_whose_records_do_not_prove_the_change_its_text_names_serves_none(self):
        url, record = GITHUB[1].format(568), {"repo": "acme/api", "pr_number": 568}
        for name, runs in {
            "no run": [], "no target": [{"head_sha": HEAD}], "a number without a repository": [{"pr_number": 568}],
            "another number": [{**record, "pr_number": 570}], "another Change's URL": [{**record, "pr_url": GITHUB[1].format(570)}],
            "a URL of another number": [{**record, "pr_number": 570, "published_pr": url}],
            "a URL of another repository": [{**record, "repo": "acme/web", "published_pr": url}],
            "two URLs": [{"published_pr": url, "pr_url": GITHUB[1].format(570)}],
            "an unreadable URL": [{**record, "published_pr": "#568"}], "an unreadable number": [{"pr_number": "568", "published_pr": url}],
            "a boolean number": [{"pr_number": True, "published_pr": url}], "an unreadable repository": [{**record, "repo": ["acme/api"], "pr_url": url}],
            "an unreadable newest run": [record, {**record, "published_pr": 568}],
        }.items():
            with self.subTest(name), _home() as home:
                self._parent(home, runs=runs)
                self.assertEqual(self._reads(_client()[1]), [self.ORDINARY] * 2)

    def test_a_build_recorded_under_its_registry_slug_alone_serves_its_change(self):
        for name, target, number, slug in (("github", GITHUB, 568, "acme-api"), ("gitlab subgroup", GITLAB, 73, "group-sub-api"),
                                           ("spelled otherwise", GITHUB, 568, " Acme-API ")):
            with self.subTest(name), _home() as home:
                self._parent(home, target, number, [{"repo": slug, "pr_number": number, "head_sha": HEAD}])
                self.assertEqual(self._reads(_client()[1]), [self._linked(number, target)] * 2)

    def test_a_slug_that_names_no_one_repository_serves_none(self):
        """The registered slug links; one that is unregistered, another Repository's or shared by two entries does not."""
        from factonio.config.config import list_repos, save_repos_store

        for name, slug, extra, linked in (
            ("registered", "acme-api", ("acme-web", "acme/web"), True), ("unregistered", "acme-app", None, False),
            ("another Repository's", "acme-web", ("acme-web", "acme/web"), False),
            ("shared, listed last", "acme-api", ("ACME-API", "acme/web"), False),
            ("shared, listed first", "acme-api", ("acme-api", "acme/web"), False),
            ("of a Repository registered twice", "acme-api", ("acme-two", "acme/api"), False),
        ):
            with self.subTest(name), _home() as home:
                self._parent(home, runs=[{"repo": slug, "pr_number": 568, "head_sha": HEAD}])
                if extra:
                    own = list_repos()["acme-api"]
                    save_repos_store({"ACME-API" if extra[0] == "acme-api" else "acme-api": own,
                                      extra[0]: {**own, "slug": extra[0], "repo": extra[1]}})
                    self.assertEqual(len(list_repos()), 2)
                self.assertEqual(self._reads(_client()[1]), [self._linked(568) if linked else self.ORDINARY] * 2)

    def _everywhere(self, client: Any) -> list[dict[str, Any]]:
        """``t_kid``'s reason in the global list, the detail, a filtered page and a Session page."""
        out = [self._reason(client)]
        for params in ({"scope": "global", "repo": "acme-api", "limit": 1}, {"scope": "session", "session_id": "sess_repro"}):
            body = client.get(f"{API}/v2/workstreams", params=params).json()
            out += [u["queue_reason"] for w in body["workstreams"] for u in w["units"] if u["title"] == "t_kid"]
        self.assertEqual(len(out), 3)
        return out

    def _raw_run(self, home: Path, card: str, metadata: Any) -> None:
        """A newer completed run of ``card`` with this very ``metadata`` text, and its completion event."""
        import sqlite3

        with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
            run = conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                               "VALUES (?, 'factonio', 'done', 3, 4, 'completed', ?)", (card, metadata)).lastrowid
            conn.execute("INSERT INTO task_events (task_id, run_id, kind, created_at) VALUES (?, ?, 'completed', 4)", (card, run))

    OWN = json.dumps({"repo": "acme/api", "pr_number": 700, "head_sha": HEAD})

    def test_an_unreadable_newer_child_run_retracts_the_link_from_every_list(self):
        for warm in (False, True):
            with self.subTest(warm=warm), _home() as home:
                self._pair(home)
                self._seed(home, [_stacked("t_twin", "twin", 568, 2, pr_number=701)])
                self._observe(568)
                client = _client()[1]
                if warm:
                    self.assertEqual(self._everywhere(client), [self._linked(568)] * 3)
                self._raw_run(home, "t_kid", '{"pr_number":')
                self.assertEqual(self._everywhere(client) + self._everywhere(client), [self.ORDINARY] * 6)
                self.assertEqual(self._reason(client, title="t_twin"), self._linked(568))  # only the uncertain Build
                memo.clear()  # a restarted process restores the persisted view
                self.assertEqual(self._everywhere(client), [self.ORDINARY] * 3)
                self._raw_run(home, "t_kid", self.OWN)
                self.assertEqual(self._everywhere(client), [self._linked(568)] * 3)

    def _kid(self, client: Any) -> dict[str, Any]:
        """``t_kid`` as only the detail serves it, with no raw run metadata on the wire."""
        response = client.get(f"{API}/v2/workstreams/ws-s")
        self.assertEqual((response.status_code, "pr_number" in response.text), (200, False))
        kid: dict[str, Any] = next(u for u in response.json()["units"] if u["title"] == "t_kid")
        return kid

    def test_an_unreadable_newer_child_run_retracts_the_link_from_a_detail_read_first(self):
        for warm in (False, True):
            with self.subTest(warm=warm), _home() as home:
                self._pair(home)
                self._observe(568)
                client = _client()[1]

                before = self._kid(client) if warm else None
                self._raw_run(home, "t_kid", '{"pr_number":')
                kid = self._kid(client)
                self.assertEqual((kid["key"], kid["state"], kid["queue_reason"]), ("pr:acme/api#700", "queued", self.ORDINARY))
                if before is not None:
                    self.assertEqual((before["queue_reason"], before["key"], before["state"]), (self._linked(568), kid["key"], kid["state"]))
                self.assertEqual(self._kid(client), kid)

    def test_only_a_newer_readable_target_of_the_same_build_settles_an_unreadable_run(self):
        bad = '{"pr_number":'
        for name, card, texts, linked in (
            ("absent metadata is not unreadable", "t_kid", [None], True), ("an empty object is readable", "t_kid", ["{}"], True),
            ("empty text", "t_kid", [""], False), ("a JSON array", "t_kid", ["[]"], False),
            ("an older unreadable run", "t_kid", [bad, self.OWN], True), ("a newest unreadable run", "t_kid", [bad, self.OWN, bad], False),
            ("then no metadata", "t_kid", [bad, None], False), ("then a run naming no target", "t_kid", [bad, '{"note": "ok"}'], False),
            ("then a number without a repository", "t_kid", [bad, '{"pr_number": 700}'], False),
            ("then a local handoff", "t_kid", [bad, json.dumps({"branch": "kid", "head_sha": HEAD})], True),
            ("the parent's own Build", "t_par", [bad], False), ("another Unit's Build", "t_twin", [bad], True),
        ):
            with self.subTest(name), _home() as home:
                self._pair(home)
                self._seed(home, [_stacked("t_twin", "twin", None, 2, pr_number=701)])
                self._observe(568)
                for text in texts:
                    self._raw_run(home, card, text)
                self.assertEqual(self._reads(_client()[1]), [self._linked(568) if linked else self.ORDINARY] * 2)

    def test_a_child_with_only_a_local_branch_is_linked_until_a_run_is_unreadable(self):
        with _home() as home:
            self._pair(home)
            self._seed(home, [_stacked("t_new", "new", 568, 2, branch="new")])
            self._observe(568)
            client = _client()[1]
            self.assertEqual(self._reason(client, title="t_new"), self._linked(568))
            self._raw_run(home, "t_new", "{")
            self.assertEqual(self._reason(client, title="t_new"), self.ORDINARY)

    def test_growing_run_histories_add_no_query_and_linear_work(self):
        from factonio.projections import stack_parent

        def cost(children: int, history: int) -> tuple[int, int]:
            statements = 0
            real = ws.open_kanban

            @contextlib.contextmanager
            def opened() -> Iterator[Any]:
                def count(_sql: str) -> None:
                    nonlocal statements
                    statements += 1

                with real() as conn:
                    conn.set_trace_callback(count)
                    try:
                        yield conn
                    finally:
                        conn.set_trace_callback(None)

            with _home() as home:
                self._pair(home)
                self._seed(home, [_stacked(f"t_k{i}", f"k{i}", 568, 2 + i, pr_number=800 + i) for i in range(children)])
                for i in range(children):
                    for text in ["{"] * history:
                        self._raw_run(home, f"t_k{i}", text)
                self._observe(568)
                with mock.patch.object(ws, "open_kanban", opened), \
                        mock.patch.object(stack_parent, "_doubt", wraps=stack_parent._doubt) as doubts:
                    response = _client()[1].get(f"{API}/v2/workstreams/ws-s")
                self.assertEqual(response.status_code, 200)
                self.assertGreater(statements, 0)
                return statements, doubts.call_count

        base = cost(2, 1)
        self.assertEqual(cost(2, 40), base)
        self.assertEqual(cost(12, 1), (base[0], base[1] + 10))

    def test_only_an_observation_of_the_served_parent_head_links_it(self):
        """Each mismatch is well inside the refresh deadline a snapshot of another head still has."""
        record, other = {"repo": "acme/api", "pr_number": 568}, "d" * 40
        for name, served, observed in (("the Build moved on", other, HEAD), ("another head was observed", HEAD, other),
                                       ("no head was observed", HEAD, None), ("the same head", HEAD, HEAD)):
            for warm in (False, True):
                with self.subTest(name, warm=warm), _home() as home:
                    self.now = self.after(1)
                    self._parent(home, runs=[record])
                    client = _client()[1]
                    if warm:
                        self.assertEqual(self._everywhere(client), [self._linked(568)] * 3)
                    if served != HEAD:
                        self._record(home, [{**record, "head_sha": served}])
                    if observed != HEAD:
                        self._observe(568, at=self.after(1), head=observed)
                    expected = self._linked(568) if served == observed else self.ORDINARY
                    self.assertEqual(self._everywhere(client) + self._everywhere(client), [expected] * 6)
                    memo.clear()  # a restarted process restores the persisted view
                    self.assertEqual(self._everywhere(client), [expected] * 3)
                    self._observe(568, at=self.after(2), head=served)
                    self.now = self.after(3)
                    self.assertEqual(self._everywhere(client) + self._everywhere(client), [self._linked(568)] * 6)

    def test_a_parent_without_a_recorded_head_is_never_linked(self):
        for head in (HEAD, None):
            with self.subTest(observed=head), _home() as home:
                self._parent(home, runs=[{"repo": "acme/api", "pr_number": 568, "head_sha": None}])
                self._observe(568, at=self.after(1), head=head)
                self.assertEqual(self._everywhere(_client()[1]), [self.ORDINARY] * 3)

    def test_a_retried_parent_is_linked_at_its_newest_builds_head(self):
        with _home() as home:
            self._pair(home)
            self._seed(home, [_stacked("t_retry", "par", None, 5, pr_number=568, head_sha="d" * 40)], links=[("t_par", "t_retry")])
            self._observe(568, head="d" * 40)
            self.assertEqual(self._everywhere(_client()[1]), [self._linked(568)] * 3)

    def test_expiry_failure_and_replacement_show_on_the_next_warm_read(self):
        with _home() as home:
            self._pair(home)
            client = _client()[1]
            self.assertEqual(self._reason(client), self.ORDINARY)  # nothing observed yet
            self._observe(568)
            self.now = self.after(179.999)
            self.assertEqual(self._reason(client), self._linked(568))
            before = enrichment_snapshot(home)
            self.now = self.after(180)
            self.assertEqual(self._reason(client), self.ORDINARY)
            self.assertEqual(_changed(before, enrichment_snapshot(home)), set())
            self._observe(568, at=self.after(200))
            self.now = self.after(201)
            self.assertEqual(self._reason(client), self._linked(568))
            self._observe(568, at=self.after(202), ok=False)  # a failed read keeps the last state, never the link
            self.now = self.after(203)
            self.assertEqual(self._reason(client), self.ORDINARY)
            self._observe(568, at=self.after(204), state="MERGED")
            self.now = self.after(205)
            self.assertEqual(self._reason(client), self.ORDINARY)

    def test_only_the_newest_builds_own_stamp_on_another_change_counts(self):
        for name, newest in {"an older Build's stamp": _stacked("t_kid", "kid", None, 5, pr_number=570),
                             "its own Change": _stacked("t_kid", "kid", 570, 5, pr_number=570),
                             "a Retry stamped again": _stacked("t_kid", "kid", 568, 5, pr_number=570)}.items():
            with self.subTest(name), _home() as home:
                self._register(home)
                self._seed(home, [_stacked("t_par", "par", None, 0, status="running", pr_number=568)])
                self._seed(home, [_stacked("t_old", "kid", 568, 2, pr_number=570), newest], links=[("t_old", "t_kid")])
                self._observe(568)
                self._observe(570)
                detail = _both(_client()[1], "ws-s")[1]
                kid = next(u for u in detail["units"] if u["key"] == "pr:acme/api#570")
                self.assertEqual(kid["queue_reason"], self._linked(568) if name.startswith("a Retry") else self.ORDINARY)

    def test_an_unreadable_trail_is_no_proof_that_nothing_landed(self):
        from factonio.trail.store import trail_db_path

        with _home() as home:
            self._pair(home)
            self._observe(568)
            client = _client()[1]
            self.assertEqual(self._reason(client), self._linked(568))
            for suffix in ("-wal", "-shm"):
                Path(f"{trail_db_path()}{suffix}").unlink(missing_ok=True)
            trail_db_path().write_bytes(b"not a database" * 99)
            self.assertEqual(self._reason(client), self.ORDINARY)

    def test_the_stamp_changes_only_the_reason(self):
        """Actions, attention, refresh targets, `/cards` and the shared Verify / landing readers ignore the stamp."""
        from unittest import mock

        from factonio.verification.panel import card_targets

        seen, at = [], self.t0.timestamp()
        for parent in (568, None):
            with _home() as home, mock.patch("time.time", return_value=at):
                self._register(home)
                kid = _stacked("t_kid", "kid", parent, 1, pr_number=700)
                self._seed(home, [_stacked("t_par", "par", None, 0, status="running", pr_number=568), kid])
                self._observe(568)
                client = _client()[1]
                _, detail = _both(client, "ws-s")
                cards = client.get(f"{API}/cards", params={"workstream": "ws-s"}).json()
                kicked = self.kick.call_args.args[0]
                self.assertNotIn("stack", json.dumps(cards).lower())
                inbox = client.get(f"{API}/v2/inbox").json()["items"]
                units = [{k: v for k, v in u.items() if k not in ("queue_reason", "rounds")} for u in detail["units"]]
                seen.append((units, detail["status"], detail["needs_you_count"], inbox, kicked,
                             [(c["id"], c["status"], c["pr"], c["unit"]) for c in cards["cards"]],
                             card_targets({"id": "t_kid", "title": kid["title"], "body": kid["body"]},
                                          [{"metadata": kid["meta"]}])))
        self.assertEqual(seen[0], seen[1])

    def test_added_work_is_linear_in_builds_and_reads_the_trail_once(self):
        from unittest import mock

        from factonio.projections import stack_parent

        def visits(children: int, parents: int) -> tuple[int, int, int]:
            with _home() as home:
                self._register(home)
                for n in range(2):
                    self._seed(home, [_stacked(f"t_p{n}_{i}", f"p{i}", None, i, status="running", pr_number=100 + i)
                                      for i in range(parents)] + [row for i in range(children) for row in (
                                          _stacked(f"t_o{n}_{i}", f"c{i}", 100 + i % parents, 50 + i, pr_number=500 + i),
                                          _stacked(f"t_k{n}_{i}", f"c{i}", 100 + i % parents, 300 + i, pr_number=500 + i))],
                               f"ws-{n}")
                for i in range(parents):
                    self._observe(100 + i)
                with mock.patch.object(stack_parent, "stamped_parent", wraps=stack_parent.stamped_parent) as stamps, \
                        mock.patch.object(stack_parent, "_candidate", wraps=stack_parent._candidate) as candidates, \
                        mock.patch.object(stack_parent, "merged_prs_from_trail",
                                          wraps=stack_parent.merged_prs_from_trail) as landings:
                    body = _client()[1].get(f"{API}/v2/workstreams").json()
                linked = [u for w in body["workstreams"] for u in w["units"]
                          if (u["queue_reason"] or {}).get("kind") == "stack_parent"]
                self.assertEqual(len(linked), 2 * children)
                return stamps.call_count, candidates.call_count, landings.call_count

        self.assertEqual(visits(4, 1), (2 * (2 * 4 + 1), 2, 1))
        self.assertEqual(visits(16, 1), (2 * (2 * 16 + 1), 2, 1))  # many children of one parent
        self.assertEqual(visits(16, 8), (2 * (2 * 16 + 8), 16, 1))

    def test_landing_work_of_a_warm_list_is_linear_in_repositories(self):
        """Every bytecode Factonio runs inside the one landing read, so no loop in it escapes the count."""
        from unittest import mock

        from factonio.projections import stack_parent
        from factonio.repos import add_repo

        def steps(n: int) -> int:
            count = 0

            def trace(frame: Any, event: str, arg: Any) -> Any:
                nonlocal count
                if "factonio" not in frame.f_globals.get("__name__", ""):
                    return None
                frame.f_trace_opcodes = True
                count += event == "opcode"
                return trace

            def counted(*args: Any, **kwargs: Any) -> Any:
                previous = sys.gettrace()
                sys.settrace(trace)
                try:
                    return real(*args, **kwargs)
                finally:
                    sys.settrace(previous)

            real = stack_parent.merged_prs_from_trail
            with _home() as home:
                for i in range(n):
                    target = (f"acme/r{i:02}", f"https://github.com/acme/r{i:02}/pull/{{}}", "github", "#{}")
                    add_repo(target[0], local_path=str(home / "dev" / f"r{i:02}"), clone=False, inspect_remote=False)
                    self._seed(home, [_stacked(f"t_p{i}", "par", None, 0, target[0], pr_number=568),
                                      _stacked(f"t_k{i}", "kid", 568, 1, target[0], pr_number=700)], f"ws-{i:02}")
                    self._observe(568, target)
                self._land(568, "acme-r00", "ws-elsewhere")
                client = _client()[1]
                client.get(f"{API}/v2/workstreams")
                with mock.patch.object(stack_parent, "merged_prs_from_trail", side_effect=counted) as landings:
                    body = client.get(f"{API}/v2/workstreams").json()
                self.assertEqual(landings.call_count, 1)
                linked = {w["workstream"] for w in body["workstreams"] for u in w["units"]
                          if (u["queue_reason"] or {}).get("kind") == "stack_parent"}
                self.assertEqual(linked, {f"ws-{i:02}" for i in range(1, n)})  # `ws-00`'s parent landed
            return count

        four, sixteen, thirty_two = steps(4), steps(16), steps(32)
        self.assertGreater(sixteen, four)
        self.assertLessEqual((thirty_two - sixteen) / 16, (sixteen - four) / 12 * 1.05)

    def test_a_landing_matches_a_card_by_every_alias_of_its_repository(self):
        """A slug-only landing whose repository is withheld still settles by each registered alias, never another's."""
        from factonio import trail

        with _home():
            for number, slug in enumerate(("one", "TWO", "other"), start=1):
                self._land(number, slug, None)
            aliases = {"one": "Acme/holdout-x", "Two": "acme/HOLDOUT-x", "other": "acme/holdout-y"}
            for repo, numbers in (("acme/Holdout-X", [1, 2]), ("acme/holdout-y", [3]), ("acme/z", [])):
                cards = {"ws-a": [(repo, n) for n in (1, 2, 3)], "ws-b": []}
                found = trail.merged_prs_from_trail(["ws-a", "ws-b"], card_prs_by_workstream=cards, repo_aliases=aliases,
                                                    db_path=trail.trail_db_path())
                self.assertEqual({ws: [(m["repo"], m["number"]) for m in rows] for ws, rows in found.items()},
                                 {"ws-a": [(None, n) for n in numbers], "ws-b": []}, repo)

    def test_the_wire_model_rejects_an_inconsistent_parent(self):
        model = _schemas().QueueReasonV2
        for target in (GITHUB, GITLAB):
            self.assertEqual(model.model_validate(self._linked(73, target)).model_dump(), self._linked(73, target))
        good, url = self._linked(568), GITHUB[1].format(568)
        for name, bad in {
            "no parent": {**good, "parent": None}, "another kind": {**self.ORDINARY, "parent": good["parent"]},
            "another sentence": {**good, "sentence": STACKED.format("#569")}, "a Unit in on": {**good, "on": ["card:t_x"]},
            "a parent Unit": {**good, "parent": {**good["parent"], "unit_key": "card:t_x"}},
            "another number": {**good, "parent": {**good["parent"], "url": GITHUB[1].format(5680)}},
            "a trailing newline": {**good, "parent": {**good["parent"], "url": f"{url}\n"}},
            "a userinfo host": {**good, "parent": {**good["parent"], "url": url.replace("github.com", "a:b@github.com")}},
            "http": {**good, "parent": {**good["parent"], "url": url.replace("https", "http")}},
            "an MR URL": {**good, "parent": {**good["parent"], "url": GITLAB[1].format(568)}},
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                model.model_validate(bad)
        self.assertIsNone(model.model_validate({k: v for k, v in self.ORDINARY.items() if k != "parent"}).parent)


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
