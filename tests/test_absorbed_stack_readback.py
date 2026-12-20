"""Missing parent merge evidence must not confer a second landing (#652)."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from typing import Any, Callable, Optional
from unittest import mock

from tests._repo_fixtures import _cli, _complete, known_workstream
from tests.test_absorbed_stack import REPO, WS, _seed, _Stack, _world
from tests.test_absorbed_stack import CANONICAL, CHILD, SHA_A, SHA_C, _Case, _merged_rows, _rival, land_gitlab


class TestParentReadback(unittest.TestCase):
    def test_merged_without_parent_commit_lands_only_the_parent(self) -> None:
        with _world() as home:
            stack = _Stack(self, home)
            _seed(stack.head, [("child", 7, stack.fx.child_sha, "feat/parent")])

            def forge(args: list[str], **kwargs: Any) -> Any:
                response = stack.forge(args, **kwargs)
                if args[:3] == ["pr", "merge", "5"]:
                    # The merge succeeded, but the subsequent MERGED readback has no commit.
                    stack.nodes[5]["mergeCommit"] = None
                return response

            cli = _cli()
            with mock.patch("factonio.repos._run_gh", forge), mock.patch("factonio.adapters.forges.github.run_gh", forge):
                rc, out, err = cli("land-change", REPO, "5", "--expected-head-sha", stack.head, "--method", "squash",
                                   "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                result = json.loads(out)
                self.assertTrue(result["merged"], result)
                self.assertEqual(result["verified_head_sha"], stack.head)
                self.assertIsNone(result["landed_sha"])
                rc, out, err = cli("trail", "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                landed = sorted(d["evidence"]["change_id"] for d in json.loads(out)["decisions"]
                                if d["decision"] == "land_change" and d["result"] == "merged")
                self.assertIn(5, landed)
                self.assertEqual(landed, [5])
                self.assertFalse(result.get("absorbed_changes"))
                detail = stack.detail()
                self.assertEqual((detail["status"], detail["done_units"]), ("waiting", 1))

    # Findings 2 and 4: only the destination and trunk commit the forge attests after the merge credit a child.

    def test_github_credits_only_an_attested_default_destination_and_merge_commit(self) -> None:
        """The gate saw ``main``; a readback naming another destination, none, or no full merge commit keeps the
        recorded parent landing alone. The attested ``main`` and squash commit (control) deliver both Units."""
        cases: dict[str, tuple[dict[str, Any], Optional[str], bool]] = {
            "retargeted": ({"baseRefName": "release"}, "release", False),
            "no destination": ({"baseRefName": _DROP}, None, False),
            "blank destination": ({"baseRefName": ""}, None, False),
            "short merge commit": ({"mergeCommit": {"oid": "c" * 12}}, "main", False),
            "no merge commit": ({"mergeCommit": {}}, "main", False),
            "attested default and squash": ({}, "main", True),
        }
        for name, (fields, destination, settled) in cases.items():
            with self.subTest(name), _world() as home:
                stack, rc, res = _run(self, home, setup=_readback(**fields))
                self.assertEqual(_summary(stack, rc, res), BOTH if settled else PARENT_ONLY, res)
                self.assertEqual((res["base_branch"], res["merged_base_branch"]), ("main", destination))
                if settled:
                    (row,) = _merged_rows(7)
                    self.assertEqual(row["evidence"]["landed_sha"], res["merge_commit_sha"])
                    self.assertNotEqual(row["evidence"]["landed_sha"], row["evidence"]["child_merge_sha"])

    def test_gitlab_credits_only_an_attested_default_target_and_merge_or_squash_commit(self) -> None:
        """The real GitLab readback mapping: a merged MR !5 whose target is not ``main`` (or absent), or that names
        neither a full merge nor squash commit, lands alone, keeping its gated ``base_branch`` and its source-head
        ``landed_sha`` fallback. A merge commit or a genuine squash commit (controls) delivers both."""
        cases: dict[str, tuple[dict[str, Any], bool]] = {
            "retargeted": ({"target_branch": "release"}, False),
            "no target": ({"target_branch": None}, False),
            "neither commit": ({"squash_commit_sha": None}, False),
            "malformed merge commit": ({"merge_commit_sha": "abc", "squash_commit_sha": None}, False),
            "squash commit": ({}, True),
            "merge commit": ({"merge_commit_sha": SHA_A, "squash_commit_sha": None}, True),
        }
        for name, (parent, settled) in cases.items():
            with self.subTest(name), _world() as home:
                stack, res = land_gitlab(self, home, {}, parent=parent)
                self.assertEqual(_summary(stack, 0, res), BOTH if settled else PARENT_ONLY, res)
                self.assertEqual((res["base_branch"], res["merged_base_branch"]),
                                 ("main", parent.get("target_branch", "main")))
                if name == "neither commit":  # the parent's own semantics: the landed source head, no trunk commit
                    self.assertEqual((res["landed_sha"], res["merge_commit_sha"]), (stack.head, None))
                if settled:
                    (row,) = _merged_rows(7)
                    self.assertEqual(row["evidence"]["landed_sha"], res["merge_commit_sha"])


# --- #652 hardening: shared helpers -------------------------------------------------------------------------------

_DROP = object()
GITLAB_URL = f"https://gitlab.com/{REPO}/-/merge_requests/7"
RIVAL = "acme-sample-rival"
# ``(exit code, merged, merged rows of #5, of #7, child reported settled, (Workstream status, done Units))``.
PARENT_ONLY = (0, True, 1, 0, False, ("waiting", 1))
BOTH = (0, True, 1, 1, True, ("done", 2))
# A child Build handoff that records no Change and no branch.
_NO_CHANGE = {"pr_number": None, "published_pr": None, "branch": None}


def _summary(stack: _Stack, rc: int, res: dict[str, Any]) -> tuple[Any, ...]:
    detail = stack.detail()
    return (rc, bool(res.get("merged")), len(_merged_rows(5)), len(_merged_rows(7)), "absorbed_changes" in res,
            (detail["status"], detail["done_units"]))


def _run(test: unittest.TestCase, home: Any, *, setup: Optional[Callable[[_Stack], Any]] = None,
         seeded: Optional[Callable[[dict[str, str]], Any]] = None, follow_up: bool = True,
         **seed: Any) -> tuple[_Stack, int, dict[str, Any]]:
    """Land GitHub parent #5 through the CLI over child #7 merged into its branch (as `_Case.run_stack`)."""
    stack = _Stack(test, home, follow_up=follow_up)
    if setup is not None:
        setup(stack)
    ids = _seed(stack.head, [(CHILD[0], CHILD[1], stack.fx.child_sha, CHILD[2])], **seed)
    if seeded is not None:
        seeded(ids)
    rc, res = stack.land()
    return stack, rc, res


def _gitlab(test: unittest.TestCase, home: Any, **kwargs: Any) -> tuple[_Stack, int, dict[str, Any]]:
    stack, res = land_gitlab(test, home, {}, **kwargs)  # asserts exit 0
    return stack, 0, res


def _readback(**fields: Any) -> Callable[[_Stack], None]:
    """A `_Stack` setup: once `gh pr merge` merged #5, its MERGED readback carries ``fields`` (``_DROP`` removes one)."""
    def setup(stack: _Stack) -> None:
        merge = stack.forge

        def forge(args: list[str], **kwargs: Any) -> Any:
            response = merge(args, **kwargs)
            if args[:3] == ["pr", "merge", "5"]:
                for key, value in fields.items():
                    if value is _DROP:
                        stack.nodes[5].pop(key, None)
                    else:
                        stack.nodes[5][key] = value
            return response

        stack.forge = forge  # `_Stack.patched` routes every `gh` call through it
    return setup


def _set_card(task_id: str, column: str, value: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    assert column in ("title", "body", "result"), column
    with connect_closing() as conn:
        conn.execute(f"UPDATE tasks SET {column} = ? WHERE id = ?", (value, task_id))
        conn.commit()


def _rewrite(decision_id: str, columns: dict[str, str]) -> None:
    """Simulated on-disk damage of one Trail row: the append-only guards are lifted only around the rewrite."""
    from factonio.trail.store import resolve_db_path

    assert set(columns) <= {"evidence_json", "repo_slug"}, columns
    with closing(sqlite3.connect(resolve_db_path(None))) as conn, conn:
        guards = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'decisions'"
                              ).fetchall()
        for name, _ in guards:
            conn.execute(f'DROP TRIGGER "{name}"')
        for column, value in columns.items():
            conn.execute(f"UPDATE decisions SET {column} = ? WHERE id = ?", (value, decision_id))
        for _, sql in guards:
            conn.execute(sql)


def _publication(evidence_json: Optional[str], *, decision: str = "publish_change", result: str = "published",
                 workstream: str = WS, repo_slug: str = "acme-sample", url: str = CANONICAL,
                 superseded: bool = False) -> None:
    """One active (or ``superseded``) publication row of child #7 on ``feat/parent`` whose stored evidence is
    ``evidence_json`` (``None``: as recorded, a canonical claim)."""
    from factonio import trail

    known_workstream(workstream)
    row = trail.log_decision(decision, workstream=workstream, repo_slug="acme-sample", phase="publish",
                             why="published", result=result,
                             evidence={"repo": REPO, "change_id": 7, "base_branch": "feat/parent", "url": url})
    _rewrite(row["id"], {"repo_slug": repo_slug, **({} if evidence_json is None else {"evidence_json": evidence_json})})
    if superseded:
        trail.log_decision("publish_change_note", workstream=workstream, why="superseded", supersedes_id=row["id"])


def _text_only(ref: str, place: str) -> Callable[[dict[str, str]], None]:
    """A `_seed` hook: the child Build (seeded with ``handoff=_NO_CHANGE``) mentions ``ref`` in its title, body (below
    its header) or result."""
    def seeded(ids: dict[str, str]) -> None:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            body = conn.execute("SELECT body FROM tasks WHERE id = ?", (ids["child"],)).fetchone()[0]
        text = {"title": f"[build] child {ref}", "body": f"{body}\nStacked on {ref}\n", "result": f"Opened {ref}"}
        _set_card(ids["child"], place, text[place])
    return seeded


def _text_rival(ref: str) -> None:
    """Another Workstream's done Build whose only mention of the child is ``ref`` in its title (no structured record)."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    known_workstream(RIVAL)
    with connect_closing() as conn:
        task = kb.create_task(conn, title=f"[build] child {ref}", body=f"- Repository: `{REPO}`\n- Unit: `child`\n"
                              "- Target base branch: `feat/parent`\n", assignee="factonio", tenant=RIVAL,
                              skills=["factonio:build"])
    _complete(task, None, repo=REPO, unit="child", base_branch="feat/parent", head_sha=SHA_C)


class TestDiscoveryEvidence(_Case):
    """Findings 1 and 3: structured-only discovery and ownership; unreadable active publication evidence."""

    def test_a_change_reference_in_card_text_locates_no_child(self) -> None:
        """A child Build that records no Change but mentions it in its title, body or result is no locator, on GitHub
        and GitLab: the parent lands alone and (GitHub) the child is never looked up. Control: the same text beside a
        structured handoff settles it once."""
        cases = (("title", _run, f"{REPO}#7"), ("body", _run, CANONICAL), ("result", _run, f"{REPO}#7"),
                 ("title", _gitlab, f"{REPO}!7"), ("body", _gitlab, f"{REPO}!7"), ("result", _gitlab, GITLAB_URL))
        for place, land, ref in cases:
            with self.subTest(place=place, ref=ref), _world() as home:
                stack, rc, res = land(self, home, seeded=_text_only(ref, place), handoff=_NO_CHANGE)
                self.assertEqual(_summary(stack, rc, res), PARENT_ONLY, res)
                if land is _run:
                    self.assertNotIn(["pr", "view", "7"], [c[:3] for c in stack.gh.calls])
        for land, ref in ((_run, f"{REPO}#7"), (_gitlab, f"{REPO}!7")):
            with self.subTest(control=ref), _world() as home:
                stack, rc, res = land(self, home, seeded=_text_only(ref, "title"))
                self.assertEqual(_summary(stack, rc, res), BOTH, res)

    def test_a_change_reference_in_text_never_contests_valid_ownership(self) -> None:
        """Another Workstream's Build that only mentions the child in its text makes no claim on it: the child
        settles. That Workstream's structured record of the child (control) refuses it."""
        for land, ref in ((_run, f"{REPO}#7"), (_run, CANONICAL), (_gitlab, f"{REPO}!7")):
            with self.subTest(ref=ref), _world() as home:
                stack, rc, res = land(self, home, seeded=lambda ids, ref=ref: _text_rival(ref))
                self.assertEqual(_summary(stack, rc, res), BOTH, res)
        with _world() as home:
            stack, rc, res = _run(self, home, seeded=lambda ids: _rival("build", "feat/parent", RIVAL))
            self.assertEqual(_summary(stack, rc, res), PARENT_ONLY, res)

    def test_a_publication_alone_needs_a_worker_build_in_its_workstream(self) -> None:
        """A publication of the child in a Workstream with no worker Build cannot locate it; the same publication in
        the parent's Workstream (control) settles it."""
        for workstream, expected in (("acme-sample-orphan", PARENT_ONLY), (WS, BOTH)):
            with self.subTest(workstream), _world() as home:
                stack, rc, res = _run(self, home, child_repo="acme/other",
                                      seeded=lambda ids, ws=workstream: _publication(None, workstream=ws))
                # The child's Build records another repository, so its Unit's progress is not this child's.
                self.assertEqual(_summary(stack, rc, res)[:5], expected[:5], res)

    def test_unreadable_active_publication_evidence_refuses_absorption(self) -> None:
        """An active publication row of this repository (by slug or full repository, any letter case) whose stored
        evidence is not a JSON object is an unknown claim, whatever its decision, result, Workstream or age: the
        parent lands alone. Controls: the same damage superseded or confined to another repository, or a readable
        object without identity, settles the child."""
        refused: dict[str, dict[str, Any]] = {
            "truncated": dict(evidence_json='{"repo": "acme/sample", "change_id": 7'),
            "array, historical publish_pr": dict(evidence_json="[7]", decision="publish_pr"),
            "string, failed, another Workstream": dict(evidence_json='"acme/sample#7"', result="error",
                                                       workstream=RIVAL),
            "number, full repository spelling": dict(evidence_json="7", repo_slug=REPO),
            "null, upper-case slug": dict(evidence_json="null", repo_slug="ACME-Sample"),
        }
        settles: dict[str, dict[str, Any]] = {
            "superseded damage": dict(evidence_json="[7]", superseded=True),
            "another repository": dict(evidence_json="[7]", repo_slug="acme-other"),
            "object without identity": dict(evidence_json="{}"),
        }
        for name, row in {**refused, **settles}.items():
            with self.subTest(name), _world() as home:  # older than the child's handoff
                stack, rc, res = _run(self, home, setup=lambda s, row=row: _publication(**row))
                self.assertEqual(_summary(stack, rc, res), BOTH if name in settles else PARENT_ONLY, res)
        with _world() as home:  # newer than the child's handoff, on GitLab
            stack, rc, res = _gitlab(self, home, seeded=lambda ids: _publication("[7]", url=GITLAB_URL))
            self.assertEqual(_summary(stack, rc, res), PARENT_ONLY, res)


class TestSettlementSafety(_Case):
    """Findings 5 and 6: equal validated ids need no checkout; failures after the parent row keep its success."""

    def test_a_merge_equal_to_the_verified_head_needs_no_checkout(self) -> None:
        """With the checkout unavailable, a child merge commit that is exactly the verified parent head settles on
        GitHub and GitLab without any Git lookup, keeping the child merge and the trunk squash distinct. Control: an
        unequal merge commit with no checkout is unknown ancestry, so the parent lands alone."""
        for land, follow_up in ((_run, False), (_gitlab, False), (_run, True)):
            with self.subTest(land=land.__name__, follow_up=follow_up), _world() as home, \
                    mock.patch("factonio.repos.absorbed_stack.entry_checkout", return_value=None) as checkout:
                stack, rc, res = land(self, home, follow_up=follow_up)
                if follow_up:
                    self.assertEqual(_summary(stack, rc, res), PARENT_ONLY, res)
                    continue
                checkout.assert_not_called()
                self.assertEqual(_summary(stack, rc, res), BOTH, res)
                (row,) = _merged_rows(7)
                ev = row["evidence"]
                self.assertEqual((ev["child_merge_sha"], ev["parent_head_sha"]), (stack.merge, stack.head))
                self.assertEqual(ev["landed_sha"], res["merge_commit_sha"])
                self.assertNotEqual(ev["landed_sha"], ev["child_merge_sha"])
                self.assertEqual([u["state"] for u in stack.detail()["units"]], ["merged", "merged"])

    def test_only_valid_full_commit_ids_are_compared(self) -> None:
        """Ids that are not full commit ids prove nothing, equal or not, and never reach Git; equal valid ids need
        no Git either."""
        from factonio.repos.absorbed_stack import merge_in_head

        entry = {"repo": REPO}
        with mock.patch("factonio.repos.absorbed_stack.entry_checkout", side_effect=AssertionError("no Git")):
            self.assertIs(merge_in_head(entry, 5, SHA_A, SHA_A), True)
            for bad in ("a" * 12, "g" * 40, "", None, 7, f" {SHA_A}"):
                with self.subTest(bad=bad):
                    self.assertIsNone(merge_in_head(entry, 5, bad, bad))
                    self.assertIsNone(merge_in_head(entry, 5, SHA_A, bad))
                    self.assertIsNone(merge_in_head(entry, 5, bad, SHA_A))

    def test_a_failure_after_the_parent_row_keeps_its_success_without_child_credit(self) -> None:
        """A registry, board or Trail lookup failing only once the parent's merged row is durable: exit 0, ``ok``, one
        merged parent row and no child (GitHub and GitLab). Control: without a fault the child settles."""
        from factonio.config.config import get_repo
        from factonio.repos import absorbed_stack

        def after_parent(error: BaseException, real: Callable[..., Any]) -> Callable[..., Any]:
            def call(*args: Any, **kwargs: Any) -> Any:
                if _merged_rows(5):
                    raise error
                return real(*args, **kwargs)
            return call

        faults: dict[str, tuple[str, Callable[..., Any]]] = {
            "registry": ("factonio.repos.publish_merge.get_repo", after_parent(ValueError("registry"), get_repo)),
            "board": ("factonio.repos.absorbed_stack.worker_builds",
                      after_parent(sqlite3.OperationalError("board"), absorbed_stack.worker_builds)),
            "board ValueError": ("factonio.repos.absorbed_stack.worker_builds",
                                 after_parent(ValueError("board"), absorbed_stack.worker_builds)),
            "Trail": ("factonio.repos.absorbed_stack.active_publications", lambda: None),
        }
        for land in (_run, _gitlab):
            for name, (target, fault) in faults.items():
                if land is _gitlab and name == "registry":
                    continue  # a GitLab landing resolves its registered entry before it merges
                with self.subTest(land=land.__name__, fault=name), _world() as home:
                    with mock.patch(target, fault):
                        stack, rc, res = land(self, home)
                    self.assertEqual(_summary(stack, rc, res), PARENT_ONLY, res)
                    self.assertTrue(res["ok"], res)
        with _world() as home:
            stack, rc, res = _run(self, home)
            self.assertEqual(_summary(stack, rc, res), BOTH, res)


class TestRecordedObjectDecoding(unittest.TestCase):
    """`parse_json_dict` (ordinary metadata reads) and `readable_handoffs` (absorption identity) on every value shape:
    an object is kept by identity; only `parse_json_dict` reads an unreadable value as ``{}``."""

    def test_objects_absences_and_unreadable_values(self) -> None:
        from factonio.repos.build_records import readable_handoffs
        from factonio.verification.panel import parse_json_dict

        for obj in ({}, {"a": 1}):
            self.assertIs(parse_json_dict(obj), obj)
            self.assertIs(readable_handoffs([{"metadata": obj}])[0], obj)
        cases: dict[str, tuple[Any, dict[str, Any], Optional[dict[str, Any]]]] = {
            "object text": ('{"a": 2}', {"a": 2}, {"a": 2}),
            "empty object text": ("{}", {}, {}),
            "padded object text": (' {"a": 3} ', {"a": 3}, {"a": 3}),
            "python None": (None, {}, {}),
            "empty text": ("", {}, {}),
            "blank text": (" \t\n", {}, {}),
            "JSON null": ("null", {}, None),
            "empty array": ("[]", {}, None),
            "array": ("[7]", {}, None),
            "array value": ([1], {}, None),
            "bytes": (b'{"a": 1}', {}, None),
            "false": (False, {}, None),
            "zero": (0, {}, None),
            "JSON false": ("false", {}, None),
            "JSON string": ('"x"', {}, None),
            "malformed": ("nope", {}, None),
            "truncated": ('{"a": ', {}, None),
        }
        for name, (raw, ordinary, readable) in cases.items():
            with self.subTest(name):
                self.assertEqual(parse_json_dict(raw), ordinary)
                self.assertEqual(readable_handoffs([{"metadata": raw}]), [readable])
        self.assertEqual(readable_handoffs([{}, {"metadata": "[]"}, {"metadata": '{"b": 1}'}]), [{}, None, {"b": 1}])

    def test_the_shared_decoder_keeps_objects_and_decodes_only_json_strings(self) -> None:
        from factonio.verification.panel import parse_json_object_or_none

        obj: dict[str, Any] = {}
        self.assertIs(parse_json_object_or_none(obj), obj)
        self.assertEqual(parse_json_object_or_none(' {"a": [1]} '), {"a": [1]})
        for raw in (None, "", " ", "null", "[]", '"x"', "7", "nope", b"{}", bytearray(b"{}"), False, 0, [{}]):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_json_object_or_none(raw))
