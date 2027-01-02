"""Merge-only Builds (`factonio_spawn_merge_only_build`): the registered tool over a disposable board and Trail, real Git
with a bare origin and a simulated forge. Filters: ``-k admission | accounting | limit | limit_grant | freshness``."""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_rebase_only
from tests._repo_fixtures import _cli, _git, _proc, _set_repo_field, _tools, _trail_rows
from tests.test_findings_ledger import WS, _board, _seed, card, run
from tests.test_rebase_only import (
    BRANCH, LINES, PR, REPO, _Case, edit, fixture, handoff, round_cards, used_builds, verified,
)

from factonio.repos.rebase_core import RebaseRefused  # noqa: E402
from factonio.orchestrator import merge_admissions as edge  # noqa: E402
from factonio.verification import merge_only as core  # noqa: E402
from factonio.verification.decision_host import INTENT_PREFIX_CHARS, Caller, intent_digest  # noqa: E402

CONFLICT = {"a.txt": edit(LINES, l10="change 10")}
TRUNK = {"a.txt": edit(LINES, l10="trunk 10")}
OWNER = Caller("cli", worker=False, automation=(), interactive=True)
SUPPORT = {"cli": {"owner_input": True}}
MERGE_ONLY, ORDINARY = "factonio_spawn_merge_only_build", "factonio_spawn_build"
CHANGE = f"- Change: `{REPO}#{PR}`\n"
FINDING = {"kind": "code", "severity": "blocking", "rule": "keeps totals", "file": "b.txt", "line": 1, "detail": "wrong total",
           "input": "x", "observed": "y", "expected": "z"}


@contextlib.contextmanager
def on_branch(name: str) -> Iterator[None]:
    """A `fixture` opened inside has its Change on branch ``name``."""
    with mock.patch.dict(globals(), BRANCH=name), mock.patch.object(test_rebase_only, "BRANCH", name):
        yield


def ask(fx: Any, key: str = "mo-1", **over: Any) -> dict[str, Any]:
    body = {"change_id": PR, "card_id": "t_b1", "expected_head_sha": fx.ref(BRANCH), "expected_base_sha": fx.ref("main"),
            "reason": "semantic_conflict", **over}
    return raw(fx, {"repo": REPO, "workstream": WS, "idempotency_key": key, "merge_only": body})


def raw(fx: Any, args: dict[str, Any], tool: str = MERGE_ONLY) -> dict[str, Any]:
    with mock.patch("factonio.repos._run_gh", fx.forge):
        return json.loads(_tools()[tool]["handler"](args))


def sql(statement: str, *params: Any) -> list[Any]:
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        return conn.execute(statement, params).fetchall()


def cards() -> list[str]:
    return [r[0] for r in sql("SELECT id FROM tasks ORDER BY rowid")]


def finish(card_id: str, head: str, **meta: Any) -> None:
    from tests._repo_fixtures import seed_build
    done = handoff(head, **meta)
    seed_build(WS, card_id, "u1", repository=REPO, created=1, seq=1, handoff=json.loads(done["metadata"]))
    sql("UPDATE tasks SET status = 'done' WHERE id = ?", card_id)
    sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
        "VALUES (?, 'factonio', 'completed', 1, 2, 'completed', ?)", card_id, done["metadata"])


def integrate(fx: Any) -> str:
    """The merged head a merge-only worker would push: the base merged into the Change with its conflict resolved."""
    _git(fx.seed, "fetch", "-q", "origin")
    _git(fx.seed, "checkout", "-q", "-B", BRANCH, f"origin/{BRANCH}")
    subprocess.run(["git", "merge", "-q", "-X", "ours", "--no-edit", "origin/main"], cwd=fx.seed, check=True,
                   capture_output=True)
    _git(fx.seed, "push", "-q", "origin", BRANCH)
    return fx.ref(BRANCH)


def admit(fx: Any, key: str, source: str = "t_b1") -> tuple[str, str]:
    """One admitted, completed and pushed merge-only Build after a base move: ``(Card id, merged head)``."""
    fx.move_base({f"{key}.txt": f"{key}\n"})
    res = ask(fx, key, card_id=source)
    assert res["ok"], res
    head = integrate(fx)
    finish(res["task_id"], head)
    return res["task_id"], head


def at_cap(fx: Any) -> str:
    """Two completed merge-only Builds and one more base move; the newest Build's Card id."""
    first, _ = admit(fx, "mo-1")
    second, _ = admit(fx, "mo-2", first)
    fx.move_base({"third.txt": "3\n"})
    return second


def review(name: str, head: str, *, verdict: str = "pass", rigor: str = "standard", unit: str = "u1", parent: str = "",
           findings: Optional[list[Any]] = None) -> str:
    """A finished Verify round of ``unit`` recorded now; its decision id."""
    from factonio import ledger

    later = int(time.time()) - 100 + len(cards())
    panel = "vp_abcdef"
    stamp = f"- Verification panel: `{panel}` (rigor=`high`, vendor=`openai`, model=`m`)\n" if rigor == "high" else ""
    lanes = [card(f"{name}_c", "code", later, unit=unit, header=CHANGE + stamp),
             card(f"{name}_b", "behavior", later, unit=unit, header=CHANGE + stamp)]
    if rigor == "high":
        lanes.insert(1, card(f"{name}_peer", "code", later, unit=unit, header=CHANGE + stamp.replace("openai", "anthropic")))
    rid = ledger.new_id()  # No Trail copy: freshness has to compare round.opened with attempt.started.
    for lane in lanes:
        lane.update(repository=REPO, change=PR, round_id=rid, parents=(parent,) if parent else ())
    reports = {lane["id"]: [run("pass", [], head_sha=head)] for lane in lanes}
    reports[f"{name}_c"] = [run(verdict, findings or [], head_sha=head)]
    _seed(lanes, reports)
    return rid


def retries() -> int:
    """The Unit's Retry count as the public metrics projection serves it."""
    from factonio.metrics import thread_cards

    return int(thread_cards(_board(), workstream=WS)["workstreams"][WS]["units"]["u1"]["retries"])


def limit_question(identity: str) -> Any:
    from factonio import ledger
    from factonio.ledger.questions import questions

    return questions(ledger.read(WS))[identity]


def answers(identity: str) -> list[str]:
    from factonio import ledger

    return [e.data["option"] for e in ledger.read(WS) if e.type == "decision.made" and e.cause == identity]


def answer(request_id: str, choice: str, *, typed: Optional[str] = None, shown: Any = None, fx: Any = None,
           caller: Caller = OWNER, note: str = "") -> str:
    from factonio.orchestrator import decisions

    question = shown or limit_question(request_id)
    fields = (WS, request_id, choice, note, question.asked.data["digest"])
    code = intent_digest(decisions.confirmation(*fields))[:INTENT_PREFIX_CHARS]
    with mock.patch("factonio.repos._run_gh", fx.forge), mock.patch.object(decisions.host, "support", return_value=SUPPORT):
        return decisions.decide(*fields, caller, typed=code if typed is None else typed)["decision_id"]


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMergeOnlyAdmission(_Case):
    def assert_nothing(self, fx: Any, res: dict[str, Any], pattern: str) -> None:
        self.assertIs(res["ok"], False, res)
        self.assertRegex(res["error"], pattern)
        self.assertNotIn("task_id", res)
        self.assertNotIn("retry_limit", res)
        self.assertEqual((_merge_rows("spawn_build"), _trail_rows("spawn_assessment"), _merge_rows("merge_only_request")),
                         ([], [], []))

    def test_admission_creates_one_card_on_the_existing_unit_and_change(self):
        with fixture(CONFLICT) as fx:
            base, before = fx.move_base(TRUNK), fx.refs()
            res = ask(fx)
            self.assertTrue(res["ok"], res)
            self.assertEqual({k: res[k] for k in ("merge_only", "count_used", "retry_cost", "reverify_required", "unit",
                                                  "change_id", "old_head_sha", "target_base_sha", "replayed", "phase")},
                             {"merge_only": True, "count_used": 1, "retry_cost": 0, "reverify_required": True, "unit": "u1",
                              "change_id": PR, "old_head_sha": fx.head, "target_base_sha": base, "replayed": False,
                              "phase": "build"})
            [(body, branch, workspace)] = sql("SELECT body, branch_name, workspace_kind FROM tasks WHERE id = ?", res["task_id"])
            self.assertEqual(workspace, "worktree")
            self.assertEqual(_git(fx.local, "rev-parse", f"refs/heads/{branch}"), fx.head)
            for expected in ("- Unit: `u1`", f"`{REPO}#{PR}`", fx.head, base, f"HEAD:refs/heads/{BRANCH}", "without force",
                             "Not allowed: repairing findings"):
                self.assertIn(expected, body)
            for absent in ("gh pr create", "## Findings Ledger", "Mandatory findings", "Retry decision"):
                self.assertNotIn(absent, body)
            [row] = _merge_rows("spawn_build")
            self.assertEqual((row["id"], row["card_id"], row["workstream"]), (res["decision_id"], res["task_id"], WS))
            self.assertEqual({k: row["evidence"][k] for k in ("merge_only", "unit", "source_card_id", "merge_reason", "count_used",
                                                              "old_head_sha", "target_base_sha", "choice_id", "rigor_floor")},
                             {"merge_only": True, "unit": "u1", "source_card_id": "t_b1", "merge_reason": "semantic_conflict",
                              "count_used": 1, "old_head_sha": fx.head, "target_base_sha": base, "choice_id": None,
                              "rigor_floor": "standard"})
            self.assertEqual(fx.refs(), before)

    def test_admission_continues_the_implicit_unit(self):
        with fixture(CONFLICT, tasks=[card("t_b1", "build", 0, unit=None)]) as fx:
            fx.move_base(TRUNK)
            res = ask(fx)
            self.assertTrue(res["ok"], res)
            self.assertIsNone(res["unit"])
            self.assertNotIn("- Unit:", sql("SELECT body FROM tasks WHERE id = ?", res["task_id"])[0][0])

    def test_admission_keeps_delivery_local_under_publish_policy_ask(self):
        from factonio.repos import update_repo

        with fixture(CONFLICT) as fx:
            update_repo(REPO, actor="human", publish_policy="ask")
            fx.move_base(TRUNK)
            res = ask(fx)
            self.assertTrue(res["ok"], res)
            body = sql("SELECT body FROM tasks WHERE id = ?", res["task_id"])[0][0]
            self.assertIn("no push, no Change", body)
            self.assertNotIn("git push", body)

    def deliver_locally(self, fx: Any, card_id: str, **over: Any) -> None:
        """Complete ``card_id`` with exactly the metadata its own brief asks for; the owner then updates the Change."""
        [(body, local)] = sql("SELECT body, branch_name FROM tasks WHERE id = ?", card_id)
        asked = body.split("## Local-Only Delivery", 1)[1].split("Report ", 1)[1].split(" in completion metadata", 1)[0]
        values = {"pr_number": PR, "repo": REPO, "head_sha": integrate(fx), "local_branch": local, "base_branch": "main",
                  "branch": dict(re.findall(r"`(\w+)` \(`([^`]+)`", asked)).get("branch", local)}
        names = [n for n in re.findall(r"`([a-z_]+)`", asked) if n in values]
        self.assertEqual(sorted(names), sorted(values), asked)
        from tests._repo_fixtures import seed_build
        seed_build(WS, card_id, "u1", repository=REPO, created=1, seq=1, handoff={**values, **over})
        sql("UPDATE tasks SET status = 'done' WHERE id = ?", card_id)
        sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
            "VALUES (?, 'factonio', 'completed', 1, 2, 'completed', ?)", card_id,
            json.dumps({**{n: values[n] for n in names}, **over}))

    def test_admission_continues_the_change_after_a_local_delivery(self):
        from factonio.repos import update_repo

        def second(change_branch: str = BRANCH, **over: Any) -> dict[str, Any]:
            """The next eligible request after a first Build whose brief was followed, with ``over`` reported instead."""
            with on_branch(change_branch), fixture(CONFLICT) as fx:
                update_repo(REPO, actor="human", publish_policy="ask")
                fx.move_base(TRUNK)
                first = ask(fx)
                self.assertTrue(first["ok"], first)
                if over.get("branch") == "own":
                    over["branch"] = first["branch_name"]
                self.deliver_locally(fx, first["task_id"], **over)
                fx.move_base({"next.txt": "n\n"})
                return ask(fx, "mo-2", card_id=first["task_id"])

        # `own`: the build skill's local-delivery default, the Card's worktree branch, still names this Change.
        for name, res in {"as asked": second(), "own": second(branch="own"),
                          "own, unstorable name": second("feat/holdout-fix", branch="own")}.items():
            with self.subTest(name):
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["count_used"], 2)
        for other in ("feat/other", "sample/merge-00000000"):
            with self.subTest(other):
                self.assertRegex(second(branch=other)["error"], "not the one its Build recorded")

    def test_admission_of_an_ordinary_build_never_borrows_a_change_branch(self):
        with fixture(CONFLICT) as fx:
            from tests._repo_fixtures import seed_build
            seed_build(WS, "t_b1", "u1", repository=REPO, created=1, seq=1,
                       handoff=dict(pr_number=PR, branch="sample/own", head_sha=fx.head))
            sql("UPDATE tasks SET branch_name = 'sample/own' WHERE id = 't_b1'")
            sql("UPDATE task_runs SET metadata = ? WHERE task_id = 't_b1'",
                json.dumps({**json.loads(handoff(fx.head)["metadata"]), "branch": "sample/own"}))
            fx.move_base(TRUNK)
            self.assert_nothing(fx, ask(fx), "not the one its Build recorded")

    def test_admission_works_on_a_gitlab_merge_request(self):
        from factonio.foundation.ports import ChangeState

        def inspect(_entry: Any, change_id: int) -> ChangeState:
            return ChangeState(forge="gitlab", change_id=change_id, state="open", head_sha=fx.ref(BRANCH), head_branch=BRANCH,
                               base_branch="main", mergeable=False, is_cross_repository=False)

        with fixture(CONFLICT) as fx:
            _set_repo_field("acme-sample", forge="gitlab", host="gitlab.example.com")
            base, before = fx.move_base(TRUNK), fx.refs()
            with mock.patch("factonio.repos.pr_gate.inspect_forge_change", inspect):
                res = ask(fx)
            self.assertTrue(res["ok"], res)
            self.assertEqual((res["count_used"], res["old_head_sha"], res["target_base_sha"], fx.refs()), (1, fx.head, base, before))
            [row] = _merge_rows("spawn_build")
            self.assertEqual(row["evidence"]["change"],
                             {"forge": "gitlab", "host": "gitlab.example.com", "repo": REPO, "change_id": PR})
            self.assertEqual((len(cards()), fx.forge.calls), (2, 0))

    def test_admission_waits_for_plan_approval(self):
        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            _set_repo_field("acme-sample", plan_approval="ask", plan_approval_period="0" * 32)
            before = fx.refs()
            self.assert_nothing(fx, ask(fx), "plan approval is required")
            self.assertEqual((cards(), fx.refs()), (["t_b1"], before))
            _set_repo_field("acme-sample", plan_approval="auto")
            self.assertTrue(ask(fx)["ok"])

    def test_admission_refuses_a_repository_the_trail_cannot_name(self):
        from factonio.orchestrator import merge_only

        with fixture(CONFLICT) as fx, mock.patch.object(merge_only, "facade") as facade:
            facade.return_value.get_repo.return_value = {"repo": "holdout/x", "slug": "holdout-x"}
            self.assert_nothing(fx, ask(fx), "cap cannot be kept")

    def test_admission_refuses_malformed_and_mixed_requests_without_falling_back(self):
        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            good = {"change_id": PR, "card_id": "t_b1", "expected_head_sha": fx.head, "expected_base_sha": fx.ref("main"),
                    "reason": "semantic_conflict"}
            top = {"repo": REPO, "workstream": WS, "idempotency_key": "k"}
            bodies: list[Any] = [None, {}, [], "yes", {**good, "extra": 1}, {k: v for k, v in good.items() if k != "reason"},
                                 {**good, "change_id": True}, {**good, "change_id": "7"}, {**good, "change_id": 0},
                                 {**good, "reason": "ci_failed"}, {**good, "reason": ["semantic_conflict"]},
                                 {**good, "card_id": " t_b1"}, {**good, "card_id": "t\x00"},
                                 {**good, "expected_head_sha": fx.head[:12]}, {**good, "expected_base_sha": "main"}]
            requests = [{**top, "title": "t", "body": "b", "merge_only": b} for b in bodies]
            requests += [{**top, "merge_only": b} for b in bodies]
            requests += [{**top, "merge_only": good, extra: value} for extra, value in (
                ("title", "t"), ("body", "b"), ("unit", "u1"), ("retry_finding_ids", ["t_c#1"]), ("base_branch", "x"),
                ("allow_closed_workstream", True))]
            requests += [{"repo": REPO, "workstream": WS, "merge_only": good}, {**top, "idempotency_key": "a b", "merge_only": good}]
            for tool, args in itertools.product((MERGE_ONLY, ORDINARY), requests):
                with self.subTest(tool, args=args):
                    self.assert_nothing(fx, raw(fx, args, tool), "merge_only|idempotency_key")
            self.assertEqual((cards(), fx.forge.calls), (["t_b1"], 0))

    def test_admission_without_merge_only_still_needs_title_and_body(self):
        with fixture() as fx:
            self.assert_nothing(fx, raw(fx, {"repo": REPO, "workstream": WS, "title": "t"}, ORDINARY), "body required")

    def test_admission_schemas_advertise_only_what_the_handlers_accept(self):
        from jsonschema import Draft202012Validator
        from tools.schema_sanitizer import sanitize_tool_schemas

        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            body = {"change_id": PR, "card_id": "t_b1", "expected_head_sha": fx.head, "expected_base_sha": fx.ref("main"),
                    "reason": "semantic_conflict"}
            merge = {"repo": REPO, "workstream": WS, "idempotency_key": "mo-1", "merge_only": body}
            ordinary = {"repo": REPO, "workstream": WS, "title": "t", "body": "b", "unit": "u2"}
            refused = [(ORDINARY, {k: v for k, v in ordinary.items() if k not in drop}) for drop in (
                ("title", "body"), ("title",), ("body",))]
            refused += [(ORDINARY, merge), (MERGE_ONLY, ordinary), (MERGE_ONLY, {**merge, "retry_finding_ids": ["t_c#1"]}),
                        (MERGE_ONLY, {**merge, "title": "t", "body": "b"}), (MERGE_ONLY, {**merge, "merge_only": None})]
            refused += [(MERGE_ONLY, {k: v for k, v in merge.items() if k != name}) for name in merge]
            refused += [(MERGE_ONLY, {**merge, key: bad}) for key, bad in (
                ("repo", ""), ("workstream", "a b"), ("idempotency_key", ""), ("idempotency_key", "a b"),
                ("idempotency_key", "k" * 129))]
            refused += [(MERGE_ONLY, {**merge, "merge_only": {k: v for k, v in body.items() if k != name}}) for name in body]
            refused += [(MERGE_ONLY, {**merge, "merge_only": {**body, **bad}}) for bad in (
                {"extra": 1}, {"change_id": 0}, {"change_id": True}, {"change_id": "7"}, {"card_id": ""}, {"card_id": " t_b1"},
                {"expected_head_sha": fx.head[:12]}, {"expected_base_sha": "main"}, {"reason": "ci_failed"})]
            for name in (ORDINARY, MERGE_ONLY):
                schema = _tools()[name]["schema"]
                # What Hermes serves every provider: it drops the top-level alternatives their tool APIs reject.
                [served] = sanitize_tool_schemas([{"type": "function", "function": schema}])
                for form, parameters in (("registered", schema["parameters"]), ("served", served["function"]["parameters"])):
                    valid = Draft202012Validator(parameters).is_valid
                    with self.subTest(form, tool=name):
                        self.assertTrue(valid(ordinary if name == ORDINARY else merge))
                    for args in (args for tool, args in refused if tool == name):
                        with self.subTest(form, tool=name, args=args):
                            self.assertFalse(valid(args))
            for name, args in refused:
                with self.subTest("handler", tool=name, args=args):
                    self.assert_nothing(fx, raw(fx, args, name), "required|merge_only|idempotency_key|repo|workstream")
            self.assertEqual(cards(), ["t_b1"])
            self.assertEqual(raw(fx, merge)["count_used"], 1)
            built = raw(fx, ordinary, ORDINARY)
            self.assertTrue(built["ok"], built)
            self.assertNotIn("merge_only", built)

    def test_admission_refuses_when_nothing_needs_integration(self):
        with fixture(CONFLICT) as fx:
            fx.forge.node["mergeable"] = "MERGEABLE"
            self.assert_nothing(fx, ask(fx), "already contains the current base")
        with fixture(CONFLICT) as fx:
            _git(fx.seed, "push", "-q", "origin", f"{BRANCH}:main")
            self.assert_nothing(fx, ask(fx), "already contains")

    def test_admission_refuses_stale_pins_and_unproven_identity(self):
        def edited(fx: Any) -> dict[str, Any]:
            fx.push_edit({"b.txt": "unrecorded\n"})
            return {}

        cases: dict[str, tuple[Any, str]] = {
            "stale base": (lambda fx: {"expected_base_sha": fx.root}, "not the live head of main"),
            "stale head": (lambda fx: {"expected_head_sha": fx.root}, "not the head recorded"),
            "unrecorded edit": (edited, "not the head recorded"),
            "another Card": (lambda fx: {"card_id": "t_nope"}, "not a Build Card"),
            "another Change": (lambda fx: {"change_id": 8}, "did not record this Change"),
            "closed": (lambda fx: fx.forge.node.update(state="CLOSED") or {}, "not open"),
            "a fork": (lambda fx: fx.forge.node.update(isCrossRepository=True) or {}, "attest"),
            "stacked": (lambda fx: fx.forge.node.update(baseRefName="feat/parent") or {}, "default branch"),
        }
        for name, (arrange, pattern) in cases.items():
            with self.subTest(name), fixture(CONFLICT) as fx:
                fx.move_base(TRUNK)
                over = arrange(fx)
                before = fx.refs()
                self.assert_nothing(fx, ask(fx, **over), pattern)
                self.assertEqual((cards(), fx.refs()), (["t_b1"], before))

    def test_admission_waits_for_active_work_and_refuses_paused_and_worker_requests(self):
        with fixture(CONFLICT, tasks=[card("t_b1", "build", 0), card("t_c", "code", 1, status="running", header=CHANGE)]) as fx:
            fx.move_base(TRUNK)
            self.assert_nothing(fx, ask(fx), "Verify Card t_c .* unfinished")
        with fixture(CONFLICT, tasks=[card("t_b1", "build", 0), card("t_b2", "build", 1, status="running")]) as fx:
            fx.move_base(TRUNK)
            self.assert_nothing(fx, ask(fx), "t_b2 of this Unit is unfinished")
        with fixture(CONFLICT) as fx:
            from factonio.orchestrator.pause_actions import pause_workstream

            fx.move_base(TRUNK)
            pause_workstream(WS)
            self.assert_nothing(fx, ask(fx), "paused")
        with fixture(CONFLICT) as fx, mock.patch.dict("os.environ", {"HERMES_KANBAN_TASK": "t_w"}):
            fx.move_base(TRUNK)
            from factonio.orchestrator.merge_only import spawn_merge_only

            with self.assertRaisesRegex(PermissionError, "orchestrator action"):
                spawn_merge_only({"merge_only": None})
            self.assertEqual(cards(), ["t_b1"])

    def test_admission_stops_when_the_base_moves_while_it_decides(self):
        from factonio.orchestrator import merge_only

        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            real, seen = merge_only._live, []

            def live(req: Any) -> Any:
                if seen:
                    fx.move_base({"late.txt": "late\n"})
                seen.append(req)
                return real(req)

            with mock.patch.object(merge_only, "_live", live):
                self.assert_nothing(fx, ask(fx), "not the live head of main")
            self.assertEqual(cards(), ["t_b1"])

    def test_admission_replay_returns_the_original_and_a_key_binds_one_request(self):
        from factonio.orchestrator import spawn_build_card

        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            first, again = ask(fx), ask(fx)
            self.assertEqual((again["task_id"], again["decision_id"], again["count_used"], again["replayed"]),
                             (first["task_id"], first["decision_id"], 1, True))
            self.assertRegex(ask(fx, reason="formal_reproof")["error"], "different merge-only request")
            with self.assertRaisesRegex(ValueError, "belongs to a merge-only Build"):
                spawn_build_card(REPO, WS, "t", "b", unit="u1", idempotency_key="mo-1")
            self.assertEqual((len(cards()), len(_merge_rows("spawn_build"))), (2, 1))
        with fixture(CONFLICT) as fx:
            other = spawn_build_card(REPO, WS, "t", "b", unit="u9", idempotency_key="mo-1")["task_id"]
            fx.move_base(TRUNK)
            self.assertRegex(ask(fx)["error"], f"belongs to Card {other}")

    def test_admission_that_the_trail_refuses_leaves_no_card_or_branch(self):
        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            heads = _git(fx.local, "for-each-ref", "refs/heads")
            from factonio import ledger
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("full")):
                self.assertFalse(ask(fx)["ok"])
            self.assertEqual((cards(), _merge_rows("spawn_build"), _git(fx.local, "for-each-ref", "refs/heads")),
                             (["t_b1"], [], heads))

    def test_pending_delivery_blocks_its_change_and_key_until_the_dispatcher_confirms_it(self):
        from factonio import ledger
        from factonio.ledger.merges import merge_history
        from factonio.orchestrator.actions import run as confirm
        from tests.test_restack_record import the_end_is_not_recorded

        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            with the_end_is_not_recorded():
                self.assertFalse(ask(fx)["ok"])
            before = cards()
            self.assertEqual(len(before), 2)
            self.assertEqual(merge_history(repo=REPO, change_id=PR + 1), [])
            for key in ("mo-1", "mo-2"):
                self.assertEqual(ask(fx, key)["blocked_by"], "state_unknown")
            [request] = [e for e in ledger.outstanding(ledger.read(WS)) if e.data["kind"] == "build_card"]
            confirm(request)
            self.assertTrue(ask(fx)["replayed"])
            self.assertEqual(cards(), before)

    def test_admission_with_a_lost_card_is_unknown_and_never_replaced(self):
        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            lost = ask(fx)["task_id"]
            sql("DELETE FROM tasks WHERE id = ?", lost)
            for key in ("mo-1", "mo-other"):
                res = ask(fx, key)
                self.assertEqual((res["ok"], res["blocked_by"]), (False, "state_unknown"), res)
                self.assertIn(lost, res["error"])
            self.assertEqual((cards(), len(_merge_rows("spawn_build"))), (["t_b1"], 1))


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMergeOnlyAccounting(_Case):
    def test_accounting_admits_at_the_limit_and_leaves_the_retry_limit_as_it_was(self):
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        tasks, runs = used_builds(4)
        with fixture(CONFLICT, tasks=tasks, runs=runs, max_retries=3) as fx:
            def refusal() -> dict[str, Any]:
                with self.assertRaises(RetryLimitReached) as caught:
                    spawn_build_card(REPO, WS, "fix", "fix", unit="u1")
                return caught.exception.retry_limit

            before = (retries(), refusal())
            self.assertEqual(before[0], 3)
            fx.move_base(TRUNK)
            res = ask(fx)
            self.assertTrue(res["ok"], res)
            self.assertEqual((retries(), refusal()), before)
            finish(res["task_id"], integrate(fx))
            self.assertEqual((retries(), refusal(), _trail_rows("spawn_assessment")), (*before, []))

    def test_accounting_after_a_rejection_keeps_the_repair_owed_and_charges_only_it(self):
        from factonio.orchestrator import spawn_build_card, workstream_status

        rejected = {"t_code": [run("reject", [FINDING])], "t_beh": [run("pass", [])]}
        with fixture(CONFLICT, tasks=round_cards(), runs=lambda head: {"t_b1": [handoff(head)], **rejected}) as fx:
            fx.move_base(TRUNK)
            res = ask(fx)
            self.assertTrue(res["ok"], res)
            self.assertEqual(retries(), 0)
            finish(res["task_id"], integrate(fx))
            repair = spawn_build_card(REPO, WS, "fix", "fix", unit="u1")["task_id"]
            self.assertIn("`t_code#1`", sql("SELECT body FROM tasks WHERE id = ?", repair)[0][0])
            self.assertEqual(retries(), 1)
            entry = workstream_status(workstream=WS)["workstreams"][WS]
            told = entry["retry_explanation"]["units"]["u1"]
            self.assertEqual([(r["state"], r["reason"], r["card_id"], r["run_count"]) for r in told], [
                ("exempt", "first_build", None, 1), ("exempt", "merge_only", res["task_id"], 1), ("charged", "rejected", repair, 0)])
            self.assertEqual((entry["units"]["u1"]["card_ids"], entry["units"]["u1"]["run_count"]), (["t_b1", repair], 1))

    def test_accounting_keeps_the_next_build_free_after_a_pass(self):
        from factonio.orchestrator import spawn_build_card

        with fixture(CONFLICT, tasks=round_cards(), runs=verified) as fx:
            fx.move_base(TRUNK)
            finish(ask(fx)["task_id"], integrate(fx))
            self.assertTrue(spawn_build_card(REPO, WS, "more", "more", unit="u1")["ok"])
            self.assertEqual(retries(), 0)

    def test_accounting_never_exempts_a_card_that_only_claims_to_be_merge_only(self):
        from factonio import trail

        tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1, header="- Merge-only old head: `x`\n- Change: `y`\n")]
        with fixture(tasks=tasks, runs=lambda head: {"t_b1": [handoff(head)], "t_b2": [handoff(head, merge_only=True)]}):
            trail.log_decision("note", workstream=WS, card_id="t_b2", evidence={"merge_only": True})
            with self.assertRaisesRegex(ValueError, "reserved"):
                trail.log_decision("spawn_build", workstream=WS, card_id="t_b2", evidence={"merge_only": True},
                                   reject_reserved=True)
            self.assertEqual(retries(), 1)

    def test_accounting_keeps_completed_builds_after_deletion_without_any_trail_copy(self):
        from factonio import ledger

        with fixture(CONFLICT) as fx:
            source = at_cap(fx)
            first = _merge_rows("spawn_build")[0]
            sql("DELETE FROM tasks WHERE id = ?", first["card_id"])
            self.assertTrue(ask_first_again(fx)["replayed"])
            denied = ask(fx, "mo-3", card_id=source)
            self.assertEqual((denied["ok"], denied["count_used"]), (False, 2))
            events = ledger.read(WS)
            self.assertEqual([e.id for e in events if e.type == "decision.asked" and e.data["kind"] == "merge_only"],
                             [denied["request_id"]])
            self.assertEqual([e.id for e in events if e.type == "attempt.started" and e.data["kind"] == "merge_only"],
                             [r["id"] for r in _merge_rows("spawn_build")])
            from factonio import trail
            self.assertEqual([r for r in trail.query_decisions(workstream=WS)
                              if r["decision"] in ("spawn_build", "merge_only_request")], [])

    def test_accounting_loses_only_what_the_failed_connection_was_reading(self):
        from factonio.metrics.card_scope import read_retry_records
        from factonio import ledger

        with fixture(CONFLICT) as fx:
            fx.move_base(TRUNK)
            admitted = {ask(fx)["task_id"]}
            got = read_retry_records()
            self.assertEqual((set(got.merge_only), got.reruns), (admitted, []))
            with mock.patch.object(ledger, "histories", side_effect=ledger.LedgerUnavailable("gone")):
                with self.assertRaises(ledger.LedgerUnavailable):
                    read_retry_records()

    def test_accounting_keeps_the_last_repairs_corrections_for_the_next_review(self):
        from factonio.orchestrator import verify_prior

        fixed = [{"finding_ids": ["t_code#1"], "scope": "handler", "proof": "regression passed"}]
        tasks = [*round_cards(), dict(card("t_b2", "build", 3), mandatory=("t_code#1",))]
        runs = {"t_code": [run("reject", [FINDING])], "t_beh": [run("pass", [])]}
        with fixture(CONFLICT, tasks=tasks, runs=lambda head: {
                "t_b1": [handoff(head)], **runs, "t_b2": [handoff(head, corrections=fixed)]}) as fx:
            fx.move_base(TRUNK)
            merge = ask(fx, card_id="t_b2")["task_id"]
            finish(merge, integrate(fx))
            history = verify_prior.verify_round_inputs(WS, None, "u1")["history"]["code"]
            self.assertIn('Build Card `t_b2`: `t_code#1`: scope "handler"; proof "regression passed"', history)
            self.assertNotIn(merge, history)


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMergeOnlyLimit(_Case):
    def test_limit_blocks_the_third_build_and_asks_the_owner_one_question(self):
        with fixture(CONFLICT) as fx:
            source = at_cap(fx)
            count, before = len(cards()), fx.refs()
            res = ask(fx, "mo-3", card_id=source)
            self.assertEqual({k: res[k] for k in ("ok", "blocked_by", "count_used", "review_command")},
                             {"ok": False, "blocked_by": "merge_only_limit", "count_used": 2,
                              "review_command": "hermes factonio questions"})
            # Another delivery key or reason asks nothing new.
            for key, over in (("mo-3", {}), ("mo-4", {}), ("mo-5", {"reason": "formal_reproof"})):
                self.assertEqual(ask(fx, key, card_id=source, **over)["request_id"], res["request_id"])
            self.assertEqual((len(_merge_rows("merge_only_request")), len(cards()), fx.refs()), (1, count, before))
            self.assertTrue(ask_first_again(fx)["replayed"])
            # A later base is another attempt.
            fx.move_base({"fourth.txt": "4\n"})
            self.assertNotEqual(ask(fx, "mo-6", card_id=source)["request_id"], res["request_id"])

    def test_limit_counts_archived_cards_other_workstreams_and_superseded_rows(self):
        from factonio import trail

        with fixture(CONFLICT) as fx:
            source = at_cap(fx)
            first = min(_merge_rows("spawn_build"), key=lambda r: r["evidence"]["count_used"])
            with self.assertRaises(trail.DecisionNotFoundError):
                trail.log_decision("spawn_build", workstream="t-other", supersedes_id=first["id"], evidence={}, result="spawned")
            sql("UPDATE tasks SET status = 'archived', completed_at = 5 WHERE id = ?", first["card_id"])
            self.assertEqual(ask(fx, "mo-3", card_id=source)["count_used"], 2)
            rows = _merge_rows("spawn_build")
            self.assertEqual([a.workstream for a in core.of_change(core.admissions(rows), first["evidence"]["change"])], [WS, WS])

    def test_limit_admits_one_of_two_racing_requests_for_the_last_slot(self):
        from factonio.orchestrator import merge_only

        with fixture(CONFLICT) as fx:
            source, _ = admit(fx, "mo-1")
            fx.move_base({"second.txt": "2\n"})
            rows = merge_only._rows(WS)
            # Judged on the same history, as two boards would: only the ledger transaction separates them.
            repo = merge_only._repo(REPO)
            requests = [core.parse_request({"repo": REPO, "workstream": WS, "idempotency_key": key, "merge_only": {
                "change_id": PR, "card_id": source, "expected_head_sha": fx.ref(BRANCH), "expected_base_sha": fx.ref("main"),
                "reason": "semantic_conflict"}}) for key in ("mo-a", "mo-b")]
            with mock.patch("factonio.repos._run_gh", fx.forge):
                judged = [merge_only._eligible(repo, req, None, rows) for req in requests]
            with merge_only.kanban_spawn_lock(merge_only.resolve_kanban_db_path(None)), merge_only.plan_approval_lock():
                merge_only._create(judged[0], requests[0], None, None, (None, None))
                with self.assertRaisesRegex(core.MergeOnlyRefused, "admitted meanwhile"):
                    merge_only._create(judged[1], requests[1], None, None, (None, None))
            self.assertEqual(len(_merge_rows("spawn_build")), 2)

    def test_limit_serializes_threads_on_one_slot(self):
        with fixture(CONFLICT) as fx:
            source, _ = admit(fx, "mo-1")
            fx.move_base({"second.txt": "2\n"})
            results: list[dict[str, Any]] = []
            with mock.patch("factonio.repos._run_gh", fx.forge):
                handler = _tools()[MERGE_ONLY]["handler"]
                body = {"change_id": PR, "card_id": source, "expected_head_sha": fx.ref(BRANCH),
                        "expected_base_sha": fx.ref("main"), "reason": "semantic_conflict"}
                threads = [threading.Thread(target=lambda k=key: results.append(json.loads(handler(
                    {"repo": REPO, "workstream": WS, "idempotency_key": k, "merge_only": body})))) for key in ("a", "b", "c")]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            self.assertEqual(sorted(r["ok"] for r in results), [False, False, True], results)
            self.assertEqual(len(_merge_rows("spawn_build")), 2)

    def test_limit_refuses_when_a_record_is_unreadable(self):
        from factonio.ledger.store import ledger_path

        with fixture(CONFLICT) as fx:
            source, _ = admit(fx, "mo-1")
            fx.move_base({"second.txt": "2\n"})
            identity = _merge_rows("spawn_build")[0]["id"]
            with contextlib.closing(sqlite3.connect(ledger_path())) as conn, conn:
                trigger = conn.execute("SELECT sql FROM sqlite_master WHERE name='no_update'").fetchone()[0]
                conn.execute("DROP TRIGGER no_update")
                conn.execute("UPDATE events SET data = '{\"merge_only\": true' WHERE id=?", (identity,))
                conn.execute(trigger)
            res = ask(fx, "mo-2", card_id=source)
            self.assertEqual((res["ok"], res["blocked_by"]), (False, "state_unknown"), res)


def ask_first_again(fx: Any) -> dict[str, Any]:
    """The first admitted request, redelivered unchanged after the cap was reached."""
    ev = min(_merge_rows("spawn_build"), key=lambda r: r["evidence"]["count_used"])["evidence"]
    return ask(fx, "mo-1", card_id=ev["source_card_id"], expected_head_sha=ev["old_head_sha"],
               expected_base_sha=ev["target_base_sha"])


def _merge_rows(decision: str) -> list[dict[str, Any]]:
    from factonio.ledger.merges import merge_history
    return [r for r in merge_history() if r["decision"] == decision]


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMergeOnlyLimitGrant(_Case):
    @contextlib.contextmanager
    def asked(self) -> Iterator[tuple[Any, str, str]]:
        with fixture(CONFLICT) as fx:
            source = at_cap(fx)
            yield fx, source, ask(fx, "mo-3", card_id=source)["request_id"]

    def test_limit_grant_admits_exactly_one_build_and_the_next_one_asks_again(self):
        from factonio.orchestrator.decisions import read_question

        with self.asked() as (fx, source, request_id):
            before, shown = (len(cards()), retries()), limit_question(request_id)
            choice_id = answer(request_id, "grant", fx=fx)
            self.assertEqual((len(cards()), retries()), before)
            self.assertIsNone(read_question(request_id)["admitted_card_id"])
            res = ask(fx, "mo-3", card_id=source)
            self.assertEqual((res["ok"], res["count_used"], res["retry_cost"], res["reverify_required"]), (True, 3, 0, True), res)
            [row] = [r for r in _merge_rows("spawn_build") if r["evidence"]["count_used"] == 3]
            self.assertEqual((row["evidence"]["request_id"], row["evidence"]["choice_id"]), (request_id, choice_id))
            view = read_question(request_id)
            self.assertEqual((view["option"], view["admitted_card_id"]), ("grant", res["task_id"]))
            self.assertTrue(ask(fx, "mo-3", card_id=source)["replayed"])
            self.assertFalse(ask(fx, "mo-again", card_id=source)["ok"])
            finish(res["task_id"], integrate(fx))
            fx.move_base({"fourth.txt": "4\n"})
            fourth = ask(fx, "mo-4", card_id=res["task_id"])
            self.assertEqual((fourth["blocked_by"], fourth["count_used"]), ("merge_only_limit", 3))
            self.assertNotEqual(fourth["request_id"], request_id)
            self.assertEqual((retries(), answer(request_id, "grant", shown=shown, fx=fx)), (before[1], choice_id))
            self.assertFalse(ask(fx, "mo-4", card_id=res["task_id"])["ok"])

    def test_limit_grant_needs_the_exact_terms_and_a_decline_or_silence_keeps_blocking(self):
        with self.asked() as (fx, source, request_id):
            self.assertIn("not answered", ask(fx, "mo-3", card_id=source)["error"])
            answer(request_id, "decline", fx=fx)
            for key in ("mo-3", "mo-9"):
                res = ask(fx, key, card_id=source)
                self.assertEqual((res["ok"], res["request_id"]), (False, request_id))
                self.assertIn("declined", res["error"])
            with self.assertRaisesRegex(ValueError, "different answer"):
                answer(request_id, "grant", fx=fx)
            self.assertEqual(answers(request_id), ["decline"])
        with self.asked() as (fx, source, request_id):
            answer(request_id, "grant", fx=fx)
            self.assertIn("another request", ask(fx, "mo-3", card_id=source, reason="formal_reproof")["error"])
            fx.move_base({"moved.txt": "m\n"})
            res = ask(fx, "mo-3", card_id=source)
            self.assertFalse(res["ok"])
            self.assertNotEqual(res["request_id"], request_id)

    def test_limit_grant_asks_again_once_a_newer_build_made_the_question_stale(self):
        for given in (None, "grant", "decline"):
            with self.subTest(given=given), self.asked() as (fx, source, request_id):
                if given:
                    answer(request_id, given, fx=fx)
                _seed([dict(card("t_same", "build", int(time.time()) + 1000), repository=REPO)], {})
                finish("t_same", fx.ref(BRANCH))  # e.g. a review-thread triage that changed no code
                asked = ask(fx, "mo-4", card_id="t_same")
                self.assertEqual((asked["blocked_by"], asked["count_used"]), ("merge_only_limit", 2), asked)
                self.assertIn("not answered", asked["error"])
                self.assertNotEqual(asked["request_id"], request_id)
                self.assertEqual(ask(fx, "mo-5", card_id="t_same")["request_id"], asked["request_id"])
                answer(asked["request_id"], "grant", fx=fx)
                res = ask(fx, "mo-4", card_id="t_same")
                self.assertEqual((res["ok"], res["count_used"]), (True, 3), res)
                self.assertFalse(ask(fx, "mo-6", card_id="t_same")["ok"])
                self.assertEqual(len(_merge_rows("merge_only_request")), 2)

    def test_limit_grant_works_for_a_branch_name_the_trail_redacts(self):
        with on_branch("feat/holdout-fix"), self.asked() as (fx, source, request_id):
            self.assertEqual(ask(fx, "mo-9", card_id=source)["request_id"], request_id)
            answer(request_id, "grant", fx=fx)
            res = ask(fx, "mo-3", card_id=source)
            self.assertEqual((res["ok"], res["count_used"]), (True, 3), res)

    def test_limit_grant_counts_although_a_later_filter_shows_the_question_differently(self):
        from tests.test_later_filter import hides_also
        with self.asked() as (fx, source, request_id):
            answer(request_id, "grant", fx=fx)
            with hides_also("Change", "Build", "Workstream"):
                res = ask(fx, "mo-3", card_id=source)
            self.assertEqual((res["ok"], res.get("count_used")), (True, 3), res)

    def test_limit_grant_question_shows_every_earlier_admission(self):
        from factonio.ledger.questions import bound_terms
        from factonio.verification.decision_host import terms_digest

        with self.asked() as (fx, source, request_id):
            for n in (3, 4):
                choice = answer(request_id, "grant", fx=fx)
                source = ask(fx, f"mo-{n}", card_id=source)["task_id"]
                finish(source, integrate(fx))
                fx.move_base({f"after{n}.txt": "x\n"})
                request_id = ask(fx, f"mo-{n + 1}", card_id=source)["request_id"]
            rows = sorted(_merge_rows("spawn_build"), key=lambda r: r["evidence"]["count_used"])
            history = [{"card_id": r["card_id"], "decision_id": r["id"], "choice_id": r["evidence"]["choice_id"]} for r in rows]
            self.assertEqual(([h["choice_id"] is None for h in history], history[3]["choice_id"]), ([True, True, False, False], choice))
            [shown] = json.loads(_cli()("questions", "--json")[1])["questions"]
            self.assertEqual(shown["question_id"], request_id)
            data = limit_question(request_id).asked.data
            terms = data["facts"]["terms"]
            self.assertEqual((terms["history"], terms["count_used"], terms["earlier_card_ids"], terms["source_card_id"]),
                             (history, 4, [h["card_id"] for h in history[:2]], source))
            text = shown["why"]
            for n, h in enumerate(history, 1):
                self.assertIn(f"{n}. {h['card_id']}, admitted by {h['decision_id']}", text)
            # The typed confirmation covers the shown history.
            other = dict(data, facts=dict(data["facts"], terms=dict(terms, history=history[:3])))
            self.assertEqual(terms_digest(bound_terms(data)), data["digest"])
            self.assertNotEqual(terms_digest(bound_terms(other)), data["digest"])

    def test_limit_grant_records_nothing_for_a_wrong_confirmation_or_a_moved_change(self):
        from factonio.orchestrator import decisions

        with self.asked() as (fx, _, request_id):
            shown = limit_question(request_id)
            decline = decisions.confirmation(WS, request_id, "decline", "", shown.asked.data["digest"])
            other = intent_digest(decline)[:INTENT_PREFIX_CHARS]
            for typed in ("", "yes", other):
                with self.subTest(typed=typed), self.assertRaisesRegex(PermissionError, "Only the owner"):
                    answer(request_id, "grant", typed=typed, fx=fx)
            for caller in (Caller("cli", True, (), True), Caller("cli", False, ("AI_AGENT",), True), Caller("cli", False, (), False)):
                with self.subTest(caller=caller), self.assertRaisesRegex(PermissionError, "Only the owner"):
                    answer(request_id, "grant", caller=caller, fx=fx)
            fx.move_base({"drift.txt": "d\n"})
            with self.assertRaisesRegex(decisions.Conflict, "Change, its base or its earlier Builds changed"):
                answer(request_id, "grant", shown=shown, fx=fx)
            self.assertEqual(answers(request_id), [])

    def test_limit_grant_competing_answers_keep_the_first(self):
        from factonio.orchestrator import decisions

        with self.asked() as (fx, _, request_id):
            shown = limit_question(request_id)
            answer(request_id, "decline", shown=shown, fx=fx)
            with self.assertRaisesRegex(decisions.Conflict, "different answer"):
                answer(request_id, "grant", shown=shown, fx=fx)
            self.assertEqual(answers(request_id), ["decline"])

    def test_limit_grant_is_not_conferred_by_a_forged_or_other_record(self):
        from factonio import trail

        with self.asked() as (fx, source, request_id):
            for name in ("decision.made", "Decision.Made", "merge_only_request"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "reserved"):
                    trail.log_decision(name, workstream=WS, evidence={"request_id": request_id, "choice": "grant"},
                                       reject_reserved=True)
            trail.log_decision("override", workstream=WS, evidence={"request_id": request_id, "choice": "grant"})
            trail.log_decision("retry_limit_decision", workstream=WS, evidence={"request_id": request_id, "choice": "grant"})
            self.assertFalse(ask(fx, "mo-3", card_id=source)["ok"])

    def test_limit_grant_cli_reads_anywhere_and_refuses_a_worker_choice_before_lookup(self):
        with self.asked() as (fx, _, request_id):
            code, out, _ = _cli()("questions", "--json")
            [shown] = json.loads(out)["questions"]
            self.assertEqual((code, json.loads(out)["ok"], shown["blocks"], shown["state"], shown["question_id"],
                              sorted(o["id"] for o in shown["options"])),
                             (0, True, f"github.com/{REPO}#{PR}", "open", request_id, ["decline", "grant"]))
            terms = limit_question(request_id).asked.data["facts"]["terms"]
            self.assertEqual((terms["count_used"], len(terms["earlier_card_ids"])), (2, 2))
            self.assertEqual((terms["old_head_sha"], terms["target_base_sha"]), (fx.ref(BRANCH), fx.ref("main")))
            for part in ("2 merge-only Builds", *terms["earlier_card_ids"], fx.ref(BRANCH)[:12], fx.ref("main")[:12]):
                self.assertIn(part, shown["why"])
            self.assertFalse(any(r["evidence"]["choice_id"] for r in _merge_rows("spawn_build")))
            for missing in ("e_000000000000", "nope"):
                code, out, _ = _cli()("decide", missing, "--option", "grant", "--json")
                self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            with mock.patch.dict("os.environ", {"HERMES_KANBAN_TASK": "t_w"}), \
                    mock.patch("factonio.ledger.questions.all_questions") as lookup:
                code, out, _ = _cli()("decide", request_id, "--option", "grant", "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            self.assertIn("owner-only", json.loads(out)["error"])
            lookup.assert_not_called()


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMergeOnlyFreshness(_Case):
    def outcome(self, fx: Any, **kw: Any) -> Any:
        from factonio.repos.publish_verify import verify_gate

        head = kw.pop("head", None) or fx.ref(BRANCH)
        return verify_gate(REPO, PR, live_head=head, allow_patch_continuity=kw.pop("continuity", True), cwd=fx.local,
                           base_branch="main", **kw)[1]

    @contextlib.contextmanager
    def merged(self, *, rounds: bool = True) -> Iterator[tuple[Any, str, str]]:
        """A merge-only Build that completed on a Change whose earlier head passed (``rounds``)."""
        with fixture({"b.txt": "b\n"}) as fx:
            if rounds:
                review("t_initial", fx.head, parent="t_b1")
            card_id, head = admit(fx, "mo-1")
            yield fx, card_id, head

    def test_freshness_an_old_pass_with_an_identical_patch_does_not_land(self):
        with self.merged() as (fx, _, head):
            outcome = self.outcome(fx)
            self.assertRegex(outcome.refusal, "identical patch does not count")
            self.assertFalse(outcome.countersignable)
            review("t_v", head)
            self.assertIsNone(self.outcome(fx).refusal)

    def test_freshness_the_landing_boundary_never_merges_without_the_fresh_round(self):
        from factonio.repos import merge_pr

        with self.merged() as (fx, _, head):
            sent: list[list[str]] = []
            read = fx.forge

            def gh(args: list[str], **kw: Any) -> Any:
                if args[:2] == ["api", "graphql"]:
                    return read(args, **kw)
                sent.append(args)
                return _proc("", returncode=1)

            def land(**kw: Any) -> dict[str, Any]:
                with mock.patch("factonio.repos._run_gh", gh):
                    return merge_pr(REPO, PR, expected_head_sha=head, allow_patch_continuity=True, **kw)

            self.assertRegex(land()["error"], "merge-only Build")
            self.assertEqual([a for a in sent if a[:2] == ["pr", "merge"]], [])
            review("t_v", head)
            self.assertNotIn("merge-only", str(land(merge_policy="ask").get("error")))
            self.assertEqual([a for a in sent if a[:2] == ["pr", "merge"]], [])

    def test_freshness_an_unreviewed_change_is_no_longer_untracked(self):
        with fixture({"b.txt": "b\n"}) as fx:
            self.assertTrue(self.outcome(fx).untracked)
            admit(fx, "mo-1")
            outcome = self.outcome(fx)
            self.assertFalse(outcome.untracked)
            self.assertRegex(outcome.refusal, "no Verify round of its merged head")

    def test_freshness_starts_at_admission_and_rejects_the_old_head_and_foreign_rounds(self):
        with fixture({"b.txt": "b\n"}) as fx:
            review("t_initial", fx.head, parent="t_b1")
            self.assertIsNone(self.outcome(fx).refusal)
            fx.move_base({"t.txt": "t\n"})
            card_id = ask(fx)["task_id"]
            self.assertRegex(self.outcome(fx).refusal, "after its last Verify round")
            review("t_old", fx.head)
            self.assertRegex(self.outcome(fx).refusal, "merged head is not recorded yet")
            finish(card_id, integrate(fx))
            self.assertRegex(self.outcome(fx).refusal, "did not review its merged head")
            self.assertRegex(self.outcome(fx, head=fx.head).refusal, "did not review its merged head")
        with self.merged(rounds=False) as (fx, _, head):
            review("t_f", head, unit="u2")
            self.assertRegex(self.outcome(fx).refusal, "for another Unit.*run a fresh Verify of the merged head")

    def test_freshness_keeps_the_units_high_rigor(self):
        with fixture({"b.txt": "b\n"}) as fx:
            review("t_high", fx.head, rigor="high", parent="t_b1")
            first, head = admit(fx, "mo-1")
            review("t_v", head)
            self.assertRegex(self.outcome(fx).refusal, "does not prove high rigor")
            admit(fx, "mo-2", first)  # the floor outlives the standard round
            self.assertEqual({r["evidence"]["rigor_floor"] for r in _merge_rows("spawn_build")}, {"high"})

    def test_freshness_a_later_repair_carries_the_obligation_to_its_own_head(self):
        with self.merged() as (fx, _, merged_head):
            review("t_v", merged_head, verdict="reject", findings=[FINDING])
            later = int(time.time()) + 1000
            _seed([dict(card("t_fix", "build", later), repository=REPO)], {})
            head = fx.push_edit({"b.txt": "fixed\n"})
            finish("t_fix", head)
            self.assertIsNotNone(self.outcome(fx).refusal)
            review("t_w", head)
            self.assertIsNone(self.outcome(fx).refusal)

    def test_freshness_a_later_build_with_the_same_patch_needs_its_own_round(self):
        from factonio.repos import merge_pr

        def same_patch_build(fx: Any) -> str:
            """The head of an ordinary Build that completed on the Change without changing its patch."""
            built = raw(fx, {"repo": REPO, "workstream": WS, "title": "Triage", "body": "Triage a thread.", "unit": "u1"}, ORDINARY)
            self.assertTrue(built["ok"], built)
            _git(fx.seed, "checkout", "-q", BRANCH)
            _git(fx.seed, "commit", "-q", "--allow-empty", "-m", "Triage")
            _git(fx.seed, "push", "-q", "origin", BRANCH)
            _git(fx.local, "fetch", "-q", "origin")
            finish(built["task_id"], fx.ref(BRANCH))
            return fx.ref(BRANCH)

        with self.merged() as (fx, _, merged_head):
            review("t_v", merged_head)
            self.assertIsNone(self.outcome(fx).refusal)
            live = same_patch_build(fx)
            self.assertNotEqual(live, merged_head)
            sent: list[list[str]] = []

            def gh(args: list[str], **kw: Any) -> Any:
                sent.append(args)
                return fx.forge(args, **kw) if args[:2] == ["api", "graphql"] else subprocess.CompletedProcess(args, 1, "", "refused")

            def land() -> tuple[str, list[list[str]]]:
                """The landing's error and the merge or queue calls it made."""
                sent.clear()
                with mock.patch("factonio.repos._run_gh", gh):
                    error = str(merge_pr(REPO, PR, expected_head_sha=live, allow_patch_continuity=True)["error"])
                return error, [a for a in sent if a[:2] == ["pr", "merge"] or "mutation" in " ".join(a)]

            for continuity in (True, False):
                self.assertRegex(self.outcome(fx, continuity=continuity).refusal, "reviewed an earlier head")
            error, writes = land()
            self.assertRegex(error, "reviewed an earlier head")
            self.assertEqual(writes, [])
            review("t_w", live)
            self.assertIsNone(self.outcome(fx, continuity=False).refusal)
            self.assertIn(live, land()[1][0])  # the exact-head round clears it: the same landing now reaches the forge
        with fixture({"b.txt": "b\n"}) as fx:  # no merge-only Build: patch continuity still carries the pass
            review("t_v", fx.head)
            self.assertNotEqual(same_patch_build(fx), fx.head)
            self.assertIsNone(self.outcome(fx).refusal)
            self.assertIsNotNone(self.outcome(fx, continuity=False).refusal)

    def test_freshness_a_mechanical_update_after_the_merge_owes_its_own_round(self):
        with fixture({"b.txt": "b\n"}) as fx:
            fx.move_base({"t.txt": "t\n"})
            card_id = ask(fx)["task_id"]
            _git(fx.seed, "checkout", "-q", BRANCH)
            _git(fx.seed, "rebase", "-q", "main")  # a linear integration, which rebase_only can replay again
            _git(fx.seed, "push", "-qf", "origin", BRANCH)
            merged_head = fx.ref(BRANCH)
            finish(card_id, merged_head)
            review("t_v", merged_head)

            def update() -> dict[str, Any]:
                return fx.raw({"repo": REPO, "change_id": PR, "workstream": WS, "card_id": card_id,
                               "rebase_only": {"expected_head_sha": fx.ref(BRANCH)}})

            current = update()
            self.assertEqual((current["noop"], current["reverify_required"]), (True, False), current)
            fx.move_base({"t2.txt": "t\n"})
            moved = update()
            self.assertEqual((moved["ok"], moved["noop"]), (True, False), moved)
            self.assertEqual(moved["before_patch_id"], moved["after_patch_id"])
            self.assertEqual((moved["verdict_continuous"], moved["reverify_required"]), (False, True))
            _git(fx.local, "fetch", "-q", "origin")
            self.assertRegex(self.outcome(fx).refusal, "did not review its merged head")
            self.assertTrue(update()["reverify_required"])  # the pass of the earlier head is not this head's either
            review("t_w", moved["new_head_sha"])
            self.assertIsNone(self.outcome(fx).refusal)
            self.assertFalse(update()["reverify_required"])

    def test_freshness_unreadable_records_refuse(self):
        with self.merged() as (fx, _, head):
            review("t_v", head)
            self.assertIsNone(self.outcome(fx).refusal)
            with mock.patch("factonio.repos.merge_freshness.merge_history", side_effect=sqlite3.OperationalError("gone")):
                self.assertRegex(self.outcome(fx).refusal, "could not be read")


class TestMergeOnlyCore(unittest.TestCase):
    def test_freshness_core_requires_every_fact(self):
        owed = core.Admission("d_1", 10, {}, "w", "u", "t_m", "t_b", "b", "a" * 40, "c" * 40, 1, "high", "k", "b", None)
        good: dict[str, Any] = {
            "subject": ("w", "u"), "round_seq": 11, "merged_heads": frozenset({"d" * 40}),
            "round_evidence": {"head_sha": "d" * 40, "rigor": "high", "panel_id": "vp_1"}}
        self.assertIsNone(core.freshness_problem(core.FreshVerify(owed, **good), "d" * 40))
        self.assertIsNotNone(core.freshness_problem(core.FreshVerify(owed, **good), "a" * 40))
        later = {**good, "merged_heads": frozenset({"d" * 40, "e" * 40})}
        self.assertIsNone(core.freshness_problem(core.FreshVerify(owed, **later), "d" * 40))
        for live in ("e" * 40, None):
            self.assertIsNotNone(core.freshness_problem(core.FreshVerify(owed, **later), live))
        for name, change in {
            "no round": {"round_seq": None}, "unreviewed": {"subject": None}, "another Unit": {"subject": ("w", None)},
            "older": {"round_seq": 9}, "not completed": {"merged_heads": frozenset()},
            "other head": {"round_evidence": {**good["round_evidence"], "head_sha": "e" * 40}},
            "no panel": {"round_evidence": {"head_sha": "d" * 40, "rigor": "high"}},
            "no rigor": {"round_evidence": {"head_sha": "d" * 40}},
            "standard round": {"round_evidence": {"head_sha": "d" * 40, "rigor": "standard", "panel_id": "vp_1"}},
        }.items():
            with self.subTest(name):
                self.assertIsNotNone(core.freshness_problem(core.FreshVerify(owed, **{**good, **change}), "d" * 40))
        standard = dataclasses.replace(owed, rigor_floor="standard")
        for rigor, passes in (("standard", True), ("high", True), (None, False), ("low", False)):
            evidence = {**good["round_evidence"], "rigor": rigor}
            problem = core.freshness_problem(core.FreshVerify(standard, **{**good, "round_evidence": evidence}), "d" * 40)
            self.assertEqual(problem is None, passes, rigor)

    CHANGE = {"forge": "github", "host": "github.com", "repo": "a/b", "change_id": 7}

    def call(self, **body: Any) -> dict[str, Any]:
        good = {"change_id": 7, "card_id": "t_b", "expected_head_sha": "a" * 40, "expected_base_sha": "b" * 40,
                "reason": "replay_refused", **body}
        return {"repo": "a/b", "workstream": "w-1", "idempotency_key": "k", "merge_only": good}

    def admitted(self, n: int, **over: Any) -> dict[str, Any]:
        req = core.parse_request(self.call())
        return {"id": f"d_{n}", "seq": n, "decision": "spawn_build", "workstream": "w-1", "card_id": f"t_{n}", "evidence": {
            "merge_only": True, "change": self.CHANGE, "unit": "u", "source_card_id": "t_b", "head_branch": "h",
            "old_head_sha": "a" * 40, "target_base_sha": "b" * 40, "count_used": n, "rigor_floor": "standard",
            "key_digest": edge.key_digest(f"k{n}"), "binding": edge.binding(self.CHANGE, req), "choice_id": None, **over}}

    def test_limit_pins_and_the_questions_still_open(self):
        def question(row_id: str, admitted: list[dict[str, Any]], change: Any = None, **over: Any) -> dict[str, Any]:
            terms = core.request_terms(change or self.CHANGE, core.parse_request(self.call()), unit="u", head_branch="h",
                                       base_branch="main", prior=core.admissions(admitted))
            return {"id": row_id, "decision": "merge_only_request", "repo_slug": "a-b", "evidence": {"terms": terms}, **over}

        first, second = self.admitted(1), self.admitted(2)
        asked = question("d_q", [first, second])
        from factonio.orchestrator.merge_only import limit_facts
        asked["evidence"]["repository"] = "a/b"
        facts = limit_facts(asked)
        t = facts["terms"]
        self.assertNotIn("request_id", facts, "the decision.asked event is the request")
        self.assertEqual((facts["slug"], t["workstream"], facts["unit"], asked["id"], t["change"]["change_id"],
                          facts["card_id"], t["old_head_sha"], t["target_base_sha"], t["count_used"], core.CAP),
                         ("a-b", "w-1", "u", "d_q", 7, "t_b", "a" * 40, "b" * 40, 2, 2))
        self.assertEqual([o["id"] for o in core.merge_terms(facts)["options"]], ["grant", "decline"])

        def still_open(*rows: dict[str, Any], seen: tuple[str, ...] = ()) -> list[Any]:
            return [q["id"] for q in core.open_questions([first, second, *rows]) if q["id"] not in seen]
        other = question("d_o", [], {**self.CHANGE, "change_id": 8})
        self.assertEqual(still_open(asked), ["d_q"])
        self.assertEqual(still_open(asked, other), ["d_q", "d_o"])
        self.assertEqual(still_open(asked, other, seen=("d_q",)), ["d_o"])
        self.assertEqual(still_open(asked, question("d_n", [first, second])), ["d_n"], "a newer question replaces it")
        self.assertEqual(still_open(asked, question("d_n", [first, second]), seen=("d_n",)), [])
        self.assertEqual(still_open({**asked, "superseded_by": ["d_x"]}), [])
        self.assertEqual(still_open(asked, self.admitted(3)), [], "another Build was admitted since")
        self.assertEqual(core.open_questions([]), [])

    def test_admission_request_shape_is_closed(self):
        req = core.parse_request(self.call())
        self.assertEqual((req.repo, req.workstream, req.idempotency_key, req.change_id, req.card_id, req.head_sha, req.base_sha,
                          req.reason), ("a/b", "w-1", "k", 7, "t_b", "a" * 40, "b" * 40, "replay_refused"))
        self.assertEqual(core.parse_request(self.call(change_id=1)).change_id, 1)
        for bad in ({"change_id": 0}, {"change_id": True}, {"change_id": 7.0}, {"card_id": ""}, {"card_id": "t "}, {"card_id": 1},
                    {"card_id": "t\n1"}, {"reason": "other"}, {"reason": None}, {"expected_head_sha": "a"}, {"more": 1}):
            with self.subTest(bad), self.assertRaises(ValueError):
                core.parse_request(self.call(**bad))
        for args in ({**self.call(), "title": "t"}, {k: v for k, v in self.call().items() if k != "idempotency_key"},
                     {**self.call(), "merge_only": None}, {**self.call(), "repo": ""}):
            with self.subTest(args), self.assertRaises(ValueError):
                core.parse_request(args)

    def test_admission_keys_and_changes_are_told_apart(self):
        from factonio.foundation.change_identity import RepoIdentity

        def key(forge: str, host: Optional[str], path: str = "A/B") -> dict[str, Any]:
            return core.change_key(RepoIdentity(forge, host, path, "s"), 7)

        self.assertEqual(key("github", None), self.CHANGE)
        self.assertEqual(key("github", "GitHub.com"), self.CHANGE)
        self.assertEqual(key("gitlab", None)["host"], "gitlab.com")
        self.assertNotEqual(key("github", "ghe.example"), self.CHANGE)
        found = core.admissions([self.admitted(1), {"decision": "spawn_build", "evidence": {"merge_only": "true"}},
                                 {"decision": "note", "evidence": {"merge_only": True}}])
        self.assertEqual([a.card_id for a in found], ["t_1"])
        self.assertEqual(core.of_change(found, {**self.CHANGE, "change_id": 8}), [])
        with self.assertRaises(ValueError):
            core.admissions([{"id": "d", "decision": "spawn_build", "evidence": {"merge_only": True}}])
        again = core.parse_request({**self.call(), "idempotency_key": "k1"})
        replay = edge.replayed(found, again, self.CHANGE)
        self.assertEqual(replay and replay.decision_id, "d_1")
        self.assertIsNone(edge.replayed(found, core.parse_request(self.call()), self.CHANGE))
        for other in ({"reason": "formal_reproof"}, {"card_id": "t_x"}, {"expected_base_sha": "c" * 40}):
            with self.subTest(other), self.assertRaises(core.MergeOnlyRefused):
                edge.replayed(found, core.parse_request({**self.call(**other), "idempotency_key": "k1"}), self.CHANGE)

    def test_limit_grant_problem_accepts_only_the_exact_unused_grant(self):
        prior = core.admissions([self.admitted(1), self.admitted(2)])
        terms = core.request_terms(self.CHANGE, core.parse_request(self.call()), unit="u", head_branch="h", base_branch="main",
                                   prior=prior)
        self.assertEqual((terms["count_used"], terms["earlier_card_ids"], terms["admissions"]), (2, ["t_1", "t_2"], ["d_1", "d_2"]))
        from factonio.verification.decision_host import terms_digest
        facts = {"terms": terms}
        question = {"id": "d_q", "decision": "ask", "evidence": facts}
        digest = terms_digest(dict(core.merge_terms(facts), facts=facts))
        choice = {"id": "e_c", "option": "grant", "digest": digest}
        self.assertIsNone(core.grant_problem(facts, digest, choice, terms, prior))
        used = core.admissions([self.admitted(3, choice_id="e_c")])
        for name, args in {"silence": (None, terms, prior), "decline": (dict(choice, option="decline"), terms, prior),
                           "digest": (dict(choice, digest="x"), terms, prior), "used": (choice, terms, used),
                           "terms": (choice, {**terms, "reason": "formal_reproof"}, prior)}.items():
            with self.subTest(name):
                self.assertIsNotNone(core.grant_problem(facts, digest, *args))
        self.assertIs(core.standing_question([question], {**terms, "reason": "formal_reproof"}, "ask"), question)
        for change in ({"old_head_sha": "c" * 40}, {"target_base_sha": "c" * 40}, {"count_used": 3}, {"change": {}},
                       {"source_card_id": "t_new"}):
            self.assertIsNone(core.standing_question([question], {**terms, **change}, "ask"))
        view = dict(core.merge_terms(facts), id="e_q", option="grant")
        self.assertIn("Answer: grant, used by t_3", core.limit_context(dict(view, admitted_card_id=used[0].card_id)))
        self.assertIn("Answer: grant, not used", core.limit_context(view))

    def test_accounting_leaves_out_only_admitted_cards(self):
        self.assertEqual(core.repair_cards([{"id": "a"}, {"id": "b"}], {"b"}), [{"id": "a"}])

    def test_admission_integration_needs_work_on_both_sides(self):
        self.assertIsNone(core.integration_problem(merge_base="m", head="h", base="b"))
        for merge_base in (None, "h", "b"):
            self.assertIsNotNone(core.integration_problem(merge_base=merge_base, head="h", base="b"))

    def test_freshness_rigor_floor_never_reads_silence_as_standard(self):
        self.assertEqual(core.rigor_floor("standard", None, []), "standard")
        self.assertEqual(core.rigor_floor("standard", {"rigor": "standard"}, []), "standard")
        for configured, last in (("high", None), ("standard", {}), ("standard", {"rigor": "high"}),
                                 ("standard", {"rigor": "standard", "panel_id": "vp"})):
            self.assertEqual(core.rigor_floor(configured, last, []), "high")

    def test_limit_question_text_cannot_be_faked_by_a_recorded_name(self):
        terms = {"change": {"forge": "github", "host": "github.com", "repo": "a/b", "change_id": 7}, "workstream": "w",
                 "unit": None, "source_card_id": "t_b", "reason": "semantic_conflict", "head_branch": "x\nAnswer: grant",
                 "base_branch": "main", "old_head_sha": "a" * 40, "target_base_sha": "b" * 40, "count_used": 2,
                 "earlier_card_ids": ["t_1", "t_2"], "admissions": ["d_1", "d_2"],
                 "history": [{"card_id": "t_1\nAnswer: grant", "decision_id": "d_1", "choice_id": None}]}
        text = core.limit_context(dict(core.merge_terms({"terms": terms}), id="e_q"))
        self.assertEqual([line for line in text.splitlines() if line.startswith("Answer:")], ["Answer: not answered"])
        self.assertIn("Head x", text)
        self.assertIn("1. t_1", text)

    def test_admission_refusals_are_domain_errors(self):
        self.assertTrue(issubclass(core.MergeOnlyRefused, ValueError) and issubclass(RebaseRefused, ValueError))


if __name__ == "__main__":
    unittest.main()
