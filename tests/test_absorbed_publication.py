"""A stacked child tracked only by its publication settles at the parent's landing (#650).

Workstream ``WS`` lands verified parent #5 through the registered ``land-change`` CLI; child #7 was merged into
``feat/parent`` and is recorded only by a publication row of Workstream ``CHILD_WS``, which no Build Card names.
Test groups select independently: ``-k matrix`` (both forges and publication formats, with and without an unrelated
Build), ``-k claims`` (ownership and identity refusals) and ``-k proof`` (landing and ancestry refusals).
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._repo_fixtures import _cli, _complete, _git, known_workstream
from tests.test_absorbed_stack import PARENT_AT, REPO, SHA_C, WS, _merged_rows, _mr, _register_gitlab, _rival, _seed
from tests.test_absorbed_stack import _ancestor, _Stack, _world
from tests.test_absorbed_stack_readback import _publication as _stored_publication
from tests.test_stacked_prs import _register

CHILD_WS = "acme-sample-stacked-child"
OTHER_WS = "acme-sample-other-owner"
FORGES = ("github", "gitlab")
FORMATS = ("publish_change", "publish_pr")
CHILD_AT = "2026-12-17T10:00:00Z"
# ``(parent landed, merged rows of #5, merged rows of #7, Changes reported absorbed)``.
PARENT_ONLY = (True, 1, 0, [])
BOTH = (True, 1, 1, [7])
Hook = Callable[[_Stack], Any]


def _url(forge: str, number: int) -> str:
    if forge == "github":
        return f"https://github.com/{REPO}/pull/{number}"
    return f"https://gitlab.com/{REPO}/-/merge_requests/{number}"


def _card(workstream: str, title: str, phase: str, body: str = "", assignee: str = "factonio") -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    known_workstream(workstream)
    with connect_closing() as conn:
        return kb.create_task(conn, title=title, body=f"- Repository: `{REPO}`\n{body}", assignee=assignee,
                              tenant=workstream, skills=[f"factonio:{phase}"])


def _define(workstream: str = CHILD_WS, body: str = "", **card: Any) -> str:
    """A completed Define Card of ``workstream``: it establishes the Workstream and records no Change."""
    task = _card(workstream, "[define] Stacked child", "define", body, **card)
    if card.get("assignee", "factonio") == "factonio":
        from tests._env import record_start
        record_start(workstream, REPO, define=task)
    _complete(task, None, planned_units=1)
    return task


def _unrelated_build(forge: str, workstream: str = CHILD_WS) -> str:
    """``workstream``'s done Build of Change #8 against ``main``: no record of child #7."""
    task = _card(workstream, "[build] other", "build", "- Unit: `other`\n- Target base branch: `main`\n")
    from tests._repo_fixtures import seed_build
    meta = dict(repo=REPO, unit="other", branch="feat/other", base_branch="main", head_sha=SHA_C,
                pr_number=8, published_pr=_url(forge, 8))
    seed_build(workstream, task, "other", repository=REPO, seq=1, created=1, handoff=meta)
    _complete(task, None, **meta)
    return task


def _publish(fmt: str, forge: str, head: str, *, workstream: str = CHILD_WS, result: str = "published",
             **evidence: Any) -> dict[str, Any]:
    """A ledger receipt with either repository spelling. Only change_id identifies the child."""
    from tests._publication import publication

    if workstream.strip():
        known_workstream(workstream)
    return publication(workstream=workstream, repo_slug="acme-sample" if fmt == "publish_change" else REPO,
                       result=result, evidence={"repo": REPO, "change_id": 7, "head_sha": head, "branch": "feat/child",
                                                "base_branch": "feat/parent", "url": _url(forge, 7), **evidence})


def _child(stack: _Stack, forge: str = "github", fmt: str = "publish_change") -> None:
    """The valid positive: ``CHILD_WS`` holds only a completed Define and a successful publication of #7."""
    _define()
    _publish(fmt, forge, stack.fx.child_sha)


def _land(test: unittest.TestCase, home: Path, forge: str, *, seeded: Optional[Hook] = None,
          setup: Optional[Hook] = None, follow_up: bool = True, verify: Any = True,
          child: Optional[dict[str, Any]] = None, parent: Optional[dict[str, Any]] = None,
          parent_cross: Optional[bool] = False) -> tuple[_Stack, dict[str, Any]]:
    """Land #5 of ``WS`` (only the parent's Define, Build and Verify) through the CLI on a ``forge`` registration;
    ``seeded`` records the child's state after the parent's. GitLab: the real adapter lands MR !5 over controlled
    API reads, ``child`` / ``parent`` overriding fields of MR !7 / the merged !5 (as `test_absorbed_stack`)."""
    from factonio.adapters.forges.gitlab import GitLabForgeAdapter
    from factonio.foundation.ports import ChangeState

    stack = _Stack(test, home, follow_up=follow_up, register=_register if forge == "github" else _register_gitlab)
    if setup is not None:
        setup(stack)
    _seed(stack.head, [], verify=verify, url=lambda repo, n: _url(forge, n))
    if seeded is not None:
        seeded(stack)
    if forge == "github":
        rc, res = stack.land()
        test.assertEqual(rc, 0 if verify else 1, res)
        return stack, res
    mrs = {5: _mr(5, "feat/parent", "main", stack.head, "opened"),
           7: _mr(7, "feat/child", "feat/parent", stack.fx.child_sha,
                  **{"merged_at": CHILD_AT, "merge_commit_sha": stack.merge, **(child or {})})}
    live = ChangeState(forge="gitlab", change_id=5, state="open", head_sha=stack.head, head_branch="feat/parent",
                       base_branch="main", mergeable=True, approved=True, is_cross_repository=parent_cross,
                       url=_url("gitlab", 5))

    def api(adapter: Any, repo: Any, path: str, *fields: str, method: str = "GET", **kw: Any) -> Any:
        from tests._repo_fixtures import _proc

        test.assertEqual((path, method), ("/merge_requests/5/merge", "PUT"))
        stack.fx.squash_merge_parent()
        merged = {"merged_at": PARENT_AT, "squash_commit_sha": _git(stack.fx.seed, "rev-parse", "main~1"),
                  **(parent or {})}
        mrs[5] = _mr(5, "feat/parent", "main", stack.head, **merged)
        return _proc("{}")

    with mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=live), \
            mock.patch.object(GitLabForgeAdapter, "_api", api), \
            mock.patch.object(GitLabForgeAdapter, "_mr", lambda adapter, repo, iid, **_: mrs[iid]):
        rc, out, err = _cli(owner=True)("land-change", REPO, "5", "--expected-head-sha", stack.head, "--method", "squash",
                              "--workstream", WS, "--json")
    test.assertEqual(rc, 0 if verify else 1, (out, err))
    return stack, json.loads(out)


def _outcome(res: dict[str, Any]) -> tuple[Any, ...]:
    return (bool(res.get("merged")), len(_merged_rows(5)), len(_merged_rows(7)),
            [c["change_id"] for c in res.get("absorbed_changes") or []])


class _Case(unittest.TestCase):
    def assert_parent_only(self, res: dict[str, Any]) -> None:
        """The parent's landing succeeds; the child gets no row and is not reported."""
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(_outcome(res), PARENT_ONLY, res)
        self.assertNotIn("absorbed_changes", res)

    def assert_absorbed(self, stack: _Stack, res: dict[str, Any], forge: str) -> dict[str, Any]:
        """One merged parent row in ``WS`` and one absorbed row for #7 in ``CHILD_WS``, with no Card ID and the full
        provenance of a Build-tracked child."""
        self.assertEqual((len(_merged_rows(5)), len(_merged_rows(7))), (1, 1), res)
        (parent,), (child,) = _merged_rows(5), _merged_rows(7)
        self.assertEqual(res["absorbed_changes"], [{"change_id": 7, "decision_id": child["id"], "status": "written"}])
        self.assertEqual((parent["workstream"], child["workstream"], child["card_id"], child["phase"]),
                         (WS, CHILD_WS, "", "merge"))
        trunk = _git(stack.fx.seed, "rev-parse", "main~1")
        want = {"change_id": 7, "repo": REPO, "url": _url(forge, 7), "head_sha": stack.fx.child_sha,
                "absorbed": True, "merged": True, "method": None, "delete_branch": False,
                "parent_land_decision_id": parent["id"], "parent_change_id": 5, "parent_head_sha": stack.head,
                "child_merge_sha": stack.merge, "target_branch": "feat/parent", "child_merged_at": CHILD_AT,
                "parent_merged_at": PARENT_AT, "landed_sha": trunk}
        self.assertEqual({k: child["evidence"].get(k) for k in want}, want)
        self.assertEqual((res["verified_head_sha"], res["merge_commit_sha"], parent["evidence"]["landed_sha"]),
                         (stack.head, trunk, trunk))
        self.assertNotEqual(stack.merge, trunk)  # the stack merge, not the trunk squash
        return child


class TestPublicationMatrix(_Case):
    """Both forges and both publication formats; a Define establishes the Workstream, a Build of #8 changes nothing,
    a Workstream with no worker Card locates nothing."""

    def cell(self, forge: str, fmt: str, *, unrelated_build: bool) -> None:
        ids: list[str] = []

        def seeded(stack: _Stack) -> None:
            ids.append(_define(body=f"- Stacked on `{REPO}#5`; child {_url(forge, 7)}\n"))
            if unrelated_build:
                ids.append(_unrelated_build(forge))
            _publish(fmt, forge, stack.fx.child_sha)

        with _world() as home:
            stack, res = _land(self, home, forge, seeded=seeded)
            child = self.assert_absorbed(stack, res, forge)
            self.assertNotIn(child["card_id"], ids)

    def test_matrix_define_only_workstream_settles_the_publication_child(self) -> None:
        for forge in FORGES:
            for fmt in FORMATS:
                with self.subTest(forge=forge, fmt=fmt):
                    self.cell(forge, fmt, unrelated_build=False)

    def test_matrix_unrelated_build_8_keeps_the_single_credit(self) -> None:
        for forge in FORGES:
            for fmt in FORMATS:
                with self.subTest(forge=forge, fmt=fmt):
                    self.cell(forge, fmt, unrelated_build=True)

    def test_matrix_agreeing_publications_and_replays_credit_once(self) -> None:
        """Both formats and a repeated row agree on #7 beside the Build of #8: one credit, which a replayed
        settlement returns as ``existing``."""
        from factonio.config.config import get_repo
        from factonio.repos.absorbed_stack import settle_absorbed_children

        for forge in FORGES:
            with self.subTest(forge=forge), _world() as home:
                def seeded(stack: _Stack, forge: str = forge) -> None:
                    _define()
                    _unrelated_build(forge)
                    for fmt in (*FORMATS, "publish_change"):
                        _publish(fmt, forge, stack.fx.child_sha)

                stack, res = _land(self, home, forge, seeded=seeded)
                child = self.assert_absorbed(stack, res, forge)
                if forge == "github":
                    again = {k: v for k, v in res.items() if k != "absorbed_changes"}
                    with stack.patched():
                        settle_absorbed_children(get_repo(REPO), REPO, 5, again, _merged_rows(5)[0], actor="test")
                    self.assertEqual(again["absorbed_changes"],
                                     [{"change_id": 7, "decision_id": child["id"], "status": "existing"}])
                self.assertEqual(len(_merged_rows(7)), 1)

    def test_matrix_a_workstream_without_worker_cards_locates_nothing(self) -> None:
        """A publication whose Workstream has only its start record, or only a Card of another assignee, cannot
        locate the child: the parent lands alone."""
        for forge, fmt in (("github", "publish_change"), ("gitlab", "publish_pr")):
            for name, card in (("start record only", None), ("non-worker Card", "someone-else")):
                with self.subTest(forge=forge, fmt=fmt, workstream=name), _world() as home:
                    def seeded(stack: _Stack, fmt: str = fmt, forge: str = forge, card: Optional[str] = card) -> None:
                        if card is not None:
                            _define(assignee=card)
                        _publish(fmt, forge, stack.fx.child_sha)

                    _stack, res = _land(self, home, forge, seeded=seeded)
                    self.assert_parent_only(res)


class TestPublicationClaims(_Case):
    """Every structured claim must agree on one known owner and the registered identity, in any order."""

    def refuses(self, name: str, record: Hook, *, forge: str = "github", orders: tuple[bool, ...] = (True, False)
                ) -> None:
        """``record`` beside the valid positive, older (recorded before the parent) or newer: the parent lands alone."""
        for older in orders:
            with self.subTest(name, forge=forge, older=older), _world() as home:
                def seeded(stack: _Stack, older: bool = older) -> None:
                    _child(stack, forge)
                    if not older:
                        record(stack)

                _stack, res = _land(self, home, forge, setup=record if older else None, seeded=seeded)
                self.assert_parent_only(res)

    def test_claims_a_rival_or_unscoped_owner_refuses_the_child(self) -> None:
        """Another Workstream's structured Build (any base) or publication (with or without a Card), or a claim with
        no Workstream: neither claimant gets credit."""
        cases: dict[str, Callable[[str], Hook]] = {
            "rival Build, other base": lambda f: lambda s: _rival("build", "main", OTHER_WS, _url(f, 7)),
            "rival Build, same base": lambda f: lambda s: _rival("build", "feat/parent", OTHER_WS, _url(f, 7)),
            "rival publication, worker Workstream": lambda f: lambda s: (
                _define(OTHER_WS), _publish("publish_change", f, s.fx.child_sha, workstream=OTHER_WS)),
            "rival publication, cardless, other base": lambda f: lambda s: _publish(
                "publish_pr", f, s.fx.child_sha, workstream=OTHER_WS, base_branch="feat/other"),
            "rival failed publication": lambda f: lambda s: _publish(
                "publish_change", f, s.fx.child_sha, workstream=OTHER_WS, result="error"),
            "unscoped publication": lambda f: lambda s: _publish("publish_change", f, s.fx.child_sha, workstream=""),
            "unscoped Build": lambda f: lambda s: _rival("build", "feat/parent", None, _url(f, 7)),
        }
        for name, record in cases.items():
            self.refuses(name, record("github"))
        self.refuses("rival Build, other base", cases["rival Build, other base"]("gitlab"), forge="gitlab",
                     orders=(False,))

    def test_claims_conflicting_identity_refuses_the_child(self) -> None:
        """A second record of the child Workstream naming #7 with another URL, number or repository, or a malformed
        canonical number beside the historical one, refuses it."""
        cases: dict[str, Hook] = {
            "another number's URL": lambda s: _publish("publish_change", "github", s.fx.child_sha,
                                                       url=_url("github", 8)),
            "another forge's URL": lambda s: _publish("publish_pr", "gitlab", s.fx.child_sha),
            "another repository": lambda s: _publish("publish_change", "github", s.fx.child_sha, repo="acme/other"),
            "malformed canonical number": lambda s: _publish("publish_pr", "github", s.fx.child_sha, change_id="7"),
        }
        for name, record in cases.items():
            self.refuses(name, record, orders=(False,))

    def test_claims_unreadable_active_publication_evidence_refuses_the_child(self) -> None:
        """An active publication row of this repository whose evidence is not an object, in any Workstream."""
        for workstream in (CHILD_WS, OTHER_WS):
            self.refuses(f"unreadable, {workstream}",
                         lambda s, ws=workstream: _stored_publication("[7]", workstream=ws), orders=(False,))

    def test_claims_failed_or_superseded_rows_locate_nothing(self) -> None:
        """A child Workstream whose only publication failed or was superseded has no locator."""
        cases: dict[str, Hook] = {
            "failed": lambda s: _publish("publish_change", "github", s.fx.child_sha, result="error"),
            "refused": lambda s: _publish("publish_change", "github", s.fx.child_sha, result="refused"),
            "pending": lambda s: _publish("publish_pr", "github", s.fx.child_sha, result="pending"),
        }
        for name, record in cases.items():
            with self.subTest(name), _world() as home:
                _stack, res = _land(self, home, "github", seeded=lambda s, record=record: (_define(), record(s)))
                self.assert_parent_only(res)

    def test_claims_free_text_and_inactive_rivals_contest_nothing(self) -> None:
        """Controls: another Workstream's Card mentioning #7 only in text, or a superseded rival publication, makes
        no claim, so the child settles once."""
        cases: dict[str, Hook] = {
            "rival Card text": lambda s: _define(OTHER_WS, body=f"Child {_url('github', 7)} is ours\n"),
            "pending rival publication": lambda s: _publish("publish_change", "github", s.fx.child_sha,
                                                              workstream=OTHER_WS, result="pending"),
        }
        for name, record in cases.items():
            with self.subTest(name), _world() as home:
                stack, res = _land(self, home, "github", seeded=lambda s, record=record: (_child(s), record(s)))
                self.assert_absorbed(stack, res, "github")


class TestPublicationProof(_Case):
    """A publication is no proof of delivery: forge merge, parent head and ancestry each refuse independently."""

    def test_proof_a_rewritten_parent_without_the_child_merge_lands_alone(self) -> None:
        for forge in FORGES:
            with self.subTest(forge=forge), _world() as home:
                stack, res = _land(self, home, forge, setup=_Stack.rewrite_parent,
                                   seeded=lambda s, forge=forge: _child(s, forge))
                self.assertFalse(_ancestor(stack.fx.local, stack.merge, stack.head))
                self.assert_parent_only(res)

    def test_proof_a_parent_head_outside_the_registered_repository_lands_alone(self) -> None:
        fork = {"nameWithOwner": "fork-owner/sample"}
        github: dict[str, dict[str, Any]] = {
            "fork head": dict(isCrossRepository=True, headRepository=fork),
            "fork-named head": dict(headRepository=fork),
            "unknown cross-repository flag": dict(isCrossRepository=None),
        }
        for name, fields in github.items():
            with self.subTest(name, forge="github"), _world() as home:
                _stack, res = _land(self, home, "github", setup=lambda s, fields=fields: s.nodes[5].update(fields),
                                    seeded=_child)
                self.assert_parent_only(res)
        for name, cross in (("cross-project parent", True), ("unknown parent project", None)):
            with self.subTest(name, forge="gitlab"), _world() as home:
                _stack, res = _land(self, home, "gitlab", parent_cross=cross, seeded=lambda s: _child(s, "gitlab"))
                self.assert_parent_only(res)

    def test_proof_missing_forge_landing_evidence_lands_alone(self) -> None:
        github: dict[str, Hook] = {
            "not merged": lambda s: s.child.update(state="OPEN"),
            "no merge commit": lambda s: s.child.update(mergeCommit=None),
            "no merge time": lambda s: s.child.update(mergedAt=None),
            "merged after the parent": lambda s: s.child.update(mergedAt="2026-12-17T11:00:01Z"),
            "merged into another branch": lambda s: s.child.update(baseRefName="feat/other"),
            "lookup fails": lambda s: s.failing_views.add(7),
        }
        for name, setup in github.items():
            with self.subTest(name, forge="github"), _world() as home:
                _stack, res = _land(self, home, "github", setup=setup, seeded=_child)
                self.assert_parent_only(res)
        gitlab: dict[str, dict[str, Any]] = {
            "not merged": dict(state="opened"),
            "fast-forward attests no commit": dict(merge_commit_sha=None, squash_commit_sha=None),
            "merged after the parent": dict(merged_at="2026-12-17T11:00:01Z"),
            "fork": dict(source_project_id=2),
        }
        for name, child in gitlab.items():
            with self.subTest(name, forge="gitlab"), _world() as home:
                _stack, res = _land(self, home, "gitlab", child=child, seeded=lambda s: _child(s, "gitlab"))
                self.assert_parent_only(res)

    def test_proof_a_parent_without_review_delivers_neither_change(self) -> None:
        for forge in ("github", "gitlab"):
            with self.subTest(forge=forge), _world() as home:
                _, res = _land(self, home, forge, verify=False, seeded=lambda s, forge=forge: _child(s, forge))
                self.assertIsNone(res.get("verified_head_sha"), res)
                self.assertIn("no review was recorded", res["error"])
                self.assertEqual((res["merged"], res["refused"], _merged_rows(5), _merged_rows(7)), (False, True, [], []))


if __name__ == "__main__":
    unittest.main()
