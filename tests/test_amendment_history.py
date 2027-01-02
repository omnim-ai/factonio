"""The exact public Acceptance Contract on both sides of an authorized Define amendment, recovered from disposable stores.

Real amendment Cards, document storage and Hermes's own `kanban_complete` dispatch and board transitions. An owner decision
is only ever an existing Trail row written by hand, never an owner action.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import interrupted_listing
from factonio.verification.definition import acceptance_view, specification_view

from factonio.foundation import run_files
from factonio.orchestrator import define_guardrails as dg, run_documents as documents
from factonio import ledger
from factonio.ledger.plans import governing_plan
from tests._repo_fixtures import complete_define, stored_bytes, stored_digest
from factonio.verification import define_outputs as outputs
from tests import test_retry_limit as limit

WS, REPO = limit.WS, limit.REPO


def count(command="count --check", outcome="Count is one."):
    draft = limit.greeting(outcome)
    draft["criteria"][0]["checks"] = [command, "make count"]
    return draft


def contract(draft):
    return acceptance_view(limit.checked(draft)).encode()


A = contract(count())
B = A.replace(b"--check", b"--verify")
C = A.replace(b"make count", b"make  count")
DRAFTS = {A: count(), B: count("count --verify"), C: count()}
DRAFTS[C]["criteria"][0]["checks"][1] = "make  count"
RAW = json.dumps(count()).encode()


class Desk:
    """One Workstream with a Unit whose ledger has an open scenario finding, and what a worker and a reviewer do in it.
    Without a ``unit``, requests leave out the name of the only one."""

    def __init__(self, home: Path, *, unit: Optional[str]) -> None:
        from factonio.config.config import run_data_dir

        self.home, self.unit = home, unit
        limit._register(home, max_retries=1)
        self.tools = limit._tools()
        define = limit._define_card()
        self.dir = run_data_dir(WS)
        limit._seed([define], {})
        limit.at_limit()
        review = limit.card("t_beh", "behavior", 6, unit="u1")
        review.update(parents=("t_b2",), change=7)
        finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
        limit._seed([review], {"t_beh": [limit.run("inconclusive", [finding], head_sha=limit.SHA2)]})
        complete_define(WS, define["id"], seeded=count())

    def write(self, contract: bytes) -> None:
        self.replace("definition.json", json.dumps(DRAFTS[contract]).encode())

    def replace(self, name: str, data: bytes) -> None:
        (self.dir / f"{name}.new").write_bytes(data)
        (self.dir / f"{name}.new").replace(self.dir / name)

    def amend(self, reason: str = "scenario_fix", **extra: Any) -> dict[str, Any]:
        args = {"repo": REPO, "workstream": WS, "reason": reason, "brief": "Correct it", **({"unit": self.unit} if self.unit else {})}
        return limit._call_tool(self.tools, "factonio_spawn_amendment", **{**args, **extra})

    def issue(self, reason: str = "scenario_fix", **extra: Any) -> str:
        made = self.amend(reason, **extra)
        assert made["ok"], made
        return str(made["task_id"])

    def claim(self, card: str) -> int:
        """Start a run of ``card`` as the dispatcher does; its id. It gets no worktree, so there is none to check for drift."""
        _sql("UPDATE tasks SET workspace_kind = 'dir' WHERE id = ?", card)

        def start(kb: Any, conn: Any) -> int:
            assert kb.claim_task(conn, card) is not None
            return int(kb.get_task(conn, card).current_run_id)
        return int(_host(start))

    def submit(self, card: str, run: int, **args: Any) -> dict[str, Any]:
        """The worker's `kanban_complete`, through Hermes's own tool dispatch and Factonio's hook."""
        from tools.calls import handle_function_call

        dg.clear_define_card_cache()
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)}):
            return dict(json.loads(handle_function_call("kanban_complete", {"summary": "amended", **args})))

    def finish(self, card: str, contract: bytes) -> int:
        self.write(contract)
        run = self.claim(card)
        out = self.submit(card, run)
        assert out.get("ok"), out
        return run

    def read(self, card: str, **kwargs: Any) -> outputs.AmendmentRevision:
        return documents.amendment_revision(WS, card, **kwargs)

    def records(self) -> set[str]:
        folder = self.dir / "amendment-records"
        return {p.name for p in folder.iterdir()} if folder.exists() else set()

    def tree(self) -> dict[str, tuple[int, bytes]]:
        """Every file of the home but the board's and Trail's SQLite sidecars."""
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in sorted(self.home.rglob("*"))
                if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


def _host(call: Callable[[Any, Any], Any]) -> Any:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return call(kanban_db, conn)


def _sql(statement: str, *params: Any) -> None:
    with contextlib.closing(limit._db()) as conn, conn:
        conn.execute(statement, params)


@contextlib.contextmanager
def desk(*, unit: Optional[str] = "u1", completed: Optional[Callable[..., Any]] = None) -> Iterator[Desk]:
    """``completed``: what hears `kanban_task_completed`; Factonio itself needs nothing to."""
    from factonio.entrypoints import agent_tools
    from hermes_cli import plugins

    manager = plugins.PluginManager()
    manager._discovered = True  # Factonio's hook alone, no plugin discovery
    ctx = plugins.PluginContext(plugins.PluginManifest(name="factonio"), manager)
    ctx.register_hook("pre_tool_call", agent_tools.make_pre_tool_call_hook(ctx))
    if completed is not None:
        ctx.register_hook("kanban_task_completed", completed)
    with isolated_hermes_home(stores=True) as home, mock.patch.object(plugins, "get_plugin_manager", return_value=manager):
        try:
            yield Desk(home, unit=unit)
        finally:
            dg.clear_define_card_cache()


def _sides(found: outputs.AmendmentRevision) -> tuple[Any, Any]:
    """The bytes of each side, or why there are none."""
    def side(value: Any) -> Any:
        return value.data if isinstance(value, outputs.Version) else value.reason
    return side(found.original), side(found.result)


@contextlib.contextmanager
def _recipe() -> Iterator[Callable[..., tuple[Any, Path]]]:
    """Run the whole documented shell recipe for a Card: its process and the directory it exported to, a new one unless
    ``into`` names one."""
    text = (PLUGIN_ROOT / "docs" / "cli-and-tools.md").read_text(encoding="utf-8")
    [block] = [b for b in re.findall(r"^```sh\n(.+?)^```$", text, re.MULTILINE | re.DOTALL) if "amendment_revision" in b]
    with tempfile.TemporaryDirectory() as tmp:
        exports, python = Path(tmp, "exports"), Path(tmp, "bin", "python3")
        exports.mkdir()
        python.parent.mkdir()
        path = os.pathsep.join(["$PYTHONPATH", *filter(None, [os.environ.get("PYTHONPATH")])])
        python.write_text(f'#!/bin/sh\nPYTHONPATH="{path}" exec "{sys.executable}" "$@"\n')  # the Hermes environment's
        python.chmod(0o700)

        def run(card: str, into: Optional[Path] = None) -> tuple[Any, Path]:
            script, before = block.replace("my-workstream t_1234abcd", f"{WS} {card}"), set(exports.iterdir())
            assert f"{WS} {card}" in script
            if into is not None:
                assert "$(mktemp -d)" in script
                script = script.replace("$(mktemp -d)", str(into))
            done = subprocess.run(["sh", "-c", script], cwd=PLUGIN_ROOT, capture_output=True, text=True, timeout=60, check=False,
                                  env={**os.environ, "TMPDIR": str(exports), "PATH": f"{python.parent}{os.pathsep}{os.environ['PATH']}"})
            [out] = [into] if into is not None else set(exports.iterdir()) - before
            return done, out
        yield run


def _exported(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.iterdir()}


class TestVersions(unittest.TestCase):
    def check(self, found: outputs.AmendmentRevision, before: bytes, after: bytes, comparison: str) -> None:
        self.assertEqual((_sides(found), found.lifecycle, found.comparison), ((before, after), "completed", comparison))
        for side, data in ((found.original, before), (found.result, after)):
            assert isinstance(side, outputs.Version)
            self.assertEqual(side.sha256, stored_digest(data))

    def test_a_command_only_change_is_two_contracts_under_one_promise(self):
        from factonio.verification.retry_assessment import promise_digest

        with desk() as d:
            card = d.issue()
            run = d.finish(card, B)
            self.assertEqual(promise_digest(limit.checked(DRAFTS[A])), promise_digest(limit.checked(DRAFTS[B])))
            for _ in range(2):
                found = d.read(card)
                self.check(found, A, B, "changed")
                self.assertEqual((found.workstream, found.card_id, found.repo, found.unit, found.reason, found.decision_id, found.run_id),
                                 (WS, card, REPO, "u1", "scenario_fix", None, run))
                (d.dir / "acceptance.md").unlink(missing_ok=True)
                (d.dir / "spec.md").unlink(missing_ok=True)

    def test_every_byte_of_the_only_units_contract_counts_when_no_unit_is_named(self):
        for after, comparison in ((C, "changed"), (B, "changed"), (A, "unchanged")):
            with self.subTest(after=after), desk(unit=None) as d:
                card = d.issue()
                d.finish(card, after)
                d.replace("acceptance.md", b"# Something else\n")
                found = d.read(card)
                self.check(found, A, after, comparison)
                self.assertEqual(found.unit, "u1")

    def test_successive_amendments_keep_their_own_pairs_and_share_only_bytes(self):
        with desk() as d:
            cards = []
            for after in (B, B, C):
                cards.append(d.issue())
                d.finish(cards[-1], after)
            d.write(A)
            for card, pair in zip(cards, ((A, B), (B, B), (B, C)), strict=True):
                self.check(d.read(card), *pair, "unchanged" if pair[0] == pair[1] else "changed")
            self.assertEqual(len({d.read(card).run_id for card in cards}), 3)
            drafts = [limit.greeting(), *DRAFTS.values()]
            expected = {A, B, C, contract(limit.greeting()), *(json.dumps(raw).encode() for raw in drafts),
                        *(specification_view(limit.checked(raw)).encode() for raw in drafts)}
            paths = list((d.dir / "acceptance-versions").iterdir())
            self.assertEqual({p.read_bytes() for p in paths}, {stored_bytes(data) for data in expected})
            self.assertEqual(len(paths), len(expected))

    def test_the_documented_recipe_recovers_and_compares_both_in_a_new_process(self):
        with desk() as d, _recipe() as run:
            for after, code, said in ((B, 1, "changed"), (B, 0, "unchanged")):
                card = d.issue()
                before = B if code == 0 else A
                d.finish(card, after)
                d.write(C)
                kept = d.tree()
                done, out = run(card)
                self.assertEqual((done.returncode, done.stderr), (code, ""))
                self.assertEqual(_exported(out), {"before.md": before, "after.md": after})
                self.assertEqual(out.stat().st_mode & 0o777, 0o700)
                self.assertRegex(done.stdout, rf"^completed run \d+ unit u1 scenario_fix None {said}\n")
                self.assertIn(str(out), done.stdout, "the reviewer learns where the copies are")
                self.assertEqual(re.search("(?m)^[<>] ", done.stdout) is not None, code == 1)
                self.assertEqual(d.tree(), kept, "recovery writes nothing")
                d.write(B)

    def test_the_documented_recipe_never_compares_what_it_did_not_export(self):
        with desk() as d, _recipe() as run:
            first = d.issue()
            d.finish(first, B)
            used = run(first)[1]
            second = d.issue()
            d.finish(second, C)
            (d.dir / "acceptance-versions" / f"{stored_digest(C)}.md").unlink()
            done, out = run(second)
            self.assertEqual((done.returncode, _exported(out)), (2, {"before.md": B}), "the sound side is still recovered")
            self.assertIn("after.md unavailable: unreadable", done.stdout)
            self.assertEqual(done.stderr, "not compared: a version is unavailable\n", "diff never ran")
            self.assertNotEqual(out, used)
            for card, code in ((first, 1), (second, 1), ("t_gone", 1)):
                with self.subTest("a used directory", card=card):
                    done, _ = run(card, into=used)
                    self.assertEqual(done.returncode, code)
                    self.assertRegex(done.stderr, "(FileExists|Value)Error")
                    self.assertNotRegex(done.stdout, "(?m)^[<>] ", "nothing was compared")
                    self.assertEqual(_exported(used), {"before.md": A, "after.md": B}, "nothing there was replaced")
            done, out = run("t_gone")
            self.assertEqual((done.returncode, done.stdout, _exported(out)), (1, "", {}))

    def test_an_earlier_behavior_check_assignment_keeps_its_version(self):
        with desk() as d:
            from factonio.orchestrator.verify_cards import assign_contract
            ctx: dict[str, Any] = dict(workstream=WS, acceptance=A, direct=False)
            assign_contract(ctx)
            assigned = ctx["contract"]
            stored = assigned.path.stat()
            d.finish(d.issue(), B)
            after = assigned.path.stat()
            self.assertEqual((assigned.path.read_bytes(), after.st_ino, after.st_mtime_ns), (stored_bytes(A), stored.st_ino, stored.st_mtime_ns))
            self.assertTrue(run_files.intact_version(d.home, assigned.path))
            assign_contract(ctx)
            self.assertEqual(ctx["contract"], assigned)

    def test_an_amendment_started_without_a_chat_keeps_its_original_too(self):
        from factonio.config.config import acceptance_file_path
        with desk() as d:
            asked = limit._spawn(d.tools)["retry_limit"]["assessment_task_id"]
            limit._complete(asked, {"outcome": "different_approach", "why": "w", "recommendation": "r"})
            before = set(limit._cards())
            made = limit._answer(asked, "different_approach")
            [card] = set(limit._cards()) - before
            self.assertEqual(made["task_id"], card)
            acceptance_file_path(WS).unlink()
            found = documents.amendment_revision(WS, card)
            self.assertEqual((_sides(found), found.reason, found.decision_id), ((A, "unfinished"), "approach", made["decision_id"]))


class TestAttempts(unittest.TestCase):
    def test_a_new_handoff_after_failed_completion_replaces_the_first_submission(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)
            refused = d.submit(card, run, created_cards=["t_0123456789ab"])
            self.assertIn("created_cards do not exist", refused["error"])  # Hermes refused it after Factonio's check
            found = d.read(card)
            self.assertEqual((_sides(found), found.lifecycle, found.run_id, found.comparison), ((A, B), "completed", run, "changed"))
            d.write(C)
            self.assertTrue(d.submit(card, run, metadata={"planned_units": 1})["ok"])
            found = d.read(card)
            self.assertEqual((_sides(found), found.run_id, found.comparison), ((A, C), run, "changed"))
            events = ledger.read(WS)
            changes = [e for e in events if e.type == "plan.submitted" and e.data["card_id"] == card]
            self.assertEqual([e.data["documents"]["acceptance.md"] for e in changes], [stored_digest(x) for x in (B, C)])
            self.assertEqual(governing_plan(events).submission, changes[1])
            self.assertEqual(d.records(), set())

    def test_a_completion_nobody_heard_of_is_still_recovered(self):
        def lost(**_: Any) -> None:
            heard.append(1)
            raise RuntimeError("the process died here")

        heard: list[int] = []
        with desk(completed=lost) as d:
            card = d.issue()
            run = d.finish(card, B)
            d.write(C)
            self.assertEqual((heard, _sides(d.read(card)), d.read(card).run_id), ([1], (A, B), run))
            before = d.tree()
            again = d.submit(card, run)  # a repeated completion of the ended run
            self.assertIn("error", again)
            self.assertEqual(_sides(d.read(card)), (A, B), "a repeat replaces nothing")
            self.assertLessEqual(set(before), set(d.tree()))

    def test_a_retried_run_supplies_the_result_and_the_interrupted_one_does_not(self):
        with desk() as d:
            card = d.issue()
            first = d.claim(card)
            d.write(B)
            self.assertIn("error", d.submit(card, first, created_cards=["t_0123456789ab"]))
            self.assertTrue(_host(lambda kb, conn: kb.reclaim_task(conn, card)))
            self.assertEqual((_sides(d.read(card)), d.read(card).run_id), ((A, B), first))
            second = d.finish(card, C)
            self.assertNotEqual(first, second)
            self.assertEqual((_sides(d.read(card)), d.read(card).run_id), ((A, C), second))

    def test_replaying_the_request_keeps_the_first_original(self):
        with desk() as d:
            card = d.issue(idempotency_key="fix-1")
            d.write(B)
            before = d.records()
            replay = d.amend(idempotency_key="fix-1")
            self.assertEqual((replay["task_id"], replay["replayed"], d.records()), (card, True, before))
            self.assertEqual(_sides(d.read(card)), (A, "unfinished"))
            self.assertFalse(d.amend(idempotency_key="fix-2")["ok"], "the draft B is no original")
            d.finish(card, B)
            other = d.issue(idempotency_key="fix-2")
            self.assertEqual((_sides(d.read(other)), _sides(d.read(card))), ((B, "unfinished"), (A, B)))

    def test_a_worker_cannot_name_its_own_submission(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)
            d.submit(card, run, created_cards=["t_0123456789ab"])
            draft = governing_plan(ledger.read(WS)).submission.id
            self.assertEqual(d.records(), set())
            d.write(C)
            self.assertTrue(d.submit(card, run, metadata=json.dumps({"define_submission": draft, "note": "kept"}))["ok"])
            self.assertEqual(_sides(d.read(card)), (A, C))
            [meta] = [json.loads(r["metadata"]) for r in _runs(card)]
            actual = governing_plan(ledger.read(WS)).submission
            self.assertEqual((meta["note"], actual.id == draft), ("kept", False))
            self.assertEqual(actual.data["documents"]["acceptance.md"], stored_digest(C))

    def test_a_completion_around_the_checked_handoff_has_no_result(self):
        for metadata in (None, {"define_submission": "x"}, {"define_submission": "0" * 32}, {"define_submission": [1]}):
            with self.subTest(metadata=metadata), desk() as d:
                card = d.issue()
                run = d.claim(card)
                self.assertTrue(_host(lambda kb, conn, m=metadata, c=card, r=run: kb.complete_task(
                    conn, c, summary="by hand", metadata=m, expected_run_id=r)))
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.run_id, found.comparison),
                                 ((A, "unfinished"), "unfinished", None, None))
                self.assertIsNone(governing_plan(ledger.read(WS)).submission)

    def test_another_cards_or_a_second_completion_cannot_replace_the_handoff(self):
        with desk() as d:
            card = d.issue()
            first = d.finish(card, B)
            other = d.issue()
            stolen = _runs(card)[0]["metadata"] or "{}"
            run = d.claim(other)
            _host(lambda kb, conn: kb.complete_task(conn, other, summary="x", metadata=json.loads(stolen), expected_run_id=run))
            self.assertEqual((_sides(d.read(other)), _sides(d.read(card))), ((B, "unfinished"), (A, B)))
            _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                 "VALUES (?, 'factonio', 'done', 1, 2, 'completed', ?)", card, stolen)
            found = d.read(card)
            self.assertEqual((_sides(found), found.lifecycle, found.run_id), ((A, B), "completed", first))


def _runs(card: str) -> list[dict[str, Any]]:
    with contextlib.closing(limit._db()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM task_runs WHERE task_id = ? ORDER BY id", (card,))]


def _failing(module: Any, name: str, when: Callable[..., bool] = lambda *a: True) -> Any:
    """``module.name`` failing as a full or broken disk does, with a private path in its text."""
    real = getattr(module, name)

    def call(*args: Any, **kwargs: Any) -> Any:
        if when(*args):
            raise OSError(28, "No space left", "/srv/private/PAYLOAD")
        return real(*args, **kwargs)
    return mock.patch.object(module, name, side_effect=call)


@contextlib.contextmanager
def _counted_reads(path: Path, *, grow: bool = False) -> Iterator[list[int]]:
    """How many bytes each read of ``path`` returned; with ``grow`` it is appended to before each one."""
    got: list[int] = []
    real, inode = os.fdopen, path.stat().st_ino

    class Counted(io.FileIO):
        def _count(self, size: int) -> int:
            got.append(size)
            return size

        def read(self, size: Optional[int] = -1, /) -> bytes:
            if grow:
                with path.open("ab") as fh:
                    fh.write(b"x" * 1000)
            data = super().read(size)
            self._count(len(data))
            return data

        def readinto(self, buffer: Any, /) -> int:
            return self._count(super().readinto(buffer) or 0)

    def opened(fd: int, *args: Any, **kwargs: Any) -> Any:
        return Counted(fd, "rb", closefd=False) if os.fstat(fd).st_ino == inode and args == ("rb",) else real(fd, *args, **kwargs)
    with mock.patch.object(run_files.os, "fdopen", side_effect=opened):
        yield got


class TestBoundaries(unittest.TestCase):
    def test_a_handoff_that_cannot_be_stored_is_refused_and_can_be_repeated(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)
            with _failing(documents, "publish_new_file"):
                out = d.submit(card, run)
            self.assertIn("The plan could not be recorded. The plan documents could not be kept", out["error"])
            self.assertNotRegex(out["error"], "PAYLOAD|" + re.escape(str(d.home)))
            self.assertEqual((limit._cards()[card]["status"], _sides(d.read(card))), ("running", (A, "unfinished")))
            self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual(_sides(d.read(card)), (A, B))

    def test_a_failed_read_is_no_missing_document(self):
        from factonio.projections import plan_source

        with desk() as d:
            cards, events = set(limit._cards()), ledger.read(WS)
            with _failing(plan_source, "read_private"):
                out = d.amend(idempotency_key="k")
            self.assertFalse(out["ok"])
            self.assertIn("cannot be read", out["error"])
            self.assertNotRegex(out["error"], r"PAYLOAD|Count is one|" + re.escape(str(d.home)))
            self.assertEqual((set(limit._cards()), ledger.read(WS)), (cards, events))
            card = d.issue(idempotency_key="k")
            run = d.claim(card)
            with _failing(run_files, "open_confined", lambda root, rel: rel.endswith("definition.json")):
                self.assertIn("definition.json", d.submit(card, run)["error"])
            self.assertEqual(_sides(d.read(card)), (A, "unfinished"))
            self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual(_sides(d.read(card)), (A, A))

    def test_an_amendment_restores_the_original_instead_of_trusting_the_draft(self):
        for draft in (None, b"", b"\xff", b" \n", b"x" * (run_files.DOCUMENT_MAX_BYTES + 1), B):
            with self.subTest(size=len(draft) if draft is not None else None), desk() as d:
                path = d.dir / "definition.json"
                path.unlink()
                if draft is not None:
                    path.write_bytes(draft)
                versions = set((d.dir / "acceptance-versions").iterdir())
                card = d.issue()
                self.assertEqual(set((d.dir / "acceptance-versions").iterdir()), versions)
                self.assertEqual(path.read_bytes(), RAW)
                d.finish(card, B)
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.comparison), ((A, B), "completed", "changed"))

    def test_a_link_or_special_file_among_the_scenarios_does_not_stop_the_repair(self):
        cases: tuple[tuple[Optional[str], str, Callable[[Path], Any]], ...] = (
            ("u1", "u1", lambda p: p.symlink_to("s1.md")), ("u1", "u2", lambda p: p.symlink_to("nowhere")),
            ("u1", "u2/deeper", os.mkfifo), (None, "", lambda p: p.symlink_to("..")))
        for unit, where, make in cases:
            with self.subTest(unit=unit, where=where), desk(unit=unit) as d:
                root = d.dir / "holdout"
                for path in list(root.iterdir()):
                    path.unlink()
                for folder in ("u1", "u2/deeper") if unit else ("",):
                    (root / folder).mkdir(parents=True, exist_ok=True)
                    (root / folder / "s1.md").write_text("Given count one, then it shows one.\n")
                card = d.issue(idempotency_key="k")
                run, bad = d.claim(card), root / where / "leftover.md"
                make(bad)
                kept = ledger.read(WS)
                self.assertEqual(d.amend(idempotency_key="k")["task_id"], card)
                # Even a replay needs a complete inventory, and its Card id must not name an entry.
                with mock.patch.object(run_files, "private_names", side_effect=PermissionError):
                    self.assertNotIn("task_id", d.amend(idempotency_key="k"))
                collision = bad.with_name(card)
                collision.symlink_to("nowhere")
                self.assertNotIn(card, str(d.amend(idempotency_key="k")))
                collision.unlink()
                d.write(B)
                refused = d.submit(card, run)["error"]
                self.assertIn("hidden scenario directory could not be read", refused)
                self.assertNotIn("leftover", refused)
                self.assertEqual(ledger.read(WS), kept)
                self.assertEqual(_sides(d.read(card)), (A, "unfinished"))
                bad.unlink()
                self.assertTrue(d.submit(card, run)["ok"])
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.comparison), ((A, B), "completed", "changed"))

    def test_a_link_among_scenarios_that_fail_or_change_while_listed_is_no_gap_yet(self):
        def fail() -> None:
            raise PermissionError(13, "secret", "/secret")

        with desk() as d:
            root, real = d.dir / "holdout", run_files.private_names
            for path in list(root.iterdir()):
                path.unlink()
            nested = root / "u2" / "deeper"
            for folder in (root / "u1", nested):
                folder.mkdir(parents=True)
                (folder / "s1.md").write_text("Given count one, then it shows one.\n")
            link, cards = nested / "s2.md", set(limit._cards())
            changes: list[tuple[Callable[[], Any], bool, Path]] = [
                (fail, True, root), (link.unlink, True, nested), (lambda: link.symlink_to("s1.md"), False, nested)]
            changes += [((folder / f"late-{linked}.md").touch, linked, folder)
                        for folder in (root, root / "u1", root / "u2", nested) for linked in (True, False)]
            for number, (change, linked, listed) in enumerate(changes):
                with self.subTest(number, listed=listed.name):
                    link.unlink(missing_ok=True)
                    if linked:
                        link.symlink_to("s1.md")
                    below = 1 + sum(path.is_dir() for path in listed.rglob("*"))

                    def interrupted(top: Path, change: Callable[[], Any] = change, listed: Path = listed, at: int = below + 1) -> Any:
                        with interrupted_listing(listed, change, at):  # just before ``listed`` is listed for the second time
                            return real(top)
                    events = ledger.read(WS)
                    with mock.patch.object(run_files, "private_names", side_effect=interrupted) as asked:
                        out = d.amend()
                        self.assertFalse(out["ok"])
                        self.assertNotRegex(out["error"], "secret|s2.md")
                    self.assertEqual((asked.call_count, set(limit._cards()), ledger.read(WS)), (1, cards, events))
            link.unlink(missing_ok=True)
            self.assertEqual(_sides(d.read(d.issue())), (A, "unfinished"))

    def test_an_invalid_pair_or_a_changed_promise_hands_nothing_over(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.replace("definition.json", b"{}")
            self.assertIn("definition_field", d.submit(card, run)["error"])
            d.replace("definition.json", json.dumps(count(outcome="Count is two.")).encode())
            self.assertIn("promise_changed", d.submit(card, run)["error"])
            self.assertIn("must be a JSON object", (d.write(B), d.submit(card, run, metadata="nonsense"))[1]["error"])
            plan = governing_plan(ledger.read(WS))
            self.assertEqual((plan.card_id, plan.submission, _sides(d.read(card))), (card, None, (A, "unfinished")))
            self.assertEqual(d.records(), set())

    def test_an_unusable_document_cannot_replace_the_original(self):
        with desk() as d:
            card, path = d.issue(), d.dir / "definition.json"
            run = d.claim(card)
            (d.dir / "elsewhere.md").write_bytes(RAW)
            cases: dict[str, Callable[[], Any]] = {
                "missing": lambda: None, "empty": path.touch, "blank": lambda: path.write_bytes(b" \r\n"),
                "not text": lambda: path.write_bytes(RAW + b"\xff"), "NUL": lambda: path.write_bytes(RAW + b"\0"),
                "too large": lambda: path.write_bytes(RAW + b"x" * run_files.DOCUMENT_MAX_BYTES),
                "link": lambda: path.symlink_to(d.dir / "elsewhere.md"), "fifo": lambda: os.mkfifo(path)}
            for name, make in cases.items():
                with self.subTest(name):
                    path.unlink(missing_ok=True)
                    make()
                    self.assertIn("definition.json", d.submit(card, run)["error"])
                    self.assertEqual(limit._cards()[card]["status"], "running")
                    self.assertEqual(_sides(d.read(card)), (A, "unfinished"))
            path.unlink()
            d.write(B)
            self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual((_sides(d.read(card)), d.read(card).comparison), ((A, B), "changed"))

    def test_replacing_a_draft_during_storage_hands_over_only_the_checked_bytes(self):
        from factonio.orchestrator import plan_submission

        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)

            def replaced(stream: str, data: bytes, *, name: str = "") -> tuple[str, Path]:
                d.write(C)
                return documents.store_contract(stream, data, name=name)
            with mock.patch.object(plan_submission, "store_contract", side_effect=replaced):
                self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual(json.loads((d.dir / "definition.json").read_bytes()), DRAFTS[C])
            self.assertEqual(((d.dir / "acceptance.md").read_bytes(), _sides(d.read(card))), (B, (A, B)))

    def test_one_damaged_side_is_named_and_the_other_stays(self):
        def alter(path: Path) -> None:
            path.chmod(0o600)
            path.write_bytes(path.read_bytes() + b" ")

        def alias(path: Path) -> None:
            path.replace(path.with_suffix(".moved"))
            path.symlink_to(path.with_suffix(".moved"))

        for side, damage in ((s, f) for s in (0, 1) for f in (Path.unlink, alter, alias, lambda p: p.chmod(0o644))):
            with self.subTest(side=side, damage=damage), desk() as d:
                card = d.issue()
                d.finish(card, B)
                path = d.dir / "acceptance-versions" / f"{stored_digest((A, B)[side])}.md"
                damage(path)
                before, want = d.tree(), [A, B]
                want[side] = "unreadable"  # type: ignore[call-overload]
                found = d.read(card)
                self.assertEqual((list(_sides(found)), found.lifecycle, found.comparison, d.tree()), (want, "completed", None, before))

    def test_a_lost_or_altered_record_is_no_equality(self):
        with desk() as d:
            card = d.issue()
            d.finish(card, A)
            self.assertEqual(d.read(card).comparison, "unchanged")
            from factonio.projections import plan_source
            path = d.dir / "acceptance-versions" / f"{stored_digest(A)}.md"
            for data in (None, A + b"changed"):
                path.unlink()
                if data:
                    path.write_bytes(data)
                    path.chmod(0o400)
                self.assertEqual((_sides(d.read(card)), d.read(card).comparison), (("unreadable", "unreadable"), None))
                path.unlink(missing_ok=True)
                path.write_bytes(stored_bytes(A))
                path.chmod(0o400)
                self.assertEqual(d.read(card).comparison, "unchanged", "a restored record counts again")
            with _failing(plan_source, "read_private"):
                self.assertEqual(_sides(d.read(card)), ("unreadable", "unreadable"))
            self.assertEqual(d.read(card).comparison, "unchanged", "a failed read is not remembered")

    def test_an_oversized_or_growing_file_is_never_read_whole(self):
        bound = run_files.DOCUMENT_MAX_BYTES
        largest = A.ljust(bound, b"x")
        with desk() as d:
            card = d.issue()
            d.finish(card, B)
            path = d.dir / "acceptance-versions" / f"{stored_digest(B)}.md"
            from factonio.projections.plan_source import recorded_document
            digest, _ = documents.store_contract(WS, largest)
            self.assertEqual(recorded_document(WS, "acceptance.md", digest).text.encode(), largest)
            path.chmod(0o600)
            with path.open("ab") as fh:
                fh.write(b"x" * (3 * bound))
            self.assertEqual((_sides(d.read(card)), d.read(card).comparison), ((A, "unreadable"), None))
            with _counted_reads(path, grow=True) as got:
                self.assertEqual(_sides(d.read(card)), (A, "unreadable"))
            self.assertEqual(got, [bound + run_files.SEAL_BYTES + 1])

    def test_an_assigned_version_of_any_size_is_checked_in_small_pieces(self):
        with desk() as d:
            large = RAW + b"y" * (3 * run_files.DOCUMENT_MAX_BYTES)
            path = documents.store_contract(WS, large)[1]
            for intact in (True, False):
                with _counted_reads(path) as got:
                    self.assertIs(run_files.intact_version(d.home, path), intact)
                self.assertLess(max(got), run_files.DOCUMENT_MAX_BYTES)
                self.assertGreaterEqual(sum(got), len(large))
                path.chmod(0o600)
                with path.open("ab") as fh:
                    fh.write(b"z")

    def test_only_an_issued_amendment_of_this_workstream_and_board_is_one(self):
        with desk() as d:
            card = d.issue()
            body = limit._cards()[card]["body"]
            forged = {"id": "t_forged", "title": "[define] [amend] u1: scenario_fix", "status": "done", "created_at": 999,
                      "skills": json.dumps(["factonio:define"]), "body": body}
            limit._seed([forged], {"t_forged": [limit.run()]})
            for name in ("t_forged", "t_def", "t_b2", "t_gone"):
                with self.subTest(name), self.assertRaises(ValueError):
                    d.read(name)
            for bad in ("", "../x", "t_a\0", None):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    d.read(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                documents.amendment_revision("other-ws", card)
            _sql("UPDATE tasks SET body = ? WHERE id = ?", body.replace("- Unit: `u1`", "- Unit: `u2`"), card)
            self.assertEqual(d.read(card).unit, "u1", "an edit to a Card cannot reassign an amendment")
            _sql("UPDATE tasks SET body = ? WHERE id = ?", body, card)
            moved = d.home / "moved.db"
            with contextlib.closing(limit._db()) as conn, contextlib.closing(sqlite3.connect(moved)) as copy:
                conn.backup(copy)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(moved)}):
                with self.assertRaisesRegex(ValueError, "on this board"):
                    d.read(card)

    def test_an_unreadable_ledger_is_unknown_not_empty(self):
        with desk() as d:
            card = d.issue()
            with mock.patch.object(ledger, "read", side_effect=ledger.LedgerUnavailable("Cannot read the ledger.")), \
                    self.assertRaises(ledger.LedgerUnavailable) as stop:
                d.read(card)
            self.assertNotIn(str(d.home), str(stop.exception))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(d.home / "none.db")}), self.assertRaises(ValueError):
                d.read(card)
            self.assertFalse((d.home / "none.db").exists())
            self.assertEqual(_sides(d.read(card)), (A, "unfinished"))

    def test_a_decided_amendment_carries_its_decision_and_other_requests_keep_their_refusals(self):
        with desk() as d:
            self.assertIn("not none", d.amend("spec_conflict")["error"])
            self.assertEqual(d.records(), set())
            asked = limit._spawn(d.tools)["retry_limit"]["assessment_task_id"]
            limit._complete(asked, {"outcome": "spec_conflict", "why": "w", "recommendation": "r"})
            decision = limit._answer(asked, "spec_conflict", "owner why")
            card = d.issue("spec_conflict")
            changed = count(outcome="Count is two.")
            two = contract(changed)
            d.replace("definition.json", json.dumps(changed).encode())
            self.assertTrue(d.submit(card, d.claim(card))["ok"])
            found = d.read(card)
            self.assertEqual((found.reason, found.decision_id, _sides(found)), ("spec_conflict", str(decision["decision_id"]), (A, two)))
            self.assertEqual(d.amend("spec_conflict")["task_id"], card)

    def test_only_digests_and_identities_leave_the_versions(self):
        with desk() as d:
            card = d.issue()
            d.finish(card, B)
            folder = d.dir / "acceptance-versions"
            self.assertEqual({(p.stat().st_mode & 0o777, p.stat().st_nlink) for p in folder.iterdir()}, {(0o400, 1)})
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            submission = governing_plan(ledger.read(WS)).submission
            self.assertEqual(submission.data["documents"]["acceptance.md"], stored_digest(B))
            shared = json.dumps([[e.data for e in limit._amendments()], [r["metadata"] for r in _runs(card)]])
            self.assertNotRegex(shared, r"(?i)count is one")
            self.assertNotIn("--verify", shared)
            self.assertIn("count --verify", submission.data["criteria"][0]["checks"])
            self.assertNotRegex(shared + json.dumps(submission.data), r"(?i)holdout|s1\.md|" + re.escape(str(d.home)))

    def test_a_card_refused_at_its_last_look_leaves_no_history(self):
        with desk() as d:
            cards, events = set(limit._cards()), ledger.read(WS)
            for make in (Path.mkdir, os.mkfifo, lambda p: p.symlink_to("spec.md")):
                with self.subTest(make=make):
                    path = d.dir / "definition.json"
                    path.unlink(missing_ok=True)
                    make(path)
                    self.assertIn("not a regular file", d.amend()["error"])
                    self.assertEqual((set(limit._cards()), ledger.read(WS)), (cards, events))
                    path.rmdir() if path.is_dir() else path.unlink()
            self.assertEqual(_sides(d.read(d.issue())), (A, "unfinished"))



if __name__ == "__main__":
    unittest.main()
