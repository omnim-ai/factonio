"""Which proof a Verify round of a Workstream with an integration branch is: a fork Unit against the local integration branch,
or that branch against the upstream default, and what never stands in for either. ``-k IntegrationVerifyFlow`` is normal
use, ``-k IntegrationVerifyGuard`` refusal and freshness.

Real Git histories, offline (`tests.test_integration_workflow._flow`): any push fails the test."""

from __future__ import annotations

import contextlib
import dataclasses
import unittest
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from factonio.foundation.vocabulary import StateUnknown
from factonio.verification import delivery_target as dt
from tests._env import write_spec
from tests._repo_fixtures import _commit, _git, _set_repo_field, _trail_rows
from tests.test_integration_workflow import _bind_raw, _flow, _Flow, _run

PANEL = ["openai/gpt-5", "anthropic/claude-opus-4-6"]
POLICY = [{"id": "sdk", "name": "SDK", "role": "required", "brief": "Flag removed methods.", "model": None},
          {"id": "docs", "name": "Docs", "role": "advisory", "brief": "Flag stale docs.", "model": None}]
PROVENANCE = ("stage", "scope", "base_sha", "binding_revision", "round_id")


class _Verify:
    """A bound Workstream with one built Unit branch, one commit ahead of the local ``integ``."""

    def __init__(self, fx: _Flow) -> None:
        self.fx = fx
        fx.advance("origin", "integ", "decoy", start="main")  # an upstream branch of the same name, never the base
        self.decoy = _git(fx.seed, "rev-parse", "HEAD")
        self.integ = fx.advance("fork", "integ", "collected", start="main")
        self.ws = str(fx.start()["workstream"])
        _git(fx.checkout, "fetch", "-q", str(fx.bares["origin"]), "integ:refs/remotes/origin/integ")
        write_spec(self.ws)
        self.unit = self.commit(fx.build(self.ws)["branch_name"])

    def commit(self, branch: str, text: str = "work") -> tuple[str, str]:
        """``(branch, its new tip)`` after one more commit there."""
        _git(self.fx.checkout, "checkout", "-q", branch)
        sha = _commit(self.fx.checkout, {f"{text}.txt": text}, text)
        _git(self.fx.checkout, "checkout", "-q", "main")
        return branch, sha

    def build(self) -> str:
        """The Card of the built Unit."""
        return str(next(c.id for c in self.fx.cards() if c.branch_name == self.unit[0]))

    def plain(self) -> tuple[str, str, str]:
        """``(Workstream, branch, its tip)`` of an unbound Workstream with one commit on ``plain``."""
        ws = str(self.fx.start("Plain", integration_branch=None)["workstream"])
        write_spec(ws)
        _git(self.fx.checkout, "branch", "plain", "main")
        branch, sha = self.commit("plain", "plain")
        _git(self.fx.checkout, "update-ref", "refs/remotes/origin/main", self.fx.main)
        return ws, branch, sha

    def verify(self, branch: Optional[str] = None, base: Optional[str] = "integ", *, ws: Optional[str] = None,
               **kw: Any) -> dict[str, Any]:
        from factonio.orchestrator import spawn_verification_pair

        name = branch or self.unit[0]
        kw = {"head_sha": self.fx.ref(name), **({"unit": "one"} if base == "integ" else {}), **kw}
        return spawn_verification_pair(self.fx.slug, ws or self.ws, branch=name, base_branch=base, **kw)

    def finish(self, res: dict[str, Any], verdict: str = "pass", only: Optional[int] = None) -> None:
        for card in [*res["spawned_cards"], *res.get("specialist_cards", [])][:only]:
            self.fx.finish(card, verdict=verdict, head_sha=res["head_sha"], repo="acme/app", branch=res["branch"],
                           base_branch=res["base_branch"], reviewer_id="sdk", reason="checked", findings=[])

    def proof(self, branch: Optional[str] = None, base: str = "integ", ws: Optional[str] = None) -> Optional[str]:
        """Why the branch's current tip is not proven, ``None`` when it is."""
        from factonio.repos.publish_verify import local_verify_outcome

        name = branch or self.unit[0]
        return local_verify_outcome("acme/app", name, self.fx.ref(name), base, ws or self.ws).refusal

    def review(self, branch: str, base: str) -> dict[str, Any]:
        from factonio.repos.specialist_gate import specialist_review

        return specialist_review("acme/app", {"branch": branch}, live_head=self.fx.ref(branch), target_base=base)

    def rounds(self) -> int:
        return len(_trail_rows("spawn_verify"))


@contextlib.contextmanager
def _verify(rigor: str = "standard", reviewers: Any = None) -> Iterator[_Verify]:
    with _flow() as fx:
        _set_repo_field(fx.slug, default_rigor=rigor, models={"verify_panel": PANEL},
                        **({"specialist_reviewers": reviewers} if reviewers else {}))
        yield _Verify(fx)


def _receipts() -> list[dict[str, Any]]:
    return _trail_rows("mechanical_verify")


def _checks(status: str = "pass", during: Callable[[], Any] = lambda: None) -> Any:
    """Stand-in local checks that record the base they compare and run ``during``."""
    def run(*_: Any, **__: Any) -> dict[str, Any]:
        during()
        return {"harness_present": False, "mechanical_checks": {"status": status, "ran": True, "ok": status == "pass"},
                "public_errors": [] if status == "pass" else ["a hook failed"]}

    return mock.Mock(side_effect=run)


class TestIntegrationVerifyFlow(unittest.TestCase):
    def test_a_unit_is_compared_with_the_local_integration_branch_never_the_same_name_on_origin(self) -> None:
        with _verify() as v:
            self.assertEqual(_git(v.fx.checkout, "rev-parse", "origin/integ"), v.decoy)
            checks = _checks()
            res = v.verify(run_mechanical_checks_fn=checks)
            revision = v.fx.status(v.ws)["binding_revision"]
            row, receipt = _trail_rows("spawn_verify")[0], _receipts()[0]
            want = {"stage": "unit", "scope": "unit", "base_sha": v.integ, "binding_revision": revision,
                    "round_id": row["id"]}
            for name, facts in (("result", res), ("round", row["evidence"]), ("receipt", receipt["evidence"])):
                self.assertEqual({k: facts[k] for k in PROVENANCE}, want, name)
            self.assertEqual((row["evidence"]["head_sha"], receipt["evidence"]["head_sha"]), (v.unit[1], v.unit[1]))
            self.assertEqual((checks.call_args.kwargs["base_ref"], receipt["evidence"]["base_ref"]),
                             ("refs/heads/integ", "refs/heads/integ"))
            code, behavior = (v.fx.card(card).body for card in res["spawned_cards"])
            self.assertIn(f"diff {v.integ}...{v.unit[1]}", code)
            self.assertIn("against `refs/heads/integ`", code)
            for body in (code, behavior):
                self.assertIn(f"- Verification stage: `unit` (scope=`unit`, base commit=`{v.integ}`, binding "
                              f"revision=`{revision}`, round=`{row['id']}`)\n", body)
                self.assertNotIn("origin/integ", body)
                self.assertNotIn(v.decoy, body)

    def test_the_integration_branch_is_a_workstream_round_against_the_upstream_default(self) -> None:
        with _verify() as v:
            res = v.verify("integ", None)
            row = _trail_rows("spawn_verify")[0]
            self.assertEqual([res[k] for k in PROVENANCE],
                             ["combined", "workstream", v.fx.main, v.fx.status(v.ws)["binding_revision"], row["id"]])
            self.assertEqual((res["base_branch"], res["head_sha"], res.get("unit")), ("main", v.integ, None))
            body = v.fx.card(res["verify_code_task_id"]).body
            self.assertIn(f"diff {v.fx.main}...{v.integ}", body)
            self.assertNotIn("- Unit:", body)

    def test_a_repository_at_high_rigor_gets_its_panel_at_both_stages_whatever_the_call_asks(self) -> None:
        with _verify("high") as v:
            for branch, base in ((None, "integ"), ("integ", "main")):
                with self.subTest(base=base):
                    res = v.verify(branch, base, rigor="standard")
                    self.assertEqual((res["rigor"], sorted(res["panel"]["vendors"])), ("high", ["anthropic", "openai"]))
                    self.assertEqual(len(res["spawned_cards"]), 3)
                    self.assertEqual(res["mechanical_verify_status"], "pass")
                    v.finish(res, only=2)
                    self.assertIsNotNone(v.proof(branch, base), "one lane is still open")
                    v.finish({**res, "spawned_cards": res["spawned_cards"][2:]})
                    self.assertIsNone(v.proof(branch, base))

    def test_only_a_unit_owes_no_specialist_review(self) -> None:
        with _verify(reviewers=POLICY) as v:
            unit = v.verify()
            self.assertNotIn("specialists", unit)
            self.assertNotIn("specialists", _trail_rows("spawn_verify")[0]["evidence"])
            self.assertEqual(v.review(v.unit[0], "integ")["state"], "not_applicable")
            combined = v.verify("integ", "main")
            self.assertEqual([(r["id"], r["status"]) for r in combined["specialists"]["reviewers"]],
                             [("sdk", "pending"), ("docs", "pending")])
            self.assertEqual(v.review("integ", "main")["state"], "blocked")
            v.finish(combined)
            self.assertEqual(v.review("integ", "main")["state"], "pass")
            _set_repo_field(v.fx.slug, specialist_reviewers=[{**POLICY[0], "brief": "Another brief."}])
            self.assertEqual(v.review("integ", "main")["state"], "blocked", "another policy revision")

    def test_the_dashboard_reads_the_same_exemption(self) -> None:
        from factonio.config.config import list_repos
        from factonio.repos.specialist_gate import specialist_reviews
        from factonio.trail.store import query_trail_ro, resolve_db_path

        with _verify(reviewers=POLICY) as v:
            v.verify()
            v.verify("integ", "main")
            asked = {base: {"repo": "acme/app", "target": {"branch": name}, "live_head": v.fx.ref(name), "target_base": base}
                     for name, base in ((v.unit[0], "integ"), ("integ", "main"))}
            with contextlib.closing(query_trail_ro(resolve_db_path(None))) as conn:
                got = specialist_reviews(asked, list_repos(), trail_conn=conn, kanban_conn=None)
            self.assertEqual({k: r["state"] for k, r in got.items()}, {"integ": "not_applicable", "main": "blocked"})

    def test_a_passing_round_proves_its_own_stage(self) -> None:
        with _verify() as v:
            for branch, base in ((None, "integ"), ("integ", "main")):
                with self.subTest(base=base):
                    res = v.verify(branch, base)
                    self.assertIsNotNone(v.proof(branch, base), "nobody has judged it yet")
                    v.finish(res)
                    self.assertIsNone(v.proof(branch, base))

    def test_the_tool_and_the_cli_derive_the_same_stage(self) -> None:
        from factonio.entrypoints.agent_tools_workflow import tool_spawn_verify

        with _verify() as v:
            args = {"repo": v.fx.slug, "workstream": v.ws, "branch": v.unit[0], "base_branch": "integ", "unit": "one",
                    "head_sha": v.unit[1]}
            tool = tool_spawn_verify(args)
            self.assertEqual((tool["stage"], tool["base_sha"]), ("unit", v.integ), tool)
            code, res = _run("verify", v.fx.slug, "--workstream", v.ws, "--branch", v.unit[0], "--base-branch", "integ",
                             "--unit", "one", "--head-sha", v.unit[1])
            self.assertEqual((code, res["round_reused"], res["round_id"]), (0, True, tool["round_id"]), res)
            code, res = _run("verify", v.fx.slug, "--workstream", v.ws, "--branch", v.unit[0], "--head-sha", v.unit[1])
            self.assertEqual((code, v.rounds()), (1, 1))
            self.assertIn("base_branch='integ'", str(res))

    def test_a_resumed_round_is_the_same_stage(self) -> None:
        from factonio.orchestrator import pause_workstream, resume_workstream

        with _verify(reviewers=POLICY) as v:
            build = v.build()
            v.fx.finish(build, repo="acme/app", branch=v.unit[0], base_branch="integ", head_sha=v.unit[1])
            first = v.verify(impl_card_id=build)
            pause_workstream(v.ws, why="wait")
            resumed = resume_workstream(v.ws, why="go")
            self.assertTrue(resumed["ok"], resumed)
            last = _trail_rows("spawn_verify")[0]
            self.assertNotEqual(last["id"], first["round_id"])
            self.assertEqual({k: last["evidence"][k] for k in PROVENANCE},
                             {**{k: first[k] for k in PROVENANCE}, "round_id": last["id"]})
            self.assertNotIn("specialists", last["evidence"])

    def _resume(self, v: _Verify, ws: str, started: int) -> list[str]:
        """The ``next_steps`` of a pause and a resume that finished and started ``started`` rounds."""
        from factonio.orchestrator import pause_workstream, resume_workstream

        rounds = v.rounds()
        pause_workstream(ws, why="wait")
        resumed = resume_workstream(ws, why="go")
        self.assertEqual((resumed["ok"], resumed["paused"], v.rounds()), (True, False, rounds + started), resumed)
        self.assertTrue(resume_workstream(ws, why="again")["already_resumed"])
        return list(resumed["next_steps"])

    def _resumed(self, v: _Verify, ws: str) -> dict[str, Any]:
        """The evidence of the one round a pause and a resume started."""
        self.assertEqual(self._resume(v, ws, 1), [])
        return dict(_trail_rows("spawn_verify")[0]["evidence"])

    def _move(self, v: _Verify) -> str:
        """Bind the Workstream to another branch, ``integ2``; its tip."""
        sha = v.fx.advance("fork", "integ2", "other", start="main")
        self.assertEqual(_run("integration-branch", v.ws, "--set", "integ2")[0], 0)
        return sha

    def test_a_resumed_unit_is_compared_with_the_branch_bound_now(self) -> None:
        for name, handoff, move in (("moved", {"base_branch": "integ"}, True), ("no recorded base", {}, False)):
            with self.subTest(name), _verify() as v:
                v.fx.finish(v.build(), repo="acme/app", branch=v.unit[0], head_sha=v.unit[1], **handoff)
                base, sha = "integ", v.integ
                if move:
                    base, sha = "integ2", self._move(v)
                got = self._resumed(v, v.ws)
                self.assertEqual([got[k] for k in ("stage", "base_branch", "base_sha", "head_sha")],
                                 ["unit", base, sha, v.unit[1]])

    def test_a_resumed_direct_build_follows_a_branch_attached_since(self) -> None:
        for attach, want in ((False, ["direct", "main"]), (True, ["unit", "integ"])):
            with self.subTest(attach=attach), _verify() as v:
                ws, branch, head = v.plain()
                card = next(c for c in v.fx.build(ws, "p").values() if isinstance(c, str) and c.startswith("t_"))
                v.fx.finish(card, repo="acme/app", branch=branch, base_branch="main", head_sha=head)
                if attach:
                    self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
                    with self.assertRaisesRegex(ValueError, "base_branch='integ'"):  # a manual request stays strict
                        v.verify(branch, "main", ws=ws)
                got = self._resumed(v, ws)
                self.assertEqual([got["stage"], got["base_branch"]], want)
                self.assertEqual(got["base_sha"], v.integ if attach else v.fx.main)

    def test_a_resumed_build_on_the_integration_branch_itself_is_the_combined_round(self) -> None:
        for unit, bound, want in (("p", "plain", ["combined", "workstream", "main", None]),
                                  (None, "plain", ["combined", "workstream", "main", None]),
                                  ("p", "integ", ["unit", "unit", "integ", "p"])):
            with self.subTest(unit=unit, bound=bound), _verify() as v:
                ws, branch, head = v.plain()
                card = next(c for c in v.fx.build(ws, unit).values() if isinstance(c, str) and c.startswith("t_"))
                v.fx.finish(card, repo="acme/app", branch=branch, base_branch="main", head_sha=head)
                _git(v.fx.bares["fork"], "fetch", "-q", str(v.fx.checkout), f"{branch}:refs/heads/{branch}")
                v.fx.expected = v.fx.remotes()  # the owner pushed the finished branch to the fork
                self.assertEqual(_run("integration-branch", ws, "--set", bound)[0], 0)
                if bound == branch:
                    with self.assertRaisesRegex(ValueError, "omit unit"):  # a manual request stays strict
                        v.verify(branch, "main", ws=ws, unit="p")
                got = self._resumed(v, ws)
                self.assertEqual([got["stage"], got["scope"], got["base_branch"], got.get("unit")], want)
                self.assertEqual(got["head_sha"], head)
                v.finish({**got, "spawned_cards": [got["verify_code_task_id"], got["verify_behavior_task_id"]]})
                self.assertIsNone(v.proof(branch, want[2], ws))
                self.assertEqual(self._resume(v, ws, 0), [], "it is no longer due")

    def test_resume_judges_a_unit_only_by_what_the_current_binding_recorded(self) -> None:
        def failed(v: _Verify) -> None:
            self.assertFalse(v.verify(run_mechanical_checks_fn=_checks("fail"))["ok"])

        for name, record, step in (("failed checks", failed, "Mechanical Verification failed for build"),
                                   ("completed round", lambda v: v.finish(v.verify()), None)):
            with self.subTest(name), _verify() as v:
                v.fx.finish(v.build(), repo="acme/app", branch=v.unit[0], base_branch="integ", head_sha=v.unit[1])
                record(v)
                steps = self._resume(v, v.ws, 0)
                self.assertEqual([step in s for s in steps] if step else steps, [True] if step else [])
                sha = self._move(v)
                got = self._resumed(v, v.ws)
                self.assertEqual([got[k] for k in ("stage", "base_branch", "base_sha", "head_sha")],
                                 ["unit", "integ2", sha, v.unit[1]])

    def _landing(self, v: _Verify, ws: str, decision: str, result: str, head: str, **evidence: Any) -> None:
        """The row publishing or landing Change 7 at ``head`` records."""
        from factonio.trail import log_decision

        log_decision(decision, workstream=ws, repo_slug=v.fx.slug, phase="merge", result=result,
                     evidence={"repo": "acme/app", "change_id": 7, "head_sha": head, **evidence})

    def _published(self, v: _Verify) -> tuple[str, str]:
        """``(Workstream, head)`` of a direct Unit ``p``, built and verified on ``plain`` and published as Change 7."""
        ws, branch, head = v.plain()
        card = next(c for c in v.fx.build(ws, "p").values() if isinstance(c, str) and c.startswith("t_"))
        v.fx.finish(card, repo="acme/app", branch=branch, base_branch="main", head_sha=head)
        v.finish(v.verify(branch, "main", ws=ws, unit="p", impl_card_id=card))
        self._landing(v, ws, "publish_change", "published", head, branch=branch, base_branch="main")
        return ws, head

    def test_resume_never_verifies_a_unit_again_that_landed_as_the_change_it_was_published_as(self) -> None:
        from factonio.orchestrator import pause_workstream, resume_workstream

        attach, clear = ("--set", "integ"), ("--clear",)
        for name, edits, pruned in (("never bound", (), False), ("attached", (attach,), False),
                                    ("attached, then cleared", (attach, clear), False),
                                    ("attached, its commit pruned", (attach,), True)):
            with self.subTest(name), _verify() as v:
                ws, head = self._published(v)
                self._landing(v, ws, "land_change", "merged", head, merged=True)
                if pruned:
                    _git(v.fx.checkout, "branch", "-q", "-D", "plain")
                    _git(v.fx.checkout, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
                    _git(v.fx.checkout, "gc", "-q", "--prune=now")
                    self.assertEqual(_git(v.fx.checkout, "rev-parse", "-q", "--verify", f"{head}^{{commit}}", check=False), "")
                for edit in edits:
                    self.assertEqual(_run("integration-branch", ws, *edit)[0], 0)
                rounds = v.rounds()
                pause_workstream(ws, why="wait")
                res = resume_workstream(ws, why="go")
                self.assertEqual((res["ok"], v.rounds() - rounds, res["invalidated"]), (True, 0, []), res)

    def test_resume_still_verifies_a_published_unit_that_has_not_landed(self) -> None:
        for name, landing in (("open", None), ("queued", "queued"), ("refused", "refused")):
            with self.subTest(name), _verify() as v:
                ws, head = self._published(v)
                if landing:
                    self._landing(v, ws, "land_change", landing, head)
                self.assertEqual(self._resume(v, ws, 0), [], "its direct round still counts while nothing is bound")
                self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
                got = self._resumed(v, ws)
                self.assertEqual([got[k] for k in ("stage", "base_branch", "base_sha", "head_sha", "unit")],
                                 ["unit", "integ", v.integ, head, "p"])

    def test_only_a_publication_of_this_workstream_or_of_none_links_its_branch(self) -> None:
        from factonio.orchestrator.pause_owner import published_changes

        with _verify() as v:
            for ws, result in ((v.ws, "published"), ("", "published"), ("other", "published"), (v.ws, "refused")):
                self._landing(v, ws, "publish_change", result, v.unit[1], branch=f"{ws or 'none'}-{result}")
            links = {f["head_branch"]: (f["repo"], f["pr_number"], f["head_sha"]) for f in published_changes(v.ws, v.fx.slug)}
            self.assertEqual(links, dict.fromkeys((f"{v.ws}-published", "none-published"), ("acme/app", 7, v.unit[1])))

    def test_a_rerun_of_a_bound_round_compares_the_local_base_it_reviewed(self) -> None:
        from factonio.orchestrator.specialist_rerun import rerun_specialist

        with _verify(reviewers=POLICY) as v:
            tip = v.fx.advance("origin", "main", "newer", start="main")
            _git(v.fx.checkout, "fetch", "-q", str(v.fx.bares["origin"]), "main")
            _git(v.fx.checkout, "merge", "-q", "--ff-only", tip)
            self.assertEqual(_git(v.fx.checkout, "rev-parse", "origin/main"), v.fx.main, "the tracking ref is stale")
            res = v.verify("integ", "main")
            v.finish(res, "reject")
            ask = {"repo": "acme/app", "workstream": v.ws, "change_id": "integ", "round_id": res["round_id"],
                   "expected_attempt": 1, "why": "look again"}
            again = rerun_specialist({**ask, "reviewer_id": "sdk"}, actor="cli")
            first = next(r["card_id"] for r in res["specialists"]["reviewers"] if r["id"] == "sdk")
            self.assertEqual(v.fx.card(again["card_id"]).body, v.fx.card(first).body, "the same base commit and stage")
            self.assertIn(f"diff {tip}...{v.integ}", v.fx.card(first).body)
            v.commit("main", "moved")
            with self.assertRaisesRegex(ValueError, "base commit is .* now, not the reviewed"):
                rerun_specialist({**ask, "reviewer_id": "docs"}, actor="cli")

    def test_resume_names_an_interrupted_combined_round(self) -> None:
        def steps(v: _Verify) -> list[str]:
            return self._resume(v, v.ws, 0)

        with _verify() as v:
            v.finish(v.verify("integ", "main"), only=1)
            [step] = steps(v)
            self.assertIn("verify 'integ' against 'main' again", step)
            self.assertIsNotNone(v.proof("integ", "main"))
            v.finish(v.verify("integ", "main"))
            self.assertIsNone(v.proof("integ", "main"))
            self.assertEqual(steps(v), [], "the newest combined round completed")
            v.verify("integ", "main", has_ui=True)
            self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)
            self.assertEqual(steps(v), [], "no combined round is due without the binding")

    def test_an_unbound_workstream_keeps_its_direct_round(self) -> None:
        with _verify(reviewers=POLICY) as v:
            ws, _, head = v.plain()
            res = v.verify("plain", None, ws=ws)
            evidence = _trail_rows("spawn_verify")[0]["evidence"]
            self.assertEqual([evidence[k] for k in PROVENANCE[:4]], ["direct", "unit", v.fx.main, None])
            self.assertFalse({"stage", "round_id"} & res.keys(), "a direct result is unchanged")
            body = v.fx.card(res["verify_code_task_id"]).body
            self.assertIn(f"against `origin/main`, pinned to its commit when this round was created (do not `git fetch` "
                          f"or use a newer base):\n```sh\ngit -C {v.fx.checkout} diff {v.fx.main}...{head}", body)
            self.assertNotIn("Verification stage", body)
            self.assertEqual(len(res["specialist_cards"]), 2)
            self.assertEqual(v.verify("plain", None, ws=ws, rigor="standard")["rigor"], "standard")
            v.finish(res)
            self.assertIsNone(v.proof("plain", "main", ws))


class TestIntegrationVerifyGuard(unittest.TestCase):
    def _refused(self, v: _Verify, message: str, *args: Any, **kw: Any) -> None:
        """The request creates no Card, round or receipt."""
        before = len(v.fx.cards()), v.rounds(), len(_receipts())
        with self.assertRaisesRegex((ValueError, StateUnknown), message):
            v.verify(*args, **kw)
        self.assertEqual((len(v.fx.cards()), v.rounds(), len(_receipts())), before)

    def test_a_request_that_is_neither_stage_starts_nothing(self) -> None:
        with _verify() as v:
            _git(v.fx.checkout, "branch", "other", "main")
            for mechanical_only in (False, True):
                kw: dict[str, Any] = {"mechanical_only": mechanical_only}
                self._refused(v, "base_branch='integ'", None, "main", unit="one", **kw)
                self._refused(v, "base_branch='integ'", None, "other", **kw)
                self._refused(v, "only against the default branch 'main'", "integ", "other", **kw)
                self._refused(v, "covers the whole Workstream; omit unit", "integ", "main", unit="one", **kw)
                self._refused(v, "base_branch='integ'", "main", "integ", **kw)

    def test_work_of_another_workstream_is_never_verified_under_this_one(self) -> None:
        with _verify() as v:
            plain = str(v.fx.start("Plain", integration_branch=None)["workstream"])
            self._refused(v, f"belongs to Workstream '{v.ws}'", None, "main", ws=plain)
            self._refused(v, f"belongs to Workstream '{v.ws}'", "integ", "main", ws=plain)
            second = str(v.fx.start("Second")["workstream"])
            self._refused(v, f"is the work of Workstream '{v.ws}'", ws=second)

    def test_an_unknown_binding_or_missing_base_starts_nothing(self) -> None:
        with _verify() as v:
            _git(v.fx.checkout, "update-ref", "-d", "refs/heads/integ")
            self._refused(v, "local base branch 'integ' does not exist")
            _git(v.fx.checkout, "update-ref", "refs/heads/integ", v.integ)
            self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)
            _bind_raw(v.fx, v.ws, "[]")
            self._refused(v, "cannot be established")
            self._refused(v, "cannot be established", "integ", "main")

    def test_the_combined_stage_needs_the_live_upstream_default(self) -> None:
        with _verify() as v:
            tip = v.fx.advance("origin", "main", "newer", start="main")
            self._refused(v, f"bring local 'main' to {tip}", "integ", "main")
            v.fx.offline.add("origin")
            self._refused(v, "cannot be read from origin", "integ", "main")
            v.fx.offline.clear()
            _git(v.fx.checkout, "fetch", "-q", str(v.fx.bares["origin"]), "main")
            _git(v.fx.checkout, "merge", "-q", "--ff-only", tip)
            res = v.verify("integ", "main")
            self.assertEqual(res["base_sha"], tip)
            v.finish(res)
            self.assertIsNone(v.proof("integ", "main"))
            v.fx.advance("origin", "main", "newest")
            self.assertIn("upstream is at", str(v.proof("integ", "main")))

    def test_failed_mechanical_verification_starts_no_round_at_either_stage(self) -> None:
        with _verify() as v:
            for branch, base in ((None, "integ"), ("integ", "main")):
                with self.subTest(base=base):
                    cards = len(v.fx.cards())
                    res = v.verify(branch, base, run_mechanical_checks_fn=_checks("fail"))
                    self.assertEqual((res["ok"], res["blocked_by"]), (False, "mechanical_verification"))
                    self.assertEqual((len(v.fx.cards()), v.rounds()), (cards, 0))

    def test_a_mechanical_only_run_is_no_proof(self) -> None:
        with _verify("high") as v:
            res = v.verify(mechanical_only=True)
            self.assertEqual((res["ok"], res["spawned_cards"], v.rounds()), (True, [], 0))
            self.assertIsNone(_receipts()[0]["evidence"]["round_id"])
            self.assertIn("Not locally verified", str(v.proof()))

    def test_a_pass_never_stands_in_after_the_base_moved(self) -> None:
        with _verify() as v:
            v.finish(v.verify())
            self.assertIsNone(v.proof())
            v.commit("integ", "another unit")
            self.assertIn("no longer at the commit it compared", str(v.proof()))
            again = v.verify()
            self.assertEqual((again["base_sha"], again["mechanical_verify"]["reused"]), (v.fx.ref("integ"), False))
            v.finish(again)
            self.assertIsNone(v.proof())

    def test_a_pass_never_outlives_a_binding_change_even_back_to_the_same_terms(self) -> None:
        with _verify(reviewers=POLICY) as v:
            v.finish(v.verify())
            combined = v.verify("integ", "main")
            v.finish(combined)
            for flags in (("--clear",), ("--set", "integ")):
                self.assertEqual(_run("integration-branch", v.ws, *flags)[0], 0)
                for branch, base in ((None, "integ"), ("integ", "main")):
                    with self.subTest(flags=flags, base=base):
                        self.assertIn("does not count", str(v.proof(branch, base)))
                self.assertEqual(v.review(v.unit[0], "integ")["state"], "blocked", "the exemption ended with the binding")
            again = v.verify()
            self.assertEqual((again["mechanical_verify"]["reused"], again.get("round_reused")), (False, None))
            v.finish(again)
            self.assertIsNone(v.proof())

    def test_a_round_answers_only_for_its_own_branch_base_and_workstream(self) -> None:
        with _verify() as v:
            v.finish(v.verify())
            second = str(v.fx.start("Second")["workstream"])
            self.assertIsNotNone(v.proof("integ", "main"))
            self.assertIsNotNone(v.proof(base="main"))
            self.assertIsNotNone(v.proof(ws=second))
            other = v.commit(v.fx.build(v.ws, "two")["branch_name"], "two")
            self.assertIsNotNone(v.proof(other[0]))

    def test_a_direct_pass_from_before_the_binding_proves_neither_stage(self) -> None:
        with _verify() as v:
            ws = str(v.fx.start("Plain", integration_branch=None)["workstream"])
            write_spec(ws)
            _git(v.fx.checkout, "branch", "plain", "main")
            v.commit("plain", "plain")
            v.finish(v.verify("plain", ws=ws))
            self.assertIsNone(v.proof("plain", ws=ws))
            self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
            self.assertIn("it proves stage direct, not unit", str(v.proof("plain", ws=ws)))

    def test_a_round_needs_its_own_current_passing_receipt_and_the_repository_rigor(self) -> None:
        with _verify() as v:
            v.finish(v.verify())
            _set_repo_field(v.fx.slug, default_rigor="high")
            self.assertIn("high-rigor", str(v.proof()))
            _set_repo_field(v.fx.slug, default_rigor="standard")
            self.assertIsNone(v.proof())
            row = _receipts()[0]
            self._log_failed(v, row, supersedes_id=row["id"])
            self.assertIn("superseded or not passing", str(v.proof()))

    def test_only_a_failing_receipt_of_its_own_scope_refuses_a_proven_round(self) -> None:
        with _verify() as v:
            second = str(v.fx.start("Second")["workstream"])
            failed: dict[str, Any] = {"mechanical_only": True, "run_mechanical_checks_fn": _checks("fail")}
            unit, combined = v.verify(), v.verify("integ", "main")
            v.finish(unit)
            v.finish(combined)
            self.assertFalse(v.verify("integ", "main", ws=second, **failed)["ok"])
            self.assertFalse(v.verify(unit=None, **failed)["ok"])
            self.assertIsNone(v.proof("integ", "main"), "another Workstream's receipt")
            self.assertIsNone(v.proof(), "a receipt of no Unit")
            for branch, base, res in (("integ", "main", combined), (None, "integ", unit)):
                own = next(r for r in _receipts() if r["id"] == res["mechanical_verify_decision_id"])
                self._log_failed(v, own)
                self.assertIn("does not pass", str(v.proof(branch, base)))

    def _log_failed(self, v: _Verify, row: dict[str, Any], **kw: Any) -> None:
        """A failing receipt of the same scope as ``row``, recorded now."""
        from factonio.trail import log_decision

        log_decision("mechanical_verify", workstream=v.ws, repo_slug=v.fx.slug, phase="verify", result="fail",
                     evidence={**row["evidence"], "status": "fail", "ok": False}, **kw)

    def test_a_rejected_or_incomplete_newer_round_never_revives_the_older_pass(self) -> None:
        with _verify() as v:
            v.finish(v.verify())
            newer = v.verify(has_ui=True)
            self.assertIsNotNone(v.proof(), "it is still open")
            v.finish(newer, "reject")
            self.assertIn("reject", str(v.proof()))

    def test_what_changes_while_the_checks_run_is_never_a_passing_receipt(self) -> None:
        def cleared(v: _Verify) -> None:
            self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)

        for name, change in (("base", lambda v: v.commit("integ", "raced")), ("binding", cleared)):
            with self.subTest(name), _verify() as v:
                res = v.verify(run_mechanical_checks_fn=_checks(during=lambda v=v, change=change: change(v)))
                self.assertEqual((res["ok"], res["mechanical_verify_status"], v.rounds()), (False, "fail", 0))
                self.assertIn("meanwhile", " ".join(res["public_errors"]))
                self.assertEqual(_receipts()[0]["result"], "fail")

    def test_what_changes_before_the_cards_starts_no_round(self) -> None:
        with _verify() as v:
            cards = len(v.fx.cards())

            def raced(*args: Any, **kw: Any) -> None:
                self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)

            with mock.patch("factonio.orchestrator.verify.specialist_plan", side_effect=raced), \
                    self.assertRaisesRegex(ValueError, "created no Cards.* changed meanwhile"):
                v.verify()
            self.assertEqual((len(v.fx.cards()), v.rounds()), (cards, 0))


class TestIntegrationVerifyGuardCore(unittest.TestCase):
    """`verify_stage`, `route_problem` and `proof_problem` alone."""

    BIND = dt.DeliveryBinding("bound", "ws", "integ", "d_1", "app", decision="d_1", fork_repo="me/app")
    ASK: dict[str, Any] = {"workstream": "ws", "repo_slug": "app", "default_branch": "main", "branch": "unit",
                           "base_branch": "integ", "unit": "one"}
    UNIT = dt.VerifyStage("unit", "d_1", "integ")

    def test_only_the_two_exact_pairs_are_a_bound_stage(self) -> None:
        self.assertEqual(dt.verify_stage(self.BIND, **self.ASK), self.UNIT)
        combined = {**self.ASK, "branch": "integ", "base_branch": "main", "unit": None}
        self.assertEqual(dt.verify_stage(self.BIND, **combined), dt.VerifyStage("combined", "d_1", "main"))
        for change, why in (({"base_branch": "main"}, "verify a Unit branch"), ({"branch": "main"}, "verify a Unit branch"),
                            ({"workstream": "x"}, "belongs to Workstream 'ws'"), ({"repo_slug": "x"}, "another Repository"),
                            ({"default_branch": "integ"}, "is the default branch"),
                            ({**combined, "base_branch": "dev"}, "only against the default branch"),
                            ({**combined, "unit": "one"}, "omit unit")):
            with self.subTest(change), self.assertRaisesRegex(ValueError, why):
                dt.verify_stage(self.BIND, **{**self.ASK, **change})
        with self.assertRaisesRegex(ValueError, "unusable"):
            dt.verify_stage(dataclasses.replace(self.BIND, branch=None), **self.ASK)

    def test_an_unbound_workstream_and_a_numbered_change_are_direct(self) -> None:
        self.assertEqual(dt.verify_stage(dt.DeliveryBinding("unbound", "ws", revision="r_1"), **self.ASK), dt.VerifyStage())
        cleared = dt.DeliveryBinding("unbound", "ws", revision="r_1", decision="d_2")
        self.assertEqual(dt.verify_stage(cleared, **self.ASK), dt.VerifyStage(binding_revision="r_1"))
        change = {**self.ASK, "branch": None, "base_branch": None}
        self.assertEqual(dt.verify_stage(self.BIND, **change), dt.VerifyStage(binding_revision="d_1"))
        with self.assertRaisesRegex(ValueError, "belongs to Workstream"):
            dt.verify_stage(self.BIND, **{**change, "workstream": "x"})

    def test_a_record_proves_only_the_stage_binding_and_base_it_names(self) -> None:
        now = dataclasses.replace(self.UNIT, base_sha="a")
        record: dict[str, Any] = dt.VerifyRound(now, "d_9").provenance("ignored")
        self.assertEqual(record, {"stage": "unit", "scope": "unit", "base_sha": "a", "binding_revision": "d_1",
                                  "round_id": "d_9"})
        self.assertIsNone(dt.proof_problem(record, now))
        for change, why in (({"stage": "combined"}, "it proves stage combined, not unit"),
                            ({"stage": None}, "it proves stage direct, not unit"),
                            ({"binding_revision": "d_0"}, "changed since"), ({"base_sha": "b"}, "no longer at the commit")):
            with self.subTest(change):
                self.assertIn(why, str(dt.proof_problem({**record, **change}, now)))
        self.assertIsNone(dt.route_problem({**record, "base_sha": "b"}, now))
        self.assertIsNotNone(dt.proof_problem({**record, "base_sha": None}, self.UNIT), "no current base commit")

    def test_resume_starts_one_combined_round_and_never_behind_a_newer_one(self) -> None:
        from factonio.verification.pause import resume_plan

        old, new = "a" * 40, "b" * 40
        builds = [{"card_id": f"t_{u}", "repo": "r", "branch": "integ", "unit": u, "recorded_head": h, "completed_at": at}
                  for u, h, at in (("q", new, "2026-01-02"), ("p", old, "2026-01-01"))]
        combined = {"repo": "r", "branch": "integ", "unit": None, "head_sha": new, "stage": "combined", "ts": "2026-01-03",
                    "binding_revision": "d_1", "base_branch": "main", "complete": True, "card_ids": []}

        def plan(builds: list[dict[str, Any]], *rounds: dict[str, Any], bind: Any = self.BIND) -> tuple[list[Any], int]:
            got = resume_plan({"pending_decisions": 0, "binding": bind, "builds": builds, "rounds": rounds,
                               "completed": [r for r in rounds if r["complete"]]})
            return [(s["card_id"], s["unit"], s["head_sha"]) for s in got["start"]], len(got["next_steps"])

        self.assertEqual(plan(builds), ([("t_q", None, new)], 0), "one round for the whole Workstream")
        self.assertEqual(plan(builds[1:], combined), ([], 0), "the branch was verified at a newer head")
        self.assertEqual(plan(builds[1:], {**combined, "complete": False}), ([], 1), "interrupted at a newer head")
        start = [("t_p", None, old)]
        self.assertEqual(plan(builds[1:], {**combined, "ts": "2025-12-31"}), (start, 0), "before the Build finished")
        self.assertEqual(plan(builds[1:], {**combined, "binding_revision": "d_0"}), (start, 0), "of an older binding")
        self.assertEqual(plan([], {**combined, "binding_revision": "d_0"}), ([], 1), "nothing else can start it")
        unknown = dataclasses.replace(self.BIND, state="unknown")
        settled = {**combined, "unit": "q", "stage": "unit", "binding_revision": "d_0"}
        self.assertEqual(plan(builds[:1], settled, bind=unknown), ([], 0), "an unknown binding compares nothing")

    def test_a_local_build_landed_only_as_the_change_of_its_exact_branch_and_head(self) -> None:
        from factonio.verification.pause import is_landed, needs_live_head, resume_plan

        head, other = "a" * 40, "b" * 40
        build: dict[str, Any] = {"card_id": "t", "repo": "acme/app", "branch": "f", "unit": "p", "recorded_head": head}
        link = {"repo": "Acme/App", "pr_number": 7, "head_branch": "f", "head_sha": head.upper()}
        landed = [{"repo": "acme/app", "pr_number": 7}]
        self.assertTrue(is_landed(build, landed, [link]))
        self.assertTrue(is_landed({**build, "recorded_head": None, "live_head": head}, landed, [link]))
        facts = {"pending_decisions": 0, "builds": [build], "landed": landed, "published": [link]}
        self.assertEqual((resume_plan(facts)["start"], needs_live_head(build, facts)), ([], False))
        for change in ({"repo": "acme/web"}, {"pr_number": 8}, {"pr_number": None}, {"head_branch": "g"}, {"head_sha": other},
                       {"head_sha": None}):
            with self.subTest(change):
                self.assertFalse(is_landed(build, landed, [{**link, **change}]))
        self.assertFalse(is_landed({**build, "recorded_head": other}, landed, [link]), "later work on that branch")
        self.assertFalse(is_landed({**build, "recorded_head": None}, landed, [{**link, "head_sha": None}]), "no known head")
        self.assertFalse(is_landed({**build, "branch": None}, landed, [{**link, "head_branch": None}]), "no target")
        self.assertFalse(is_landed(build, [], [link]), "published, not merged")

    def test_a_direct_record_keeps_counting_unless_the_binding_changed(self) -> None:
        now = dt.VerifyStage()
        self.assertFalse(now.bound)
        self.assertTrue(self.UNIT.bound)
        self.assertIsNone(dt.proof_problem({}, now), "recorded before provenance")
        record = dt.VerifyRound(now).provenance("c")
        self.assertEqual((record["base_sha"], record["scope"], record["round_id"]), ("c", "unit", None))
        self.assertIsNone(dt.proof_problem({**record, "base_sha": "d"}, now))
        self.assertIsNotNone(dt.proof_problem(record, dt.VerifyStage(binding_revision="r_1")))
        self.assertIsNotNone(dt.proof_problem({**record, "stage": "unit"}, now))
        self.assertEqual(dt.VerifyRound(dt.VerifyStage("combined")).provenance(None)["scope"], "workstream")
