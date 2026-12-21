"""An owner can accept an inconclusive local round before opening a GitHub PR."""

import json
import unittest
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import (
    PublishFixture, PublishGh, _cli, _complete, _git_env, _trail_rows, known_workstream,
)


class TestBranchCountersignPublish(unittest.TestCase):
    def test_github_inconclusive_behavior_then_publish(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = PublishFixture(home, verified_base=None)
            repo, branch = "acme/sample", "feat/x"
            known_workstream("t-pub")
            body = f"- Repository: `{repo}`\n- Local branch target: `{branch}` (base=`main`, head=`{fx.sha}`)\n"
            with connect_closing() as conn:
                code, behavior = [
                    kb.create_task(conn, title=f"[verify:{kind}] {repo}@{branch}", body=body,
                                   assignee="factonio", tenant="t-pub", skills=[f"factonio:verify-{kind}"])
                    for kind in ("code", "behavior")
                ]
            _complete(code, "pass")
            _complete(behavior, "inconclusive")
            cli = _cli()
            rc, out, err = cli("list", "--json")
            self.assertEqual(rc, 0, out + err)
            entry = json.loads(out)["repos"]["acme-sample"]
            self.assertEqual((entry.get("forge", "github"), entry["publish_policy"]), ("github", "ask"))
            target = (repo, branch, "--expected-head-sha", fx.sha, "--json")
            publish = ("publish-change", *target, "--title", "Review feature", "--workstream", "t-pub")
            gh = PublishGh(head=fx.sha)
            with mock.patch("factonio.repos._run_gh", gh):
                rc, out, err = cli(*publish)
                self.assertEqual(rc, 1, out + err)
                refusal = json.loads(out)
                self.assertEqual((refusal["check"], refusal["verification"]["consensus"]),
                                 ("local_verification", "inconclusive"))
                self.assertIn(behavior, refusal["error"])
                self.assertIsNone(fx.origin_ref(branch))
                self.assertEqual(gh.calls, [])

                rc, out, err = cli("countersign", *target, "--card", behavior, "--confirm",
                                   "--why", "Owner reviewed the inconclusive behavior check")
                self.assertEqual(rc, 0, out + err)
                decision = json.loads(out)["countersign"]
                row, = _trail_rows("countersign_rejection", workstream="t-pub")
                self.assertEqual((row["id"], row["result"]), (decision["id"], "countersigned"))
                ev = row["evidence"]
                self.assertEqual((ev["repo"], ev["forge"], ev["change_id"], ev["head_sha"], ev["base_branch"],
                                  ev["verify_card_ids"]), (repo, "github", branch, fx.sha, "main", [behavior]))
                self.assertIsNone(fx.origin_ref(branch))
                self.assertEqual(gh.calls, [])

                rc, out, err = cli(*publish)
                self.assertEqual(rc, 0, out + err)
                result = json.loads(out)
                self.assertEqual((result["published"], result["change_id"]), (True, gh.number))
                self.assertEqual(fx.origin_ref(branch), fx.sha)
                self.assertEqual([call[:2] for call in gh.calls], [["pr", "create"], ["pr", "view"]])


_WHY = ("--why", "Owner reviewed the failing check", "--confirm")


class _BranchCase(unittest.TestCase):
    """A registered GitHub `acme/sample` with an unpublished `feat/x`, a fake `gh` and the in-process CLI."""

    def setUp(self) -> None:
        import contextlib

        from tests.test_trail import _no_worker_env

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        stack.enter_context(_git_env())
        stack.enter_context(_no_worker_env())
        self.fx = PublishFixture(self.home, verified_base=None)
        known_workstream("t-pub")
        self.gh = PublishGh(head=self.fx.sha)
        stack.enter_context(mock.patch("factonio.repos._run_gh", self.gh))
        self.cli = _cli()
        self.repo = "acme/sample"

    def card(self, kind: str, verdict: str | None, *, sha: str = "", base: str = "main",
             created_at: int | None = None, **meta: object) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        body = f"- Repository: `{self.repo}`\n- Local branch target: `feat/x` (base=`{base}`, head=`{sha or self.fx.sha}`)\n"
        with connect_closing() as conn:
            card = kb.create_task(conn, title=f"[verify:{kind}] {self.repo}@feat/x", body=body, assignee="factonio",
                                  tenant="t-pub", skills=[f"factonio:verify-{kind}"])
            if created_at is not None:
                conn.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (created_at, card))
                conn.commit()
        _complete(card, verdict, **meta)
        return card

    def run_json(self, *argv: str) -> tuple[int, dict]:
        rc, out, err = self.cli(*argv, "--json")
        try:
            return rc, json.loads(out)
        except ValueError:
            return rc, {"_raw": out + err}

    def countersign(self, *args: str, branch: str = "feat/x", sha: str = "") -> tuple[int, dict]:
        return self.run_json("countersign", self.repo, branch, "--expected-head-sha", sha or self.fx.sha, *args)

    def publish(self, *args: str, sha: str = "") -> tuple[int, dict]:
        return self.run_json("publish-change", self.repo, "feat/x", "--expected-head-sha", sha or self.fx.sha,
                             "--title", "Review feature", "--workstream", "t-pub", *args)

    def assert_unpublished(self) -> None:
        self.assertIsNone(self.fx.origin_ref("feat/x"))
        self.assertEqual(self.gh.calls, [])

    def assert_local_verification_refused(self, *args: str) -> dict:
        """`publish` refuses at local verification, with no push and no forge call; returns the refusal."""
        rc, refused = self.publish(*args)
        self.assertEqual((rc, refused.get("check")), (1, "local_verification"), refused)
        self.assertNotIn("countersign_decision_id", refused)
        self.assert_unpublished()
        return refused

    def rows(self) -> list[dict]:
        return _trail_rows("countersign_rejection")

    def signed(self, *args: str) -> dict:
        """`countersign` with ``args`` succeeds; returns the new or covering decision."""
        rc, res = self.countersign(*args, *_WHY)
        self.assertEqual(rc, 0, res)
        return res["countersign"]

    def sign_refused(self, fragment: str, *args: str) -> dict:
        """`countersign` with ``args`` refuses naming ``fragment`` and records no decision."""
        before = len(self.rows())
        rc, res = self.countersign(*args, *_WHY)
        self.assertEqual(rc, 1, res)
        self.assertIn(fragment, res["error"])
        self.assertEqual(len(self.rows()), before)
        return res

    def assert_published(self, decision_id: str, *args: str) -> dict:
        """`publish` pushes the exact head under the countersign ``decision_id``; returns the result."""
        rc, published = self.publish(*args)
        self.assertEqual((rc, published.get("published"), published.get("countersign_decision_id")),
                         (0, True, decision_id), published)
        self.assertEqual(self.fx.origin_ref("feat/x"), self.fx.sha)
        return published


class TestBranchCountersignGates(_BranchCase):
    def test_exact_failing_set_repeat_and_revoke(self):
        code, behavior = self.card("code", "pass"), self.card("behavior", "reject")
        self.sign_refused(f"failing set is verify_card_ids ['{behavior}']", "--card", code)
        rc, out, err = self.cli("countersign", self.repo, "feat/x", "--expected-head-sha", self.fx.sha,
                                "--card", behavior, "--confirm", "--json")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("--why", out + err)
        self.assertEqual(self.rows(), [])
        first = self.signed("--card", behavior)
        ev = first["evidence"]
        self.assertEqual((ev["repo"], ev["forge"], ev["change_id"], ev["base_branch"], ev["head_sha"],
                          ev["verify_card_ids"], ev["verdicts"]),
                         (self.repo, "github", "feat/x", "main", self.fx.sha, [behavior], {behavior: "reject"}))
        rc, again = self.countersign("--card", behavior, *_WHY)
        self.assertEqual((rc, again.get("already_countersigned"), again["countersign"]["id"]), (0, True, first["id"]))
        self.assert_unpublished()
        rc, gone = self.run_json("countersign", self.repo, "feat/x", "--revoke", first["id"], *_WHY)
        self.assertEqual((rc, gone["revoked"]["supersedes_id"]), (0, first["id"]), gone)
        refused = self.assert_local_verification_refused()
        published = self.assert_published(self.signed("--card", behavior)["id"])
        self.assertEqual(published["verification"]["consensus"], refused["verification"]["consensus"])

    def test_drift_base_missing_branch_and_uncovered_failure_refuse_before_push(self):
        from tests._repo_fixtures import _commit, _git

        behavior = self.card("behavior", "inconclusive")
        self.card("code", "pass")
        rc, res = self.countersign("--card", behavior, *_WHY)
        self.assertEqual(rc, 0, res)
        _git(self.fx.local, "checkout", "-q", "feat/x")
        moved = _commit(self.fx.local, {"y.txt": "y\n"}, "moved")
        _git(self.fx.local, "checkout", "-q", "main")
        rc, drift = self.publish()
        self.assertEqual((rc, drift["check"], drift["head_sha"]), (1, "head_drift", moved), drift)
        rc, res = self.countersign("--card", behavior, *_WHY)
        self.assertEqual(rc, 1, res)
        self.assertIn(moved, res["error"])
        _git(self.fx.local, "branch", "-f", "feat/x", self.fx.sha)
        _git(self.fx.local, "branch", "release", self.fx.base_sha)
        _git(self.fx.local, "push", "-q", "origin", "release")
        self.assert_local_verification_refused("--base", "release")
        rc, res = self.countersign("--card", behavior, *_WHY, branch="feat/none")
        self.assertEqual(rc, 1, res)
        later = self.card("code", "reject")
        self.assertIn(later, self.assert_local_verification_refused()["error"])
        self.assertEqual(len(self.rows()), 1)
        self.assert_unpublished()

    def test_a_non_default_verified_base_binds_the_decision(self):
        from tests._repo_fixtures import _git

        _git(self.fx.local, "branch", "release", self.fx.base_sha)
        _git(self.fx.local, "push", "-q", "origin", "release")
        self.gh.base = "release"
        behavior = self.card("behavior", "reject", base="release")
        self.card("code", "pass", base="release")
        decision = self.signed("--card", behavior)
        self.assertEqual(decision["evidence"]["base_branch"], "release")
        self.assert_local_verification_refused()
        self.assert_published(decision["id"], "--base", "release")

    def test_mechanical_hold_is_never_covered(self):
        from tests._mechanical_verify import _ci
        from tests.test_countersign import TestCountersignLandFlow

        def receipt(failing: bool) -> None:
            TestCountersignLandFlow._receipt_row(
                failing=failing, workstream="t-pub", repo_slug="acme-sample", target_mode="local", pr_number=None,
                branch="feat/x", repo=self.repo, head_sha=self.fx.sha, base_ref="refs/heads/main",
                ci_gate=_ci(mode="local"))

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        receipt(False)
        decision = self.signed("--card", behavior)
        receipt(True)
        self.assert_local_verification_refused()
        receipt(False)
        self.assert_published(decision["id"])

    def test_unreadable_or_mismatched_decisions_fail_closed(self):
        from factonio.repos import publish_verify

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        decision = self.signed("--card", behavior)
        real = publish_verify.find_countersigns
        rows = real(self.repo, "feat/x")
        for name, found in (("unreadable", None), ("other forge", [{**rows[0], "evidence": {
                **rows[0]["evidence"], "forge": "gitlab"}}]), ("other base", [{**rows[0], "evidence": {
                **rows[0]["evidence"], "base_branch": "release"}}])):
            with self.subTest(name), mock.patch.object(publish_verify, "find_countersigns", return_value=found):
                self.assert_local_verification_refused()
        with mock.patch.object(publish_verify, "find_countersigns", return_value=rows):
            self.assert_published(decision["id"])

    def test_acceptance_is_not_publish_consent_or_specialist_approval(self):
        from factonio import repos
        from tests._repo_fixtures import _set_repo_field
        from tests.test_land_gate_wiring import POLICY

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        rc, res = self.countersign("--card", behavior, *_WHY)
        self.assertEqual(rc, 0, res)
        kw = {"expected_head_sha": self.fx.sha, "title": "T", "body": "b", "workstream": "t-pub"}
        ask = repos.publish_pr(self.repo, "feat/x", publish_policy="ask", **kw)
        self.assertEqual((ask["published"], ask["check"]), (False, "publish_policy"), ask)
        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        rc, blocked = self.publish()
        self.assertEqual((rc, blocked["check"]), (1, "specialist_review"), blocked)
        self.assert_unpublished()

    def test_workers_cannot_sign_revoke_or_publish(self):
        import os

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
            for rc, res in (self.countersign("--card", behavior, *_WHY),
                            self.run_json("countersign", self.repo, "feat/x", "--revoke", "d_x", *_WHY),
                            self.publish()):
                self.assertEqual(rc, 1, res)
                self.assertIn("owner", json.dumps(res).lower())
        self.assertEqual(self.rows(), [])
        self.assertEqual(_trail_rows("publish_change"), [])
        self.assert_unpublished()

    def test_help_and_numbered_targets(self):
        from factonio.repos.countersign import _change_target

        rc, out, _ = self.cli("countersign", "--help")
        self.assertEqual(rc, 0)
        self.assertIn("unpublished branch on GitHub / GitLab", " ".join(out.split()))
        self.assertEqual(_change_target("21", "github"), (21, {"pr_number": 21}))
        self.assertEqual(_change_target(21, "gitlab"), (21, {"pr_number": 21}))
        self.assertEqual(_change_target("feat/x", "github"), ("feat/x", {"branch": "feat/x"}))
        self.assertEqual(_change_target("21", "local"), ("21", {"branch": "21"}))
        for bad in ("021", "0", "feat//x", "HEAD", " feat/x", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _change_target(bad, "github")


def _rejected_panel(repo: str, sha: str, *, unfinished: bool = False) -> str:
    """A spawned two-vendor local panel round of ``repo@feat/x`` at ``sha`` whose second Behavior lane rejects (and,
    when ``unfinished``, whose first Behavior lane is done without a verdict)."""
    from factonio.harness import bootstrap_verify_harness
    from factonio.orchestrator import spawn_verification_pair
    from tests._env import write_spec
    from tests._repo_fixtures import TWO_VENDORS

    write_spec("t-pub")
    bootstrap_verify_harness(repo)
    panel = spawn_verification_pair(repo, "t-pub", branch="feat/x", head_sha=sha, rigor="high",
                                    panel_models=TWO_VENDORS)["panel"]
    for i, lane in enumerate(panel["lanes"]):
        _complete(lane["verify_code_task_id"], "pass")
        _complete(lane["verify_behavior_task_id"], "reject" if i else None if unfinished else "pass")
    return str(panel["panel_id"])


class TestGitLabBranchCountersign(unittest.TestCase):
    def test_gitlab_rejected_panel_opens_its_mr_at_the_accepted_head(self):
        from types import SimpleNamespace

        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.repos import add_repo, countersign_change, publish_pr
        from tests._repo_fixtures import _commit, _git
        from tests.test_local_and_ghes_repos import _local_git
        from tests.test_trail import _no_worker_env

        with isolated_hermes_home(stores=True) as home, _git_env(), _no_worker_env():
            remote = home / "remote.git"
            _git(home, "init", "--bare", "-q", "-b", "main", str(remote))
            checkout = _local_git(home, "gl", branch="main", origin="https://gitlab.com/grp/sub/app.git")
            _git(checkout, "remote", "add", "pushme", str(remote))
            _git(checkout, "push", "-q", "pushme", "main")
            _git(checkout, "checkout", "-q", "-b", "feat/x")
            sha = _commit(checkout, {"x.txt": "x\n"}, "feat")
            _git(checkout, "checkout", "-q", "main")
            add_repo("https://gitlab.com/grp/sub/app", local_path=str(checkout), clone=False, inspect_remote=False,
                     default_branch="main")
            known_workstream("t-pub")
            panel = _rejected_panel("grp/sub/app", sha)
            kw = {"expected_head_sha": sha, "title": "T", "body": "B\n", "remote": "pushme", "workstream": "t-pub"}
            summary = SimpleNamespace(change_id=4, url="https://gitlab.com/grp/sub/app/-/merge_requests/4",
                                      draft=False, head_sha=sha, base_branch="main")
            with mock.patch.object(GitLabForgeAdapter, "create_change", return_value=summary) as create:
                refused = publish_pr("grp-sub-app", "feat/x", **kw)
                self.assertEqual((refused["check"], refused["pushed"]), ("local_verification", False), refused)
                create.assert_not_called()
                row = countersign_change("grp-sub-app", "feat/x", expected_head_sha=sha, panel_id=panel,
                                         why="owner accepts", actor="cli")["countersign"]
                ev = row["evidence"]
                self.assertEqual((ev["forge"], ev["change_id"], ev["panel_id"], ev["panel_consensus"]),
                                 ("gitlab", "feat/x", panel, "reject"))
                pub = publish_pr("grp-sub-app", "feat/x", **kw)
            self.assertEqual((pub["published"], pub["change_id"], pub["countersign_decision_id"]),
                             (True, 4, row["id"]), pub)
            self.assertEqual(pub["verification"]["consensus"], "reject", "the panel is never treated as passed")
            create.assert_called_once()
            self.assertEqual(_git(remote, "rev-parse", "refs/heads/feat/x"), sha)
            published, = [r for r in _trail_rows("publish_change") if r["result"] == "published"]
            self.assertEqual(published["evidence"]["countersign_decision_id"], row["id"])


class TestBranchCountersignCoverage(_BranchCase):
    """A branch decision covers exactly the current failing set of its exact registration, branch, base and head."""

    def test_a_panel_acceptance_never_clears_a_standard_failure_it_does_not_name(self):
        panel = _rejected_panel(self.repo, self.fx.sha)
        extra = self.card("code", "reject")
        self.sign_refused(f"failing set is verify_card_ids ['{extra}'], panel_id '{panel}'", "--panel", panel)
        self.assertEqual(self.rows(), [])
        self.assert_local_verification_refused()
        decision = self.signed("--panel", panel, "--card", extra)
        ev = decision["evidence"]
        self.assertEqual((ev["verify_card_ids"], ev["verdicts"], ev["panel_id"], ev["panel_consensus"]),
                         ([extra], {extra: "reject"}, panel, "reject"))
        self.assert_published(decision["id"])

    def test_a_standard_failure_recorded_after_a_panel_acceptance_blocks_publication(self):
        panel = _rejected_panel(self.repo, self.fx.sha)
        self.signed("--panel", panel)
        later = self.card("behavior", "inconclusive")
        self.assert_local_verification_refused()
        self.sign_refused(later, "--panel", panel)
        self.assert_published(self.signed("--panel", panel, "--card", later)["id"])

    def test_a_panel_lane_without_a_verdict_is_never_countersignable(self):
        panel = _rejected_panel(self.repo, self.fx.sha, unfinished=True)
        self.sign_refused("Only a rejected or inconclusive verdict can be countersigned", "--panel", panel)
        self.assertEqual(self.rows(), [])
        self.assert_local_verification_refused()

    def test_a_superseded_deferral_is_not_part_of_the_failing_set(self):
        from tests.test_deferred_criteria import aggregate_pass_example, named_check_example

        def deferral(meta: dict) -> dict:
            return {k: meta[k] for k in ("inconclusive_cause", "deferred_criteria") if k in meta}

        code = self.card("code", "reject")
        stale = self.card("behavior", "inconclusive", created_at=100, **deferral(named_check_example()))
        self.card("behavior", "pass", created_at=101, **deferral(aggregate_pass_example()))
        self.sign_refused(f"failing set is verify_card_ids ['{code}']", "--card", code, "--card", stale)
        self.assertEqual(self.signed("--card", code)["evidence"]["verify_card_ids"], [code])

    def test_a_decision_for_an_older_verified_base_is_never_reported_as_current(self):
        from factonio.repos import CountersignConflictError, countersign_change
        from hermes_cli.kanban_db_connect import connect_closing
        from tests._repo_fixtures import _git

        cards = [self.card("code", "pass"), self.card("behavior", "reject")]
        sign = {"expected_head_sha": self.fx.sha, "verify_card_ids": [cards[1]], "why": "owner accepts",
                "actor": "cli", "idempotency_key": "k-base"}
        old = countersign_change(self.repo, "feat/x", **sign)["countersign"]
        self.assertEqual(countersign_change(self.repo, "feat/x", **sign).get("replayed"), True)
        _git(self.fx.local, "branch", "release", self.fx.base_sha)
        _git(self.fx.local, "push", "-q", "origin", "release")
        with connect_closing() as conn:
            for card in cards:
                body = conn.execute("SELECT body FROM tasks WHERE id = ?", (card,)).fetchone()[0]
                conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body.replace("base=`main`", "base=`release`"),
                                                                        card))
            conn.commit()
        with self.assertRaises(CountersignConflictError):
            countersign_change(self.repo, "feat/x", **sign)
        rc, res = self.countersign("--card", cards[1], *_WHY)
        self.assertEqual(rc, 0, res)
        self.assertNotIn("already_countersigned", res)
        self.assertNotEqual(res["countersign"]["id"], old["id"])
        self.assertEqual(res["countersign"]["evidence"]["base_branch"], "release")
        rc, again = self.countersign("--card", cards[1], *_WHY)
        self.assertEqual((rc, again.get("already_countersigned"), again["countersign"]["id"]),
                         (0, True, res["countersign"]["id"]))
        self.gh.base = "release"
        self.assert_published(res["countersign"]["id"], "--base", "release")

    def test_a_decision_never_outlives_its_repository_registration(self):
        from factonio.repos import add_repo, remove_repo
        from tests._repo_fixtures import _git

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        self.signed("--card", behavior)
        for forge, host in (("github", "ghe.example.com"), ("gitlab", None)):
            with self.subTest(forge=forge, host=host):
                remove_repo("acme-sample")
                origin = f"https://{host}/acme/sample.git" if host else str(self.fx.origin)
                _git(self.fx.local, "remote", "set-url", "origin", origin)
                add_repo("acme/sample", local_path=str(self.fx.local), clone=False, inspect_remote=False,
                         forge=forge, host=host)
                _git(self.fx.local, "remote", "set-url", "origin", str(self.fx.origin))
                if forge == "github":
                    self.assert_local_verification_refused()
                rc, res = self.countersign("--card", behavior, *_WHY)
                self.assertEqual(rc, 0, res)
                self.assertNotIn("already_countersigned", res)
                ev = res["countersign"]["evidence"]
                self.assertEqual((ev["forge"], ev.get("host")), (forge, host))
        self.assertEqual(len(self.rows()), 3)

    def _view_actions(self) -> dict[str, dict]:
        from factonio.projections.workstreams import load_views

        units = [u for detail, _facts in load_views(only="t-pub") for u in detail["units"]]
        self.assertEqual([u["key"] for u in units], ["local:feat/x"])
        return {a["kind"]: a for a in units[0]["actions"]}

    def test_the_workstream_shows_and_revokes_only_its_current_registrations_decision(self):
        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        rc, first = self.countersign("--card", behavior, *_WHY)
        self.assertEqual(rc, 0, first)
        self.assertEqual(self._view_actions()["revoke_countersign"]["pins"]["revoke"], first["countersign"]["id"])
        self._readd_on_ghe()
        actions = self._view_actions()
        self.assertNotIn("revoke_countersign", actions)
        self.assertTrue(actions["countersign"]["enabled"], actions)
        rc, second = self.countersign("--card", behavior, *_WHY)
        self.assertEqual((rc, second.get("already_countersigned")), (0, None), second)
        self.assertEqual(self._view_actions()["revoke_countersign"]["pins"]["revoke"], second["countersign"]["id"])
        from factonio import metrics
        from factonio.foundation.store_kanban import resolve_kanban_db_path

        with mock.patch("factonio.metrics.list_repos", side_effect=OSError("repos.json unreadable")):
            meta = metrics.thread_cards(resolve_kanban_db_path(), workstream="t-pub")["workstreams"]["t-pub"]
        self.assertIsNone(meta["governing_trail"])  # unknown registrations: unavailable, never a partial trail

    def _readd_on_ghe(self) -> None:
        from factonio.repos import add_repo, remove_repo
        from tests._repo_fixtures import _git

        remove_repo("acme-sample")
        _git(self.fx.local, "remote", "set-url", "origin", "https://ghe.example.com/acme/sample.git")
        add_repo("acme/sample", local_path=str(self.fx.local), clone=False, inspect_remote=False, forge="github",
                 host="ghe.example.com")
        _git(self.fx.local, "remote", "set-url", "origin", str(self.fx.origin))

    def _governing_ids(self) -> list[str]:
        from factonio import metrics
        from factonio.foundation.store_kanban import resolve_kanban_db_path

        meta = metrics.thread_cards(resolve_kanban_db_path(), workstream="t-pub")["workstreams"]["t-pub"]
        return [r["id"] for r in meta["governing_trail"] or ()]

    def test_the_workstream_counts_a_countersign_current_only_at_the_base_it_was_recorded_at(self):
        from factonio.projections import memo
        from hermes_cli.kanban_db_connect import connect_closing

        cards = [self.card("code", "pass"), self.card("behavior", "reject")]
        signed = self.signed("--card", cards[1])
        self.assertEqual(self._view_actions()["revoke_countersign"]["pins"]["revoke"], signed["id"])
        with connect_closing() as conn:
            for card in cards:
                body = conn.execute("SELECT body FROM tasks WHERE id = ?", (card,)).fetchone()[0]
                conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body.replace("base=`main`", "base=`release`"),
                                                                        card))
            conn.commit()
        memo.clear()  # the raw body rewrite bypasses the Kanban versions the view memo is keyed on
        actions = self._view_actions()  # stale at release: the unit shows its rejection and offers a fresh sign
        self.assertNotIn("revoke_countersign", actions)
        self.assertTrue(actions["countersign"]["enabled"], actions)

    def test_revoke_refuses_a_decision_of_another_registration(self):
        from factonio.repos import CountersignConflictError, revoke_countersign

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        old = self.signed("--card", behavior)
        self._readd_on_ghe()
        with self.assertRaisesRegex(CountersignConflictError, "current registration"):
            revoke_countersign(self.repo, "feat/x", old["id"], why="owner withdraws", actor="cli")
        self.assertEqual([r["result"] for r in self.rows()], ["countersigned"])
        fresh = self.signed("--card", behavior)
        revoked = revoke_countersign(self.repo, "feat/x", fresh["id"], why="owner withdraws", actor="cli")
        self.assertEqual(revoked["revoked"]["supersedes_id"], fresh["id"])

    def test_a_landed_countersign_stays_in_the_workstream_history_after_its_repository_is_removed(self):
        from factonio import trail
        from factonio.repos import remove_repo

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        landed = self.signed("--card", behavior)
        trail.log_decision("land_change", workstream="t-pub", repo_slug="acme-sample", phase="merge", result="merged",
                           evidence={"repo": self.repo, "change_id": "feat/x", "head_sha": self.fx.sha,
                                     "countersign_decision_id": landed["id"]})
        self._readd_on_ghe()
        unlanded = self.signed("--card", behavior)
        self.assertEqual({landed["id"], unlanded["id"]} - set(self._governing_ids()), set())
        remove_repo("acme-sample")
        ids = self._governing_ids()
        self.assertIn(landed["id"], ids)  # the audit trail keeps what landed
        self.assertNotIn(unlanded["id"], ids)

    def test_a_numbered_forge_branch_key_has_no_pre_upgrade_fingerprint(self):
        from factonio.repos import CountersignConflictError, countersign_change

        behavior = self.card("behavior", "reject")
        self.card("code", "pass")
        sign = {"expected_head_sha": self.fx.sha, "verify_card_ids": [behavior], "why": "owner accepts",
                "actor": "cli", "idempotency_key": "k-unpinned"}
        with mock.patch("factonio.repos.countersign._branch_pins", return_value={}):
            countersign_change(self.repo, "feat/x", **sign)
        with self.assertRaises(CountersignConflictError):
            countersign_change(self.repo, "feat/x", **sign)
