"""Publish previews bound to delivery: the Repository, boards, Builds, Verify rounds and owner actions that the suites
drive. Real stores, publishes and recipe commands under an isolated home; only the forge CLI is faked."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Any, Iterator, Optional
from unittest import mock

from tests import _mechanical_verify
from tests._env import write_spec
from tests._harness_fixtures import _git
from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub
from tests._repo_fixtures import PublishGh, _complete, _set_repo_field, _trail_rows, known_workstream, seed_local_verification
from tests.test_formal_verification import _eligible
from tests.test_preview_host import LIVE, HostCase

import factonio
from factonio import trail
from factonio.config.config import get_repo
from factonio.config.preview_store import previews_dir
from factonio.orchestrator import previews, spawn_verification_pair
from factonio.repos import (
    preview_host as host, preview_space as space, publish_pr, publish_verify,
)
from factonio.repos.publish_change import local_publish_decision
from factonio.trail.countersign import build_specialist_countersign_evidence
from factonio.verification import preview as pv

WS = "acme-svc-w"
SECURITY: dict[str, Any] = {"id": "security", "name": "Security", "role": "required", "brief": "Check tokens.", "model": None}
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


class OutlivedCase(SuccessorCase):
    """Rounds of Change 17, and of the local branch ``feat/x-2``, after a review of ``feat/x`` got ready."""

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

    def prune_events(self, earlier: tuple[str, ...] = ()) -> None:
        """What `hermes kanban gc` leaves; the ``earlier`` Cards finished a second before the rest."""
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("DELETE FROM task_events")
            conn.executemany("UPDATE tasks SET created_at = created_at - 9, completed_at = completed_at - 9 WHERE id = ?",
                             [(card,) for card in earlier])
            conn.commit()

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

    @contextlib.contextmanager
    def on_main(self) -> Iterator[None]:
        """The forge names the base a Change targets, which a required specialist's round records."""
        skipped = _mechanical_verify.skipped_mechanical_verify
        with mock.patch.object(_mechanical_verify, "skipped_mechanical_verify",
                               lambda *args, **kw: {**skipped(*args, **kw), "base_branch": "main"}):
            yield

    def next(self, how: str, unit: str = "one") -> str:
        """A newer Build of ``unit``, not verified; returns its head."""
        if how == "local":
            return self.deliver(branch="feat/x-2", unit=unit, verified=False)
        self.build(unit=unit, pr_number=17, branch="feat/x", head_sha=self.B)
        return self.B

    def check(self, how: str, sha: str, verdict: Optional[str] = "pass", unit: Optional[str] = "one",
              **kw: Any) -> dict[str, Any]:
        """Another round at ``sha``, for the Build that delivered it; ``verdict`` ``None`` leaves it pending."""
        before = len(_trail_rows("spawn_verify"))
        with self.on_main():
            opened = self.verify(branch="feat/x-2", head_sha=sha, base_branch="main", unit=unit, **kw) if how == "local" else \
                self.verify(17, head_sha=sha, unit=unit, **kw)
        self.assertEqual(len(_trail_rows("spawn_verify")), before + 1)  # an open round is not simply returned again
        if verdict is not None:
            self.settle(opened, sha, verdict)
        return opened

    def allowed(self, how: str, sha: str) -> bool:
        """Whether Publish, or the Merge Gate's Verify rule, accepts ``sha`` now."""
        return self.gate(sha) is None if how == "change" else local_publish_decision(
            "acme/svc", "feat/x-2", sha, live_head=sha, target_base="main", workstream=WS,
            consent={"publish_policy": "auto", "approval": "none"})[0].allowed
