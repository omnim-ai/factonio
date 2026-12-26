"""Exercise the multi-round HTTP test with a fast, offline Merge Gate."""

import unittest
from unittest import mock

from tests import test_publish_pr, test_publish_promote_and_trail_path_scrub as fx


class TestPublishRoundIsolation(unittest.TestCase):
    def test_round_views_do_not_dispatch_fake_changes_to_the_forge(self):
        from factonio import repos

        dispatch = repos.kick_gate_refresh_if_due
        exposed = []

        def finish_older_first(targets):
            # Keep the newer publish out of the way so the older-head case reaches
            # its original assertion. Record unisolated targets in every case.
            exposed.extend(targets)
            if any(t["head_sha"] == fx.SHA for t in targets):
                worker = dispatch(targets)
                if worker is not None:
                    worker.join()  # settle before the next GET, not just at home teardown
                return worker
            return None

        # Run the existing GET /cards -> GET /workstreams assertions unchanged.
        case = test_publish_pr.TestPublishPromotionAndGateKick(
            "test_only_the_newest_verified_round_of_a_branch_asks_to_publish"
        )
        with mock.patch.object(repos, "inspect_pr_gate", return_value={"ok": False, "error": "network unreachable"}), \
                mock.patch.object(repos, "kick_gate_refresh_if_due", finish_older_first):
            case.debug()
        self.assertEqual(exposed, [], "a publish-round fixture let a fake Change reach gate dispatch")
