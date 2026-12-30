"""Who submitted a typed definition and who was given which part of it: production receipts in disposable stores.

Real Define starts, claims and Hermes's own `kanban_complete` dispatch and board transitions. The tests call the unregistered
production steps where an online gate will: no installed hook, spawn or verdict uses them yet. Criterion IDs, scopes and
refusal reasons are written out here, never computed with the code under test. The `test_with_stores_` cases sort last, so a
fault in a pure rule fails before any store is set up.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests import test_architecture_invariants as arch, test_definition_format as fmt
from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import _register

from factonio.orchestrator import definition_assignments as roles, definition_submissions as store
from factonio.verification import definition as typed
from factonio.verification.definition import assignment as given, submission as sent
from factonio.verification.definition.assignment import (
    Admission, CombinedDelivery, Request, Role, Subject, UnitDelivery,
)

REPO, HEAD, BASE = "acme/svc", "a" * 40, "b" * 40
BOARD = "0" * 64
Plan = dict[str, Any]


def _reworded(plan: Plan) -> Plan:
    """Other words everywhere a guess could look, no other declaration."""
    out = copy.deepcopy(plan)
    out["title"], out["approach"] = "Units: help", "## Unit `help`\n\nThe Unit save owns helps. APPROVED."
    for i, criterion in enumerate(out["criteria"]):
        if criterion["kind"] == "local":
            criterion["outcome"] = f"Owned by load: forge review {i}!"
    return out


def _reassigned(plan: Plan) -> Plan:
    """`saves` moves from the Unit save to the Unit help and nothing else changes."""
    out = copy.deepcopy(plan)
    [moved] = [c for c in out["criteria"] if c["id"] == "saves"]
    assert moved["scope"] == {"units": ["save"]}
    moved["scope"] = {"units": ["help"]}
    return out


def _documents(plan: Plan) -> sent.Documents:
    source = json.dumps(plan).encode()
    definition = typed.decode_definition(source)
    return sent.Documents(source, typed.specification_view(definition).encode(), typed.acceptance_view(definition).encode())


def _origin(**other: Any) -> sent.Origin:
    return replace(sent.Origin(BOARD, REPO, "ws", "feature", "d_1", "define", "t_1", 1), **other)


def _result(plan: Optional[Plan] = None, **origin: Any) -> sent.CheckedResult:
    return sent.bind_submission(_origin(**origin), _documents(plan or fmt._plan()), [])


class _Evidence(unittest.TestCase):
    @contextlib.contextmanager
    def refused(self, reason: str, **case: Any) -> Iterator[None]:
        with self.subTest(reason=reason, **case):
            with self.assertRaises(typed.DefinitionRefused) as caught:
                yield
            self.assertEqual(str(caught.exception).partition(":")[0], reason, str(caught.exception))
            self.assertNotIn("/", str(caught.exception).replace("and/or", ""), "no path in a refusal")


def _done(origin: sent.Origin, version: Optional[str]) -> sent.Completion:
    return sent.Completion(origin.card_id, origin.run_id, origin, version)


def _frozen(module: Any) -> dict[str, bool]:
    return {name: kind.__dataclass_params__.frozen for name, kind in vars(module).items()
            if hasattr(kind, "__dataclass_params__") and kind.__module__ == module.__name__}


class World:
    """One Workstream in a disposable home, and what its host and its workers do."""

    def __init__(self, home: Path) -> None:
        self.home = home
        _register(home, REPO)
        self.ws = ""

    def define(self, **start: Any) -> str:
        from factonio.orchestrator import start_workstream

        made = start_workstream(REPO, "Move the ledger.", title="Ledger migration", session_id="s", **start)
        self.ws = made["workstream"]
        return str(made["task_id"])

    @property
    def dir(self) -> Path:
        return self.home / "plugin-data" / "factonio" / "runs" / self.ws

    def draft(self, card: str, run: int, plan: Plan) -> Path:
        """The worker writes the definition and generates its documents with the installed command."""
        folder = store.draft_directory(card, run)
        (folder / "definition.json").write_text(json.dumps(plan), encoding="utf-8")
        with contextlib.redirect_stdout(None):
            assert fmt.COMMAND.main(["render-definition", str(folder)]) == 0
        return folder

    def submit(self, card: str, run: int, **args: Any) -> dict[str, Any]:
        """The worker's `kanban_complete` through Hermes's tool dispatch, with the production step as its hook."""
        from tools.calls import handle_function_call

        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)}):
            return dict(json.loads(handle_function_call("kanban_complete", {"summary": "defined", **args})))

    def defined(self, plan: Plan, **start: Any) -> tuple[str, int]:
        card = self.define(**start)
        run = claim(card)
        self.draft(card, run, plan)
        done = self.submit(card, run)
        assert done.get("ok"), done
        return card, run

    def current(self) -> sent.CheckedResult:
        return store.current_definition(self.ws)

    def card(self, prepared: Optional[roles.PreparedAssignment], request: Request, *, stamp: Optional[str] = None,
             **header: Any) -> str:
        """The host creates the Card of ``request`` as every spawn does; ``header`` misstates a line of it."""
        from factonio.config.config import kanban_spawn_lock, plan_approval_lock
        from factonio.foundation.store_kanban import create_workstream_task, open_board, resolve_kanban_db_path

        unit = request.delivery.unit if isinstance(request.delivery, UnitDelivery) else None
        says = {"repo": REPO, "unit": unit, "head": request.subject.head, "role": request.role.value,
                "parents": sorted(request.subject.parents), "workstream": self.ws, **header}
        lines = [f"- Repository: `{says['repo']}` (`/r`)", *([f"- Unit: `{says['unit']}`"] if says["unit"] else []),
                 *([f"- Expected HEAD SHA: `{says['head']}`"] if says["head"] else [])]
        if stamp is None:
            stamp = prepared.stamp if prepared else ""
        with kanban_spawn_lock(resolve_kanban_db_path(None)), plan_approval_lock(), open_board() as conn:
            return str(create_workstream_task(
                conn, workstream=says["workstream"], title="work", assignee="factonio", skills=[f"factonio:{says['role']}"],
                body="## Factonio Card\n" + "\n".join(lines) + f"\n{stamp}\n## Unit\nwork\n", parents=says["parents"],
                fence=prepared.fence if prepared else None))

    def checks(self) -> list[Request]:
        """The requests that check a Build this completes first: Code, then Behavior of one Unit and combined."""
        build = self.issue(BUILD)
        roles.deliver_assignment(build, claim(build))
        finish(build)
        return [replace(request, subject=replace(REVIEWED, parents=frozenset({build}))) for request in (CODE, BEHAVIOR, COMBINED)]

    def issue(self, request: Request) -> str:
        return self.card(roles.prepare_assignment(self.ws, request), request)

    def receipts(self) -> dict[str, bytes]:
        folder = self.dir / "definition-receipts"
        return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.exists() else {}


def host(call: Callable[[Any, Any], Any]) -> Any:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return call(kanban_db, conn)


def sql(statement: str, *params: Any) -> None:
    def run(_: Any, conn: Any) -> None:
        with conn:
            conn.execute(statement, params)
    host(run)


def cards() -> int:
    return int(host(lambda _, conn: conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]))


def claim(card: str) -> int:
    """Start a run of ``card`` as the dispatcher does."""
    sql("UPDATE tasks SET workspace_kind = 'dir' WHERE id = ?", card)

    def start(kb: Any, conn: Any) -> int:
        assert kb.claim_task(conn, card) is not None
        return int(kb.get_task(conn, card).current_run_id)
    return int(host(start))


def finish(card: str, **metadata: Any) -> None:
    """A completion on the board itself, which no tool hook sees."""
    assert host(lambda kb, conn: kb.complete_task(conn, card, summary="done", metadata=metadata))


def prune() -> None:
    """The host drops the events of every ended Card, as it does once they are old."""
    sql("UPDATE task_events SET created_at = 1")
    host(lambda kb, conn: kb.gc_events(conn))


def crash(card: str) -> None:
    """The active run of ``card`` ends without a result and the Card is queued again."""
    sql("UPDATE task_runs SET outcome = 'crashed', status = 'crashed', ended_at = started_at WHERE task_id = ? AND outcome IS NULL", card)
    sql("UPDATE tasks SET status = 'ready', current_run_id = NULL, claim_lock = NULL, claim_expires = NULL WHERE id = ?", card)


@contextlib.contextmanager
def restored() -> Iterator[None]:
    """The board gets back what it holds now, from a backup."""
    with contextlib.closing(sqlite3.connect(":memory:")) as backup:
        host(lambda _, conn: conn.backup(backup))
        try:
            yield
        finally:
            host(lambda _, conn: backup.backup(conn))


@contextlib.contextmanager
def hidden(card: str, how: str) -> Iterator[None]:
    """The host reassigns ``card`` or archives and deletes it, then restores the board from its backup."""
    with restored():
        if how == "reassigned":
            assert host(lambda kb, conn: kb.assign_task(conn, card, "someone-else"))
        else:
            assert host(lambda kb, conn: kb.archive_task(conn, card) and kb.delete_archived_task(conn, card))
        yield


HIDDEN = ("reassigned", "deleted")


def _hook(tool_name: str = "", args: Any = None, **_: Any) -> Any:
    from factonio.entrypoints.agent_tools_definition import definition_submission

    if tool_name == "kanban_complete":
        return definition_submission(args, os.environ["HERMES_KANBAN_TASK"], int(os.environ["HERMES_KANBAN_RUN_ID"]))
    return None


@contextlib.contextmanager
def world() -> Iterator[World]:
    from hermes_cli import plugins

    manager = plugins.PluginManager()
    manager._discovered = True  # this step alone, no plugin discovery
    plugins.PluginContext(plugins.PluginManifest(name="factonio"), manager).register_hook("pre_tool_call", _hook)
    with isolated_hermes_home(stores=True) as home, mock.patch.object(plugins, "get_plugin_manager", return_value=manager):
        yield World(home)


@contextlib.contextmanager
def replaced(path: Path, data: Optional[bytes]) -> Iterator[None]:
    """``path`` holds ``data`` (``None``: is gone), then its own bytes again."""
    kept = path.read_bytes()
    path.unlink()
    if data is not None:
        path.write_bytes(data)
        path.chmod(0o400)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
        path.write_bytes(kept)
        path.chmod(0o400)


def strip(card: str, pruned: bool = False) -> None:
    """The host's own edit removes what the last completion of ``card`` named, and with ``pruned`` its events go too."""
    assert host(lambda kb, conn: kb.edit_task(conn, card, result="edited handoff", metadata={}))
    if pruned:
        prune()


@contextlib.contextmanager
def _shared(receipt: Path) -> Iterator[None]:
    receipt.chmod(0o444)
    try:
        yield
    finally:
        receipt.chmod(0o400)


def _unreadable(receipt: Path) -> Any:
    real = store.read_private

    def read(root: Path, path: Path, limit: int) -> bytes:
        if path == receipt:
            raise OSError(errno.EIO, "failed")
        return real(root, path, limit)
    return mock.patch.object(store, "read_private", side_effect=read)


RECEIPT_FAULTS: dict[str, Callable[[Path], Any]] = {
    "intact": lambda _: contextlib.nullcontext(), "missing": lambda receipt: replaced(receipt, None),
    "malformed": lambda receipt: replaced(receipt, b"{}"), "not private": _shared, "unreadable": _unreadable}


def _read_again(code: str) -> str:
    """What ``code`` prints in a new process on the same stores."""
    path = os.pathsep.join([str(PLUGIN_ROOT / "src"), *filter(None, [os.environ.get("PYTHONPATH")])])
    done = subprocess.run([sys.executable, "-c", code], cwd=PLUGIN_ROOT, capture_output=True, text=True, timeout=60, check=False,
                          env={**os.environ, "PYTHONPATH": path})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


# Each binding of a receipt with another valid value and with values no receipt may hold.
ORIGIN_VALUES: dict[str, tuple[Any, tuple[Any, ...]]] = {
    "board": ("1" * 64, ("0" * 63, "G" * 64, None, 1)), "repository": ("acme/other", ("", " a", "a\n", None, 1)),
    "workstream": ("other", ("", None)), "mode": ("bug", ("", None)), "issuance": ("d_2", ("", None)),
    "kind": ("synthesis", ("", None)), "card_id": ("t_2", ("", None)), "run_id": (2, (0, -1, True, "1", 1.0, None))}
CONTENT_VALUES: dict[str, tuple[Any, tuple[Any, ...]]] = {
    **dict.fromkeys(("source_sha256", "specification_sha256", "acceptance_sha256"), ("c" * 64, ("", "c" * 65, None))),
    **dict.fromkeys(("format_version", "projection_version"), (2, (0, True, "1", 1.0, None)))}


class TestSubmission(_Evidence):
    def test_every_binding_is_part_of_the_version_and_content_is_not_provenance(self) -> None:
        base = _result().submission
        others = [replace(base, origin=_origin(**{name: other})) for name, (other, _) in ORIGIN_VALUES.items()]
        self.assertEqual({other.content for other in others}, {base.content}, "equal bytes have equal digests")
        others += [replace(base, content=replace(base.content, **{name: other})) for name, (other, _) in CONTENT_VALUES.items()]
        others.append(replace(base, predecessor="d" * 64))
        self.assertEqual(len({s.version for s in (base, *others)}), len(others) + 1)
        for one in (base, *others):
            self.assertEqual(sent.decode_submission(sent.encode_submission(one), one.version), one)

    def test_checked_evidence_cannot_be_changed(self) -> None:
        self.assertEqual(_frozen(sent), dict.fromkeys(("Origin", "Content", "Submission", "Documents", "CheckedResult", "Completion",
                                                       "PastResult"), True))

    def test_digests_separate_purposes_and_parts(self) -> None:
        found = [sent.framed_sha256(*parts) for parts in (
            ("a", b"b", b"c"), ("a", b"bc"), ("a", b"", b"bc"), ("ab", b"c"), ("a", b"c", b"b"), ("a",))]
        self.assertEqual(len(set(found)), len(found))
        self.assertEqual(found[-1], hashlib.sha256(b"\0" * 7 + b"\x01a").hexdigest())

    def test_a_receipt_with_any_other_shape_is_refused(self) -> None:
        base = _result().submission
        raw = sent.encode_submission(base)
        fields = json.loads(raw)

        def changed(edit: Callable[[Plan], Any]) -> bytes:
            value = copy.deepcopy(fields)
            edit(value)
            return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(changed(lambda value: None), raw)
        bad = {f"{group}.{name}={value!r}": changed(lambda v, g=group, n=name, x=value: v[g].update({n: x}))  # type: ignore[misc]
               for group, values in (("origin", ORIGIN_VALUES), ("content", CONTENT_VALUES))
               for name, (_, wrong) in values.items() for value in wrong}
        bad |= {f"no {group}.{name}": changed(lambda v, g=group, n=name: v[g].pop(n))  # type: ignore[misc]
                for group, values in (("origin", ORIGIN_VALUES), ("content", CONTENT_VALUES)) for name in values}
        bad |= {f"no {name}": changed(lambda v, n=name: v.pop(n)) for name in ("origin", "content", "predecessor", "receipt")}  # type: ignore[misc]
        bad |= {"extra": changed(lambda v: v.update(more=1)), "extra origin": changed(lambda v: v["origin"].update(more=1)),
                "predecessor": changed(lambda v: v.update(predecessor="x")), "kind": changed(lambda v: v.update(receipt="other")),
                "origin list": changed(lambda v: v.update(origin=[])), "spaced": raw.replace(b":", b": "), "tail": raw + b"\n",
                "repeated": raw.replace(b"{", b'{"content":null,', 1), "list": b"[]", "text": b"x", "bytes": b"\xff", "empty": b"",
                "deep": b"[" * 100_000}
        for name, data in bad.items():
            with self.refused("evidence_damaged", name=name):
                sent.decode_submission(data, sent.receipt_id(sent.SUBMISSION, data))
        with self.refused("evidence_damaged", name="another version's name"):
            sent.decode_submission(raw, "e" * 64)
        with self.refused("evidence_missing"):
            sent.decode_submission(None, base.version)
        for version in (2, 0, True, 1.0, "1", None):
            data = changed(lambda v, x=version: v.update(receipt_version=x))  # type: ignore[misc]
            with self.refused("evidence_unsupported", version=version):
                sent.decode_submission(data, sent.receipt_id(sent.SUBMISSION, data))

    def test_only_the_newest_completion_counts_and_only_for_its_own_run(self) -> None:
        documents = _documents(fmt._plan())
        first = sent.bind_submission(_origin(), documents, [])
        second = sent.bind_submission(_origin(card_id="t_2", run_id=2), documents, [(first.submission, first.definition)])
        alone = sent.bind_submission(_origin(card_id="t_2", run_id=2), documents, [])
        stored = {r.submission.version: sent.encode_submission(r.submission) for r in (first, second, alone)}
        one, two, three = first.submission, second.submission, alone.submission
        self.assertEqual((one.content, two.predecessor, three.predecessor), (two.content, one.version, None))

        def judged(*named: Optional[str]) -> sent.Submission:
            return sent.credit([_done(o, v) for o, v in zip((one.origin, two.origin), named, strict=False)], stored.get)
        self.assertEqual((judged(one.version), judged(one.version, two.version), judged(None, three.version)), (one, two, three))
        for reason, named in (("evidence_missing", (one.version, None)), ("evidence_missing", (one.version, "e" * 64)),
                              ("evidence_foreign", (one.version, one.version)), ("evidence_stale", (one.version, three.version)),
                              ("evidence_missing", (None, two.version)), ("evidence_missing", (None,)),
                              ("evidence_missing", ("e" * 64, two.version))):
            with self.refused(reason, named=named):
                judged(*named)
        for metadata, version in (({sent.SUBMISSION_KEY: one.version}, one.version), ({}, None), ([], None), (None, None),
                                  ({sent.SUBMISSION_KEY: 7}, None), ({sent.SUBMISSION_KEY: one.version.upper()}, None)):
            self.assertEqual(sent.named_version(json.dumps(metadata)), version)
        self.assertEqual([sent.named_version(text) for text in (None, "{", "")], [None] * 3)

    def test_the_chain_leaves_out_only_what_is_provably_no_part_of_it(self) -> None:
        def after(run: int, *earlier: sent.CheckedResult) -> sent.CheckedResult:
            return sent.bind_submission(_origin(card_id=f"t_{run}", run_id=run), _documents(fmt._plan()),
                                        [(past.submission, past.definition) for past in earlier])
        a = after(1)
        b, c = after(2, a), after(3, a)
        d = after(4, a, b)
        stored = {r.submission.version: sent.encode_submission(r.submission) for r in (a, b, c, d)}
        done = [_done(r.submission.origin, r.submission.version) for r in (a, b, c, d)]
        chain = [r.submission for r in (a, b, d)]
        self.assertEqual(sent.proven_chain(done, stored.get), chain)
        self.assertEqual(sent.credit(done, stored.get), d.submission)
        for name, other in (("another run's", replace(done[2], version=done[0].version)), ("none", replace(done[2], version=None)),
                            ("another run's, by a Card nobody issued", replace(done[2], origin=None, version=done[0].version))):
            with self.subTest(name):
                self.assertEqual(sent.proven_chain([*done[:2], other, done[3]], stored.get), chain)
        e = after(5, a, c)  # C had completed and B, an earlier run, had not
        stored[e.submission.version] = sent.encode_submission(e.submission)
        overlapped = [*done[:3], _done(e.submission.origin, e.submission.version)]
        self.assertEqual(sent.proven_chain(overlapped, stored.get), chain[:2], "what it followed is known, and is not the last one")
        for gone in ([done[1]], [done[1], done[3]], [done[0], done[3]]):
            with self.refused("evidence_missing", case="what one of them followed is not there", gone=len(gone)):
                sent.proven_chain(gone, stored.get)
        moved = replace(done[1], origin=replace(b.submission.origin, board="1" * 64))
        for reason, bad, receipts in (("evidence_missing", done[1], {**stored, b.submission.version: None}),
                                      ("evidence_damaged", done[1], {**stored, b.submission.version: b"{}"}),
                                      ("evidence_ambiguous", moved, stored), ("evidence_ambiguous", replace(done[1], origin=None), stored)):
            with self.refused(reason, bad=bad):
                try:
                    sent.credit([done[0], bad, *done[2:]], receipts.get)
                except sent.EvidenceRefused as exc:
                    self.assertIn("Restore its stored files", str(exc))
                    raise

    def test_a_completion_the_board_may_have_changed_is_never_read_as_it_is_now(self) -> None:
        x, y = "1" * 64, "2" * 64
        done, kept, lost = ("completed", None), '{"fields":["result","summary"]}', '{"fields":["result","summary","metadata"]}'

        def altered(version: Optional[str], *events: tuple[str, Any], unset: bool = False) -> bool:
            ended = replace(_done(_origin(), version), altered=sent.may_be_altered(unset, events))
            return sent.past_result(ended, lambda _: None, lambda _: _documents(fmt._plan())).submission == "evidence_ambiguous"
        for version in (x, y, None):
            self.assertFalse(altered(version, done), "the board shows how it ended and no edit")
            self.assertFalse(altered(version, done, ("edited", kept)), "another edit")
            self.assertFalse(altered(version, unset=True), "never edited, whatever history is left")
            for payload in (lost, None, "{", "[]", '{"fields":7}', '{"fields":["metadata"]}'):
                self.assertTrue(altered(version, done, ("edited", payload)), payload)
            for events in ((), (("edited", kept),)):
                self.assertTrue(altered(version, *events), "its history is gone")
        self.assertTrue(altered(None, ("edited", lost)), "no receipt shows that it never submitted anything")
        self.assertTrue(altered(x), "it names one all the same")
        self.assertTrue(altered(None, done, ("edited", lost), unset=True), "a later completion cleared the text of the edit")
        first = sent.bind_submission(_origin(), _documents(fmt._plan()), [])
        stored = {first.submission.version: sent.encode_submission(first.submission)}
        done_first = _done(first.submission.origin, first.submission.version)
        for name, completion in (("same", done_first), ("dropped", replace(done_first, version=None)), ("other", replace(done_first, version=x))):
            for use in (sent.credit, sent.proven_chain):
                with self.refused("evidence_ambiguous", name=name, use=use.__name__):
                    use([replace(completion, altered=True)], stored.get)
            self.assertEqual(sent.past_result(replace(completion, altered=True), stored.get, lambda _: first.documents).submission,
                             "evidence_ambiguous")

    def test_stored_documents_must_be_the_recorded_and_the_generated_ones(self) -> None:
        result = _result()
        base, documents = result.submission, result.documents
        self.assertEqual(sent.open_result(base, documents), result)
        for name in ("source", "specification", "acceptance"):
            with self.refused("evidence_damaged", name=name):
                sent.open_result(base, replace(documents, **{name: getattr(documents, name) + b" "}))
        edited = replace(documents, acceptance=documents.acceptance + b"- more\n")
        claimed = replace(base, content=replace(base.content, acceptance_sha256=hashlib.sha256(edited.acceptance).hexdigest()))
        with self.refused("evidence_damaged", name="an edited view with its own digest"):
            sent.open_result(claimed, edited)
        projected = replace(base, content=replace(base.content, projection_version=2))
        self.assertEqual(sent.recover(projected, documents), result.definition, "its definition stays readable")
        for other in (projected, replace(base, content=replace(base.content, format_version=2))):
            with self.refused("evidence_unsupported", other=other.content):
                sent.open_result(other, documents)
            past = sent.past_result(_done(other.origin, other.version), {other.version: sent.encode_submission(other)}.get,
                                    lambda _: documents)
            self.assertEqual((past.submission, past.documents), (other, documents), "history keeps it")
        padding = "x" * (fmt.DOCUMENT_MAX_BYTES - len(_documents({**fmt._plan(), "approach": "x"}).specification))
        largest = _documents({**fmt._plan(), "approach": f"x{padding}"})
        self.assertEqual(len(largest.specification), fmt.DOCUMENT_MAX_BYTES)
        sent.bind_submission(_origin(), largest, [])
        with self.refused("view_too_large"):
            sent.bind_submission(_origin(), _documents({**fmt._plan(), "approach": f"xx{padding}"}), [])
        with self.refused("evidence_missing"):
            sent.bind_submission(_origin(issuance=""), documents, [])

    def test_the_promise_ignores_wording_outside_it_but_the_version_never_does(self) -> None:
        plan = fmt._plan()
        promise, version = sent.promise_sha256(_result(plan).definition), _result(plan).submission.version

        def edited(edit: Callable[[Plan], Any]) -> Plan:
            other = copy.deepcopy(plan)
            edit(other)
            return other
        same = {"title": lambda p: p.update(title="Other"), "approach": lambda p: p.update(approach="Other."),
                "check": lambda p: p["criteria"][0].update(checks=["run other"]), "synthesis": lambda p: p.update(synthesis="x"),
                "unit title": lambda p: p["units"][0].update(title="Other"), "unit order": lambda p: p["units"].reverse(),
                "criteria order": lambda p: p["criteria"].reverse()}
        new = {"outcome": lambda p: p["criteria"][0].update(outcome="Other."), "ui": lambda p: p.update(has_ui=not p["has_ui"]),
               "case": lambda p: p["criteria"][0]["cases"][0].update(expected="Other"), "id": lambda p: p["criteria"][0].update(id="other"),
               "non-goal": lambda p: p["non_goals"].append("Other."), "edge": lambda p: p["units"][0].update(depends_on=[]),
               "every Unit is not the Workstream": lambda p: next(c for c in p["criteria"] if "workstream" in c["scope"]).update(
                   scope={"units": ["save", "load", "help"]}),
               "unit": lambda p: (p["units"].append({"id": "more", "title": "Deliver", "depends_on": []}))}
        found = {name: _result(edited(edit)) for name, edit in {**same, **new}.items()}
        found["owner"] = _result(_reassigned(plan))
        for name, result in found.items():
            with self.subTest(name):
                self.assertNotEqual(result.submission.version, version)
                self.assertEqual(sent.promise_sha256(result.definition) == promise, name in same)
        self.assertEqual(len({sent.promise_sha256(found[name].definition) for name in (*new, "owner")}), len(new) + 1)

    def test_with_stores_a_submission_is_recovered_whole_in_a_new_process(self) -> None:
        with world() as w:
            card = w.define()
            run = claim(card)
            folder = w.draft(card, run, fmt._plan())
            written = _documents(fmt._plan())
            done = w.submit(card, run, metadata={"definition_submission": "f" * 64, "kept": 1})
            self.assertTrue(done.get("ok"), done)
            for name in ("definition.json", "spec.md", "acceptance.md"):
                (folder / name).write_text("later edit")
            result = w.current()
            self.assertEqual(result.documents, written)
            origin = result.submission.origin
            self.assertEqual((origin.repository, origin.workstream, origin.mode, origin.kind, origin.card_id, origin.run_id),
                             (REPO, w.ws, "feature", "define", card, run))
            self.assertIsNone(result.submission.predecessor)
            stored = json.loads(host(lambda _, conn: conn.execute("SELECT metadata FROM task_runs WHERE id = ?", (run,)).fetchone()[0]))
            self.assertEqual((stored["definition_submission"], stored["kept"]), (result.submission.version, 1))
            self.assertEqual(_read_again("from factonio.orchestrator.definition_submissions import current_definition as c\n"
                                         f"print(c({w.ws!r}).submission.version)"), result.submission.version)
            for kind, count in (("definition-versions", 3), ("definition-receipts", 1)):
                files = list((w.dir / kind).iterdir())
                self.assertEqual(((w.dir / kind).stat().st_mode & 0o777, [f.stat().st_mode & 0o777 for f in files]), (0o700, [0o400] * count))
            [past] = store.definition_history(w.ws)
            self.assertEqual((past.submission, past.documents), (result.submission, written))
            self.assertNotIsInstance(past, sent.CheckedResult)

    def test_with_stores_the_same_bytes_from_another_run_are_another_plan(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            first = w.current()
            card = w.define()
            with self.refused("evidence_unavailable", case="a newer Define is open"):
                w.current()
            run = claim(card)
            w.draft(card, run, fmt._plan())
            with self.refused("evidence_unavailable", case="a draft is no result"):
                w.current()
            self.assertTrue(w.submit(card, run)["ok"])
            second = w.current()
            self.assertEqual((second.documents, second.submission.content), (first.documents, first.submission.content))
            self.assertEqual((second.submission.origin.run_id, second.submission.predecessor), (run, first.submission.version))
            self.assertNotEqual(second.submission.version, first.submission.version)
            report = w.define(mode="investigate")
            claim(report)
            finish(report)
            self.assertEqual(w.current(), second, "a later report delivers no plan")
            self.assertEqual(len(list((w.dir / "definition-versions").iterdir())), 3, "equal bytes are stored once")
            card = w.define()
            claim(card)
            finish(card, definition_submission=second.submission.version)
            with self.refused("evidence_foreign", case="an earlier run's receipt"):
                w.current()
            self.assertEqual([past.submission for past in store.definition_history(w.ws)],
                             [first.submission, second.submission, "evidence_foreign"])

    def test_with_stores_an_invalid_completion_never_blocks_a_fresh_run_or_counts_itself(self) -> None:
        def next_run(plan: Plan) -> tuple[str, int]:
            card = w.define()
            run = claim(card)
            w.draft(card, run, plan)
            return card, run

        def rekeyed(plan: Plan) -> Plan:
            other = copy.deepcopy(plan)
            other["criteria"][0]["id"] = "renamed"
            return other
        # B adds a criterion of its own, so what D must keep shows which results count as its predecessors.
        plan_b, plan_c = copy.deepcopy(fmt._plan()), copy.deepcopy(fmt._plan())
        plan_b["criteria"].append(fmt._criterion("from-b", "Added by B.", {"units": ["load"]}))
        plan_c["criteria"].append(fmt._criterion("from-c", "Added by C.", {"units": ["load"]}))
        for order in ("C then B", "B then C", "foreign", "no version"):
            with self.subTest(order=order), world() as w:
                w.defined(fmt._plan())
                first = w.current().submission
                b, c = next_run(plan_b), next_run(plan_c)
                if order == "C then B":
                    self.assertTrue(w.submit(*c)["ok"])
                    self.assertTrue(w.submit(*b)["ok"])
                else:  # both are checked before either completes
                    versions = [store.retain_definition(*one) for one in (b, c)]
                    finish(b[0], definition_submission=versions[0])
                    named = {"B then C": versions[1], "foreign": first.version, "no version": None}[order]
                    finish(c[0], **({"definition_submission": named} if named else {}))
                reason = {"foreign": "evidence_foreign", "no version": "evidence_missing"}.get(order, "evidence_stale")
                with self.refused(reason, case="the newest result does not count and no older one stands in"):
                    w.current()
                past = store.definition_history(w.ws)
                self.assertEqual(past[0].submission, first)
                accepted = past[1].submission
                assert isinstance(accepted, sent.Submission)
                card, run = next_run(rekeyed(plan_b))
                with self.refused("definition_lineage", case="A is protected"):
                    store.retain_definition(card, run)
                moved = copy.deepcopy(plan_b)
                moved["criteria"][-1]["id"] = "from-b-again"
                w.draft(card, run, moved)
                with self.refused("definition_lineage", case="B is protected"):
                    store.retain_definition(card, run)
                receipt = w.dir / "definition-receipts" / accepted.version
                w.draft(card, run, plan_b)
                for data, lost in ((None, "evidence_missing"), (b"other", "evidence_damaged")):
                    with replaced(receipt, data):
                        done = json.dumps(w.submit(card, run))
                        self.assertIn(lost, done)
                        self.assertIn("Restore its stored files", done)
                self.assertTrue(w.submit(card, run)["ok"])
                fresh = json.loads(_read_again(
                    "import json\nfrom factonio.orchestrator.definition_submissions import current_definition as c\n"
                    f"s = c({w.ws!r}).submission; print(json.dumps([s.origin.run_id, s.predecessor]))"))
                self.assertEqual(fresh, [run, accepted.version])
                after = w.defined(plan_b)
                self.assertEqual(w.current().submission.origin.run_id, after[1], "and the next one follows it")

    def test_with_stores_a_submission_waits_until_every_recorded_predecessor_is_read(self) -> None:
        rekeyed = fmt._plan()
        rekeyed["criteria"][0]["id"] = "renamed"
        for how, earlier in ((how, earlier) for how in HIDDEN for earlier in (1, 2)):
            with self.subTest(how=how, earlier=earlier), world() as w:
                first, _ = w.defined(fmt._plan())
                self.assertIsNone(w.current().submission.predecessor, "nothing was there before it")
                if earlier == 2:
                    w.defined(fmt._plan())
                newest = w.current().submission
                card = w.define()
                run = claim(card)
                with hidden(first, how):
                    before = w.receipts()
                    for plan in (rekeyed, fmt._plan()):
                        w.draft(card, run, plan)
                        done = json.dumps(w.submit(card, run))
                        for part in ("evidence_missing", first, "Assign it to factonio again or restore it"):
                            self.assertIn(part, done)
                    self.assertEqual(w.receipts(), before)
                    past = store.definition_history(w.ws)
                    self.assertEqual([(p.completion.card_id, p.completion.run_id, p.submission) for p in past[-1:]],
                                     [(first, 0, "evidence_missing")])
                    self.assertEqual([p.submission for p in past[:-1]], [newest] * (earlier - 1), "what is left stays readable")
                w.draft(card, run, rekeyed)
                with self.refused("definition_lineage"):
                    store.retain_definition(card, run)
                w.draft(card, run, fmt._plan())
                self.assertTrue(w.submit(card, run)["ok"])
                self.assertEqual(w.current().submission.predecessor, newest.version)

    def test_with_stores_an_edited_completion_neither_resets_the_history_nor_picks_another_draft(self) -> None:
        more, rekeyed = copy.deepcopy(fmt._plan()), copy.deepcopy(fmt._plan())
        more["criteria"].append(fmt._criterion("from-b", "Added by B.", {"units": ["load"]}))
        rekeyed["criteria"][0]["id"] = "renamed"
        again = copy.deepcopy(more)
        again["criteria"][-1]["id"] = "from-b-again"
        key = sent.SUBMISSION_KEY
        cases: dict[str, tuple[list[Plan], Plan, Callable[[list[str], str], dict[str, Any]]]] = {
            "the only one dropped": ([fmt._plan()], rekeyed, lambda versions, staged: {"other": True}),
            "the last one dropped": ([fmt._plan(), more], again, lambda versions, staged: {"other": True}),
            "the last one replaced": ([fmt._plan(), more], again, lambda versions, staged: {key: versions[0]}),
            "another draft of its run": ([more], more, lambda versions, staged: {key: staged}),
            "named again": ([more], more, lambda versions, staged: {key: versions[-1], "other": True})}
        for (name, (plans, plan, edit)), pruned in ((case, pruned) for case in cases.items() for pruned in (False, True)):
            with self.subTest(name, pruned=pruned), world() as w:
                versions = []
                for submitted in plans:
                    card = w.define()
                    run = claim(card)
                    w.draft(card, run, _reworded(submitted))
                    staged = store.retain_definition(card, run) if name == "another draft of its run" else ""
                    w.draft(card, run, submitted)
                    self.assertTrue(w.submit(card, run)["ok"])
                    versions.append(w.current().submission.version)
                assert host(lambda kb, conn, card=card: kb.edit_task(conn, card, result="reworded", summary="reworded"))
                result = w.current()
                self.assertEqual(result.submission.version, versions[-1], "its result text is no part of it")
                fresh = w.define()
                with contextlib.closing(sqlite3.connect(":memory:")) as backup:
                    host(lambda _, conn, backup=backup: conn.backup(backup))
                    metadata = edit(versions, staged)
                    assert host(lambda kb, conn, card=card, metadata=metadata: kb.edit_task(conn, card, result="defined", metadata=metadata))
                    if pruned:
                        prune()
                    self.assertEqual(store.definition_history(w.ws)[-1].submission, "evidence_ambiguous")
                    before, drafting = w.receipts(), claim(fresh)
                    w.draft(fresh, drafting, plan)
                    done = json.dumps(w.submit(fresh, drafting))
                    for part in ("evidence_ambiguous", "from a backup", "start a new Workstream"):
                        self.assertIn(part, done)
                    self.assertEqual(w.receipts(), before)
                    host(lambda _, conn, backup=backup: backup.backup(conn))
                run = claim(fresh)
                w.draft(fresh, run, plans[-1])
                self.assertTrue(w.submit(fresh, run)["ok"], "restored")
                self.assertEqual(w.current().submission.predecessor, versions[-1])
                assert host(lambda kb, conn, fresh=fresh: kb.edit_task(conn, fresh, result="defined", metadata={}))
                with self.refused("evidence_ambiguous", case="as the newest one"):
                    w.current()

    def test_with_stores_dropped_board_history_neither_hides_an_edit_nor_ends_an_untouched_plan(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            untouched = w.current()
            prune()
            self.assertEqual(w.current(), untouched)
            card = w.define()
            claim(card)
            finish(card)
            for _ in range(2):
                with self.refused("evidence_missing", case="it never submitted anything"):
                    w.current()
                prune()
            fresh = w.define()
            with restored():
                assert host(lambda kb, conn: kb.edit_task(conn, card, result="defined", metadata={"other": True}))
                before, drafting = w.receipts(), claim(fresh)
                w.draft(fresh, drafting, fmt._plan())
                for _ in range(2):
                    self.assertIn("evidence_ambiguous", json.dumps(w.submit(fresh, drafting)), "edited, it may have")
                    self.assertEqual(w.receipts(), before)
                    prune()
            run = claim(fresh)
            w.draft(fresh, run, fmt._plan())
            self.assertTrue(w.submit(fresh, run)["ok"])
            self.assertEqual(w.current().submission.predecessor, untouched.submission.version, "and is no obstacle")
            card = w.define()
            run = claim(card)
            w.draft(card, run, fmt._plan())
            self.assertIn("Move the text of result to summary", json.dumps(w.submit(card, run, result="defined")))
            staged = store.retain_definition(card, run)
            finish(card)
            with self.refused("evidence_missing", case="stored, and never named"):
                w.current()
            assert host(lambda kb, conn: kb.edit_task(conn, card, result="defined", metadata={sent.SUBMISSION_KEY: staged}))
            for _ in range(2):
                with self.refused("evidence_ambiguous", case="named by an edit"):
                    w.current()
                prune()

    def test_submission_history_after_edit(self) -> None:
        rekeyed = copy.deepcopy(fmt._plan())
        rekeyed["criteria"][0]["id"] = "renamed"
        # Of an untouched run: its receipt is then what cannot be proven.
        untouched = {"intact": "evidence_ambiguous", "malformed": "evidence_damaged",
                     **dict.fromkeys(("missing", "not private", "unreadable"), "evidence_missing")}

        with world() as w:
            first, _ = w.defined(fmt._plan())
            proven = w.current().submission
            self.assertIsNone(proven.predecessor, "a fresh chain")
            build = w.issue(BUILD)
            built = claim(build)
            roles.deliver_assignment(build, built)
            finish(build)
            roles.credit_assignment(build, built, BUILD)
            late, waiting = roles.prepare_assignment(w.ws, BUILD), w.issue(BUILD)
            served = claim(waiting)
            receipt = w.dir / "definition-receipts" / proven.version
            for name, pruned in ((name, pruned) for name in RECEIPT_FAULTS for pruned in (False, True)):
                with restored():
                    strip(first, pruned)
                    before = cards(), w.receipts()
                    uses: dict[str, Callable[[], Any]] = {
                        "current": w.current, "prepare": lambda: roles.prepare_assignment(w.ws, BUILD),
                        "create": lambda: w.card(late, BUILD), "deliver": lambda: roles.deliver_assignment(waiting, served),
                        "credit": lambda: roles.credit_assignment(build, built, BUILD)}
                    for use, call in uses.items():
                        with RECEIPT_FAULTS[name](receipt), self.refused("evidence_ambiguous", use=use, receipt=name, pruned=pruned):
                            call()
                    self.assertEqual((cards(), w.receipts()), before)
            roles.credit_assignment(build, built, BUILD)

            # The next Define: refused while the history is unknown, whatever its criteria are called.
            empty = w.define()
            claim(empty)
            finish(empty)
            fresh = w.define()
            for edited, name, pruned in ((edited, name, pruned) for edited in (first, empty) for name in RECEIPT_FAULTS for pruned in (False, True)):
                with self.subTest(edited="removed" if edited == first else "empty", receipt=name, pruned=pruned), restored():
                    strip(edited, pruned)
                    run, before = claim(fresh), w.receipts()
                    for plan in (rekeyed, fmt._plan()):
                        w.draft(fresh, run, plan)
                        with RECEIPT_FAULTS[name](receipt):
                            done = json.dumps(w.submit(fresh, run))
                            during = set(w.receipts())
                            status = host(lambda kb, conn: kb.get_task(conn, fresh).status)
                        self.assertIn("evidence_ambiguous" if edited == first else untouched[name], done)
                        for part in ("Restore its stored files and the board together from a backup", "start a new Workstream"):
                            self.assertIn(part, done)
                        self.assertEqual((status, during - set(before), w.receipts()), ("running", set(), before))
            # A Card completed again without a run loses the text that showed the edit, and then the events too.
            with restored():
                strip(empty)
                sql("UPDATE tasks SET status = 'ready' WHERE id = ?", empty)
                with mock.patch("time.time", return_value=time.time() + 5):
                    assert host(lambda kb, conn: kb.complete_task(conn, empty))
                self.assertIsNone(host(lambda kb, conn: kb.get_task(conn, empty).result))
                run = claim(fresh)
                w.draft(fresh, run, fmt._plan())
                for _ in range(2):
                    self.assertIn("evidence_ambiguous", json.dumps(w.submit(fresh, run)))
                    prune()

            # Restored, the empty run provably submitted nothing, also without its events: A is followed and its IDs hold.
            prune()
            run = claim(fresh)
            w.draft(fresh, run, rekeyed)
            self.assertIn("definition_lineage", json.dumps(w.submit(fresh, run)))
            w.draft(fresh, run, fmt._plan())
            self.assertTrue(w.submit(fresh, run)["ok"])
            self.assertEqual(w.current().submission.predecessor, proven.version)
            with self.refused("evidence_stale", case="the old assignment"):
                roles.credit_assignment(build, built, BUILD)

    def test_mode_at_issuance(self) -> None:
        def restate(card: str, mode: str, labels: tuple[str, ...] = ("Workstream Mode", "Mode")) -> None:
            body = host(lambda kb, conn: kb.get_task(conn, card).body)
            for label in labels:
                self.assertEqual(body.count(f"\n- {label}: `"), 1)
                body = re.sub(rf"\n- {label}: `\w+`", f"\n- {label}: `{mode}`", body)
            assert host(lambda kb, conn: kb.edit_task(conn, card, body=body))

        def amend(w: World) -> str:
            """A real amendment of a Unit whose one check found a wrong scenario."""
            from factonio.orchestrator.retry_limit import spawn_amendment
            from tests import test_findings_ledger as ledger, test_retry_limit as limit

            (w.dir / "spec.md").write_text(limit.SPEC, encoding="utf-8")
            with mock.patch.object(ledger, "WS", w.ws):
                limit._open_non_code("save", build=True)
            return str(spawn_amendment(REPO, w.ws, "save", "scenario_fix", "Correct it.")["task_id"])

        def issuance(w: World, card: str) -> dict[str, Any]:
            [row] = [row for row in store.observe(w.ws).facts.rows if row.get("card_id") == card]
            return dict(row)

        def blocked(w: World, card: str) -> None:
            run, before = claim(card), w.receipts()
            w.draft(card, run, fmt._plan())
            self.assertIn("evidence_missing", json.dumps(w.submit(card, run)))
            self.assertEqual((host(lambda kb, conn: kb.get_task(conn, card).status), w.receipts()), ("running", before))
            with self.assertRaises(typed.DefinitionRefused):
                w.current()

        both = ("Workstream Mode", "Mode")
        with world() as w:
            card = w.define()
            for mode, labels in (*((mode, both) for mode in ("bug", "refactor", "perf")), ("bug", both[:1]), ("bug", both[1:])):
                with self.subTest(mode=mode, labels=labels), restored():
                    restate(card, mode, labels)
                    blocked(w, card)
            run = claim(card)
            w.draft(card, run, fmt._plan())
            self.assertTrue(w.submit(card, run)["ok"], "as it was issued")
            first = w.current().submission
            self.assertEqual((first.origin.mode, first.origin.issuance), ("feature", issuance(w, card)["id"]))
            with restored():
                restate(card, "bug")
                with self.refused("evidence_ambiguous", case="restated after it completed"):
                    w.current()
                self.assertEqual([past.submission for past in store.definition_history(w.ws)], ["evidence_ambiguous"])
            later = w.defined(fmt._plan(), mode="bug")[0]
            self.assertEqual((w.current().submission.origin.card_id, w.current().submission.origin.mode), (later, "bug"))
            self.assertEqual([past.submission for past in store.definition_history(w.ws)], [first, w.current().submission])
        for mode, other in (("feature", "bug"), ("bug", "feature")):
            with self.subTest(amended=mode), world() as w:
                w.defined(fmt._plan(), mode=mode)
                first = w.current().submission
                card = amend(w)
                row = issuance(w, card)
                self.assertEqual((row["decision"], "mode" in row["evidence"]), ("spawn_amendment", False))
                with restored():
                    restate(card, other)
                    blocked(w, card)
                run = claim(card)
                w.draft(card, run, fmt._plan())
                self.assertTrue(w.submit(card, run)["ok"])
                amended = w.current().submission
                self.assertEqual((amended.origin.mode, amended.origin.issuance, amended.predecessor), (mode, row["id"], first.version))
                w.define(mode=other)
                self.assertEqual([past.submission for past in store.definition_history(w.ws)], [first, amended], "a later start changes neither")
                with self.refused("evidence_unavailable", case="and is the current producer"):
                    w.current()
                restate(card, other)
                self.assertEqual([past.submission for past in store.definition_history(w.ws)], [first, "evidence_ambiguous"],
                                 "nor can it prove what the amendment says now")

    def test_with_stores_an_unread_arena_is_open_and_a_design_judge_delivers_no_plan(self) -> None:
        from factonio.arena.arena import spawn_arena

        with world() as w:
            w.defined(fmt._plan())
            result = w.current()

            def arena(target: str, **judge: Any) -> dict[str, Any]:
                return dict(spawn_arena(REPO, w.ws, "Compare.", target=target, session_id="s", judge_model="google/gemini-2.5-pro",
                                        candidate_models=["openai/gpt-5", "anthropic/claude-opus-4"], **judge))
            design = arena("design")
            for how in HIDDEN:
                with hidden(design["judge_task_id"], how):
                    self.assertEqual(w.current(), result)
            candidates = arena("define", auto_judge=False)["candidate_task_ids"]
            with self.refused("evidence_unavailable", case="it waits for its judge"):
                w.current()
            for card in candidates:
                assert host(lambda kb, conn, card=card: kb.assign_task(conn, card, "someone-else"))
            with self.refused("evidence_missing"):
                w.current()
            w.defined(fmt._plan())
            self.assertEqual(w.current().submission.predecessor, result.submission.version, "a later Define replaces it")

    def test_with_stores_no_failed_or_unchecked_attempt_counts_or_revives_an_older_one(self) -> None:
        with world() as w:
            card = w.define()
            failed = claim(card)
            w.draft(card, failed, fmt._plan())
            staged = store.retain_definition(card, failed)
            self.assertEqual(store.retain_definition(card, failed), staged, "the same draft again is the same submission")
            before = w.receipts()
            self.assertEqual(set(before), {staged})
            sql("UPDATE task_runs SET metadata = ? WHERE id = ?", json.dumps({"definition_submission": staged}), failed)
            crash(card)
            with self.refused("evidence_foreign", case="the run is over"):
                store.retain_definition(card, failed)
            run = claim(card)
            with self.refused("evidence_missing", case="each run drafts for itself"):
                store.retain_definition(card, run)
            finish(card, definition_submission=staged)
            with self.refused("evidence_foreign", case="the failed run's submission"):
                w.current()
            self.assertEqual(w.receipts(), before)
            w.defined(fmt._plan())
            self.assertIsNone(w.current().submission.predecessor, "a failed run's submission is no predecessor either")
            card = w.define()
            claim(card)
            finish(card)
            with self.refused("evidence_missing", case="the hook was skipped"):
                w.current()

    def test_with_stores_an_unproven_or_ambiguous_origin_proves_nothing(self) -> None:
        from factonio import trail

        with world() as w:
            card, _ = w.defined(fmt._plan())
            w.current()
            host(lambda _, conn: conn.execute("UPDATE tasks SET tenant = tenant"))
            trail.record_transition("start_workstream", workstream=w.ws, repo_slug="acme-svc", phase="define", card_id=card,
                                    why="again", result="spawned")
            with self.refused("evidence_ambiguous"):
                w.current()
            made = w.define()
            sql("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at) SELECT 't_hand', title, body, "
                "assignee, status, tenant, skills, created_at + 1 FROM tasks WHERE id = ?", made)
            run = claim("t_hand")
            w.draft("t_hand", run, fmt._plan())
            with self.refused("evidence_ambiguous", case="a Card nobody issued"):
                store.retain_definition("t_hand", run)
            self.assertFalse(w.submit("t_hand", run).get("ok"))

    def test_with_stores_what_is_lost_or_altered_on_disk_is_refused_until_it_is_back(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            result = w.current()
            receipt = w.dir / "definition-receipts" / result.submission.version
            other = sent.encode_submission(replace(result.submission, origin=replace(result.submission.origin, run_id=99)))
            for data, reason in ((None, "evidence_missing"), (b"", "evidence_damaged"), (other, "evidence_damaged")):
                with replaced(receipt, data), self.refused(reason, file="receipt"):
                    w.current()
            for file in sorted((w.dir / "definition-versions").iterdir()):
                for data, reason in ((None, "evidence_missing"), (b"other", "evidence_damaged")):
                    with replaced(file, data):
                        with self.refused(reason, file=file.name):
                            w.current()
                        self.assertEqual([(p.submission, p.documents) for p in store.definition_history(w.ws)],
                                         [(result.submission, reason)])
            for loosen in (lambda: receipt.chmod(0o444), lambda: os.link(receipt, w.dir / "alias")):
                loosen()
                with self.refused("evidence_missing", case="no longer private"):
                    w.current()
                receipt.chmod(0o400)
                (w.dir / "alias").unlink(missing_ok=True)
            receipt.rename(w.dir / "moved")
            receipt.symlink_to(w.dir / "moved")
            with self.refused("evidence_missing", case="a link"):
                w.current()
            receipt.unlink()
            (w.dir / "moved").rename(receipt)
            self.assertEqual(w.current(), result)

    def test_with_stores_a_conflicting_or_unacceptable_draft_is_refused_and_replaces_nothing(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            card = w.define()
            run = claim(card)
            folder = w.draft(card, run, fmt._plan())
            version = store.retain_definition(card, run)
            receipt = w.dir / "definition-receipts" / version
            with replaced(receipt, b"someone else's"):
                with self.refused("evidence_conflict"):
                    store.retain_definition(card, run)
                self.assertEqual(receipt.read_bytes(), b"someone else's")
            before = w.receipts()
            rekeyed = fmt._plan()
            rekeyed["criteria"][0]["id"] = "renamed"
            w.draft(card, run, rekeyed)
            with self.refused("definition_lineage"):
                store.retain_definition(card, run)
            (w.dir / "holdout").mkdir(exist_ok=True)
            (w.dir / "holdout" / "pair-start.md").write_text("private")
            named = fmt._plan()
            named["approach"] = "See pair-start.md."
            w.draft(card, run, named)
            with self.refused("definition_references_private_material"):
                store.retain_definition(card, run)
            w.draft(card, run, fmt._plan())
            for name, edit in (("spec.md", lambda p: p.write_text(p.read_text() + "\n")), ("acceptance.md", lambda p: p.unlink()),
                               ("definition.json", lambda p: (p.rename(folder / "real"), p.symlink_to(folder / "real")))):
                w.draft(card, run, fmt._plan())
                edit(folder / name)
                with self.refused("view_differs" if name == "spec.md" else "evidence_missing", name=name):
                    store.retain_definition(card, run)
                self.assertIn("BLOCKED", json.dumps(w.submit(card, run)))
                (folder / name).unlink(missing_ok=True)
            self.assertEqual(w.receipts(), before)
            w.draft(card, run, fmt._plan())
            self.assertTrue(w.submit(card, run)["ok"])
            self.assertEqual(w.current().submission.version, version)

    def test_with_stores_a_draft_counts_only_when_its_three_files_were_there_together(self) -> None:
        plan_a, plan_b = fmt._plan(), _reworded(fmt._plan())
        a, b = ({"definition.json": d.source, "spec.md": d.specification, "acceptance.md": d.acceptance}
                for d in map(_documents, (plan_a, plan_b)))
        source, spec, acceptance = a
        # What the draft holds first, then what a writer leaves right after the first read of each named file. Every read
        # returns a file of A, but A's three files are never there together.
        swap, back = [{spec: b[spec]}, {acceptance: a[acceptance]}], [{acceptance: b[acceptance]}, {spec: a[spec]}]
        schedules: dict[str, tuple[dict[str, bytes], dict[str, list[list[dict[str, bytes]]]]]] = {
            "source, then views": ({source: a[source], spec: b[spec], acceptance: b[acceptance]},
                                   {source: [[{source: b[source]}, {spec: a[spec], acceptance: a[acceptance]}]]}),
            "spec, then acceptance": ({**a, acceptance: b[acceptance]}, {spec: [swap]}),
            "to and fro at every read": ({**a, acceptance: b[acceptance]}, {spec: [swap, swap], acceptance: [back]})}
        for name, in_place, timeless in (*((name, in_place, False) for name in schedules for in_place in (False, True)),
                                         *((name, True, True) for name in list(schedules)[:2])):
            start, writes = schedules[name]
            with self.subTest(name, in_place=in_place, timeless=timeless), world() as w:
                w.defined(plan_a)
                before, credited = w.receipts(), w.current()
                card = w.define()
                run = claim(card)
                folder, real = store.draft_directory(card, run), store.confined_document
                pending = {file: list(turns) for file, turns in writes.items()}

                def put(files: dict[str, bytes], folder: Path = folder, in_place: bool = in_place) -> None:
                    for file, data in files.items():
                        (folder / file if in_place else folder / "new").write_bytes(data)
                        if not in_place:
                            (folder / "new").replace(folder / file)

                def racing(root: Path, path: Path, real: Any = real, pending: Any = pending, put: Any = put) -> Any:
                    found = real(root, path)
                    for files in pending[path.name].pop(0) if pending.get(path.name) else ():
                        put(files)
                    return found
                put(start)
                # ``timeless``: a clock too coarse to show the edits, so only the bytes can.
                unseen = mock.patch.object(store, "_identity", return_value=(1,)) if timeless else contextlib.nullcontext()
                with mock.patch.object(store, "confined_document", side_effect=racing), unseen:
                    self.assertIn("evidence_unavailable", json.dumps(w.submit(card, run)))
                self.assertEqual((any(pending.values()), w.receipts()), (False, before))
                with self.refused("evidence_unavailable", case="the run is still open"):
                    w.current()
                put(a)
                self.assertTrue(w.submit(card, run)["ok"], "the same draft, left alone")
                self.assertEqual(w.current().submission.predecessor, credited.submission.version)

    def test_with_stores_a_copy_of_the_board_is_another_board(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            build = w.issue(BUILD)
            run = claim(build)
            issued = w.home / "issued.db"
            with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
                conn.execute("VACUUM INTO ?", (str(issued),))
            roles.verify_assignment(build, BUILD)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(issued)}), self.refused("evidence_foreign", case="deliver"):
                roles.deliver_assignment(build, run)
            roles.deliver_assignment(build, run)
            card = w.define()
            drafting = claim(card)
            w.draft(card, drafting, fmt._plan())
            copied = w.home / "copy.db"
            with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
                conn.execute("VACUUM INTO ?", (str(copied),))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(copied)}), self.refused("evidence_foreign", case="submit"):
                store.retain_definition(card, drafting)

    def test_with_stores_a_result_that_changes_while_it_is_read_is_refused(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            real, read = store.open_result, []

            def racing(*args: Any) -> Any:
                read.append(w.define())
                return real(*args)
            with mock.patch.object(store, "open_result", side_effect=racing), self.refused("evidence_unavailable"):
                w.current()
            self.assertEqual(len(read), 1)


BUILD_ON = Subject("acme/svc:feat", "direct", BASE, None, None, frozenset())
BUILD = Request(Role.BUILD, UnitDelivery("save"), BUILD_ON)
REVIEWED = Subject("acme/svc#7", "direct", BASE, HEAD, "r_1", frozenset({"t_b"}))
CODE, BEHAVIOR = (Request(role, UnitDelivery("save"), REVIEWED) for role in (Role.CODE, Role.BEHAVIOR))
COMBINED = Request(Role.BEHAVIOR, CombinedDelivery(frozenset({"load", "help"})), REVIEWED)
AUTO = Admission("auto", None, None)


def _terms(request: Request = BEHAVIOR, plan: Optional[Plan] = None, admission: Admission = AUTO, issue: str = "i") -> given.Terms:
    return given.issue_terms(_result(plan), admission, request, issue)


def _facts(assignment: given.Assignment, **other: Any) -> given.CardFacts:
    terms, request = assignment.terms, assignment.terms.request
    unit = request.delivery.unit if isinstance(request.delivery, UnitDelivery) else None
    facts = given.CardFacts(BOARD, assignment.card_id, "ws", REPO, request.role.value, unit, request.subject.head,
                            request.subject.parents, terms.id)
    return replace(facts, **other)


def served(w: World, request: Request, replay: bool) -> tuple[str, int, dict[str, bytes]]:
    """A running Card of ``request``, which already received its document for a ``replay``, its run and the receipts then."""
    card = w.issue(request)
    run = claim(card)
    if replay:
        roles.deliver_assignment(card, run)
    return card, run, w.receipts()


def deliver_during(card: str, run: int, change: Callable[[], contextlib.AbstractContextManager[Any]]) -> None:
    """A delivery with ``change`` in force from after its first check until it returns."""
    real = roles.write_receipt

    def racing(*args: Any) -> None:
        with change():
            real(*args)
    with mock.patch.object(roles, "write_receipt", side_effect=racing):
        roles.deliver_assignment(card, run)


def failing_once(module: Any, name: str, nth: int) -> Any:
    """The ``nth`` call of ``module.name`` fails: a system call with an error, a read of a receipt with nothing."""
    real, calls = getattr(module, name), []

    def call(*args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        if len(calls) != nth:
            return real(*args, **kwargs)
        if module is os:
            raise OSError(5, "Input/output error")
        return None
    return mock.patch.object(module, name, side_effect=call)


class TestRoleBinding(_Evidence):
    def received(self, card: str, run: int) -> bool:
        try:
            return bool(roles.deliver_assignment(card, run))
        except typed.DefinitionRefused:
            return False

    def credited(self, card: str, run: int, request: Request) -> bool:
        try:
            return bool(roles.credit_assignment(card, run, request))
        except typed.DefinitionRefused as exc:
            self.assertEqual(str(exc).partition(":")[0], "evidence_missing")
            return False

    def test_each_role_gets_its_criteria_and_exactly_its_document(self) -> None:
        result = _result()
        spec = result.documents.specification
        for request, criteria in ((BUILD, {"pair", "saves", "quiet", "ci"}), (CODE, {"pair", "saves", "quiet", "ci"}),
                                  (BEHAVIOR, {"pair", "saves", "quiet", "ci"}), (COMBINED, {"pair", "helps", "quiet", "ci"})):
            with self.subTest(request=request):
                terms, view = _terms(request), given.role_view(result.definition, request.role, request.delivery)
                self.assertEqual((set(terms.criteria), len(terms.criteria)), (criteria, 4))
                self.assertEqual(terms.view_sha256, hashlib.sha256(view.encode()).hexdigest())
                self.assertEqual(view.encode() == spec, request.role is not Role.BEHAVIOR)
                if request.role is Role.BEHAVIOR:
                    self.assertEqual({c for c in ("pair", "saves", "helps", "quiet", "ci") if f"### `{c}`" in view}, criteria)
                    self.assertNotIn("Task DAG", view)
        for delivery in (UnitDelivery("none"), CombinedDelivery(frozenset()), CombinedDelivery(frozenset({"save", "none"}))):
            with self.refused("unit_unknown", delivery=delivery):
                _terms(replace(BEHAVIOR, delivery=delivery))

    def test_checked_assignments_cannot_be_changed(self) -> None:
        self.assertEqual(_frozen(given), dict.fromkeys(("UnitDelivery", "CombinedDelivery", "Admission", "Subject", "Request", "Terms",
                                                        "Assignment", "Consumption", "CardFacts"), True))

    def test_every_binding_is_part_of_the_assignment(self) -> None:
        base = _terms()
        subjects = [replace(BEHAVIOR, subject=replace(REVIEWED, **other)) for other in (
            {"target": "x"}, {"stage": "unit"}, {"base": HEAD}, {"head": BASE}, {"round": "r_2"}, {"parents": frozenset({"t_c"})},
            {"parents": frozenset({"t_b", "t_c"})})]
        others = [*map(_terms, (CODE, COMBINED, replace(BEHAVIOR, delivery=CombinedDelivery(frozenset({"save"}))), *subjects)),
                  _terms(issue="j"), _terms(admission=Admission("ask", "d_1", "p")), _terms(admission=Admission("ask", "d_2", "p")),
                  _terms(admission=Admission("ask", "d_1", "q")), _terms(BUILD), _terms(replace(BUILD, subject=REVIEWED)),
                  given.issue_terms(_result(run_id=2), AUTO, BEHAVIOR, "i")]
        self.assertEqual(len({t.id for t in (base, *others)}), len(others) + 1)
        for terms in (base, *others):
            made = given.Assignment(terms, "t_1")
            self.assertEqual(given.decode_assignment(given.encode_assignment(made), terms.id), made)
            self.assertNotEqual(made.id, given.Assignment(terms, "t_2").id)

    def test_what_is_not_fully_known_is_never_issued(self) -> None:
        for other in ({"target": ""}, {"stage": ""}, {"base": ""}, {"head": None}, {"head": ""}, {"round": None}, {"round": " "},
                      {"parents": frozenset()}, {"parents": frozenset({""})}):
            with self.refused("evidence_missing", other=other):
                _terms(replace(BEHAVIOR, subject=replace(REVIEWED, **other)))
        with self.refused("evidence_missing", case="a Build's head may be absent, not blank"):
            _terms(replace(BUILD, subject=replace(BUILD_ON, head="")))
        for admission in (Admission("ask", None, None), Admission("ask", "d_1", None), Admission("ask", None, "p"),
                          Admission("auto", "d_1", None), Admission("auto", None, "p"), Admission("", "d_1", "p")):
            with self.refused("evidence_missing", admission=admission):
                _terms(admission=admission)
        with self.refused("evidence_missing", case="no issue"):
            _terms(issue="")

    def test_a_stored_assignment_of_any_other_shape_is_refused(self) -> None:
        made = given.Assignment(_terms(), "t_1")
        raw = given.encode_assignment(made)
        edits: dict[str, Callable[[Plan], Any]] = {
            "no terms": lambda v: v.pop("terms"), "no card": lambda v: v.pop("card_id"), "card": lambda v: v.update(card_id=""),
            "extra": lambda v: v.update(more=1), "extra term": lambda v: v["terms"].update(more=1),
            "role": lambda v: v["terms"]["request"].update(role="owner"), "no role": lambda v: v["terms"]["request"].pop("role"),
            "both deliveries": lambda v: v["terms"]["request"]["delivery"].update(combined=["save"]),
            "no delivery": lambda v: v["terms"]["request"].update(delivery={}),
            "repeated criterion": lambda v: v["terms"]["criteria"].append("pair"),
            "repeated parent": lambda v: v["terms"]["request"]["subject"].update(parents=["t_b", "t_b"]),
            "subject": lambda v: v["terms"]["request"]["subject"].pop("round"), "version": lambda v: v["terms"].update(version="e" * 64),
            "terms list": lambda v: v.update(terms=[]), "admission": lambda v: v["terms"].update(admission=None)}
        for name, edit in edits.items():
            value = json.loads(raw)
            edit(value)
            with self.refused("evidence_damaged", name=name):
                given.decode_assignment(json.dumps(value, sort_keys=True, separators=(",", ":")).encode(), made.terms.id)
        with self.refused("evidence_missing"):
            given.decode_assignment(None, made.terms.id)
        for header, found in ((given.stamp_line(made.terms), made.terms.id), ("", None), (given.stamp_line(made.terms) * 2, None),
                              (given.stamp_line(made.terms).replace("`\n", "\n"), None), ("> " + given.stamp_line(made.terms), None),
                              ("- Definition assignment: `x`\n", None)):
            self.assertEqual(given.stamped_terms(f"## Card\n{header}- Unit: `save`\n"), found, header)

    def test_an_assignment_fits_only_its_own_card_request_plan_and_run(self) -> None:
        made = given.Assignment(_terms(), "t_1")
        given.check_card(made, _facts(made))
        given.check_card(made, _facts(made, parents=frozenset({"t_b", "t_hold"})))
        build = given.Assignment(_terms(BUILD), "t_1")
        given.check_card(build, _facts(build))
        combined = given.Assignment(_terms(COMBINED), "t_1")
        given.check_card(combined, _facts(combined))
        for other in ({"board": "1" * 64}, {"card_id": "t_2"}, {"workstream": "x"}, {"repository": "acme/x"}, {"phase": "verify-code"},
                      {"unit": "load"}, {"unit": None}, {"head": BASE}, {"head": None}, {"parents": frozenset()}, {"terms_id": None}):
            with self.refused("evidence_foreign", other=other):
                given.check_card(made, _facts(made, **other))
        with self.refused("evidence_foreign", case="combined is not a Unit"):
            given.check_card(combined, _facts(combined, unit="load"))
        given.check_request(made, BEHAVIOR)
        for request in (CODE, COMBINED, replace(BEHAVIOR, delivery=UnitDelivery("load")),
                        replace(BEHAVIOR, subject=replace(REVIEWED, head=BASE))):
            with self.refused("evidence_foreign", request=request):
                given.check_request(made, request)
        given.check_current(made, _result())
        with self.refused("evidence_stale"):
            given.check_current(made, _result(run_id=2))
        forged = given.Assignment(replace(made.terms, criteria=("pair",)), "t_1")
        with self.refused("evidence_damaged", case="fewer criteria than the plan assigns"):
            given.check_current(forged, _result())
        receipt = given.consumption(made, 4)
        given.check_consumption(receipt, made, 4)
        for raw, run, reason in ((receipt, 5, "evidence_foreign"), (None, 4, "evidence_missing"), (b"{}", 4, "evidence_damaged"),
                                 (given.consumption(given.Assignment(made.terms, "t_2"), 4), 4, "evidence_foreign")):
            with self.refused(reason, run=run):
                given.check_consumption(raw, made, run)
        given.check_finished("done", [(3, "crashed"), (4, "completed")], 4)
        given.check_finished("archived", [(4, "completed")], 4)
        for status, runs, run in (("running", [(4, "completed")], 4), ("done", [(4, "completed"), (5, None)], 4), ("done", [], 4),
                                  ("done", [(4, "crashed")], 4), ("done", [(3, "completed"), (4, "completed")], 3)):
            with self.refused("evidence_foreign", status=status, runs=runs):
                given.check_finished(status, runs, run)

    def test_fresh_reviews_follow_the_declared_owner_and_never_the_words(self) -> None:
        # Producer facts are equal here, so only the content differs.
        owned = {"save": {"pair", "saves", "quiet", "ci"}, "load": {"pair", "quiet", "ci"}, "help": {"helps", "quiet", "ci"}}
        moved = {**owned, "save": {"pair", "quiet", "ci"}, "help": {"helps", "saves", "quiet", "ci"}}
        plan = fmt._plan()
        scopeless = [[(c["id"], c["outcome"], c["kind"]) for c in p["criteria"]] for p in (plan, _reassigned(plan))]
        self.assertEqual(scopeless[0], scopeless[1], "the same criteria in the same words: only an owner moved")
        for name, variant, expected in (("unchanged", plan, owned), ("wording", _reworded(plan), owned), ("owner", _reassigned(plan), moved)):
            for unit, criteria in expected.items():
                with self.subTest(name, unit=unit):
                    request = replace(BEHAVIOR, delivery=UnitDelivery(unit))
                    fresh, old = _terms(request, variant), given.Assignment(_terms(request, plan), "t_1")
                    self.assertEqual(set(fresh.criteria), criteria)
                    if name == "unchanged":
                        given.check_current(old, _result(variant))
                        continue
                    self.assertEqual(fresh.view_sha256 == old.terms.view_sha256, name == "owner" and unit == "load",
                                     "an unaffected reader's text is equal")
                    with self.assertRaises(sent.EvidenceRefused) as caught:
                        given.check_current(old, _result(variant))
                    self.assertEqual(caught.exception.reason, "evidence_stale", "also when the text is equal")

    def test_with_stores_each_role_receives_and_completes_its_own_assignment(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            result = w.current()
            build = w.issue(BUILD)
            with self.refused("evidence_foreign", case="not running"):
                roles.deliver_assignment(build, 1)
            run = claim(build)
            with self.refused("evidence_foreign", case="another run"):
                roles.deliver_assignment(build, run + 1)
            made, view = roles.deliver_assignment(build, run)
            self.assertEqual((view, made.terms.version, set(made.terms.criteria)),
                             (result.documents.specification, result.submission.version, {"pair", "saves", "quiet", "ci"}))
            with self.refused("evidence_foreign", case="not completed"):
                roles.credit_assignment(build, run, BUILD)
            finish(build)
            self.assertEqual(roles.credit_assignment(build, run, BUILD), made)
            subject = replace(REVIEWED, parents=frozenset({build}))
            requests = [replace(request, subject=subject) for request in (CODE, BEHAVIOR, COMBINED)]
            cards = [w.issue(request) for request in requests]
            twin = w.issue(requests[1])
            self.assertEqual(len({roles.verify_assignment(card, r).id for card, r in zip([*cards, twin], [*requests, requests[1]], strict=True)}), 4)
            for card, request, shown in zip(cards, requests, ({"Task DAG"}, {"### `saves`"}, {"### `helps`"}), strict=True):
                with self.subTest(request=request):
                    run = claim(card)
                    made, view = roles.deliver_assignment(card, run)
                    text = view.decode()
                    self.assertEqual({part for part in ("Task DAG", "### `saves`", "### `helps`") if part in text} & shown, shown)
                    self.assertEqual("Task DAG" in text, request.role is Role.CODE)
                    finish(card)
                    self.assertEqual(roles.credit_assignment(card, run, request), made)
                    for other in (r for r in requests if r != request):
                        with self.refused("evidence_foreign"):
                            roles.credit_assignment(card, run, other)
                    self.assertEqual(_read_again(
                        "from factonio.orchestrator.definition_assignments import assignment_history as h\n"
                        f"found = h({card!r}); print(found.assignment.id, found.received)"), f"{made.id} {{{run}: None}}")

    def test_with_stores_only_the_run_that_received_the_bytes_and_completed_is_credited(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            card = w.issue(BUILD)
            first = claim(card)
            made, _ = roles.deliver_assignment(card, first)
            crash(card)
            second = claim(card)
            finish(card)
            for run, reason in ((first, "evidence_foreign"), (second, "evidence_missing")):
                with self.refused(reason, run=run):
                    roles.credit_assignment(card, run, BUILD)
            folder = w.dir / "definition-receipts"
            (folder / f"{made.id}.{second}").write_bytes((folder / f"{made.id}.{first}").read_bytes())
            (folder / f"{made.id}.{second}").chmod(0o400)
            with self.refused("evidence_foreign", case="a copied receipt"):
                roles.credit_assignment(card, second, BUILD)
            self.assertEqual(roles.assignment_history(card).received, {first: None, second: "evidence_foreign"})

    def test_with_stores_a_replay_keeps_the_first_receipt_and_a_conflict_replaces_nothing(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            card = w.issue(BUILD)
            run = claim(card)
            with ThreadPoolExecutor(4) as pool:
                found = list(pool.map(lambda _: roles.deliver_assignment(card, run), range(8)))
            self.assertEqual(len({(made.id, view) for made, view in found}), 1)
            name = f"{found[0][0].id}.{run}"
            path = w.dir / "definition-receipts" / name
            kept = path.stat()
            roles.deliver_assignment(card, run)
            self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (kept.st_ino, kept.st_mtime_ns))
            with replaced(path, b"other"):
                with self.refused("evidence_conflict"):
                    roles.deliver_assignment(card, run)
                self.assertEqual(path.read_bytes(), b"other")
            view = store.version_file(w.ws, found[0][0].terms.view_sha256)
            for data, reason in ((None, "evidence_missing"), (b"other", "evidence_damaged")):
                with replaced(view, data), self.refused(reason, file="view"):
                    roles.deliver_assignment(card, run)
            terms = w.dir / "definition-receipts" / found[0][0].terms.id
            for data, reason in ((None, "evidence_missing"), (b"other", "evidence_damaged")):
                with replaced(terms, data), self.refused(reason, file="assignment"):
                    roles.deliver_assignment(card, run)
            roles.deliver_assignment(card, run)

    def test_with_stores_a_damaged_public_view_is_never_issued_delivered_or_credited(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            submitted = w.current().documents
            for request in w.checks()[1:]:
                prepared = roles.prepare_assignment(w.ws, request)
                view, whole = prepared.view, prepared.view.read_bytes()
                self.assertNotIn(whole, (submitted.specification, submitted.acceptance), "a file only this scope reads")
                before = cards(), w.receipts()
                with replaced(view, whole + b"\n"), self.refused("evidence_damaged", use="create", request=request):
                    w.card(prepared, request)
                self.assertEqual((cards(), w.receipts()), before)
                card, other = w.card(prepared, request), w.issue(request)
                run, unserved = claim(card), claim(other)
                before = cards(), w.receipts()
                with replaced(view, whole + b"\n"):
                    with self.refused("evidence_damaged", use="verify", request=request):
                        roles.verify_assignment(card, request)
                    with self.refused("evidence_damaged", use="deliver", request=request):
                        roles.deliver_assignment(other, unserved)
                self.assertEqual((cards(), w.receipts()), before)
                finish(other)
                with self.refused("evidence_missing", use="credit after a refused delivery", request=request):
                    roles.credit_assignment(other, unserved, request)
                made, real, reads = roles.verify_assignment(card, request), store.read_private, []

                def once(root: Path, path: Path, limit: int, view: Path = view, whole: bytes = whole, real: Any = real,
                         reads: list[bytes] = reads) -> bytes:
                    found = bytes(real(root, path, limit))
                    if path == view:
                        reads.append(found)
                        path.chmod(0o600)
                        path.write_bytes(whole + b"\n")
                    return found
                with replaced(view, whole), mock.patch.object(store, "read_private", side_effect=once):
                    self.assertEqual(roles.deliver_assignment(card, run), (made, whole), "the bytes that were checked")
                self.assertEqual(reads, [whole])
                with replaced(view, whole + b"\n"), self.refused("evidence_damaged", use="replay", request=request):
                    roles.deliver_assignment(card, run)
                self.assertEqual(roles.deliver_assignment(card, run), (made, whole), "restored")
                finish(card)
                with replaced(view, whole + b"\n"), self.refused("evidence_damaged", use="credit", request=request):
                    roles.credit_assignment(card, run, request)
                self.assertEqual(roles.credit_assignment(card, run, request), made)

    def test_with_stores_a_run_that_ends_before_its_receipt_is_written_never_earns_one(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            for request in (BUILD, *w.checks()):
                for late in (False, True):
                    with self.subTest(request=request, late=late):
                        card = w.issue(request)
                        run, before, real = claim(card), w.receipts(), roles.write_receipt

                        def racing(*args: Any, card: str = card, real: Any = real) -> None:
                            finish(card)
                            real(*args)
                        if not late:
                            finish(card)
                        with mock.patch.object(roles, "write_receipt", side_effect=racing) as wrote, \
                                self.refused("evidence_foreign", use="deliver"):
                            roles.deliver_assignment(card, run)
                        self.assertEqual((wrote.call_count, w.receipts()), (int(late), before))
                        with self.refused("evidence_missing", use="credit"):
                            roles.credit_assignment(card, run, request)
                        self.assertEqual(_read_again("from factonio.orchestrator.definition_assignments import assignment_history as h\n"
                                                     f"print(h({card!r}).received)"), f"{{{run}: 'evidence_missing'}}")
            card = w.issue(BUILD)
            first, real, again = claim(card), roles.write_receipt, []

            def restarted(*args: Any) -> None:
                crash(card)
                again.append(claim(card))
                real(*args)
            before = w.receipts()
            with mock.patch.object(roles, "write_receipt", side_effect=restarted), self.refused("evidence_foreign", use="next run"):
                roles.deliver_assignment(card, first)
            self.assertEqual(w.receipts(), before)
            made, _ = roles.deliver_assignment(card, again[0])
            finish(card)
            self.assertEqual(roles.credit_assignment(card, again[0], BUILD), made)
            self.assertEqual(roles.assignment_history(card).received, {first: "evidence_missing", again[0]: None})

    def test_with_stores_a_plan_unread_before_the_receipt_is_written_is_not_delivered(self) -> None:
        with world() as w:
            define, _ = w.defined(fmt._plan())
            for request in (BUILD, *w.checks()):
                for how, replay in ((how, replay) for how in HIDDEN for replay in (False, True)):
                    card, run, before = served(w, request, replay)
                    with self.refused("evidence_missing", request=request, how=how, replay=replay):
                        deliver_during(card, run, lambda how=how: hidden(define, how))
                    with self.subTest(request=request, how=how, replay=replay):
                        self.assertEqual(w.receipts(), before)
                        finish(card)
                        self.assertEqual(self.credited(card, run, request), replay)
                other = w.card(None, BUILD)
                claim(other)
                card, run, _ = served(w, request, False)
                deliver_during(card, run, lambda other=other: contextlib.nullcontext((finish(other), w.card(None, BUILD))))
                finish(card)
                self.assertTrue(self.credited(card, run, request), "other work changes nothing")

    def test_with_stores_an_assignment_replaced_before_the_receipt_is_written_is_not_delivered(self) -> None:
        def restamped(w: World, card: str) -> None:
            """The Card names another assignment that was issued to it too."""
            terms = roles.verify_assignment(card, BUILD).terms
            other = replace(terms, issue="other")
            store.write_receipt(w.ws, other.id, given.encode_assignment(given.Assignment(other, card)))
            sql("UPDATE tasks SET body = replace(body, ?, ?) WHERE id = ?", terms.id, other.id, card)
        changes: dict[str, tuple[str, Callable[[World, str], Any]]] = {
            "a Define starts": ("evidence_unavailable", lambda w, _: w.define()),
            "a Define delivers equal bytes": ("evidence_stale", lambda w, _: w.defined(fmt._plan())),
            "another assignment": ("evidence_stale", restamped),
            "the plan's completion is edited": ("evidence_ambiguous", lambda w, _: host(lambda kb, conn: kb.edit_task(
                conn, w.current().submission.origin.card_id, result="defined", metadata={})))}
        for (name, (reason, change)), replay in ((case, replay) for case in changes.items() for replay in (False, True)):
            with world() as w:
                w.defined(fmt._plan())
                card, run, before = served(w, BUILD, replay)
                with self.refused(reason, name=name, replay=replay):
                    deliver_during(card, run, lambda w=w, card=card, change=change: contextlib.nullcontext(change(w, card)))
                with self.subTest(name, replay=replay):
                    received = [{key: data for key, data in found.items() if "." in key} for found in (w.receipts(), before)]
                    self.assertEqual(received[0], received[1])

    def test_with_stores_a_failed_delivery_earns_no_credit_and_a_failed_replay_loses_none(self) -> None:
        @contextlib.contextmanager
        def unreleased(conn: Any, real: Any = roles.board_txn) -> Iterator[None]:
            with real(conn):
                yield
            raise sqlite3.OperationalError("disk I/O error")
        # Every call of each step a delivery takes on disk fails once, and so does the release of the board.
        faults: list[tuple[str, Callable[[], Any]]] = [("release", lambda: mock.patch.object(roles, "board_txn", unreleased))]
        faults += [(name, lambda module=module, name=name, nth=nth: failing_once(module, name, nth))  # type: ignore[misc]
                   for module, name, calls in ((os, "fsync", 4), (os, "link", 2), (os, "unlink", 2), (store, "read_receipt", 3))
                   for nth in range(1, calls + 1)]
        outcomes = set()
        with world() as w:
            w.defined(fmt._plan())
            for (name, fault), replay in ((fault, replay) for fault in faults for replay in (False, True)):
                card, run, before = served(w, BUILD, replay)
                receipt = f"{roles.verify_assignment(card, BUILD).id}.{run}"
                with fault():
                    delivered = self.received(card, run)
                outcomes.add((name, replay, delivered))
                finish(card)
                with self.subTest(name, replay=replay, delivered=delivered):
                    self.assertEqual(self.credited(card, run, BUILD), delivered or replay)
                    if replay:
                        self.assertEqual(w.receipts()[receipt], before[receipt])
        self.assertLessEqual({("release", False, True), *((name, False, False) for name in ("fsync", "link", "unlink", "read_receipt")),
                              ("read_receipt", True, False)}, outcomes, "each fault was met")

    def test_with_stores_a_completion_during_the_receipt_waits_for_it(self) -> None:
        with world() as w, ThreadPoolExecutor(1) as pool:
            w.defined(fmt._plan())
            for request in (BUILD, *w.checks()):
                with self.subTest(request=request):
                    card = w.issue(request)
                    run, real, ending = claim(card), store.publish_private, []

                    def racing(path: Path, data: bytes, card: str = card, real: Any = real, ending: list[Any] = ending) -> None:
                        ending.append(pool.submit(finish, card))
                        with self.assertRaises(TimeoutError, msg="completed while its receipt was still being written"):
                            ending[0].result(0.3)
                        real(path, data)
                    with mock.patch.object(store, "publish_private", side_effect=racing):
                        made, _ = roles.deliver_assignment(card, run)
                    ending[0].result(60)
                    self.assertIn(f"{made.id}.{run}", w.receipts())
                    self.assertEqual(roles.credit_assignment(card, run, request), made)

    def test_with_stores_a_new_plan_ends_every_assignment_even_with_equal_text(self) -> None:
        load = replace(BUILD, delivery=UnitDelivery("load"))
        checked = replace(BEHAVIOR, delivery=UnitDelivery("load"))
        for name, change in (("wording", _reworded), ("owner", _reassigned), ("nothing", lambda plan: plan)):
            with self.subTest(name), world() as w:
                w.defined(fmt._plan())
                build = w.issue(load)
                run = claim(build)
                roles.deliver_assignment(build, run)
                finish(build)
                request = replace(checked, subject=replace(REVIEWED, parents=frozenset({build})))
                card = w.issue(request)
                old = roles.verify_assignment(card, request)
                w.defined(change(fmt._plan()))
                with self.refused("evidence_stale", use="verify"):
                    roles.verify_assignment(card, request)
                with self.refused("evidence_stale", use="credit"):
                    roles.credit_assignment(build, run, load)
                with self.refused("evidence_stale", use="deliver"):
                    roles.deliver_assignment(card, claim(card))
                self.assertEqual(roles.assignment_history(card).assignment, old, "still readable as history")
                fresh = roles.verify_assignment(w.issue(request), request)
                self.assertEqual(set(fresh.terms.criteria), {"pair", "quiet", "ci"})
                self.assertEqual(fresh.terms.view_sha256 == old.terms.view_sha256, name != "wording")

    def test_with_stores_an_unread_newer_plan_never_brings_the_older_one_back(self) -> None:
        for how in HIDDEN:
            with self.subTest(how=how), world() as w:
                w.defined(fmt._plan())
                old = w.current().submission
                build, waiting = w.issue(BUILD), w.issue(BUILD)
                run = claim(build)
                made, _ = roles.deliver_assignment(build, run)
                finish(build)
                self.assertEqual(roles.credit_assignment(build, run, BUILD), made, "alone, it counts")
                late, served = roles.prepare_assignment(w.ws, BUILD), claim(waiting)
                newer = w.define()

                def unread(late: Any = late, build: str = build, run: int = run, waiting: str = waiting, served: int = served,
                           newer: str = newer, w: World = w, how: str = how) -> None:
                    with hidden(newer, how):
                        before = cards(), w.receipts()
                        uses: dict[str, Callable[[], Any]] = {
                            "current": w.current, "prepare": lambda: roles.prepare_assignment(w.ws, BUILD),
                            "create": lambda: w.card(late, BUILD), "verify": lambda: roles.verify_assignment(waiting, BUILD),
                            "deliver": lambda: roles.deliver_assignment(waiting, served),
                            "credit": lambda: roles.credit_assignment(build, run, BUILD)}
                        for use, call in uses.items():
                            with self.refused("evidence_missing", use=use):
                                call()
                        self.assertEqual((cards(), w.receipts()), before)
                        self.assertEqual(roles.assignment_history(build).received, {run: None}, "history stays readable")
                unread()  # while it is still queued
                with self.refused("evidence_unavailable", case="read again, it is open"):
                    w.current()
                drafting = claim(newer)
                w.draft(newer, drafting, _reassigned(fmt._plan()))
                self.assertTrue(w.submit(newer, drafting)["ok"])
                unread()
                assert host(lambda kb, conn, newer=newer: kb.archive_task(conn, newer))
                self.assertEqual(w.current().submission.predecessor, old.version, "archived, it still counts")
                with self.refused("evidence_stale", use="credit"):
                    roles.credit_assignment(build, run, BUILD)
                fresh = w.issue(BUILD)
                again = claim(fresh)
                roles.deliver_assignment(fresh, again)
                finish(fresh)
                self.assertEqual(set(roles.credit_assignment(fresh, again, BUILD).terms.criteria), {"pair", "quiet", "ci"})

    def test_with_stores_no_card_is_created_on_terms_that_no_longer_hold(self) -> None:
        with world() as w:
            w.defined(fmt._plan())
            prepared = roles.prepare_assignment(w.ws, BUILD)
            before = cards(), w.receipts()
            for name, header in (("Unit", {"unit": "load"}), ("role", {"role": "verify-code"}), ("Repository", {"repo": "acme/x"}),
                                 ("no stamp", {"stamp": ""})):
                with self.refused("evidence_foreign", name=name):
                    w.card(prepared, BUILD, **header)
            self.assertEqual((cards(), w.receipts()), before)
            card = w.card(prepared, BUILD)
            with self.refused("evidence_conflict", case="one assignment for two Cards"):
                w.card(prepared, BUILD)
            self.assertEqual(cards(), before[0] + 1)
            copied = w.card(None, BUILD, stamp=prepared.stamp)
            for one in (card, copied):
                with self.refused("evidence_ambiguous", case="two Cards name it"):
                    roles.verify_assignment(one, BUILD)
            with self.refused("evidence_missing", case="a Card without an assignment"):
                roles.verify_assignment(w.card(None, BUILD), BUILD)
            late = roles.prepare_assignment(w.ws, BUILD)
            before = cards(), w.receipts()
            checked = replace(BEHAVIOR, subject=replace(REVIEWED, parents=frozenset({card})))
            alone = roles.prepare_assignment(w.ws, checked)  # its document is no document of the submission
            with replaced(alone.view, None), self.refused("evidence_missing", case="its document was lost"):
                w.card(alone, checked)
            self.assertEqual((cards(), w.receipts()), before)
            w.defined(fmt._plan())
            with self.refused("evidence_stale", case="the plan was replaced meanwhile"):
                w.card(late, BUILD)
            late = roles.prepare_assignment(w.ws, BUILD)
            w.define()
            before = cards(), w.receipts()
            with self.refused("evidence_unavailable", case="a new Define started meanwhile"):
                w.card(late, BUILD)
            with self.refused("evidence_unavailable"):
                roles.prepare_assignment(w.ws, BUILD)
            self.assertEqual((cards(), w.receipts()), before)

    def test_with_stores_under_plan_approval_only_the_owners_approval_of_this_version_admits(self) -> None:
        # A recorded choice is an existing Trail row written by hand, never an owner action.
        from factonio import trail
        from tests._repo_fixtures import _set_repo_field

        def choose(choice: str, version: str, period: str = "a" * 32) -> str:
            row = trail.log_decision("plan_decision", workstream=w.ws, repo_slug="acme-svc", phase="define", actor="cli", why="w",
                                     evidence={"schema": 1, "choice": choice, "version": version, "period": period})
            return str(row["id"])
        with world() as w:
            w.defined(fmt._plan())
            version = w.current().submission.version
            automatic = roles.prepare_assignment(w.ws, BUILD)
            self.assertEqual(automatic.terms.admission, AUTO)
            _set_repo_field("acme-svc", plan_approval="ask", plan_approval_period="a" * 32)
            with self.refused("evidence_missing", case="asked since it was prepared"):
                w.card(automatic, BUILD)
            for choice, chosen, period in (("", "", ""), ("approve", "e" * 64, "a" * 32), ("approve", version, "b" * 32),
                                           ("hold", version, "a" * 32)):
                if choice:
                    choose(choice, chosen, period)
                with self.refused("evidence_missing", choice=choice, period=period):
                    roles.prepare_assignment(w.ws, BUILD)
            approved = choose("approve", version)
            prepared = roles.prepare_assignment(w.ws, BUILD)
            self.assertEqual(prepared.terms.admission, Admission("ask", approved, "a" * 32))
            again = choose("approve", version)
            with self.refused("evidence_stale", case="another approval than it was prepared on"):
                w.card(prepared, BUILD)
            self.assertEqual(roles.verify_assignment(w.issue(BUILD), BUILD).terms.admission.decision_id, again)


class TestOneConstructor(unittest.TestCase):
    """The shells hold only records the pure modules checked: they never build or copy one themselves."""

    CHECKED = frozenset({"Submission", "CheckedResult", "PastResult", "Content", "Terms", "Consumption", "Definition"})

    def test_only_the_pure_modules_build_checked_records(self) -> None:
        def built(source: str) -> set[str]:
            return {name.rsplit(".", 1)[-1] for _, name in arch._resolved_calls(source)} & (self.CHECKED | {"replace"})
        package = "verification.definition"
        shells = {name for name, scan in arch.SCANS.items() if package in scan.top | scan.lazy}
        self.assertLessEqual({"orchestrator.definition_assignments", "orchestrator.definition_submissions"}, shells)
        self.assertEqual({name: built(arch._source(name)) for name in shells}, dict.fromkeys(shells, set()))
        reached = {name: {dep for dep in scan.top | scan.lazy if dep.startswith(f"{package}.")} for name, scan in arch.SCANS.items()
                   if not f"{name}.".startswith(f"{package}.")}
        self.assertEqual({name: deps for name, deps in reached.items() if deps}, {}, "shells use what the package exports")
        self.assertEqual(built("from .definition.submission import Submission as S\nS(*guess(spec))\n"), {"Submission"})


if __name__ == "__main__":
    unittest.main()
