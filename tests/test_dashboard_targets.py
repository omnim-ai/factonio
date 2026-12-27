"""The Dashboard of a Workstream that delivers through an integration branch: what the ``/v2`` reads show of its two targets, and
the publish, land and gate refresh pinned to one of them. ``-k DashboardTargetsFlow`` is normal use,
``-k DashboardTargetsGuard`` refusal, races and partial failure.

Real Git histories, offline: the in-memory GitHub or GitLab of `test_upstream_release` serves the fork and the upstream, whose
Changes are both numbered from 7. A push to the upstream fails the test."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import unittest
from typing import Any, Iterator
from unittest import mock

from tests._env import WORKER_ORIGINS, worker_origin
from tests._repo_fixtures import _set_repo_field, _trail_rows
from tests.test_fork_publish import _failed, _fork, _losing, FORGES
from tests.test_fork_registration import _client
from tests.test_integration_workflow import SECRET, _run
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
        published = self.offer("Publish to fork")
        assert self.confirm(published)[0] == 200
        assert self.refresh(7, published["pins"])[0] == 200
        return self.offer("Land on fork")

    def ready_to_release(self) -> dict[str, Any]:
        """Deliver the Unit, verify the combined branch, and return its publication on offer."""
        assert self.confirm(self.ready_to_land())[0] == 200
        self.head = self.fork("integ")
        self.pull()
        self.combined()
        return self.offer("Publish upstream")


@contextlib.contextmanager
def _board(config: dict[str, str] = FORGES["github"], *, present: bool = True, verified: bool = True, **policies: str
           ) -> Iterator[_Board]:
    fields = ("publish_policy", "merge_policy", "integration_publish_policy", "integration_merge_policy")
    with _fork(config, present=present, verified=verified, kind=_Board) as v, mock.patch("factonio.repos._run_gh", v.forge):
        v.built(v.build(), *v.unit, "integ")
        v.client, signed_in = _client()
        v.client.headers.update(signed_in)
        _set_repo_field(v.fx.slug, **{f: policies.get(f, "ask") for f in fields})
        yield v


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

    def _safe(self, v: _Board, body: Any) -> None:
        text = json.dumps(body)
        for secret in (SECRET, str(v.fx.home), "Traceback"):
            self.assertNotIn(secret, text)


class TestDashboardTargetsFlow(_Case):
    def test_the_owner_delivers_a_unit_and_its_release_from_the_dashboard(self) -> None:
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

                v.upstream_round()
                self.assertEqual(v.refresh(7, release["pins"])[0], 200)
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

    def test_equal_numbers_on_both_targets_never_meet(self) -> None:
        from factonio.trail.gate_snapshots import read_gate_snapshot

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                release = v.ready_to_release()
                self.assertEqual(v.confirm(release)[0], 200)
                fork = read_gate_snapshot(v.fx.slug, 7, config["fork_repo"])
                self.assertIsNone(read_gate_snapshot(v.fx.slug, 7))
                self.assertEqual(v.refresh(7, release["pins"])[0], 200)
                self.assertEqual(read_gate_snapshot(v.fx.slug, 7, config["fork_repo"]), fork)
                up = read_gate_snapshot(v.fx.slug, 7)
                assert up is not None and fork is not None
                self.assertNotEqual(up["head_sha"], fork["head_sha"])
                v.upstream_round()
                detail = v.detail()
                self.assertEqual((detail["units"][0]["state"], detail["release"]["state"]), ("merged", "published"))
                self.assertEqual((detail["units"][0]["change"]["url"], detail["release"]["review"]["change"]["target_repo"]),
                                 (v.books[v.home][0] and self._url(v, v.home), None))

    def _url(self, v: _Board, repo: str) -> str:
        v._ask(repo)
        return v.url(v.changes[0])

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
            self.assertEqual(_run("integration-branch", v.ws, "--clear")[0], 0)
            self._refused(v, 409, action)
            self.assertEqual(_run("integration-branch", v.ws, "--set", "integ")[0], 0)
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
        with _board() as v:
            self.assertEqual(v.offers(), [])  # nobody looked at the fork yet
            v.look()
            v.move_base()
            v.look()
            (action,) = v.offers(enabled=False)
            self.assertFalse(action["enabled"])
            self.assertIn("Verify it again", action["disabled_reason"])
            self._refused(v, 409, action)
        with _board(verified=False) as v:
            v.look()
            self.assertEqual(v.offers(enabled=False), [])
        with _board() as v:
            release = v.ready_to_release()
            v.move_upstream()
            v.look()
            self.assertEqual(v.offers(), [])
            self._refused(v, 409, release)


if __name__ == "__main__":
    unittest.main()
