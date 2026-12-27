"""The Dashboard of a Workstream that delivers through an integration branch: what the ``/v2`` reads show of its two targets, and
the publish, land and gate refresh pinned to one of them. ``-k DashboardTargetsFlow`` is normal use,
``-k DashboardTargetsGuard`` refusal, races and partial failure.

Real Git histories, offline: the in-memory GitHub or GitLab of `test_upstream_release` serves the fork and the upstream, whose
Changes are both numbered from 7. A push to the upstream fails the test."""

from __future__ import annotations

import contextlib
import functools
import itertools
import json
import sqlite3
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from factonio import repos
from factonio.repos import repo_origin
from tests._env import WORKER_ORIGINS, worker_origin
from tests._repo_fixtures import _git, _set_repo_field, _trail_rows
from tests.test_fork_publish import _failed, _fork, _losing, FORGES
from tests.test_fork_registration import _client
from tests.test_integration_verify import _checks, PANEL
from tests.test_integration_workflow import SECRET
from tests.test_upstream_release import _Release

API = "/api/plugins/factonio"
FIELDS = ("integration_remote", "integration_repo", "integration_branch", "integration_publish_policy",
          "integration_merge_policy", "binding_revision", "integration_state")
SCOPE = ("target", "target_repo", "base_branch", "binding_revision")
KINDS = ("publish_change", "land_change")


class _Board(_Release):
    """A `_Release` that the owner delivers from the Dashboard alone."""

    client: Any

    def get(self, path: str, status: int = 200) -> Any:
        res = self.client.get(f"{API}{path}")
        assert res.status_code == status, (path, res.status_code, res.text)
        return res.json()

    def post(self, path: str, body: Any) -> tuple[int, Any]:
        res = self.client.post(f"{API}{path}", json=body)
        return res.status_code, res.json()

    def verify(self, *args: Any, **kw: Any) -> dict[str, Any]:
        """A round whose Mechanical Verification passed: the hooks themselves are no matter of the Dashboard."""
        return super().verify(*args, **{"run_mechanical_checks_fn": _checks(), **kw})

    def upstream_round(self, verdict: Optional[str] = "pass", **kw: Any) -> dict[str, Any]:
        return super().upstream_round(verdict, **{"run_mechanical_checks_fn": _checks(), **kw})

    def built(self, card: str, branch: str, sha: str, base: str) -> None:
        """The handoff of a local-only Build."""
        self.fx.finish(card, phase="build", publish_policy="ask", repo=self.upstream, branch=branch, base_branch=base, head_sha=sha,
                       pr_title="Add one", pr_body="why")

    def detail(self) -> dict[str, Any]:
        return dict(self.get(f"/v2/workstreams/{self.ws}"))

    def look(self) -> None:
        """What `POST /v2/refresh` does in the background: read the remote branches that the open deliveries rest on."""
        from factonio.projections.workstreams import load_views
        from factonio.repos.publish_remote import recheck_base

        for target in load_views(only=self.ws)[0][1]["publish_targets"]:
            recheck_base(target)

    def offers(self, *, enabled: bool = True) -> list[dict[str, Any]]:
        """The delivery actions of the detail; the enabled ones are exactly those of the Inbox."""
        detail = self.detail()
        served = [a for owner in (*detail["units"], detail) for a in owner["actions"] if a["kind"] in KINDS]
        inbox = [a for i in self.get("/v2/inbox")["items"] if i["workstream"] == self.ws for a in i["actions"] if a["kind"] in KINDS]
        ready = [a for a in served if a["enabled"]]
        assert sorted(map(json.dumps, inbox)) == sorted(map(json.dumps, ready)), (inbox, ready)
        return ready if enabled else served

    def offer(self, label: str) -> dict[str, Any]:
        self.look()
        found = self.offers()
        assert [a["label"] for a in found] == [label], (label, self.offers(enabled=False), self.detail()["units"])
        return found[0]

    def refresh(self, number: int, scope: dict[str, Any], **over: Any) -> tuple[int, Any]:
        return self.post(f"/changes/{self.fx.slug}/{number}/refresh-gate", {
            "workstream": self.ws, **{k: scope[k] for k in SCOPE}, **over})

    def confirm(self, action: dict[str, Any], **over: Any) -> tuple[int, Any]:
        body = {**action["pins"], "confirmed": True, **over}
        return self.post(action["endpoint"].removeprefix(API), {k: v for k, v in body.items() if v is not None})

    def done(self, label: str) -> dict[str, Any]:
        """Confirm the one offered action ``label``."""
        status, res = self.confirm(self.offer(label))
        assert status == 200, res
        return dict(res)

    def ready_to_land(self) -> dict[str, Any]:
        """Publish the Unit on the fork, read its gate there, and return the landing on offer."""
        return self.published(self.offer("Publish to fork"))

    def published(self, published: dict[str, Any]) -> dict[str, Any]:
        assert self.confirm(published)[0] == 200
        assert self.refresh(7, published["pins"])[0] == 200
        return self.offer("Land on fork")

    def ready_to_release(self) -> dict[str, Any]:
        """Deliver the Unit, verify the combined branch, and return its publication on offer."""
        return self.landed(self.ready_to_land())

    def deliver_unit(self, number: int = 7, base: str = "integ") -> None:
        """The Unit goes to the fork as Change ``number`` and lands there, as setup: by the agent, under policy ``auto``."""
        policies = ("integration_publish_policy", "integration_merge_policy")
        _set_repo_field(self.fx.slug, **dict.fromkeys(policies, "auto"))
        unit = {"target": "integration", "expected_head_sha": self.unit[1]}
        made = self.publish(**unit, from_integration=None, branch=self.unit[0])
        assert (made["published"], made["change_id"]) == (True, number), made
        landed = self.land(**unit, change_id=number)
        assert landed["merged"], landed
        _set_repo_field(self.fx.slug, **dict.fromkeys(policies, "ask"))
        self.follow(base)

    def deliver(self, name: str, number: int, base: str = "integ") -> None:
        """Another Unit, built, verified and landed on ``base`` of the fork as its Change ``number``."""
        build = self.fx.build(self.ws, name)
        self.unit = self.commit(build["branch_name"], name)
        self.built(build["task_id"], *self.unit, base)
        self.finish(self.verify(self.unit[0], base, unit=name))
        self.deliver_unit(number, base)

    def own_commit(self, text: str = "own", base: str = "integ") -> None:
        """The owner commits to ``base`` on the fork itself, so its head is no Unit's commit."""
        _git(self.fx.seed, "fetch", "-q", "fork")
        self.head = self.fx.advance("fork", base, text, start=f"fork/{base}")
        self.follow(base)

    def follow(self, base: str) -> None:
        """The owner brings the local branches to where the fork's ``base`` and the upstream are."""
        _git(self.fx.checkout, "fetch", "-q", str(self.fx.bares["fork"]), f"+{base}:{base}")
        _git(self.fx.checkout, "fetch", "-q", str(self.fx.bares["origin"]), "+main:refs/remotes/origin/main")
        _git(self.fx.checkout, "merge", "-q", "--ff-only", "origin/main")

    def release(self, base: str = "integ") -> dict[str, Any]:
        """Verify and publish ``base`` upstream; the pins of that release."""
        self.follow(base)
        self.head = self.fork(base)
        self.finish(self.verify(base, "main"))
        publish = self.offer("Publish upstream")
        assert self.confirm(publish)[0] == 200
        return dict(publish["pins"])

    def merged_upstream(self, number: int, pins: dict[str, Any], into: str = "main") -> None:
        """Somebody merges upstream Change ``number`` on the forge, ``into`` that branch, and its gate is read."""
        self._ask(self.upstream)
        change = self.changes[number - 7]
        change["base"] = into
        self.merge(change)
        assert self.refresh(number, pins)[0] == 200

    def landed(self, land: dict[str, Any]) -> dict[str, Any]:
        assert self.confirm(land)[0] == 200
        self.head = self.fork("integ")
        self.pull()
        self.combined()
        return self.offer("Publish upstream")


_signed_in = functools.cache(_client)  # it holds no state of a case


def _remotes_once() -> Callable[..., Any]:
    """Each delivery asks Git over and over which remotes the checkout has. Until its config changes the answer is the same."""
    ask, known = repo_origin._git_query, dict[Any, Any]()

    def query(checkout: Path, *args: str) -> Any:
        key = checkout, args, (checkout / ".git" / "config").read_bytes()
        if key not in known:
            known[key] = ask(checkout, *args)
        return known[key]

    return query


@contextlib.contextmanager
def _board(config: dict[str, str] = FORGES["github"], *, present: bool = True, verified: bool = True, **policies: str
           ) -> Iterator[_Board]:
    """A forge that is down stays down, so no read of it waits before it tries again."""
    fields = ("publish_policy", "merge_policy", "integration_publish_policy", "integration_merge_policy")
    with _fork(config, present=present, verified=verified, kind=_Board) as v, mock.patch("factonio.repos._run_gh", v.forge), \
            mock.patch("factonio.repos._graphql_sleep"), mock.patch.object(repo_origin, "_git_query", _remotes_once()):
        v.built(v.build(), *v.unit, "integ")
        v.client, signed_in = _signed_in()
        v.client.headers.update(signed_in)
        _set_repo_field(v.fx.slug, **{f: policies.get(f, "ask") for f in fields})
        yield v


@contextlib.contextmanager
def _one_second() -> Iterator[None]:
    """The forge says of every merge that it happened in the same second."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mock.patch("tests.test_fork_land._now", return_value=now), mock.patch("tests.test_upstream_release._now", return_value=now):
        yield


def _effects(v: _Board) -> tuple[Any, ...]:
    return v.fx.remotes(), len(v.pushes), len(v.creates), len(v.merges)


class _Case(unittest.TestCase):
    def _refused(self, v: _Board, status: int, action: dict[str, Any], **over: Any) -> Any:
        """A confirmed request that did nothing anywhere and says so without a secret or a local path."""
        before = _effects(v)
        got, res = v.confirm(action, **over)
        self.assertEqual((got, _effects(v)), (status, before), (over, res))
        self._safe(v, res)
        return res["detail"]

    def _plan(self, v: _Board, units: int = 1) -> None:
        define = [c for c in v.fx.cards() if "[define]" in c.title][-1]
        v.fx.finish(define.id, planned_units=units, phase="define", workstream=v.ws)

    def _safe(self, v: _Board, body: Any) -> None:
        text = json.dumps(body)
        for secret in (SECRET, str(v.fx.home), "Traceback"):
            self.assertNotIn(secret, text)

    def _bind(self, v: _Board, branch: Optional[str]) -> None:
        """The owner sets or clears the integration branch."""
        from factonio.orchestrator.integration_change import change_integration_branch

        self.assertTrue(change_integration_branch(v.ws, branch, actor="cli")["changed"])

    def _states(self, v: _Board) -> tuple[list[str], str, bool]:
        """The Units, the release and whether the Workstream is finished, once detail, list and Work index agree."""
        detail = v.detail()
        (row,) = [r for r in v.get("/v2/workstreams")["workstreams"] if r["workstream"] == v.ws]
        (shown,) = [r for g in v.get("/v2/work/active")["groups"] for r in g["rows"] if r["workstream"] == v.ws]
        self.assertEqual((row["finished"], shown["status_label"] == "Finished"), (detail["finished"],) * 2, shown)
        return [u["state"] for u in detail["units"]], detail["release"]["state"], detail["finished"]

    def _finished(self, v: _Board) -> bool:
        return self._states(v)[2]

    def _merged_outside(self, v: _Board, number: int = 7) -> None:
        """Somebody merges Change ``number`` of the fork on the forge."""
        v._ask(v.home)
        v.merge(v.changes[number - 7])

    def _to_publish(self, v: _Board) -> list[dict[str, Any]]:
        return [a for a in v.offers(enabled=False) if a["kind"] == "publish_change"]


class TestDashboardTargetsFlow(_Case):
    def test_the_owner_delivers_a_unit_and_its_release_of_the_same_number_from_the_dashboard(self) -> None:
        from factonio.trail.gate_snapshots import read_gate_snapshot

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                fork, up = config["fork_repo"], v.upstream
                binding = v.fx.status(v.ws)["binding_revision"]
                action = v.offer("Publish to fork")
                self.assertEqual(action["terms"], {
                    "source_repo": fork, "source_branch": v.unit[0], "target": "integration", "target_repo": fork,
                    "base_branch": "integ", "head_sha": v.unit[1], "creates_base": False, "change_id": None, "method": None})
                self.assertEqual({k: action["pins"][k] for k in (*SCOPE, "expected_head_sha", "from_integration", "repo", "workstream")}, {
                    "target": "integration", "target_repo": fork, "base_branch": "integ", "binding_revision": binding,
                    "expected_head_sha": v.unit[1], "from_integration": False, "repo": v.fx.slug, "workstream": v.ws})
                for said in (fork, v.unit[0], "integ", v.unit[1]):
                    self.assertIn(said, action["consequence_label"])
                status, res = v.confirm(action)
                self.assertEqual((status, res["published"], res["pushed"], res["target"], res["target_repo"], res["binding_revision"]),
                                 (200, True, True, "integration", fork, binding), res)
                self.assertEqual((v.fork(v.unit[0]), len(v.creates)), (v.unit[1], 1))

                self.assertEqual(v.offers(), [])  # its gate was not read yet
                status, read = v.refresh(7, action["pins"], expected_head_sha=v.unit[1])
                self.assertEqual((status, read["ok"], read["head_sha_matches"], read["snapshot"]["target_repo"]), (200, True, True, fork))
                land = v.offer("Land on fork")
                self.assertEqual((land["terms"]["change_id"], land["terms"]["target_repo"], land["terms"]["head_sha"]), (7, fork, v.unit[1]))
                self.assertIn(land["terms"]["method"], land["consequence_label"])
                status, res = v.confirm(land)
                self.assertEqual((status, res["merged"], res["target_repo"], len(v.merges)), (200, True, fork, 1), res)
                self.assertIn("local_synced", res)

                detail = v.detail()
                (unit,) = detail["units"]
                self.assertEqual((unit["state"], unit["change"]["state"], unit["change"]["target_repo"]), ("merged", "merged", fork))
                self.assertEqual((detail["release"]["state"], detail["release"]["review"]), ("waiting", None))
                self.assertNotEqual(detail["status"], "done")
                self.assertEqual(v.offers(), [])

                v.head = v.fork("integ")
                v.pull()
                v.combined()
                release = v.offer("Publish upstream")
                self.assertEqual(release["terms"], {
                    "source_repo": fork, "source_branch": "integ", "target": "upstream", "target_repo": up, "base_branch": "main",
                    "head_sha": v.head, "creates_base": False, "change_id": None, "method": None})
                self.assertEqual([u["key"] for u in v.detail()["units"]], [unit["key"]])  # the release is no second Unit
                pushes = len(v.pushes)
                status, res = v.confirm(release)
                self.assertEqual((status, res["published"], res["pushed"], res["target_repo"], len(v.pushes)), (200, True, False, up, pushes), res)

                on_fork = read_gate_snapshot(v.fx.slug, 7, fork)  # Change 7 of the one target is never that of the other
                self.assertIsNone(read_gate_snapshot(v.fx.slug, 7))
                self.assertEqual(v.refresh(7, release["pins"])[0], 200)
                upstream = read_gate_snapshot(v.fx.slug, 7)
                assert on_fork is not None and upstream is not None
                self.assertEqual(read_gate_snapshot(v.fx.slug, 7, fork), on_fork)
                self.assertEqual((on_fork["head_sha"], upstream["head_sha"]), (v.unit[1], v.head))
                v.upstream_round()
                self.assertEqual(v.refresh(7, release["pins"])[0], 200)
                detail = v.detail()
                self.assertEqual((detail["units"][0]["state"], detail["release"]["state"]), ("merged", "published"))
                v._ask(v.home)
                self.assertEqual((detail["units"][0]["change"]["url"], detail["release"]["review"]["change"]["target_repo"]),
                                 (v.url(v.changes[0]), None))
                land = v.offer("Land #7")
                self.assertEqual((land["terms"]["target_repo"], land["terms"]["head_sha"]), (up, v.head))
                status, res = v.confirm(land)
                self.assertEqual((status, res["merged"], res["target_repo"], v.released["state"]), (200, True, up, "merged"), res)
                self.assertEqual(v.offers(), [])
                self.assertEqual((v.detail()["release"]["state"], len(v.detail()["units"])), ("merged", 1))

    def test_the_reads_agree_with_named_status_and_registration(self) -> None:
        with _board() as v:
            named = v.fx.status(v.ws)
            detail = v.detail()
            (row,) = [r for r in v.get("/v2/workstreams")["workstreams"] if r["workstream"] == v.ws]
            for shown in (detail, row):
                self.assertEqual({k: shown[k] for k in FIELDS}, {k: named[k] for k in FIELDS})
            self.assertEqual((detail["integration_state"], detail["integration_branch"]), ("bound", "integ"))
            _set_repo_field(v.fx.slug, integration_merge_policy="sometimes", integration_publish_policy=None)
            (listed,), one = v.get("/v2/repos")["repos"], v.get(f"/v2/repos/{v.fx.slug}")
            for shown in (listed, one):
                self.assertEqual((shown["integration_remote"], shown["integration_repo"], shown["integration_supported"]),
                                 ("fork", "me/app", True))
                for name in ("integration_publish_policy", "integration_merge_policy"):
                    self.assertEqual(set(shown[name]), {"value", "inherited", "effective", "source"})
                    self.assertNotEqual(shown[name]["effective"], "auto")
            self.assertEqual({k: listed[k] for k in listed if k.startswith("integration")}, {k: one[k] for k in one if k.startswith("integration")})
            self._safe(v, [detail, row, listed, one])
            _set_repo_field(v.fx.slug, forge="local")
            self.assertIs(v.get("/v2/repos")["repos"][0]["integration_supported"], False)

    def test_an_unbound_workstream_and_its_direct_clients_are_unchanged(self) -> None:
        with _board() as v:
            ws, branch, sha = v.plain()
            v.finish(v.verify(branch, "main", ws=ws))
            v.built(v.fx.build(ws, "plain")["task_id"], branch, sha, "main")
            v.ws = ws
            v.look()
            (action,) = v.offers()
            self.assertEqual((action["label"], action["terms"]), ("Publish change", None))
            self.assertFalse(set(action["pins"]) & {*SCOPE, "from_integration"} - {"base_branch"})
            detail = v.detail()
            self.assertEqual((detail["integration_state"], detail["release"]), ("unbound", None))
            self.assertEqual({k: detail[k] for k in FIELDS}, {k: v.fx.status(ws)[k] for k in FIELDS})
            with mock.patch("factonio.repos.publish_pr", return_value={"ok": True, "published": True}) as direct:
                status, res = v.confirm(action)
            self.assertEqual((status, res["ok"], res["published"]), (200, True, True), res)
            self.assertEqual(direct.call_args.kwargs["expected_head_sha"], sha)

    def test_the_first_publication_names_the_branch_it_creates(self) -> None:
        with _board(present=False) as v:
            action = v.offer("Publish to fork")
            self.assertIs(action["terms"]["creates_base"], True)
            self.assertIn("First creates the integration branch integ on me/app", action["consequence_label"])
            self.assertEqual(v.confirm(action)[0], 200)
            self.assertEqual(v.fork("integ"), v.integ)

    def test_a_branch_seen_by_a_refresh_is_not_offered_for_creation_once_gone(self) -> None:
        with _board() as v:
            v.look()
            v.drop("integ")
            v.look()
            (action,) = v.offers(enabled=False)
            self.assertEqual((action["enabled"], action["terms"]["creates_base"]), (False, False))
            self.assertIn("not created again", action["disabled_reason"])

    def test_a_policy_of_auto_removes_only_its_own_button(self) -> None:
        with _board(integration_publish_policy="auto") as v:
            v.look()
            self.assertEqual(v.offers(enabled=False), [])
            assert v.publish(target="integration", from_integration=None, branch=v.unit[0], expected_head_sha=v.unit[1])["published"]
            action = {"target": "integration", "target_repo": "me/app", "base_branch": "integ",
                      "binding_revision": v.fx.status(v.ws)["binding_revision"]}
            self.assertEqual(v.refresh(7, action)[0], 200)
            land = v.offer("Land on fork")
            _set_repo_field(v.fx.slug, integration_merge_policy="auto")
            self.assertEqual(v.offers(enabled=False), [])
            self.assertEqual(self._refused(v, 409, land)["check"], "stale_terms")
            _set_repo_field(v.fx.slug, integration_merge_policy="ask", publish_policy="auto", merge_policy="auto")
            v.offer("Land on fork")

    def test_unrelated_history_and_other_workstreams_never_hide_a_binding(self) -> None:
        from factonio.trail import log_decision

        with _board() as v:
            v.look()
            before = v.offers()
            for i in range(400):
                log_decision("note", workstream=v.ws if i % 2 else f"other-{i}", repo_slug=v.fx.slug, phase="build", why=f"n{i}")
            self.assertEqual(v.offers(), before)
            for i in range(3):
                v.fx.start(f"More {i}")
            seen, cursor = [], ""
            while True:
                page = v.get(f"/v2/workstreams?limit=1{cursor and '&before=' + cursor}")
                seen += [(r["workstream"], r["integration_state"]) for r in page["workstreams"]]
                if not page["next_cursor"]:
                    break
                cursor = page["next_cursor"]
            self.assertEqual((len(seen), len(set(seen)), {state for _, state in seen}), (4, 4, {"bound"}))

    def test_the_number_of_queries_does_not_grow_with_the_workstreams(self) -> None:
        from factonio import trail
        from factonio.projections import delivery
        from factonio.projections.publish_bases import load as read_bases
        from factonio.config.config import list_repos

        with _board() as v:
            v.fx.start("Second")
            names = [r["workstream"] for r in v.get("/v2/workstreams")["workstreams"]]
            counts = []
            for asked in (names[:1], names):
                conn, ran = sqlite3.connect(trail.trail_db_path()), list[str]()
                conn.row_factory = sqlite3.Row
                conn.set_trace_callback(ran.append)
                with contextlib.closing(conn):
                    self.assertTrue(all(d.bound for d in delivery.load(conn, asked, list_repos(), read_bases(list_repos())).values()))
                counts.append(len(ran))
            self.assertEqual(counts[0], counts[1])

    def test_a_missing_branch_shared_by_several_workstreams_is_judged_from_the_one_snapshot(self) -> None:
        from factonio import trail
        from factonio.projections import memo
        from factonio.projections.workstreams import load_views

        def cold(v: _Board) -> tuple[int, list[str], int]:
            """``(Trail connections opened, statements run on them, Workstreams)`` of one read without a memo."""
            opened, ran, connect = [], list[str](), sqlite3.connect

            def counted(database: Any, *args: Any, **kw: Any) -> sqlite3.Connection:
                conn = connect(database, *args, **kw)
                if trail.trail_db_path().name in str(database):
                    opened.append(database)
                    conn.set_trace_callback(ran.append)
                return conn

            memo.clear()
            with mock.patch("sqlite3.connect", counted):
                views = load_views()
            return len(opened), [s for s in ran if "publish_intent" in s or "integration_lookup" in s], len(views)

        with _board(present=False) as v:
            v.look()
            for i in range(400):
                trail.log_decision("note", workstream=f"other-{i}", repo_slug=v.fx.slug, phase="build", why=f"n{i}")
            one = cold(v)
            for i in range(2):
                v.fx.start(f"More {i}")
            three = cold(v)
            self.assertEqual((one[2], three[2]), (1, 3))
            self.assertEqual((one[0], len(one[1])), (three[0], 1), one[1])
            self.assertEqual(len(three[1]), 1, three[1])
            self.assertIs(v.offers()[0]["terms"]["creates_base"], True)  # nobody ever saw it
            v.place("integ", v.integ)
            v.look()
            v.drop("integ")
            v.look()
            (action,) = v.offers(enabled=False)
            self.assertFalse(action["enabled"])
            self.assertIn("not created again", action["disabled_reason"])
            self.assertEqual(cold(v)[1:], (three[1], 3))

    def _settled(self, v: _Board, fork: str) -> None:
        (row,) = [r for r in v.get("/v2/workstreams")["workstreams"] if r["workstream"] == v.ws]
        for unit in (*v.detail()["units"], *row["units"]):
            self.assertEqual((unit["state"], unit["merge_state"], unit["badge"], unit["activity"], unit["change"]["state"],
                              unit["change"]["change_id"], unit["change"]["target_repo"]),
                             ("merged", "merged", "Merged", "merged", "merged", 7, fork))
        self.assertEqual([a for a in v.offers(enabled=False) if a["pins"]["target"] == "integration"], [])

    def test_new_work_after_a_merge_on_the_fork_gets_a_change_of_its_own(self) -> None:
        with _board() as v:
            land = v.ready_to_land()
            self._merged_outside(v)
            self.assertEqual(v.refresh(7, land["pins"])[0], 200)
            retry = v.fx.build(v.ws, seed_branch=v.unit[0])["task_id"]
            self.assertNotEqual(v.detail()["units"][0]["change"]["state"], "merged")
            v.pull()
            _git(v.fx.checkout, "branch", "-q", "-f", v.unit[0], "integ")
            v.unit = v.commit(v.unit[0], "again")
            v.built(retry, *v.unit, "integ")
            v.verified()
            action = v.offer("Publish to fork")
            self.assertEqual(action["terms"]["head_sha"], v.unit[1])
            self.assertNotEqual(v.detail()["units"][0]["change"]["state"], "merged")

    def test_a_unit_merged_on_the_fork_by_somebody_else_is_settled_like_a_landed_one(self) -> None:
        """Only what the release brought upstream decides whether the Workstream is finished, not when the merge on the fork was
        recorded or read: all merges share one second."""
        for forge, fork in (*(("github", how) for how in ("landed", "read before the release", "landed after its publication", "read after its merge")),
                            ("gitlab", "read before the release")):
            with self.subTest(forge=forge, fork=fork), _one_second(), _board(FORGES[forge]) as v:
                self._plan(v)
                land = v.ready_to_land()
                self._release_after(v, land, fork)
                self.assertEqual((v.detail()["release"]["state"], v.offers(enabled=False), self._finished(v)), ("merged", [], True))
                self._settled(v, FORGES[forge]["fork_repo"])
                if fork.startswith("read"):
                    self._read_again(v, FORGES[forge]["fork_repo"], land)
                if (forge, fork) == ("github", "read before the release"):
                    self._new_work_is_owed(v, land)

    def test_a_release_carries_only_what_its_head_is_or_contains(self) -> None:
        from factonio.projections.delivery import Delivery
        from factonio.verification.delivery_target import DeliveryBinding

        def finished(head: Any, *units: tuple[Any, ...], has: str = "", branch: str = "integ") -> bool:
            """Whether release 9 of ``branch`` at ``head``, which contains ``has``, brought ``units`` (number, head, landed)."""
            unit = {"target": "integration", "target_repo": "me/app", "base_branch": "integ", "merged_at": "2026-12-01T12:00:00Z"}
            opened = {"change_id": 9, "from_integration": True, "base_branch": "main", "source_repo": "me/app", "source_branch": branch}
            release = {"change_id": 9, "target": "upstream", "base_branch": "main", "head_sha": head, "merged_at": "2026-12-02T12:00:00Z"}
            landed = [{**unit, "change_id": n, "head_sha": at, "landed_sha": to} for n, at, to in units]
            return Delivery(DeliveryBinding("bound", branch=branch), fork_repo="me/app", published=[opened], landed=[*landed, release],
                            contained=lambda at, commits: frozenset(commits & set(has)) if "r" in at else frozenset()).settled([])

        one, two = (7, "u", "m"), (8, "v", "n")
        for head, units, has, said in (("r", [one], "", False), ("r", [one], "m", True), ("m", [one], "", True), ("u", [one], "", True),
                                       ("r", [one, two], "m", False), ("r", [two, one], "mn", True), ("n", [one, two], "m", False),
                                       ("r", [(7, "u", None)], "u", True), ("r", [one], "u", False),
                                       (None, [(7, None, None)], "", False), ("r", [(7, None, None)], "", False)):
            for branch in ("integ", "integ2"):  # its name proves nothing, and neither do the times
                with self.subTest(head=head, units=units, has=has, branch=branch):
                    self.assertIs(finished(head, *units, has=has, branch=branch), said)

    def test_a_release_is_merged_only_where_its_forge_confirms_its_own_base_branch(self) -> None:
        from factonio.projections.delivery import ASTRAY, Delivery

        opened = {"change_id": 7, "from_integration": True, "base_branch": "main", "source_repo": "me/app", "source_branch": "integ"}
        merge = {"merged_at": None, "merge_commit_sha": None, "head_sha": None}
        for said, state in (({"base_branch": "main"}, "merged"), ({"base_branch": "side"}, ASTRAY), ({"base_branch": None}, ASTRAY),
                            ({"base_branch": None, "merge": {**merge, "base_branch": "main"}}, "merged"),  # the last read failed
                            ({"base_branch": None, "merge": {**merge, "base_branch": "side"}}, ASTRAY),
                            ({"base_branch": "side", "state": "open"}, "open"), ({"base_branch": "side", "state": "closed"}, "closed")):
            with self.subTest(said=said):
                gate = {"forge": "github", "repo": "acme/app", "change_id": 7, "checked_at": "2026-12-01T12:00:00Z", "ok": True, "state": "merged", **said}
                d = Delivery(upstream="acme/app", published=[opened])
                self.assertEqual((d.release_state(7, [gate]), d.settled([gate])), (state, state == "merged"))

    def test_a_change_of_an_earlier_fork_hides_none_of_the_same_number(self) -> None:
        from factonio.projections.delivery import Delivery
        from factonio.verification.delivery_target import DeliveryBinding

        opened = {"change_id": 7, "target": "integration", "target_repo": "me/app", "binding_revision": "d_2", "head_sha": "a" * 40}
        for fork, open_ in (("me/old", [7]), ("Me/App", [])):
            with self.subTest(fork=fork):
                landed = {"change_id": 7, "target": "integration", "target_repo": fork, "binding_revision": "d_1"}
                d = Delivery(DeliveryBinding("bound", revision="d_2"), fork_repo="me/app", published=[opened], landed=[landed])
                self.assertEqual([t["change_id"] for t in d.gate_targets], open_)

    def test_a_malformed_registration_does_not_stop_the_look_at_another_fork(self) -> None:
        from factonio.config.config import list_repos

        with _board() as v:
            stored = list_repos()
            broken = {**stored[v.fx.slug], "slug": "a-broken", "repo": "acme/broken", "forge": "nowhere"}
            with mock.patch("factonio.repos.publish_remote.list_repos", return_value={"a-broken": broken, **stored}):
                v.offer("Publish to fork")

    def test_git_is_asked_once_for_a_release_however_many_units_it_has(self) -> None:
        from factonio.projections import memo
        from factonio.projections.workstreams import load_views

        def asked(v: _Board) -> int:
            memo.clear()
            calls, run = [], repos._run_git

            def counted(args: list[str], **kw: Any) -> Any:
                calls.append(args)
                return run(args, **kw)

            with mock.patch("factonio.repos._run_git", counted):
                load_views()
            return len(calls)

        with _board() as v:
            self._plan(v, 2)
            v.deliver_unit()
            v.deliver("two", 8)
            v.own_commit()
            v.merged_upstream(7, v.release())
            self.assertTrue(self._finished(v))
            self.assertEqual(asked(v), 0)  # what the release contains was kept when it merged
            with mock.patch("factonio.projections.delivery.proven_in", return_value=frozenset()):  # as in an older Trail
                self.assertEqual(asked(v), 1)
                self.assertTrue(self._finished(v))

    def test_only_commits_of_this_checkout_are_proven_to_be_contained(self) -> None:
        from factonio.repos.publish_remote import contained_commits

        with _board() as v:
            here, base, unit = {"path": str(v.fx.checkout)}, v.fx.main, v.unit[1]
            self.assertEqual(contained_commits(here, unit, [base, unit]), {base, unit})
            self.assertEqual(contained_commits(here, base, [base, unit]), {base})
            self.assertEqual(contained_commits(here, unit, [base, "f" * 40]), {base})  # what is missing hides nothing else
            for head, commits in ((unit, ["f" * 40]), ("f" * 40, [base]), (unit, [base, "--all"]), ("", [base]), (unit, [])):
                with self.subTest(head=head, commits=commits):
                    self.assertEqual(contained_commits(here, head, commits), frozenset())
            self.assertEqual(contained_commits({"path": str(v.fx.checkout / "gone")}, unit, [base]), frozenset())

    def test_how_a_change_merged_is_asked_for_and_outlives_a_read_that_does_not_say(self) -> None:
        from factonio.repos.gate_query import PR_GATE_QUERY
        from factonio.trail.gate_snapshots import build_gate_snapshot, normalize_gate_snapshot

        def read(previous: Any = None, **gate: Any) -> dict[str, Any]:
            found = build_gate_snapshot({"repo": "me/app", "ok": True, "state": "MERGED", "head_sha": "a" * 40, "base_branch": "integ", **gate},
                                        repo_slug="acme-app", forge="github", change_id=7, url=None, entry_has_required_checks=None,
                                        source="change_gate", checked_at="2026-12-02T00:00:00Z", previous=previous)
            assert found is not None
            return found

        for name in ("mergedAt", "mergeCommit { oid }"):
            self.assertIn(f" {name}\n", PR_GATE_QUERY)
        said = {"merged_at": "2026-12-01T12:00:00Z", "merge_commit_sha": "B" * 40}
        first = read(**said)
        want = {"merged_at": said["merged_at"], "merge_commit_sha": "b" * 40, "head_sha": "a" * 40, "base_branch": "integ"}
        self.assertEqual(first["merge"], want)
        for later in ({"ok": False, "error": "timeout"}, {"merged_at": None, "merge_commit_sha": None}, {"merged_at": "soon", "merge_commit_sha": "b"}):
            with self.subTest(later=later):
                self.assertEqual(read(first, **later)["merge"], want)
        self.assertEqual(read(read(), **said)["merge"], want)  # what one read left open, the next one adds
        self.assertNotIn("merge", read(state="OPEN", **said))
        for bad in ("merged", {**want, "merged_at": "soon"}, {**want, "head_sha": "a"}, {**want, "base_branch": "in\0teg"}):
            with self.subTest(bad=bad):
                self.assertIsNone(normalize_gate_snapshot({**first, "merge": bad}))

    def _release_after(self, v: _Board, land: dict[str, Any], fork: str) -> None:
        """The Unit merges on the fork, then the release of it upstream; ``fork`` is how Factonio learns of the first."""
        if fork == "landed":
            self.assertEqual(v.confirm(land)[0], 200)
        else:
            self._merged_outside(v)
        if fork == "read before the release":
            self.assertEqual(v.refresh(7, land["pins"])[0], 200)
        if fork in ("landed", "read before the release"):
            self._settled(v, v.home)
            self.assertEqual(self._states(v)[1:], ("waiting", False))
        v.head = v.fork("integ")
        v.pull()
        v.combined()
        self.assertEqual(v.confirm(v.offer("Publish upstream"))[0], 200)
        if fork == "landed after its publication":
            _set_repo_field(v.fx.slug, integration_merge_policy="auto")
            late = v.land(target="integration", expected_head_sha=v.unit[1], change_id=7)
            _set_repo_field(v.fx.slug, integration_merge_policy="ask")
            self.assertEqual((late["ok"], late["reconciled"], len(v.merges)), (True, True, 0), late)
        v.outside("squash")
        self.assertTrue(v.gate()["ok"])
        if fork == "read after its merge":
            self.assertFalse(self._finished(v))  # nobody knows yet that the Unit merged
            self.assertEqual(v.refresh(7, land["pins"])[0], 200)

    def _read_again(self, v: _Board, fork: str, land: dict[str, Any]) -> None:
        for read in (lambda: v.refresh(7, land["pins"])[0] == 200, lambda: repos.refresh_change_gate(v.fx.slug, 7, target_repo=fork)[0],
                     lambda: v.gate(target="integration")["ok"]):
            self.assertTrue(read())
            self.assertTrue(self._finished(v))
        v.on["gate"] = v.on["view"] = _failed  # a read that fails takes nothing back either
        self.assertEqual(v.refresh(7, land["pins"])[0], 502)
        v.on.clear()
        self.assertTrue(self._finished(v))

    def _new_work_is_owed(self, v: _Board, land: dict[str, Any]) -> None:
        """Another Unit merges on the fork after the release, and then goes upstream with one of its own."""
        v.follow("integ")
        build = v.fx.build(v.ws, "two")
        v.unit = v.commit(build["branch_name"], "two")
        v.built(build["task_id"], *v.unit, "integ")
        v.verified(unit="two")
        self.assertEqual(v.confirm(v.offer("Publish to fork"))[0], 200)
        self._merged_outside(v, 8)
        self.assertEqual(v.refresh(8, land["pins"])[0], 200)
        self.assertEqual(([u["change"]["state"] for u in v.detail()["units"]], self._finished(v)), (["merged"] * 2, False))
        v.head = v.fork("integ")
        v.pull()
        v.combined()
        self.assertEqual(v.confirm(v.offer("Publish upstream"))[0], 200)
        self.assertFalse(self._finished(v))
        v._ask(v.upstream)
        v.merge(v.changes[1])
        self.assertTrue(v.gate(change_id=8)["ok"])
        self.assertTrue(self._finished(v))

    def test_the_registry_is_read_as_often_for_three_workstreams_as_for_one(self) -> None:
        from factonio.config.config import list_repos, save_repos_store
        from factonio.projections import memo
        from factonio.projections.workstreams import load_views

        def cold() -> tuple[int, int]:
            read, reads = Path.read_text, []

            def counted(path: Path, *args: Any, **kw: Any) -> str:
                reads.append(path.name)
                return read(path, *args, **kw)

            memo.clear()
            with mock.patch.object(Path, "read_text", counted):
                views = load_views()
            return len(views), reads.count("repos.json")

        with _board() as v:
            v.look()
            one = cold()
            for i in range(2):
                v.fx.start(f"More {i}")
            stored = list_repos()
            save_repos_store({**stored, **{f"other-{i}": {**stored[v.fx.slug], "slug": f"other-{i}", "repo": f"acme/other-{i}"} for i in range(20)}})
            self.assertEqual((one[0], cold()), (1, (3, one[1])))
            v.offer("Publish to fork")
            _set_repo_field(v.fx.slug, default_rigor="high")
            (action,) = v.offers(enabled=False)
            self.assertIn("high-rigor", action["disabled_reason"])
            _set_repo_field(v.fx.slug, default_rigor="paranoid")  # not a rigor: the most is asked
            self.assertEqual(v.offers(), [])
            _set_repo_field(v.fx.slug, default_rigor="high", models={"verify_panel": PANEL})
            self.assertEqual(v.post("/panels/evaluate", {"panel_id": v.verified()["panel"]["panel_id"], "workstream": v.ws})[0], 200)
            v.offer("Publish to fork")

    def test_a_release_is_owed_until_it_is_merged_upstream(self) -> None:
        with _board() as v:
            self._plan(v)

            def owed(state: str) -> None:
                self.assertEqual(self._states(v)[1:], (state, False))

            v.deliver_unit()
            owed("waiting")
            v.head = v.fork("integ")
            v.pull()
            combined = v.verify("integ", "main")
            owed("verifying")
            v.finish(combined)
            release = v.offer("Publish upstream")
            for policy in ("ask", "auto", "ask"):
                _set_repo_field(v.fx.slug, publish_policy=policy, merge_policy=policy)
                owed("verified")
            self.assertEqual(v.confirm(release)[0], 200)
            owed("published")  # its gate was not read yet
            v.upstream_round()
            self.assertEqual(v.refresh(7, release["pins"])[0], 200)
            _set_repo_field(v.fx.slug, merge_policy="auto")
            owed("published")
            _set_repo_field(v.fx.slug, merge_policy="ask")
            v.done("Land #7")
            self.assertEqual(self._states(v)[1:], ("merged", True))

    def test_every_unit_of_a_release_counts_even_when_all_merge_in_one_second(self) -> None:
        with _one_second(), _board() as v:
            self._plan(v, 2)
            v.deliver_unit()
            v.deliver("two", 8)
            v.merged_upstream(7, v.release())
            self.assertEqual(self._states(v)[1:], ("merged", True))
            v.follow("integ")
            v.deliver("three", 9)  # after the release, though the forge calls it the same second
            self.assertEqual(([u["state"] for u in v.detail()["units"]], self._finished(v)), (["merged"] * 3, False))
            v.merged_upstream(8, v.release())
            self.assertTrue(self._finished(v))

    def test_a_late_release_of_the_earlier_branch_brings_only_what_that_one_had(self) -> None:
        with _one_second(), _board(FORGES["gitlab"]) as v:
            self._plan(v, 2)
            v.deliver_unit()
            v.release()
            self._bind(v, "integ2")
            v.deliver("two", 8, "integ2")
            v._ask(v.upstream)
            v.merge(v.changes[0])
            self.assertTrue(repos.refresh_change_gate(v.fx.slug, 7)[0])
            self.assertFalse(self._finished(v))
            v.merged_upstream(8, v.release("integ2"))
            self.assertEqual(self._states(v)[1:], ("merged", True))

    def test_a_unit_that_a_rewrite_removed_is_owed_until_a_release_brings_it(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                self._plan(v)
                v.deliver_unit()
                lost = v.fork("integ")
                v.place("integ", v.integ)
                v.own_commit()
                v.merged_upstream(7, v.release())
                self.assertNotIn("work.txt", _git(v.fx.bares["origin"], "ls-tree", "--name-only", "main").split())
                self.assertEqual(self._states(v)[1:], ("merged", False))
                v.follow("integ")  # the owner puts the lost commit back and releases that too
                v.place("integ", _git(v.fx.checkout, "-c", "user.name=o", "-c", "user.email=o@o", "commit-tree", "-p", v.fork("integ"),
                                      "-p", lost, "-m", "restored", _git(v.fx.checkout, "merge-tree", "--write-tree", v.fork("integ"), lost)))
                v.merged_upstream(8, v.release())
                self.assertIn("work.txt", _git(v.fx.bares["origin"], "ls-tree", "--name-only", "main").split())
                self.assertTrue(self._finished(v))

    def test_a_commit_that_a_release_grew_to_is_not_offered_again(self) -> None:
        """Whether it landed here, merged outside or was closed, nor once the same branch is bound again."""
        for forge, ending in (("github", "landed"), ("github", "merged"), ("github", "closed"), ("gitlab", "merged")):
            with self.subTest(forge=forge, ending=ending), _board(FORGES[forge]) as v:
                self._plan(v)
                v.deliver_unit()
                pins = v.release()
                v.own_commit()
                if ending == "merged":  # else no combined round shows that commit before the release ended
                    v.combined()
                    v.look()
                    self.assertEqual(self._to_publish(v), [])  # it is still open
                v.upstream_round()
                if ending == "landed":
                    self.assertEqual(v.refresh(7, pins)[0], 200)
                    v.done("Land #7")
                elif ending == "merged":
                    v.merged_upstream(7, pins)
                else:
                    v.released.update(state="closed", sha=v.head)
                    self.assertEqual(v.refresh(7, pins)[0], 200)
                for since in ("nothing", "another round", "another binding"):
                    if since == "another binding":
                        self._bound_again(v)
                    if since != "nothing":
                        v.follow("integ")
                        v.combined()
                    v.look()
                    self.assertEqual((v.offers(), self._to_publish(v), self._finished(v)), ([], [], ending != "closed"), since)
                    if ending != "closed":
                        self.assertEqual(v.detail()["release"]["state"], "merged")
                v.own_commit("more")
                v.combined()
                self.assertEqual(v.offer("Publish upstream")["terms"]["head_sha"], v.head)  # the next release
                self.assertFalse(self._finished(v))

    def _bound_again(self, v: _Board) -> None:
        for branch in (None, "integ"):
            self._bind(v, branch)

    def test_a_unit_merged_on_the_fork_stays_merged_when_its_branch_is_bound_again(self) -> None:
        for merged in ("before", "after", "never"):
            with self.subTest(merged=merged), _board() as v:
                self._plan(v)
                pins, (unit, sha) = v.ready_to_land()["pins"], v.unit
                if merged == "before":
                    self._merged_outside(v)
                    self.assertEqual(v.refresh(7, pins)[0], 200)
                    v.follow("integ")
                self._bound_again(v)
                if merged == "after":
                    self._merged_outside(v)
                    self.assertEqual(self._refresh_due(v), [7])
                    v.follow("integ")
                v.look()
                if merged == "never":
                    self.assertEqual((v.detail()["units"][0]["state"], v.offers()), ("done", []))
                    (held,) = v.offers(enabled=False)
                    self.assertIn("Verify it again", held["disabled_reason"])
                    self._refused(v, 409, held)
                    v.finish(v.verify(unit, "integ", unit="one"))
                    self.assertEqual(v.confirm(v.offer("Publish to fork"))[0], 200)
                    self.assertEqual((len(v.creates), v.detail()["units"][0]["state"]), (1, "done"))  # the same Change
                    continue
                self._settled(v, "me/app")
                v.finish(v.verify(unit, "integ", unit="one"))
                v.look()
                self._settled(v, "me/app")
                self.assertEqual((v.unit[1], self._finished(v)), (sha, False))
                v.merged_upstream(7, v.release())
                self.assertTrue(self._finished(v))
                self._settled(v, "me/app")

    def _refresh_due(self, v: _Board) -> list[int]:
        """What `POST /v2/refresh` does in the background for the Changes on the fork; their numbers."""
        from factonio.projections.workstreams import load_views

        targets = [t for t in load_views(only=v.ws)[0][1]["gate_targets"] if t.get("target") == "integration"]
        for t in targets:
            self.assertTrue(repos.refresh_change_gate(t["repo_slug"], t["change_id"], target_repo=t["target_repo"])[0])
        return [t["change_id"] for t in targets]

    def test_a_release_merged_into_another_upstream_branch_is_still_owed(self) -> None:
        with _board() as v:
            self._plan(v)
            v.deliver_unit()
            _git(v.fx.bares["origin"], "branch", "side", "main")
            v.merged_upstream(7, v.release(), into="side")
            shown = v.detail()["release"]
            self.assertEqual((shown["state"], v.offers(), self._finished(v)), ("published", [], False))
            self.assertIn("not confirmed merged into 'main'", shown["hold"])
            v.move_base("more")
            v.merged_upstream(8, v.release())  # the next one brings all of it
            self.assertEqual(self._states(v)[1:], ("merged", True))

    def test_a_release_lands_only_on_a_round_of_the_rigor_asked_now(self) -> None:
        for forge, own in (("github", False), ("gitlab", True)):
            with self.subTest(forge=forge, own=own), _board(FORGES[forge]) as v:
                v.deliver_unit()
                pins = v.release()
                if own:
                    v.upstream_round()
                self.assertEqual(v.refresh(7, pins)[0], 200)
                v.look()
                for policy, (rigor, ready) in itertools.product(("auto", "ask"), (("standard", True), ("high", False))):
                    _set_repo_field(v.fx.slug, merge_policy=policy, default_rigor=rigor)
                    gate = v.detail()["release"]["review"]["merge_gate"]
                    self.assertEqual((gate["ready_to_land"], bool(v.offers())), (ready, ready and policy == "ask"), (policy, rigor))
                (land,) = v.offers(enabled=False)
                self.assertIn("high-rigor Panel round", land["disabled_reason"])
                self.assertIn("high-rigor Panel round", self._refused(v, 409, land)["error"])
                if own:
                    _set_repo_field(v.fx.slug, models={"verify_panel": PANEL})
                    panel = v.upstream_round()["panel"]["panel_id"]
                    self.assertEqual(v.post("/panels/evaluate", {"panel_id": panel, "workstream": v.ws})[0], 200)
                else:
                    _set_repo_field(v.fx.slug, default_rigor="standard")
                self.assertEqual(v.refresh(7, pins)[0], 200)
                v.done("Land #7")

    def test_a_release_published_on_a_high_rigor_round_lands_on_it(self) -> None:
        with _board() as v:
            v.deliver_unit()
            _set_repo_field(v.fx.slug, default_rigor="high", models={"verify_panel": PANEL})
            v.follow("integ")
            v.head = v.fork("integ")
            panel = v.combined()["panel"]["panel_id"]
            self.assertEqual(v.post("/panels/evaluate", {"panel_id": panel, "workstream": v.ws})[0], 200)
            release = v.offer("Publish upstream")
            self.assertEqual(v.confirm(release)[0], 200)
            self.assertEqual(v.refresh(7, release["pins"])[0], 200)
            v.done("Land #7")


class TestDashboardTargetsGuard(_Case):
    def test_only_exactly_the_shown_terms_are_carried_out(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                publish = v.offer("Publish to fork")
                self._pinned(v, publish, {"from_integration": True})
                land = v.ready_to_land()
                self._pinned(v, land, {"method": "rebase" if land["pins"]["method"] != "rebase" else "merge"})
                self._refused(v, 404, land, change_id=99)

    def _pinned(self, v: _Board, action: dict[str, Any], more: dict[str, Any]) -> None:
        other = {"target": "upstream", "target_repo": "acme/other", "base_branch": "main", "binding_revision": "d_older",
                 "expected_head_sha": "b" * 40, **more}
        for name, value in other.items():
            with self.subTest(kind=action["kind"], changed=name):
                self._refused(v, 409, action, **{name: value})
        for name in (*SCOPE, "workstream", "expected_head_sha", *more):
            with self.subTest(kind=action["kind"], missing=name):
                self._refused(v, 422, action, **{name: None})
        for confirmed in (None, False, "true", 1):
            with self.subTest(kind=action["kind"], confirmed=confirmed):
                self._refused(v, 422, action, confirmed=confirmed)
        for bad in ({"target": "elsewhere"}, {"target_repo": 7}, {"base_branch": "in\0teg"}, {"binding_revision": "  "},
                    {"surprise": 1}):
            with self.subTest(kind=action["kind"], bad=bad):
                self._refused(v, 422, action, **bad)

    def test_a_client_that_knows_no_targets_never_delivers_a_bound_unit(self) -> None:
        with _board() as v:
            publish = v.offer("Publish to fork")
            old = {name: None for name in (*SCOPE, "from_integration")}
            for base in (None, "integ", "main"):
                with self.subTest(base=base):
                    self._refused(v, 409, publish, **{**old, "base_branch": base})
            self._refused(v, 409, publish, **old, workstream=None)
            self._refused(v, 409, v.ready_to_land(), **old)

    def test_a_changed_binding_ends_what_was_shown(self) -> None:
        with _board() as v:
            action = v.offer("Publish to fork")
            self._bind(v, None)
            self._refused(v, 409, action)
            self._bind(v, "integ")
            self.assertEqual(self._refused(v, 409, action)["check"], "stale_terms")
            self.assertNotEqual(v.detail()["binding_revision"], action["pins"]["binding_revision"])

    def test_a_confirmation_repeated_or_doubled_has_one_effect(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                publish = v.offer("Publish to fork")
                self._doubled(v, publish)
                self.assertEqual((len(v.creates), len(v.changes)), (1, 1))
                self.assertEqual(v.refresh(7, publish["pins"])[0], 200)
                land = v.offer("Land on fork")
                self._doubled(v, land)
                self.assertEqual(len(v.merges), 1)
                self.assertEqual(len([r for r in _trail_rows("land_change") if r["result"] == "merged"]), 1)

    def _doubled(self, v: _Board, action: dict[str, Any]) -> None:
        answers: list[tuple[int, Any]] = []
        threads = [threading.Thread(target=lambda: answers.append(v.confirm(action))) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
        answers.append(v.confirm(action))
        self.assertEqual(len(answers), 3)
        self.assertIn(200, [status for status, _ in answers], answers)
        self.assertLessEqual({status for status, _ in answers}, {200, 409}, answers)

    def test_a_refresh_reads_only_the_addressed_target_and_approves_nothing(self) -> None:
        from factonio.trail.gate_snapshots import read_gate_snapshot

        with _board() as v:
            land = v.ready_to_land()
            before = _effects(v), len(_trail_rows("land_change")), len(_trail_rows("publish_change"))
            status, res = v.refresh(7, land["pins"], expected_head_sha="b" * 40)
            self.assertEqual((status, res["ok"], res["head_sha_matches"]), (200, True, False))
            self.assertIsNone(read_gate_snapshot(v.fx.slug, 7))
            self.assertEqual((_effects(v), len(_trail_rows("land_change")), len(_trail_rows("publish_change"))), before)
            upstream = {**land["pins"], "target": "upstream", "target_repo": v.upstream, "base_branch": "main"}
            for want, number, over in ((404, 8, {}), (404, 7, upstream), (409, 7, {"binding_revision": "d_older"}),
                                       (409, 7, {"target_repo": "acme/other"}), (422, 7, {"target": "x"}), (422, 7, {"base_branch": None})):
                with self.subTest(over=over, number=number):
                    scope = {**land["pins"], **over}
                    status, res = v.refresh(number, scope)
                    self.assertEqual(status, want, res)
                    self._safe(v, res)
            v.on["gate"] = lambda: _failed(f"HTTP 502 https://me:{SECRET}@github.com")
            status, res = v.refresh(7, land["pins"])
            self.assertEqual(status, 502, res)
            self._safe(v, res)

    def test_a_worker_a_missing_repository_and_an_unreadable_store_have_their_own_status(self) -> None:
        with _board() as v:
            action = v.offer("Publish to fork")
            with worker_origin(next(iter(WORKER_ORIGINS))):
                self._refused(v, 403, action)
            self._refused(v, 404, action, repo="acme/absent")
            with mock.patch("factonio.repos.delivery_target.governing_binding", side_effect=sqlite3.OperationalError(str(v.fx.home))):
                self._refused(v, 503, action)
            with _losing("publish_change"):  # the Change is there, but nothing vouches for it
                status, res = v.confirm(action)
            self.assertEqual((status, res["detail"]["published"], res["detail"]["created"], res["detail"]["pushed"]), (503, False, True, True), res)
            self._safe(v, res)

    def test_what_the_forge_did_not_confirm_is_no_success_and_names_what_happened(self) -> None:
        with _board() as v:
            action = v.offer("Publish to fork")
            v.on[f"push:{v.unit[0]}"] = lambda: _failed(f"error: {v.fx.checkout}/.git/hooks/pre-push: line 3: /home/me/bin/lint: not found")
            status, res = v.confirm(action)
            self.assertEqual((status, res["detail"]["pushed"], res["detail"]["check"]), (502, False, "push_failed"), res)
            self.assertIn("not found", res["detail"]["error"])
            self.assertNotIn("/home/", json.dumps(res))
            self._safe(v, res)
            v.on.clear()
            v.on["create"] = lambda: _failed(f"HTTP 502 https://me:{SECRET}@github.com")
            status, res = v.confirm(action)
            self.assertEqual(status, 502, res)
            self._safe(v, res)
            detail = res["detail"]
            self.assertEqual((detail["published"], [r["branch"] for r in detail["residual_refs"]]), (False, [v.unit[0]]))
        with _board() as v:
            land = v.ready_to_land()
            with mock.patch("factonio.repos.land_fork.log_decision_once", side_effect=sqlite3.OperationalError("disk I/O error")):
                status, res = v.confirm(land)
            self.assertEqual((status, res["detail"]["merged"], len(v.merges)), (503, True, 1), res)
            self._safe(v, res)
            status, res = v.confirm(land)  # continues from the live state
            self.assertEqual((status, res["merged"], len(v.merges)), (200, True, 1), res)

    def test_an_unknown_binding_is_never_shown_as_direct_delivery(self) -> None:
        from factonio.trail import trail_db_path

        with _board() as v:
            action = v.offer("Publish to fork")
            _set_repo_field(v.fx.slug, integration_repo="me/other")  # no longer the fork it was bound to
            self.assertEqual(v.offers(enabled=False), [])
            detail = v.detail()
            self.assertEqual((detail["integration_state"], detail["release"]), ("unknown", None))
            self.assertIn("fork changed", detail["integration_error"])
            self._refused(v, 409, action)
            _set_repo_field(v.fx.slug, integration_repo="me/app")
            v.offer("Publish to fork")
            with contextlib.closing(sqlite3.connect(trail_db_path())) as conn, conn:  # a later record that nobody can read
                conn.execute("INSERT INTO decisions (id, ts, workstream, repo_slug, phase, decision, evidence_json) "
                             "SELECT 'd_torn', ts, workstream, repo_slug, phase, decision, '{' FROM decisions WHERE decision = ? LIMIT 1",
                             ("start_workstream",))
            self.assertEqual(v.offers(enabled=False), [])
            self.assertEqual(v.detail()["integration_state"], "unknown")
            self._refused(v, 503, action)

    def test_nothing_is_offered_before_it_can_be_delivered(self) -> None:
        with _board(verified=False) as v:
            v.look()
            self.assertEqual(v.offers(enabled=False), [])
        with _board() as v:
            self.assertEqual(v.offers(), [])  # nobody looked at the fork yet
            v.look()
            v.move_base()
            v.look()
            (action,) = v.offers(enabled=False)
            self.assertFalse(action["enabled"])
            self.assertIn("Verify it again", action["disabled_reason"])
            self._refused(v, 409, action)
            v.pull()
            v.verified()
            release = v.ready_to_release()
            v.move_upstream()
            v.look()
            self.assertEqual(v.offers(), [])
            self._refused(v, 409, release)

    def test_a_merge_of_another_commit_or_base_settles_no_unit(self) -> None:
        for forge, wrong in (("github", "head"), ("gitlab", "base")):
            with self.subTest(forge=forge, wrong=wrong), _board(FORGES[forge]) as v:
                self._plan(v)
                land = v.ready_to_land()
                v._ask(v.home)
                if wrong == "head":
                    _git(v.fx.seed, "fetch", "-q", "fork")
                    v.fx.advance("fork", v.unit[0], "theirs", start=f"fork/{v.unit[0]}")
                else:
                    v.place("side", v.integ)
                    v.changes[0]["base"] = "side"
                v.merge(v.changes[0])
                self.assertEqual(v.refresh(7, land["pins"])[0], 200)
                v.look()
                (unit,) = v.detail()["units"]
                self.assertEqual((unit["state"], unit["change"]["state"], v.offers(), self._finished(v)), ("done", "unknown", [], False))
                if wrong == "base":
                    self._delivered_again(v)

    def _delivered_again(self, v: _Board) -> None:
        """The Unit's next commit goes where it belongs, and what went elsewhere is not waited for."""
        retry = v.fx.build(v.ws, seed_branch=v.unit[0])["task_id"]
        v.unit = v.commit(v.unit[0], "again")
        v.built(retry, *v.unit, "integ")
        v.verified()
        publish = v.offer("Publish to fork")
        self.assertEqual(v.confirm(publish)[0], 200)
        self.assertEqual(v.refresh(8, publish["pins"])[0], 200)
        v.done("Land on fork")
        v.merged_upstream(7, v.release())
        self.assertEqual((v.detail()["release"]["state"], v.detail()["finished"]), ("merged", True))

    def test_each_step_is_refused_while_the_fork_or_its_forge_does_not_allow_it_and_then_succeeds_as_shown(self) -> None:
        for forge, config in FORGES.items():
            with _board(config) as v:
                action = v.offer("Publish to fork")
                for confirmed in (v.published, v.landed, lambda _: self._ready_upstream(v), None):
                    with self.subTest(forge=forge, action=action["label"]):
                        self._refused_unreadable(v, action)
                        if forge == "github" or action["terms"]["target"] == "integration":
                            self._refused_default(v, action)
                        self.assertEqual(v.offer(action["label"])["pins"], action["pins"])
                    if confirmed is None:
                        self.assertEqual(v.confirm(action)[0], 200)
                    else:
                        action = confirmed(action)

    def _refused_default(self, v: _Board, action: dict[str, Any]) -> None:
        """Nothing is offered or delivered to or from the default branch of the fork, nor while that is not known."""
        branches = {"integ", action["terms"]["source_branch"]} if action["terms"]["target"] == "integration" else {"integ"}
        for default, why in (*((b, f"{b!r} is the default branch") for b in sorted(branches)), (None, "not yet been confirmed")):
            with self.subTest(default=default):
                v.fx.fork_default = default
                v.look()
                self.assertEqual(v.offers(), [])
                (held,) = v.offers(enabled=False)
                self.assertEqual(held["label"], action["label"])
                self.assertIn(why, held["disabled_reason"])
                self._refused(v, 502 if default is None else 409, action)
        v.fx.fork_default = "trunk"

    def _refused_unreadable(self, v: _Board, action: dict[str, Any]) -> None:
        """A forge that does not answer is no stale request; a remote that is no longer the fork is one."""
        def down(*_: Any, **__: Any) -> Any:
            return _failed("HTTP 503 Service Unavailable")

        with mock.patch("factonio.adapters.forges.github.run_gh", down), mock.patch("factonio.repos._run_gh", down), \
                mock.patch("factonio.adapters.forges.gitlab.run_glab", down):
            self._refused(v, 502, action)
        for branch in {action["terms"]["base_branch"], *(["integ"] if action["kind"] == "publish_change" else [])}:
            v.on[f"read:{branch}"] = _failed
            self._refused(v, 502, action)
            v.on.clear()
        _git(v.fx.checkout, "remote", "set-url", "fork", v.fx.config["origin"])
        self._refused(v, 409, action)
        _git(v.fx.checkout, "remote", "set-url", "fork", v.fx.config["fork"])

    def _ready_upstream(self, v: _Board, verdict: str = "pass") -> dict[str, Any]:
        """Publish the release on offer, and return its landing after a round of its own."""
        release = v.offer("Publish upstream")
        self.assertEqual(v.confirm(release)[0], 200)
        v.upstream_round(verdict)
        self.assertEqual(v.refresh(7, release["pins"])[0], 200)
        return v.offer("Land #7") if verdict == "pass" else release

    def test_a_countersign_never_makes_a_rejected_release_landable(self) -> None:
        with _board() as v:
            v.ready_to_release()
            pins = self._ready_upstream(v, "reject")["pins"]
            (sign,) = [a for a in v.detail()["release"]["review"]["actions"] if a["kind"] == "countersign"]
            self.assertEqual(v.confirm(sign, why="owner accepts")[0], 201)
            self.assertEqual(v.refresh(7, pins)[0], 200)
            self.assertEqual(v.offers(), [])
            (land,) = v.offers(enabled=False)
            self.assertIn("passing round", land["disabled_reason"])
            review = v.detail()["release"]["review"]
            self.assertEqual((review["merge_state"], review["merge_gate"]["ready_to_land"]), ("held", False))
            self._refused(v, 409, land)
            v.upstream_round()
            self.assertEqual(v.refresh(7, pins)[0], 200)
            v.done("Land #7")


if __name__ == "__main__":
    unittest.main()
