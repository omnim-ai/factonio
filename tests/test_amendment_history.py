"""The exact public Acceptance Contract on both sides of an authorized Define amendment, recovered from disposable stores.

Real amendment Cards, document storage and Hermes's own `kanban_complete` dispatch and board transitions. An owner decision
is only ever an existing Trail row written by hand, never an owner action.
"""

from __future__ import annotations

import contextlib
import hashlib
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
from typing import Any, Optional, Union
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import interrupted_listing
from tests.test_define_use_cases import COUNT_CONTRACT, COUNT_SPEC

from factonio.foundation import run_files
from factonio.orchestrator import amendment_history as history, define_guardrails as dg, run_documents as documents
from factonio.verification import define_outputs as outputs
from tests import test_retry_limit as limit

WS, REPO = limit.WS, limit.REPO
A = COUNT_CONTRACT.encode()
COMMAND = ("count --check", "count --verify")  # a verification command, outside the promise
B = COUNT_CONTRACT.replace(*COMMAND).encode()
C = COUNT_CONTRACT.replace("make count", "make  count").encode()
# An independent document: mixed line endings, trailing blanks, a BOM and no final newline.
LEGACY = b"\xef\xbb\xbf# A\r\n\r\n" + limit.PROMISE.encode() + b"\n## Verification commands\r\n- make test  \t\r\nlast \xe2\x9c\x93"
LEGACY_LF = LEGACY.replace(b"\r\n", b"\n")


def _spec(contract: bytes) -> str:
    """The Specification that generates ``contract``, one of the variants above."""
    return next(s for s in (COUNT_SPEC, COUNT_SPEC.replace(*COMMAND), COUNT_SPEC.replace("make count", "make  count"))
                if outputs.generate_contract((s, ""), Path("/w/holdout"), ())[0] == contract.decode())


class Desk:
    """One Workstream with a Unit whose ledger has an open scenario finding, and what a worker and a reviewer do in it."""

    def __init__(self, home: Path, *, generated: bool, unit: Optional[str]) -> None:
        from factonio.config.config import run_data_dir

        self.home, self.unit, self.generated = home, unit, generated
        limit._register(home, max_retries=1)
        self.tools = limit._tools()
        define = limit._define_card()
        if generated:
            define["body"] = define["body"].replace("- Mode:", f"{outputs.CONTRACT_STAMP}- Mode:")
        self.dir = run_data_dir(WS)
        limit._seed([define], {})
        limit.at_limit(unit=unit)
        review = limit.card("t_beh", "behavior", 6, unit=unit)
        review["parents"] = ("t_b2",)
        finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
        limit._seed([review], {"t_beh": [limit.run("inconclusive", [finding], head_sha=limit.SHA2)]})
        self.write(A if generated else LEGACY)

    def write(self, contract: bytes) -> None:
        if self.generated:
            (self.dir / "spec.md").write_text(_spec(contract))
        self.replace("acceptance.md", contract)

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
        return history.amendment_revision(WS, card, **kwargs)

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
def desk(*, generated: bool = True, unit: Optional[str] = "u1", completed: Optional[Callable[..., Any]] = None) -> Iterator[Desk]:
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
            yield Desk(home, generated=generated, unit=unit)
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
            self.assertEqual(side.sha256, hashlib.sha256(data).hexdigest())

    def test_a_command_only_change_is_two_contracts_under_one_promise(self):
        from factonio.verification.retry_assessment import promise_digest

        with desk() as d:
            card = d.issue()
            run = d.finish(card, B)
            self.assertEqual(promise_digest(_spec(A)), promise_digest(_spec(B)))
            for _ in range(2):
                found = d.read(card)
                self.check(found, A, B, "changed")
                self.assertEqual((found.workstream, found.card_id, found.repo, found.unit, found.reason, found.decision_id, found.run_id),
                                 (WS, card, REPO, "u1", "scenario_fix", None, run))
                (d.dir / "acceptance.md").unlink(missing_ok=True)
                (d.dir / "spec.md").unlink(missing_ok=True)

    def test_every_byte_of_an_older_workstreams_document_counts(self):
        for after, comparison in ((LEGACY_LF, "changed"), (LEGACY + b"\n", "changed"), (LEGACY, "unchanged")):
            with self.subTest(after=after), desk(generated=False, unit=None) as d:
                card = d.issue()
                d.finish(card, after)
                d.replace("acceptance.md", b"# Something else\n")
                found = d.read(card)
                self.check(found, LEGACY, after, comparison)
                self.assertIsNone(found.unit)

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
            self.assertEqual({p.read_bytes() for p in (d.dir / "acceptance-versions").iterdir()}, {A, B, C})
            self.assertEqual(len(list((d.dir / "acceptance-versions").iterdir())), 3)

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
            (d.dir / "acceptance-versions" / f"{hashlib.sha256(C).hexdigest()}.md").unlink()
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
            assigned, _ = documents.capture_contract(WS, A, d.dir / "spec.md")
            stored = assigned.path.stat()
            d.finish(d.issue(), B)
            after = assigned.path.stat()
            self.assertEqual((assigned.path.read_bytes(), after.st_ino, after.st_mtime_ns), (A, stored.st_ino, stored.st_mtime_ns))
            self.assertTrue(run_files.intact_version(d.home, assigned.path))
            self.assertEqual(documents.capture_contract(WS, A, d.dir / "spec.md")[0], assigned)

    def test_an_amendment_started_without_a_chat_keeps_its_original_too(self):
        from factonio.config.config import acceptance_file_path
        from factonio.orchestrator import retry_continuation
        from tests._retry_world import retry_world

        with retry_world(choice="different_approach") as w:
            acceptance_file_path(WS).write_bytes(LEGACY)
            before = w.cards()
            w.commit()
            self.assertEqual([o.disposition for o in retry_continuation.drain(None)], ["queued"])
            [card] = w.cards() - before
            acceptance_file_path(WS).unlink()
            found = history.amendment_revision(WS, card)
            self.assertEqual((_sides(found), found.reason, found.decision_id), ((LEGACY, "unfinished"), "approach", w.decision_id))


class TestAttempts(unittest.TestCase):
    def test_a_checked_draft_whose_completion_failed_is_never_the_result(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)
            refused = d.submit(card, run, created_cards=["t_0123456789ab"])
            self.assertIn("created_cards do not exist", refused["error"])  # Hermes refused it after Factonio's check
            found = d.read(card)
            self.assertEqual((_sides(found), found.lifecycle, found.run_id, found.comparison), ((A, "unfinished"), "unfinished", None, None))
            d.write(C)
            self.assertTrue(d.submit(card, run, metadata={"planned_units": 1})["ok"])
            found = d.read(card)
            self.assertEqual((_sides(found), found.run_id, found.comparison), ((A, C), run, "changed"))
            self.assertEqual(len(d.records()), 3, "both submissions of the one run are recorded apart")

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
            self.assertEqual((_sides(d.read(card)), d.read(card).lifecycle), ((A, "unfinished"), "unfinished"))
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
            other = d.issue(idempotency_key="fix-2")
            self.assertEqual((_sides(d.read(other)), _sides(d.read(card))), ((B, "unfinished"), (A, "unfinished")))

    def test_a_worker_cannot_name_its_own_submission(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.write(B)
            d.submit(card, run, created_cards=["t_0123456789ab"])
            [draft] = [name.removesuffix(".record") for name in d.records() if not name.startswith(card)]
            d.write(C)
            self.assertTrue(d.submit(card, run, metadata=json.dumps({"define_submission": draft, "note": "kept"}))["ok"])
            self.assertEqual(_sides(d.read(card)), (A, C))
            [meta] = [json.loads(r["metadata"]) for r in _runs(card)]
            self.assertEqual((meta["note"], meta["define_submission"] == draft), ("kept", False))

    def test_a_completion_around_the_checked_handoff_has_no_result(self):
        for metadata in (None, {"define_submission": "x"}, {"define_submission": "0" * 32}, {"define_submission": [1]}):
            with self.subTest(metadata=metadata), desk() as d:
                card = d.issue()
                run = d.claim(card)
                self.assertTrue(_host(lambda kb, conn, m=metadata, c=card, r=run: kb.complete_task(
                    conn, c, summary="by hand", metadata=m, expected_run_id=r)))
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.run_id, found.comparison),
                                 ((A, "unrecorded" if metadata == {"define_submission": "0" * 32} else "unlinked"), "completed", run, None))

    def test_another_cards_or_a_second_completion_is_a_conflict(self):
        with desk() as d:
            card, other = d.issue(), d.issue()
            d.finish(card, B)
            stolen = _runs(card)[0]["metadata"]
            run = d.claim(other)
            _host(lambda kb, conn: kb.complete_task(conn, other, summary="x", metadata=json.loads(stolen), expected_run_id=run))
            self.assertEqual((_sides(d.read(other)), _sides(d.read(card))), ((A, "conflicting"), (A, B)))
            _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                 "VALUES (?, 'factonio', 'done', 1, 2, 'completed', ?)", card, stolen)
            found = d.read(card)
            self.assertEqual((_sides(found), found.lifecycle, found.run_id), ((A, "conflicting"), "completed", None))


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


@contextlib.contextmanager
def _saved_after_the_first_look(d: Desk, save: Union[bytes, Callable[[], Any]]) -> Iterator[list[int]]:
    """`acceptance.md` becomes ``save``, or ``save()`` runs, right after the handoff first looked at it; one entry per save."""
    saves: list[int] = []
    real = dg.observe_public_document

    def look(directory: Path, name: str) -> Any:
        found = real(directory, name)
        if not saves:
            saves.append(1)
            d.replace(name, save) if isinstance(save, bytes) else save()
        return found
    with mock.patch.object(dg, "observe_public_document", side_effect=look):
        yield saves


class TestBoundaries(unittest.TestCase):
    def test_nothing_is_kept_when_storing_the_original_fails_and_the_same_request_then_works(self):
        faults = {"version": lambda fd, name, *a: name.endswith(".md"), "record": lambda fd, name, *a: name.endswith(".record")}
        for name, when in faults.items():
            with self.subTest(name), desk() as d:
                cards = set(limit._cards())
                with _failing(documents, "publish_new_file", when):
                    out = d.amend(idempotency_key="k")
                self.assertFalse(out["ok"])
                self.assertIn("no amendment Card was created. Try again", out["error"])
                self.assertNotRegex(out["error"], r"PAYLOAD|Count is one|" + re.escape(str(d.home)))
                self.assertEqual((set(limit._cards()), limit._rows("spawn_amendment"), d.records()), (cards, [], set()))
                card = d.issue(idempotency_key="k")
                self.assertEqual(_sides(d.read(card)), (A, "unfinished"))

    def test_a_handoff_that_cannot_be_stored_is_refused_and_can_be_repeated(self):
        for generated, before, after in ((True, A, B), (False, LEGACY, LEGACY_LF)):
            with self.subTest(generated=generated), desk(generated=generated) as d:
                card = d.issue()
                run = d.claim(card)
                d.write(after)
                with _failing(documents, "publish_new_file"):
                    out = d.submit(card, run)
                self.assertIn("could not be stored for certain, so nothing was handed off. Call kanban_complete again", out["error"])
                self.assertNotRegex(out["error"], "PAYLOAD|" + re.escape(str(d.home)))
                self.assertEqual((limit._cards()[card]["status"], _sides(d.read(card))), ("running", (before, "unfinished")))
                self.assertTrue(d.submit(card, run)["ok"])
                self.assertEqual(_sides(d.read(card)), (before, after))

    def test_a_failed_read_is_no_missing_document(self):
        with desk(generated=False) as d:
            cards = set(limit._cards())
            with _failing(run_files, "open_confined", lambda root, rel: rel.endswith("acceptance.md")):
                self.assertIn("could not be read and stored", d.amend()["error"])
            self.assertEqual(set(limit._cards()), cards)
            card = d.issue()
            run = d.claim(card)
            with _failing(run_files, "open_confined", lambda root, rel: rel.endswith("acceptance.md")):
                self.assertIn("failed closed", d.submit(card, run)["error"])
            self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual(_sides(d.read(card)), (LEGACY, LEGACY))

    def test_an_unusable_original_is_named_and_does_not_stop_the_repair(self):
        def link(path: Path) -> None:
            (path.parent / "elsewhere.md").write_bytes(LEGACY)
            path.symlink_to(path.parent / "elsewhere.md")

        cases: dict[str, tuple[bool, Callable[[Path], Any], str]] = {
            "missing": (False, lambda p: None, "missing"), "empty": (False, lambda p: p.touch(), "missing"),
            "link": (False, link, "ineligible"), "directory": (False, lambda p: p.mkdir(), "ineligible"),
            "fifo": (False, os.mkfifo, "ineligible"), "not text": (False, lambda p: p.write_bytes(b"\xff"), "ineligible"),
            "blank": (False, lambda p: p.write_bytes(b" \n"), "ineligible"),
            "too large": (False, lambda p: p.write_bytes(b"x" * (run_files.DOCUMENT_MAX_BYTES + 1)), "ineligible"),
            "a draft its source does not generate": (True, lambda p: p.write_bytes(B), "inconsistent")}
        for name, (generated, make, reason) in cases.items():
            with self.subTest(name), desk(generated=generated) as d:
                path = d.dir / "acceptance.md"
                path.unlink()
                make(path)
                card = d.issue()
                self.assertFalse((d.dir / "acceptance-versions").exists(), "nothing unusable is kept as a version")
                path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)
                d.finish(card, after := B if generated else LEGACY)
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.comparison), ((reason, after), "completed", None))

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
                stopped = d.issue()
                run, bad = d.claim(stopped), root / where / "leftover.md"
                make(bad)
                self.assertIn("hidden scenario directory could not be read", d.submit(stopped, run)["error"])
                _host(lambda kb, conn, c=stopped: (kb.block_task(conn, c, reason="stopped"), kb.archive_task(conn, c)))
                card = d.issue(idempotency_key="k")
                kept = d.records()
                self.assertEqual((d.amend(idempotency_key="k")["task_id"], d.records()), (card, kept))
                self.assertEqual(_sides(d.read(card)), ("inconsistent", "unfinished"))
                self.assertNotIn("leftover", (d.dir / "amendment-records" / f"{card}.record").read_text())
                d.write(B)
                run = d.claim(card)
                refused = d.submit(card, run)["error"]
                self.assertIn("hidden scenario directory could not be read", refused)
                self.assertNotIn("leftover", refused)
                self.assertEqual(d.records(), kept)
                bad.unlink()
                self.assertTrue(d.submit(card, run)["ok"])
                found = d.read(card)
                self.assertEqual((_sides(found), found.lifecycle, found.comparison), (("inconsistent", B), "completed", None))
                self.assertEqual(_sides(d.read(stopped)), (A, "unfinished"))

    def test_a_link_among_scenarios_that_fail_or_change_while_listed_is_no_gap_yet(self):
        def fail() -> None:
            raise PermissionError(13, "secret", "/secret")

        with desk() as d:
            root, real = d.dir / "holdout", documents.private_names
            for path in list(root.iterdir()):
                path.unlink()
            nested = root / "u2" / "deeper"
            for folder in (root / "u1", nested):
                folder.mkdir(parents=True)
                (folder / "s1.md").write_text("Given count one, then it shows one.\n")
            link, cards = nested / "s2.md", set(limit._cards())
            changes: list[tuple[Callable[[], Any], bool, Path]] = [
                (fail, True, root), (link.unlink, True, nested), (lambda: link.symlink_to("s1.md"), False, nested),
                (lambda: d.write(B), True, root)]  # the document itself, beside a listing that settles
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
                    with mock.patch.object(documents, "private_names", side_effect=interrupted) as asked:
                        self.assertIn("Try again", d.amend()["error"])
                    self.assertEqual((asked.call_count, set(limit._cards()), d.records()), (1, cards, set()))
            link.symlink_to("s1.md")
            self.assertEqual(_sides(d.read(d.issue()))[0], "inconsistent")
            link.unlink()
            self.assertEqual(_sides(d.read(d.issue()))[0], B)

    def test_a_generated_original_that_cannot_be_checked_for_certain_issues_nothing(self):
        with desk() as d:
            cards = set(limit._cards())
            with mock.patch.object(documents, "private_names", side_effect=OSError("changed")):
                self.assertIn("Try again", d.amend()["error"], "a failed listing says nothing about the pair")
            real = documents.observe_public_document
            drafts = iter([B])

            def overtaken(directory: Path, name: str) -> Any:
                found = real(directory, name)
                if name == "spec.md":
                    d.write(next(drafts, B))
                return found
            with mock.patch.object(documents, "observe_public_document", side_effect=overtaken):
                self.assertIn("Try again", d.amend()["error"], "a document replaced meanwhile is no one version")
            with mock.patch.dict(sys.modules, {"markdown_it": None}):
                self.assertFalse(d.amend()["ok"])
            self.assertEqual(set(limit._cards()), cards)
            self.assertEqual(_sides(d.read(d.issue()))[0], B)

    def test_an_invalid_pair_or_a_changed_promise_hands_nothing_over(self):
        with desk() as d:
            card = d.issue()
            run = d.claim(card)
            d.replace("acceptance.md", B)
            self.assertIn("acceptance_differs", d.submit(card, run)["error"])
            two = COUNT_SPEC.replace("is one", "is two")
            (d.dir / "spec.md").write_text(two)
            d.replace("acceptance.md", COUNT_CONTRACT.replace("is one", "is two").encode())
            self.assertIn("promise_changed", d.submit(card, run)["error"])
            self.assertIn("must be a JSON object", (d.write(B), d.submit(card, run, metadata="nonsense"))[1]["error"])
            self.assertEqual((d.records(), _sides(d.read(card))), ({f"{card}.record"}, (A, "unfinished")))

    def test_an_older_document_that_cannot_be_a_version_hands_off_without_a_proven_result(self):
        def link(path: Path) -> None:
            path.replace(path.with_name("elsewhere.md"))
            path.symlink_to(path.with_name("elsewhere.md"))

        cases: dict[str, Callable[[Path], Any]] = {
            "link": link, "not text": lambda p: p.write_bytes(LEGACY + b"\xff"), "NUL": lambda p: p.write_bytes(LEGACY + b"\0"),
            "too large": lambda p: p.write_bytes(LEGACY + b"x" * run_files.DOCUMENT_MAX_BYTES)}
        for name, make in cases.items():
            with self.subTest(name), desk(generated=False) as d:
                card = d.issue()
                make(d.dir / "acceptance.md")
                self.assertTrue(d.submit(card, d.claim(card))["ok"], "older Workstreams keep their document rules")
                self.assertEqual(_sides(d.read(card)), (LEGACY, "ineligible"))

    def test_an_older_document_saved_while_it_is_checked_is_refused_until_it_is_stable(self):
        with desk(generated=False) as d:
            card, path = d.issue(), d.dir / "acceptance.md"
            run = d.claim(card)
            (d.dir / "elsewhere.md").write_bytes(LEGACY)
            cases: dict[str, Callable[[], Any]] = {
                "missing": lambda: None, "empty": path.touch, "blank": lambda: path.write_bytes(b" \r\n"),
                "not text": lambda: path.write_bytes(LEGACY + b"\xff"), "NUL": lambda: path.write_bytes(LEGACY + b"\0"),
                "too large": lambda: path.write_bytes(LEGACY + b"x" * run_files.DOCUMENT_MAX_BYTES),
                "link": lambda: path.symlink_to(d.dir / "elsewhere.md"), "fifo": lambda: os.mkfifo(path)}
            for name, make in cases.items():
                with self.subTest(name):
                    path.unlink(missing_ok=True)
                    make()
                    with _saved_after_the_first_look(d, LEGACY_LF) as saves:
                        self.assertIn("error", d.submit(card, run))
                    self.assertEqual((saves, path.read_bytes()), ([1], LEGACY_LF))
                    self.assertEqual((d.records(), limit._cards()[card]["status"]), ({f"{card}.record"}, "running"))
                    self.assertEqual(_sides(d.read(card)), (LEGACY, "unfinished"))
            path.unlink()
            with _saved_after_the_first_look(d, lambda: path.symlink_to(d.dir / "elsewhere.md")):
                self.assertIn("acceptance_missing", d.submit(card, run)["error"], "a link that came later was not looked at")
            path.unlink()
            d.write(LEGACY_LF)
            self.assertTrue(d.submit(card, run)["ok"])
            self.assertEqual((_sides(d.read(card)), d.read(card).comparison), ((LEGACY, LEGACY_LF), "changed"))

    def test_an_older_document_replaced_after_it_was_read_hands_over_what_was_checked(self):
        for later in (LEGACY + b"\n", b"", b"\xff"):
            with self.subTest(later=later), desk(generated=False) as d:
                card = d.issue()
                d.write(LEGACY_LF)
                run = d.claim(card)
                with _saved_after_the_first_look(d, later) as saves:
                    self.assertTrue(d.submit(card, run)["ok"])
                self.assertEqual((saves, _sides(d.read(card))), ([1], (LEGACY, LEGACY_LF)))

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
                path = d.dir / "acceptance-versions" / f"{hashlib.sha256((A, B)[side]).hexdigest()}.md"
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
            folder = d.dir / "amendment-records"
            [handoff] = [p for p in folder.iterdir() if p.name != f"{card}.record"]
            for path, at in ((folder / f"{card}.record", 0), (handoff, 1)):
                kept = path.read_bytes()
                path.unlink()
                want = [A, A]
                want[at] = "unrecorded"  # type: ignore[call-overload]
                self.assertEqual((list(_sides(d.read(card))), d.read(card).comparison), (want, None))
                path.write_bytes(kept.replace(b"sha256", b"sha257"))
                path.chmod(0o400)
                want[at] = "unreadable"  # type: ignore[call-overload]
                self.assertEqual(list(_sides(d.read(card))), want)
                path.unlink()
                path.write_bytes(kept)
                path.chmod(0o400)
                self.assertEqual(d.read(card).comparison, "unchanged", "a restored record counts again")
            with _failing(history, "read_private"):
                self.assertEqual(_sides(d.read(card)), ("unreadable", "unreadable"))
            self.assertEqual(d.read(card).comparison, "unchanged", "a failed read is not remembered")

    def test_an_oversized_or_growing_file_is_never_read_whole(self):
        limits = {"version": run_files.DOCUMENT_MAX_BYTES, "record": documents.RECORD_MAX_BYTES}
        largest = LEGACY + b"x" * (limits["version"] - len(LEGACY))
        for kind, bound in limits.items():
            with self.subTest(kind), desk(generated=False) as d:
                card = d.issue()
                d.finish(card, largest)
                self.assertEqual(_sides(d.read(card)), (LEGACY, largest), "the largest valid contract")
                [handoff] = [n for n in d.records() if n != f"{card}.record"]
                path = d.dir / "acceptance-versions" / f"{hashlib.sha256(largest).hexdigest()}.md" if kind == "version" \
                    else d.dir / "amendment-records" / handoff
                path.chmod(0o600)
                with path.open("ab") as fh:
                    fh.write(b"x" * (3 * bound))
                self.assertEqual((_sides(d.read(card)), d.read(card).comparison), ((LEGACY, "unreadable"), None))
                with _counted_reads(path, grow=True) as got:
                    self.assertEqual(_sides(d.read(card)), (LEGACY, "unreadable"))
                self.assertEqual(got, [bound + 1])

    def test_an_assigned_version_of_any_size_is_checked_in_small_pieces(self):
        with desk(generated=False) as d:
            large = LEGACY + b"y" * (3 * run_files.DOCUMENT_MAX_BYTES)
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
                history.amendment_revision("other-ws", card)
            _sql("UPDATE tasks SET body = ? WHERE id = ?", body.replace("- Unit: `u1`", "- Unit: `u2`"), card)
            with self.assertRaisesRegex(ValueError, "no record shows"):
                d.read(card)
            _sql("UPDATE tasks SET body = ? WHERE id = ?", body, card)
            moved = d.home / "moved.db"
            with contextlib.closing(limit._db()) as conn, contextlib.closing(sqlite3.connect(moved)) as copy:
                conn.backup(copy)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(moved)}):
                self.assertEqual(_sides(d.read(card)), ("conflicting", "unfinished"), "a record names one board")

    def test_an_older_amendment_gets_no_invented_history(self):
        with desk() as d:
            card = d.issue()
            (d.dir / "amendment-records" / f"{card}.record").unlink()  # as issued before records were kept
            limit._complete(card, {"phase": "define"})
            found = d.read(card)
            self.assertEqual((_sides(found), found.lifecycle, found.comparison), (("unrecorded", "unlinked"), "completed", None))

    def test_an_unreadable_board_is_unknown_not_empty(self):
        with desk() as d:
            card = d.issue()
            board = Path(os.environ["HERMES_KANBAN_DB"])
            with mock.patch.object(history, "open_kanban_ro", side_effect=sqlite3.OperationalError(f"cannot stat {board}")), \
                    self.assertRaises(history.AmendmentStoreUnreadable) as stop:
                d.read(card)
            self.assertNotIn(str(d.home), str(stop.exception))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(d.home / "none.db")}), self.assertRaises(ValueError):
                d.read(card)
            self.assertFalse((d.home / "none.db").exists())
            self.assertEqual(_sides(d.read(card)), (A, "unfinished"))

    def test_a_decided_amendment_carries_its_decision_and_other_requests_keep_their_refusals(self):
        from factonio import trail

        with desk() as d:
            self.assertIn("not none", d.amend("spec_conflict")["error"])
            self.assertEqual(d.records(), set())
            asked = limit._spawn(d.tools)["retry_limit"]["assessment_task_id"]
            limit._complete(asked, {"outcome": "spec_conflict", "why": "w", "recommendation": "r"})
            decision = trail.log_decision("retry_limit_decision", workstream=WS, repo_slug="acme-svc", phase="build", card_id=asked,
                                          actor="human", why="owner why", result="recorded",
                                          evidence={"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": asked,
                                                    "choice": "spec_conflict", "retries_used": 1, "max_retries": 1})
            card = d.issue("spec_conflict")
            two = COUNT_CONTRACT.replace("is one", "is two").encode()
            (d.dir / "spec.md").write_text(COUNT_SPEC.replace("is one", "is two"))
            d.replace("acceptance.md", two)
            self.assertTrue(d.submit(card, d.claim(card))["ok"])
            found = d.read(card)
            self.assertEqual((found.reason, found.decision_id, _sides(found)), ("spec_conflict", str(decision["id"]), (A, two)))
            self.assertEqual(d.amend("spec_conflict")["task_id"], card)

    def test_only_digests_and_identities_leave_the_versions(self):
        with desk() as d:
            card = d.issue()
            d.finish(card, B)
            folder = d.dir / "amendment-records"
            self.assertEqual({(p.stat().st_mode & 0o777, p.stat().st_nlink) for p in folder.iterdir()} | {(folder.stat().st_mode & 0o777, 1)},
                             {(0o400, 1), (0o700, 1)})
            shared = "".join([*(p.read_text() for p in folder.iterdir()), json.dumps(limit._rows("spawn_amendment")),
                              json.dumps([r["metadata"] for r in _runs(card)])])
            self.assertNotRegex(shared, r"(?i)count is one|--verify|holdout|s1\.md|" + re.escape(str(d.home)))

    def test_a_card_refused_at_its_last_look_leaves_no_history(self):
        @contextlib.contextmanager
        def fence() -> Iterator[Callable[[Any, str], None]]:
            def last(_conn: Any, card: str) -> None:
                seen.append(card)
                raise ValueError("the reviewed delivery moved")
            yield last

        from factonio.foundation.host_bindings import AdmittedAmendment

        seen: list[str] = []
        with desk() as d:
            cards = set(limit._cards())
            with mock.patch("factonio.orchestrator.retry_limit.retry_follow_up") as follow:
                follow.return_value.admit_amendment.return_value = AdmittedAmendment(fence=fence)
                self.assertIn("delivery moved", d.amend()["error"])
            self.assertEqual((set(limit._cards()), limit._rows("spawn_amendment")), (cards, []))
            with self.assertRaises(ValueError):
                d.read(seen[0])



if __name__ == "__main__":
    unittest.main()
