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
import unittest
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Iterator, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import dependencies as deps  # noqa: E402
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
                                 {"pr:acme/api#1": {"kind": "upstream_unit", "sentence": ONE, "on": ["pr:acme/api#2"], "parent": None},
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


# ---- stack_parent: a proven unlanded stack parent Change (stamped Build + successful current gate observation) ----
STACK_T0 = 1_797_000_000.0  # the Builds' clock; gate observations are captured at STACK_T0 + 60 unless a test says not
STACK_HEAD = "a" * 40
ORDINARY = {"kind": "verify_not_started", "sentence": VERIFY, "on": [], "parent": None}


def _stack_sentence(ref: str) -> str:
    return f"Its Build passed. It's stacked on {ref}, which hasn't landed yet."


def _change_url(forge: str, change: int, host: Optional[str] = None) -> str:
    if forge == "gitlab":
        return f"https://{host or 'gitlab.com'}/acme/sample/-/merge_requests/{change}"
    return f"https://{host or 'github.com'}/acme/sample/pull/{change}"


def _stack_body(unit: str, stamp: Optional[str]) -> str:
    lines = f"- Target base branch: `child-base`\n- Stack parent Change: `{stamp}`\n" if stamp else ""
    return f"## Factonio Build Card\n- Repository: `acme/sample` (`/x`)\n- Unit: `{unit}`\n{lines}\n## Unit\nstacked on #7\n"


def _task(conn: Any, title: str, body: str, at: float, done: bool, number: int, skill: str = "build",
          parents: tuple[str, ...] = (), verdict: Optional[str] = None, tenant: str = "ws-st", url: Optional[str] = None) -> str:
    from unittest import mock

    from hermes_cli import kanban_db

    with mock.patch("time.time", return_value=at):
        cid = kanban_db.create_task(conn, title=title, body=body, assignee="factonio", tenant=tenant,
                                    skills=[f"factonio:{skill}"], initial_status="running", parents=parents)
        if done:
            meta = {"repo": "acme/sample", "pr_number": number, "head_sha": STACK_HEAD, **({"verdict": verdict} if verdict else {}),
                    **({"published_pr": url} if url else {})}
            assert kanban_db.complete_task(conn, cid, summary="ok", fire_lifecycle_hook=False, metadata=meta)
    return cid


@contextlib.contextmanager
def _stacked(stamp: Optional[str] = "acme/sample#7", *, parent_card: bool = True, forge: str = "github",
             waiting: bool = False, retry_stamp: Any = False, host: Optional[str] = None) -> Iterator[tuple[Path, Any]]:
    """Registered ``acme/sample`` (``forge``) and Workstream ``ws-st``: Build ``parent`` that published Change #7 (unless
    ``parent_card`` is false) and the child Build of Change #8 stamped ``stamp`` (finished, no Verify; ``waiting``: a
    todo Build whose Kanban parent is the running parent Build). With a ``retry_stamp`` (``None``: unstamped) the
    stamped Build is rejected and a later Retry Build carries that stamp. No read kicks a forge refresh: its
    wall-clock fail-closed snapshot would replace the observation a test controls, mid-read."""
    from unittest import mock

    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.repos import add_repo
    from tests._env import isolated_hermes_home

    ws.memo.clear()
    with isolated_hermes_home(stores=True) as home, \
            mock.patch("factonio.repos.kick_gate_refresh_if_due", return_value=None):
        repo = home / "dev" / "sample"
        (repo / ".git").mkdir(parents=True)
        add_repo("acme/sample", local_path=str(repo), clone=False, inspect_remote=False,
                 **({"forge": forge} if forge != "github" or host else {}), **({"host": host} if host else {}))
        with connect_closing(db_path=home / "kanban.db") as conn:
            up = _task(conn, "[build] Parent", _stack_body("parent", None), STACK_T0, not waiting, 7,
                       url=_change_url(forge, 7, host)) if parent_card else None
            first = _task(conn, "[build] Child", _stack_body("child", stamp), STACK_T0 + 1, not waiting, 8,
                          parents=(up,) if up and waiting else ())
            if waiting:
                conn.execute("UPDATE tasks SET status = 'todo' WHERE id = ?", (first,))
                conn.commit()
            if retry_stamp is not False:
                check = _task(conn, "[verify:code] #8", "## Verify\n", STACK_T0 + 2, True, 8, "verify-code", (first,), "fail")
                _task(conn, "[build] Retry child, still stacked on #7", _stack_body("child", retry_stamp), STACK_T0 + 3,
                      True, 8, parents=(check,))
        yield home, _client()[1]
    ws.memo.clear()


def _observe(change: int = 7, *, state: str = "OPEN", ok: bool = True, at: float = STACK_T0 + 60,
             forge: str = "github", head: str = STACK_HEAD, checks: tuple[str, ...] = (), url: Optional[str] = None) -> None:
    from datetime import datetime, timezone

    from factonio.trail.gate_snapshots import capture_gate_snapshot

    url = url or _change_url(forge, change)
    gate = {"ok": True, "repo": "acme/sample", "url": url, "state": state, "head_sha": head,
            "head_rollup_state": "SUCCESS", "check_details": [{"name": "ci", "status": c} for c in checks]} if ok else \
        {"ok": False, "repo": "acme/sample", "error": "HTTP 502 bad gateway"}
    assert capture_gate_snapshot(gate, repo_slug="acme-sample", forge=forge, change_id=change, url=url,
                                 now=datetime.fromtimestamp(at, timezone.utc))


def _stack_reads(client: Any, now: float = STACK_T0 + 61) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(child's reason, the detail)`` of ``ws-st`` read at ``now`` by both reads, which must agree."""
    from unittest import mock

    with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=int(now * 1000)):
        summary, detail = _both(client, "ws-st")
    _agree(unittest.TestCase(), summary, detail)
    child = next(u for u in detail["units"] if u["key"].endswith("#8") or u["title"] == "Child")  # todo: no Change
    return child["queue_reason"], detail


def _child(detail: dict[str, Any]) -> dict[str, Any]:
    return next(u for u in detail["units"] if u["title"] == "Child")


def _linked(test: unittest.TestCase, client: Any, ref: str = "#7", url: str = "https://github.com/acme/sample/pull/7",
            now: float = STACK_T0 + 61) -> tuple[dict[str, Any], str]:
    """``(detail, parent key)``: both reads serve the child the full same-Workstream ``stack_parent`` reason naming
    ``ref`` at ``url`` and its served ``Parent`` Unit, a distinct Unit."""
    reason, detail = _stack_reads(client, now)
    parent = next(u["key"] for u in detail["units"] if u["title"] == "Parent")
    test.assertEqual(reason, {"kind": "stack_parent", "sentence": _stack_sentence(ref), "on": [],
                              "parent": {"ref": ref, "url": url, "unit_key": parent}})
    test.assertNotEqual(parent, _child(detail)["key"])
    return detail, parent


class TestStackParentRoutes(unittest.TestCase):
    def test_stack_parent_same_workstream_parent_links_the_change_and_its_unit(self):
        with _stacked() as (_, client):
            _observe()
            _, parent = _linked(self, client)
            self.assertTrue(parent.endswith("#7"), parent)

    def test_stack_parent_closed_without_merge_is_unlanded(self):
        with _stacked() as (_, client):
            _observe(state="CLOSED")
            _linked(self, client)

    def test_stack_parent_outside_the_workstream_falls_back_even_when_freshly_observed(self):
        # No Unit of ws-st serves #7: a successful open observation of it, right away or later, proves nothing here.
        with _stacked(parent_card=False) as (_, client):
            _observe(checks=("pass",))
            for age in (0.001, 1, 24, 25, 100, 179):
                with self.subTest(age=age):
                    reason, detail = _stack_reads(client, STACK_T0 + 60 + age)
                    self.assertEqual(reason, ORDINARY)
                    self.assertNotIn("acme/sample/pull/7", json.dumps(detail))

    def test_stack_parent_gitlab_uses_the_merge_request_reference(self):
        with _stacked(forge="gitlab") as (_, client):
            _observe(forge="gitlab")
            _linked(self, client, "!7", "https://gitlab.com/acme/sample/-/merge_requests/7")

    def test_stack_parent_doubt_serves_the_ordinary_reason(self):
        cases = {
            "merged": {"observe": {"state": "MERGED"}}, "never observed": {"observe": None},
            "failed read after open": {"observe": {}, "then": {"ok": False, "at": STACK_T0 + 61}, "now": STACK_T0 + 62},
            "future-dated": {"observe": {"at": STACK_T0 + 600}}, "due": {"observe": {}, "now": STACK_T0 + 86_400 * 30},
            "another Change observed": {"observe": {"change": 6}},
        }
        for name, case in cases.items():
            with self.subTest(name), _stacked(parent_card=name != "merged") as (_, client):
                for found in (case["observe"], case.get("then")):
                    if found is not None:
                        _observe(**found)
                self.assertEqual(_stack_reads(client, case.get("now", STACK_T0 + 61))[0], ORDINARY)

    def test_stack_parent_needs_one_valid_stamp_in_the_builds_own_repository(self):
        stamps = {"none (free text only)": None, "malformed": "acme/sample#x7", "zero": "acme/sample#0",
                  "self": "acme/sample#8", "unregistered": "acme/other#7",
                  "duplicate": "acme/sample#7`\n- Stack parent Change: `acme/sample#9"}
        for name, stamp in stamps.items():
            with self.subTest(name), _stacked(stamp) as (_, client):
                _observe()
                _observe(8)
                self.assertEqual(_stack_reads(client)[0], ORDINARY)

    def test_stack_parent_a_retry_without_a_stamp_never_reports_the_old_stack(self):
        with _stacked(retry_stamp=None) as (_, client):
            _observe()
            self.assertEqual(_stack_reads(client)[0], ORDINARY)
        with _stacked(retry_stamp="acme/sample#7") as (_, client):  # control: the Retry's own stamp counts
            _observe()
            self.assertEqual(_stack_reads(client)[0]["kind"], "stack_parent")

    def test_stack_parent_a_direct_upstream_wait_comes_first(self):
        with _stacked(waiting=True) as (_, client):
            _observe()
            self.assertEqual(_stack_reads(client)[0]["kind"], "upstream_unit")

    def test_stack_parent_landing_and_gate_changes_show_on_the_next_warm_read(self):
        from factonio import trail

        with _stacked() as (_, client):
            _observe()
            self.assertEqual(_stack_reads(client)[0]["kind"], "stack_parent")
            _observe(ok=False, at=STACK_T0 + 61)  # a gate-only transition re-keys the warm view
            self.assertEqual(_stack_reads(client, STACK_T0 + 62)[0], ORDINARY)
            _observe(at=STACK_T0 + 63)
            self.assertEqual(_stack_reads(client, STACK_T0 + 64)[0]["kind"], "stack_parent")
            trail.log_decision("land_change", workstream="ws-elsewhere", repo_slug="acme-sample", phase="merge",
                               why="merged", evidence={"change_id": 7, "repo": "acme/sample"}, result="merged")
            self.assertEqual(_stack_reads(client, STACK_T0 + 64)[0], ORDINARY)  # a landing beats the cached open
            ws.memo.clear()  # restart
            self.assertEqual(_stack_reads(client, STACK_T0 + 64)[0], ORDINARY)

    def test_stack_parent_keeps_badges_actions_attention_and_refresh_targets(self):
        def facts(stamp: Optional[str], parent_card: bool) -> tuple[Any, ...]:
            with _stacked(stamp, parent_card=parent_card) as (home, client):
                _observe()
                before = enrichment_snapshot(home)
                reason, detail = _stack_reads(client)
                for _ in range(2):
                    _stack_reads(client)
                self.assertEqual(_changed(before, enrichment_snapshot(home)), set())
                targets = [(t["repo_slug"], t["change_id"]) for v in ws.load_scope(only="ws-st").views
                           for t in v[1]["gate_targets"]]
                units = [(u["key"], u["badge"], u["actions"], u.get("need")) for u in detail["units"]]
                return reason["kind"], units, detail["needs_you_count"], detail["status"], targets

        for parent_card, kind in ((True, "stack_parent"), (False, "verify_not_started")):
            with self.subTest(parent_card=parent_card):
                stacked, plain = facts("acme/sample#7", parent_card), facts(None, parent_card)
                self.assertEqual((stacked[0], plain[0]), (kind, "verify_not_started"))
                self.assertEqual(stacked[1:], plain[1:])
                self.assertEqual((("acme-sample", 7) in stacked[4]), parent_card)  # served here, else never read


def _sibling_stack(conn: Any, title: str, at: float, tenant: str, number: Optional[int]) -> str:
    """Another Build stacked on ``acme/sample#7`` on ``tenant``: finished as Change ``number``, else still running."""
    return _task(conn, f"[build] {title}", _stack_body(title.lower(), "acme/sample#7"), at, number is not None,
                 number or 0, tenant=tenant)


def _scope_reasons(client: Any, now: float = STACK_T0 + 61, cold: bool = True) -> dict[str, dict[str, Any]]:
    """Each Workstream's Unit title -> ``(key, queue_reason)``, equal in a joint global list read and in each detail
    read (alone and cold unless ``cold`` is false)."""
    from unittest import mock

    out: dict[str, dict[str, Any]] = {}
    with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=int(now * 1000)):
        if cold:
            ws.memo.clear()
        listing = client.get(f"{API}/v2/workstreams", params={"scope": "global"}).json()["workstreams"]
        for name in ("ws-st", "ws-other"):
            if cold:
                ws.memo.clear()
            detail = client.get(f"{API}/v2/workstreams/{name}").json()
            summary = next(w for w in listing if w["workstream"] == name)
            out[name] = {u["title"]: (u["key"], u["queue_reason"]) for u in detail["units"]}
            assert out[name] == {u["title"]: (u["key"], u["queue_reason"]) for u in summary["units"]}, (name, summary)
    return out


class TestStackParentRetry1(unittest.TestCase):
    def _two_workstreams(self, parent_card: bool = True) -> Any:
        stack = _stacked(parent_card=parent_card)
        home, client = stack.__enter__()
        self.addCleanup(stack.__exit__, None, None, None)
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=home / "kanban.db") as conn:
            _sibling_stack(conn, "Other", STACK_T0 + 4, "ws-other", 9)
        return home, client

    def test_stack_parent_one_observation_reads_alike_in_every_projection_scope(self):
        # A shared stamp, but only ws-st serves #7: only its own child qualifies, in the joint list (either order of
        # cold reads) and in each scoped detail, cold and warm; ws-other's child never borrows ws-st's evidence.
        _, client = self._two_workstreams()
        _observe()
        for cold in (True, False):
            with self.subTest(cold=cold):
                found = _scope_reasons(client, cold=cold)
                parent_key, child = found["ws-st"]["Parent"][0], found["ws-st"]["Child"][1]
                self.assertEqual(child, {"kind": "stack_parent", "sentence": _stack_sentence("#7"), "on": [], "parent": {
                    "ref": "#7", "url": "https://github.com/acme/sample/pull/7", "unit_key": parent_key}})
                self.assertEqual(found["ws-other"]["Other"][1], ORDINARY)

    def test_stack_parent_deadline_is_the_same_on_every_workstream(self):
        # The existing gate deadline (`gate_snapshot_ttl_s`) alone, at the parent's served target head, in every scope:
        # ws-st serves #7 (settled at that head or with no served head: 180 s; pending checks or a moved head: 25 s);
        # ws-other never does, so its child never shows the stack, like ws-st's own child once no Unit serves #7.
        cases = {"settled, served head": (True, STACK_HEAD, ("pass",), 180),
                 "settled, no served head": (None, STACK_HEAD, ("pass",), 180),
                 "settled, served by neither": (False, STACK_HEAD, ("pass",), 0),
                 "moved head": (True, "b" * 40, ("pass",), 25), "pending checks": (True, STACK_HEAD, ("running",), 25)}
        for name, (parent_card, head, checks, ttl) in cases.items():
            with self.subTest(name):
                home, client = self._two_workstreams(parent_card is not False)
                if parent_card is None:
                    _set_run_meta(home, 7, head_sha=None)
                _observe(head=head, checks=checks)
                for age in sorted({1, 24, 25, 30, 179, 180, max(ttl - 1, 1), max(ttl, 1)}):
                    want = [("stack_parent" if age < ttl else "verify_not_started"), "verify_not_started"]
                    found = _scope_reasons(client, STACK_T0 + 60 + age)
                    self.assertEqual([found[w][t][1]["kind"] for w, t in (("ws-st", "Child"), ("ws-other", "Other"))],
                                     want, (name, age))

    def test_stack_parent_a_sibling_on_the_same_parent_never_owns_it(self):
        for parent_card in (False, True):
            with self.subTest(parent_card=parent_card), _stacked(parent_card=parent_card) as (home, client):
                from hermes_cli.kanban_db_connect import connect_closing

                with connect_closing(db_path=home / "kanban.db") as conn:
                    _sibling_stack(conn, "Sibling", STACK_T0 + 4, "ws-st", None)  # still building: no handoff
                _observe()
                if parent_card:
                    _linked(self, client)
                else:  # the still-running sibling grouped on #7 is stacked on it: no owner, no stack fact
                    self.assertEqual(_stack_reads(client)[0], ORDINARY)

    def test_stack_parent_a_conflicting_build_repository_vetoes_the_stamp(self):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos import add_repo

        for conflict in (None, "pr", "local"):
            with self.subTest(conflict=conflict), _stacked() as (home, client):
                other = home / "dev" / "other"
                (other / ".git").mkdir(parents=True)
                add_repo("acme/other", local_path=str(other), clone=False, inspect_remote=False)
                _observe()
                with connect_closing(db_path=home / "kanban.db") as conn:
                    for run_id, raw in conn.execute("SELECT id, metadata FROM task_runs").fetchall():
                        meta = json.loads(raw)
                        if conflict and meta.get("pr_number") == 8:
                            meta["repo"] = "acme/other"
                            if conflict == "local":
                                meta.pop("pr_number")
                                meta.update(branch="child", base_branch="main")
                            conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (json.dumps(meta), run_id))
                    conn.commit()
                ws.memo.clear()
                if conflict:
                    reason, detail = _stack_reads(client)
                    self.assertEqual(reason, ORDINARY)
                    self.assertNotIn("acme/sample/pull/7", json.dumps(_child(detail)))
                else:
                    _linked(self, client)

    def test_stack_parent_stamp_never_reaches_the_cards_response(self):
        for stamp in ("acme/sample#7", "/home/u/.hermes/profiles/x#7", "acme-sample#7"):
            with self.subTest(stamp=stamp), _stacked(stamp) as (_, client):
                _observe()
                for params in ({"workstream": "ws-st"}, {}):
                    response = client.get(f"{API}/cards", params=params)
                    self.assertEqual(response.status_code, 200, response.text)
                    cards = response.json()["cards"]
                    self.assertTrue(cards)
                    self.assertFalse([c for c in cards if "stack_parent" in c or "handoffs" in c], params)
                    self.assertNotIn(stamp, response.text)
                want = "stack_parent" if stamp == "acme/sample#7" else "verify_not_started"
                self.assertEqual(_stack_reads(client)[0]["kind"], want)  # shape-checked before serving

    def test_stack_parent_reads_after_an_expanded_cards_fetch_never_race_a_forge_refresh(self):
        # CI's race made deterministic: `GET /cards?workstream=` kicks a background Merge Gate refresh of #7, whose
        # observation (STACK_T0 + 60) is stale at the wall clock; landing it before the reads must change nothing.
        from factonio.trail.gate_snapshots import read_gate_snapshot
        from tests._env import _join_gate_refresher

        with _stacked() as (_, client):
            _observe()
            before = read_gate_snapshot("acme-sample", 7)
            self.assertEqual(client.get(f"{API}/cards", params={"workstream": "ws-st"}).status_code, 200)
            _join_gate_refresher()
            self.assertEqual(read_gate_snapshot("acme-sample", 7), before)
            self.assertEqual(_stack_reads(client)[0]["kind"], "stack_parent")


def _set_run_meta(home: Path, number: int, task_id: Optional[str] = None, **extra: Any) -> None:
    """Merge ``extra`` into the recorded run metadata of Change ``number`` (only ``task_id``'s runs when given)."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=home / "kanban.db") as conn:
        for run_id, tid, raw in conn.execute("SELECT id, task_id, metadata FROM task_runs").fetchall():
            meta = json.loads(raw or "{}")
            if meta.get("pr_number") == number and task_id in (None, tid):
                conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (json.dumps({**meta, **extra}), run_id))
        conn.commit()
    ws.memo.clear()


def _poll(client: Any, ages: range, refreshes: tuple[int, ...] = ()) -> list[str]:
    """The child's reason kind on each read at ``STACK_T0 + 60 + age``; each settled refresh lands at its age first."""
    landing, kinds = sorted(refreshes), []
    for age in ages:
        while landing and landing[0] <= age:
            _observe(at=STACK_T0 + 60 + landing.pop(0), checks=("pass",))
        kinds.append(_stack_reads(client, STACK_T0 + 60 + age)[0]["kind"])
    return kinds


class TestStackParentRetry2(unittest.TestCase):
    def test_stack_parent_never_flickers_at_the_desktop_refresh_cadence(self):
        # A gate refresh every 60 s lands 2 s later; reads every 5 s for 300 s: the open, settled parent stays shown.
        with _stacked() as (_, client):
            _observe(checks=("pass",))
            kinds = _poll(client, range(1, 302, 5), tuple(60 * k + 2 for k in range(1, 6)))
            self.assertEqual((len(kinds), set(kinds)), (61, {"stack_parent"}))

    def test_stack_parent_outside_the_workstream_never_shows_while_polled(self):
        # The same cadence, but no Unit of ws-st serves #7: from the first read on, it stays the ordinary reason.
        with _stacked(parent_card=False) as (_, client):
            _observe(checks=("pass",))
            self.assertEqual(_stack_reads(client, STACK_T0 + 60.001)[0], ORDINARY)
            kinds = _poll(client, range(1, 302, 5), tuple(60 * k + 2 for k in range(1, 6)))
            self.assertEqual((len(kinds), set(kinds)), (61, {"verify_not_started"}))

    def test_stack_parent_each_workstream_clocks_its_own_served_head_in_every_scope(self):
        # ws-other serves #7 through its own Build and its Verify at ``other_head``; ws-st at the parent Build's head. Neither
        # Workstream's head changes the other's reason, so the joint list and each scoped detail agree.
        from hermes_cli.kanban_db_connect import connect_closing

        for other_head, want in ((STACK_HEAD, ["stack_parent"] * 2), ("c" * 40, ["stack_parent", "verify_not_started"])):
            with self.subTest(other_head=other_head), _stacked() as (home, client):
                with connect_closing(db_path=home / "kanban.db") as conn:
                    _sibling_stack(conn, "Other", STACK_T0 + 4, "ws-other", 9)
                    owner = _task(conn, "[build] Other parent", _stack_body("other-parent", None), STACK_T0 + 3, True, 7,
                                  tenant="ws-other", url=_change_url("github", 7))
                    seen = _task(conn, "[verify:code] #7", "## Verify\n", STACK_T0 + 5, True, 7, "verify-code", tenant="ws-other")
                for cid in (owner, seen):
                    _set_run_meta(home, 7, cid, head_sha=other_head)
                _observe(checks=("pass",))
                for cold in (True, False):
                    found = _scope_reasons(client, STACK_T0 + 160, cold)
                    self.assertEqual([found["ws-st"]["Child"][1]["kind"], found["ws-other"]["Other"][1]["kind"]], want)

    def test_stack_parent_needs_one_forge_and_host_across_registry_observation_and_build(self):
        ghe, port, lab = "ghe.example.com", "ghe.example.com:8443", "https://gitlab.com/acme/sample/-/merge_requests/7"
        cases = {  # (registry, observation, the Build's own handoff URL, the served parent URL or None: ordinary)
            "github.com read vs Enterprise registration": ({"host": ghe}, {}, None, None),
            "Enterprise read and registration": ({"host": ghe}, {"url": _change_url("github", 7, ghe)}, None,
                                                 _change_url("github", 7, ghe)),
            "Enterprise Build on its registered port": ({"host": port}, {"url": _change_url("github", 7, port)},
                                                        _change_url("github", 8, port), _change_url("github", 7, port)),
            "Enterprise Build without the registered port": ({"host": port}, {"url": _change_url("github", 7, port)},
                                                             _change_url("github", 8, ghe), None),
            "GitHub Build vs GitLab re-registration": ({"forge": "gitlab"}, {"forge": "gitlab"}, _change_url("github", 8), None),
            "Enterprise Build vs GitLab re-registration": ({"forge": "gitlab"}, {"forge": "gitlab"}, _change_url("github", 8, ghe), None),
            "unreadable Build handoff": ({}, {}, "https://github.com/acme/sample/pulls/8", None),
            "GitLab Build and registration": ({"forge": "gitlab"}, {"forge": "gitlab"}, _change_url("gitlab", 8), lab),
            "GitHub read vs GitLab registration": ({"forge": "gitlab"}, {"forge": "gitlab", "url": _change_url("github", 7)}, None, None),
        }
        for name, (registry, observe, handoff, url) in cases.items():
            with self.subTest(name), _stacked(**registry) as (home, client):
                if handoff:
                    _set_run_meta(home, 8, published_pr=handoff)
                _observe(**observe)
                if url is None:
                    reason, detail = _stack_reads(client)
                    self.assertEqual(reason, ORDINARY)
                    for link in ("pull/7", "merge_requests/7"):
                        self.assertNotIn(link, json.dumps(_child(detail)))
                else:
                    _linked(self, client, "!7" if "merge_requests" in url else "#7", url)

    def test_stack_parent_an_old_parent_card_on_another_forge_or_host_is_not_the_parent_unit(self):
        # After a GitLab re-registration, a parent card handed off on github.com or an Enterprise host, or with an
        # unreadable handoff, owns no GitLab !7: with no owner here the child keeps the ordinary reason.
        for parent_url, owned in ((_change_url("github", 7), False), (_change_url("github", 7, "ghe.example.com"), False),
                                  ("https://gitlab.com/acme/sample/merge_requests/7", False), (_change_url("gitlab", 7), True)):
            with self.subTest(parent_url=parent_url), _stacked(forge="gitlab") as (home, client):
                _set_run_meta(home, 7, published_pr=parent_url)
                _set_run_meta(home, 8, published_pr=_change_url("gitlab", 8))
                _observe(forge="gitlab")
                if owned:
                    _linked(self, client, "!7", _change_url("gitlab", 7))
                else:
                    self.assertEqual(_stack_reads(client)[0], ORDINARY)


def _subgroup(home: Path, repo: str) -> str:
    """Re-home every ``ws-st`` card and run on registered GitLab ``repo`` (``acme/sample`` stays registered); its slug."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.metrics.card_repos import registry_snapshot
    from factonio.repos import add_repo

    if repo != "acme/sample":
        local = home / "dev" / repo.replace("/", "-")
        (local / ".git").mkdir(parents=True)
        add_repo(repo, local_path=str(local), clone=False, inspect_remote=False, forge="gitlab")
    with connect_closing(db_path=home / "kanban.db") as conn:
        for cid, body in conn.execute("SELECT id, body FROM tasks").fetchall():
            conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body.replace("acme/sample", repo), cid))
        for run_id, raw in conn.execute("SELECT id, metadata FROM task_runs").fetchall():
            conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (raw.replace("acme/sample", repo), run_id))
        conn.commit()
    ws.memo.clear()
    return next(v["slug"] for v in registry_snapshot()[0].values() if v["repo"] == repo)


class TestStackParentRetry3(unittest.TestCase):
    def test_stack_parent_a_newer_verify_head_without_run_targets_moves_the_parent_head(self):
        # A newer Verify Card names #7 in its title and header and completes with only ``head_sha`` and ``verdict``:
        # the Workstream's served #7 target is at that head, so the stored a*40 observation is moved (due at 25 s)
        # with or without the redundant run ``repo`` / ``pr_number``, in every read. Without the parent Build no Unit
        # published #7, so the Verify alone never establishes a parent.
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.trail.gate_snapshots import PENDING_TTL_S, TERMINAL_TTL_S

        body = ("## Factonio Code Check Card\n- Repository: `acme/sample` (`/x`)\n- Pull Request: `acme/sample#7`\n"
                "- Expected HEAD SHA: `{head}`\n")
        for parent_card, redundant, head in ((True, False, "b" * 40), (False, False, "b" * 40), (True, True, "b" * 40),
                                             (False, True, "b" * 40), (True, False, STACK_HEAD), (False, False, STACK_HEAD)):
            with self.subTest(parent_card=parent_card, redundant=redundant, head=head[0]), \
                    _stacked(parent_card=parent_card) as (home, client):
                with connect_closing(db_path=home / "kanban.db") as conn:
                    cid = _task(conn, "[verify:code] acme/sample#7", body.format(head=head), STACK_T0 + 5, True, 7, "verify-code")
                    meta = {"head_sha": head, "verdict": "pass", **({"repo": "acme/sample", "pr_number": 7} if redundant else {})}
                    conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = ?", (json.dumps(meta), cid))
                    conn.commit()
                ws.memo.clear()
                _observe(checks=("pass",))
                ttl = PENDING_TTL_S if head != STACK_HEAD else TERMINAL_TTL_S
                for age in (1, ttl - 1, ttl, 100, TERMINAL_TTL_S):
                    for cold in (True, False):
                        if cold:
                            ws.memo.clear()
                        reason, detail = _stack_reads(client, STACK_T0 + 60 + age)
                        shown = parent_card and age < ttl
                        self.assertEqual(reason["kind"], "stack_parent" if shown else "verify_not_started", (age, cold))
                        if shown:
                            self.assertIn(reason["parent"]["unit_key"], {u["key"] for u in detail["units"]})

    def test_stack_parent_gitlab_subgroup_stamp_serves_the_merge_request(self):
        # `stack_sections` writes the full registered path; a subgroup project is stamped, bound and linked like
        # a two-component one, its parent Unit a distinct same-Workstream Unit.
        from datetime import datetime, timezone

        from factonio.orchestrator.build import stack_sections
        from factonio.trail.gate_snapshots import capture_gate_snapshot

        for repo in ("acme/sample", "acme/team/sample"):
            with self.subTest(repo=repo), _stacked(None, forge="gitlab") as (home, client):
                header, _ = stack_sections(full_repo=repo, target_base="parent", default_branch="main", stack_parent_pr=7,
                                           publish_policy="auto", forge="gitlab")
                self.assertIn(f"- Stack parent Change: `{repo}#7`\n", header)
                from hermes_cli.kanban_db_connect import connect_closing

                with connect_closing(db_path=home / "kanban.db") as conn:
                    conn.execute("UPDATE tasks SET body = replace(body, '\n\n## Unit', ?) WHERE title = '[build] Child'",
                                 ("\n" + header + "\n## Unit",))
                    conn.commit()
                slug = _subgroup(home, repo)
                url = f"https://gitlab.com/{repo}/-/merge_requests/7"
                self.assertTrue(capture_gate_snapshot(
                    {"ok": True, "repo": repo, "url": url, "state": "OPEN", "head_sha": STACK_HEAD, "check_details": []},
                    repo_slug=slug, forge="gitlab", change_id=7, url=url, now=datetime.fromtimestamp(STACK_T0 + 60, timezone.utc)))
                _linked(self, client, "!7", url)

    def test_stack_parent_malformed_subgroup_stamps_stay_ordinary(self):
        for stamp in ("acme//sample#7", "/acme/team/sample#7", "acme/team/sample/#7", "acme/team/other#7", "acme/team/sample#0"):
            with self.subTest(stamp=stamp), _stacked(stamp.replace("acme/team/sample", "acme/sample"), forge="gitlab") as (home, client):
                _subgroup(home, "acme/team/sample")
                self.assertEqual(_stack_reads(client)[0], ORDINARY)


class _Counted(Mapping[str, Any]):
    """A stack stamp counting every read of it (key lookups and iteration) into ``count[0]``."""

    def __init__(self, raw: Mapping[str, Any], count: list[int]) -> None:
        self.raw, self.count = raw, count

    def __getitem__(self, key: str) -> Any:
        self.count[0] += 1
        return self.raw[key]

    def __len__(self) -> int:
        return len(self.raw)

    def __iter__(self) -> Iterator[str]:
        self.count[0] += 1
        return iter(self.raw)


class TestStackParentLinearCost(unittest.TestCase):
    def test_stack_parent_stamp_visits_grow_linearly_with_builds_on_one_parent(self):
        # 100, 200 and 400 finished Builds stamped on the one served parent #7, each its own Queued Unit: both reads
        # serve every one the stack reason while the stamps are read a bounded number of times per Build.
        from unittest import mock

        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.metrics import card_memo

        real, visits = card_memo._stack_parent, {}
        for n in (100, 200, 400):
            count = [0]
            with self.subTest(builds=n), _stacked() as (home, client):
                with connect_closing(db_path=home / "kanban.db") as conn:
                    for k in range(n - 1):
                        _sibling_stack(conn, f"Sib{k}", STACK_T0 + 4, "ws-st", 100 + k)
                _observe()
                with mock.patch.object(card_memo, "_stack_parent",
                                       lambda header, c=count: None if (found := real(header)) is None else _Counted(found, c)):
                    ws.memo.clear()
                    _, detail = _stack_reads(client)
                kinds = [(u["queue_reason"] or {}).get("kind") for u in detail["units"] if u["title"] != "Parent"]
                self.assertEqual((len(kinds), set(kinds)), (n, {"stack_parent"}))
                visits[n] = count[0]
        self.assertLessEqual(visits[400], 12 * 400, visits)
        for small, big in ((100, 200), (200, 400)):
            self.assertLessEqual(visits[big], 2 * visits[small] + 24, visits)  # linear: e31c5911 grew 4x per doubling

    def test_stack_parent_builds_on_one_parent_share_one_membership_set(self):
        from factonio.projections import stack_reads

        registry = {"acme-sample": {"slug": "acme-sample", "repo": "acme/sample", "forge": "github"}}
        cards = [{"id": str(i), "phase": "build", "repo_stamp": "acme/sample", "pr": {"repo": "acme/sample", "number": 100 + i}}
                 for i in range(300)]
        builds = [{"id": str(i), "stack_parent": {"repo": "acme/sample" if i % 2 else "acme-sample", "number": 7 + i % 3}}
                  for i in range(300)]
        own = [{"forge": "github", "repo": "acme/sample", "repo_slug": "acme-sample", "change_id": c, "head_sha": None} for c in (7, 8)]
        targets, gates = stack_reads.gather({"ws": cards}, {"workstreams": {"ws": {"change_gates": []}}}, {"ws": own},
                                            registry, {"ws": builds})
        by_parent: dict[int, list[Any]] = {}
        for t in targets["ws"].values():
            by_parent.setdefault(t["change_id"], []).append(t["stacked"])
        self.assertEqual(sorted(by_parent), [7, 8, 9])
        for change, sets in by_parent.items():
            with self.subTest(change=change):
                self.assertEqual(len({id(m) for m in sets}), 1)  # one shared collection, never a copy per Build
                self.assertIsInstance(sets[0], frozenset)
                self.assertEqual(sets[0], {str(i) for i in range(300) if 7 + i % 3 == change})  # by repo or slug alike
        self.assertEqual({c: t["served"] for t in targets["ws"].values() for c in [t["change_id"]]}, {7: True, 8: True, 9: False})
        self.assertEqual(gates, {"ws": []})


class TestStackParentContract(unittest.TestCase):
    def test_stack_parent_reason_invariants(self):
        schemas = _schemas()
        ok = {"kind": "stack_parent", "sentence": _stack_sentence("#568"), "on": [],
              "parent": {"ref": "#568", "url": "https://github.com/acme/api/pull/568", "unit_key": "pr:acme/api#568"}}
        schemas.QueueReasonV2.model_validate(ok)
        schemas.QueueReasonV2.model_validate({**ok, "sentence": _stack_sentence("!5"), "parent": {**ok["parent"], "ref": "!5"}})
        parent = ok["parent"]
        bad = [{**ok, "sentence": _stack_sentence("#567")}, {**ok, "parent": None}, {k: ok[k] for k in ("kind", "sentence", "on")},
               {**ok, "on": ["pr:x"]}, {**ok, "parent": {**parent, "url": "http://github.com/x"}},
               {**ok, "parent": {**parent, "url": "javascript:alert(1)"}}, {**ok, "parent": {**parent, "url": "https://a b"}},
               {**ok, "parent": {**parent, "ref": "568"}}, {**ok, "parent": {**parent, "unit_key": ""}},
               {**ok, "parent": {**parent, "unit_key": None}}, {**ok, "parent": {k: parent[k] for k in ("ref", "url")}},
               {**ORDINARY, "parent": parent}, {**ok, "parent": {**parent, "extra": 1}}]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                schemas.QueueReasonV2.model_validate(payload)
        self.assertIsNone(schemas.QueueReasonV2.model_validate({k: ORDINARY[k] for k in ("kind", "sentence", "on")}).parent)

    def test_stack_parent_unit_key_names_another_served_unit(self):
        from types import SimpleNamespace

        schemas = _schemas()
        reason = schemas.QueueReasonV2.model_validate({
            "kind": "stack_parent", "sentence": _stack_sentence("#7"), "on": [],
            "parent": {"ref": "#7", "url": "https://github.com/acme/api/pull/7", "unit_key": "pr:acme/api#7"}})

        def unit(key: str, r: Any = None) -> Any:
            return SimpleNamespace(key=key, badge="Queued", queue_reason=r)

        schemas._check_dependencies(None, [unit("pr:acme/api#8", reason), unit("pr:acme/api#7")])
        for units in ([unit("pr:acme/api#8", reason)], [unit("pr:acme/api#7", reason)]):
            with self.subTest(units=units), self.assertRaises(ValueError):
                schemas._check_dependencies(None, units)

    def test_stack_parent_clock_and_landing_veto(self):
        from factonio.trail.gate_snapshots import PENDING_TTL_S, TERMINAL_TTL_S

        seen = {"ok": True, "checked_at": "2026-12-20T00:00:10Z", "head_sha": None, "has_required_checks": None, "ci": {}}
        at = 1_797_724_810_000  # seen["checked_at"] in UTC epoch ms
        cand = {"u": {"reason": {"kind": "stack_parent"}, "observation": seen, "change": ["acme/a", 7], "head_sha": None}}
        self.assertEqual(deps.stack_at(cand, at, frozenset()), {"u": {"kind": "stack_parent"}})
        self.assertEqual(deps.stack_at(cand, at + PENDING_TTL_S * 1000 - 1, frozenset()), {"u": {"kind": "stack_parent"}})
        for now, landed in ((at - 1, frozenset()), (at + PENDING_TTL_S * 1000, frozenset()),
                            (at, frozenset({("acme/a", 7)})), (at, None)):
            self.assertEqual(deps.stack_at(cand, now, landed), {}, (now, landed))
        self.assertEqual(deps.stack_at({"u": {**cand["u"], "observation": {**seen, "checked_at": None}}}, at, frozenset()), {})
        self.assertEqual(deps.stack_at({"u": {k: v for k, v in cand["u"].items() if k != "observation"}}, at, frozenset()), {})
        self.assertEqual(deps.stack_at(None, at, frozenset()), {})
        # A settled observation: the terminal deadline at its served head or with none served; a moved head is due
        # at the pending one. The existing deadline alone: no other age cap.
        settled = {**cand["u"], "observation": {**seen, "head_sha": STACK_HEAD, "ci": {"checks_passed": 1, "checks_failed": 0, "checks_pending": 0}}}
        for found, ttl in (({"head_sha": None}, TERMINAL_TTL_S), ({"head_sha": STACK_HEAD}, TERMINAL_TTL_S),
                           ({"head_sha": "b" * 40}, PENDING_TTL_S)):
            self.assertEqual(deps.stack_at({"u": {**settled, **found}}, at + ttl * 1000 - 1, frozenset()), {"u": {"kind": "stack_parent"}}, found)
            self.assertEqual(deps.stack_at({"u": {**settled, **found}}, at + ttl * 1000, frozenset()), {}, found)
        payload = {"units": [{"key": "u", "queue_reason": dict(ORDINARY)}, {"key": "v", "queue_reason": None}]}
        served = deps.apply_stack(payload, {"u": {"kind": "stack_parent"}, "v": {"kind": "stack_parent"}})
        self.assertEqual([u["queue_reason"] for u in served["units"]], [{"kind": "stack_parent"}, None])
        self.assertEqual(payload["units"][0]["queue_reason"], ORDINARY)  # the memoized payload is untouched


def _put_run_meta(home: Path, title: str, meta: dict[str, Any], body: Optional[tuple[str, str]] = None) -> None:
    """Replace the recorded run metadata of the ``ws-st`` card titled ``title`` by ``meta`` (plus its head); ``body``:
    an ``(old, new)`` replacement in its body."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=home / "kanban.db") as conn:
        (cid,) = conn.execute("SELECT id FROM tasks WHERE title = ?", (title,)).fetchone()
        conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = ?", (json.dumps({"head_sha": STACK_HEAD, **meta}), cid))
        if body:
            conn.execute("UPDATE tasks SET body = replace(body, ?, ?) WHERE id = ?", (*body, cid))
        conn.commit()
    ws.memo.clear()


class TestStackParentHandoffEvidence(unittest.TestCase):
    """Every structured handoff the child and the parent Build record must be readable and name its own Change on the
    registered forge, host and path; only a genuinely omitted one proves nothing. Title text never repairs one."""

    PARENT_TEXT = ("stacked on #7", "Change acme/sample#7")  # the parent's numbered target, in its card text only
    CHILD_TEXT = ("## Factonio Build Card\n", "## Factonio Build Card\nacme/sample#8\n")  # read before its stamp

    def _assert_reads(self, client: Any, linked: bool) -> None:
        for cold in (True, False):
            if cold:
                ws.memo.clear()
            if linked:
                _linked(self, client)
            else:
                reason, detail = _stack_reads(client)
                self.assertEqual(reason, ORDINARY)
                self.assertNotIn("acme/sample/pull/7", json.dumps(_child(detail)))

    def test_stack_parent_unreadable_url_only_handoffs_never_fall_back_to_the_card_text(self):
        bad, ghe = "https://ghe.example.com/acme/sample/pulls/7", "https://ghe.example.com/acme/sample/pull/7"
        cases = [  # (card, its recorded metadata, linked)
            ("Parent", {"published_pr": bad}, False), ("Parent", {"published_pr": bad, "repo": "acme/sample", "pr_number": 7}, False),
            ("Parent", {"pr_url": ghe}, False), ("Parent", {"published_pr": "https://github.com/acme/sample/pull/7/files"}, False),
            ("Parent", {"published_pr": "https://github.com/acme/other/pull/7", "repo": "acme/sample", "pr_number": 7}, False),
            ("Child", {"published_pr": bad.replace("/7", "/8")}, False), ("Child", {"pr_url": ghe.replace("/7", "/8")}, False),
            # positive controls: a readable matching URL alone, or, for the child, nothing at all (the text target, no
            # URL supplied); a parent that published nothing is never established by its text
            ("Parent", {"published_pr": _change_url("github", 7)}, True), ("Parent", {}, False),
            ("Child", {"published_pr": _change_url("github", 8)}, True), ("Child", {}, True)]
        for card, meta, linked in cases:
            with self.subTest(card=card, meta=meta), _stacked() as (home, client):
                _put_run_meta(home, f"[build] {card}", meta, self.PARENT_TEXT if card == "Parent" else self.CHILD_TEXT)
                _observe()
                self._assert_reads(client, linked)

    def test_stack_parent_false_zero_or_conflicting_handoffs_on_either_build_keep_the_ordinary_reason(self):
        number = {"Parent": 7, "Child": 8}
        cases = [  # (card, fields merged into its recorded repo / pr_number metadata, linked)
            *((card, {key: bad}, False) for card in number for key in ("published_pr", "pr_url") for bad in (False, 0, True, [], {})),
            ("Child", {"published_pr": _change_url("github", 8), "pr_url": _change_url("github", 8, "ghe.example.com")}, False),
            ("Child", {"published_pr": _change_url("github", 8, "ghe.example.com"), "pr_url": _change_url("github", 8)}, False),
            ("Child", {"pr_url": _change_url("github", 9)}, False), ("Parent", {"published_pr": _change_url("github", 9)}, False),
            ("Parent", {"pr_number": False}, False), ("Parent", {"pr_number": "7"}, False), ("Child", {"repo": "acme/other"}, False),
            ("Child", {"repo": 7}, False),
            # positive controls: omitted (None / empty) or matching URLs, also both keys at once; a parent Build whose
            # ``published_pr`` is omitted published nothing, whatever its other fields name
            *((card, {key: None}, (card, key) != ("Parent", "published_pr")) for card in number for key in ("published_pr", "pr_url")),
            *((card, {"published_pr": "", "pr_url": _change_url("github", n)}, card == "Child") for card, n in number.items()),
            *((card, {"published_pr": _change_url("github", n), "pr_url": _change_url("github", n)}, True) for card, n in number.items())]
        for card, extra, linked in cases:
            with self.subTest(card=card, extra=extra), _stacked() as (home, client):
                _set_run_meta(home, number[card], **extra)
                _observe()
                self._assert_reads(client, linked)

    def test_stack_parent_earlier_runs_handoffs_count_too(self):
        # A Retry run of the same Build that records a readable URL never hides an earlier run's unreadable one.
        from hermes_cli.kanban_db_connect import connect_closing

        for card, first, linked in (("Parent", "https://ghe.example.com/acme/sample/pulls/7", False), ("Parent", None, True),
                                    ("Child", False, False), ("Child", None, True)):
            with self.subTest(card=card, first=first), _stacked() as (home, client):
                n = 7 if card == "Parent" else 8
                with connect_closing(db_path=home / "kanban.db") as conn:
                    (cid,) = conn.execute("SELECT id FROM tasks WHERE title = ?", (f"[build] {card}",)).fetchone()
                    run = conn.execute("SELECT * FROM task_runs WHERE task_id = ?", (cid,)).fetchone()
                    cols = [d[0] for d in conn.execute("SELECT * FROM task_runs LIMIT 0").description]
                    old = dict(zip(cols, run, strict=True))
                    old.pop("id")
                    old["metadata"] = json.dumps({"repo": "acme/sample", "pr_number": n, "published_pr": first})
                    conn.execute(f"INSERT INTO task_runs ({', '.join(old)}) VALUES ({', '.join('?' * len(old))})", tuple(old.values()))
                    conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (json.dumps(
                        {"repo": "acme/sample", "pr_number": n, "head_sha": STACK_HEAD, "published_pr": _change_url("github", n)}), run[0]))
                    conn.commit()
                ws.memo.clear()
                _observe()
                self._assert_reads(client, linked)

    def test_stack_parent_handoffs_agree_is_strict_about_presence_type_host_and_path(self):
        target = {"forge": "github", "repo": "acme/sample", "repo_slug": "acme-sample", "change_id": 7,
                  "url": "https://ghe.example.com:8443/acme/sample/pull/7"}
        url = "https://ghe.example.com:8443/acme/sample/pull/7"
        agree = (((),), (({"published_pr": None, "pr_url": ""},),), (({"published_pr": url},),),
                 (({"pr_url": url.replace("acme/sample", "ACME/Sample"), "repo": "acme-sample", "pr_number": 7},),))
        for handoffs in agree:
            self.assertTrue(deps.handoffs_agree(handoffs[0], target, 7), handoffs)
        self.assertTrue(deps.handoffs_agree(({"pr_number": 8},), target, None))
        for fields in ({"published_pr": url.replace(":8443", "")}, {"published_pr": url.replace("https", "http")},
                       {"published_pr": url.replace("ghe.", "GHE.")}, {"published_pr": url + "/"}, {"published_pr": url + "\0"},
                       {"published_pr": " " + url}, {"published_pr": "   "}, {"published_pr": False}, {"pr_url": 0},
                       {"pr_url": url.replace("/pull/", "/-/merge_requests/")}, {"pr_number": 0}, {"pr_number": True},
                       {"pr_number": 7.0}, {"repo": " "}, {"repo": False}, {"repo": "acme/other"}, {"pr_number": 8},
                       {"published_pr": url.replace("/7", "/8")}):
            self.assertFalse(deps.handoffs_agree((fields,), target, 7), fields)
        self.assertFalse(deps.handoffs_agree(({"pr_number": 8}, {"pr_number": 9}), target, None))
        for broken in (None, [], ({"published_pr": url}, "x")):
            self.assertFalse(deps.handoffs_agree(broken, target, 7), broken)


if __name__ == "__main__":
    unittest.main()


class TestStackParentOwnership(unittest.TestCase):
    """Only a Build of the child's Workstream that recorded the parent Change as its exact ``published_pr`` owns it."""

    def _add(self, home: Path, *args: Any, **kwargs: Any) -> str:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=home / "kanban.db") as conn:
            return _task(conn, *args, **kwargs)

    def _ordinary(self, client: Any) -> None:
        for cold in (True, False):
            if cold:
                ws.memo.clear()
            reason, detail = _stack_reads(client)
            self.assertEqual(reason, ORDINARY)
            self.assertNotIn("acme/sample/pull/7", json.dumps(_child(detail)))

    def test_stack_parent_a_verify_card_never_owns_and_its_conflicting_handoff_vetoes(self):
        # t_dd141148#1, t_6feae5e9#2: a Verify alone never establishes the parent; next to the parent Build, a
        # malformed, falsey, foreign or conflicting handoff on it vetoes the stack, an omitted or matching one does not.
        good, ghe = _change_url("github", 7), _change_url("github", 7, "ghe.example.com")
        body = "## Factonio Check Card\n- Repository: `acme/sample` (`/x`)\n- Pull Request: `acme/sample#7`\n"
        bad: tuple[dict[str, Any], ...] = ({"pr_url": ghe}, {"published_pr": good + "/files"}, {"published_pr": False}, {"published_pr": good, "pr_url": ghe},
                                           {"published_pr": good.replace("/pull/", "/pulls/")})
        for phase in ("verify-code", "verify-behavior"):
            for parent_card in (True, False):
                for extra, agrees in (*((e, False) for e in bad), ({}, True), ({"published_pr": good}, True)):
                    with self.subTest(phase=phase, parent_card=parent_card, extra=extra), _stacked(parent_card=parent_card) as (home, client):
                        cid = self._add(home, "[verify] acme/sample#7", body, STACK_T0 + 5, True, 7, phase, verdict="pass")
                        _set_run_meta(home, 7, cid, **extra)
                        _observe()
                        if parent_card and agrees:
                            _linked(self, client)
                        else:
                            self._ordinary(client)

    def test_stack_parent_a_duplicated_stack_header_never_makes_a_sibling_the_owner(self):
        # t_6feae5e9#1: the duplicate stamp names no parent, yet the text still groups the unpublished sibling on #7.
        twice = "acme/sample#7`\n- Stack parent Change: `acme/sample#7"
        for parent_card in (False, True):
            with self.subTest(parent_card=parent_card), _stacked(parent_card=parent_card) as (home, client):
                self._add(home, "[build] Sibling", _stack_body("sibling", twice), STACK_T0 + 4, False, 0)
                _observe()
                if parent_card:
                    _linked(self, client)
                else:
                    self._ordinary(client)

    def test_stack_parent_card_text_or_another_repository_never_owns_it(self):
        # t_6feae5e9#3: a Build of registered acme/other that only mentions acme/sample#7 is no parent; nor is one whose
        # Repository header contradicts the Change it published.
        from factonio.repos import add_repo

        body = "## Factonio Build Card\n- Repository: `{repo}` (`/x`)\n- Unit: `parent`\n\n## Unit\nChange acme/sample#7\n"
        for repo, meta, linked in (("acme/other", {}, False), ("acme/sample", {}, False),
                                   ("acme/other", {"published_pr": _change_url("github", 7)}, False),
                                   ("acme/sample", {"published_pr": _change_url("github", 7)}, True)):
            with self.subTest(repo=repo, meta=meta), _stacked(parent_card=False) as (home, client):
                other = home / "dev" / "other"
                (other / ".git").mkdir(parents=True)
                add_repo("acme/other", local_path=str(other), clone=False, inspect_remote=False)
                self._add(home, "[build] Parent", body.format(repo=repo), STACK_T0, True, 7)
                _put_run_meta(home, "[build] Parent", meta)
                _observe()
                if linked:
                    _linked(self, client)
                else:
                    self._ordinary(client)

    def test_stack_parent_two_units_publishing_the_change_or_a_self_stamped_publisher_own_nothing(self):
        meta = {"repo": "acme/sample", "pr_number": 9}
        for stamp, at in ((None, STACK_T0 - 4), (None, STACK_T0 + 4), ("acme/sample#7", STACK_T0 + 4)):  # listed before or after the parent
            with self.subTest(stamp=stamp, at=at), _stacked(parent_card=stamp is None) as (home, client):
                self._add(home, "[build] Rival", _stack_body("rival", stamp), at, True, 7, url=_change_url("github", 7))
                if stamp is None:  # its newer run moved it to #9: two served Units published #7
                    from hermes_cli.kanban_db_connect import connect_closing

                    with connect_closing(db_path=home / "kanban.db") as conn:
                        conn.execute("INSERT INTO task_runs (task_id, status, started_at, metadata) SELECT id, 'done', ?, ? FROM tasks "
                                     "WHERE title = '[build] Rival'", (int(STACK_T0) + 9, json.dumps(meta)))
                        conn.commit()
                _observe()
                self._ordinary(client)

    def test_stack_parent_a_publisher_served_as_another_change_is_not_the_owner(self):
        # An Enterprise ``published_pr`` alone is no target for the shared parser, so its text decides the served Unit.
        host = "ghe.example.com"
        for text, linked in (("Change acme/sample#9", False), ("Change acme/sample#7", True)):
            with self.subTest(text=text), _stacked(host=host) as (home, client):
                self._add(home, "[verify:code] acme/sample#7", "## Verify\n", STACK_T0 + 5, True, 7, "verify-code")  # #7 stays served
                _put_run_meta(home, "[build] Parent", {"published_pr": _change_url("github", 7, host)}, ("stacked on #7", text))
                _observe(url=_change_url("github", 7, host))
                if linked:
                    _linked(self, client, url=_change_url("github", 7, host))
                else:
                    self._ordinary(client)

    def test_stack_parent_an_observation_of_another_change_url_proves_nothing(self):
        # t_6feae5e9#4: a snapshot keyed to acme/sample#7 whose own URL names another number or repository.
        good = _change_url("github", 7)
        for url, linked in ((_change_url("github", 6), False), ("https://github.com/acme/other/pull/7", False),
                            (good + "/files", False), (good.replace("acme/sample", "ACME/Sample"), True), (good, True)):
            with self.subTest(url=url), _stacked() as (_, client):
                _observe(url=url)
                if linked:
                    _linked(self, client)
                else:
                    self._ordinary(client)

    def test_stack_parent_schema_key_lookups_grow_linearly(self):
        # t_dd141148#3: every Unit but the last names one shared parent; the served keys are hashed once, not per Unit.
        from types import SimpleNamespace

        class Key(str):
            visits = 0

            def __hash__(self) -> int:
                Key.visits += 1
                return super().__hash__()

        schemas, visits = _schemas(), {}
        for n in (100, 200, 400):
            keys = [Key(f"pr:acme/sample#{i + 1}") for i in range(n)]
            reason = SimpleNamespace(on=[], parent=SimpleNamespace(unit_key=keys[-1]))
            units = [SimpleNamespace(key=k, badge="Queued", queue_reason=reason if i < n - 1 else None) for i, k in enumerate(keys)]
            Key.visits = 0
            schemas._check_dependencies(None, units)
            visits[n] = Key.visits
        self.assertLessEqual(visits[400], 4 * 400, visits)
        for small, big in ((100, 200), (200, 400)):
            self.assertLessEqual(visits[big], 2 * visits[small] + 8, visits)
