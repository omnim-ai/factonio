"""Address boundaries shared by repairs, the permanent record and publication."""

import unittest

from factonio import ledger
from factonio.foundation.private_text import review_text
from factonio.foundation.vocabulary import WITHHELD_SENSITIVE as CUT
from factonio.ledger.events import stored_text
from tests._promise_world import world


class TestAddressBoundaries(unittest.TestCase):
    def check_words(self, text: str, expected: str) -> None:
        self.assertEqual(review_text(text), expected)
        for actor in ("worker", "owner"):
            self.assertEqual(stored_text(text, actor), expected)

    def test_short_keys_need_the_service_and_path_not_the_scheme(self):
        for link in ("hooks.slack.com:8443/services/QA/DB/xyz", "https://canary.discord.com/api/v10/webhooks/7/xY",
                     "https%253A%252F%252Fapi.telegram.org%252Ffile%252Fbot77%253AxY%252Fa"):
            with self.subTest(link=link):
                self.check_words(f"See ({link}).", f"See ({CUT}).")

    def test_a_literal_path_still_uses_the_ledger_path_marker_and_closing_quote(self):
        for actor in ("worker", "owner"):
            self.assertEqual(stored_text('see "/home/ann/My Files/plan.md" now', actor), 'see "<path>" now')
            self.assertEqual(stored_text("/Users/kim/shop/file.md", actor), "<path>")

    def test_a_query_is_not_a_prose_assignment(self):
        for link in ("/issues?tokenizer=word&authorizationModeLabelled=true", "/v1?monkey=4&author=Ann&statusCode=503",
                     r"https:\/\/docs.example.org\/reset-password\/instructions?sortKey=author"):
            with self.subTest(link=link):
                self.check_words(link, link)

    def test_an_asset_extension_can_end_in_a_digit_and_a_digest_can_name_its_algorithm(self):
        for path in ("loader-Z5aVx8Qw4kWz78rQnC9UpB.woff2", "manifests/sha256:" + "0123456789abcdef" * 4):
            link = f"https://cdn.example.net/{path}"
            with self.subTest(path=path):
                self.check_words(link, link)

    def test_only_the_unsafe_field_goes_even_after_decoding(self):
        for field in ("%2570wd=hidden", "next=https%253A%252F%252Fx.test%252F%253Fpwd%253Dhidden",
                      "next=hooks.slack.com%2Fservices%2FA%2FB%2Fhidden", "file=C%253A%255CUsers%255CKim%255Cx"):
            with self.subTest(field=field):
                self.check_words(f"/go?k=%20&{field}&tab=ok", f"/go?k=%20&{CUT}&tab=ok")
        for root in ("%252Fwork%252Frepo%252Fx", "/work/repo/x"):
            self.assertEqual(review_text(f"/go?f={root}&z=2", (), ("/work/repo",)), f"/go?{CUT}&z=2")
        public = "https://site.test/work/repository/guide"
        self.assertEqual(review_text(public, (), ("/work/repo",)), public)
        self.check_words('https://x.test/#/auth?token="quoted value"', f"https://x.test/#/auth?{CUT}")
        self.check_words('/cb?token="a&hidden"', f"/cb?{CUT}")
        link = "/?next=https%3A%2F%2Fsite.net%2F%3Ftokenizer%3Djava"
        self.check_words(link, link)

    def test_a_publish_refusal_points_at_safe_words_and_can_be_corrected(self):
        with world(hosted=True, publish_policy="ask") as w:
            j = w.start()
            j.build()
            j.review()
            for field, text, clue in (("title", "Fix /orders?token=masked123", "/orders?"),
                                      ("body", "Details\nPost to hooks.slack.com:443/services/K/L/masked123", "Post to")):
                with self.subTest(field=field):
                    reply = j.agent("publish", **{field: text})
                    self.assertTrue(reply.get("refused"), reply)
                    self.assertIn(field, reply["error"])
                    self.assertIn(clue, reply["error"])
                    self.assertNotIn("masked123", str((reply, ledger.read(j.id))))
            self.assertIn("question_id", j.agent("publish", title="Fix /orders?keyword=blue", body="See https://docs.stripe.com/api?country_code=US"))
