"""Pure cases of a plan choice confirmed in Desktop, run as part of `tests.test_plan_review.TestPlanCore`: which recorded
row counts as the owner's, the pins Desktop reviews, when a repeated confirmation is the same one, and
which version of a typed result a choice is about. No store or file."""

from __future__ import annotations

import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import plan_pins as pins  # noqa: E402
from factonio.verification import plan_review as core  # noqa: E402

TARGET, PRODUCER = core.Target("/b", "acme/svc", "acme-ledger"), core.Producer("t_1", 3, core.DEFINE)
DOCS = (core.Document("spec.md", "a"), core.Document("acceptance.md", None))
PERIOD = "a" * 32


def plan_of(rows: list[dict[str, Any]], *, policy: str = "ask", period: Optional[str] = PERIOD, target: core.Target = TARGET,
            docs: tuple[core.Document, ...] = DOCS) -> core.Plan:
    return core.Plan(target, PRODUCER, docs, checkpoint=core.Checkpoint(policy, period, core.owner_choices(rows, "acme-svc", target)))


def row(shown: core.Plan, choice: str, why: Optional[str] = None, /, *, via: str = "desktop", actor: str = "human",
        row_id: str = "d_1", **changed: Any) -> dict[str, Any]:
    """The row a confirmed ``choice`` on ``shown`` leaves, then ``changed`` in its evidence (``...``: removed)."""
    evidence = {**core.decision_evidence(shown, core.choice_terms(shown, choice, why, surface=via)), **changed}
    return {"id": row_id, "decision": "plan_decision", "actor": actor, "phase": "define", "repo_slug": "acme-svc", "card_id": "t_1",
            "evidence": {k: v for k, v in evidence.items() if v is not ...}}


class DesktopPlanCases(unittest.TestCase):
    def test_a_desktop_choice_counts_only_when_bound_to_its_surface_and_target(self) -> None:
        ready = plan_of([])
        self.assertEqual(core.plan_state(plan_of([row(ready, "approve")])), "approved")
        self.assertEqual(core.plan_state(plan_of([row(ready, "approve", via="cli", actor="cli")])), "approved")
        self.assertEqual(core.plan_state(plan_of([row(ready, "approve", via="cli", actor="cli", surface=...)])), "approved")
        held = row(ready, "hold", via="cli", actor="cli", row_id="d_0")
        for name, forged in {
            "cli row, desktop surface": row(ready, "approve", actor="cli"),
            "human row, cli surface": row(ready, "approve", via="cli"), "no surface": row(ready, "approve", surface=...),
            "no intent": row(ready, "approve", intent=...), "another intent": row(ready, "approve", intent="0" * 64),
            "other terms": row(ready, "approve", terms_digest="0" * 64), "other version": row(ready, "approve", version="0" * 64),
            "other period": row(ready, "approve", period="b" * 32), "other choice": row(ready, "hold", choice="approve"),
            "unknown choice": row(ready, "approve", choice="maybe"), "listed choice": row(ready, "approve", choice=["approve"]),
            "other generation": row(ready, "approve", generation=1), "text generation": row(ready, "approve", generation="0"),
            "boolean generation": row(ready, "approve", generation=False), "added feedback": row(ready, "approve", inputs={"why": "x"}),
            "unreadable inputs": row(ready, "approve", inputs=None), "unreadable documents": row(ready, "approve", documents=[]),
            "other documents": row(ready, "approve", documents={"spec.md": "0"}), "other schema": row(ready, "approve", schema=2),
            "no evidence": {**row(ready, "approve"), "evidence": None},
        }.items():
            with self.subTest(name):
                self.assertEqual(core.plan_state(plan_of([held, forged])), "awaiting", "hides the older choice, grants nothing")
        elsewhere = plan_of([], target=core.Target("/c", "acme/svc", "acme-ledger"))
        self.assertEqual(core.owner_choices([row(elsewhere, "approve")], "acme-svc", TARGET)[0].choice, "")
        self.assertEqual(core.owner_choices([row(ready, "approve")], "acme-svc")[0].choice, "", "no target, no binding")

    def test_a_human_note_neither_decides_nor_hides_a_choice(self) -> None:
        ready = plan_of([])
        note = row(ready, "approve", surface=..., intent=...)
        self.assertEqual(core.plan_state(plan_of([note])), "awaiting")
        self.assertEqual(core.plan_state(plan_of([row(ready, "hold", row_id="d_0"), note])), "held")

    def test_both_surfaces_confirm_the_same_terms_with_their_own_intent(self) -> None:
        cli, desktop = (core.choice_terms(plan_of([]), "hold", surface=surface) for surface in ("cli", "desktop"))
        self.assertEqual((cli.terms_digest, cli.request_id, cli.audience), (desktop.terms_digest, desktop.request_id, "cli"))
        self.assertEqual((desktop.request_id, desktop.audience), ("plan:acme/svc:acme-ledger", "desktop"))
        self.assertEqual(core.choice_terms(plan_of([]), "hold"), cli)

    def test_a_desktop_request_is_due_on_its_own_surface(self) -> None:
        ready = plan_of([])
        for surface, actor in (("desktop", "human"), ("cli", "cli")):
            asked = plan_of([row(ready, "request-changes", "Add it.", via=surface, actor=actor)])
            self.assertEqual(getattr(core.request_due(asked, "d_1"), "row_id", None), "d_1", surface)

    def test_pins_name_the_exact_plan_and_only_a_decidable_one(self) -> None:
        ready = plan_of([])
        found = pins.plan_pins(ready, "approve")
        self.assertEqual(found, {"producer_card_id": "t_1", "run_id": 3, "version": ready.version, "period": PERIOD, "generation": 0,
                                 "terms_digest": core.choice_terms(ready, "approve").terms_digest, "choice": "approve"})
        self.assertEqual((pins.plan_pins(plan_of([row(ready, "hold")]), "approve") or {})["generation"], 1)
        for other in (plan_of([], policy="auto"), plan_of([], period=None),
                      core.Plan(TARGET, core.NotReady("Wait."), checkpoint=ready.checkpoint)):
            self.assertIsNone(pins.plan_pins(other, "approve"))
            self.assertEqual(pins.offered_choices(other), [])

    def test_the_choices_offered_in_each_state(self) -> None:
        ready = plan_of([])

        def offered(*rows: dict[str, Any]) -> list[tuple[str, Optional[str]]]:
            return [(found["choice"], reason) for found, reason in pins.offered_choices(plan_of(list(rows)))]
        self.assertEqual(offered(), [("approve", None), ("hold", None), ("request-changes", None)])
        self.assertEqual(offered(row(ready, "hold")), [("approve", None), ("hold", pins.ALREADY_HELD), ("request-changes", None)])
        self.assertEqual(offered(row(ready, "approve")), [])
        self.assertEqual(offered(row(ready, "request-changes", "Add it.")), [("request-changes", None)])
        self.assertEqual(offered(row(ready, "request-changes", "see holdout/a.md")), [], "not deliverable as recorded")

    def test_only_the_same_confirmation_is_a_repeat(self) -> None:
        ready = plan_of([])
        for choice, why in (("approve", None), ("hold", None), ("request-changes", "Add it.")):
            sent = pins.plan_pins(ready, choice) or {}
            after = plan_of([row(ready, choice, why)])
            self.assertEqual(pins.pinned_choice(after, sent, why), "d_1", choice)
            self.assertEqual(pins.pinned_choice(after, {**sent, "generation": 1}, why), "d_1", "as served afterwards")
            for name, value in (("generation", 2), ("run_id", 4), ("producer_card_id", "t_9"), ("version", "0" * 64),
                                ("period", "b" * 32), ("terms_digest", "0" * 64), ("choice", "other")):
                with self.subTest(choice=choice, pin=name):
                    self.assertIsNone(pins.pinned_choice(after, {**sent, name: value}, why))
            self.assertIsNone(pins.pinned_choice(after, sent, "Other words."))
            self.assertIsNone(pins.pinned_choice(ready, sent, why), "nothing recorded")
            self.assertIsNone(pins.pinned_choice(plan_of([row(ready, choice, why)], policy="auto"), sent, why))
            self.assertIsNone(pins.pinned_choice(plan_of([row(ready, choice, why)], period="b" * 32), sent, why))
            moved = plan_of([row(ready, choice, why)], docs=(core.Document("spec.md", "b"), DOCS[1]))
            self.assertIsNone(pins.pinned_choice(moved, sent, why), "the plan was replaced")
            for revision, same in ((core.Revision("t_2", "d_1"), "d_1"), (core.Revision("t_2", "d_9"), None), (None, None)):
                revising = core.Plan(TARGET, core.NotReady("Wait.", revision), checkpoint=after.checkpoint)
                self.assertEqual(pins.pinned_choice(revising, sent, why), same)

    def test_every_row_behind_an_origin_is_named(self) -> None:
        issued = {"id": "d_1", "decision": "start_workstream", "result": "spawned", "repo_slug": "acme-svc", "card_id": "t_1", "evidence": {}}
        rows = [issued, {**issued, "id": "d_2"}, {**issued, "id": "d_3", "card_id": "t_2"}, {**issued, "id": "d_4", "result": "failed"}]
        self.assertEqual(core.producer_origins(rows, "acme-svc"), {("t_1", core.DEFINE): ["d_1", "d_2"], ("t_2", core.DEFINE): ["d_3"]})

    def test_a_mode_is_what_the_issuing_row_or_the_start_before_an_amendment_says(self) -> None:
        def row(at: int, decision: str = "start_workstream", card: str = "", slug: str = "acme-svc", **evidence: Any) -> dict[str, Any]:
            return {"id": f"d_{at}", "decision": decision, "result": "spawned", "repo_slug": slug, "card_id": card or f"t_{at}",
                    "phase": "define", "evidence": evidence}

        def stamps(first: str, second: str) -> str:
            return f"## Card\n- Workstream Mode: {first}\n- Mode: {second}\n"
        feature, bug = row(1, mode="feature"), row(2, mode="bug")
        amendment = row(3, "spawn_amendment", reason="approach")
        said = stamps("`feature`", "`feature`")
        cases: tuple[tuple[str, list[dict[str, Any]], str, str, str], ...] = (
            ("start", [feature], "d_1", said, "feature"),
            ("revision", [bug, row(3, "spawn_revision", mode="feature")], "d_3", said, "feature"),
            ("revision without one", [feature, row(3, "spawn_revision")], "d_3", said, ""),
            ("start without one", [row(1)], "d_1", said, ""),
            ("start in no such mode", [row(1, mode=["feature"])], "d_1", said, ""),
            ("a report has no plan", [row(1, mode="investigate")], "d_1", stamps("`investigate`", "`investigate`"), ""),
            ("Arena judge", [feature, row(3, "spawn_arena_judge")], "d_3", said, ""),
            ("one stamp", [feature], "d_1", "- Mode: `feature` \n", "feature"),
            ("no stamp", [feature], "d_1", "## Card\n", ""),
            *((f"stamps {pair}", [feature], "d_1", stamps(*pair), "") for pair in (
                ("`bug`", "`feature`"), ("`feature`", "`bug`"), ("`bug`", "`bug`"), ("`feature`", "bug"), ("`feature`", ""))),
            ("another spelling", [feature], "d_1", f"{said}  - mode: `bug`\n", ""),
            ("amendment", [feature, amendment], "d_3", said, "feature"),
            ("the newest start governs", [row(1, mode="bug"), row(2, mode="feature"), amendment], "d_3", said, "feature"),
            ("not an older one", [feature, bug, amendment], "d_3", said, ""),
            ("nor past an unclear one", [feature, row(2), amendment], "d_3", said, ""),
            ("nor past another Repository's", [feature, row(2, slug="acme-other", mode="feature"), amendment], "d_3", said, ""),
            ("nor past one without a Card", [feature, {**bug, "card_id": None}, amendment], "d_3", said, ""),
            ("a start recorded twice", [feature, row(2, card="t_1", mode="feature"), amendment], "d_3", said, ""),
            ("no start before it", [amendment, feature], "d_3", said, ""),
            ("a later start", [feature, amendment, row(4, mode="bug")], "d_3", said, "feature"),
            ("an unreadable amendment", [feature, row(3, "spawn_amendment")], "d_3", said, ""),
            ("an amendment that names one", [feature, row(3, "spawn_amendment", reason="approach", mode="x")], "d_3", said, ""))
        for name, rows, issuance, header, mode in cases:
            with self.subTest(name):
                self.assertEqual(core.proven_mode(rows, "acme-svc", issuance, header), mode)

    def test_a_recorded_producer_that_was_not_read_is_named(self) -> None:
        def row(decision: str, card: str, phase: str = "define", result: str = "spawned", **evidence: Any) -> dict[str, Any]:
            return {"decision": decision, "result": result, "phase": phase, "card_id": card, "evidence": evidence}

        def card(card_id: str, kind: str = core.DEFINE) -> core.DefineFacts:
            return core.DefineFacts(card_id, "done", kind, None, ())
        a, b = row("start_workstream", "a", mode="feature"), row("spawn_revision", "b", mode="feature")
        judged = row("spawn_arena", "j", judge_task_id="j", candidate_task_ids=["c", "d"])
        waiting = row("spawn_arena", "c", judge_task_id=None, candidate_task_ids=["c", "d"])
        cases: tuple[tuple[str, list[dict[str, Any]], list[core.DefineFacts], tuple[str, ...]], ...] = (
            ("no history", [], [], ()), ("all read", [a, b], [card("a"), card("b")], ()),
            ("the newest", [a, b], [card("a")], ("b",)), ("the first", [a, b], [card("b")], ("a",)),
            ("each once", [b, a, b], [], ("b", "a")), ("an amendment", [a, row("spawn_amendment", "m")], [card("a")], ("m",)),
            ("read as a report", [a], [card("a", core.INVESTIGATION)], ("a",)),
            ("unreadable evidence", [{**a, "evidence": None}], [], ("a",)),
            ("a Card without a row", [a], [card("a"), card("hand")], ()),
            ("no plan is due", [a, row("start_workstream", "q", "build", mode="quick"), row("start_workstream", "i", mode="investigate"),
                                row("spawn_arena", "x", "design", judge_task_id="x"), row("spawn_arena_judge", "y", "design"),
                                row("spawn_arena", "z", "design", candidate_task_ids=["z"]), row("spawn_build", "u"),
                                row("start_workstream", "f", result="failed"), row("spawn_arena", "g", result="failed", candidate_task_ids=["g"])],
             [card("a")], ()),
            ("a judge", [a, judged], [card("a")], ("j",)), ("a judge, not its candidates", [judged], [card("j", core.SYNTHESIS)], ()),
            ("an unjudged Arena", [a, waiting], [card("a"), card("c", core.CANDIDATE)], ("d",)),
            ("a report does not end its wait", [a, waiting, row("start_workstream", "i", mode="investigate")], [card("a")], ("c", "d")),
            ("its later judge", [waiting, row("spawn_arena_judge", "j")], [], ("j",)), ("a Define after it", [waiting, a], [card("a")], ()))
        for name, rows, cards, expected in cases:
            with self.subTest(name):
                self.assertEqual(core.unread_producers(rows, cards), expected)

    def test_a_typed_result_is_decided_on_its_own_version(self) -> None:
        def state(result: Any, chosen: str) -> tuple[Optional[str], str]:
            plan = core.Plan(TARGET, result, submitted="f" * 64,
                             checkpoint=core.Checkpoint("ask", "p", (core.OwnerChoice("d_1", "approve", chosen, "p"),)))
            return plan.version, core.plan_state(plan)
        self.assertEqual(state(PRODUCER, "f" * 64), ("f" * 64, "approved"))
        self.assertEqual(state(PRODUCER, core.plan_version(TARGET, PRODUCER, ())), ("f" * 64, "awaiting"))
        self.assertEqual(state(core.NotReady("Wait."), "f" * 64), (None, "not_ready"))
