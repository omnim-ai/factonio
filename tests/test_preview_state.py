"""Publish preview state: the pure transitions (`TestGenerationCore`, `TestRecoveryCore`), the strict record
(`TestSchemaCore`), the private store under real processes (`TestGenerationStore`, `TestRecoveryStore`,
`TestStoreSafety`) and what a batch hands its verification rules (`TestVerifyIndex`, `TestVerifyFactsCore`)."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config import preview_store as ps  # noqa: E402
from factonio.repos import round_scope  # noqa: E402
from factonio.repos.verify_index import TrailRows, VerifyIndex  # noqa: E402
from factonio.verification import preview as pv  # noqa: E402
from factonio.verification.rounds import SubjectClaim  # noqa: E402
from factonio.verification.verify_facts import VerifyFacts  # noqa: E402

REF = pv.UnitRef("acme/svc", "acme-svc-w", "unit-one")
DIGEST = "d" * 64
GRANTED = (DIGEST,)
URL = "https://review.example/items/42"
A, B, C = "a" * 32, "b" * 32, "c" * 32


def candidate(head: str = "1", **over: Any) -> pv.Candidate:
    return pv.Candidate(**{"unit_key": "local:feat/x", "build": "t_1", "branch": "feat/x", "base": "main",
                           "head_sha": head * 40, "approval_digest": DIGEST, "kind": "live", **over})


ARTIFACT = pv.Artifact("out/my report.md", "text", 12, "e" * 64, ((1, 2), (1, 3), (1, 4)))
OLD, NEW = candidate("1"), candidate("2")


def started(review: Optional[pv.Review] = None, cand: pv.Candidate = OLD, preview_id: str = A) -> pv.Review:
    review = review or pv.Review(REF)
    return pv.start(review, cand, version=review.slot_version, preview_id=preview_id, granted=GRANTED)


def get(review: pv.Review, preview_id: str = A) -> pv.Attempt:
    found = review.find(preview_id)
    assert found is not None
    return found


def ready(review: Optional[pv.Review] = None, cand: pv.Candidate = OLD, preview_id: str = A) -> pv.Review:
    review = started(review, cand, preview_id)
    return pv.complete(review, preview_id, job=get(review, preview_id).job, granted=GRANTED, url=URL)


def stopped(review: Optional[pv.Review] = None, granted: Any = GRANTED) -> pv.Review:
    review = review or ready()
    return pv.stop(review, A, version=get(review).version, granted=granted)


def cleaned(review: pv.Review, error: Optional[str] = None, preview_id: str = A, granted: Any = GRANTED) -> pv.Review:
    return pv.finish_cleanup(review, preview_id, job=get(review, preview_id).job, error=error, granted=granted)


def failed_start(granted: Any = GRANTED) -> pv.Review:
    review = started()
    return pv.fail_start(review, A, job=get(review).job, error="boom", granted=granted)


def offers(review: pv.Review, preview_id: Optional[str] = A, cand: Optional[pv.Candidate] = OLD,
           granted: Any = GRANTED) -> dict[str, Optional[str]]:
    return pv.allowed_actions(review, get(review, preview_id) if preview_id else None, cand, granted)


class CoreCase(unittest.TestCase):
    def refused(self, code: str, call: Callable[[], Any]) -> None:
        with self.assertRaises(pv.PreviewRefused) as caught:
            call()
        self.assertEqual((caught.exception.code, str(caught.exception)), (code, pv.REFUSALS[code]))


class TestGenerationCore(CoreCase):
    def test_a_start_is_observable_then_ready_with_its_own_pins(self):
        review = started()
        a = get(review)
        self.assertEqual((pv.Review(REF).state, review.state, a.candidate, a.url), ("idle", "starting", OLD, None))
        self.assertEqual((review.generation, review.slot_version, a.version, a.job), (1, 1, 1, 1))
        done = ready()
        self.assertEqual((done.state, get(done).url, done.generation, get(done).version, get(done).job),
                         ("ready", URL, 2, 2, 1))
        art = started(cand=candidate(kind="artifact"))
        art = pv.complete(art, A, job=1, granted=GRANTED, artifact=ARTIFACT)
        self.assertEqual(get(art).artifact, ARTIFACT)

    def test_only_one_start_wins_a_slot(self):
        review = started()
        self.refused("stale", lambda: pv.start(review, OLD, version=0, preview_id=B, granted=GRANTED))
        for version in (True, 1.0, "1", None):
            self.refused("stale", lambda v=version: pv.start(review, OLD, version=v, preview_id=B, granted=GRANTED))
        for busy in (review, ready()):
            self.refused("active", lambda r=busy: started(r, NEW, B))
        with self.assertRaises(ValueError):
            started(cleaned(stopped()), preview_id=A)  # an id is never reused

    def test_a_replayed_action_is_stale(self):
        review = ready()
        after = stopped(review)
        self.refused("stale", lambda: pv.stop(after, A, version=get(review).version, granted=GRANTED))
        self.refused("stale", lambda: pv.stop(review, B, version=get(review).version, granted=GRANTED))
        self.refused("stale", lambda: pv.stop(started(), A, version=True, granted=GRANTED))
        self.refused("not_allowed", lambda: pv.stop(after, A, version=get(after).version, granted=GRANTED))

    def test_stop_withdraws_the_result_at_once_and_fences_the_running_start(self):
        for review in (started(), ready()):
            job = get(review).job
            after = stopped(review)
            a = get(after)
            self.assertEqual((after.state, after.current, a.state, a.url, a.start_error), ("idle", None, "cleaning", None, None))
            self.assertGreater(a.job, job)
            self.refused("stale", lambda r=after, j=job: pv.complete(r, A, job=j, granted=GRANTED, url=URL))
            self.refused("stale", lambda r=after, j=job: pv.fail_start(r, A, job=j, error="late", granted=GRANTED))
            self.refused("stale", lambda r=after, j=job: pv.finish_cleanup(r, A, job=j, error=None, granted=GRANTED))
            self.assertEqual(cleaned(after).state, "closed")

    def test_a_result_is_reported_once_by_the_running_job_only(self):
        review = started()
        for job in (2, 0, True):
            self.refused("stale", lambda j=job: pv.complete(review, A, job=j, granted=GRANTED, url=URL))
        self.refused("stale", lambda: pv.complete(review, B, job=1, granted=GRANTED, url=URL))
        self.refused("stale", lambda: pv.complete(ready(), A, job=1, granted=GRANTED, url=URL))
        for bad in ({}, {"url": URL, "artifact": ARTIFACT}, {"artifact": ARTIFACT}):
            with self.assertRaises(ValueError):
                pv.complete(review, A, job=1, granted=GRANTED, **bad)

    def test_a_late_cleanup_report_cannot_settle_the_next_cleanup_run(self):
        first = stopped()
        again = cleaned(first, "no")
        again = pv.retry_cleanup(again, A, version=get(again).version, granted=GRANTED)
        for error in (None, "no"):
            self.refused("stale", lambda e=error: pv.finish_cleanup(again, A, job=get(first).job, error=e, granted=GRANTED))
        self.assertEqual(cleaned(again).state, "closed")

    def test_an_older_cleanup_never_touches_a_newer_review(self):
        both = ready(cleaned(stopped(), "no"), NEW, B)
        self.assertEqual((both.state, get(both, A).state), ("ready", "cleanup_failed"))
        pins = (both.slot_version, both.current)
        moving = pv.retry_cleanup(both, A, version=get(both).version, granted=GRANTED)
        done = cleaned(moving)
        self.assertEqual((done.slot_version, done.current, done.cleanup), (*pins, ()))
        self.assertGreater(done.generation, moving.generation)
        # The newer one is stopped while the older one is still owed.
        two = pv.stop(both, B, version=get(both, B).version, granted=GRANTED)
        self.assertEqual({a.preview_id: a.state for a in two.cleanup}, {A: "cleanup_failed", B: "cleaning"})
        self.assertEqual(get(two, A), get(both, A))
        self.assertEqual([a.preview_id for a in cleaned(two, preview_id=B).cleanup], [A])

    def test_a_settled_attempt_fills_only_an_empty_or_closed_slot(self):
        closed = cleaned(stopped())
        self.assertEqual((closed.state, closed.cleanup, closed.slot_version), ("closed", (), closed.generation))
        two = pv.retire(ready(cleaned(stopped(), "no"), NEW, B), B, granted=GRANTED)
        two = cleaned(two, preview_id=B)
        two = pv.retry_cleanup(two, A, version=get(two).version, granted=GRANTED)
        self.assertEqual((get(cleaned(two)).state, len(cleaned(two).attempts)), ("closed", 1))
        # A newer revision's failed start keeps its retry when the older cleanup ends.
        mixed = started(cleaned(stopped(), "no"), NEW, B)
        mixed = cleaned(pv.fail_start(mixed, B, job=get(mixed, B).job, error="boom", granted=GRANTED), preview_id=B)
        mixed = cleaned(pv.retry_cleanup(mixed, A, version=get(mixed).version, granted=GRANTED))
        self.assertEqual((mixed.state, mixed.current and mixed.current.preview_id, mixed.cleanup), ("failed", B, ()))

    def test_retirement_is_idempotent_and_names_one_attempt(self):
        review = ready()
        self.assertEqual(get(pv.retire(review, A, granted=GRANTED)).state, "cleaning")
        for same in (review, stopped(), cleaned(stopped()), cleaned(stopped(), "no")):
            self.assertIs(pv.retire(same, B, granted=GRANTED), same)
        for ending in (stopped(), cleaned(stopped()), cleaned(stopped(), "no"), stopped(granted=())):
            self.assertIs(pv.retire(ending, A, granted=GRANTED), ending)

    def test_binding_the_port_keeps_the_owners_pin_and_happens_once(self):
        review = started()
        bound = pv.bind_port(review, A, job=1, port=4100)
        self.assertEqual((get(bound).port, bound.generation, get(bound).version), (4100, 2, 1))
        self.assertEqual(get(pv.stop(bound, A, version=1, granted=GRANTED)).port, 4100)
        self.refused("not_allowed", lambda: pv.bind_port(bound, A, job=1, port=4101))
        self.refused("stale", lambda: pv.bind_port(ready(), A, job=1, port=4100))
        for port in (None, 0, 65536, True, "80"):
            with self.assertRaises(ValueError):
                pv.bind_port(review, A, job=1, port=port)

    def test_material_is_shown_only_while_current_approved_and_on_the_live_head(self):
        review = ready()
        show = {"head_sha": OLD.head_sha, "granted": GRANTED}
        self.assertEqual(pv.shown_material(review, A, **show), review.current)
        for hidden in (started(), stopped(), cleaned(stopped()), pv.Review(REF)):
            self.assertIsNone(pv.shown_material(hidden, A, **show))
        self.assertIsNone(pv.shown_material(review, B, **show))
        self.assertIsNone(pv.shown_material(review, A, head_sha=NEW.head_sha, granted=GRANTED))
        self.assertIsNone(pv.shown_material(review, A, head_sha=OLD.head_sha, granted=()))


class TestRecoveryCore(CoreCase):
    def test_a_failed_start_is_cleaned_before_it_offers_a_retry(self):
        cleaning = failed_start()
        self.assertEqual((cleaning.state, get(cleaning).state, get(cleaning).start_error), ("idle", "cleaning", "boom"))
        self.assertEqual(offers(cleaning), {})
        self.refused("cleanup_pending", lambda: pv.retry(cleaning, OLD, failed_id=A, version=get(cleaning).version,
                                                         preview_id=B, granted=GRANTED))
        failed = cleaned(cleaning)
        self.assertEqual((failed.state, get(failed).start_error, failed.cleanup), ("failed", "boom", ()))
        self.assertEqual(offers(failed), {"retry": None})
        self.refused("not_allowed", lambda: started(failed, OLD, B))
        again = pv.retry(failed, OLD, failed_id=A, version=get(failed).version, preview_id=B, granted=GRANTED)
        self.assertEqual((again.state, [a.preview_id for a in again.attempts]), ("starting", [B]))
        self.refused("stale", lambda: pv.retry(again, OLD, failed_id=A, version=get(failed).version, preview_id=C,
                                               granted=GRANTED))
        with self.assertRaises(ValueError):
            pv.fail_start(started(), A, job=1, error=None, granted=GRANTED)

    def test_a_retry_is_for_the_same_revision_and_a_new_one_starts_afresh(self):
        failed = cleaned(failed_start())
        for other in (NEW, candidate(branch="feat/y")):
            self.assertEqual(offers(failed, cand=other), {"start": None})
            self.refused("not_allowed", lambda c=other: pv.retry(failed, c, failed_id=A, version=get(failed).version,
                                                                 preview_id=B, granted=GRANTED))
        self.assertEqual(started(failed, NEW, B).state, "starting")
        closed = cleaned(stopped())
        self.refused("not_allowed", lambda: pv.retry(closed, OLD, failed_id=A, version=get(closed).version,
                                                     preview_id=B, granted=GRANTED))

    def test_a_cleanup_problem_blocks_its_own_revision_only(self):
        stuck = cleaned(failed_start(), "no")
        a = get(stuck)
        self.assertEqual((a.state, a.start_error, a.cleanup_error), ("cleanup_failed", "boom", "no"))
        self.assertEqual(offers(stuck), {"retry-cleanup": None})
        self.assertEqual(offers(stuck, None), {"start": "cleanup_pending"})
        self.refused("cleanup_pending", lambda: started(stuck, OLD, B))
        self.refused("cleanup_pending", lambda: started(stuck, candidate(build="t_2", unit_key="pr:1"), B))
        self.assertEqual(offers(stuck, None, NEW), {"start": None})
        self.assertEqual(started(stuck, NEW, B).cleanup, (a,))
        again = pv.retry_cleanup(stuck, A, version=a.version, granted=GRANTED)
        self.assertEqual((get(again).state, get(again).cleanup_error, get(again).start_error), ("cleaning", None, "boom"))
        self.refused("stale", lambda: pv.retry_cleanup(again, A, version=a.version, granted=GRANTED))
        self.assertEqual(cleaned(again).state, "failed")

    def test_retiring_a_failed_start_withdraws_its_retry(self):
        self.assertEqual(pv.retire(cleaned(failed_start()), A, granted=GRANTED).state, "closed")
        cleaning = failed_start()
        retired = pv.retire(cleaning, A, granted=GRANTED)
        self.assertEqual((get(retired).job, get(retired).start_error), (get(cleaning).job, None))
        self.assertGreater(get(retired).version, get(cleaning).version)
        done = pv.finish_cleanup(retired, A, job=get(cleaning).job, error=None, granted=GRANTED)
        self.assertEqual((done.state, get(done).start_error), ("closed", None))
        other = pv.retire(started(cleaned(failed_start(), "no"), NEW, B), A, granted=GRANTED)
        self.assertEqual((get(other).state, get(other).cleanup_error, other.state), ("cleanup_failed", "no", "starting"))
        # What the owner may do is unchanged, so are its pins.
        stuck = cleaned(failed_start(), "no")
        kept = pv.retire(stuck, A, granted=GRANTED)
        self.assertEqual(get(kept), replace(get(stuck), start_error=None))
        self.assertEqual(cleaned(pv.retry_cleanup(kept, A, version=get(stuck).version, granted=GRANTED)).state, "closed")

    def test_revoked_approval_blocks_without_cleaning(self):
        for review in (started(), ready(), stopped(), cleaned(stopped(), "no"), failed_start()):
            before = get(review)
            blocked = pv.revoke(review, granted=("f" * 64,))
            a = get(blocked)
            self.assertEqual((a.state, a.url, a.cleanup_error, blocked.current), ("cleanup_blocked", None, None, None))
            self.assertEqual(a.start_error, before.start_error)
            self.refused("stale", lambda r=blocked, j=before.job: pv.finish_cleanup(r, A, job=j, error=None, granted=GRANTED))
            self.assertIs(pv.revoke(blocked, granted=()), blocked)
            self.assertIs(pv.revoke(review, granted=GRANTED), review)
        for settled in (cleaned(failed_start()), cleaned(stopped()), pv.Review(REF)):
            self.assertIs(pv.revoke(settled, granted=()), settled)

    def test_revocation_spares_a_newer_review_under_another_approval(self):
        other = candidate("2", approval_digest="f" * 64)
        both = pv.start(cleaned(stopped(), "no"), other, version=stopped().generation, preview_id=B, granted=("f" * 64,))
        after = pv.revoke(both, granted=("f" * 64,))
        self.assertEqual((after.current, get(after).state), (both.current, "cleanup_blocked"))

    def test_only_durable_facts_end_a_review(self):
        # The old revision is owed a cleanup, the new one is starting.
        both = started(stopped(ready(cand=candidate("1", build="t_2"))), candidate("2", build="t_3"), B)
        old, order = ("feat/x", "1" * 40), {"t_1": 0, "t_2": 1, "t_3": 2, "t_4": 3}

        def verified(build: str, branch: Optional[str], head: str, builds: Any = order, then: Any = ()) -> pv.Lifecycle:
            return pv.Lifecycle(verified=[pv.Verified(build, branch, head * 40), *then], builds=builds)

        back = [pv.Verified("t_4", "feat/x", "2" * 40)]  # the newest Build returned to what is reviewed

        for facts, over in (
                (pv.Lifecycle(), ()), (pv.Lifecycle(closed=True, builds=order), (B, A)),
                (pv.Lifecycle(closed=True), ()), (pv.Lifecycle(closed=True, builds={"t_3": 0}), (B,)),  # another board's
                (verified("t_3", "feat/x", "2"), (A,)),
                (verified("t_4", "feat/y", "2"), (B, A)), (verified("t_4", None, "3"), (B, A)),
                (verified("t_4", None, "2"), (A,)),  # the same revision, delivered as a Change
                (verified("t_3", "feat/x", "3"), (B, A)),  # the same Build delivered again
                (verified("t_1", "feat/y", "3"), ()), (verified("t_2", "feat/x", "1"), ()),  # older than what is reviewed
                (verified("t_4", "feat/y", "3", {}), ()), (verified("t_4", "feat/y", "3", {"t_3": 2, "t_4": 3}), (B,)),
                (verified("t_3", "feat/y", "3", then=back), (B, A)), (verified("t_4", None, "3", then=back), (B, A)),
                (verified("t_3", "feat/x", "2", then=back), (A,)), (verified("t_1", "feat/y", "3", then=back), (A,)),
                (pv.Lifecycle(published={old}), (A,)),
                (pv.Lifecycle(published={("feat/y", "1" * 40)}), ()),
                (pv.Lifecycle(heads={"feat/x": "3" * 40}), ()),  # a moved branch alone ends nothing
                (pv.Lifecycle(published={("feat/x", "3" * 40)}, heads={"feat/x": "3" * 40}), (B, A)),
                (pv.Lifecycle(published={("feat/x", "3" * 40)}, heads={"feat/x": "2" * 40}), ())):
            self.assertEqual(pv.ended(both, facts), over, facts)

    def test_reconciling_twice_changes_nothing_more(self):
        both = started(cleaned(stopped(), "no"), NEW, B)
        self.assertIs(pv.reconcile(both, (), granted=GRANTED), both)
        once = pv.reconcile(both, (B,), granted=GRANTED)
        self.assertEqual((get(once).state, get(once, B).state), ("cleanup_failed", "cleaning"))
        self.assertIs(pv.reconcile(once, (B, A), granted=GRANTED), once)
        blocked = pv.reconcile(both, (B,), granted=())
        self.assertEqual({a.state for a in blocked.attempts}, {"cleanup_blocked"})
        self.assertEqual(blocked, pv.reconcile(both, (B,), granted=()))  # the same versions, so served pins hold
        two = started(cleaned(failed_start(), "no"), NEW, B)
        ended, cleanup = (pv.reconcile(two, over, granted=()) for over in ((B, A), ()))  # with and without the facts
        self.assertEqual([get(ended, i).version for i in (A, B)], [get(cleanup, i).version for i in (A, B)])

    def test_settled_owes_and_shows_nothing(self):
        a = pv.settled(get(cleaned(failed_start(), "no")), 9)
        self.assertEqual((a.state, a.version, a.start_error, a.cleanup_error), ("closed", 9, None, None))
        a = pv.settled(get(ready()), 9, start_error="boom")
        self.assertEqual((a.state, a.url, a.start_error), ("failed", None, "boom"))

    def test_every_job_report_without_approval_ends_blocked(self):
        review = started()
        late = pv.complete(review, A, job=1, granted=(), url=URL)
        for blocked in (late, stopped(granted=()), failed_start(()), cleaned(stopped(), "no", granted=()),
                        pv.recover(review, A, job=1, granted=())):
            self.assertEqual((get(blocked).state, get(blocked).url, get(blocked).cleanup_error),
                             ("cleanup_blocked", None, None))
        self.assertEqual(cleaned(stopped(), granted=()).state, "closed")  # it did clean up

    def test_blocked_cleanup_needs_its_own_approval_back(self):
        blocked = stopped(granted=())
        version = get(blocked).version
        self.assertEqual(offers(blocked, granted=()), {"retry-cleanup": "approval_missing", "clear": None})
        for granted in ((), ("f" * 64,)):
            self.refused("approval_missing", lambda g=granted: pv.retry_cleanup(blocked, A, version=version, granted=g))
        self.assertEqual(offers(cleaned(stopped(), "no"), granted=()), {"retry-cleanup": "approval_missing"})
        restored = pv.retry_cleanup(blocked, A, version=version, granted=("f" * 64, DIGEST))
        self.assertEqual((get(restored).state, cleaned(restored).state), ("cleaning", "closed"))

    def test_clear_closes_only_a_blocked_entry_after_explicit_confirmation(self):
        blocked = pv.revoke(failed_start(), granted=())
        version = get(blocked).version
        for confirm in (False, None, 1, "true"):
            self.refused("confirmation_required", lambda c=confirm: pv.clear(blocked, A, version=version, confirm=c))
        self.refused("stale", lambda: pv.clear(blocked, A, version=version - 1, confirm=True))
        done = pv.clear(blocked, A, version=version, confirm=True)
        self.assertEqual((done.state, get(done).start_error, done.cleanup), ("closed", None, ()))
        self.refused("approval_missing", lambda: pv.start(done, OLD, version=done.slot_version, preview_id=B, granted=()))
        for review in (started(), ready(), stopped(), cleaned(stopped(), "no"), cleaned(failed_start()), done):
            self.refused("not_allowed", lambda r=review: pv.clear(r, A, version=get(r).version, confirm=True))

    def test_a_dead_job_is_uncertain_and_replays_nothing(self):
        lost = pv.recover(started(), A, job=1, granted=GRANTED)
        a = get(lost)
        self.assertEqual((lost.state, a.state, a.url, a.start_error, a.cleanup_error),
                         ("idle", "cleanup_failed", None, pv.INTERRUPTED, pv.INTERRUPTED))
        self.assertEqual((offers(lost), offers(lost, None)), ({"retry-cleanup": None}, {"start": "cleanup_pending"}))
        self.refused("stale", lambda: pv.complete(lost, A, job=1, granted=GRANTED, url=URL))
        self.refused("stale", lambda: pv.recover(lost, A, job=1, granted=GRANTED))
        self.refused("stale", lambda: pv.recover(ready(), A, job=1, granted=GRANTED))
        self.refused("stale", lambda: pv.recover(started(), B, job=1, granted=GRANTED))
        for cleaning, start_error in ((stopped(), None), (failed_start(), "boom")):
            job = get(cleaning).job
            self.refused("stale", lambda r=cleaning, j=job: pv.recover(r, A, job=j - 1, granted=GRANTED))
            a = get(pv.recover(cleaning, A, job=job, granted=GRANTED))
            self.assertEqual((a.state, a.start_error, a.cleanup_error), ("cleanup_failed", start_error, pv.INTERRUPTED))
        self.assertEqual(get(pv.recover(started(), A, job=1, granted=())).start_error, pv.INTERRUPTED)

    def test_actions_follow_state_candidate_and_approval(self):
        empty = pv.Review(REF)
        self.assertEqual(offers(empty, None), {"start": None})
        self.assertEqual(offers(empty, None, None), {})
        self.assertEqual(offers(empty, None, granted=()), {"start": "approval_missing"})
        self.assertEqual((offers(started()), offers(ready(), granted=())), ({"stop": None}, {"stop": None}))
        self.assertEqual(offers(stopped()), {})
        self.assertEqual((offers(cleaned(stopped())), offers(cleaned(stopped()), cand=None)), ({"start": None}, {}))
        self.assertEqual(offers(cleaned(failed_start()), granted=()), {"retry": "approval_missing"})
        self.refused("approval_missing", lambda: pv.start(empty, OLD, version=0, preview_id=A, granted=()))


class TestSchemaCore(unittest.TestCase):
    def reviews(self) -> list[pv.Review]:
        art = pv.bind_port(started(cand=candidate(kind="artifact", base=None)), A, job=1, port=65535)
        return [pv.Review(REF), started(), ready(), stopped(), cleaned(stopped()), cleaned(failed_start(), "no"),
                cleaned(failed_start()), pv.revoke(ready(), granted=()), ready(cleaned(stopped(), "no"), NEW, B),
                pv.complete(art, A, job=1, granted=GRANTED, artifact=ARTIFACT)]

    def test_every_state_survives_storage_exactly(self):
        for review in self.reviews():
            self.assertEqual(pv.decode(json.loads(json.dumps(pv.encode(review)))), review)

    def test_an_older_artifact_stays_readable_with_its_file_identity_alone(self):
        raw = json.loads(json.dumps(pv.encode(self.reviews()[-1])))
        del raw["current"]["artifact"]["identity"]
        raw["current"]["artifact"].update(device=1, inode=4)
        older = get(pv.decode(raw)).artifact
        assert older is not None
        self.assertEqual(older, replace(ARTIFACT, identity=((1, 4),)))
        self.assertEqual(stopped(pv.decode(raw)).cleanup[0].state, "cleaning")
        raw["current"]["artifact"]["identity"] = [[1, 4]]  # both shapes at once are neither
        self.rejects(raw)

    def test_a_malformed_artifact_identity_is_refused(self):
        good = json.loads(json.dumps(pv.encode(self.reviews()[-1])))
        for identity in (None, [], {}, "12", 7, [1, 2], [[1]], [[1, 2, 3]], [[1, True]], [[1, -1]], [[1, "2"]], [[1, 2], None]):
            good["current"]["artifact"]["identity"] = identity
            self.rejects(good)

    def rejects(self, raw: Any) -> None:
        with self.assertRaises(ValueError, msg=repr(raw)[:300]):
            pv.decode(raw)

    def test_unknown_missing_and_mistyped_shapes_are_refused(self):
        for raw in (None, [], {}, "x"):
            self.rejects(raw)
        good = pv.encode(self.reviews()[-1])
        for path in ((), ("ref",), ("current",), ("current", "candidate"), ("current", "artifact")):
            for drop in (True, False):
                raw = json.loads(json.dumps(good))
                node = raw
                for step in path:
                    node = node[step]
                if drop:
                    del node[next(reversed(node))]
                else:
                    node["command"] = ["rm"]
                self.rejects(raw)
        for schema in (2, True, "1", None):
            self.rejects({**good, "schema": schema})
        for key, value in (("cleanup", {}), ("cleanup", None), ("cleanup", [None]), ("current", []), ("ref", None),
                           ("generation", -1), ("generation", True), ("generation", 1.0), ("slot_version", 99)):
            self.rejects({**good, key: value})

    def test_states_that_contradict_themselves_are_refused(self):
        a, stuck = get(ready()), get(cleaned(stopped(), "no"))
        for over in ({"url": None}, {"state": "closed"}, {"state": "starting"}, {"state": "idle"}, {"state": []},
                     {"artifact": ARTIFACT}, {"start_error": "x"}, {"cleanup_error": "x"}, {"job": 3}, {"job": 0},
                     {"version": 0}, {"port": 0}, {"preview_id": "A" * 32}, {"preview_id": "../x"}, {"preview_id": 1}):
            with self.assertRaises(ValueError, msg=over):
                replace(a, **over)
        for over in ({"cleanup_error": None}, {"cleanup_error": " "}, {"cleanup_error": "x\0"},
                     {"cleanup_error": "é" * 2049}, {"state": "cleanup_blocked"}):
            with self.assertRaises(ValueError, msg=over):
                replace(stuck, **over)
        self.assertEqual(len(replace(stuck, cleanup_error="é" * 2048).cleanup_error or ""), 2048)
        with self.assertRaises(ValueError):
            replace(get(cleaned(failed_start())), start_error=None)
        review = ready(cleaned(stopped(), "no"), NEW, B)
        for over in ({"cleanup": (get(review, B),)}, {"current": get(review)}, {"slot_version": 1},
                     {"cleanup": (get(review), get(review))}, {"cleanup": (replace(get(review), version=99),)}):
            with self.assertRaises(ValueError, msg=over):
                replace(review, **over)

    def test_values_are_bounded_and_never_paths_or_urls_of_another_shape(self):
        for over in ({"head_sha": "1" * 39}, {"head_sha": "A" * 40}, {"approval_digest": "d" * 63}, {"kind": "other"},
                     {"branch": None}, {"branch": "a..b"}, {"branch": ""}, {"base": ""}, {"base": "-x"}, {"build": " t"},
                     {"unit_key": "a\nb"}, {"unit_key": "x" * 1025}, {"unit_key": "\ud800"}):
            with self.assertRaises(ValueError, msg=over):
                candidate(**over)
        for over in ({"path": "/etc/passwd"}, {"path": "a/../b"}, {"path": "./a"}, {"path": "a//b"}, {"path": "a\\b"},
                     {"display": "html"}, {"size_bytes": pv.MAX_ARTIFACT_BYTES + 1}, {"size_bytes": -1},
                     {"sha256": "x"}, {"identity": ()}, {"identity": ((1, -1),)}, {"identity": [(1, 2)]}):
            with self.assertRaises(ValueError, msg=over):
                replace(ARTIFACT, **over)
        self.assertEqual(len(candidate(unit_key="x" * 1024).unit_key), 1024)
        self.assertEqual(replace(ARTIFACT, size_bytes=pv.MAX_ARTIFACT_BYTES).size_bytes, 8 * 1024 * 1024)
        for url in ("javascript:alert(1)", "file:///x", "https://a b", "", "https://" + "x" * 2048, 3):
            with self.assertRaises(ValueError, msg=url):
                replace(get(ready()), url=url)
        for ref in (("", "w", "u"), ("r", "../w", "u"), ("r", "w", " "), ("r", "w", 1)):
            with self.assertRaises(ValueError, msg=ref):
                pv.UnitRef(*ref)


# Runs one transition in its own process: `<action> <id>`, after every sibling is ready (``go`` appears).
CHILD = """
import sys, time
from pathlib import Path
action, pid, go = sys.argv[1], sys.argv[2], Path(sys.argv[3])
moves = {
    "start": lambda r: pv.start(r or pv.Review(t.REF), t.OLD, version=0, preview_id=pid, granted=t.GRANTED),
    "stop": lambda r: pv.stop(r, t.A, version=1, granted=t.GRANTED),
    "complete": lambda r: pv.complete(r, t.A, job=1, granted=t.GRANTED, url=t.URL),
}
print("ready", flush=True)
while not go.exists():
    time.sleep(0.001)
try:
    print(t.store().update(t.REF.key, moves[action]).state)
except pv.PreviewRefused as exc:
    print(exc.code)
"""


def store() -> ps.PreviewStore[pv.Review]:
    return ps.PreviewStore(pv.decode, pv.encode)


# Importing `tests` isolates the child's own home, so the shared one is set again after it.
CHILD_SETUP = """
import os
from tests import test_preview_state as t
from factonio.config import preview_store as ps
from factonio.verification import preview as pv
os.environ["HERMES_HOME"] = os.environ["PREVIEW_TEST_HOME"]
"""


def _spawn(code: str, *args: str) -> subprocess.Popen[str]:
    path = os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT), *sys.path])
    return subprocess.Popen([sys.executable, "-c", CHILD_SETUP + code, *args],
                            env={**os.environ, "PYTHONPATH": path, "PREVIEW_TEST_HOME": os.environ["HERMES_HOME"]},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class StoreCase(unittest.TestCase):
    def setUp(self):
        home = isolated_hermes_home()
        self.home = home.__enter__()
        self.addCleanup(home.__exit__, None, None, None)
        self.store = store()

    def put(self, review: pv.Review) -> pv.Review:
        return self.store.update(review.key, lambda _: review)

    def record(self) -> Path:
        [path] = ps.previews_dir().glob("*.json")
        return path

    def race(self, *jobs: tuple[str, str]) -> list[str]:
        go = self.home / f"go-{jobs[0][0]}"
        procs = [_spawn(CHILD, action, pid, str(go)) for action, pid in jobs]
        try:
            for proc in procs:
                self.assertEqual(proc.stdout and proc.stdout.readline(), "ready\n")
            go.touch()
            done = [proc.communicate(timeout=60) for proc in procs]
        finally:
            for proc in procs:
                proc.kill()
                proc.communicate()
        self.assertEqual([err for _, err in done], [""] * len(jobs))
        return [out.strip() for out, _ in done]


class TestGenerationStore(StoreCase):
    def test_of_many_processes_starting_one_target_exactly_one_wins(self):
        ids = [f"{i:032x}" for i in range(1, 9)]
        results = self.race(*(("start", pid) for pid in ids))
        self.assertEqual(sorted(results), ["stale"] * 7 + ["starting"])
        review = self.store.read(REF.key)
        assert review is not None and review.current is not None
        self.assertEqual((review.current.preview_id, review.generation), (ids[results.index("starting")], 1))

    def test_stop_and_completion_race_to_one_outcome_without_a_result(self):
        self.put(started())
        stop, complete = self.race(("stop", A), ("complete", A))
        review = self.store.read(REF.key)
        assert review is not None
        if stop == "idle":  # Stop came first, so the late result was refused
            self.assertEqual((complete, get(review).state, get(review).url), ("stale", "cleaning", None))
        else:  # the result came first and spent the pin Stop was sent with
            self.assertEqual((stop, complete, get(review).url), ("stale", "ready", URL))

    def test_a_refused_or_unchanged_transition_writes_nothing(self):
        self.put(ready())
        before = self.record().read_bytes(), self.record().stat().st_ino
        with self.assertRaises(pv.PreviewRefused):
            self.store.update(REF.key, lambda r: pv.stop(r, A, version=1, granted=GRANTED))
        self.store.update(REF.key, lambda r: pv.revoke(r, granted=GRANTED))
        self.assertEqual((self.record().read_bytes(), self.record().stat().st_ino), before)

    def test_a_change_that_rewinds_or_swaps_the_unit_is_refused(self):
        review = self.put(ready())
        foreign = replace(review, ref=replace(REF, unit="other"), generation=9)
        for bad in (started(), replace(review, current=None), foreign):
            with self.assertRaises(ValueError):
                self.store.update(REF.key, lambda _, b=bad: b)
        self.assertEqual(self.store.read(REF.key), review)

    def test_units_are_separate_records_whatever_their_public_key(self):
        refs = [REF, replace(REF, unit="../unit"), replace(REF, workstream="w2"), replace(REF, repo="acme/other")]
        for ref in refs:
            self.put(started(pv.Review(ref)))
        self.assertEqual({r.key for r in self.store.read_all()}, {r.key for r in refs})
        self.assertEqual(len(list(ps.previews_dir().glob("*.json"))), 4)
        moved = started(cleaned(stopped()), candidate("2", unit_key="pr:acme/svc#7"), B)
        self.put(moved)
        self.assertEqual((self.store.read(REF.key), len(self.store.read_all())), (moved, 4))


class TestRecoveryStore(StoreCase):
    def test_a_fresh_process_reads_pending_ready_and_owed_work(self):
        for i, review in enumerate((started(), ready(), ready(cleaned(stopped(), "no"), NEW, B), stopped(granted=()))):
            self.put(replace(review, ref=replace(REF, unit=f"u{i}")))
        code = "print(sorted((r.ref.unit, r.state, *(a.state for a in r.cleanup)) for r in t.store().read_all()))"
        out, err = _spawn(code).communicate(timeout=60)
        self.assertEqual((out.strip(), err), (str([
            ("u0", "starting"), ("u1", "ready"), ("u2", "ready", "cleanup_failed"), ("u3", "idle", "cleanup_blocked")]), ""))

    def test_a_writer_killed_mid_write_leaves_the_old_record_and_no_lock(self):
        review = self.put(started())
        code = ("import signal\nps.os.fsync = lambda fd: os.kill(os.getpid(), signal.SIGKILL)\n"
                "t.store().update(t.REF.key, lambda r: pv.stop(r, t.A, version=1, granted=t.GRANTED))")
        proc = _spawn(code)
        proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        self.assertEqual(len(list(ps.previews_dir().glob(".tmp-*"))), 1)
        self.assertEqual((self.store.read(REF.key), self.store.read_all()), (review, [review]))
        self.store.update(REF.key, lambda r: pv.recover(r, A, job=1, granted=GRANTED))
        self.assertEqual(list(ps.previews_dir().glob(".tmp-*")), [])

    def test_a_failed_write_keeps_the_old_record(self):
        review = self.put(ready())
        with mock.patch.object(ps.os, "replace", side_effect=OSError(28, "no space", "/secret")):
            with self.assertRaises(ps.PreviewStoreUnavailable) as caught:
                self.store.update(REF.key, stopped)
        self.assertEqual(str(caught.exception), "The preview store is unavailable.")
        self.assertEqual((self.store.read(REF.key), len(list(ps.previews_dir().glob(".tmp-*")))), (review, 0))


class TestStoreSafety(StoreCase):
    def unavailable(self) -> None:
        for call in (lambda: self.store.read(REF.key), self.store.read_all, lambda: self.store.update(REF.key, stopped)):
            with self.assertRaises(ps.PreviewStoreUnavailable) as caught:
                call()
            self.assertIsNone(caught.exception.__cause__)

    def test_reads_create_nothing_and_writes_are_owner_only(self):
        self.assertEqual((self.store.read(REF.key), self.store.read_all()), (None, []))
        self.assertFalse(ps.previews_dir().exists())
        old = os.umask(0)
        try:
            self.put(ready())
        finally:
            os.umask(old)
        root = ps.previews_dir()
        self.assertEqual(root, self.home / "plugin-data" / "factonio" / "previews")
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        self.assertEqual({p.name.rpartition(".")[2]: stat.S_IMODE(p.stat().st_mode) for p in root.iterdir()},
                         {"json": 0o600, "lock": 0o600})
        self.assertRegex(ps.new_preview_id(), r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(ps.new_preview_id(), ps.new_preview_id())

    def test_malformed_records_fail_closed_and_stay_untouched(self):
        self.put(ready())
        path, good = self.record(), self.record().read_text()
        for bad in ("", "null", "{", "[]", good[:-1] + ', "x": 1}', good[:-1] + ', "schema": 1}', '{"schema": NaN}',
                    good.replace('"generation": 2', '"generation": Infinity'), "[" * 200_000,
                    good.replace("acme/svc", "acme/other"), good + " " * ps.MAX_RECORD_BYTES):
            path.write_text(bad)
            self.unavailable()
            self.assertEqual(path.read_text(), bad)
        path.write_bytes(b"\xff")
        self.unavailable()
        other = replace(REF, unit="other")
        self.assertEqual(self.store.update(other.key, lambda _: started(pv.Review(other))).state, "starting")

    def test_foreign_or_shared_entries_are_refused(self):
        self.put(ready())
        path, root = self.record(), ps.previews_dir()
        aside = self.home / "aside"
        path.chmod(0o640)
        self.unavailable()
        path.chmod(0o600)
        os.link(path, aside)
        self.unavailable()
        path.unlink()
        path.symlink_to(aside)
        self.unavailable()
        path.unlink()
        os.mkfifo(path, 0o600)
        self.unavailable()
        path.unlink()
        os.rename(aside, path)
        self.assertEqual(self.store.read(REF.key), ready())
        root.chmod(0o750)
        self.unavailable()
        root.chmod(0o700)
        root.rename(aside)
        root.symlink_to(aside)
        self.unavailable()

    def test_a_linked_lock_file_stops_writes_only(self):
        review = self.put(ready())
        lock = ps.previews_dir() / ".lock"
        lock.unlink()
        lock.symlink_to(self.home / "elsewhere")
        with self.assertRaises(ps.PreviewStoreUnavailable):
            self.store.update(REF.key, stopped)
        self.assertEqual((self.store.read(REF.key), (self.home / "elsewhere").exists()), (review, False))


class TestVerifyIndex(unittest.TestCase):
    """What the index hands over for one Change is all that its decision depends on, and nothing of another Change."""

    def setUp(self):
        self.cards = [self.card("t_1", "verify-code", self.LOCAL), self.card("t_2", "verify-behavior", self.LOCAL),
                      self.card("t_3", "verify-code", "- Pull Request: `acme/svc#2`\n")]
        self.rows = [self.row(1, branch="feat/x", head_sha=OLD.head_sha, base_branch="main", unit="u", verify_code_task_id="t_1",
                              verify_behavior_task_id="t_2"),
                     self.row(2, "publish_change", change_id=1, branch="feat/x", head_sha=OLD.head_sha, base_branch="main"),
                     self.row(3, pr_number=2, unit="u", verify_code_task_id="t_3"),
                     self.row(4, "rebase_change", change_id=1)]

    LOCAL = f"- Local branch target: `feat/x` (base=`main`, head=`{OLD.head_sha}`)\n"

    def card(self, card_id, phase, header):
        body = f"- Repository: `acme/svc`\n- Unit: `u`\n{header}"
        return {"id": card_id, "status": "done", "workstream": "w", "skills": f'["factonio:{phase}"]', "body": body}, []

    def row(self, seq, decision="spawn_verify", **evidence):
        return {"id": f"d_{seq}", "seq": seq, "ts": str(seq), "decision": decision, "result": "published", "repo_slug": "acme/svc",
                "workstream": "w", "phase": "verify", "card_id": None, "is_superseded": 0, "evidence": evidence}

    def change(self, number=1, merge_only=()):
        index = VerifyIndex("w", [], {}, TrailRows(self.rows), merge_only, self.cards)
        with mock.patch.object(round_scope, "get_repo", return_value=None):
            found = index.change("acme/svc", number)
            self.assertIs(index.change("acme/svc", number), found)
        return found, found.round_for(SubjectClaim("w", unit="u"))

    def ids(self, items):
        return [i["id"] for i in items]

    def test_a_published_local_round_decides_for_its_change_alone(self):
        found, decided = self.change()
        self.assertEqual((self.ids(found.facts.rows), self.ids(t for t, _ in found.facts.checks)),
                         (["d_1", "d_2", "d_4"], ["t_1", "t_2"]))
        self.assertEqual((decided.row["id"], decided.linked, decided.problem, self.ids(t for t, _ in decided.cards)),
                         ("d_1", True, None, ["t_1", "t_2"]))
        found, decided = self.change(2)
        self.assertEqual((self.ids(found.facts.rows), decided.row["id"], decided.linked), (["d_3"], "d_3", False))
        self.rows[1]["evidence"]["head_sha"] = "9" * 40  # another revision of that branch was published
        self.assertIsNone(self.change()[1].row)

    def test_a_round_that_names_no_target_withholds_the_answer_of_every_change(self):
        self.rows.append(self.row(5, pr_number="1", unit="u"))
        for number in (1, 2):
            self.assertIn("d_5 cannot be read", self.change(number)[1].problem)

    def test_the_cards_of_its_rosters_and_panels_come_along_whatever_they_review(self):
        self.cards.append(self.card("t_4", "verify-code", "- Pull Request: `acme/svc#9`\n- Verification panel: "
                                    "`vp_00000000aa` (rigor=`high`, vendor=`openai`, model=`m`)\n"))
        self.rows[0]["evidence"].update(panel_id="vp_00000000aa", verify_code_task_id="t_3")
        found, decided = self.change()
        self.assertEqual(self.ids(t for t, _ in found.facts.checks), ["t_2", "t_3", "t_4"])
        self.assertIn("names Card t_3", decided.problem)

    def test_one_unreadable_merge_only_record_withholds_all_of_them(self):
        self.assertEqual(self.change()[0].facts.merge_only, [])
        self.assertIsNone(self.change(merge_only=None)[0].facts.merge_only)
        broken = self.row(6, "spawn_build", merge_only=True)
        self.assertIsNone(self.change(merge_only=[broken])[0].facts.merge_only)


class TestVerifyFactsCore(unittest.TestCase):
    """What a batch already read answers exactly like the stores, and never for a Workstream it did not read."""

    def setUp(self):
        self.runs = {"t_1": [{"id": 1}], "t_2": []}
        self.card = {"id": "t_1", "assignee": "factonio"}
        self.active, self.old = {"id": "d_2", "is_superseded": 0}, {"id": "d_1", "is_superseded": 1}
        self.facts = VerifyFacts("w", runs=self.runs, local={"feat/x": [self.card]}, rounds=[self.active, self.old],
                                 checks=[(self.card, self.runs["t_1"]), ({"id": "t_2", "assignee": "other"}, [])])

    def test_only_its_own_workstream_is_answered(self):
        for ask in (self.facts.require, self.facts.spawned, lambda w: self.facts.local_cards("feat/x", w)):
            for other in ("other", None):
                with self.assertRaises(ValueError):
                    ask(other)
        self.facts.require("w")

    def test_cards_are_found_by_branch_and_assignee(self):
        self.assertEqual(self.facts.local_cards("feat/x", "w"), ("ok", [self.card], self.runs))
        self.assertEqual(self.facts.local_cards("feat/y", "w"), ("ok", [], self.runs))
        self.assertEqual(self.facts.panel_cards("factonio"), ([self.card], {"t_1": [{"id": 1}]}))

    def test_superseded_rounds_are_left_out_only_when_asked(self):
        self.assertEqual(self.facts.spawned("w"), [self.active, self.old])
        self.assertEqual(self.facts.spawned("w", include_superseded=True), [self.active, self.old])
        self.assertEqual(self.facts.spawned("w", include_superseded=False), [self.active])


if __name__ == "__main__":
    unittest.main()
