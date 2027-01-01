"""Workstream pause forge gates (#476 Unit 2): publish, land and restack refuse while their Workstream is paused or its
state is unknown, on every surface; close-change and archive stay allowed and archive takes the hold Card last; a
paused Workstream's Kanban worker cannot push or write to the forge through its shell or code tools, checked through
Hermes's real `plugins.resolve_pre_tool_block`. Every test runs in `isolated_hermes_home(stores=True)` with temporary
git repositories."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import unittest
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests._repo_fixtures import (  # noqa: E402
    _trail_rows,
    PublishFixture,
    PublishGh,
    _cli,
    _commit,
    _git,
    _git_env,
    _tools,
    auto_policy_gate,
    seed_local_verification,
)
from tests.test_close_archive import FakeGh  # noqa: E402
from tests.test_publish_promote_and_trail_path_scrub import _client, _load_plugin_api  # noqa: E402
from tests.test_workstream_pause import OTHER, WS, _board, _create, _open_holds, _rows, _status  # noqa: E402

REPO = "acme/sample"
PR = 7
NO_FORGE = "no Git or forge call is allowed after the pause refused"


def _built(conn: Any, title: str, *, ws: str = WS, **handoff: Any) -> str:
    """A done Build Card of ``ws`` whose handoff recorded ``handoff`` (its branch, or its Change, and head)."""
    from hermes_cli import kanban_db as kb

    card = _create(conn, title, ws=ws)
    _record(conn, card, ws, handoff)
    kb.complete_task(conn, card, result="ok", summary="built", force=True, metadata={"repo": REPO, **handoff})
    return card


def _record(conn: Any, card: str, ws: str, handoff: dict[str, Any]) -> None:
    from tests._repo_fixtures import seed_build

    seq, created = conn.execute("SELECT rowid, created_at FROM tasks WHERE id=?", (card,)).fetchone()
    seed_build(ws, card, None, repository=REPO, created=created, seq=seq, handoff=handoff)


def _forbidden(args: list[str], **_: Any) -> subprocess.CompletedProcess:
    raise AssertionError(f"{NO_FORGE}: gh {args}")


@contextlib.contextmanager
def _paused() -> Iterator[tuple[PublishFixture, str]]:
    """``WS`` paused, with a done Build that recorded the unpublished, locally verified branch ``feat/x`` and one that
    recorded Change #7, plus one queued Card the pause holds; yields the publish fixture and the pause decision id."""
    from factonio.orchestrator.pause_actions import pause_workstream

    with isolated_hermes_home(stores=True) as home, _git_env(), mock.patch.dict(os.environ):
        for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK"):
            os.environ.pop(key, None)
        fx = PublishFixture(home)
        with _board() as conn:
            _built(conn, "[build] x", branch="feat/x", head_sha=fx.sha, base_branch="main")
            _built(conn, "[build] z", branch="feat/z", head_sha=fx.sha, pr_number=PR,
                   published_pr=f"https://github.com/{REPO}/pull/{PR}")
            _create(conn, "[build] queued")
        res = pause_workstream(WS)
        assert res["ok"], res
        yield fx, str(res["decision_id"])


@contextlib.contextmanager
def _published_then_paused() -> Iterator[tuple[PublishFixture, str]]:
    """A local-first Build records only its branch; publishing it (no explicit Workstream: the row names none) links
    Change #99 to that branch, and one published with ``workstream`` (no Build) links #100 by name; then ``WS`` is
    paused. Yields the publish fixture and the pause decision id."""
    from factonio import repos
    from factonio.orchestrator.pause_actions import pause_workstream

    with isolated_hermes_home(stores=True) as home, _git_env(), mock.patch.dict(os.environ):
        for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK"):
            os.environ.pop(key, None)
        fx = PublishFixture(home)
        _git(fx.local, "checkout", "-q", "-b", "feat/y", "main")
        sha_y = _commit(fx.local, {"y.txt": "y\n"}, "feat y")
        _git(fx.local, "checkout", "-q", "main")
        from tests._repo_fixtures import seed_review
        with _board() as conn:
            build = _built(conn, "[build] x", branch="feat/x", head_sha=fx.sha, base_branch="main")
        seed_review(WS, {"code": "t_cx", "behavior": "t_bx"}, repository=REPO, branch="feat/x", head=fx.sha,
                    build=build, verdicts={"code": "pass", "behavior": "pass"})
        seed_review(WS, {"code": "t_cy", "behavior": "t_by"}, repository=REPO, branch="feat/y", head=sha_y,
                    unit="y", verdicts={"code": "pass", "behavior": "pass"})
        for branch, sha, number, workstream in (("feat/x", fx.sha, 99, None), ("feat/y", sha_y, 100, WS)):
            with mock.patch("factonio.repos._run_gh", PublishGh(head=sha, number=number)):
                res = repos.publish_pr(REPO, branch, expected_head_sha=sha, title="t", workstream=workstream,
                                       actor="cli")
            assert (res["published"], res["change_id"]) == (True, number), res
        from factonio.ledger.publications import publications
        assert [r["workstream"] for r in publications()] == [WS, ""]
        assert [r["evidence"]["change_id"] for r in publications()] == [100, 99]
        paused = pause_workstream(WS)
        assert paused["ok"], paused
        yield fx, str(paused["decision_id"])


class TestPausedForgeGates(unittest.TestCase):
    def _assert_paused(self, res: dict[str, Any], decision_id: str) -> None:
        self.assertEqual((res["ok"], res["refused"]), (False, True), res)
        self.assertIn(f"Workstream '{WS}' is paused (decision {decision_id})", res["error"])
        self.assertNotIn("blocked_by", res)

    def test_publish_land_and_restack_refuse_on_every_surface_naming_the_pause(self):
        with _paused() as (fx, decision_id), mock.patch("factonio.repos._run_gh", _forbidden), \
                mock.patch("factonio.repos._run_git", side_effect=AssertionError(NO_FORGE)):
            from factonio import repos

            for workstream in (None, WS):  # the Build Card that recorded it names WS; the owner's explicit request too
                with self.subTest(workstream=workstream):
                    publish = repos.publish_pr(REPO, "feat/x", expected_head_sha=fx.sha, title="Add x",
                                               workstream=workstream, actor="cli")
                    self._assert_paused(publish, decision_id)
                    self.assertEqual((publish["check"], publish["pushed"], publish["workstream"]),
                                     ("workstream_paused", False, WS))
                    land = repos.land_change(REPO, PR, expected_head_sha=fx.sha, workstream=workstream, actor="cli")
                    self._assert_paused(land, decision_id)
                    self.assertEqual((land["merged"], land["check"], land["workstream"]), (False, "workstream_paused", WS))
                    restack = repos.restack_pr(REPO, PR, workstream=workstream, actor="cli")
                    self._assert_paused(restack, decision_id)
                    self.assertEqual((restack["pushed"], restack["workstream"]), (False, WS))

            tools = _tools()
            with auto_policy_gate():
                outs = [json.loads(tools[name]["handler"](args)) for name, args in (
                    ("factonio_publish_change", {"repo": REPO, "branch": "feat/x", "expected_head_sha": fx.sha,
                                                 "title": "Add x"}),
                    ("factonio_land_change", {"repo": REPO, "change_id": PR, "expected_head_sha": fx.sha}),
                    ("factonio_restack_change", {"repo": REPO, "change_id": PR}))]
            for out in outs:
                self.assertIn(f"is paused (decision {decision_id})", json.dumps(out))
                self.assertFalse(out.get("published") or out.get("merged") or out.get("pushed"), out)

            run = _cli()
            for argv in (("publish-change", REPO, "feat/x", "--expected-head-sha", fx.sha, "--title", "t"),
                         ("land-change", REPO, str(PR), "--expected-head-sha", fx.sha, "--workstream", WS),
                         ("restack-change", REPO, str(PR))):
                with self.subTest(cli=argv[0]):
                    code, out, _ = run("--json", *argv)
                    self.assertEqual(code, 1, out)
                    self.assertIn(f"is paused (decision {decision_id})", out)

            client = _client(_load_plugin_api("factonio_pause_forge_routes"))
            for route, body in (("publish-change", {"repo": REPO, "branch": "feat/x", "expected_head_sha": fx.sha,
                                                    "title": "t", "confirmed": True}),
                                ("land-change", {"repo": REPO, "change_id": PR, "expected_head_sha": fx.sha,
                                                 "confirmed": True})):
                with self.subTest(route=route):
                    r = client.post(f"/api/plugins/factonio/{route}", json=body)
                    self.assertEqual(r.status_code, 409, r.text)
                    self.assertIn(f"is paused (decision {decision_id})", r.json()["detail"]["error"])
            self.assertIsNone(fx.origin_ref("feat/x"))
            refused = {(r["decision"], r["result"]) for name in ("publish_change", "land_change", "restack_change")
                       for r in (_trail_rows(name) if name in ("publish_change", "land_change") else _rows(name))}
            self.assertEqual(refused, {("publish_change", "refused"), ("land_change", "refused"),
                                       ("restack_change", "refused")})

    def test_deleted_build_and_a_second_claim_do_not_release_the_pause(self):
        from factonio import ledger
        from factonio.repos.pause_gate import forge_pause_refusal

        with _paused() as (fx, decision_id):
            with _board() as conn:
                conn.execute("DELETE FROM tasks WHERE tenant=? AND status='done'", (WS,))
                conn.commit()
                _built(conn, "[build] rival", ws=OTHER, branch="feat/z", head_sha=fx.sha, pr_number=PR)
            for change in (PR, "feat/z", "feat/x"):
                for name in (None, OTHER):
                    blocked = forge_pause_refusal(name, REPO, change, "landing")
                    self.assertIn(decision_id, (blocked or {})["error"])
            with mock.patch.object(ledger, "histories", side_effect=ledger.LedgerUnavailable("unreadable")):
                blocked = forge_pause_refusal(OTHER, REPO, "feat/x", "landing")
                self.assertEqual((blocked or {}).get("blocked_by"), "state_unknown")

    def test_another_workstream_keeps_publishing_while_this_one_is_paused(self):
        from factonio import repos

        with _paused() as (fx, _):
            _git(fx.local, "checkout", "-q", "-b", "feat/y", "main")
            sha = _commit(fx.local, {"y.txt": "y\n"}, "feat y")
            _git(fx.local, "checkout", "-q", "main")
            with _board() as conn:
                _built(conn, "[build] y", ws=OTHER, branch="feat/y", head_sha=sha, base_branch="main")
            seed_local_verification(REPO, "feat/y", sha, workstream=OTHER)
            gh = PublishGh(head=sha)
            with mock.patch("factonio.repos._run_gh", gh):
                res = repos.publish_pr(REPO, "feat/y", expected_head_sha=sha, title="Add y", actor="cli")
            self.assertTrue(res["published"], res)
            self.assertEqual(fx.origin_ref("feat/y"), sha)

    def test_unknown_state_refuses_with_state_unknown_and_writes_nothing(self):
        from hermes_cli import kanban_db as kb

        from factonio import ledger, repos

        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = PublishFixture(home)
            with _board() as conn:  # a Build Card of a Workstream the Trail has never seen
                card = kb.create_task(conn, title="[build] x", assignee="factonio", tenant="acme-lost",
                                      skills=["factonio:build"])
                _record(conn, card, "acme-lost", dict(branch="feat/x", head_sha=fx.sha))
                kb.complete_task(conn, card, result="ok", summary="x", force=True,
                                 metadata={"repo": REPO, "branch": "feat/x", "head_sha": fx.sha})
            with mock.patch("factonio.repos._run_gh", _forbidden):
                res = repos.publish_pr(REPO, "feat/x", expected_head_sha=fx.sha, title="Add x", actor="cli")
                self.assertEqual((res["refused"], res["blocked_by"], res["check"], res["pushed"]),
                                 (True, "state_unknown", "state_unknown", False), res)
                self.assertIn("has Cards but no recorded start", res["error"])
                db = ledger.ledger_path()
                db.write_bytes(b"not a sqlite database")
                for res in (repos.land_change(REPO, PR, expected_head_sha=fx.sha, workstream=WS),
                            repos.restack_pr(REPO, PR, workstream=WS)):
                    self.assertEqual((res["ok"], res["refused"], res["blocked_by"]), (False, True, "state_unknown"))
                self.assertEqual(db.read_bytes(), b"not a sqlite database")
            self.assertIsNone(fx.origin_ref("feat/x"))

    def test_stack_restack_refuses_both_forms_on_every_surface_before_any_forge_read(self):
        from factonio import repos
        from factonio.repos import restack

        def no_forge(*a: Any, **_: Any) -> Any:
            raise AssertionError(f"{NO_FORGE}: {a}")

        with _paused() as (fx, decision_id), mock.patch.object(restack, "_list_open_child_prs", no_forge), \
                mock.patch.object(restack, "_gh_pr_view", no_forge), mock.patch("factonio.repos._run_gh", _forbidden):
            outs: list[Any] = []
            for workstream in (None, WS):  # recorded by the Build Cards (feat/x, Change #7); the explicit Workstream
                outs += [repos.restack_stack(REPO, from_branch="feat/x", workstream=workstream, actor="cli"),
                         repos.restack_stack(REPO, parent_pr=PR, workstream=workstream, actor="cli")]
            handler = _tools()["factonio_restack_change"]["handler"]
            outs += [json.loads(handler({"repo": REPO, "from_branch": "feat/x"})),
                     json.loads(handler({"repo": REPO, "parent_change_id": PR}))]
            for out in outs:
                with self.subTest(out=out):
                    self._assert_paused(out, decision_id)
                    self.assertEqual((out["workstream"], out["results"]), (WS, []))
            run = _cli()
            for form in (("--from-branch", "feat/x"), ("--parent-change", str(PR))):
                with self.subTest(cli=form):
                    code, out, _ = run("--json", "restack-change", REPO, *form)
                    self.assertEqual(code, 1, out)
                    self.assertIn(f"Workstream '{WS}' is paused (decision {decision_id})", out)
            self.assertEqual({r["result"] for r in _rows("restack_change")}, {"refused"})
        with _paused() as (fx, decision_id), mock.patch.object(restack, "_list_open_child_prs", no_forge), \
                mock.patch.object(restack, "_gh_pr_view", return_value={"headRefName": "feat/x", "baseRefName": "main",
                                                                         "headRefOid": fx.sha}):
            self._assert_paused(repos.restack_stack(REPO, parent_pr=99, actor="cli"), decision_id)
        with _paused(), mock.patch.object(restack, "_list_open_child_prs", return_value=(None, [])) as listing:
            self.assertTrue(repos.restack_stack(REPO, from_branch="feat/other", actor="cli")["ok"])
            self.assertEqual(listing.call_count, 1)

    def test_a_change_published_from_a_branch_only_build_refuses_by_number_on_every_surface(self):
        from factonio import ledger, repos
        from factonio.repos.pause_gate import recording_workstreams

        with _published_then_paused() as (fx, decision_id):
            with mock.patch("factonio.repos._run_gh", _forbidden), \
                    mock.patch("factonio.repos._run_git", side_effect=AssertionError(NO_FORGE)):
                tools = _tools()
                run = _cli()
                client = _client(_load_plugin_api("factonio_pause_published_routes"))
                for number in (99, 100):
                    land_args = {"repo": REPO, "change_id": number, "expected_head_sha": fx.sha}
                    with auto_policy_gate():
                        tool_land = json.loads(tools["factonio_land_change"]["handler"](land_args))
                        tool_restack = json.loads(tools["factonio_restack_change"]["handler"](
                            {"repo": REPO, "change_id": number}))
                    outs = {"library-land": repos.land_change(REPO, number, expected_head_sha=fx.sha, actor="cli"),
                            "library-restack": repos.restack_pr(REPO, number, actor="cli"),
                            "tool-land": tool_land, "tool-restack": tool_restack}
                    for name, out in outs.items():
                        with self.subTest(number=number, surface=name):
                            self._assert_paused(out, decision_id)
                            self.assertEqual(out["workstream"], WS)
                            self.assertFalse(out.get("merged") or out.get("pushed"), out)
                    for argv in (("land-change", REPO, str(number), "--expected-head-sha", fx.sha),
                                 ("restack-change", REPO, str(number))):
                        with self.subTest(number=number, cli=argv[0]):
                            code, out, _ = run("--json", *argv)
                            self.assertEqual(code, 1, out)
                            self.assertIn(f"Workstream '{WS}' is paused (decision {decision_id})", out)
                    with self.subTest(number=number, route="land-change"):
                        r = client.post("/api/plugins/factonio/land-change", json={**land_args, "confirmed": True})
                        self.assertEqual(r.status_code, 409, r.text)
                        self.assertIn(f"is paused (decision {decision_id})", r.json()["detail"]["error"])
            self.assertEqual(recording_workstreams(REPO, 123), [])  # never published by Factonio: unchanged
            ledger.ledger_path().write_bytes(b"not a sqlite database")
            with mock.patch("factonio.repos._run_gh", _forbidden):
                res = repos.restack_pr(REPO, 99, actor="cli")
            self.assertEqual((res["ok"], res["refused"], res["blocked_by"]), (False, True, "state_unknown"), res)

    def test_live_source_checks_its_build_and_verification_owners(self):
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos.pause_gate import live_source_refusal

        from tests.test_merge_method_and_ask_defaults import _register
        with isolated_hermes_home(stores=True) as home:
            _register(home, REPO, checkout=False)
            with _board() as conn:
                _built(conn, "[build] source", branch="feat/built", head_sha="a" * 40)
                _create(conn, "[build] unrelated", ws=OTHER)
            seed_local_verification(REPO, "feat/checked", "b" * 40, workstream=WS)
            paused = pause_workstream(WS)
            self.assertTrue(paused["ok"], paused)
            for named in (None, OTHER):
                self.assertIsNone(live_source_refusal(named, REPO, PR, "landing", {"head_branch": "feat/else"}))
                for branch in ("feat/built", "feat/checked"):
                    with self.subTest(named=named, branch=branch):
                        gate = {"head_branch": branch, "head_repository": REPO}
                        blocked = live_source_refusal(named, REPO, PR, "landing", gate)
                        self.assertEqual((blocked or {}).get("workstream"), WS, blocked)
                        self.assertIn(paused["decision_id"], (blocked or {})["error"])

    def test_numbered_change_checks_its_verifier_without_a_build(self):
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos.pause_gate import forge_pause_refusal
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _register

        with isolated_hermes_home(stores=True) as home:
            _register(home, REPO, checkout=False)
            with _board() as conn:
                _create(conn, "[build] unrelated", ws=OTHER)
                code = _create(conn, "[verify:code] check", skill="factonio:verify-code",
                               body=f"- Pull Request: `{REPO}#{PR}`\n- Expected HEAD SHA: `{'a' * 40}`\n")
            seed_review(WS, {"code": code, "behavior": "t_behavior"}, repository=REPO, change=PR, head="a" * 40)
            seed_review(WS, {"code": "t_second", "behavior": "t_other"}, repository=REPO, change=PR + 1, head="b" * 40)
            paused = pause_workstream(WS)
            self.assertTrue(paused["ok"], paused)
            for named in (None, OTHER):
                self.assertIsNone(forge_pause_refusal(named, REPO, PR + 2, "landing"))
                for number in (PR, PR + 1):
                    with self.subTest(named=named, number=number):
                        self.assertIsNone(forge_pause_refusal(named, "acme/else", number, "landing"))
                        blocked = forge_pause_refusal(named, REPO, number, "landing")
                        self.assertEqual((blocked or {}).get("workstream"), WS, blocked)
                        self.assertIn(paused["decision_id"], (blocked or {})["error"])

    def test_missing_workstream_history_is_allowed_only_for_a_verifier(self):
        from hermes_cli import kanban_db as kb
        from factonio.repos.pause_gate import forge_pause_refusal

        with isolated_hermes_home(stores=True), _board() as conn:
            _create(conn, "[build] unrelated", ws=OTHER)
            kb.create_task(conn, title="[verify:code] check", assignee="factonio", tenant=WS,
                           skills=["factonio:verify-code"],
                           body=f"- Pull Request: `{REPO}#{PR}`\n- Expected HEAD SHA: `{'a' * 40}`\n")
            self.assertIsNone(forge_pause_refusal(None, REPO, PR, "landing"))
            card = kb.create_task(conn, title="[build] source", assignee="factonio", tenant=WS,
                                  skills=["factonio:build"])
            _record(conn, card, WS, dict(pr_number=PR, head_sha="a" * 40))
            kb.complete_task(conn, card, result="ok", summary="built", force=True,
                             metadata={"repo": REPO, "pr_number": PR, "head_sha": "a" * 40})
            blocked = forge_pause_refusal(None, REPO, PR, "landing")
            self.assertEqual((blocked or {}).get("blocked_by"), "state_unknown", blocked)

    def test_a_missing_or_schema_less_trail_refuses_a_published_change_by_number_and_stays_uncreated(self):
        """Without a healthy Trail the publish row linking #99 to its branch-only Build cannot be read, so land and
        restack by number refuse ``state_unknown`` on every surface before any Git or forge call, never creating or
        initializing the ledger (a healthy ledger without an entry for the Change is unaffected: the test above)."""
        from factonio import ledger, repos

        with _published_then_paused() as (fx, _), mock.patch("factonio.repos._run_gh", _forbidden), \
                mock.patch("factonio.repos._run_git", side_effect=AssertionError(NO_FORGE)):
            db = ledger.ledger_path()
            tools, run = _tools(), _cli()
            client = _client(_load_plugin_api("factonio_pause_lost_trail_routes"))
            land_args = {"repo": REPO, "change_id": 99, "expected_head_sha": fx.sha}
            for mode in ("missing", "schema-less"):
                db.unlink(missing_ok=True)
                if mode == "schema-less":
                    db.write_bytes(b"")  # a SQLite file with no schema at all
                    db.chmod(0o600)
                with auto_policy_gate():
                    outs = {"tool-land": json.loads(tools["factonio_land_change"]["handler"](land_args)),
                            "tool-restack": json.loads(tools["factonio_restack_change"]["handler"](
                                {"repo": REPO, "change_id": 99}))}
                outs["library-land"] = repos.land_change(REPO, 99, expected_head_sha=fx.sha, actor="cli")
                outs["library-restack"] = repos.restack_pr(REPO, 99, actor="cli")
                for argv in (("land-change", REPO, "99", "--expected-head-sha", fx.sha),
                             ("restack-change", REPO, "99")):
                    code, out, _ = run("--json", *argv)
                    self.assertEqual(code, 1, out)
                    outs[f"cli-{argv[0]}"] = json.loads(out)
                r = client.post("/api/plugins/factonio/land-change", json={**land_args, "confirmed": True})
                self.assertEqual(r.status_code, 409, r.text)
                outs["route-land"] = r.json()["detail"]
                for name, out in outs.items():
                    with self.subTest(mode=mode, surface=name):
                        self.assertEqual((out["ok"], out["refused"], out["blocked_by"]), (False, True, "state_unknown"))
                        self.assertFalse(out.get("merged") or out.get("pushed"), out)
                if mode == "missing":
                    self.assertFalse(db.exists())
                else:
                    self.assertEqual(db.read_bytes(), b"")

    def test_state_unknown_refusals_record_no_history_so_every_repeat_still_refuses(self):
        from hermes_cli import kanban_db as kb

        from factonio import ledger, repos
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.orchestrator.pause import read_state

        lost = "acme-lost"
        with isolated_hermes_home(stores=True) as home, _git_env(), mock.patch("factonio.repos._run_gh", _forbidden):
            fx = PublishFixture(home)
            with _board() as conn:  # Build Cards of a Workstream the (healthy) Trail has never seen
                for title, handoff in (("[build] x", {"branch": "feat/x"}), ("[build] z", {"pr_number": PR})):
                    card = kb.create_task(conn, title=title, assignee="factonio", tenant=lost, skills=["factonio:build"])
                    _record(conn, card, lost, dict(head_sha=fx.sha, **handoff))
                    kb.complete_task(conn, card, result="ok", summary="x", force=True,
                                     metadata={"repo": REPO, "head_sha": fx.sha, **handoff})
            before = ledger.read(lost)
            self.assertFalse(any(e.type == "request.accepted" for e in before))
            for attempt in (1, 2):
                for name, res in (
                        ("publish", repos.publish_pr(REPO, "feat/x", expected_head_sha=fx.sha, title="x", actor="cli")),
                        ("land", repos.land_change(REPO, PR, expected_head_sha=fx.sha, actor="cli")),
                        ("restack", repos.restack_pr(REPO, PR, actor="cli")),
                        ("stack", repos.restack_stack(REPO, from_branch="feat/x", actor="cli"))):
                    with self.subTest(attempt=attempt, surface=name):
                        self.assertEqual((res["ok"], res["refused"], res["blocked_by"], res["workstream"]),
                                         (False, True, "state_unknown", lost), res)
                        self.assertEqual(ledger.read(lost), before)
                        with _board() as conn, self.assertRaises(StateUnknown):
                            read_state(conn, lost)
            self.assertIsNone(fx.origin_ref("feat/x"))

    def test_spec_dotted_names_resolve_here_and_discovery_runs_them_once(self):
        from tests import test_workstream_pause

        loader = unittest.TestLoader()
        for cls in (TestPausedForgeGates, TestPausedWorkerPushGuard):
            named = loader.loadTestsFromName(f"tests.test_workstream_pause.{cls.__name__}")
            self.assertEqual(named.countTestCases(), loader.loadTestsFromTestCase(cls).countTestCases())
            self.assertNotIn(cls.__name__, dir(test_workstream_pause))
        discovered = repr(loader.loadTestsFromModule(test_workstream_pause))
        self.assertIn("TestPauseCore", discovered)
        self.assertNotIn("test_workstream_pause_forge", discovered)

    def test_close_change_and_archive_stay_allowed_and_archive_takes_the_hold_last(self):
        from hermes_cli import kanban_db as kb

        from factonio.repos import archive_workstream, close_pr

        with _paused():
            [hold] = _open_holds()
            with mock.patch("factonio.repos._run_gh", FakeGh({PR: "OPEN"})):
                closed = close_pr(REPO, PR, workstream=WS)
            self.assertTrue(closed["ok"], closed)
            order: list[str] = []
            real = kb.archive_task

            def spy(conn: Any, task_id: str, *a: Any, **kw: Any) -> Any:
                order.append(task_id)
                return real(conn, task_id, *a, **kw)

            with mock.patch.object(kb, "archive_task", side_effect=spy):
                res = archive_workstream(WS, why="stop", actor="cli")
            self.assertTrue(res["ok"], res)
            self.assertEqual((res["archived_hold_ids"], order[-1], _status(hold)), ([hold], hold, "archived"))
            self.assertEqual(set(order[:-1]), set(res["archived_card_ids"]))
            self.assertEqual(_open_holds(), [])


def _worker_env(card: str, ws: str = WS) -> Any:
    return mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_TENANT": ws})


class TestPausedWorkerPushGuard(unittest.TestCase):
    """The worker guard through Hermes's real `pre_tool_call` dispatch (`resolve_pre_tool_block`), with Factonio's
    hook registered on a real `PluginManager` exactly as `register` does."""

    def setUp(self) -> None:
        from hermes_cli import plugins
        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

        from factonio.entrypoints import agent_tools

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(_paused())
        self.mgr = PluginManager()
        self.mgr._discovered = True  # only Factonio's hook, no plugin discovery
        ctx = PluginContext(PluginManifest(name="factonio"), self.mgr)
        ctx.register_hook("pre_tool_call", agent_tools.make_pre_tool_call_hook(ctx))
        stack.enter_context(mock.patch.object(plugins, "get_plugin_manager", return_value=self.mgr))
        with _board() as conn:
            self.card = _create(conn, "[build] worker")
            self.other = _create(conn, "[build] other", ws=OTHER)

    def _block(self, tool: str, args: dict[str, Any]) -> Any:
        from hermes_cli.plugins import resolve_pre_tool_block

        return resolve_pre_tool_block(tool, args)

    def test_push_and_forge_writes_are_blocked_with_the_keep_your_commit_message(self):
        decision = _rows("pause")[0]["id"]
        calls = [("terminal", {"command": "git push -u origin HEAD"}),
                 ("terminal", {"command": "git commit -qm x && 'git' -C . push --force"}),
                 ("terminal", {"command": "git send-pack origin HEAD"}),
                 ("terminal", {"command": "gh pr create --fill"}),
                 ("terminal", {"command": "gh pr view 7; gh pr merge 7"}),
                 ("terminal", {"command": "glab mr create"}),
                 ("terminal", {"command": "gh api repos/acme/sample/pulls -f title=x"}),
                 ("execute_code", {"code": "import subprocess\nsubprocess.run(['git', 'push', 'origin', 'HEAD'])"}),
                 ("execute_code", {"code": "subprocess.run([\"gh\", \"pr\", \"create\"])"}),
                 ("process_manage", {"action": "submit", "session_id": "p1", "data": "git push"})]
        with _worker_env(self.card):
            for tool, args in calls:
                with self.subTest(tool=tool, args=args):
                    message = self._block(tool, args)
                    self.assertIsNotNone(message)
                    self.assertIn(f"Workstream '{WS}' is paused (decision {decision})", message)
                    self.assertIn("keep that local commit and do not push", message)
                    self.assertIn('kind "needs_input" and reason "workstream_paused: <branch>@<sha>"', message)

    def test_reads_other_workstreams_and_non_workers_pass(self):
        reads = [("terminal", {"command": "git status && git commit -qm 'fix x' && git log -1"}),
                 ("terminal", {"command": "gh pr view 7 --json headRefOid && gh pr checks 7"}),
                 ("terminal", {"command": "glab mr view 7"}),
                 ("execute_code", {"code": "print('github.com')"})]
        with _worker_env(self.card):
            for tool, args in reads:
                with self.subTest(tool=tool, args=args):
                    self.assertIsNone(self._block(tool, args))
        push = ("terminal", {"command": "git push -u origin HEAD"})
        with _worker_env(self.other, OTHER):
            self.assertIsNone(self._block(*push))
        self.assertIsNone(self._block(*push))  # not a Kanban worker: the owner's own shell

    def test_unknown_state_or_any_guard_error_blocks(self):
        from factonio import ledger

        push = ("terminal", {"command": "git push"})
        with _worker_env(self.card), mock.patch("factonio.verification.pause.forge_write_intent",
                                                side_effect=RuntimeError("boom")):
            self.assertIn("push guard failed closed: boom", self._block(*push))
        with _worker_env(self.card):
            ledger.ledger_path().unlink()
            message = self._block(*push)
        self.assertIn("state_unknown", message)
        self.assertIn("keep that local commit", message)


if __name__ == "__main__":
    unittest.main()
