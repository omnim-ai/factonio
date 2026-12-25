"""Which Change a Card is on (`verification.panel.card_targets`): trusted records only, never a mention. Also collected
by `tests.test_mutation_hardening`, the suite mutation-core runs for `panel_parts/refs.py`."""

from __future__ import annotations

import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification.panel import card_targets  # noqa: E402

REF, URL = "demo/app#42", "https://github.com/demo/app/pull/42"


class TestCardChangeIdentity(unittest.TestCase):
    def _pr(self, runs: Any = (), **task: Any) -> Optional[str]:
        pr, local = card_targets({"title": "[build] x", **task}, [{"metadata": m} for m in runs])
        self.assertIsNone(local)
        return pr and f"{pr['repo']}#{pr['number']}"

    def test_generated_fields_and_historical_formats_name_a_change(self):
        header = "## Card\n- Repository: `acme/svc` (`/r`)\n"
        quoted = f"\n## Request\n{URL}\n"
        for want, task in (
            ("acme/svc#7", {"title": "[verify:code] x", "body": f"{header}- Pull Request: `acme/svc#7`\n{quoted}"}),
            ("acme/svc#7", {"title": "[verify:diff] acme/svc#7", "body": quoted}),
            ("a/b/c#7", {"title": "[verify:behavior] a/b/c!7 [panel:openai]"}),
            ("acme/svc#7", {"title": "[review] sec", "skills": '["factonio:verify-specialist"]',
                            "body": f"{header}- Pull Request: `acme/svc#7`\n"}),
            ("acme/svc#7", {"body": f"{header}- Change: `acme/svc#7`\n{quoted}"}),
            ("acme/svc#42", {"title": "[implement] x", "body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            ("acme/svc#42", {"skills": '["factonio:implement"]', "body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            ("acme/svc#7", {"title": "[verify:code] x", "body": f"{header}- Change: `acme/svc#7`\n"}),
            ("demo/app#42", {"title": "[verify:code] x", "body": f"- Unit: `u1`\n{URL}\n"}),
            ("acme/svc#5", {"title": "x", "body": "acme/svc#5"}),
            (None, {"body": REF}), (None, {"title": "x", "body": f"See {REF}"}), (None, {"title": "x", "body": URL}),
            (None, {"title": "[verify:code] x", "body": f"- Unit: `u1`\n{URL}\nacme/svc#7\n"}),
            (None, {"title": "[verify:code] x", "body": f"- Unit: `u1`\nSee {URL}\n"}),
            (None, {"body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            (None, {"body": f"{header}- Stack parent Change: `acme/svc#6`\n"}),
            (None, {"title": "[verify:code] x", "body": f"{header}- Pull Request: `demo/app#7`\n"}),
            (None, {"title": "[verify:code] acme/svc#7",
                    "body": f"{header}- Pull Request: `acme/svc#7`\n- Pull Request: `acme/svc#8`\n"}),
            (None, {"title": "[verify:code] about acme/svc#7", "body": quoted, "result": URL}),
            (None, {"title": f"[build] {REF}", "body": quoted, "result": URL}),
        ):
            with self.subTest(task=task):
                self.assertEqual(self._pr(**task), want)

    def test_the_newest_consistent_handoff_wins_over_the_cards_own_field_but_not_over_a_review_stamp(self):
        url = "https://github.com/acme/svc/pull/7"
        body = "- Repository: `acme/svc`\n- Change: `acme/svc#6`\n"
        for want, runs in (
            ("acme/svc#7", [{"pr_number": 6, "repo": "acme/svc"}, {"published_pr": url, "pr_number": 7}]),
            ("acme/svc#7", [{"published_pr": url, "pr_number": "7", "repo": "https://github.com/acme/svc"}]),
            ("acme/svc#7", [{"pr_url": url, "repo": "acme-svc"}]),
            ("acme/svc#7", [{"published_pr": url}, {"pr_number": 7}]),
            ("acme/svc#7", [{"published_pr": url}, {"published_pr": "see the Change"}]),
            (None, [{"published_pr": url}, {"pr_number": 8}]),
            (None, [{"published_pr": url, "pr_url": "https://github.com/acme/svc/pull/8"}]),
            (None, [{"published_pr": url, "repo": "demo/app"}]),
            (None, [{"pr_number": 7, "repo": "demo/app"}]),
        ):
            with self.subTest(runs=runs):
                self.assertEqual(self._pr(runs, body=body), want)
        stamped = {"title": "[verify:code] x", "body": "- Pull Request: `acme/svc#7`\n"}
        self.assertEqual(self._pr([{"pr_number": 8, "repo": "acme/svc"}], **stamped), "acme/svc#7")


if __name__ == "__main__":
    unittest.main()
