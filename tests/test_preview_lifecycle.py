"""Publish previews bound to delivery: which verified branches may be reviewed, what ends a review and how recovery finds
what was missed. Real Repositories, boards, Trail rows, publishes and recipe commands under an isolated home; only the
forge CLI is faked and runs execute in this process (`HostCase.drain`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Iterator, Optional
from unittest import mock

from tests import _mechanical_verify
from tests._env import write_spec
from tests._harness_fixtures import _git, _write, approve_test_repo
from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub
from tests._repo_fixtures import PublishGh, _complete, _set_repo_field, _trail_rows, known_workstream, seed_local_verification
from tests.test_formal_verification import _eligible
from tests.test_preview_host import LIVE, HostCase

import factonio
from factonio import trail
from factonio.config.config import get_repo
from factonio.config.preview_store import PreviewStoreUnavailable, previews_dir
from factonio.harness.approval import approve_harness
from factonio.orchestrator import preview_target, previews, spawn_verification_pair
from factonio.orchestrator.pause_actions import pause_workstream
from factonio.orchestrator.workstream_done import mark_workstream_done
from factonio.projections import preview_rows
from factonio.repos import (
    archive_workstream, merge_freshness, preview_host as host, preview_space as space, publish_pr, publish_verify, round_scope, verify_index,
)
from factonio.repos.forge import repo_identity
from factonio.repos.publish_change import local_publish_decision
from factonio.repos.publish_remote import base_target
from factonio.trail.countersign import build_specialist_countersign_evidence
from factonio.verification import preview as pv
from factonio.verification.merge_only import change_key

WS = "acme-svc-w"
ARTIFACT = 'printf "%s" "$BODY" > "$FACTONIO_PREVIEW_DATA_DIR/report.md"\n' \
           'printf \'{"artifact":"report.md"}\' > "$FACTONIO_PREVIEW_RESULT_PATH"\n'
NESTED = 'mkdir "$FACTONIO_PREVIEW_DATA_DIR/reports"\necho ok > "$FACTONIO_PREVIEW_DATA_DIR/reports/report.md"\n' \
         'printf \'{"artifact":"reports/report.md"}\' > "$FACTONIO_PREVIEW_RESULT_PATH"\n'


class LifecycleCase(HostCase):
    """`acme/svc` with a remote whose ``main`` exists. The owner's calls are made as the owner: this suite may itself run
    inside a worker."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(previews, "in_worker_context", return_value=False))
        known_workstream(WS)
        self.cards: list[str] = []

    def deliver(self, serve: str = LIVE, stop: str = "", *, branch: str = "feat/x", unit: Optional[str] = "one",
                verified: bool = True, workstream: str = WS, hint: Any = None, **recipe: Any) -> str:
        """A Build of ``unit`` left local on ``branch``, with its passing verification; returns its head."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        first = not self.cards
        (self.repo / "revision").write_text(str(len(self.cards)), encoding="utf-8")
        sha = self.commit(serve, stop, verify=False, **recipe).head_sha
        _git(self.repo, "branch", "-f", branch, sha)
        if first:
            origin = self.home.parent / "origin.git"
            _git(self.home.parent, "init", "-q", "--bare", str(origin))
            _git(self.repo, "remote", "add", "origin", str(origin))
            _git(self.repo, "push", "-q", "origin", f"{sha}:refs/heads/main")
        known_workstream(workstream)
        body = "- Repository: `acme/svc`\n" + (f"- Unit: `{unit}`\n" if unit else "")
        with connect_closing() as conn:
            card = kb.create_task(conn, title=f"[build] {unit or branch}", body=body, assignee="factonio",
                                  tenant=workstream, skills=["factonio:build"])
        _complete(card, None, phase="build", publish_policy="ask", repo="acme/svc", branch=branch, base_branch="main",
                  head_sha=sha, **({"preview_hint": hint} if hint else {}))
        self.cards.append(card)
        if verified:
            self.cards += seed_local_verification("acme/svc", branch, sha, workstream=workstream)
        return sha

    def open_round(self, branch: str, sha: str, unit: str) -> dict[str, Any]:
        """A new Verify round on ``sha``, its Cards not finished."""
        write_spec(WS)
        start_legacy_gate_stub()
        try:
            return spawn_verification_pair("acme-svc", WS, branch=branch, head_sha=sha, base_branch="main", unit=unit)
        finally:
            stop_legacy_gate_stub()

    def archive(self, *cards: str) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            for card in cards:
                self.assertTrue(kb.archive_task(conn, card))

    def deliver_change(self, unit: str, number: int, verdict: str) -> None:
        """A Build of ``unit`` that opened a Change itself, with its verification."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        sha = f"{number:040x}"
        change = f"- Pull Request: `acme/svc#{number}`\n- Expected HEAD SHA: `{sha}`\n"
        for kind, head in (("build", ""), ("verify-code", change), ("verify-behavior", change)):
            with connect_closing() as conn:
                card = kb.create_task(conn, title=f"[{kind}] {unit}", assignee="factonio", tenant=WS, skills=[f"factonio:{kind}"],
                                      body=f"- Repository: `acme/svc`\n- Unit: `{unit}`\n{head}")
            _complete(card, verdict if head else None, phase=kind, repo="acme/svc", pr_number=number, head_sha=sha)

    # --- the owner ---

    def rows(self, workstream: str = WS) -> list[dict[str, Any]]:
        return [dict(r) for r in previews.list_previews(workstream)]

    def row(self, **want: Any) -> dict[str, Any]:
        found = [r for r in self.rows() if all(r[k] == v for k, v in want.items())]
        self.assertEqual(len(found), 1, self.rows())
        return found[0]

    def offered(self, row: dict[str, Any]) -> dict[str, Optional[str]]:
        for a in row["actions"]:
            self.assertEqual(a["enabled"], a["disabled_reason"] is None)
        return {a["kind"]: a["disabled_reason"] for a in row["actions"]}

    def do(self, row: dict[str, Any], kind: str, **extra: Any) -> dict[str, Any]:
        """Send exactly the served pins of ``row``'s ``kind``."""
        action = next(a for a in row["actions"] if a["kind"] == kind)
        return dict(previews.act(kind, **action["pins"], **extra))

    def conflict(self, code: str, *args: Any, **kw: Any) -> str:
        before = self.records()
        with self.assertRaises(previews.PreviewError) as caught:
            self.do(*args, **kw)
        self.assertEqual((caught.exception.code, self.records(), self.queue), (code, before, []), str(caught.exception))
        return str(caught.exception)

    def reviewed(self, **want: Any) -> dict[str, Any]:
        """Start the offered review and let it get ready."""
        self.do(self.row(state="idle", **want), "start")
        self.drain()
        return self.row(state="ready", **want)

    def records(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in previews_dir().glob("*.json")} if previews_dir().is_dir() else {}

    def stored(self, preview_id: str) -> pv.Attempt:
        return next(a for r in host.STORE.read_all() for a in r.attempts if a.preview_id == preview_id)

    def cleaned(self, preview_id: str) -> bool:
        return self.logged(f"stopped.{preview_id}") == ["x"] and preview_id not in space.residue()

    # --- the delivery ---

    def publish(self, sha: str, gh: Any = None, branch: str = "feat/x", **kw: Any) -> dict[str, Any]:
        with mock.patch("factonio.repos._run_gh", gh or PublishGh(head=sha)):
            return publish_pr("acme/svc", branch, expected_head_sha=sha, title="x", base_branch="main", **kw)

    def hook(self, name: str, **kwargs: Any) -> None:
        """Fire the preview callbacks the plugin registers for ``name``."""
        ctx = mock.MagicMock()
        factonio._register_preview_hooks(ctx)
        for call in ctx.register_hook.call_args_list:
            if call.args[0] == name:
                call.args[1](**kwargs)

    @contextlib.contextmanager
    def missed(self) -> Iterator[None]:
        """The event's immediate notification never arrives."""
        with mock.patch.object(trail.decisions, "_WRITTEN_LISTENERS", []):
            yield


class TestPreviewTargets(LifecycleCase):
    def test_a_verified_ask_branch_offers_an_explicit_start_and_verification_starts_none(self) -> None:
        sha = self.deliver(hint="/items/42")
        row = self.row()
        self.assertEqual({k: row[k] for k in ("repo", "workstream", "unit_key", "branch", "head_sha", "kind", "state",
                                              "preview_id", "error", "url", "artifact")},
                         {"repo": "acme-svc", "workstream": WS, "unit_key": "local:feat/x", "branch": "feat/x",
                          "head_sha": sha, "kind": "live", "state": "idle", "preview_id": None, "error": None,
                          "url": None, "artifact": None})
        (action,) = row["actions"]
        self.assertEqual((action["label"], action["endpoint"], action["confirmation"], action["pins"]["preview_id"]),
                         ("Start preview", "/v2/previews/start", "none", None))
        previews.reconcile()
        previews.recover()
        self.assertEqual((previews_dir().exists(), self.queue, space.residue()), (False, [], set()))

        starting = self.do(row, "start")
        self.assertEqual((starting["state"], starting["url"], list(self.offered(starting))), ("starting", None, ["stop"]))
        self.assertEqual(self.queue[0][0]["hint"], "/items/42")
        self.assertIn("changed", self.conflict_after_queue(row))
        self.drain()
        ready = self.row()
        self.assertEqual((ready["state"], ready["url"]),
                         ("ready", f"http://127.0.0.1:{self.stored(ready['preview_id']).port}/"))

    def conflict_after_queue(self, row: dict[str, Any]) -> str:
        """The same pins sent twice: the second submission conflicts and opens no second run."""
        runs = len(self.queue)
        with self.assertRaises(previews.PreviewError) as caught:
            self.do(row, "start")
        self.assertEqual((caught.exception.code, len(self.queue)), ("conflict", runs))
        return str(caught.exception)

    def test_no_recipe_no_request_and_no_verification_offer_nothing(self) -> None:
        sha = self.deliver(verified=False)
        self.assertEqual(self.rows(), [])  # unverified
        seed_local_verification("acme/svc", "feat/x", sha, workstream=WS)
        self.assertEqual(len(self.rows()), 1)
        for fields in ({"publish_policy": "auto"}, {"publish_policy": "sometimes"}, {"local_only": True}):
            with self.subTest(fields=fields):
                _set_repo_field("acme-svc", **{"publish_policy": "ask", "local_only": False, **fields})
                self.assertEqual(self.rows(), [])
        _set_repo_field("acme-svc", publish_policy="ask", local_only=False)
        (self.repo / ".factonio/harness.json").unlink()
        _git(self.repo, "commit", "-qam", "no recipe")
        plain = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "branch", "-f", "feat/x", plain)
        self.assertEqual(self.rows(), [])  # the branch moved off the verified revision
        with mock.patch.object(previews, "committed_recipe", return_value=None):
            _git(self.repo, "branch", "-f", "feat/x", sha)
            self.assertEqual(self.rows(), [])
        with self.assertRaises(previews.PreviewError) as caught:
            self.rows("nobody-knows")
        self.assertEqual(caught.exception.code, "not_found")

    def test_a_held_candidate_is_shown_but_cannot_start(self) -> None:
        self.deliver(unit=None)  # a Build without a Unit stamp is known by its branch
        _set_repo_field("acme-svc", specialist_reviewers=[
            {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}])
        self.assertIn("specialist review", self.offered(self.row())["start"] or "")
        _set_repo_field("acme-svc", specialist_reviewers=[])
        entry = get_repo("acme-svc")
        assert entry is not None
        trail.record_remote_base(base_target(entry, "origin", "main"), "missing", int(time.time() * 1000))
        row = self.row()
        self.assertEqual(self.offered(row), {"start": "Base branch 'main' does not exist on acme/svc"})
        self.conflict("conflict", row, "start")

    def test_a_workstream_bound_to_an_integration_fork_cannot_start_what_publish_refuses(self) -> None:
        self.deliver()
        offered = self.row()
        trail.log_decision(phase="orchestrate", decision="start_workstream", why="x", result="started",
                           repo_slug="acme-svc", workstream=WS, evidence={"integration_branch": "release/x"})
        self.assertEqual(self.offered(self.row()), {"start": previews.INTEGRATION})
        self.conflict("conflict", offered, "start")

    def test_a_start_without_approval_says_how_to_enable_it(self) -> None:
        sha = self.deliver(approve=False)
        reason = self.offered(self.row())["start"] or ""
        self.assertIn(f"hermes factonio harness approve acme-svc --ref {sha}", reason)
        self.conflict("conflict", self.row(), "start")
        approve_test_repo(self.repo)
        self.assertEqual(self.offered(self.row()), {"start": None})

    def test_the_target_is_checked_again_when_the_owner_acts_and_before_a_result_is_shown(self) -> None:
        self.deliver()
        row = self.row()
        rejected = {"verified": False, "reason": "rejected meanwhile", "lanes": []}
        judge = publish_verify.local_branch_verification_status

        def rejected_meanwhile(*args: Any, **kw: Any) -> dict[str, Any]:
            """The read the row is served from still passes; the check after it does not."""
            return judge(*args, **kw) if kw.get("facts") is not None else rejected

        with mock.patch.object(publish_verify, "local_branch_verification_status", rejected_meanwhile):
            self.assertIn("not locally verified", self.conflict("conflict", row, "start"))
        blocked = {"state": "blocked", "reason": "x"}
        with mock.patch("factonio.repos.publish_change.specialist_review", return_value=blocked):
            self.assertIn("specialist review", self.conflict("conflict", row, "start"))
        with mock.patch("factonio.orchestrator.preview_target.published_revisions", side_effect=sqlite3.OperationalError("/x")):
            self.conflict("store_unavailable", row, "start")
        started = self.do(row, "start")
        with mock.patch("factonio.repos.publish_verify.local_branch_verification_status", return_value=rejected):
            self.drain()
        failed = self.row(preview_id=started["preview_id"])
        self.assertEqual((failed["state"], failed["url"]), ("failed", None))
        self.assertIn("not locally verified", failed["error"])
        self.assertTrue(self.cleaned(started["preview_id"]))
        again = self.do(failed, "retry")
        self.assertNotEqual(again["preview_id"], started["preview_id"])
        self.drain()
        self.assertEqual(self.row()["state"], "ready")

    def test_a_failed_branch_lookup_is_never_reported_as_a_moved_branch(self) -> None:
        self.deliver()
        ready = self.reviewed()
        attempt = self.stored(ready["preview_id"])
        ref = next(r.ref for r in host.STORE.read_all())
        gone = self.repo.with_name("moved-away")
        failures = {
            "timeout": mock.patch.object(preview_target, "run_git_ro", side_effect=subprocess.TimeoutExpired("git", 30)),
            "exit status": mock.patch.object(preview_target, "run_git_ro",
                                             return_value=subprocess.CompletedProcess([], 128, "", "")),
            "no registered checkout": mock.patch.object(preview_target, "registered_checkout", return_value=None)}
        for label, failure in failures.items():
            with self.subTest(label), failure:
                self.assertEqual(preview_target.target_refusal(ref, attempt.candidate), preview_target.UNKNOWN)
        for label in ("timeout", "exit status"):
            with self.subTest(label, shown=True), failures[label]:
                hidden = self.row()
                self.assertEqual((hidden["state"], hidden["url"], hidden["error"]), ("ready", None, preview_rows.UNCONFIRMED))
        self.repo.rename(gone)
        self.assertEqual(preview_target.target_refusal(ref, attempt.candidate), preview_target.UNKNOWN)
        gone.rename(self.repo)
        self.assertEqual(self.row(), ready)
        _git(self.repo, "branch", "-D", "feat/x")  # Git answers: there is no such branch
        self.assertEqual(preview_target.target_refusal(ref, attempt.candidate), "The branch is no longer at this revision.")
        self.assertEqual(self.row()["error"], preview_rows.MOVED)

    def test_a_read_never_fetches_what_a_partial_clone_lacks(self) -> None:
        _write(self.repo, ".factonio/verify.md", "# Verify\n")
        sha = self.deliver()
        origin = str(self.home.parent / "origin.git")
        _git(self.home.parent / "origin.git", "config", "uploadpack.allowAnySHA1InWant", "true")
        _git(self.home.parent / "origin.git", "config", "uploadpack.allowFilter", "true")
        for key, value in (("remote.origin.url", origin), ("remote.origin.promisor", "true"),
                           ("remote.origin.partialclonefilter", "blob:none"), ("extensions.partialClone", "origin")):
            _git(self.repo, "config", key, value)
        offered = self.row()
        objects = self.repo / ".git" / "objects"
        for rel in (".factonio/harness.json", ".factonio/verify.md"):
            with self.subTest(rel):
                blob = _git(self.repo, "rev-parse", f"{sha}:{rel}")
                (objects / blob[:2] / blob[2:]).unlink()
                before = sorted(p.relative_to(objects) for p in objects.rglob("*"))
                self.assertEqual(self.rows(), [])
                self.assertEqual(sorted(p.relative_to(objects) for p in objects.rglob("*")), before)
                approve_harness("acme-svc", ref=sha)  # the owner's approval still fetches it
                self.assertEqual(self.row(), offered)

    def test_two_units_are_reviewed_independently(self) -> None:
        self.deliver()
        self.deliver(branch="feat/y", unit="two")
        one, two = self.reviewed(branch="feat/x"), self.reviewed(branch="feat/y")
        self.assertNotEqual((one["head_sha"], one["url"]), (two["head_sha"], two["url"]))
        self.do(one, "stop")
        self.drain()
        self.assertEqual(self.row(branch="feat/y")["url"], two["url"])


class TestPreviewActions(LifecycleCase):
    def test_a_worker_is_refused_before_anything_is_read(self) -> None:
        with mock.patch.object(previews, "in_worker_context", return_value=True), \
                mock.patch.object(host.STORE, "read_all", side_effect=AssertionError("read")), \
                self.assertRaises(previews.PreviewError) as caught:
            previews.act("start", workstream="", unit_key="", expected_head_sha="", version="", preview_id=None)
        self.assertEqual(caught.exception.code, "forbidden")

    def test_invalid_requests_are_told_apart_from_unknown_and_stale_ones(self) -> None:
        self.deliver()
        pins = self.row()["actions"][0]["pins"]
        for over in ({"workstream": "no/slug"}, {"unit_key": ""}, {"expected_head_sha": "abc"}, {"version": 3},
                     {"preview_id": "x"}, {"confirm": True}):
            with self.subTest(over=over), self.assertRaises(previews.PreviewError) as caught:
                previews.act("start", **{**pins, **over})
            self.assertEqual(caught.exception.code, "invalid_request")
        for action, over, code in (("publish", {}, "invalid_request"), ("stop", {}, "invalid_request"),
                                   ("clear", {"preview_id": "a" * 32}, "invalid_request"),
                                   ("stop", {"preview_id": "a" * 32}, "not_found"),
                                   ("start", {"unit_key": "local:other"}, "not_found"),
                                   ("start", {"expected_head_sha": "f" * 40}, "conflict"),
                                   ("start", {"version": "0" * 32}, "conflict")):
            with self.subTest(action=action, over=over), self.assertRaises(previews.PreviewError) as caught:
                previews.act(action, **{**pins, **over})
            self.assertEqual(caught.exception.code, code)
        self.assertEqual((self.records(), self.queue), ({}, []))

    def test_stop_keeps_the_publish_request_and_a_late_result_never_shows(self) -> None:
        self.deliver()
        starting = self.do(self.row(), "start")
        stopped = self.do(starting, "stop")
        self.assertEqual((stopped["state"], stopped["url"], stopped["actions"]), ("cleaning", None, []))
        self.drain()  # the fenced start first, then its cleanup
        after = self.row()
        self.assertEqual((after["state"], after["url"], self.offered(after)), ("closed", None, {"start": None}))
        (unit,) = previews.facade().load_views(only=WS)[0][0]["units"]
        self.assertEqual([a["pins"]["branch"] for a in unit["actions"] if a["kind"] == "publish_change"], ["feat/x"])
        self.assertEqual(_trail_rows("publish_change"), [])

    def test_an_unreadable_store_fails_closed_without_detail(self) -> None:
        self.deliver()
        row = self.reviewed()
        path = next(previews_dir().glob("*.json"))
        path.write_text("{", encoding="utf-8")
        for call in (lambda: previews.list_previews(WS), previews.list_cleanup, lambda: self.do(row, "stop"),
                     lambda: previews.read_artifact(row["preview_id"])):
            with self.assertRaises(previews.PreviewError) as caught:
                call()
            self.assertEqual((caught.exception.code, str(caught.exception)), ("store_unavailable", previews.UNAVAILABLE))
        with self.assertRaises(PreviewStoreUnavailable):
            previews.reconcile()
        previews.recover()  # the background loop survives it


class TestPreviewArtifacts(LifecycleCase):
    def test_a_current_artifact_is_read_redacted_and_only_while_current(self) -> None:
        body = f"BODY='# Report\nsee {self.home}/x\nok'\n"
        self.deliver(body + ARTIFACT, kind="artifact")
        self.assertEqual(self.row()["actions"][0]["label"], "Prepare artifact")
        row = self.reviewed()
        self.assertEqual((row["url"], row["artifact"]["endpoint"], row["artifact"]["display"]),
                         (None, f"/v2/previews/{row['preview_id']}/artifact", "text"))
        served = previews.read_artifact(row["preview_id"])
        self.assertTrue(served.redacted)
        self.assertTrue((served.text or "").startswith("# Report\n") and (served.text or "").endswith("ok"), served.text)
        self.assertNotIn(str(self.home), served.text or "")
        path = host.material_dir(row["preview_id"]) / "report.md"
        original = path.read_bytes()
        path.write_bytes(original.replace(b"ok", b"no"))
        self.artifact_refused("forbidden", row["preview_id"])
        path.write_bytes(original)
        self.assertEqual(previews.read_artifact(row["preview_id"]).text, served.text)

        real = previews.serve_artifact

        def retired_meanwhile(*args: Any, **kw: Any) -> Any:
            found = real(*args, **kw)
            self.do(row, "stop")
            return found

        with mock.patch.object(previews, "serve_artifact", retired_meanwhile):
            self.artifact_refused("not_found", row["preview_id"])
        self.artifact_refused("not_found", row["preview_id"])
        self.artifact_refused("not_found", "../../etc/passwd")
        self.artifact_refused("invalid_request", 7)

    def test_a_specialist_hold_hides_a_ready_result_until_it_clears(self) -> None:
        self.deliver("BODY=ok\n" + ARTIFACT, kind="artifact")
        self.deliver(branch="feat/y", unit="two")
        artifact, live = self.reviewed(branch="feat/x"), self.reviewed(branch="feat/y")
        before = self.records()
        self.require_specialist()
        for ready in (artifact, live):
            self.assertEqual(self.row(preview_id=ready["preview_id"]),
                             {**ready, "url": None, "artifact": None, "error": preview_rows.SPECIALIST})
        self.artifact_refused("not_found", artifact["preview_id"])
        previews.reconcile()
        self.assertEqual(self.records(), before)  # held, not ended
        self.require_specialist(False)
        self.assertEqual([self.row(preview_id=r["preview_id"]) for r in (artifact, live)], [artifact, live])
        self.assertEqual(previews.read_artifact(artifact["preview_id"]).text, "ok")

        real = previews.serve_artifact

        def blocked_meanwhile(*args: Any, **kw: Any) -> Any:
            self.require_specialist()
            return real(*args, **kw)

        with mock.patch.object(previews, "serve_artifact", blocked_meanwhile):
            self.artifact_refused("not_found", artifact["preview_id"])

    def test_no_later_round_or_policy_clears_a_specialist_hold(self) -> None:
        for after in ("policy", "pending round", "rejected round"):
            with self.subTest(after):
                branch = f"feat/{after.replace(' ', '-')}"
                sha = self.deliver("BODY=ok\n" + ARTIFACT, kind="artifact", branch=branch, unit=after.split()[0])
                live_sha = self.deliver(branch=f"{branch}-live", unit=f"{after.split()[0]}-live")
                ready = [self.reviewed(branch=branch), self.reviewed(branch=f"{branch}-live")]
                before = self.records()
                self.require_specialist()
                self.hidden(ready, preview_rows.SPECIALIST)
                if after == "policy":
                    _set_repo_field("acme-svc", publish_policy="auto")
                elif after == "pending round":
                    self.open_held_round(branch, sha, "pending")
                    self.open_held_round(f"{branch}-live", live_sha, "pending-live")
                else:
                    for name, head in ((branch, sha), (f"{branch}-live", live_sha)):
                        seed_local_verification("acme/svc", name, head, workstream=WS, verdict="reject")
                self.hidden(ready, preview_rows.SPECIALIST)
                previews.reconcile()
                self.assertEqual(self.records(), before)  # held, not ended
                self.require_specialist(False)
                if after == "policy":  # still verified, but no publish request waits for the owner
                    self.hidden(ready, preview_rows.NOT_WAITING)
                    previews.reconcile()
                    self.assertEqual(self.records(), before)
                    _set_repo_field("acme-svc", publish_policy="ask")
                    self.assertEqual([self.row(preview_id=r["preview_id"]) for r in ready], ready)
                    self.assertEqual(previews.read_artifact(ready[0]["preview_id"]).text, "ok")
                for row in ready:
                    self.do(self.row(preview_id=row["preview_id"]), "stop")
                self.drain()
                self.assertTrue(all(self.cleaned(r["preview_id"]) for r in ready))

    def test_a_revision_that_is_no_longer_verified_is_hidden_but_not_ended(self) -> None:
        sha = self.deliver("BODY=ok\n" + ARTIFACT, kind="artifact")
        ready = self.reviewed()
        before = self.records()
        with mock.patch("factonio.repos.publish_verify.local_branch_verification_status",
                        side_effect=sqlite3.OperationalError("disk")):
            self.hidden([ready], preview_rows.UNCONFIRMED)
        self.assertEqual(self.row(), ready)
        seed_local_verification("acme/svc", "feat/x", sha, workstream=WS, verdict="reject")
        self.hidden([ready], preview_rows.UNVERIFIED)
        previews.reconcile()
        self.assertEqual(self.records(), before)
        self.do(self.row(), "stop")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))

    def hidden(self, ready: list[dict[str, Any]], why: str) -> None:
        for row in ready:
            self.assertEqual(self.row(preview_id=row["preview_id"]), {**row, "url": None, "artifact": None, "error": why})
            self.artifact_refused("not_found", row["preview_id"])

    def open_held_round(self, branch: str, sha: str, unit: str) -> None:
        opened = self.open_round(branch, sha, unit)
        self.assertEqual(opened["specialists"]["reviewers"][0]["status"], "pending")

    def test_an_artifact_is_refused_once_a_directory_on_its_way_was_replaced(self) -> None:
        self.deliver(NESTED, kind="artifact")
        row = self.reviewed()
        data = host.material_dir(row["preview_id"])
        code = "import sys; from factonio.orchestrator import previews; print(previews.read_artifact(sys.argv[1]).text)"
        fresh = subprocess.run([sys.executable, "-c", code, row["preview_id"]], capture_output=True, text=True, timeout=120,
                               env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
        self.assertEqual(fresh.stdout.strip(), "ok", fresh.stderr)  # after a restart
        for directory in (data / "reports", data):
            with self.subTest(directory.name):
                old = directory.with_name("old")
                directory.rename(old)
                directory.mkdir(mode=0o700)
                for child in list(old.iterdir()):
                    child.rename(directory / child.name)  # the very same file, unchanged
                self.artifact_refused("forbidden", row["preview_id"])
                for child in list(directory.iterdir()):
                    child.rename(old / child.name)
                directory.rmdir()
                old.rename(directory)
                self.assertEqual(previews.read_artifact(row["preview_id"]).text, "ok\n")

    def test_an_older_record_without_the_directories_is_never_served(self) -> None:
        self.deliver(NESTED, kind="artifact")
        row = self.reviewed()
        path = next(previews_dir().glob("*.json"))
        record = json.loads(path.read_text(encoding="utf-8"))
        artifact = record["current"]["artifact"]
        artifact["device"], artifact["inode"] = artifact.pop("identity")[-1]
        path.write_text(json.dumps(record), encoding="utf-8")
        self.artifact_refused("forbidden", row["preview_id"])
        self.do(self.row(), "stop")
        self.drain()
        self.assertTrue(self.cleaned(row["preview_id"]))

    def require_specialist(self, required: bool = True) -> None:
        """A required reviewer that has not reviewed yet blocks every revision."""
        reviewer = {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}
        _set_repo_field("acme-svc", specialist_reviewers=[reviewer] if required else [])

    def artifact_refused(self, code: str, preview_id: Any) -> None:
        with self.assertRaises(previews.PreviewError) as caught:
            previews.read_artifact(preview_id)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.home), str(caught.exception))


class TestReplacement(LifecycleCase):
    def test_a_moved_branch_hides_the_review_and_a_verified_one_ends_it(self) -> None:
        old = self.deliver()
        ready = self.reviewed()
        new = self.deliver(verified=False)
        before = self.records()
        hidden = self.row()
        self.assertEqual((hidden["head_sha"], hidden["state"], hidden["url"]), (old, "ready", None))
        self.assertIn("no longer at this revision", hidden["error"])
        self.assertEqual(self.offered(hidden), {"stop": None})
        previews.reconcile()
        self.assertEqual(self.records(), before)  # an unverified head replaces nothing

        self.cards += seed_local_verification("acme/svc", "feat/x", new, workstream=WS)
        self.assertEqual({(r["head_sha"], r["state"], r["url"]) for r in self.rows()},
                         {(old, "cleaning", None), (new, "idle", None)})
        self.assertEqual(self.records(), before)  # a read only shows it
        self.hook("kanban_task_completed", task_id=self.cards[-1])
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))
        self.assertEqual([(r["head_sha"], r["state"], self.offered(r)) for r in self.rows()], [(new, "idle", {"start": None})])

    def test_the_replacement_holds_when_the_unit_key_changes(self) -> None:
        self.deliver()
        ready = self.reviewed()
        new = self.deliver(branch="feat/x-2")
        self.assertEqual(_git(self.repo, "rev-parse", "feat/x"), ready["head_sha"])
        row = self.row(state="idle")
        self.assertEqual((row["unit_key"], row["head_sha"]), ("local:feat/x-2", new))
        # Starting the new revision first stores the end of the old one, which the pins were read with.
        self.do(row, "start")
        self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))
        self.assertEqual([(r["branch"], r["state"]) for r in self.rows()], [("feat/x-2", "ready")])

    def test_a_newer_verified_revision_replaces_the_review_under_every_policy(self) -> None:
        for number, how in enumerate(("ask", "auto", "change"), 7):
            with self.subTest(how):
                self.addCleanup(_set_repo_field, "acme-svc", publish_policy="ask")
                old = self.deliver(branch=f"feat/{how}", unit=how)
                self.deliver(branch=f"feat/{how}-other", unit=f"{how}-other")
                ready, other = self.reviewed(branch=f"feat/{how}"), self.reviewed(branch=f"feat/{how}-other")
                before = self.records()
                _set_repo_field("acme-svc", publish_policy="ask" if how == "ask" else "auto")
                if how == "change":
                    self.deliver_change(how, number, "reject")
                    previews.reconcile()
                    self.assertEqual(self.records(), before)
                    self.deliver_change(how, number + 10, "pass")
                else:
                    self.deliver(branch=f"feat/{how}-2", unit=how)
                self.assertEqual(_git(self.repo, "rev-parse", f"feat/{how}"), old)  # its own branch never moved
                shown = self.row(preview_id=ready["preview_id"])
                self.assertEqual((shown["state"], shown["url"]), ("cleaning", None))
                previews.reconcile()
                self.assertEqual([(r["preview_id"], r["state"]) for r in previews.list_cleanup()],
                                 [(ready["preview_id"], "cleaning")])
                self.assertEqual(self.stored(other["preview_id"]).state, "ready")  # another Unit's
                self.drain()
                self.assertTrue(self.cleaned(ready["preview_id"]))
                _set_repo_field("acme-svc", publish_policy="ask")
                self.assertEqual([r["branch"] for r in self.rows() if "start" in self.offered(r) and r["branch"].startswith(
                    f"feat/{how}")], [f"feat/{how}-2"] if how != "change" else [])

    def test_an_older_verified_branch_never_replaces_the_review_of_a_newer_one(self) -> None:
        for event in ("pending", "rejected", "rebuilt"):
            with self.subTest(event):
                old, new = f"feat/{event}", f"feat/{event}-2"
                self.deliver(branch=old, unit=event)
                sha = self.deliver(branch=new, unit=event)
                ready = self.reviewed(branch=new)
                before = self.records()
                if event == "pending":
                    opened = self.open_round(new, sha, event)
                elif event == "rejected":
                    rejected = seed_local_verification("acme/svc", new, sha, workstream=WS, verdict="reject")
                else:
                    rebuilt = self.deliver(branch=new, unit=event, verified=False)
                why = preview_rows.MOVED if event == "rebuilt" else preview_rows.UNVERIFIED
                self.assertEqual([r for r in self.rows() if r["branch"] in (old, new)],
                                 [{**ready, "url": None, "error": why}])  # and no start on the older branch
                self.hook("kanban_task_completed", task_id=self.cards[-1])
                previews.reconcile()
                self.assertEqual((self.records(), self.queue, previews.list_cleanup()), (before, [], []))

                if event == "rebuilt":
                    seed_local_verification("acme/svc", new, rebuilt, workstream=WS)
                else:
                    if event == "pending":
                        for card in (opened["verify_code_task_id"], opened["verify_behavior_task_id"]):
                            _complete(card, "pass", head_sha=sha)
                    else:  # Publish refuses a head while a rejecting Card of it is on the board
                        self.archive(*rejected)
                    self.assertEqual(self.row(branch=new), ready)  # it passed again
                    previews.reconcile()
                    self.assertEqual(self.records(), before)
                    self.deliver(branch=new if event == "pending" else f"feat/{event}-3", unit=event)
                previews.reconcile()
                self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
                self.drain()
                self.assertTrue(self.cleaned(ready["preview_id"]))

    def test_a_start_is_spent_when_the_same_revision_is_offered_from_another_branch(self) -> None:
        sha = self.deliver()
        first = self.row()
        self.deliver_again("feat/y", sha)
        moved = self.row()
        self.assertEqual((moved["head_sha"], moved["branch"]), (sha, "feat/y"))
        with mock.patch.object(previews, "_offer", self.one_key(first["unit_key"])):
            self.assertEqual(self.row()["unit_key"], first["unit_key"])
            self.conflict("conflict", first, "start")

    def deliver_again(self, branch: str, sha: str) -> None:
        """Another Build of Unit one that left the same ``sha`` on ``branch``."""
        self.deliver(branch=branch)
        _git(self.repo, "branch", "-f", branch, sha)
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("UPDATE task_runs SET metadata = json_set(metadata, '$.head_sha', ?) WHERE task_id = ?",
                         (sha, self.cards[-3]))
            conn.commit()
        self.cards += seed_local_verification("acme/svc", branch, sha, workstream=WS)

    def one_key(self, key: str) -> Any:
        """Offers under one public ``key``: it is display data, so only the version tells two branches apart."""
        real = previews._offer

        def offer(*args: Any) -> Any:
            found = real(*args)
            return found._replace(candidate=replace(found.candidate, unit_key=key))
        return offer

    def test_an_older_branch_is_not_offered_while_a_newer_build_waits_for_verification(self) -> None:
        self.deliver()
        offered = self.row()
        new = self.deliver(branch="feat/x-2", verified=False)
        self.assertEqual(self.rows(), [])
        self.conflict("not_found", offered, "start")
        seed_local_verification("acme/svc", "feat/x-2", new, workstream=WS)
        self.assertEqual(self.offered(self.row(branch="feat/x-2")), {"start": None})

    def test_a_review_stays_in_view_when_its_newer_build_is_archived(self) -> None:
        old = self.deliver()
        first = len(self.cards)
        self.deliver(branch="feat/x-2")
        ready = self.reviewed()
        before = self.records()
        self.archive(*self.cards[first:])
        previews.reconcile()
        self.assertEqual(self.records(), before)
        self.assertEqual(self.rows(), [{**ready, "url": None, "error": preview_rows.UNVERIFIED}])
        self.do(self.row(), "stop")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))
        self.assertEqual([(r["head_sha"], self.offered(r)) for r in self.rows()], [(old, {"start": None})])

    def test_an_older_cleanup_problem_never_blocks_the_new_revision(self) -> None:
        self.deliver(stop="exit 3\n")
        old = self.reviewed()
        self.deliver()
        previews.reconcile()
        self.drain()
        owed = self.row(state="cleanup_failed")
        self.assertEqual((owed["preview_id"], self.offered(owed)), (old["preview_id"], {"retry-cleanup": None}))
        self.assertIn("status 3", owed["error"])
        self.do(self.row(state="idle"), "start")
        self.drain()
        self.assertEqual(sorted(r["state"] for r in self.rows()), ["cleanup_failed", "ready"])

    def test_a_replaced_failed_start_is_cleaned_up_with_the_pins_of_either_read(self) -> None:
        self.deliver("exit 4\n", stop="exit 3\n")
        self.do(self.row(state="idle"), "start")
        self.drain()
        self.deliver()  # nothing reconciled yet
        owed = self.row(state="cleanup_failed")
        self.assertEqual([dict(r) for r in previews.list_cleanup()], [owed])
        self.assertEqual(self.do(owed, "retry-cleanup")["state"], "cleaning")
        self.drain()
        (owed,) = previews.list_cleanup()
        previews.reconcile()  # the replacement is stored between the read and the action
        self.assertEqual(self.do(dict(owed), "retry-cleanup")["state"], "cleaning")

    def test_a_replaced_failed_start_that_lost_its_approval_is_cleared_with_the_pins_of_either_read(self) -> None:
        for read in ("previews", "cleanup"):
            with self.subTest(read):
                self.deliver("exit 4\n", stop="exit 3\n", branch=f"feat/{read}", unit=read)
                self.do(self.row(state="idle", branch=f"feat/{read}"), "start")
                self.drain()
                self.deliver(branch=f"feat/{read}", unit=read)
                approve_harness("acme-svc", revoke=True)  # nothing reconciled yet
                owed = self.row(state="cleanup_blocked")
                self.assertEqual([dict(r) for r in previews.list_cleanup()], [owed])
                if read == "cleanup":
                    previews.reconcile()
                    self.assertEqual(self.row(state="cleanup_blocked"), owed)  # stored exactly as it was shown
                self.assertEqual(self.do(owed, "clear", confirm=True)["state"], "closed")
                self.drain()
                self.assertEqual(previews.list_cleanup(), [])


class SuccessorCase(LifecycleCase):
    """A ready review of ``feat/x`` and a newer Build that may replace it."""

    def build(self, *, unit: Optional[str], policy: str = "auto", metadata: Optional[str] = None, **handoff: Any) -> str:
        """A finished Build with exactly this ``handoff``; ``metadata`` replaces what its run recorded."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        body = "- Repository: `acme/svc`\n" + (f"- Unit: `{unit}`\n" if unit else "")
        with connect_closing() as conn:
            card = kb.create_task(conn, title="[build] next", body=body, assignee="factonio", tenant=WS,
                                  skills=["factonio:build"])
        _complete(card, None, phase="build", publish_policy=policy, repo="acme/svc", **handoff)
        if metadata is not None:
            with connect_closing() as conn:
                conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = ?", (metadata, card))
                conn.commit()
        return str(card)

    def verify(self, *change: int, fast: bool = False, **kw: Any) -> dict[str, Any]:
        """Open a real Verify round; ``fast``: Mechanical Checks stand in for its Behavior Check."""
        write_spec(WS)
        start_legacy_gate_stub()
        try:
            opened = spawn_verification_pair("acme-svc", WS, *change, **({"fast_path": _eligible()} if fast else {}), **kw)
        finally:
            stop_legacy_gate_stub()
        self.assertEqual(opened["verify_behavior_task_id"] is None, fast, opened)
        return opened

    def passed(self, opened: dict[str, Any], sha: str) -> None:
        for card in opened["spawned_cards"]:
            _complete(card, "pass", head_sha=sha)

    def successor(self, how: str, sha: str, *, unit: Optional[str], branch: str = "feat/x", fast: bool = False) -> None:
        """A verified newer Build that left ``branch`` local or opened Change 17 from it."""
        if how == "local":
            self.passed(self.verify(branch=branch, head_sha=sha, base_branch="main", unit=unit, fast=fast), sha)
        else:
            build = self.build(unit=unit, pr_number=17, branch=branch, head_sha=sha)
            self.passed(self.verify(17, head_sha=sha, impl_card_id=build, unit=unit, fast=fast), sha)

    def break_receipt(self, how: str) -> None:
        with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn:
            ((rowid, raw),) = conn.execute("SELECT rowid, evidence_json FROM decisions WHERE decision = 'spawn_verify'").fetchall()
            ev = json.loads(raw)
            if how == "missing":
                del ev["mechanical_checks_receipt"]
            elif how == "failed":
                ev["mechanical_checks_receipt"]["ok"] = False
            else:
                ev["head_sha"] = "c" * 40
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'decisions'").fetchall():
                conn.execute(f"DROP TRIGGER {name}")  # the store refuses the damage this case needs
            conn.execute("UPDATE decisions SET evidence_json = ? WHERE rowid = ?", (json.dumps(ev), rowid))
            conn.commit()

    def each(self) -> Iterator[tuple[str, str, Optional[str], str]]:
        """``(policy, how, Unit stamp, label)``, each on boards and stores of its own names."""
        for policy in ("ask", "auto"):
            for how in ("local", "change"):
                for unit in ("one", None):
                    yield policy, how, unit, f"{policy} {how} {'stamped' if unit else 'branch only'}"

    def fresh(self) -> None:
        """Start the next case from an empty home."""
        self.doCleanups()
        self.setUp()

    def assert_replaced(self, old: dict[str, Any]) -> None:
        """Hidden at once, stored once with one cleanup, unchanged by a replay, and closed by the drain."""
        before = self.records()
        shown = self.row(preview_id=old["preview_id"])
        self.assertEqual((shown["state"], shown["url"], shown["artifact"]), ("cleaning", None, None))
        self.assertEqual(self.records(), before)
        self.hook("kanban_task_completed", task_id=self.cards[0])
        stored = self.records()
        self.assertEqual([(r["preview_id"], r["state"]) for r in previews.list_cleanup()], [(old["preview_id"], "cleaning")])
        previews.reconcile()
        previews.recover()
        self.assertEqual((self.records(), len(self.queue)), (stored, 1))
        self.drain()
        self.assertTrue(self.cleaned(old["preview_id"]))
        self.assertEqual((previews.list_cleanup(), self.stored_state(old)), ([], "closed"))

    def stored_state(self, old: dict[str, Any]) -> str:
        return next((a.state for r in host.STORE.read_all() for a in r.attempts if a.preview_id == old["preview_id"]), "closed")

    def assert_kept(self, old: dict[str, Any], before: dict[str, bytes]) -> None:
        previews.reconcile()
        previews.recover()
        self.assertEqual((self.records(), self.queue, previews.list_cleanup()), (before, [], []))
        self.assertEqual(self.stored_state(old), "ready")


class TestBranchSuccessor(SuccessorCase):
    def test_a_verified_successor_on_the_same_branch_replaces_the_review_however_it_is_delivered(self) -> None:
        for policy, how, unit, label in self.each():
            with self.subTest(label):
                self.fresh()
                self.deliver(unit=unit)
                old = self.reviewed()
                _set_repo_field("acme-svc", publish_policy=policy)
                if how == "local":
                    sha = self.deliver(unit=unit, verified=False)
                else:
                    sha = "b" * 40
                self.successor(how, sha, unit=unit)
                self.assert_replaced(old)
                starts = [r["head_sha"] for r in self.rows() if "start" in self.offered(r)]
                self.assertEqual(starts, [sha] if (policy, how) == ("ask", "local") else [])

    def test_a_change_that_is_not_the_same_unit_or_not_proven_replaces_nothing(self) -> None:
        sha = "b" * 40
        cases: dict[str, dict[str, Any]] = {
            "unrelated branch": {"branch": "feat/other"}, "no branch": {}, "blank branch": {"branch": " "},
            "unreadable handoff": {"branch": "feat/x", "metadata": "{"}, "unverified": {"branch": "feat/x"}}
        for policy in ("ask", "auto"):
            for label, handoff in cases.items():
                with self.subTest(f"{policy} {label}"):
                    self.fresh()
                    self.deliver(unit=None)
                    old, before = self.reviewed(), self.records()
                    _set_repo_field("acme-svc", publish_policy=policy)
                    build = self.build(unit=None, pr_number=17, head_sha=sha, **handoff)
                    if label != "unverified":
                        self.passed(self.verify(17, head_sha=sha, impl_card_id=build), sha)
                    self.assert_kept(old, before)
                    row = self.row(preview_id=old["preview_id"])
                    self.assertEqual((row["state"], row["url"]), ("ready", old["url"] if policy == "ask" else None))

    def test_the_checks_of_a_named_unit_never_verify_a_build_without_one(self) -> None:
        for unit in ("other", None):
            with self.subTest(reviewed=unit):
                self.fresh()
                sha = "b" * 40
                self.deliver(unit=None)
                old, before = self.reviewed(), self.records()
                build = self.build(unit=None, pr_number=17, branch="feat/x", head_sha=sha)
                self.passed(self.verify(17, head_sha=sha, impl_card_id=build, unit=unit), sha)
                if unit is None:
                    self.assert_replaced(old)
                else:
                    self.assert_kept(old, before)
                    self.assertEqual(self.rows(), [old])

    def test_a_late_verdict_on_an_older_change_never_replaces_a_newer_review(self) -> None:
        sha = "b" * 40
        self.deliver(branch="feat/old", unit="other")
        build = self.build(unit=None, pr_number=17, branch="feat/x", head_sha=sha)
        self.deliver(unit=None)
        old, before = self.reviewed(branch="feat/x"), self.records()
        self.passed(self.verify(17, head_sha=sha, impl_card_id=build), sha)
        self.assert_kept(old, before)
        self.assertEqual(self.row(preview_id=old["preview_id"]), old)


class TestReturnToAnEarlierRevision(SuccessorCase):
    """A third Build that delivers the reviewed revision again, whether or not anything noticed the one in between."""

    def again(self, sha: str) -> str:
        build = self.build(unit="one", policy="ask", branch="feat/x", base_branch="main", head_sha=sha)
        self.cards += seed_local_verification("acme/svc", "feat/x", sha, workstream=WS)
        return build

    def test_a_return_never_restores_a_review_that_another_verified_revision_ended(self) -> None:
        for policy in ("ask", "auto"):
            for how in ("local", "change"):
                for timely in (False, True):
                    with self.subTest(policy=policy, how=how, timely=timely):
                        self.fresh()
                        sha = self.deliver()
                        old = self.reviewed()
                        _set_repo_field("acme-svc", publish_policy=policy)
                        if how == "local":
                            self.deliver(branch="feat/x-2")
                        else:
                            self.successor(how, "b" * 40, unit="one", branch="feat/x-2")
                        if timely:
                            previews.reconcile()
                            self.assertEqual(self.stored_state(old), "cleaning")
                        self.again(sha)
                        self.again(sha)
                        self.assert_replaced(old)
                        if policy == "ask":  # the revision may be reviewed anew, and that review is its own
                            self.do(self.row(), "start")
                            self.drain()
                            new = self.row(state="ready")
                            previews.reconcile()
                            self.assertEqual((self.row(preview_id=new["preview_id"]), previews.list_cleanup()), (new, []))

    def test_the_same_revision_again_keeps_the_review_unless_the_one_between_was_verified(self) -> None:
        for between in ("nothing", "unverified", "rejected"):
            with self.subTest(between):
                self.fresh()
                sha = self.deliver()
                old, before = self.reviewed(), self.records()
                if between != "nothing":
                    other = self.deliver(branch="feat/x-2", verified=False)
                if between == "rejected":
                    seed_local_verification("acme/svc", "feat/x-2", other, workstream=WS, verdict="reject")
                self.again(sha)
                self.assert_kept(old, before)
                self.assertEqual(self.row(preview_id=old["preview_id"]), old)

    def test_a_late_verdict_on_an_older_build_spares_the_review_of_a_returned_revision(self) -> None:
        sha = self.deliver()
        other = self.deliver(branch="feat/x-2", verified=False)
        self.again(sha)
        old, before = self.reviewed(), self.records()
        seed_local_verification("acme/svc", "feat/x-2", other, workstream=WS)
        self.assert_kept(old, before)
        self.assertEqual(self.row(preview_id=old["preview_id"]), old)


class TestOutlivedRound(SuccessorCase):
    """A Change whose later round governs now, after an earlier one verified a revision that replaced the review."""

    B, C = "b" * 40, "c" * 40

    def round(self, sha: str, verdict: Optional[str] = "pass", *, build: Optional[str] = None, named: bool = True,
              **kw: Any) -> dict[str, Any]:
        """Change 17 delivered at ``sha`` by ``build`` (default: a new one) with its Verify round; ``verdict``
        ``None`` leaves it pending and ``named`` says whether it names its Build."""
        build = build or self.build(unit="one", pr_number=17, branch="feat/x", head_sha=sha)
        opened = self.verify(17, head_sha=sha, impl_card_id=build if named else None, unit="one", **kw)
        if verdict is not None:
            self.settle(opened, sha, verdict)
        return {**opened, "build": build}

    def settle(self, opened: dict[str, Any], sha: str, verdict: str = "pass") -> None:
        for lane in ("code", "behavior"):
            if opened[f"verify_{lane}_task_id"]:
                _complete(opened[f"verify_{lane}_task_id"], verdict, head_sha=sha)

    def gate(self, sha: str) -> Optional[str]:
        """What the Merge Gate's own Verify rule answers for Change 17 at ``sha``."""
        return publish_verify.verify_state_refusal("acme/svc", 17, head_sha=sha)

    def ready(self, policy: str = "ask", **recipe: Any) -> tuple[str, dict[str, Any], dict[str, bytes]]:
        self.fresh()
        sha = self.deliver(**recipe)
        old, before = self.reviewed(), self.records()
        _set_repo_field("acme-svc", publish_policy=policy)
        return sha, old, before

    def test_a_later_round_of_the_same_change_never_restores_the_review_a_verified_one_replaced(self) -> None:
        for policy in ("ask", "auto"):
            for later in ("return", "pending", "reject", "return to a pending round", "same head pending"):
                for timely in (False, True):
                    with self.subTest(policy=policy, later=later, timely=timely):
                        sha, old, _ = self.ready(policy)
                        first = self.round(self.B)
                        self.assertIsNone(self.gate(self.B))
                        if timely:
                            previews.reconcile()
                            self.assertEqual(self.stored_state(old), "cleaning")
                        head = {"return": sha, "return to a pending round": sha, "same head pending": self.B}.get(later, self.C)
                        self.round(head, {"return": "pass", "reject": "reject"}.get(later),
                                   build=first["build"] if later == "same head pending" else None)
                        self.assertIsNotNone(self.gate(self.B))  # it may not land, and still replaced the review
                        self.assertEqual(self.gate(head) is None, later == "return")
                        self.assert_replaced(old)

    def test_an_artifact_is_refused_at_once_however_the_change_went_on(self) -> None:
        sha, old, before = self.ready(serve="BODY=ok\n" + ARTIFACT, kind="artifact")
        self.assertEqual(previews.read_artifact(old["preview_id"]).text, "ok")
        self.round(self.B)
        self.round(sha)
        with self.assertRaises(previews.PreviewError) as caught:
            previews.read_artifact(old["preview_id"])
        self.assertEqual((caught.exception.code, self.records()), ("not_found", before))
        self.assert_replaced(old)

    def test_a_change_that_never_proved_another_revision_in_time_keeps_the_review(self) -> None:
        for policy in ("ask", "auto"):
            for label in ("same revision only", "unverified", "rejected", "late", "late with its events pruned"):
                with self.subTest(policy=policy, between=label):
                    sha, old, before = self.ready(policy)
                    if label == "same revision only":
                        self.round(sha)
                    else:
                        between = self.round(self.B, "reject" if label == "rejected" else None)
                    last = self.round(sha, None)
                    if label.startswith("late"):
                        self.settle(between, self.B)
                    self.settle(last, sha)
                    if label.endswith("pruned"):
                        self.prune_events()
                    self.assert_kept(old, before)
                    self.assertEqual(bool(self.row(preview_id=old["preview_id"])["url"]), policy == "ask")

    def prune_events(self, earlier: tuple[str, ...] = ()) -> None:
        """What `hermes kanban gc` leaves; the ``earlier`` Cards finished a second before the rest."""
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("DELETE FROM task_events")
            conn.executemany("UPDATE tasks SET created_at = created_at - 9, completed_at = completed_at - 9 WHERE id = ?",
                             [(card,) for card in earlier])
            conn.commit()

    def test_without_its_events_a_board_orders_verdict_and_round_by_the_second(self) -> None:
        sha, old, _ = self.ready()
        between = self.round(self.B)
        self.round(sha)
        self.prune_events((between["verify_code_task_id"], between["verify_behavior_task_id"]))
        self.assert_replaced(old)

    def test_an_older_build_never_lends_its_proof_to_a_newer_one_of_the_same_revision(self) -> None:
        for named in (True, False):
            with self.subTest(round_names_its_build=named):
                self.fresh()
                self.deliver(branch="feat/other", unit="other")
                self.round(self.B, named=named)
                self.deliver()
                old, before = self.reviewed(branch="feat/x"), self.records()
                again = self.round(self.B, None, named=named)
                self.assert_kept(old, before)
                self.assertEqual(self.row(preview_id=old["preview_id"]), old)
                self.settle(again, self.B, "pass" if named else "reject")
                if not named:
                    self.round(self.C, named=named)
                self.round(self.C if named else self.B, None, named=named)
                self.assert_replaced(old)

    def test_a_merge_only_build_after_the_successor_does_not_unprove_it(self) -> None:
        _, old, _ = self.ready()
        source = self.round(self.B)["build"]
        entry = get_repo("acme-svc")
        assert entry is not None
        build = self.build(unit="one", pr_number=17, branch="feat/x", head_sha=self.C)
        trail.log_decision("spawn_build", workstream=WS, card_id=build, evidence={
            "merge_only": True, "change": change_key(repo_identity(entry), 17), "unit": "one", "source_card_id": source,
            "head_branch": "feat/x", "old_head_sha": self.B, "target_base_sha": "d" * 40, "count_used": 1,
            "rigor_floor": "standard", "key_digest": "k", "binding": "x", "choice_id": None})
        self.assertIn("merge-only", self.gate(self.B) or "")
        self.assertEqual(self.row(preview_id=old["preview_id"])["state"], "cleaning")
        self.round(self.C, None, build=build)
        self.assert_replaced(old)

    def test_mechanical_checks_count_for_an_outlived_round_only_with_their_receipt(self) -> None:
        for broken in (None, "failed", "missing"):
            with self.subTest(receipt=broken):
                sha, old, before = self.ready()
                self.round(self.B, fast=True)
                if broken:
                    self.break_receipt(broken)
                self.round(sha)
                if broken:
                    self.assert_kept(old, before)
                else:
                    self.assert_replaced(old)

    def test_a_required_specialist_or_its_countersign_counts_only_before_the_next_round(self) -> None:
        reviewer = {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}
        skipped = _mechanical_verify.skipped_mechanical_verify

        def on_main(*args: Any, **kw: Any) -> dict[str, Any]:
            return {**skipped(*args, **kw), "base_branch": "main"}  # the forge names the base a Change targets

        for how in ("pass", "countersign"):
            for late in (False, True):
                with self.subTest(how, late=late):
                    sha, old, before = self.ready()
                    _set_repo_field("acme-svc", specialist_reviewers=[reviewer])
                    with mock.patch.object(_mechanical_verify, "skipped_mechanical_verify", on_main):
                        between = self.round(self.B)
                    if how == "countersign":
                        self.specialist(between, self.B, "reject")
                    self.assertEqual(self.row(preview_id=old["preview_id"])["state"], "ready")
                    if late:
                        self.round(sha)
                    if how == "pass":
                        self.specialist(between, self.B, "pass")
                    else:
                        self.countersign(between, self.B)
                    if late:
                        self.assert_kept(old, before)
                    else:
                        self.assertEqual(self.row(preview_id=old["preview_id"])["state"], "cleaning")
                        self.round(sha)
                        self.assert_replaced(old)

    def countersign(self, opened: dict[str, Any], sha: str) -> None:
        """The owner's signature under exactly the specialist rejection of the round ``opened``."""
        row = next(r for r in _trail_rows("spawn_verify") if r["evidence"]["verify_code_task_id"] == opened["verify_code_task_id"])
        entry, roster = get_repo("acme-svc"), row["evidence"]["specialists"]
        assert entry is not None
        (found,) = roster["reviewers"]
        trail.log_decision("countersign_specialist", workstream=WS, repo_slug="acme-svc", phase="land", actor="human", why="x",
                           result="countersigned", evidence=build_specialist_countersign_evidence(
                               repo="acme/svc", forge="github", change_id=17, base_branch=roster["base_branch"],
                               head_sha=sha, policy_revision=roster["policy_revision"], round_id=row["id"],
                               reviewers=[{"id": "security", "card_id": found["card_id"], "verdict": "reject",
                                           "brief_sha256": found["brief_sha256"]}]))

    def specialist(self, opened: dict[str, Any], sha: str, verdict: str) -> None:
        (card,) = opened["specialist_cards"]
        _complete(card, verdict, reviewer_id="security", head_sha=sha, reason="checked the diff",
                  findings=[] if verdict == "pass" else ["a token leaks"])


class TestArchivedSuccessor(SuccessorCase):
    """A finished Build whose Card was archived before anything noticed it."""

    def newer(self, how: str, *, unit: Optional[str] = "one", number: int = 17, verified: bool = True) -> str:
        """A newer finished Build of ``unit``, left local on ``feat/x-2`` or opened as Change ``number``."""
        if how == "local":
            at = len(self.cards)
            self.deliver(branch="feat/x-2", unit=unit, verified=verified)
            return self.cards[at]
        sha = f"{number:040x}"
        build = self.build(unit=unit, pr_number=number, branch="feat/x-2", head_sha=sha)
        if verified:
            self.passed(self.verify(number, head_sha=sha, impl_card_id=build, unit=unit), sha)
        return build

    def test_a_verified_successor_still_replaces_the_review_once_its_build_is_archived(self) -> None:
        for policy in ("ask", "auto"):
            for how in ("local", "change"):
                for archived in (True, False):
                    with self.subTest(policy=policy, how=how, archived=archived):
                        self.fresh()
                        self.deliver()
                        old = self.reviewed()
                        _set_repo_field("acme-svc", publish_policy=policy)
                        build = self.newer(how)
                        if archived:
                            self.archive(build)
                        self.assert_replaced(old)
                        starts = [r["branch"] for r in self.rows() if "start" in self.offered(r)]
                        self.assertEqual(starts, ["feat/x-2"] if (policy, how, archived) == ("ask", "local", False) else [])

    def test_an_archived_build_that_proves_no_newer_revision_of_the_unit_replaces_nothing(self) -> None:
        for how in ("local", "change"):
            for label in ("unverified", "another unit", "older", "never finished"):
                with self.subTest(how=how, build=label):
                    self.fresh()
                    self.deliver(branch="feat/other", unit="other")
                    if label == "older":
                        build = self.newer(how)
                    self.deliver()
                    old, before = self.reviewed(branch="feat/x"), self.records()
                    if label != "older":
                        build = self.newer(how, unit="other" if label == "another unit" else "one", verified=label != "unverified")
                    if label == "never finished":
                        self.unfinish(build)
                    self.archive(build)
                    self.assert_kept(old, before)
                    self.assertEqual(self.row(branch="feat/x"), old)

    def unfinish(self, card: str) -> None:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("UPDATE tasks SET status = 'todo', completed_at = NULL WHERE id = ?", (card,))
            conn.commit()

    def test_neither_an_archived_build_nor_one_it_outdated_is_offered(self) -> None:
        for how in ("local", "change"):
            for verified in (False, True):
                with self.subTest(how, verified=verified):
                    self.fresh()
                    self.deliver()
                    offered = self.row(state="idle")
                    self.archive(self.newer(how, verified=verified))
                    if verified:  # a review of the older one would end as soon as it started
                        self.assertEqual(self.rows(), [])
                        self.conflict("not_found", offered, "start")
                    else:
                        self.assertEqual(self.rows(), [offered])

    def test_an_archived_build_of_the_same_revision_leaves_the_offer(self) -> None:
        sha = self.deliver()
        offered = self.row()
        self.archive(self.build(unit="one", policy="ask", branch="feat/x", base_branch="main", head_sha=sha))
        self.assertEqual(self.rows(), [offered])


class TestProofParity(SuccessorCase):
    DEFERRED = {"deferred_criteria": [{"kind": "forge_checks", "criterion": "CI is green"}]}

    def published(self, sha: str, base: str = "main") -> bool:
        """What Publish itself answers for the successor on ``feat/x-2``."""
        decision = local_publish_decision("acme/svc", "feat/x-2", sha, live_head=sha, target_base=base, workstream=WS,
                                          consent={"publish_policy": "auto", "approval": "none"})[0]
        return decision.allowed

    def older(self, policy: str = "ask") -> tuple[dict[str, Any], str]:
        """``(the ready review of feat/x, the head of a newer unverified Build on feat/x-2)``."""
        self.fresh()
        self.deliver()
        old = self.reviewed()
        _set_repo_field("acme-svc", publish_policy=policy)
        return old, self.deliver(branch="feat/x-2", verified=False)

    def test_mechanical_checks_in_place_of_a_behavior_check_replace_like_the_full_pair(self) -> None:
        for policy in ("ask", "auto"):
            for how in ("local", "change"):
                for fast in (True, False):
                    with self.subTest(policy=policy, how=how, fast=fast):
                        old, sha = self.older(policy)
                        self.successor(how, sha if how == "local" else "b" * 40, unit="one", branch="feat/x-2", fast=fast)
                        if how == "local":
                            self.assertTrue(self.published(sha))
                        self.assert_replaced(old)
                        starts = [r["branch"] for r in self.rows() if "start" in self.offered(r)]
                        self.assertEqual(starts, ["feat/x-2"] if (policy, how) == ("ask", "local") else [])

    def test_a_code_check_without_its_own_passing_receipt_proves_nothing(self) -> None:
        for how in ("local", "change"):
            for broken in ("failed", "missing", "other head"):
                with self.subTest(how=how, receipt=broken):
                    old, sha = self.older()
                    before = self.records()
                    head = sha if how == "local" else "b" * 40
                    self.successor(how, head, unit="one", branch="feat/x-2", fast=True)
                    self.break_receipt(broken)
                    if how == "local":
                        self.assertFalse(self.published(sha))
                    self.assert_kept(old, before)
                    self.assertEqual(self.rows(), [old])  # still in view, and the newer Build offers no start

    def test_only_a_superseded_deferral_is_discounted(self) -> None:
        cases = {"deferral": ("inconclusive", {"inconclusive_cause": "deferred_criteria", **self.DEFERRED}, True),
                 "other cause": ("inconclusive", {"inconclusive_cause": "environment"}, False),
                 "reject": ("reject", {}, False)}
        for policy in ("ask", "auto"):
            for label, (verdict, extra, proven) in cases.items():
                with self.subTest(f"{policy} {label}"):
                    old, sha = self.older(policy)
                    before = self.records()
                    first = self.verify(branch="feat/x-2", head_sha=sha, base_branch="main", unit="one")
                    _complete(first["verify_code_task_id"], "pass", head_sha=sha)
                    _complete(first["verify_behavior_task_id"], verdict, head_sha=sha, **extra)
                    self.assert_kept(old, before)
                    self.backdate(first["verify_behavior_task_id"])
                    again = seed_local_verification("acme/svc", "feat/x-2", sha, workstream=WS) if not proven else None
                    if again is None:
                        opened = self.verify(branch="feat/x-2", head_sha=sha, base_branch="main", unit="one")
                        _complete(opened["verify_code_task_id"], "pass", head_sha=sha)
                        _complete(opened["verify_behavior_task_id"], "pass", head_sha=sha, **self.DEFERRED)
                    self.assertEqual(self.published(sha), proven)
                    if proven:
                        self.assert_replaced(old)
                    else:
                        self.assert_kept(old, before)

    def backdate(self, card: str) -> None:
        """Only a strictly later pass supersedes, and this suite may create both in one second."""
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("UPDATE tasks SET created_at = created_at - 1 WHERE id = ?", (card,))
            conn.commit()

    def test_conflicting_or_other_verified_bases_prove_nothing(self) -> None:
        for policy in ("ask", "auto"):
            for bases in (("main", "release"), ("release",)):
                with self.subTest(policy=policy, bases=bases):
                    old, sha = self.older(policy)
                    before = self.records()
                    for base in bases:
                        seed_local_verification("acme/svc", "feat/x-2", sha, base, workstream=WS)
                    self.assertFalse(self.published(sha))
                    self.assert_kept(old, before)
                    self.assertEqual([r["branch"] for r in self.rows()], ["feat/x"])

    def test_a_successor_that_a_required_specialist_holds_replaces_nothing_until_it_clears(self) -> None:
        reviewer = {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}
        for how in ("local", "change"):
            with self.subTest(how):
                old, sha = self.older()
                before = self.records()
                self.successor(how, sha if how == "local" else "b" * 40, unit="one", branch="feat/x-2")
                _set_repo_field("acme-svc", specialist_reviewers=[reviewer])
                self.assert_kept(old, before)
                _set_repo_field("acme-svc", specialist_reviewers=[])
                self.assert_replaced(old)


class TestScopedHistory(SuccessorCase):
    @contextlib.contextmanager
    def reads(self) -> Iterator[dict[str, list[str]]]:
        """Every real SQLite connection opened meanwhile and every statement it ran on the history."""
        seen: dict[str, list[str]] = {"opens": [], "queries": []}
        connect = sqlite3.connect

        def traced(database: Any, *args: Any, **kw: Any) -> sqlite3.Connection:
            conn = connect(database, *args, **kw)
            seen["opens"].append(str(database))
            conn.set_trace_callback(lambda sql: seen["queries"].append(sql) if any(
                f" {t}" in sql for t in ("tasks", "task_runs", "decisions")) else None)
            return conn

        with mock.patch.object(sqlite3, "connect", traced):
            yield seen

    @contextlib.contextmanager
    def parsed(self) -> Iterator[dict[str, list[str]]]:
        """The Verify Cards whose target was read, and those that were matched with a Change."""
        seen: dict[str, list[str]] = {"read": [], "matched": []}

        def traced(name: str, real: Any) -> Any:
            def call(task: Any, *args: Any) -> Any:
                seen[name].append(str(task["id"]))
                return real(task, *args)
            return call

        with mock.patch.object(verify_index, "check_card", traced("read", verify_index.check_card)), \
                mock.patch.object(round_scope, "_on_target", traced("matched", round_scope._on_target)):
            yield seen

    def change(self, unit: str, number: int, sha: str) -> list[str]:
        """A verified Build of ``unit`` that opened or updated Change ``number``; returns its Verify Cards."""
        build = self.build(unit=unit, pr_number=number, branch=f"feat/{unit}", head_sha=sha)
        opened = self.verify(number, head_sha=sha, impl_card_id=build, unit=unit)
        self.passed(opened, sha)
        return [str(c) for c in opened["spawned_cards"]]

    def test_each_verify_card_is_parsed_once_however_many_changes_are_judged(self) -> None:
        made, judged, local = 0, set(), 0
        for units in (2, 4, 8):
            for at in range(made, units):
                self.deliver(branch=f"feat/u{at}", unit=f"u{at}")
                self.reviewed(branch=f"feat/u{at}")
                local += 2
                judged |= {*self.change(f"u{at}", 17 + at, f"{17 + at:040x}"), *self.change(f"u{at}", 17 + at, f"{99 + at:040x}")}
                self.change(f"extra{at}", 50 + at, f"{50 + at:040x}")  # a Unit without a preview
            made = units
            before = self.records()
            with self.parsed() as seen:
                rows = self.rows()
            self.assertEqual([(r["state"], r["url"]) for r in rows], [("cleaning", None)] * units)
            self.assertEqual((self.records(), self.queue), (before, []))
            self.assertEqual(sorted(seen["matched"]), sorted(judged))  # none twice, none of the extra Units
            self.assertEqual((len(seen["read"]), len(set(seen["read"]))), (local + 6 * units,) * 2)

        self.deliver(branch="feat/last", unit="last")
        self.reviewed(branch="feat/last")
        build = self.build(unit="last", pr_number=90, branch="feat/last", head_sha=f"{99:040x}")
        opened = self.verify(90, head_sha=f"{99:040x}", impl_card_id=build, unit="last")  # withholds only its own proof
        self.assertEqual({r["branch"]: r["state"] for r in self.rows() if r["state"] != "cleaning"}, {"feat/last": "ready"})
        for card in opened["spawned_cards"]:
            _complete(card, "reject", head_sha=f"{99:040x}")
        self.assertEqual({r["branch"]: r["state"] for r in self.rows() if r["state"] != "cleaning"}, {"feat/last": "ready"})

    def test_history_reads_do_not_grow_with_the_rounds_or_changes_a_successor_was_proven_in(self) -> None:
        made, counts = 0, []
        for units in (1, 2, 4):
            for at in range(made, units):
                self.deliver(branch=f"feat/u{at}", unit=f"u{at}")
                self.reviewed(branch=f"feat/u{at}")
                for head in range(2 + 2 * at):
                    self.change(f"u{at}", 17 + at, f"{100 * (at + 1) + head:040x}")
                self.build(unit=f"u{at}", pr_number=17 + at, branch=f"feat/u{at}", head_sha="f" * 40)
                self.verify(17 + at, head_sha="f" * 40, unit=f"u{at}")
            made = units
            before = self.records()
            with self.reads() as seen, self.parsed() as parsed:
                self.assertEqual([(r["state"], r["url"]) for r in self.rows()], [("cleaning", None)] * units)
            self.assertEqual((self.records(), self.queue), (before, []))
            self.assertEqual(len(parsed["matched"]), len(set(parsed["matched"])))
            counts.append((len(seen["opens"]), len(seen["queries"])))
        self.assertEqual(counts, [counts[0]] * 3)

    def merged(self, unit: str, number: int) -> set[str]:
        """Change ``number`` of ``unit`` after a merge-only Build with its fresh Verify; returns its Builds."""
        old, new, entry = f"{number:040x}", f"{number + 100:040x}", get_repo("acme-svc")
        assert entry is not None
        source = self.build(unit=unit, pr_number=number, branch=f"feat/{unit}", head_sha=old)
        build = self.build(unit=unit, pr_number=number, branch=f"feat/{unit}", head_sha=new)
        trail.log_decision("spawn_build", workstream=WS, card_id=build, evidence={
            "merge_only": True, "change": change_key(repo_identity(entry), number), "unit": unit, "source_card_id": source,
            "head_branch": f"feat/{unit}", "old_head_sha": old, "target_base_sha": "b" * 40, "count_used": 1,
            "rigor_floor": "standard", "key_digest": f"k{number}", "binding": "x", "choice_id": None})
        self.passed(self.verify(number, head_sha=new, impl_card_id=build, unit=unit), new)
        return {source, build}

    def test_merge_only_changes_visit_only_the_builds_of_their_own_unit(self) -> None:
        builds: dict[str, set[str]] = {}
        for units in (2, 4, 8):
            for at in range(len(builds), units):
                first = len(self.cards)
                self.deliver(branch=f"feat/u{at}", unit=f"u{at}")
                self.reviewed(branch=f"feat/u{at}")
                builds[f"u{at}"] = {self.cards[first], *self.merged(f"u{at}", 17 + at)}
            with mock.patch.object(merge_freshness, "unit_builds", wraps=merge_freshness.unit_builds) as visited:
                rows = self.rows()
            seen = [(call.args[1], {str(c["id"]) for c in call.args[0]}) for call in visited.call_args_list]
            self.assertEqual([(r["state"], r["url"]) for r in rows], [("cleaning", None)] * units)
            self.assertEqual({unit for unit, _ in seen}, set(builds))
            self.assertEqual([cards for _, cards in seen], [builds[unit] for unit, _ in seen])
            self.assertEqual(len(seen), 2 * units)  # once for each head its Change was delivered at

    def test_a_change_of_a_unit_without_an_open_review_is_not_judged(self) -> None:
        self.deliver()
        old = self.reviewed()
        self.change("extra", 50, f"{50:040x}")
        with self.parsed() as seen:
            self.assertEqual(self.rows(), [old])
        self.assertEqual(seen, {"read": [], "matched": []})
        self.do(old, "stop")
        self.drain()
        self.change("one", 17, f"{17:040x}")
        with self.parsed() as seen:
            self.assertEqual([r["state"] for r in self.rows()], ["closed"])
        self.assertEqual(seen, {"read": [], "matched": []})

    def test_history_reads_do_not_grow_with_ready_rows(self) -> None:
        made, counts = 0, []
        for units in (2, 4, 8):
            for at in range(made, units):
                for _ in range(3):  # each with a history of its own
                    self.deliver(branch=f"feat/{at}", unit=f"u{at}")
                self.reviewed(branch=f"feat/{at}")
            made = units
            before = self.records()
            with self.reads() as listed:
                rows = self.rows()
            with self.reads() as reconciled:
                previews.reconcile(WS)
            self.assertEqual(sorted((r["branch"], r["state"], bool(r["url"]), r["error"]) for r in rows),
                             [(f"feat/{at}", "ready", True, None) for at in range(units)])
            self.assertEqual((self.records(), self.queue), (before, []))
            counts.append([len(seen[k]) for seen in (listed, reconciled) for k in ("opens", "queries")])
            self.assertTrue(all(counts[-1]), counts)
        self.assertEqual((counts[1], counts[2]), (counts[0], counts[0]))

        seed_local_verification("acme/svc", "feat/0", _git(self.repo, "rev-parse", "feat/0"), workstream=WS, verdict="reject")
        self.assertEqual({r["branch"]: (r["url"], r["error"]) for r in self.rows() if r["error"]},
                         {"feat/0": (None, preview_rows.UNVERIFIED)})
        reviewer = {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}
        _set_repo_field("acme-svc", specialist_reviewers=[reviewer])
        with self.reads() as blocked:
            self.assertEqual([(r["url"], r["error"]) for r in self.rows()], [(None, preview_rows.SPECIALIST)] * 8)
        self.assertEqual(len(blocked["opens"]), counts[0][0])


class TestRetirement(LifecycleCase):
    def test_a_publish_without_a_workstream_ends_the_review_and_cleans_up(self) -> None:
        self.publish_ends_the_review("github", "", None)

    def test_a_failed_cleanup_never_replays_a_gitlab_publish_and_stays_recoverable(self) -> None:
        self.publish_ends_the_review("gitlab", "exit 3\n", WS)

    def publish_ends_the_review(self, forge: str, stop: str, workstream: Optional[str]) -> None:
        sha = self.deliver(stop=stop)
        ready = self.reviewed()
        change = SimpleNamespace(create_change=lambda req: SimpleNamespace(
            change_id=7, url="https://gitlab.com/acme/svc/-/merge_requests/7", draft=False, head_sha=sha, base_branch="main"))
        with contextlib.ExitStack() as stack:
            if forge == "gitlab":
                stack.enter_context(mock.patch("factonio.repos.publish_change.is_github", return_value=False))
                stack.enter_context(mock.patch("factonio.repos.publish_change.repo_forge", return_value=change))
            res = self.publish(sha, **({"workstream": workstream} if workstream else {}))
        self.assertTrue(res["ok"] and res["published"], res)
        attempt = self.stored(ready["preview_id"])
        self.assertEqual((attempt.state, attempt.url), ("cleaning", None))  # before any cleanup ran
        self.drain()
        self.assertEqual([r["result"] for r in _trail_rows("publish_change")], ["published"])
        if not stop:
            self.assertTrue(self.cleaned(ready["preview_id"]))
            self.assertFalse([r for r in self.rows() if r["actions"]])  # published: no start is offered again
            return
        (owed,) = previews.list_cleanup()
        self.assertEqual((owed["state"], owed["head_sha"], owed["unit_key"]), ("cleanup_failed", sha, "local:feat/x"))
        self.script("stop", "exit 0\n")  # the committed command runs, not this one
        self.do(dict(owed), "retry-cleanup")
        self.drain()
        self.assertEqual((previews.list_cleanup()[0]["state"], len(_trail_rows("publish_change"))), ("cleanup_failed", 1))

    def test_a_publish_under_another_workstream_still_ends_the_review(self) -> None:
        sha = self.deliver()
        seed_local_verification("acme/svc", "feat/x", sha, workstream="acme-svc-other")  # it verified the branch too
        ready = self.reviewed()
        self.assertTrue(self.publish(sha, workstream="acme-svc-other")["ok"])
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))
        self.assertEqual([(r["state"], r["actions"]) for r in self.rows()], [("closed", [])])  # no start is offered again

    def test_a_publish_of_an_older_head_spares_the_review_of_a_newer_one(self) -> None:
        old = self.deliver()
        new = self.deliver()
        ready = self.reviewed()
        self.assertEqual(ready["head_sha"], new)
        evidence = {"repo": "acme/svc", "branch": "feat/x"}
        for head in ({"head_sha": old}, {}):  # a row without a head is left to the next tick
            trail.log_decision(phase="publish", decision="publish_change", why="x", result="published",
                               repo_slug="acme-svc", workstream=WS, evidence={**evidence, **head})
            self.assertEqual((self.stored(ready["preview_id"]).state, self.queue), ("ready", []))
        previews.reconcile()
        self.assertEqual(self.row(), ready)
        trail.log_decision(phase="publish", decision="publish_change", why="x", result="published",
                           repo_slug="acme-svc", workstream=WS, evidence={**evidence, "head_sha": new})
        self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
        self.drain()

    def test_a_failed_publish_a_pause_and_a_hold_keep_the_review(self) -> None:
        sha = self.deliver()
        ready = self.reviewed()
        self.assertFalse(self.publish(sha, PublishGh(head=sha, create_rc=1))["ok"])
        self.assertFalse(self.publish("f" * 40)["ok"])
        previews.reconcile()
        self.assertEqual(self.row(), ready)
        self.assertTrue(pause_workstream(WS, why="hold")["ok"])
        previews.reconcile()
        self.assertEqual(self.row(), ready)
        self.do(ready, "stop")  # Stop and recovery stay available
        self.drain()
        self.assertEqual(self.offered(self.row()), {"start": previews.PAUSED})
        self.conflict("conflict", self.row(), "start")

    def test_archive_and_done_end_every_review_of_the_workstream_only(self) -> None:
        self.deliver(stop="exit 3\n")
        self.deliver(branch="feat/other", unit="two", workstream="acme-svc-other")
        ready = self.reviewed()
        other = self.do(dict(previews.list_previews("acme-svc-other")[0]), "start")
        self.drain()
        self.assertTrue(archive_workstream(WS)["ok"])
        self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
        self.drain()
        (owed,) = previews.list_cleanup()  # found without its Workstream
        self.assertEqual((owed["workstream"], owed["state"], self.offered(dict(owed))),
                         (WS, "cleanup_failed", {"retry-cleanup": None}))
        self.assertEqual(self.stored(other["preview_id"]).state, "ready")

        decided = {"action": "write", "decision_id": None, "card_ids": []}
        with mock.patch("factonio.orchestrator.workstream_done.manual_done_decision", return_value=decided):
            self.assertTrue(mark_workstream_done("acme-svc-other")["ok"])
        self.assertEqual(self.stored(other["preview_id"]).state, "cleaning")
        self.drain()
        self.assertTrue(self.cleaned(other["preview_id"]))

    def test_a_missed_publication_is_found_again_from_durable_facts(self) -> None:
        self.event_is_found_again("publish")

    def test_a_missed_archive_is_found_again_from_durable_facts(self) -> None:
        self.event_is_found_again("archive")

    def event_is_found_again(self, event: str) -> None:
        sha = self.deliver()
        ready = self.reviewed()
        with self.missed():
            self.assertTrue((self.publish(sha) if event == "publish" else archive_workstream(WS))["ok"])
        self.assertEqual(self.stored(ready["preview_id"]).state, "ready")
        self.assertEqual([r["url"] for r in self.rows()], [None])  # already hidden
        with mock.patch.object(previews.facade(), "load_views", side_effect=sqlite3.OperationalError("disk")):
            previews.reconcile()  # unreadable facts end nothing
            self.assertEqual(self.stored(ready["preview_id"]).state, "ready")
        previews.recover()
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))
        previews.recover()  # and nothing repeats
        self.assertEqual(self.queue, [])

    def test_a_store_fault_or_a_broken_cleanup_never_touches_the_publication(self) -> None:
        sha = self.deliver()
        ready = self.reviewed()
        with mock.patch.object(host.STORE, "read_all", side_effect=PreviewStoreUnavailable()):
            self.assertTrue(self.publish(sha)["published"])
        with mock.patch.object(host, "_spawn", side_effect=OSError("no process")):
            previews.recover()
        (owed,) = previews.list_cleanup()
        self.assertEqual((owed["preview_id"], owed["state"]), (ready["preview_id"], "cleanup_failed"))
        self.do(dict(owed), "retry-cleanup")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))

    def test_a_revoked_approval_blocks_cleanup_until_it_is_restored_or_cleared(self) -> None:
        sha = self.deliver()
        ready = self.reviewed()
        approve_harness("acme-svc", revoke=True)
        before = self.records()
        blocked = self.row(preview_id=ready["preview_id"])
        self.assertEqual((blocked["state"], blocked["url"]), ("cleanup_blocked", None))
        self.assertIn("not approved", blocked["error"])
        self.assertEqual([dict(r) for r in previews.list_cleanup()], [blocked])  # both reads agree
        self.assertEqual(self.records(), before)
        self.assertEqual(self.offered(blocked)["clear"], None)
        self.assertIn("harness approve", self.offered(blocked)["retry-cleanup"] or "")
        self.conflict("conflict", blocked, "retry-cleanup")
        previews.reconcile()
        self.assertEqual((self.stored(ready["preview_id"]).state, self.queue), ("cleanup_blocked", []))
        self.assertEqual(self.row(preview_id=ready["preview_id"]), blocked)  # stored exactly as it was shown

        approve_harness("acme-svc", ref=sha)
        self.do(self.row(preview_id=ready["preview_id"]), "retry-cleanup")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))

        second = self.do(self.row(), "start")
        self.drain()
        approve_harness("acme-svc", revoke=True)
        blocked = self.row(preview_id=second["preview_id"])
        clear = next(a for a in blocked["actions"] if a["kind"] == "clear")
        self.assertEqual(clear["confirmation"], "manual_cleanup")
        with self.assertRaises(previews.PreviewError) as caught:
            self.do(blocked, "clear")
        self.assertEqual(caught.exception.code, "invalid_request")
        closed = self.do(blocked, "clear", confirm=True)  # never stored as blocked before
        self.assertEqual((closed["state"], closed["preview_id"]), ("closed", second["preview_id"]))
        self.drain()
        self.assertEqual((self.logged(f"stopped.{second['preview_id']}"), space.residue()), ([], set()))
        self.assertEqual(previews.list_cleanup(), [])

    def test_a_lost_approval_is_judged_while_the_board_is_unreadable(self) -> None:
        self.deliver()
        ready = self.reviewed()
        approve_harness("acme-svc", revoke=True)
        with mock.patch.object(previews.facade(), "load_views", side_effect=sqlite3.OperationalError("disk")):
            previews.reconcile()
        self.assertEqual((self.stored(ready["preview_id"]).state, self.queue), ("cleanup_blocked", []))

    def test_a_lost_run_is_reported_on_the_next_tick(self) -> None:
        self.deliver()
        started = self.do(self.row(), "start")
        for _request, lock_fd in self.queue:
            os.close(lock_fd or -1)  # the process died with its lock
        self.queue.clear()
        self.hook("on_kanban_dispatch_tick", dry_run=True)
        self.assertEqual(self.stored(started["preview_id"]).state, "starting")
        self.tick()
        lost = self.row()
        self.assertEqual((lost["state"], lost["error"], self.offered(lost)),
                         ("cleanup_failed", pv.INTERRUPTED, {"retry-cleanup": None}))

    def tick(self, **kwargs: Any) -> None:
        self.hook("on_kanban_dispatch_tick", dry_run=False, **kwargs)
        self.assertTrue(previews._RECOVERING.acquire(timeout=60))
        previews._RECOVERING.release()

    def test_a_tick_finds_a_missed_archive_on_the_board_it_names(self) -> None:
        from hermes_cli import kanban_db as kb

        self.enterContext(mock.patch.dict(os.environ))
        for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
            os.environ.pop(name, None)
        kb.create_board("other")
        for board in ("default", "b2"):
            with self.subTest(board):
                workstream = f"acme-svc-{board}"
                kb.create_board(board)
                with kb.scoped_current_board(board):
                    self.deliver(branch=f"feat/{board}", unit=board, workstream=workstream)
                    self.do(self.rows(workstream)[0], "start")
                    self.drain()
                    (ready,) = self.rows(workstream)
                    with self.missed():
                        self.assertTrue(archive_workstream(workstream)["ok"])
                self.tick(board="other")
                self.assertEqual((self.stored(ready["preview_id"]).state, previews.list_cleanup()), ("ready", []))
                self.tick(board=board)
                self.assertEqual([(r["preview_id"], r["state"]) for r in previews.list_cleanup()],
                                 [(ready["preview_id"], "cleaning")])
                self.drain()
                self.assertTrue(self.cleaned(ready["preview_id"]))

    def test_an_archived_workstream_of_the_same_name_on_another_board_ends_nothing(self) -> None:
        from hermes_cli import kanban_db as kb

        self.enterContext(mock.patch.dict(os.environ))
        for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
            os.environ.pop(name, None)
        self.deliver()
        ready, before = self.reviewed(), self.records()
        first = len(self.cards)
        kb.create_board("b2")
        with kb.scoped_current_board("b2"):
            self.deliver(branch="feat/b2", unit="two")
            self.archive(*self.cards[first:])
            previews.reconcile()
        self.tick(board="b2")
        self.assertEqual((self.records(), previews.list_cleanup(), self.row()), (before, [], ready))
        self.archive(*self.cards[:first])
        self.tick(board="b2")
        self.assertEqual(self.records(), before)
        self.tick(board="default")
        self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))

    def test_closing_a_workstream_of_the_same_name_on_another_board_ends_nothing(self) -> None:
        from hermes_cli import kanban_db as kb

        self.enterContext(mock.patch.dict(os.environ))
        for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
            os.environ.pop(name, None)
        self.deliver()
        ready, before = self.reviewed(), self.records()
        kb.create_board("b2")
        decided = {"action": "write", "decision_id": None, "card_ids": []}
        with kb.scoped_current_board("b2"):
            self.deliver(branch="feat/b2", unit="two")
            with mock.patch("factonio.orchestrator.workstream_done.manual_done_decision", return_value=decided):
                self.assertTrue(mark_workstream_done(WS)["ok"])
            self.assertTrue(archive_workstream(WS)["ok"])
        self.assertEqual((self.records(), previews.list_cleanup()), (before, []))
        self.assertEqual(self.stored(ready["preview_id"]).state, "ready")
        self.assertTrue(archive_workstream(WS)["ok"])
        self.assertEqual(self.stored(ready["preview_id"]).state, "cleaning")
        self.drain()
        self.assertTrue(self.cleaned(ready["preview_id"]))

    def test_a_board_that_ticks_during_another_recovery_gets_its_turn(self) -> None:
        from factonio.foundation.store_kanban import current_board
        from hermes_cli import kanban_db as kb

        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("HERMES_KANBAN_BOARD", None)
        for board in ("b2", "b3"):
            kb.create_board(board)
        running, go, seen = threading.Event(), threading.Event(), []

        def recover() -> None:
            seen.append(current_board())
            running.set()
            self.assertTrue(go.wait(60))

        with mock.patch.object(previews, "recover", recover):
            previews.on_dispatch_tick(board="default")
            self.assertTrue(running.wait(60))
            for board in ("b2", "b3", "b2"):
                previews.on_dispatch_tick(board=board)
            go.set()
            self.assertTrue(previews._RECOVERING.acquire(timeout=60))
            previews._RECOVERING.release()
        self.assertEqual(seen, ["default", "b2", "b3"])

    def test_publish_decides_the_same_with_and_without_a_review(self) -> None:
        shas = {"feat/x": self.deliver(), "feat/y": self.deliver(branch="feat/y", unit="two")}
        self.reviewed(branch="feat/y")
        seen = []
        for branch, sha in shas.items():
            self.assertEqual(self.row(branch="feat/y")["state"], "ready")  # another branch's publish spares it
            before = len(trail.query_decisions(limit=100))
            refused = self.publish(sha, branch=branch, publish_policy="ask")
            done = self.publish(sha, branch=branch, publish_policy="ask", approved_head_sha=sha)
            rows = trail.query_decisions(limit=100)
            seen.append((refused["check"], refused["error"].replace(sha, "SHA"), done["published"],
                         {**done["verification"], "reason": None},
                         [(r["decision"], r["result"], r["evidence"]["gate"]) for r in rows[:len(rows) - before]]))
        self.assertEqual(seen[0], seen[1])
        self.assertEqual((seen[0][0], seen[0][2]), ("publish_policy", True))


if __name__ == "__main__":
    unittest.main()
