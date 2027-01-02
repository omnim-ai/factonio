"""Boundaries found while reading command output and log lines (#978)."""

import unittest
from unittest import mock

from factonio import ledger
from factonio.foundation import host_bindings
from factonio.foundation.private_text import HIDDEN, for_outside, for_reader, for_record
from tests._env import isolated_hermes_home
from factonio.foundation.vocabulary import WITHHELD_BARRIER, WITHHELD_SENSITIVE as CUT


class TestPrivateExamples(unittest.TestCase):
    def test_identifiers_are_not_values(self):
        for text in (
            "  at test (src/ui/TokenList.tsx:9:19)", "FAILED tests/test_password_reset.py::test_bad_reset - AssertionError",
            "No authorization: check the role.", "Do not put a bearer token in the URL", "git push -u origin main",
            'www-authenticate: Bearer realm="public"', "NOT_A_PASSWORD_HINT=empty", "Échec de connexion au serveur",
            "max_token_count=1024", "GET /auth/session HTTP/2", "TOKEN_TYPE=Bearer", "apiKeyRequired=true",
            "The secret: use fewer moving parts.", "Check prerefund-twice.md and refund-twice.mdx",
        ):
            with self.subTest(text=text):
                self.assertEqual(for_outside(text, ("refund-twice.md",), ()), host_bindings.get_plugin_host().redact_text(text, force=True))
        self.assertEqual(for_outside("See https://docs.example.org/guide", (), None), "See https://docs.example.org/guide")

    def test_in_context(self):
        for text in (
            "//registry.npmjs.org/:_authToken=canary8", "npm_config__authToken=canary8", "Cookie: sid=canary8; path=/",
            "Set-Cookie: sessionid=canary8; Secure", "export DB_PASSWORD='open canary8'", "curl --user 'bob:canary8'",
            'https://a.test/?token="a&canary8"', "/home/me/a?token=canary8", "https://localhost/@fs/home/ann/a.ts?token=canary8",
            "curl --user=ann:canary8 https://demo.invalid/", "curl --password canary8",
            'password="a\\"canary8"', "pa\x1b[34mssword=canary8", "pass\u200bword=canary8", "pa%2573sword=canary8",
            "pa%7\u200b3sword=canary8", "pa%E2%80%8Bssword=canary8", "password: canary8",
            "X-Api-Key: canary8", "Proxy-Authorization: Basic canary8", "認証 failed: TOKEN=canary8",
        ):
            with self.subTest(text=text):
                for shown in (for_record, lambda x: for_reader(x, ()), lambda x: for_outside(x, (), ())):
                    result = shown(f"before {text} after")
                    if "/home/" not in text or shown is for_record:
                        self.assertEqual(result, host_bindings.get_plugin_host().redact_text(f"before {text} after", force=True))

    def test_original_spelling_outside_each_span(self):
        for text, expected in (
            ('File "/Users/ann/X (copy)/a b.ts", line 3', f'File "{CUT}", line 3'),
            ("at run (/home/ann/a.ts:3:9) next", f"at run ({CUT}) next"),
            ("open [/repo/a]then", f"open [{CUT}]then"), ("/repository/public", "/repository/public"),
            ("See /go?file=%2Frepo%2Fa&lang=pt", f"See /go?{CUT}&lang=pt"),
            ("Falhou: `/repo/dois nomes` fim", f"Falhou: `{CUT}` fim"),
        ):
            with self.subTest(text=text):
                self.assertEqual(for_outside(text, (), ("/repo",)), expected)

    def test_keys_do_not_coalesce_or_expose_children(self):
        item = {"/repo/one": 1, "/repo/two": 2, f"{CUT} 1": 3, "nested": [{"password": "swordfish"}, True, 4, None]}
        public = for_outside(item, (), ("/repo",))
        self.assertEqual(list(public.values()), [1, 2, 3, [{"password": HIDDEN}, True, 4, None]])
        self.assertNotIn("/repo", str(public))
        self.assertEqual(public[f"{CUT} 1"], 3)
        self.assertEqual(for_reader("See %66oo%2emd", ("fo\u200bo.md",)), WITHHELD_BARRIER)
        self.assertEqual(for_reader("See foo.md", None), WITHHELD_BARRIER)
        self.assertEqual(for_record({"password": CUT}), {"password": CUT})

    def refused(self, host):
        with isolated_hermes_home(), mock.patch.object(host_bindings, "get_plugin_host", return_value=host):
            text = "unavailable check"
            for shown in (for_record(text), for_reader(text, ()), for_outside(text, (), ()), for_record({text: [text, text]})):
                self.assertNotIn(text, repr(shown))
            with self.assertRaisesRegex(ValueError, "Hermes"):
                ledger.append("w", lambda _: [ledger.New("note.recorded", "owner", {"text": text})])
            self.assertEqual(ledger.read("w"), [])

    def test_unbound(self):
        self.refused(None)

    def test_broken(self):
        host = mock.Mock()
        host.redact_text.side_effect = RuntimeError("never show this")
        self.refused(host)
        host.redact_text.side_effect = None
        host.redact_text.return_value = b"not text"
        self.refused(host)

    def test_what_is_hidden_can_change_between_calls_but_not_what_a_key_means(self):
        host = mock.Mock()
        host.redact_text.side_effect = lambda text, *, force: text
        with isolated_hermes_home(), mock.patch.object(host_bindings, "get_plugin_host", return_value=host):
            def write(text):
                return ledger.append("w", lambda _: [ledger.New("note.recorded", "owner", {"text": text}, key="k")])
            self.assertEqual(for_record("now"), "now")
            first = write("now")
            host.redact_text.side_effect = lambda text, *, force: "gone"
            self.assertEqual(for_record("now"), "gone")
            host.redact_text.assert_called_with("now", force=True)
            self.assertEqual(write("now"), first)
            with self.assertRaises(ledger.KeyReused):
                write("later")
        self.assertEqual(for_record("now"), "now")
