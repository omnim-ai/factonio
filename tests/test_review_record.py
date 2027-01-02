"""A review is a record, not a Card. Written by the reviewer: do not edit.

`R6` to `R9`, `R22`, `R28`, `R32`, `R35` and `R36` of `docs/PROMISES.md`. Which commit is reviewed, by whom and against which promises is
recorded when the review starts, and each verdict when its reviewer hands it over. From then on nobody can turn a rejection into a pass,
or a pass into a rejection, by changing a report or a Card. The next builder still hears what was wrong.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from factonio import ledger
from factonio.foundation.store_kanban import resolve_kanban_db_path
from factonio.ledger.changes import builders
from factonio.ledger.plans import submit
from factonio.verification.review_record import reviews
from tests._promise_world import REVIEWERS, Work, World, _commit, _git, finding, plan, world
from tests._repo_fixtures import _record, seed_build, seed_review
from tests.test_build_record import change_the_report
from tests.test_limit_choice import LimitCase
from tests.test_plan_record import WAYS, tamper
from tests.test_plan_typed import TypedCase

AGENT_LANDS = {"hosted": True, "merge_policy": "auto", "publish_policy": "auto"}
ISSUE = "VALUE is wrong"


class ReviewCase(TypedCase):
    def built(self, value: int = 2, *, units: tuple[str, ...] = ("value",), **settings: Any) -> tuple[World, Work]:
        w: World = self.enterContext(world(**settings))
        j = w.start(mode="feature")
        self.assertTrue(j.define(units=units)["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(value, opens_pr=w.forge is not None)["ok"])
        return w, j

    def reviewed(self, code: str = "pass", **more: Any) -> tuple[World, Work]:
        w, j = self.built(2 if code == "pass" else 3, **more)
        j.review(code=code, unit="value")
        w.tick()
        return w, j

    def of(self, j: Work, kind: str) -> list[ledger.Event]:
        return [e for e in ledger.read(j.id) if e.type == kind]

    def lands(self, j: Work) -> bool:
        """An agent where it may, otherwise the owner."""
        return bool((j.agent("land") if j.w.forge else j.land()).get("merged"))


class TestTheRecord(ReviewCase):
    def test_a_review_is_recorded_when_it_starts_and_each_verdict_when_it_is_handed_over(self) -> None:
        w, j = self.built(3)
        self.assertTrue(j.verify(unit="value")["ok"])
        [opened] = self.of(j, "round.opened")
        self.assertEqual({k: opened.data[k] for k in ("unit", "head")}, {"unit": "value", "head": j.head})
        self.assertEqual(sorted(opened.data["lanes"]), ["behavior", "code"])
        self.assertEqual(self.of(j, "check.reported"), [])
        code, behavior = REVIEWERS
        self.assertTrue(j.report(behavior)["ok"])
        self.assertTrue(j.report(code, "reject", [finding(code, ISSUE)])["ok"])
        said = self.of(j, "check.reported")
        self.assertEqual([(e.data["lane"], e.data["verdict"]) for e in said], [("behavior", "pass"), ("code", "reject")])
        self.assertEqual({(e.actor, e.cause) for e in said}, {("worker", opened.id)}, "they say which review they belong to")
        self.assertIn(ISSUE, str(said[1].data["findings"]))

    def test_what_cannot_be_recorded_neither_starts_nor_ends(self) -> None:
        w, j = self.built()
        gone = mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone."))
        with gone:
            self.assertFalse(j.verify(unit="value").get("ok"))
        self.assertFalse(set(REVIEWERS) & set(j.roles()))
        self.assertTrue(j.verify(unit="value")["ok"])
        with gone:
            self.assertFalse(j.report(REVIEWERS[0]).get("ok"))
        self.assertNotEqual(j.last(REVIEWERS[0]).status, "done", "the reviewer still runs and can hand over again")
        for role in REVIEWERS:
            self.assertTrue(j.report(role)["ok"])
        self.assertTrue(self.lands(j))

    def test_asked_for_twice_it_is_one_review(self) -> None:
        w, j = self.built()
        for _ in range(2):
            self.assertTrue(j.verify(unit="value")["ok"])
        self.assertEqual((len(self.of(j, "round.opened")), *(j.roles().count(r) for r in REVIEWERS)), (1, 1, 1))

    def test_a_verdict_that_was_handed_over_cannot_be_replaced(self) -> None:
        w, j = self.reviewed("reject")
        card = j.last(REVIEWERS[0])
        self.assertFalse(w.work(card.id, metadata=j.result(card, REVIEWERS[0], "pass", earlier_fixed=True)).get("ok"))
        self.assertEqual(len(self.of(j, "check.reported")), 2)
        self.assertFalse(self.lands(j))


@contextlib.contextmanager
def never_confirmed(name: str) -> Iterator[None]:
    """Whatever starts in this Workstream, the record of how it ended is never written, as after a crash right there."""
    real = ledger.append

    def append(stream: str, write: Any, *args: Any, **kw: Any) -> Any:
        def checked(events: list[ledger.Event]) -> list[ledger.New]:
            new = list(write(events))
            if stream == name and any(e.type == "action.settled" for e in new):
                raise ledger.LedgerUnavailable("The record is gone.")
            return new
        return real(stream, checked, *args, **kw)

    with mock.patch.object(ledger, "append", side_effect=append):
        yield


class TestAnUnconfirmedStart(unittest.TestCase):
    """Between the record of a review and the confirmation of its Cards, or after a crash there, nobody knows whether it started.
    That stops what depends on this review. It does not stop another Workstream, and no page."""

    def started(self, **settings: Any) -> tuple[World, Work, Work]:
        """One Workstream passed its review, and another one has built something."""
        w: World = self.enterContext(world(**settings))
        hosted = bool(settings)
        j = w.start()
        self.assertTrue(j.build(2, opens_pr=hosted)["ok"])
        j.review()
        w.tick()
        k = w.start(mode="quick", title="Elsewhere")
        self.assertTrue(k.build(opens_pr=hosted, files={"k.py": "K = 1\n"})["ok"])
        return w, j, k

    def verify_unconfirmed(self, k: Work, **args: Any) -> None:
        with never_confirmed(k.id):
            self.assertFalse(k.verify(**args).get("ok"))
        self.assertEqual([e.data["kind"] for e in ledger.outstanding(ledger.read(k.id))], ["review_cards"])

    def pages(self, w: World, *jobs: Work) -> list[int]:
        paths = ("/v2/workstreams", "/v2/inbox", "/v2/insights?range=24h", "/v2/trail", *(f"/v2/workstreams/{j.id}" for j in jobs))
        return [w.api("GET", path)[0] for path in paths]

    def test_every_page_opens_and_another_workstream_lands(self) -> None:
        for settings in ({}, AGENT_LANDS):
            with self.subTest(hosted=bool(settings)):
                w, j, k = self.started(**settings)
                self.verify_unconfirmed(k)
                self.assertEqual(self.pages(w, j, k), [200] * 6)
                self.assertTrue((j.agent("land") if settings else j.land())["merged"])

    def test_it_stops_its_own_workstream_until_it_is_confirmed(self) -> None:
        w, _, k = self.started()
        k.review()
        w.tick()
        passed, k.head = k.head, k.advance(3)
        self.verify_unconfirmed(k, impl_card_id=k.cards("build")[0].id)
        self.assertFalse(k.spawn_build("More", "More.", seed_branch=k.branch, base_branch="main").get("ok"), "its cost depends on that review")
        for head in (passed, k.head):
            self.assertFalse(k.w.tool("factonio_land_change", repo=w.name, change_id=k.branch, workstream=k.id, expected_head_sha=head).get("merged"))
        self.assertFalse(k.land().get("merged"))
        w.tick()
        self.assertEqual(ledger.outstanding(ledger.read(k.id)), [])
        for reviewer in REVIEWERS:
            self.assertTrue(k.report(reviewer)["ok"])
        w.tick()
        self.assertTrue(k.land()["merged"])

    def test_what_a_repair_costs_is_unknown_until_it_is_confirmed(self) -> None:
        from factonio.metrics.card_scope import read_retry_records

        _, j, k = self.started()
        self.verify_unconfirmed(k)
        self.assertEqual(set(read_retry_records(deciding=j.id).rounds or {}), {j.id, k.id})
        with self.assertRaises(ledger.LedgerUnavailable):
            read_retry_records(deciding=k.id)

    def test_it_stops_the_change_it_reviews_whoever_asked_for_it(self) -> None:
        for settings in ({}, AGENT_LANDS):
            with self.subTest(hosted=bool(settings)):
                w, j, k = self.started(**settings)
                k.change, k.head, k.branch = j.change, j.head, j.branch
                self.verify_unconfirmed(k)
                self.assertFalse((j.agent("land") if settings else j.land()).get("merged"))
                self.assertEqual(self.pages(w, j, k), [200] * 6)


class TestAnAnswerWhileAReviewStartsElsewhere(LimitCase):
    def test_it_is_taken(self) -> None:
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                w, j = self.at_limit(hosted=hosted)
                k = w.start(mode="quick", title="Elsewhere")
                self.assertTrue(k.build(opens_pr=hosted, files={"k.py": "K = 1\n"})["ok"])
                with never_confirmed(k.id):
                    self.assertFalse(k.verify().get("ok"))
                self.assertTrue(w.offers(j.id, "limit")["one more Build"].press().taken)


class TestWhichBoard(ReviewCase):
    """A review lands only beside the board it started on, or a copy that goes on from there. The file's number on the disk says
    nothing: many disks hand the number of a deleted file to the next one."""

    def empty(self, board: Path) -> Path:
        """A board with the same tables and nothing in it."""
        new = board.with_suffix(".new")
        new.unlink(missing_ok=True)
        with contextlib.closing(sqlite3.connect(board)) as old, contextlib.closing(sqlite3.connect(new)) as made:
            for (sql,) in old.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall():
                made.execute(sql)
            made.commit()
        return new

    def copied(self, board: Path, name: str) -> Path:
        copy = board.with_suffix(name)
        with contextlib.closing(sqlite3.connect(board)) as live, contextlib.closing(sqlite3.connect(copy)) as made:
            live.backup(made)
        return copy

    def put(self, board: Path, new: Path) -> None:
        """Replace the content and keep the file, as a disk does that uses a number again."""
        number = board.stat().st_ino
        with contextlib.closing(sqlite3.connect(board)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        for side in ("-wal", "-shm"):
            Path(f"{board}{side}").unlink(missing_ok=True)
        board.write_bytes(new.read_bytes())
        self.assertEqual(board.stat().st_ino, number)

    def test_an_empty_board_in_its_place_lands_nothing(self) -> None:
        for settings in ({}, AGENT_LANDS):
            for used in (False, True):
                with self.subTest(hosted=bool(settings), used_since=used):
                    _, j = self.reviewed("pass", **settings)
                    board = resolve_kanban_db_path(None)
                    new = self.empty(board)
                    if used:  # the new board has had more events than the old one by now
                        with contextlib.closing(sqlite3.connect(new)) as conn:
                            conn.executemany("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_other', 'created', ?)", [(n,) for n in range(1, 200)])
                            conn.commit()
                    self.put(board, new)
                    self.assertFalse(self.lands(j))

    def test_a_restored_backup_goes_on_and_one_from_before_the_review_does_not(self) -> None:
        for settings in ({}, AGENT_LANDS):
            with self.subTest(hosted=bool(settings)):
                w, j = self.built(**settings)
                board = resolve_kanban_db_path(None)
                before = self.copied(board, ".before")
                j.review(unit="value")
                w.tick()
                after = self.copied(board, ".after")
                self.put(board, before)
                self.assertFalse(self.lands(j))
                board.unlink()
                os.replace(after, board)
                self.assertTrue(self.lands(j))


class TestWhoBuiltIt(unittest.TestCase):
    """`builders` alone: the Units whose work is in a change."""

    def history(self, stream: str, **more: Any) -> list[ledger.Event]:
        events: list[ledger.Event] = []
        seed_build(stream, f"t_{stream}", None, events=events, **{"repository": "acme/app", "created": 1, "seq": 1,
                                                                  "handoff": {"pr_number": 7}, **more})
        return events

    def test_only_work_that_is_in_this_change_of_this_repository(self) -> None:
        mine = self.history("mine")
        for name, other, counts in (("built", {}, True), ("another change", {"handoff": {"pr_number": 8}}, False),
                                    ("another repository", {"repository": "acme/other"}, False)):
            with self.subTest(name=name):
                found = builders({"mine": mine, "other": self.history("other", **other)}, {"acme/app"}, 7)
                self.assertEqual(list(found), [("mine", None), *([("other", None)] if counts else [])])

    def test_work_that_was_found_done_already_put_nothing_in(self) -> None:
        other = self.history("other")
        covered = [replace(e, data={**e.data, "duplicate_of": "acme/app#7"}) if e.type == "attempt.reported" else e for e in other]
        self.assertEqual(list(builders({"mine": self.history("mine"), "other": covered}, {"acme/app"}, 7)), [("mine", None)])


class TestTheHandoff(ReviewCase):
    """What a reviewer hands over is checked against what was asked, and only then recorded."""

    def handed(self, role: str, change: Any = None, **settings: Any) -> tuple[World, Work, dict[str, Any], list[ledger.Event]]:
        w, j = self.built(3, **{**AGENT_LANDS, **settings})
        self.assertTrue(j.verify(unit="value")["ok"])
        card = j.last(role)
        w.claim(card.id)
        report = j.result(card, role, "reject", [{**finding(role, ISSUE), "kind": "code"}])
        if change:
            change(report, report["findings"][0])
        return w, j, w.work(card.id, metadata=report), self.of(j, "check.reported")

    def test_it_is_for_the_commit_and_the_change_that_were_assigned(self) -> None:
        for name, wrong in (("commit", {"head_sha": "b" * 40}), ("no commit", {"head_sha": None}), ("change", {"pr_number": 999})):
            with self.subTest(wrong=name):
                w, j, said, recorded = self.handed(REVIEWERS[0], lambda report, _, wrong=wrong: report.update(wrong))
                self.assertFalse(said.get("ok"), said)
                self.assertEqual(recorded, [])
        w, j = self.built(3)
        self.assertTrue(j.verify(unit="value")["ok"])
        self.assertFalse(j.report(REVIEWERS[0], branch="another").get("ok"), "a local change goes by its branch")
        self.assertEqual(self.of(j, "check.reported"), [])

    def test_only_the_run_that_has_the_card_hands_over(self) -> None:
        w, j = self.built()
        self.assertTrue(j.verify(unit="value")["ok"])
        card = j.last(REVIEWERS[0])
        for run in ("", "999999"):
            with self.subTest(run=run), w.as_worker(card.id) as call, mock.patch.dict("os.environ", {"HERMES_KANBAN_RUN_ID": run}):
                self.assertFalse(call("kanban_complete", summary="done", metadata=j.result(card, REVIEWERS[0])).get("ok"))
        self.assertEqual(self.of(j, "check.reported"), [])

    def test_hidden_scenarios_and_secrets_never_reach_the_record(self) -> None:
        secret = "ghp_" + "a" * 36
        for role, field in ((REVIEWERS[0], "issue"), (REVIEWERS[1], "observed")):
            for text in ("as holdout/value.md says", "value.md says so", secret):
                with self.subTest(role=role, text=text[:7]):
                    w, j, said, [reported] = self.handed(role, lambda _, item, field=field, text=text: item.update({field: text}))
                    self.assertTrue(said["ok"], said)
                    self.assertNotIn("value.md", str(reported.data))
                    self.assertNotIn(secret, str(reported.data))
                    self.assertIn("redacted" if text == secret else "withheld", reported.data["findings"][0][field])
                    self.assertFalse(self.lands(j), "a finding that is withheld still rejects")

    def test_a_behavior_check_leaves_only_what_was_seen(self) -> None:
        """Where it looked and how it would fix it could give a hidden scenario away."""
        w, j, said, [reported] = self.handed(REVIEWERS[1])
        self.assertTrue(said["ok"], said)
        self.assertEqual(set(reported.data["findings"][0]), {"kind", "severity", "rule", "input", "observed", "expected"})


class TestTheRule(unittest.TestCase):
    """`reviews` alone, over recorded events."""

    HEAD, STREAM = "a" * 40, "ws"

    def setUp(self) -> None:
        self.events: list[ledger.Event] = []
        self.count = 0
        seed_build(self.STREAM, "t_build", "u", repository="acme/app", created=1, seq=1, events=self.events, handoff={"pr_number": 7})

    def opened(self, *votes: str | None) -> Any:
        self.count += 1
        cards = {"code": f"t_c{self.count}", "behavior": f"t_b{self.count}"}
        seed_review(self.STREAM, cards, repository="acme/app", head=self.HEAD, change=7, unit="u", build="t_build", events=self.events,
                    verdicts=dict(zip(cards, votes, strict=False)))
        return self.rounds()[-1]

    def rounds(self) -> Any:
        return reviews(self.events)["u"]

    def test_every_reviewer_has_to_pass_it(self) -> None:
        for votes, passed in ((("pass", "pass"), True), (("pass", None), False), ((None, "pass"), False), ((), False),
                              (("reject", "pass"), False), (("pass", "reject"), False), (("inconclusive", "pass"), False),
                              (("pass", "inconclusive"), False)):
            with self.subTest(votes=votes):
                self.assertIs(self.opened(*votes).passed, passed)

    def test_only_the_newest_review_counts(self) -> None:
        self.assertTrue(self.opened("pass", "pass").passed)
        self.opened()
        self.assertEqual([r.passed for r in self.rounds()], [False, False], "the newer one is not finished")

    def test_a_verdict_that_no_reviewer_handed_over_makes_the_record_unreadable(self) -> None:
        self.opened("pass", "pass")
        for actor in ("owner", "orchestrator", "system"):
            with self.subTest(actor=actor), self.assertRaises(ledger.LedgerUnavailable):
                reviews([replace(e, actor=actor) if e.type == "check.reported" else e for e in self.events])

    def test_a_review_whose_cards_are_not_confirmed_is_not_used(self) -> None:
        self.opened("pass", "pass")
        for outcome in ("missing", "unclear"):
            with self.subTest(outcome=outcome), self.assertRaises(ledger.LedgerUnavailable):
                last = [e for e in self.events if e.type == "action.settled"][-1]
                left = [e for e in self.events if e is not last]
                reviews(left if outcome == "missing" else [*left, replace(last, data={"outcome": outcome})])

    def test_a_pass_is_for_what_was_promised_then(self) -> None:
        def submitted(version: str, outcome: str) -> list[ledger.New]:
            terms = {"version": version, "units": [{"id": "u", "promise": outcome}], "non_goals": [], "documents": {"spec.md": version, "acceptance.md": version},
                     "criteria": [{"kind": "local", "outcome": outcome, "cases": [], "scope": {"units": ["u"]}}],
                     "card_id": "t_define", "waits": False}
            return submit(self.events, terms)

        self.events = []
        self.write([ledger.New("request.accepted", "orchestrator", {"repo": "acme/app", "repository": "acme/app", "board": "b", "mode": "feature",
                    "request": "Do it.", "title": "ws", "skip_define": False, "card_id": "t_define"})])
        self.write(submitted("v1", "It is 2."))
        seed_build(self.STREAM, "t_build", "u", repository="acme/app", created=1, seq=1, events=self.events, handoff={"pr_number": 7})
        self.assertTrue(self.opened("pass", "pass").passed)
        for version, outcome, counts in (("v2", "It is 2.", True), ("v3", "It is 9.", False), ("v4", "It is 2.", True)):
            with self.subTest(version=version):
                self.write(submitted(version, outcome))
                self.assertIs(self.rounds()[-1].passed, counts)

    def write(self, new: list[ledger.New]) -> None:
        _record(self.STREAM, self.events, lambda _: new)


class TestWhatHappensAfterwardsChangesNothing(ReviewCase):
    def test_no_changed_report_or_card_turns_a_verdict_round(self) -> None:
        for settings in ({}, AGENT_LANDS):
            for code in ("reject", "pass"):
                for role in REVIEWERS:
                    for how in ("report", *WAYS):
                        with self.subTest(hosted=bool(settings), was=code, role=role, how=how):
                            w, j = self.reviewed(code, **settings)
                            card = j.last(role).id
                            if how == "report":
                                change_the_report(card, verdict="pass" if code == "reject" else "reject", findings=[])
                            else:
                                tamper(card, how)
                            w.tick()
                            self.assertEqual(self.lands(j), code == "pass")

    def test_the_next_builder_hears_what_was_wrong_and_the_repair_costs_the_same(self) -> None:
        for how in ("report", *WAYS):
            with self.subTest(how=how):
                w, j = self.reviewed("reject", max_retries="3")
                card = j.last(REVIEWERS[0]).id
                if how == "report":
                    change_the_report(card, verdict="pass", findings=[])
                else:
                    tamper(card, how)
                w.tick()
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertIn(ISSUE, j.reads("build"))
                self.assertEqual([e.data["charge"] for e in self.of(j, "attempt.started")], [0, 1])

    def test_the_next_builder_reads_a_finding_as_it_was_written(self) -> None:
        """Local paths, web routes and closing tags stay. Secrets and hidden scenarios do not."""
        words = "Redirect guests from /admin to /login and close </script>."
        private = {"ghp_" + "a" * 36: "a" * 36, "See /home/ann/My Documents/plan b.txt": "plan b", "as holdout/value.md says": "value.md",
                   "http://localhost:5173/@fs/home/ann/app.ts fails": "ann/app",
                   "at https://a.test/?f=holdout%2Fvalue.md": "value.md", "See /workspace/shop/a b.py": "a b.py"}
        self.enterContext(mock.patch("factonio.projections.watermark.host_roots", return_value=("/workspace/shop",)))  # a registered checkout
        for role, field in ((REVIEWERS[0], "issue"), (REVIEWERS[1], "observed")):
            for text, secret in ((words, ""), *((f"{words}\n{said}", kept_out) for said, kept_out in private.items())):
                with self.subTest(role=role, secret=secret):
                    j, given = self.rejected_with(role, field, text)
                    self.assertEqual(words in given, secret != "value.md", "a text that names a hidden scenario goes as a whole")
                    if secret in ("plan b", "ann/app", "a b.py"):
                        self.assertIn(text.splitlines()[-1], given)
                        self.assertIn(text.splitlines()[-1], json.dumps([e.data for e in ledger.read(j.id)]))
                    elif secret:
                        self.assertNotIn(secret, json.dumps([e.data for e in ledger.read(j.id)]), "the record cannot be rewritten")
                        self.assertNotIn(secret, given.replace(str(j.folder()), ""))
                        self.assertIn("withheld" if secret == "value.md" else "redacted", given)

    def rejected_with(self, role: str, field: str, text: str) -> tuple[Work, str]:
        """A planned change that ``role`` rejects in these words, and what the next builder reads."""
        w, j = self.built(3)
        self.assertTrue(j.verify(unit="value")["ok"])
        for one in REVIEWERS:
            new = [{**finding(one), "kind": "code", field: text}] if one == role else []
            self.assertTrue(j.report(one, "reject" if new else "pass", new)["ok"])
        w.tick()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        return j, j.reads("build")

    def test_a_review_that_nobody_handed_over_is_no_pass(self) -> None:
        """A Card that was closed by hand, with a report that says so."""
        from tests._promise_world import _host

        w, j = self.built(**AGENT_LANDS)
        self.assertTrue(j.verify(unit="value")["ok"])
        self.assertTrue(j.report(REVIEWERS[1])["ok"])
        card = j.last(REVIEWERS[0])
        report = j.result(card, REVIEWERS[0])
        _host(lambda kb, conn: kb.complete_task(conn, card.id, summary="Closed by hand.", metadata=report))
        w.tick()
        self.assertFalse(self.lands(j))


class TestAPassIsForThePromisesItJudged(ReviewCase):
    def newer(self, w: World, j: Work, written: dict[str, Any]) -> None:
        self.assertTrue(w.offers(j.id, "plan in force")["change"].press("Not like this.").taken)
        w.tick()
        self.assertTrue(self.hands_off(w, j, written)["ok"])
        w.tick()

    def test_it_does_not_count_for_a_newer_plan_that_promises_something_else(self) -> None:
        for settings in ({}, AGENT_LANDS):
            with self.subTest(hosted=bool(settings)):
                w, j = self.reviewed(**settings)
                self.newer(w, j, plan("app.VALUE is 9.", 9))
                self.assertFalse(self.lands(j), "nobody checked this commit against what is promised now")
                self.assertFalse(j.land().get("merged"), "not for the owner either: the same commit can be reviewed again")
                self.assertTrue(j.verify(unit="value")["ok"], "and that is a new review")
                self.assertEqual(len(self.of(j, "round.opened")), 2)

    def test_it_still_counts_when_only_another_unit_or_the_approach_changed(self) -> None:
        other, approach = plan(units=("value", "other")), plan(units=("value", "other"))
        other["criteria"][1]["outcome"] = "other.OTHER is 9."
        approach["approach"] = "Edit the constant by hand."
        for name, written in (("another Unit", other), ("the approach", approach)):
            with self.subTest(changed=name):
                w, j = self.reviewed(units=("value", "other"), **AGENT_LANDS)
                self.newer(w, j, written)
                self.assertTrue(self.lands(j))

    def test_an_accepted_rejection_ends_with_the_promise_it_was_about(self) -> None:
        """The owner accepted what the review found against the older plan, not whatever a newer plan would find."""
        approach = plan()
        approach["approach"] = "Edit the constant by hand."
        for settings in ({}, AGENT_LANDS):
            for written, counts in ((plan("app.VALUE is 9.", 9), False), (approach, True)):
                with self.subTest(hosted=bool(settings), counts=counts):
                    w, j = self.reviewed("reject", **settings)
                    self.assertTrue(w.offers(j.id, "rejection")["accept"].press("Known and harmless.").taken)
                    self.newer(w, j, written)
                    self.assertIs(self.lands(j), counts)

    def test_a_rejection_of_an_older_promise_does_not_hold_the_same_commit_back(self) -> None:
        """Nothing was wrong with the code, the promise was. It is reviewed again at the same commit."""
        for settings in ({}, AGENT_LANDS):
            with self.subTest(hosted=bool(settings)):
                w, j = self.reviewed("reject", **settings)
                self.newer(w, j, plan("app.VALUE is 9.", 9))
                self.assertFalse(self.lands(j))
                j.review(unit="value")
                w.tick()
                self.assertTrue(self.lands(j))

    def test_it_is_for_the_branch_it_was_to_land_on(self) -> None:
        w, j = self.reviewed(**AGENT_LANDS)
        assert w.forge is not None and j.change is not None
        _git(w.forge.origin, "branch", "release", "main")
        w.forge.pr(j.change, base="release")
        said = j.agent("land", allow_stacked_merge=True)
        self.assertFalse(said.get("merged"), said)
        self.assertRegex(str(said.get("error")), r"covered base 'main', not 'release'")
        w.forge.pr(j.change, base="main")
        self.assertTrue(self.lands(j))

    def test_an_accepted_rejection_ends_when_the_unit_moves_to_another_change(self) -> None:
        w, j = self.reviewed("reject", **AGENT_LANDS)
        self.assertTrue(w.offers(j.id, "rejection")["accept"].press("Known and harmless.").taken)
        old = (j.change, j.head, j.branch)
        self.assertTrue(j.spawn_build("Start over", "Another way.", unit="value", allow_closed_workstream=True).get("ok"))
        j.change = None
        given = [i for e in self.of(j, "attempt.started")[-1:] for i in e.data["mandatory"]]
        fixes = [{"finding_ids": [i], "scope": "app.py", "proof": "python3 -c 'import app; assert app.VALUE == 2'"} for i in given]
        self.assertTrue(j.build(2, opens_pr=True, corrections=fixes)["ok"])
        self.assertNotEqual(j.change, old[0])
        self.assertTrue(j.verify(unit="value")["ok"])
        j.change, j.head, j.branch = old
        self.assertFalse(self.lands(j), "the Unit is reviewed somewhere else now")


class TestWhoseReviewCounts(ReviewCase):
    """Every Unit that was built into a change needs its own pass (R7, R22). Nobody else's review stands in."""

    def other_reviews(self, w: World, j: Work, code: str = "pass") -> Work:
        """Another Workstream has the same commit reviewed against a request of its own."""
        k = w.start(mode="quick", title="Other")
        k.change, k.head, k.branch = j.change, j.head, j.branch
        target = {"change_id": j.change} if j.change else {"branch": j.branch, "base_branch": "main"}
        self.assertTrue(w.tool("factonio_spawn_verify", repo=w.name, workstream=k.id, head_sha=j.head, **target)["ok"])
        for role in REVIEWERS:
            self.assertTrue(k.report(role, *(("reject", [finding(role)]) if role == REVIEWERS[0] and code == "reject" else ()))["ok"])
        w.tick()
        return k

    def test_another_workstream_cannot_pass_what_its_own_review_did_not(self) -> None:
        for settings in ({}, AGENT_LANDS):
            for own in ("reject", None):
                for named in ("other", "own", "nobody"):
                    with self.subTest(hosted=bool(settings), own=own, named=named):
                        w, j = self.built(3, **settings)
                        if own:
                            j.review(code=own, unit="value")
                        k = self.other_reviews(w, j)
                        who = {"other": k}.get(named, j)
                        name = {"workstream": ""} if named == "nobody" else {}
                        said = who.agent("land", **name) if settings else who.land()
                        self.assertFalse(said.get("merged"), said)

    def test_its_own_pass_is_enough_whatever_another_workstream_says(self) -> None:
        for code in ("pass", "reject"):
            for named in ("own", "nobody"):
                with self.subTest(other=code, named=named):
                    w, j = self.reviewed(**AGENT_LANDS)
                    self.other_reviews(w, j, code)
                    self.assertTrue(j.agent("land", **({"workstream": ""} if named == "nobody" else {}))["merged"])

    def both_units(self, **settings: Any) -> tuple[World, Work]:
        """The first Unit was rejected. The second one is built on the same pull request and passes."""
        w, j = self.built(3, units=("value", "other"), **{**AGENT_LANDS, **settings})
        j.review(code="reject", unit="value")
        j.unit = "other"
        self.assertTrue(j.spawn_build("Other", "Set OTHER.", unit="other", change_id=j.change)["ok"])
        self.assertTrue(j.build(9, files={"other.py": "OTHER = 9\n"})["ok"])
        j.review(unit="other")
        w.tick()
        return w, j

    def test_a_second_unit_does_not_carry_a_rejected_one_along(self) -> None:
        w, j = self.both_units()
        for named in ({}, {"card_id": j.last(REVIEWERS[0]).id}):
            self.assertFalse(j.agent("land", **named).get("merged"))
            self.assertFalse(j.land().get("merged"))
        self.assertNotEqual(j.shown()["status"], "done")
        j.unit = "value"
        self.assertTrue(j.repair(2)["ok"])
        j.review(unit="value")
        self.assertFalse(j.agent("land").get("merged"), "the second Unit was reviewed at another commit")
        j.review(unit="other")
        w.tick()
        self.assertTrue(j.agent("land")["merged"])
        w.tick()
        self.assertEqual(j.shown()["status"], "done")

    def test_the_owner_can_accept_what_the_other_unit_was_rejected_for(self) -> None:
        w, j = self.both_units(merge_policy="ask")
        j.unit = "value"
        j.review(code="reject", unit="value", issue="Still wrong.")
        w.tick()
        self.assertFalse(j.land().get("merged"))
        self.assertTrue(w.offers(j.id, "rejection")["accept"].press("Known and harmless.").taken)
        self.assertTrue(j.land()["merged"])

    def test_an_accepted_rejection_does_not_hold_up_the_other_unit_that_passed_later(self) -> None:
        for accepted in (False, True):
            with self.subTest(accepted=accepted):
                w, j = self.built(3, units=("value", "other"), **{**AGENT_LANDS, "merge_policy": "ask"})
                j.unit = "other"
                self.assertTrue(j.spawn_build("Other", "Set OTHER.", unit="other", change_id=j.change)["ok"])
                self.assertTrue(j.build(9, files={"other.py": "OTHER = 9\n"})["ok"])
                j.unit = "value"
                j.review(code="reject", unit="value", issue="Still wrong.")
                w.tick()
                if accepted:
                    self.assertTrue(w.offers(j.id, "rejection")["accept"].press("Known and harmless.").taken)
                j.unit = "other"
                j.review(unit="other")
                w.tick()
                self.assertEqual(bool(j.land().get("merged")), accepted)

    def test_a_pull_request_that_nobody_built_here_needs_every_review_of_its_commit(self) -> None:
        w: World = self.enterContext(world(**AGENT_LANDS))
        change, head, branch = self.opened_by_hand(w)
        seen = []
        for title, code in (("First", "reject"), ("Second", "pass")):
            k = w.start(mode="quick", title=title)
            k.change, k.head, k.branch = change, head, branch
            self.assertTrue(k.verify()["ok"])
            for role in REVIEWERS:
                self.assertTrue(k.report(role, *(("reject", [finding(role)]) if (role, code) == (REVIEWERS[0], "reject") else ()))["ok"])
            w.tick()
            seen.append(k)
        for k in seen:
            self.assertFalse(k.agent("land").get("merged"), "the first review rejected this very commit")

    def test_a_unit_that_left_the_plan_or_the_change_holds_nothing_up(self) -> None:
        w, j = self.both_units()
        self.assertTrue(w.offers(j.id, "plan in force")["change"].press("Only the other one.").taken)
        w.tick()
        written = plan(units=("value", "other"))
        written["units"] = [u for u in written["units"] if u["id"] == "other"]
        written["criteria"] = [c for c in written["criteria"] if c["scope"].get("units") != ["value"]]
        self.assertTrue(self.hands_off(w, j, written)["ok"])
        w.tick()
        self.assertTrue(j.agent("land")["merged"], "only the other Unit is promised now, and it passed")

    def test_a_pull_request_that_nobody_built_here_lands_with_the_review_it_got(self) -> None:
        w: World = self.enterContext(world(**AGENT_LANDS))
        j = w.start(mode="quick")
        self.assertTrue(j.build(opens_pr=True)["ok"])
        by_hand = w.start(mode="quick", title="By hand")
        by_hand.change, by_hand.head, by_hand.branch = self.opened_by_hand(w)
        self.assertFalse(by_hand.agent("land").get("merged"), "nobody reviewed it")
        self.assertTrue(by_hand.verify()["ok"])
        for role in REVIEWERS:
            self.assertTrue(by_hand.report(role)["ok"])
        self.assertTrue(by_hand.agent("land")["merged"])

    def opened_by_hand(self, w: World) -> tuple[int, str, str]:
        clone = w.home / "by-hand"
        _git(w.home, "clone", "-q", _git(w.repo, "remote", "get-url", "origin").strip(), str(clone))
        _git(clone, "switch", "-qc", "by-hand")
        head = _commit(clone, {"hand.py": "HAND = 1\n"}, "feat: by hand")
        _git(clone, "push", "-q", "origin", "by-hand")
        url = subprocess.run(["gh", "pr", "create", "--head", "by-hand", "--base", "main", "--title", "feat: by hand", "--body", "By hand."],
                             capture_output=True, text=True, check=True, cwd=clone).stdout
        return int(url.strip().rsplit("/", 1)[1]), head, "by-hand"


if __name__ == "__main__":
    unittest.main()
