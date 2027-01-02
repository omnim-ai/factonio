"""Address boundaries shared by repairs, the permanent record and publication."""

import unittest

from factonio import ledger
from factonio.foundation.private_text import for_reader, for_record, for_outside
from factonio.foundation.vocabulary import WITHHELD_SENSITIVE as CUT
from tests._promise_world import world


class TestAddressBoundaries(unittest.TestCase):
    def check_words(self, text: str, expected: str) -> None:
        self.assertEqual(for_reader(text, ()), expected)
        self.assertEqual(for_outside(text, (), ()), expected)
        self.assertEqual(for_record(text), expected)

    def test_literal_paths_stay_local_and_keep_closing_quote_outside(self):
        for text, expected in (('see "/home/ann/My Files/plan.md" now', f'see "{CUT}" now'), ("/Users/kim/shop/file.md", CUT)):
            self.assertEqual(for_record(text), text)
            self.assertEqual(for_reader(text, ()), text)
            self.assertEqual(for_outside(text, (), ()), expected)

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
        for root in ("%252Fwork%252Frepo%252Fx", "/work/repo/x", "C%253A%255CUsers%255CKim%255Cx"):
            link = f"/go?f={root}&z=2"
            self.assertEqual(for_record(link), link)
            self.assertEqual(for_outside(link, (), ("/work/repo",)), f"/go?{CUT}&z=2")
        public = "https://site.test/work/repository/guide"
        self.assertEqual(for_outside(public, (), ("/work/repo",)), public)
        link = "/?next=https%3A%2F%2Fsite.net%2F%3Ftokenizer%3Djava"
        self.check_words(link, link)

    def test_a_publish_question_keeps_the_safe_words_and_not_the_keys(self):
        with world(hosted=True, publish_policy="ask") as w:
            j = w.start()
            j.build()
            j.review()
            title = "Fix /orders?token=masked123"
            body = "Details\nPost to https://site.test/orders?token=masked123"
            reply = j.agent("publish", title=title, body=body)
            self.assertIn("question_id", reply)
            seen = str((reply, ledger.read(j.id)))
            self.assertNotIn("masked123", seen)
            for clue in ("/orders?", "Post to", for_record(title), for_record(body).splitlines()[-1]):
                self.assertIn(clue, seen)
