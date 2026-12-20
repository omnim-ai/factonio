"""Owner plan review after Define (#472): the pure review core, the strict ``plan_approval`` policy, the revision-bound
gate at every Build and Design producer and at the Card creation point, the owner's ``plan_decision`` write with its
one Define revision, and the read models (`/v2` lists, Inbox item and detail, `POST /plan-decision`).

Every integration case runs in an isolated Hermes home with a disposable board and a registered local Git fixture."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_workstream_modes import _register, _task, _task_count

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config.config.plan import plan_approval_policy  # noqa: E402
from factonio.metrics import plan_review as core  # noqa: E402
from factonio.metrics.plan_facts import define_facts  # noqa: E402

SPEC = "# Migration plan\n\n## Goals\n- Reversible schema migration.\n\n## Task DAG\n1. migrate\n"
DIGEST = hashlib.sha256(SPEC.encode()).hexdigest()
API = "/api/plugins/factonio"
# Under the 1 MiB read bound, yet each short host-path line grows into a longer placeholder past the served bound.
EXPANDING = ("# Migration plan\n\n## Goals\n- Reversible migration.\n\n## Proposed work\n" + "/h/x\n" * 160_000
             + "\n## Acceptance criteria\n- LAST_REQUIRED_CRITERION\n")
# Each necessary item sits on a line withheld whole (a private scenario reference or a terminal control) behind an
# introduction, or under a Setext heading: the plan is unavailable, never approvable from the scaffolding (#472).
UNPRESENTABLE = tuple(
    "# Migration plan\n\n## Goals\n- Reversible migration.\n\n" + body for body in (
        "## Scope\nThe requested scope is:\n- Keep the rows listed in holdout/rows.md\n",
        "## Proposed work\nImplement these steps:\n- Add the \x1b[8mhidden\x1b[0m migration.\n",
        "## Acceptance criteria\nThe following checks are required:\n- Matches the holdout scenario output.\n",
        "Proposed work\n-------------\n- Add migration.\n\nAcceptance criteria\n-------------------\n"
        "- Verify the output named in hold-out/expected.txt\n"))
# A bug-mode Specification naming its repro artifacts: approvable, each host path shown as a placeholder.
BUG_SPEC = ("# Bug: crash on empty input\n\n## Acceptance criteria\n- The repro test "
            "`/home/u/.hermes/plugin-data/factonio/runs/acme-i3/repro/test_empty.py` fails on main and passes with the "
            "fix.\n- Run \"/home/u/My Repro/run.sh\" in a fresh shell.\n- The checkout /srv/checkouts/acme/src is "
            "untouched; --out=/tmp/out stays.\n- `GET /v2/inbox` still lists it.\n")
WITHHELD_CRITERIA = ("# Migration plan\n\n## Goals\n- Reversible migration.\n\n## Proposed work\n- Add migration.\n\n"
                     "## Acceptance criteria\n- Verify output in /home/u/out.txt\n")


def _facts(**kw: Any) -> core.PlanFacts:
    base: dict[str, Any] = dict(workstream="acme-sample-i47", repo="acme-sample", delivery=True, policy="ask",
                                defines=(core.DefineFact("t_def", "done", 3),), spec_digest=DIGEST, presentable=True)
    base.update(kw)
    return core.PlanFacts(**base)


def _row(choice: str, *, run_id: int = 3, digest: str = DIGEST, key: str = "k1", did: str = "d_1",
         **over: Any) -> dict[str, Any]:
    evidence = {"schema": 1, "repo": "acme-sample", "workstream": "acme-sample-i47", "card_id": "t_def",
                "run_id": run_id, "spec_digest": digest, "request_key": key, "choice": choice}
    row = {"id": did, "decision": "plan_decision", "actor": "human", "phase": "define", "workstream": "acme-sample-i47",
           "repo_slug": "acme-sample", "card_id": "t_def", "evidence": evidence}
    row.update(over)
    return row


# --- pure core ------------------------------------------------------------------------------------------------------


class TestPlanReviewCore(unittest.TestCase):
    def test_policy_resolution_matrix_never_resolves_invalid_to_auto(self):
        cases = [
            ({}, {}, ("auto", "default")),
            ({}, {"plan_approval": "ask"}, ("ask", "global")),
            ({"plan_approval": "auto"}, {"plan_approval": "ask"}, ("auto", "repo")),
            ({"plan_approval": "ask"}, {"plan_approval": "auto"}, ("ask", "repo")),
            ({"plan_approval": "AUTO"}, {}, ("ask", "invalid")),
            ({"plan_approval": None}, {"plan_approval": "auto"}, ("ask", "invalid")),
            ({"plan_approval": ""}, {}, ("ask", "invalid")),
            ({}, {"plan_approval": "inherit"}, ("ask", "invalid")),
            ({}, {"plan_approval": True}, ("ask", "invalid")),
        ]
        for entry, settings, want in cases:
            self.assertEqual(plan_approval_policy(entry, settings), want, (entry, settings))

    def test_states_and_choices_follow_the_governing_decision_of_the_exact_revision(self):
        self.assertIsNone(core.review(_facts(policy="auto")))
        self.assertIsNone(core.review(_facts(delivery=False)))  # investigations stay report-only
        self.assertIsNone(core.review(_facts(defines=())))
        pending = core.review(_facts())
        assert pending is not None
        self.assertEqual((pending["state"], pending["choices"], pending["unchanged"]),
                         ("pending", ["approve", "request_changes", "hold"], False))
        key = pending["request_key"]
        held = core.review(_facts(decisions=(_row("hold", key=key),)))
        assert held is not None
        self.assertEqual((held["state"], held["choices"]), ("held", ["approve", "request_changes"]))
        self.assertNotEqual(held["request_key"], key)  # a hold changes the presentation key
        approved = core.review(_facts(decisions=(_row("hold", key=key), _row("approve", did="d_2"))))
        self.assertEqual(approved and approved["state"], "approved")
        # A Specification-only edit or a new Define run needs a fresh review; an old approval never transfers.
        for changed in (_facts(spec_digest="e" * 64, decisions=(_row("approve"),)),
                        _facts(defines=(core.DefineFact("t_def", "done", 4),), decisions=(_row("approve"),))):
            view = core.review(changed)
            self.assertEqual(view and view["state"], "pending")
            self.assertFalse(core.admission(changed).allowed)

    def test_request_changes_gates_until_a_changed_completed_revision(self):
        asked = _row("request_changes")
        unfinished = _facts(defines=(core.DefineFact("t_def", "done", 3), core.DefineFact("t_rev", "ready", None)),
                            decisions=(asked,))
        self.assertEqual(core.review(unfinished)["state"], "revision_requested")  # type: ignore[index]
        same = _facts(defines=(core.DefineFact("t_def", "done", 3), core.DefineFact("t_rev", "done", 7)),
                      decisions=(asked,))
        view = core.review(same)
        assert view is not None
        self.assertEqual((view["state"], view["choices"], view["unchanged"]), ("pending", ["request_changes"], True))
        changed = core.review(same._replace(spec_digest="a" * 64))
        self.assertEqual(changed and changed["choices"], list(core.CHOICES))
        # No Define run completed since the change request (its dispatch failed): an edited Specification, an
        # unpresentable one or a new unfinished Card never reopens approval; only retrying the delivery remains.
        for facts in (_facts(decisions=(asked,)), _facts(spec_digest="e" * 64, decisions=(asked,)),
                      _facts(presentable=False, decisions=(asked,)),
                      _facts(defines=(core.DefineFact("t_def", "done", 2),), decisions=(asked,))):
            view = core.review(facts)
            assert view is not None
            self.assertEqual((view["state"], view["choices"], view["request_key"], view["spec_digest"]),
                             ("revision_requested", [], "k1", DIGEST), facts)
            self.assertFalse(core.admission(facts).allowed)
            self.assertIn("requested changes", core.admission(facts).refusal or "")

    def test_only_the_owners_bound_plan_decision_counts(self):
        forged = [_row("approve", actor="orchestrator"), _row("approve", phase="design"),
                  _row("approve", decision="approve_design"), _row("approve", workstream="other-i1"),
                  _row("approve", repo_slug="other"), _row("approve", card_id="t_other"),
                  {**_row("approve"), "evidence": {**_row("approve")["evidence"], "schema": 2}},
                  {**_row("approve"), "evidence": {**_row("approve")["evidence"], "run_id": True}},
                  {**_row("approve"), "evidence": {**_row("approve")["evidence"], "spec_digest": DIGEST.upper()}}]
        for row in forged:
            facts = _facts(decisions=(row,))
            self.assertIsNone(core.binding(row, facts), row)
            self.assertFalse(core.admission(facts).allowed)

    def test_admission_fails_closed_and_stamps_the_approved_revision(self):
        for facts in (_facts(policy=None), _facts(repo=None), _facts(spec_digest=None), _facts(presentable=False),
                      _facts(defines=(core.DefineFact("t_def", "running", 3),))):
            verdict = core.admission(facts)
            self.assertFalse(verdict.allowed)
            self.assertIn("Nothing was created", verdict.refusal or "") if facts.policy is None else \
                self.assertIn("nothing was created", (verdict.refusal or "").lower())
        self.assertTrue(core.admission(_facts(policy="auto")).allowed)
        ok = core.admission(_facts(decisions=(_row("approve"),)))
        self.assertEqual(ok.stamp, ("d_1", DIGEST))
        line = core.stamp_line(ok.stamp or ("", ""))
        self.assertEqual(core.parse_stamp(f"x\n{line}y"), ("d_1", DIGEST))
        self.assertIsNone(core.parse_stamp(line + line))  # two stamps are no stamp
        unavailable = core.review(_facts(presentable=False))
        self.assertEqual((unavailable or {}).get("state"), "unavailable")
        self.assertIn("1 MiB", core.refusal(_facts(), unavailable, "Build"))

    def test_feedback_is_strict(self):
        self.assertEqual(core.clean_feedback("  Use a reversible migration.\n"), "Use a reversible migration.")
        for bad in ("", "   ", None, 3, "x" * 4001, "a\0b", "a\x1b[31m"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                core.clean_feedback(bad)

    def test_host_paths_show_inline_and_any_line_withheld_whole_or_clipping_makes_the_plan_unavailable(self):
        from factonio.foundation.vocabulary import is_host_path_value
        from factonio.projections.served import HOST_PATH_PLACEHOLDER, plan_presentable, served_plan

        self.assertLessEqual(len(EXPANDING.encode()), 1 << 20)
        self.assertTrue(served_plan(EXPANDING).truncated)  # the placeholders outgrow the served bound
        self.assertFalse(plan_presentable(EXPANDING))
        for text in UNPRESENTABLE:  # an introduction or a Setext heading never stands in for a withheld item
            self.assertGreaterEqual(served_plan(text).withheld_lines, 1, text)
            self.assertFalse(plan_presentable(text), text)
        for text in (f"{HOST_PATH_PLACEHOLDER}\n", "/home/u/a\n", "", " \n"):  # nothing but placeholders or blanks
            self.assertFalse(plan_presentable(text), text)
        # A host path is replaced inline: the rest of its line, the criterion, stays visible and reviewable.
        for text in (WITHHELD_CRITERIA, BUG_SPEC):
            served = served_plan(text, roots=("/srv/checkouts/acme",))
            self.assertTrue(served.presentable, text)
            self.assertEqual(served.withheld_lines, 0)
            self.assertNotIn("/home/", served.text)
            self.assertNotIn("/srv/", served.text)
            self.assertNotIn(".hermes", served.text)
        self.assertIn(f"- Verify output in {HOST_PATH_PLACEHOLDER}", served_plan(WITHHELD_CRITERIA).text)
        bug = served_plan(BUG_SPEC, roots=("/srv/checkouts/acme",))
        self.assertEqual(bug.placeholders, 4)
        for kept in ("- The repro test `[host path]` fails on main and passes with the fix.",
                     f'- Run "{HOST_PATH_PLACEHOLDER}" in a fresh shell.', "--out=[host path] stays", "GET /v2/inbox"):
            self.assertIn(kept, bug.text)
        self.assertTrue(plan_presentable(SPEC))
        self.assertEqual(served_plan(SPEC), (SPEC, 0, 0, False))
        for glued in "|<>{@$":  # a path glued after a table pipe, an angle, a brace, an at or a dollar sign
            self.assertNotIn("/home/", served_plan(f"- cell {glued}/home/u/x {glued}").text, glued)
            self.assertTrue(is_host_path_value(f"{glued}/home/u/x"), glued)
        self.assertEqual(served_plan("| a | /home/u/x | b |").text, f"| a | {HOST_PATH_PLACEHOLDER} | b |")

    def test_arena_candidates_and_foreign_cards_are_never_canonical_defines(self):
        rows = [("t_c", "[define] [arena:a] X", "done", '["factonio:define"]', "factonio", 2),
                ("t_j", "[define] [arena:judge] X", "done", '["factonio:define"]', "factonio", 5),
                ("t_h", "[define] X", "done", '["factonio:define"]', "someone", 6),
                ("t_x", "[define] X", "archived", '["factonio:define"]', "factonio", 7),
                ("t_b", "[build] X", "done", '["factonio:build"]', "factonio", 8)]
        self.assertEqual(define_facts(rows), (core.DefineFact("t_j", "done", 5),))


# --- integration ----------------------------------------------------------------------------------------------------


def _complete(task_id: str) -> int:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kb.claim_task(conn, task_id) is not None, task_id
        assert kb.complete_task(conn, task_id, summary="plan ready"), task_id
        return int(conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = ?", (task_id,)).fetchone()[0])


@contextlib.contextmanager
def _owner_home(policy: str | None = "ask") -> Iterator[Path]:
    from factonio.projections import memo
    from factonio.repos import update_repo

    memo.clear()
    with isolated_hermes_home(stores=True) as home:
        _register(home)
        if policy is not None:
            update_repo("acme-sample", actor="human", plan_approval=policy)
        yield home
    memo.clear()


def _defined(spec: str = SPEC, issue: int = 47) -> dict[str, Any]:
    from factonio.config.config import spec_file_path
    from factonio.orchestrator import start_workstream

    res = start_workstream("acme/sample", "Migration", mode="feature", issue_number=issue)
    path = spec_file_path(res["workstream"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(spec, encoding="utf-8")
    res["run_id"] = _complete(res["task_id"])
    return res


def _view(workstream: str) -> dict[str, Any]:
    from factonio.orchestrator.plan_gate import read_plan

    view = read_plan(workstream)[1]
    assert view is not None
    return view


def _pins(workstream: str, choice: str, feedback: str | None = None) -> dict[str, Any]:
    view = _view(workstream)
    return {"repo": "acme-sample", "workstream": workstream, "card_id": view["card_id"],
            "expected_run_id": view["run_id"], "spec_digest": view["spec_digest"], "request_key": view["request_key"],
            "choice": choice, "feedback": feedback}


def read_plan_facts(workstream: str) -> core.PlanFacts:
    from factonio.orchestrator.plan_gate import read_plan

    return read_plan(workstream)[0]


def _build(workstream: str, **kw: Any) -> dict[str, Any]:
    from factonio.orchestrator import spawn_build_card

    return spawn_build_card("acme/sample", workstream, "Migrate", "Do the migration.", **kw)


class TestPlanGate(unittest.TestCase):
    def test_ask_refuses_every_producer_before_any_side_effect_until_the_owner_approves(self):
        from factonio.arena.arena import spawn_arena
        from factonio.orchestrator import spawn_design_card
        from factonio.orchestrator.plan_decision import record_plan_decision
        from factonio.orchestrator.plan_gate import PlanApprovalRequired
        from factonio.trail import query_decisions

        with _owner_home():
            res = _defined()
            ws = res["workstream"]
            before, rows_before = _task_count(), len(query_decisions(workstream=ws))
            for attempt in (lambda: _build(ws), lambda: _build(ws, unit="migrate"),
                            lambda: spawn_design_card("acme/sample", ws, title="UI"),
                            lambda: spawn_design_card("acme/sample", ws, title="UI", provider="off")):
                with self.assertRaisesRegex(PlanApprovalRequired, "owner reviews the plan"):
                    attempt()
            with self.assertRaisesRegex(ValueError, "owner reviews the plan"):
                spawn_arena("acme/sample", target="design", request="UI", workstream=ws,
                            candidate_models=["openai/gpt-5", "anthropic/claude-x"], judge_model="google/gemini-x")
            self.assertEqual((_task_count(), len(query_decisions(workstream=ws))), (before, rows_before))
            out = record_plan_decision(_pins(ws, "approve"))
            self.assertEqual((out["choice"], out["revision_card_id"], out["spec_digest"]), ("approve", None, DIGEST))
            self.assertIn("nothing has started", out["message"])
            self.assertEqual(_task_count(), before)  # approval starts nothing by itself
            design = spawn_design_card("acme/sample", ws, title="UI")  # Design runs; its own approval stays
            self.assertIn(f"- Plan approval: `{out['decision_id']}`", _task(design["task_id"]).body)
            self.assertIn("- Approval policy: `ask`", _task(design["task_id"]).body)
            built = _build(ws)
            body = _task(built["task_id"]).body
            self.assertIn(f"- Plan approval: `{out['decision_id']}` (spec sha256 `{DIGEST}`)", body)
            [row] = [r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"]
            self.assertEqual((row["actor"], row["phase"], row["card_id"], row["evidence"]["run_id"]),
                             ("human", "define", res["task_id"], res["run_id"]))
            # A Specification change after Unit one ran requires a fresh review before Unit two.
            from factonio.config.config import spec_file_path

            spec_file_path(ws).write_text(SPEC + "\n2. backfill\n", encoding="utf-8")
            with self.assertRaises(PlanApprovalRequired):
                _build(ws, unit="backfill")

    def test_quick_and_skip_define_starts_are_refused_under_ask_and_unchanged_under_auto(self):
        from factonio.orchestrator import start_workstream
        from factonio.orchestrator.plan_gate import PlanApprovalRequired
        from factonio.repos import update_repo

        with _owner_home():
            before = _task_count()
            for kw in ({"mode": "quick"}, {"mode": "bug", "skip_define": True}, {"skip_define": True}):
                with self.assertRaisesRegex(PlanApprovalRequired, "start it with Define"):
                    start_workstream("acme/sample", "Migration", issue_number=47, **kw)
            self.assertEqual(_task_count(), before)
            self.assertEqual(start_workstream("acme/sample", "Migration", issue_number=47)["phase"], "define")
            self.assertEqual(start_workstream("acme/sample", "Probe", mode="investigate", issue_number=5)["phase"],
                             "define")
            update_repo("acme-sample", actor="human", plan_approval="auto")
            self.assertEqual(start_workstream("acme/sample", "Typo", mode="quick", issue_number=9)["phase"], "build")

    def test_a_missing_unsafe_or_oversized_plan_is_unavailable_never_a_prefix(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.plan_decision import PlanDecisionConflict, record_plan_decision
        from factonio.orchestrator.plan_gate import PlanApprovalRequired

        with _owner_home() as home:
            ws = _defined()["workstream"]
            pins, path = _pins(ws, "approve"), spec_file_path(ws)
            target = home / "elsewhere.md"
            target.write_text(SPEC, encoding="utf-8")
            writers = (lambda: None, lambda: path.write_bytes(b""), lambda: path.write_bytes(b"a\0b"),
                       lambda: path.write_bytes(b"\xff\xfe"), lambda: path.write_text("x" * ((1 << 20) + 1)),
                       lambda: path.write_text(f"{home}/a\n"), lambda: path.symlink_to(target))
            for i, write in enumerate(writers):
                path.unlink(missing_ok=True)
                write()
                view = _view(ws)
                self.assertEqual((view["state"], view["choices"], view["request_key"]), ("unavailable", [], None), i)
                with self.assertRaisesRegex(PlanApprovalRequired, "cannot be reviewed"):
                    _build(ws)
                with self.assertRaises(PlanDecisionConflict):
                    record_plan_decision(pins)

    def test_tool_refusals_are_ok_false_with_recovery_guidance(self):
        from factonio.entrypoints.agent_tools import register_tools
        from tests.test_workstream_modes import _FakeCtx

        with _owner_home():
            ws = _defined()["workstream"]
            ctx = _FakeCtx()
            register_tools(ctx)
            calls = (("factonio_spawn_build", {"repo": "acme/sample", "workstream": ws, "title": "M", "body": "b"}),
                     ("factonio_spawn_design", {"repo": "acme/sample", "workstream": ws}),
                     ("factonio_start", {"repo": "acme/sample", "request": "Fix", "mode": "quick", "issue_number": 8}))
            for name, args in calls:
                out = json.loads(ctx.tools[name]["handler"](args))
                self.assertFalse(out["ok"], name)
                self.assertRegex(out["error"], "Plan approval|plan approval", name)
                self.assertIn("Define" if name == "factonio_start" else "Needs you", out["error"], name)

    def test_switching_to_auto_applies_only_the_existing_gates_and_fabricates_no_decision(self):
        from factonio.repos import update_repo
        from factonio.trail import query_decisions

        with _owner_home():
            ws = _defined()["workstream"]
            update_repo("acme-sample", actor="human", plan_approval=None)  # inherit -> built-in auto
            self.assertTrue(_build(ws)["ok"])
            self.assertEqual([r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"], [])

    def test_card_creation_point_refuses_unstamped_or_stale_stamped_build_work(self):
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation.store_kanban import (CardCreationRefused, create_workstream_task, open_board,
                                                      resolve_kanban_db_path)
        from factonio.orchestrator.plan_decision import record_plan_decision

        with _owner_home():
            ws = _defined()["workstream"]

            def create(body: str) -> str:
                with kanban_spawn_lock(resolve_kanban_db_path(None)), open_board(None) as conn:
                    return create_workstream_task(conn, title="[build] sneaky", body=body, assignee="factonio",
                                                  created_by="factonio", workstream=ws, skills=["factonio:build"])

            with self.assertRaisesRegex(CardCreationRefused, "owner reviews the plan"):
                create("- Repository: `acme/sample`\n")
            out = record_plan_decision(_pins(ws, "approve"))
            with self.assertRaisesRegex(CardCreationRefused, "does not carry the current plan approval"):
                create(core.stamp_line(("d_forged", DIGEST)))
            self.assertTrue(create(core.stamp_line((out["decision_id"], DIGEST))))

    def test_generic_kanban_create_of_factonio_build_work_is_directed_to_the_guarded_producer(self):
        from factonio.entrypoints.agent_tools import plan_create_directive

        with _owner_home():
            ws = _defined()["workstream"]
            for skills in (["factonio:build"], ["factonio:implement"], ["factonio:design"]):
                verdict = plan_create_directive({"title": "x", "skills": skills, "tenant": ws})
                self.assertEqual((verdict or {}).get("action"), "block", skills)
                self.assertIn("factonio_spawn_build", (verdict or {})["message"])
            self.assertIsNone(plan_create_directive({"title": "Buy milk", "tenant": "groceries"}))
            self.assertIsNone(plan_create_directive({"title": "[define] x", "skills": ["factonio:define"],
                                                     "tenant": ws}))


    def test_generic_create_without_a_workstream_is_unchanged_under_auto_and_refused_when_ask_may_apply(self):
        from factonio.config.config.plan import PlanPolicyUnavailable
        from factonio.orchestrator import plan_gate

        build = {"title": "[build] x", "skills": ["factonio:build"]}
        with _owner_home(policy=None):  # auto everywhere: no tenant, an unknown or invalid one all pass
            for extra in ({}, {"tenant": "never-started-i1"}, {"tenant": "a/b"}):
                self.assertIsNone(plan_gate.generic_create_refusal({**build, **extra}, None), extra)
            with mock.patch.object(plan_gate, "resolve_plan_approval", side_effect=PlanPolicyUnavailable("bad")):
                self.assertEqual(plan_gate.generic_create_refusal(build, None), plan_gate.GENERIC_CREATE_GUIDANCE)
        with _owner_home():  # this Repository asks: work whose Repository cannot be told fails closed
            for extra in ({}, {"tenant": "never-started-i1"}, {"body": "- Repository: `acme/sample`\n"}):
                self.assertEqual(plan_gate.generic_create_refusal({**build, **extra}, None),
                                 plan_gate.GENERIC_CREATE_GUIDANCE, extra)
            self.assertIsNone(plan_gate.generic_create_refusal({"title": "Buy milk"}, None))
            self.assertIsNone(plan_gate.generic_create_refusal({"title": "[build] x", "skills": ["other"]}, None))


_LINK_RE = __import__("re").compile(r"^- Spec(?:ification)?: `([^`]+)`$", __import__("re").MULTILINE)
_MODELS = {"candidate_models": ["openai/gpt-5", "anthropic/claude-x"], "judge_model": "google/gemini-x"}


def _linked_spec(body: str) -> Path:
    [link] = set(_LINK_RE.findall(body))
    return Path(link)


def _worker_turn(card_id: str, *, first: bool = True, parent: str = "") -> Any:
    """The `pre_llm_call` worker-input hook at a worker turn of Card ``card_id``."""
    from factonio.orchestrator.plan_gate import worker_input_hook

    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
        return worker_input_hook(session_id="s", is_first_turn=first, parent_session_id=parent, user_message="go")


class TestApprovedSpecification(unittest.TestCase):
    """Queued admitted work reads the exact approved bytes, never a later edit of the canonical `spec.md` (#472)."""

    def _queue_every_kind(self, ws: str) -> list[tuple[str, str]]:
        from factonio.arena.arena import evaluate_arena, spawn_arena
        from factonio.orchestrator import spawn_design_card

        cards = [("build", _build(ws)["task_id"]), ("design", spawn_design_card("acme/sample", ws, title="UI")["task_id"])]
        judged = spawn_arena("acme/sample", ws, "UI", target="design", **_MODELS)
        for cid in judged["candidate_task_ids"]:
            _complete(cid)
        cards.append(("arena_design_judge", judged["judge_task_id"]))
        deferred = spawn_arena("acme/sample", ws, "Second UI", target="design", auto_judge=False, **_MODELS)
        cards += [("arena_design_candidate", cid) for cid in deferred["candidate_task_ids"]]
        later = spawn_arena("acme/sample", ws, "Third UI", target="design", auto_judge=False, **_MODELS)
        for cid in later["candidate_task_ids"]:
            _complete(cid)
        judge = evaluate_arena(arena_id=later["arena_id"], spawn_judge=True, judge_model="google/gemini-x")
        self.assertTrue(judge["spawned_judge"], judge)
        cards.append(("arena_deferred_judge", judge["judge"]["task_id"]))
        return cards

    def test_queued_work_of_every_kind_reads_the_approved_bytes_after_a_spec_edit(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.plan_decision import record_plan_decision
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with _owner_home():
            ws = _defined()["workstream"]
            record_plan_decision(_pins(ws, "approve"))
            cards = self._queue_every_kind(ws)
            self.assertEqual({k for k, _ in cards}, {"build", "design", "arena_design_judge", "arena_design_candidate",
                                                    "arena_deferred_judge"})
            path = spec_file_path(ws)
            path.write_text(SPEC + "\n## New unreviewed scope\n- Replace the schema.\n", encoding="utf-8")
            self.assertEqual(_view(ws)["state"], "pending")
            for kind, card_id in cards:
                with connect_closing() as conn:
                    self.assertIsNotNone(kb.claim_task(conn, card_id), kind)
                body = _task(card_id).body
                link = _linked_spec(body)
                self.assertEqual((link.parent.name, link.name), ("approved", f"{DIGEST}.md"), kind)
                self.assertEqual(link.read_bytes(), SPEC.encode(), kind)
                self.assertEqual(core.parse_stamp(body)[1], hashlib.sha256(link.read_bytes()).hexdigest(), kind)
                self.assertNotIn(f"`{path}`", body, kind)
                self.assertEqual(link.stat().st_mode & 0o777, 0o400, kind)
                self.assertEqual(link.parent.stat().st_mode & 0o777, 0o700, kind)
                supplied = _worker_turn(card_id)  # the worker's first turn receives exactly the approved bytes
                self.assertEqual(set(supplied), {"context"}, kind)
                self.assertIn(f"<approved-specification>\n{SPEC}\n</approved-specification>", supplied["context"])
                self.assertIn(DIGEST, supplied["context"], kind)
                self.assertNotIn("New unreviewed scope", supplied["context"], kind)
                self.assertEqual(_task(card_id).status, "running", kind)

    def test_queued_work_of_every_kind_refuses_a_replaced_removed_or_symlinked_snapshot_before_use(self):
        from factonio.orchestrator.plan_decision import record_plan_decision
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        def replace(snapshot: Path, home: Path) -> None:
            snapshot.unlink()
            snapshot.write_text(SPEC + "\n## New unreviewed scope\n", encoding="utf-8")

        def symlink(snapshot: Path, home: Path) -> None:
            target = home / "elsewhere.md"
            target.write_text(SPEC, encoding="utf-8")  # even the approved bytes, behind a symlink, refuse
            snapshot.unlink()
            snapshot.symlink_to(target)

        for tamper in (replace, lambda snapshot, home: snapshot.unlink(), symlink):
            with self.subTest(tamper=getattr(tamper, "__name__", "remove")), _owner_home() as home:
                ws = _defined()["workstream"]
                record_plan_decision(_pins(ws, "approve"))
                cards = self._queue_every_kind(ws)
                snapshot = _linked_spec(_task(cards[0][1]).body)
                self.assertEqual(_view(ws)["state"], "approved")
                for kind, card_id in cards:
                    with connect_closing() as conn:
                        self.assertIsNotNone(kb.claim_task(conn, card_id), kind)
                    self.assertEqual(_linked_spec(_task(card_id).body), snapshot, kind)
                tamper(snapshot, home)
                for kind, card_id in cards:
                    refused = _worker_turn(card_id)
                    self.assertEqual(refused["action"], "block", kind)
                    self.assertIn("cannot be verified", refused["message"], kind)
                    self.assertIn("spec.md is never a substitute", refused["message"], kind)
                    self.assertNotIn("context", refused, kind)
                    self.assertEqual(_task(card_id).status, "blocked", kind)

    def test_only_a_workers_first_turn_is_checked_so_running_work_continues(self):
        from factonio.orchestrator.plan_decision import record_plan_decision

        with _owner_home():
            ws = _defined()["workstream"]
            record_plan_decision(_pins(ws, "approve"))
            card = _build(ws)["task_id"]
            _linked_spec(_task(card).body).unlink()
            self.assertIsNone(_worker_turn(card, first=False))
            self.assertIsNone(_worker_turn(card, parent="parent-session"))
            self.assertEqual(_task(card).status, "ready")
            self.assertIsNone(_worker_turn(""))

    def test_a_tampered_missing_or_symlinked_snapshot_refuses_and_never_falls_back_to_spec_md(self):
        from factonio.arena.arena import spawn_arena
        from factonio.config.config import kanban_spawn_lock, spec_file_path
        from factonio.config.config.approved_spec import approved_spec_valid
        from factonio.foundation.store_kanban import (CardCreationRefused, create_workstream_task, open_board,
                                                      resolve_kanban_db_path)
        from factonio.orchestrator import spawn_design_card
        from factonio.orchestrator.plan_decision import record_plan_decision

        with _owner_home() as home:
            ws = _defined()["workstream"]
            out = record_plan_decision(_pins(ws, "approve"))
            queued = _task(_build(ws)["task_id"]).body
            snapshot = _linked_spec(queued)
            self.assertTrue(approved_spec_valid(ws, DIGEST))
            before = _task_count()
            producers = (lambda: _build(ws, unit="migrate"), lambda: spawn_design_card("acme/sample", ws, title="UI"),
                         lambda: spawn_arena("acme/sample", ws, "UI", target="design", **_MODELS))
            os.chmod(snapshot, 0o600)
            snapshot.write_text(SPEC + "- tampered\n", encoding="utf-8")
            self.assertFalse(approved_spec_valid(ws, DIGEST))
            for produce in producers:
                with self.assertRaisesRegex(ValueError, "does not match its approved digest"):
                    produce()
            target = home / "elsewhere.md"
            target.write_text(SPEC, encoding="utf-8")
            snapshot.unlink()
            snapshot.symlink_to(target)
            self.assertFalse(approved_spec_valid(ws, DIGEST))
            with self.assertRaisesRegex(ValueError, "does not match its approved digest"):
                _build(ws, unit="migrate")
            self.assertEqual(_task_count(), before)
            snapshot.unlink()  # missing: the queued Card still names only the approved snapshot, never spec.md
            self.assertNotIn(f"`{spec_file_path(ws)}`", queued)
            self.assertEqual(_linked_spec(queued), snapshot)
            self.assertFalse(snapshot.exists())
            with kanban_spawn_lock(resolve_kanban_db_path(None)), open_board(None) as conn:
                with self.assertRaisesRegex(CardCreationRefused, "links the mutable spec.md"):
                    create_workstream_task(conn, title="[build] sneaky", assignee="factonio", created_by="factonio",
                                           body=core.stamp_line((out["decision_id"], DIGEST))
                                           + f"- Specification: `{spec_file_path(ws)}`\n",
                                           workstream=ws, skills=["factonio:build"])
            self.assertTrue(_build(ws, unit="migrate")["ok"])  # the next admission rewrites the exact bytes once
            self.assertEqual(snapshot.read_bytes(), SPEC.encode())

    def test_plan_auto_links_the_canonical_spec_and_writes_no_snapshot(self):
        from factonio.config.config import run_data_dir, spec_file_path

        with _owner_home(policy=None):
            ws = _defined()["workstream"]
            card = _build(ws)["task_id"]
            self.assertEqual(_linked_spec(_task(card).body), spec_file_path(ws))
            self.assertFalse((run_data_dir(ws) / "approved").exists())
            self.assertIsNone(_worker_turn(card))  # an unstamped Build works from spec.md as before

    def test_an_idempotent_build_replay_keeps_the_cards_original_plan_binding(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.plan_decision import record_plan_decision
        from factonio.trail import query_decisions

        with _owner_home():
            ws = _defined()["workstream"]
            first = record_plan_decision(_pins(ws, "approve"))
            card = _build(ws, idempotency_key="unit-k")["task_id"]
            spec_file_path(ws).write_text(SPEC + "\n2. backfill\n", encoding="utf-8")
            second = record_plan_decision(_pins(ws, "approve"))
            self.assertNotEqual(first["decision_id"], second["decision_id"])
            self.assertEqual(_build(ws, idempotency_key="unit-k")["task_id"], card)
            rows = [r for r in query_decisions(workstream=ws) if r["decision"] == "spawn_build" and r["card_id"] == card]
            self.assertEqual(len(rows), 2)
            self.assertEqual(sorted((r["evidence"].get("plan_decision_id") or "") for r in rows), ["", first["decision_id"]])
            self.assertEqual({r["evidence"].get("spec_digest") for r in rows}, {DIGEST, None})
            self.assertEqual(core.parse_stamp(_task(card).body), (first["decision_id"], DIGEST))


def _git(repo_path: str, *args: str) -> str:
    import subprocess

    who = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
           for field, value in (("NAME", "t"), ("EMAIL", "t@example.invalid"))}
    return subprocess.check_output(["git", "-C", repo_path, *args], text=True, env={**os.environ, **who}).strip()


def _heads(repo_path: str) -> set[str]:
    return set(_git(repo_path, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines())


class TestRefusedBuildSeedsNoBranch(unittest.TestCase):
    ROUTES = ({"base_branch": "parent"}, {"seed_branch": "parent"}, {})  # stacked, a local Retry seed, ordinary

    def _refused_everywhere(self, target: str, ws: str, repo_path: str, error: str) -> None:
        from factonio.orchestrator import spawn_build_card

        _git(repo_path, "branch", "-f", "parent", "HEAD")
        for route in self.ROUTES:
            heads, cards = _heads(repo_path), _task_count()
            with self.assertRaisesRegex(ValueError, error, msg=route) as caught:
                spawn_build_card(target, ws, "Second", "Migrate", unit="two", **route)
            self.assertIn("Nothing was created", str(caught.exception))
            self.assertEqual((_heads(repo_path), _task_count()), (heads, cards), route)

    def test_a_changed_approved_snapshot_refuses_before_any_branch_is_seeded(self):
        from factonio.config.config import get_repo
        from factonio.orchestrator.plan_decision import record_plan_decision

        with _owner_home():
            ws = _defined()["workstream"]
            record_plan_decision(_pins(ws, "approve"))
            snapshot = _linked_spec(_task(_build(ws, unit="one")["task_id"]).body)
            snapshot.unlink()
            snapshot.write_text("Changed snapshot\n")
            self._refused_everywhere("acme/sample", ws, get_repo("acme-sample")["path"], "snapshot")

    def test_a_substituted_auto_repository_refuses_before_any_branch_is_seeded(self):
        from factonio.config.config import get_repo

        with _owner_home() as home:
            _register(home, "acme/second")  # plan auto (no override), the Workstream's own Repository asks
            ws = _defined()["workstream"]
            self._refused_everywhere("acme/second", ws, get_repo("acme-second")["path"], "never transfers")

    def test_a_late_refusal_rolls_back_only_this_attempts_unmoved_seed(self):
        from factonio.config.config import get_repo
        from factonio.foundation.store_kanban import CardCreationRefused
        from factonio.orchestrator import build
        from factonio.orchestrator.plan_decision import record_plan_decision

        with _owner_home():
            ws = _defined()["workstream"]
            record_plan_decision(_pins(ws, "approve"))
            repo_path = get_repo("acme-sample")["path"]
            _git(repo_path, "branch", "parent", "HEAD")
            for route in self.ROUTES[:2]:
                heads, cards = _heads(repo_path), _task_count()
                with mock.patch.object(build, "create_workstream_task", side_effect=CardCreationRefused("late")):
                    with self.assertRaisesRegex(CardCreationRefused, "late"):
                        _build(ws, unit="two", **route)
                self.assertEqual((_heads(repo_path), _task_count()), (heads, cards), route)

            def advance_then_refuse(*_: Any, **kw: Any) -> str:  # someone else committed on the seeded branch
                _git(repo_path, "update-ref", f"refs/heads/{kw['branch_name']}",
                     _git(repo_path, "commit-tree", "-m", "x", "-p", "HEAD", "HEAD^{tree}"))
                raise CardCreationRefused("late")

            heads = _heads(repo_path)
            with mock.patch.object(build, "create_workstream_task", side_effect=advance_then_refuse):
                with self.assertRaises(CardCreationRefused):
                    _build(ws, unit="two", base_branch="parent")
            self.assertEqual(len(_heads(repo_path) - heads), 1)  # an advanced branch is never deleted
            seeded = _build(ws, unit="three", seed_branch="parent")  # a valid seeded Build keeps its branch
            self.assertTrue(seeded["branch_seeded"])
            self.assertIn(f"refs/heads/{seeded['branch_name']}", _heads(repo_path))

    def test_plan_auto_seeds_stacked_and_retry_branches_as_before(self):
        from factonio.config.config import get_repo

        with _owner_home(policy=None):
            ws = _defined()["workstream"]
            repo_path = get_repo("acme-sample")["path"]
            _git(repo_path, "branch", "parent", "HEAD")
            for route in self.ROUTES[:2]:
                out = _build(ws, unit="two", **route)
                self.assertTrue(out["branch_seeded"], route)
                self.assertIn(f"refs/heads/{out['branch_name']}", _heads(repo_path))


class TestPlanDecision(unittest.TestCase):
    def test_hold_then_request_changes_dispatches_one_revision_with_feedback_and_keeps_work_gated(self):
        from factonio.orchestrator.plan_decision import PlanDecisionConflict, record_plan_decision
        from factonio.orchestrator.plan_gate import PlanApprovalRequired

        with _owner_home():
            res = _defined()
            ws = res["workstream"]
            held = record_plan_decision(_pins(ws, "hold"))
            self.assertIn("not paused", held["message"])
            with self.assertRaises(PlanDecisionConflict):  # a settled presentation is decided once
                record_plan_decision({**_pins(ws, "hold"), "request_key": _view(ws)["request_key"], "choice": "hold"})
            self.assertEqual(_view(ws)["choices"], ["approve", "request_changes"])
            feedback = "Use a reversible migration with a down step."
            pins = _pins(ws, "request_changes", feedback)
            out = record_plan_decision(pins)
            revision = _task(out["revision_card_id"])
            self.assertIn(feedback, revision.body)
            self.assertIn(out["decision_id"], revision.body)
            self.assertEqual(revision.body.count(feedback), 1)
            with self.assertRaises(PlanDecisionConflict):  # identical replay: no second revision
                record_plan_decision(pins)
            self.assertEqual(_view(ws)["state"], "revision_requested")
            with self.assertRaises(PlanApprovalRequired):
                _build(ws)
            # The revision returns unchanged: only another change request is offered.
            _complete(out["revision_card_id"])
            again = _view(ws)
            self.assertEqual((again["state"], again["choices"], again["unchanged"]),
                             ("pending", ["request_changes"], True))
            with self.assertRaises(PlanDecisionConflict):
                record_plan_decision(_pins(ws, "approve"))

    def test_stale_pins_conflict_and_concurrent_submissions_record_one_decision(self):
        import threading

        from factonio.config.config import spec_file_path
        from factonio.orchestrator.plan_decision import PlanDecisionConflict, record_plan_decision
        from factonio.trail import query_decisions

        with _owner_home():
            ws = _defined()["workstream"]
            stale = _pins(ws, "approve")
            spec_file_path(ws).write_text(SPEC + "\nrevised\n", encoding="utf-8")  # same title, new bytes
            with self.assertRaisesRegex(PlanDecisionConflict, "no longer current"):
                record_plan_decision(stale)
            current = _pins(ws, "approve")
            for bad in ({"expected_run_id": current["expected_run_id"] + 1}, {"card_id": "t_other"},
                        {"request_key": "kforged"}, {"spec_digest": DIGEST}):
                with self.assertRaises(PlanDecisionConflict):
                    record_plan_decision({**_pins(ws, "approve"), **bad})
            pins, outcomes = _pins(ws, "approve"), []

            def submit() -> None:
                try:
                    outcomes.append(record_plan_decision(pins)["decision_id"])
                except PlanDecisionConflict:
                    outcomes.append("conflict")

            with mock.patch("factonio.config.config._ancestor_environs", return_value=[]):
                threads = [threading.Thread(target=submit) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            self.assertEqual(sorted(o == "conflict" for o in outcomes), [False, True, True, True])
            self.assertEqual(len([r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"]), 1)

    def test_interrupted_revision_delivery_is_completed_once_by_the_identical_retry(self):
        from factonio.orchestrator import plan_decision as pd
        from factonio.trail import query_decisions

        with _owner_home():
            ws = _defined()["workstream"]
            pins = _pins(ws, "request_changes", "Split the backfill.")
            before = _task_count()
            with mock.patch.object(pd, "create_workstream_task", side_effect=OSError("disk full")):
                with self.assertRaises(pd.RevisionPending) as caught:
                    pd.record_plan_decision(pins)
            self.assertEqual(_task_count(), before)
            out = pd.record_plan_decision(pins)
            self.assertEqual(out["decision_id"], caught.exception.decision_id)
            self.assertEqual(_task_count(), before + 1)
            with self.assertRaises(pd.PlanDecisionConflict):
                pd.record_plan_decision(pins)
            self.assertEqual(_task_count(), before + 1)
            self.assertEqual(len([r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"]), 1)

    def test_an_interrupted_revision_is_delivered_only_by_the_identical_still_eligible_submission(self):
        from factonio.orchestrator import plan_decision as pd
        from factonio.projections import memo
        from factonio.repos import update_repo
        from factonio.trail import query_decisions

        def plan_rows() -> list[Any]:
            return [r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"]

        with _owner_home() as home:
            _register(home, "acme/second")
            ws = _defined()["workstream"]
            pins = _pins(ws, "request_changes", "Add a rollback step.")
            with mock.patch.object(pd, "create_workstream_task", side_effect=OSError("disk full")):
                with self.assertRaises(pd.RevisionPending) as caught:
                    pd.record_plan_decision(pins)
            before, rows = _task_count(), len(plan_rows())
            for change in ({"card_id": "t_other"}, {"expected_run_id": pins["expected_run_id"] + 1},
                           {"spec_digest": "a" * 64}, {"repo": "acme-second"}, {"request_key": "kother"},
                           {"choice": "hold", "feedback": None}, {"feedback": "Different feedback."}):
                with self.assertRaises(pd.PlanDecisionConflict, msg=change):
                    pd.record_plan_decision({**pins, **change})
                self.assertEqual((_task_count(), len(plan_rows())), (before, rows), change)
            update_repo("acme-sample", actor="human", plan_approval="auto")  # the policy changed: no dispatch
            with self.assertRaises(pd.PlanDecisionConflict):
                pd.record_plan_decision(pins)
            self.assertEqual((_task_count(), len(plan_rows())), (before, rows))
            update_repo("acme-sample", actor="human", plan_approval="ask")
            memo.clear()  # as after a restart: only the committed decision is recovered
            out = pd.record_plan_decision(dict(pins))
            self.assertEqual(out["decision_id"], caught.exception.decision_id)
            self.assertEqual((_task_count(), len(plan_rows())), (before + 1, rows))
            with self.assertRaises(pd.PlanDecisionConflict):
                pd.record_plan_decision(pins)
            self.assertEqual((_task_count(), len(plan_rows())), (before + 1, rows))

    def test_a_failed_revision_dispatch_then_a_spec_edit_never_reopens_approval(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator import plan_decision as pd
        from factonio.orchestrator.plan_gate import PlanApprovalRequired

        with _owner_home():
            ws = _defined()["workstream"]
            pins = _pins(ws, "request_changes", "Make the migration reversible.")
            with mock.patch.object(pd, "create_workstream_task", side_effect=OSError("disk full")):
                with self.assertRaises(pd.RevisionPending):
                    pd.record_plan_decision(pins)
            spec_file_path(ws).write_text(SPEC + "\n2. hand-edited down step\n", encoding="utf-8")
            view = _view(ws)
            self.assertEqual((view["state"], view["choices"], view["request_key"]),
                             ("revision_requested", [], pins["request_key"]))
            for choice in ("approve", "hold"):
                edited = {**pins, "spec_digest": hashlib.sha256((SPEC + "\n2. hand-edited down step\n").encode())
                          .hexdigest(), "choice": choice, "feedback": None}
                facts = read_plan_facts(ws)  # the key a review of the edited bytes would present
                fresh = core.request_key(facts, view["card_id"], view["run_id"], edited["spec_digest"],
                                         core.governing(facts))
                for attempt in (edited, {**edited, "request_key": fresh}):
                    with self.assertRaisesRegex(pd.PlanDecisionConflict, "changes were requested|already decided"):
                        pd.record_plan_decision(attempt)
            with self.assertRaisesRegex(PlanApprovalRequired, "requested changes"):
                _build(ws)
            out = pd.record_plan_decision(pins)  # the identical retry delivers the one revision
            self.assertEqual(_view(ws)["state"], "revision_requested")
            _complete(out["revision_card_id"])
            self.assertEqual(_view(ws)["choices"], list(core.CHOICES))  # the completed revision is reviewed afresh

    def test_workers_can_neither_decide_nor_set_the_policy(self):
        from factonio.orchestrator.plan_decision import record_plan_decision
        from factonio.repos import owner_only_fields_error

        with _owner_home():
            ws = _defined()["workstream"]
            pins = _pins(ws, "approve")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                with self.assertRaises(PermissionError):
                    record_plan_decision(pins)
            for value in ("auto", None, "inherit"):
                self.assertIn("plan_approval", owner_only_fields_error({"plan_approval": value}) or "")
            self.assertEqual(_view(ws)["state"], "pending")

    def test_invalid_unknown_paused_and_unconfirmed_decisions_record_nothing(self):
        from factonio.foundation.store_kanban import CardCreationRefused
        from factonio.orchestrator import pause_workstream
        from factonio.orchestrator import plan_decision as pd
        from factonio.trail import query_decisions

        def decided(ws: str) -> int:
            return len([r for r in query_decisions(workstream=ws) if r["decision"] == "plan_decision"])

        with _owner_home():
            ws = _defined()["workstream"]
            pins = _pins(ws, "approve")
            for bad in ({"repo": " "}, {"card_id": "t\x00x"}, {"request_key": 7}, {"expected_run_id": True},
                        {"expected_run_id": 0}, {"spec_digest": DIGEST.upper()}, {"choice": "maybe"},
                        {"feedback": "Not with approve."}, {"choice": "request_changes"},
                        {"choice": "request_changes", "feedback": " \n "}):
                with self.assertRaises(ValueError, msg=bad):
                    pd.record_plan_decision({**pins, **bad})
            with self.assertRaisesRegex(LookupError, "not registered"):
                pd.record_plan_decision({**pins, "repo": "acme-unknown"})
            with self.assertRaisesRegex(LookupError, "no plan to review"):
                pd.record_plan_decision({**pins, "workstream": "acme-sample-never-started"})
            # The Trail reports the row as already recorded, yet no decision answers this review: nothing is claimed.
            with mock.patch.object(pd, "log_decision_once", return_value=({}, "existing")):
                with self.assertRaisesRegex(pd.PlanDecisionConflict, "could not be confirmed"):
                    pd.record_plan_decision(pins)
            self.assertEqual(decided(ws), 0)
            pause_workstream(ws, why="hold everything", actor="human")
            before = _task_count()
            with self.assertRaises(CardCreationRefused):
                pd.record_plan_decision(_pins(ws, "request_changes", "Add a rollback."))
            self.assertEqual((decided(ws), _task_count()), (0, before))
            # A rival write of this very request seen only by the Trail: the recorded choice is reported, once.
            real = pd.log_decision_once
            with mock.patch.object(pd, "log_decision_once", lambda *a, **k: (real(*a, **k)[0], "existing")):
                with self.assertRaisesRegex(pd.PlanDecisionConflict, "already decided"):
                    pd.record_plan_decision(_pins(ws, "approve"))
            self.assertEqual(decided(ws), 1)


class TestPlanReviewHttp(unittest.TestCase):
    def _client(self) -> Any:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard import plugin_api

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=API)
        return TestClient(app)

    def test_lists_detail_and_post_follow_one_review(self):
        with _owner_home() as home:
            res = _defined(SPEC + f"\nSee {home}/secret.txt\n")
            ws, client = res["workstream"], self._client()
            status = client.get(f"{API}/status").json()
            self.assertIn("plan_review", status["capabilities"])
            detail = client.get(f"{API}/v2/workstreams/{ws}").json()
            self.assertEqual(detail["plan_review"]["state"], "pending")
            self.assertNotIn("Migration plan", json.dumps(detail))
            inbox = client.get(f"{API}/v2/inbox", params={"scope": "global"}).json()
            [item] = [i for i in inbox["items"] if i["kind"] == "plan_review"]
            # Workstream needs, Inbox totals and the status attention agree on the one item.
            [listed] = client.get(f"{API}/v2/workstreams").json()["workstreams"]
            self.assertEqual(([n["kind"] for n in listed["needs"]], listed["needs_you_count"], listed["plan_review"]),
                             (["plan_review"], 1, {"state": "pending", "spec_digest": detail["plan_review"]["spec_digest"]}))
            self.assertEqual(detail["needs_you_count"], 1)
            self.assertEqual(status["attention"]["need_you_count"], 1)
            self.assertEqual(status["attention"]["preview"][0]["kind"], "plan_review")
            self.assertNotIn("Migration plan", json.dumps(item))
            body = client.get(f"{API}/v2/inbox/{item['id']}").json()
            review = body["plan_review"]
            self.assertIn("Reversible schema migration.", review["text"])
            self.assertNotIn(str(home), json.dumps(body))
            self.assertTrue(review["redacted"])
            self.assertEqual([a["pins"]["choice"] for a in review["actions"]], ["approve", "request_changes", "hold"])
            approve = review["actions"][0]
            self.assertEqual(client.post(f"{API}/plan-decision", json={**approve["pins"]}).status_code, 422)
            self.assertEqual(client.post(f"{API}/plan-decision",
                                         json={**approve["pins"], "confirmed": True, "extra": 1}).status_code, 422)
            ok = client.post(f"{API}/plan-decision", json={**approve["pins"], "confirmed": True})
            self.assertEqual(ok.status_code, 201, ok.text)
            self.assertEqual(ok.json()["choice"], "approve")
            again = client.post(f"{API}/plan-decision", json={**approve["pins"], "confirmed": True})
            self.assertEqual((again.status_code, again.json()["detail"]["code"]), (409, "conflict"))
            self.assertEqual(client.get(f"{API}/v2/workstreams/{ws}").json()["plan_review"]["state"], "approved")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                denied = client.post(f"{API}/plan-decision", json={"garbage": True})
            self.assertEqual((denied.status_code, denied.json()["detail"]["code"]), (403, "forbidden"))

    def test_post_refuses_invalid_bodies_and_maps_every_refusal_to_the_error_envelope(self):
        import sqlite3

        from factonio.foundation.store_kanban import StateUnknown
        from factonio.orchestrator import pause_workstream, resume_workstream
        from factonio.orchestrator import plan_decision as pd

        with _owner_home() as home:
            ws, client = _defined()["workstream"], self._client()

            def post(pins: dict[str, Any], **kw: Any) -> tuple[int, Any]:
                body = {k: v for k, v in {**pins, "confirmed": True, **kw}.items() if v is not None}
                resp = client.post(f"{API}/plan-decision", json=body)
                return resp.status_code, resp.json()["detail"]

            approve, changes = _pins(ws, "approve"), _pins(ws, "request_changes", "Add a rollback.")
            for pins, kw in ((approve, {"feedback": "Not with approve."}), (changes, {"feedback": None}),
                             (changes, {"feedback": 12}), (changes, {"feedback": " "}),
                             (changes, {"feedback": f"Read {home}/notes.txt"}), (approve, {"expected_run_id": 0}),
                             (approve, {"expected_run_id": "1"}), (approve, {"spec_digest": "abc"}),
                             (approve, {"choice": "maybe"}), (approve, {"choice": 5})):
                status, detail = post(pins, **kw)
                self.assertEqual(status, 422, kw)
                self.assertNotIn(str(home), json.dumps(detail))
            self.assertEqual(post(approve, repo="acme-unknown")[1]["code"], "not_found")
            refusals = ((PermissionError("x"), 403, "forbidden"), (ValueError("bad"), 422, "invalid_request"),
                        (StateUnknown("x"), 503, "store_unavailable"),
                        (sqlite3.OperationalError("locked"), 503, "store_unavailable"))
            for exc, code, name in refusals:
                with mock.patch.object(pd, "record_plan_decision", side_effect=exc):
                    status, detail = post(approve)
                self.assertEqual((status, detail["code"]), (code, name), exc)
            pause_workstream(ws, why="hold everything", actor="human")
            self.assertEqual(post(changes)[0], 409)  # paused: no change request is recorded
            resume_workstream(ws, why="go on", actor="human")
            with mock.patch.object(pd, "create_workstream_task", side_effect=OSError("disk full")):
                status, detail = post(changes)
            self.assertEqual((status, detail["code"]), (503, "revision_pending"))
            self.assertTrue(detail["decision_id"])
            self.assertEqual(post(approve)[1]["code"], "conflict")  # the recorded change request settled it

    def test_a_clipped_or_line_withheld_plan_is_served_unavailable_and_cannot_be_decided(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.plan_gate import PlanApprovalRequired, read_plan

        for text in (EXPANDING, *UNPRESENTABLE):
            with _owner_home():
                ws, client = _defined()["workstream"], self._client()
                item = next(i for i in client.get(f"{API}/v2/inbox", params={"scope": "global"}).json()["items"]
                            if i["kind"] == "plan_review")
                spec_file_path(ws).write_text(text, encoding="utf-8")
                review = client.get(f"{API}/v2/workstreams/{ws}").json()["plan_review"]
                self.assertEqual(review["state"], "unavailable", len(text))
                listed = client.get(f"{API}/v2/inbox", params={"scope": "global"}).json()["items"]
                self.assertEqual([i for i in listed if i["kind"] == "plan_review"], [])
                self.assertEqual(client.get(f"{API}/v2/inbox/{item['id']}").status_code, 404)
                with self.assertRaisesRegex(PlanApprovalRequired, "cannot be reviewed"):
                    _build(ws)
                # Even pins naming this exact revision cannot approve it.
                facts, view, _ = read_plan(ws)
                assert view is not None and facts.spec_digest is not None
                pins = {"repo": "acme-sample", "workstream": ws, "card_id": view["card_id"],
                        "expected_run_id": view["run_id"], "spec_digest": facts.spec_digest, "choice": "approve",
                        "request_key": core.request_key(facts, view["card_id"], view["run_id"], facts.spec_digest,
                                                        None), "confirmed": True}
                resp = client.post(f"{API}/plan-decision", json=pins)
                self.assertEqual((resp.status_code, resp.json()["detail"]["code"]), (409, "conflict"))
                self.assertIn("ask Define for a revision", resp.json()["detail"]["message"])

    def test_a_bug_spec_naming_repro_artifacts_stays_approvable_with_placeholders(self):
        with _owner_home() as home:
            _defined(BUG_SPEC.replace("/home/u", str(home)))
            client = self._client()
            item = next(i for i in client.get(f"{API}/v2/inbox", params={"scope": "global"}).json()["items"]
                        if i["kind"] == "plan_review")
            review = client.get(f"{API}/v2/inbox/{item['id']}").json()["plan_review"]
            self.assertEqual((review["state"], review["redacted"], review["withheld_lines"]), ("pending", True, 0))
            self.assertIn("- The repro test `[host path]` fails on main", review["text"])
            self.assertNotIn(str(home), review["text"])
            ok = client.post(f"{API}/plan-decision", json={**review["actions"][0]["pins"], "confirmed": True})
            self.assertEqual((ok.status_code, ok.json()["choice"]), (201, "approve"), ok.text)

    def test_add_takes_no_plan_policy_and_update_does(self):
        import argparse

        from factonio.entrypoints.commands_repos import build_add_parser, build_update_parser

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_add_parser(argparse.ArgumentParser()).parse_args(["acme/sample", "--plan-approval", "ask"])
        for value in ("ask", "auto", "inherit"):
            parsed = build_update_parser(argparse.ArgumentParser()).parse_args(["acme", "--plan-approval", value])
            self.assertEqual(parsed.plan_approval, value)

    def test_policy_is_served_and_patched_owner_only(self):
        with _owner_home(policy=None):
            client = self._client()
            repo = client.get(f"{API}/v2/repos/acme-sample").json()
            self.assertEqual(repo["plan_approval"]["effective"], "auto")
            self.assertEqual(repo["design_approval"]["effective"], "ask")  # independent of the plan policy
            ok = client.patch(f"{API}/repos/acme-sample", json={"confirmed": True, "plan_approval": "ask"})
            self.assertEqual(ok.status_code, 200, ok.text)
            served = client.get(f"{API}/v2/repos/acme-sample").json()
            self.assertEqual((served["plan_approval"]["effective"], served["plan_approval"]["source"]), ("ask", "repo"))
            self.assertEqual(served["design_approval"], repo["design_approval"])
            self.assertEqual(client.patch(f"{API}/repos/acme-sample",
                                          json={"confirmed": True, "plan_approval": ""}).status_code, 422)
            self.assertEqual(client.patch(f"{API}/repos/acme-sample", json={"plan_approval": "auto"}).status_code, 422)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                denied = client.patch(f"{API}/repos/acme-sample", json={"confirmed": True, "plan_approval": None})
            self.assertEqual(denied.status_code, 403)
            cleared = client.patch(f"{API}/repos/acme-sample", json={"confirmed": True, "plan_approval": None})
            self.assertEqual(cleared.status_code, 200)
            self.assertEqual(client.get(f"{API}/v2/repos/acme-sample").json()["plan_approval"]["source"], "default")


if __name__ == "__main__":
    unittest.main()
