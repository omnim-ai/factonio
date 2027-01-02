"""One rule for what is hidden, and from whom: the table that every surface follows (issue #978). Written by the reviewer: do not edit.

Three questions, three functions in `foundation/private_text.py`:

- `for_record(value)`: what the ledger may keep for good. No secret, no hidden scenario. Private paths stay.
- `for_reader(value, names)`: what a person or worker on this machine may read, with the names of the hidden scenarios as they are
  NOW. ``None`` means that they could not be read: then the text is withheld.
- `for_outside(value, names, roots)`: what may leave this machine. As for a reader, and no private path.

A value is a text or JSON data. `tests/test_private_addresses.py` has the web addresses; they get the same answers here.
"""

from __future__ import annotations

import time
import unittest
from typing import Any

from factonio.foundation.private_text import for_outside, for_reader, for_record
from factonio.foundation.vocabulary import WITHHELD_BARRIER
from tests.test_private_addresses import HIDE, KEEP

NAMES = ("refund-twice.md", "empty-cart.md")
ROOTS = ("/workspace/app", "/code/my shop")

# Ordinary text. Everybody reads it word for word.
ORDINARY = (
    "Redirect guests from /admin to /login", "The header must be token: be a header", "See https://example.com/docs",
    "Keep a holdout set for the model", "add-password-reset", "token-refresh", "secret-santa", "GET /todos?keyword=red", "cookie-banner",
    "Rename the key: value pairs in config.ts", "The secret: nobody reads the docs.", "Passwords need 12 characters", "password reset",
    "The token is missing", "A bearer token is required", "Set max_tokens=4096 and input_tokens: 120", "author=ann", "monkey=1",
    "src/app.ts and tests/a.test.ts", "Use a/b testing and and/or", "Run `bun run check`", "10/12/2026", "Close </script> and <div>",
    "Commit 8a76085b4d9d0b4378f730ab394e59135403db92 is green", "git@github.com:acme/app.git", "ann@example.com wrote it",
    # Code and settings that name a secret without having one.
    'PYTHONPATH="$PWD:$PWD/src:../host" python3 -B x.py', "token: string", "interface Login { email: string; password: string }",
    "const token = getToken(req)", "if (token === null) return", 'password = input("Password: ")', "apiKey: process.env.API_KEY",
    "API_KEY=$API_KEY", "password=${DB_PASSWORD}", "token: ${{ secrets.GITHUB_TOKEN }}", "permissions: id-token: write", "TOKEN=...",
    "token.ts:12:5 - error TS2322", "password_hash TEXT NOT NULL", "curl -u $USER:$PASS https://a.test", "mkdir -p build/out",
    "401 without the bearer header", "The merge authorization: approved by the owner", "signature: outside the check", "error code: 404",
    "GET /data/todos answers 200", "#!/usr/bin/env python3",
    "ratio 3/4, 24/7", "`POST /api/todos` answers 201", "node_modules/react/index.js", "the .env file is missing", "é, 漢字 and 🙂",
)
# The text, and what must be gone for everybody: what is a secret here is one in the record and outside.
SECRETS = (
    ("password=hunter2", "hunter2"), ("password: hunter2", "hunter2"), ("PASSWORD=swordfish", "swordfish"),
    ("DB_PASSWORD='open sesame'", "open sesame"), ('{"api_key": "abc123def456"}', "abc123def456"), ("API_KEY=abc123def456 bun run dev", "abc123def456"),
    ("token = k3j9x7q2m5w8r4t6", "k3j9x7q2m5w8r4t6"), ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
    ("curl -H 'Authorization: Basic YWxhZGRpbjpvcGVu' x", "YWxhZGRpbjpvcGVu"), ("curl -u ann:hunter2 https://a.test", "hunter2"),
    ("ghp_0123456789abcdefghijABCDEFGHIJ012345 leaked", "ghp_0123"), ("sk-proj-0123456789abcdefghijABCDEFGHIJ", "sk-proj-0123"),
    ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSF"), ("xoxb-123456789012-abcdefABCDEF", "xoxb-1234"), ("postgres://ann:hunter2@db/app", "hunter2"),
    ("STRIPE_KEY=sk_live_x9KqT2mLw8ZrB4vNc7Yd", "x9KqT2mL"), ("whsec_x9KqT2mLw8ZrB4vNc7Yd", "x9KqT2mL"), ("PGPASSWORD=hunter2 psql", "hunter2"),
    ("mysql -u root -phunter2", "hunter2"), ("docker login -u ann -p hunter2", "hunter2"), ("the password is hunter2", "hunter2"),
    ("token `x9KqT2mLw8ZrB4vNc7Yd` was rejected", "x9KqT2mL"), ("password := 'hunter2'", "hunter2"),
    ('\\"password\\": \\"open sesame\\"', "sesame"), ('token=a"b sesame"', "sesame"), ("export PASSWORD='a'\\''b sesame'", "sesame"),
    ("password: |\n  open\n  sesame", "sesame"), ("password: >-\n  sesame", "sesame"),
    ('run "/home/ann/x --password sesame"', "sesame"), ("run '/srv/x y' && echo '~/a b password=sesame1'", "sesame"),
    ('"C:\\x y" "C:\\x https://ann:sesame@a.test/"', "sesame"), ("token:-----BEGIN PRIVATE KEY-----\nsesame\n-----END PRIVATE KEY-----", "sesame"), ("password: bearer sesame42", "sesame"),
    ('key = "-----BEGIN PRIVATE KEY-----\nsesame', "sesame"), ("password=" + "ab/" * 900 + "sesame", "sesame"),
    ("-----BEGIN PRIVATE KEY-----\nMIIEvQIBADAN\n-----END PRIVATE KEY-----", "MIIEvQIBADAN"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlMTIz", "c2lnbmF0dXJl"), ("pass%77ord=hunter2 in /in?pass%77ord=hunter2", "?pass%77ord=hunter2"),
)
# The text, and the part that stays on this machine.
PATHS = (
    ("Write /home/example/a.txt", "example/a.txt"), ("Write /home/example/a.txt then retry", "example"), ("In /workspace/app/a.py line 3", "/workspace/app"),
    ('Open "/home/ann/My Files/a b.txt" first', "My Files"), ("Open '/code/my shop/a.ts'", "my shop"), ("~/projects/shop/a.ts fails", "projects/shop"),
    ("C:\\Users\\ann\\app\\a.ts fails", "ann\\app"), ("file:///home/ann/a.txt", "ann/a.txt"), ("/tmp/build-8123/out.log", "build-8123"),
    ("/Users/ann/Library/x", "ann/Library"), ("http://localhost:5173/@fs/home/ann/app/a.ts", "ann/app"), ("cwd=/home/ann/app", "ann/app"),
    ("at run (/home/ann/app/a.ts:3:9)", "ann/app"), ("%2Fhome%2Fann%2Fa.ts", "ann"), ("/root/.hermes/plugin-data/factonio/x.json", "plugin-data"),
)
# A hidden scenario. Nobody reads any of the text.
SCENARIOS = ("Fails in holdout/refund.md", "See holdouts/a/b.md", "Case refund-twice.md fails", "Case REFUND-TWICE.MD fails", "refund\u200b-twice.md",
             "ho\u200bldout/refund.md", "ho\x1b[31mldout/refund.md", "holdout%2Frefund.md", "holdout%252Frefund.md", "https://a.test/?f=empty-cart%2Emd")
NAMED_ONLY = {"Case refund-twice.md fails", "Case REFUND-TWICE.MD fails", "refund\u200b-twice.md", "https://a.test/?f=empty-cart%2Emd"}


def readers(value: Any) -> dict[str, Any]:
    return {"record": for_record(value), "reader": for_reader(value, NAMES), "outside": for_outside(value, NAMES, ROOTS)}


class TestOneRule(unittest.TestCase):
    maxDiff = None

    def test_ordinary_text_is_kept_word_for_word(self) -> None:
        for text in (*ORDINARY, *KEEP):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertEqual(left, text)

    def test_a_secret_goes_for_everybody_and_the_rest_stays(self) -> None:
        for text, secret in (*SECRETS, *((t, s) for t, s in HIDE if "home" not in t and "srv" not in t and "Users" not in t)):
            for who, left in readers(f"Before. {text} after.").items():
                with self.subTest(text=text, who=who):
                    self.assertNotIn(secret, left)
                    self.assertTrue(left.startswith("Before. "), left)

    def test_what_stands_after_a_quoted_secret_stays(self) -> None:
        for text in ('{"note": "token=abc123def456", "then": "keep this"}', "log('password=hunter2') and 'keep this'", 'a \\"password\\": \\"x1y2z3\\", \\"b\\": \\"keep this\\"',
                     "password: |\n  hunter2\nnext: keep this", 'sh -c "curl -u ann:hunter2 x" && echo "keep this"', "password='hunter2', 'keep this'"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertNotRegex(left, "hunter2|abc123|x1y2")
                    self.assertIn("keep this", left)

    def test_a_path_is_read_here_and_never_leaves(self) -> None:
        for text, private in PATHS:
            with self.subTest(text=text):
                self.assertEqual(for_record(text), text)
                self.assertEqual(for_reader(text, NAMES), text)
                self.assertNotIn(private, for_outside(text, NAMES, ROOTS))
        self.assertTrue(for_outside("Write /home/example/a.txt then retry", NAMES, ROOTS).endswith(" then retry"), "only the path goes")
        self.assertEqual(for_outside("Redirect /admin. Write /home/ann/a.txt", NAMES, ROOTS)[:17], "Redirect /admin. ")

    def test_unknown_folders_let_no_absolute_path_out(self) -> None:
        self.assertNotIn("/workspace", for_outside("In /workspace/other/a.py line 3", NAMES, None))
        self.assertEqual(for_outside("Keep a list", NAMES, None), "Keep a list")

    def test_a_hidden_scenario_is_read_by_nobody(self) -> None:
        for text in SCENARIOS:
            for who, left in readers(f"Before. {text} after.").items():
                if who == "record" and text in NAMED_ONLY:
                    continue  # the record is checked again for every reader: a scenario can get its name later
                with self.subTest(text=text, who=who):
                    self.assertNotIn("Before", left)
                    self.assertNotRegex(left.lower(), "refund|holdout|empty-cart")

    def test_an_unreadable_list_withholds_the_text(self) -> None:
        for left in (for_reader("The total is wrong", None), for_outside("The total is wrong", None, ROOTS)):
            self.assertNotIn("total", left)

    def test_data_is_read_like_text_with_its_keys(self) -> None:
        data = {"password": "sample", "nested": [{"apiKey": "sample2", "note": "token=sample3 here"}], "tokens": 1234, "input_tokens": 5,
                "token_type": "bearer", "ok": True, "none": None, "route": "/admin", "https://hooks.slack.com/services/T0/B0/x9": 1}
        for who, left in readers(data).items():
            with self.subTest(who=who):
                shown = repr(left)
                for secret in ("sample", "B0/x9"):
                    self.assertNotIn(secret, shown)
                self.assertEqual([left[k] for k in ("tokens", "input_tokens", "token_type", "ok", "none", "route")],
                                 [1234, 5, "bearer", True, None, "/admin"])
                self.assertEqual(len(left), len(data), "two hidden keys never become one")
        self.assertEqual(for_record({"file": "/home/ann/a.ts"}), {"file": "/home/ann/a.ts"})
        self.assertNotIn("ann", repr(for_outside({"file": "/home/ann/a.ts", "/home/ann/b.ts": 2}, NAMES, ROOTS)))
        self.assertNotIn("refund", repr(for_reader({"case": "refund-twice.md", "why": "The total is wrong"}, NAMES)))
        self.assertEqual(for_reader({"why": "The total is wrong"}, ()), {"why": "The total is wrong"}, "no scenarios is not an unreadable list")

    def test_a_command_stored_word_by_word(self) -> None:
        for words, secret in ((["run", "--password", "hunter2"], 2), (["run", "--password", "open sesame", "now"], 2), (["curl", "-u", "ann:hunter2", "x"], 2),
                              (["docker", "login", "-u", "ann", "-p", "hunter2"], 5), (["run", "--token", "abc"], 2)):
            for who, left in readers(words).items():
                with self.subTest(words=words, who=who):
                    self.assertEqual([i for i, (a, b) in enumerate(zip(words, left, strict=True)) if a != b], [secret])
        for words in (["mkdir", "-p", "build"], ["run", "--password", "--yes"], ["bun", "test", "-t", "token refresh"], ["--user", "ann"], ["x", 3, None]):
            for who, left in readers(words).items():
                with self.subTest(words=words, who=who):
                    self.assertEqual(left, words)

    def test_a_name_for_several_secrets_counts_like_one(self) -> None:
        for data in ({"passwords": "sesame"}, {"credentials": {"user": ["sesame"]}}, {"refresh_tokens": "sesame"}, {"accessTokens": {"b": ["sesame"]}},
                     {"secrets": {"A": "sesame"}}, {"cookies": {"sid": "sesame"}}, {"api_keys": ["sesame"]}, {"otp": 482913}, "passwords: sesame", "credentials=sesame"):
            for who, left in readers(data).items():
                with self.subTest(data=data, who=who):
                    self.assertNotRegex(repr(left), "sesame|482913")
        for data in ({"token": ""}, {"tokens": 12}, {"tokens": "4096"}, {"max_tokens": "4096"}, {"tokens": {"input": 3, "output": 4}}, {"token_usage": {"model": "gpt-5"}},
                     {"password": False}, {"secret": []}, {"credentials": {"user": None}}, "tokens: list[str]", "secrets: none of them",
                     "It has no credentials: `hermes factonio doctor` says so"):
            for who, left in readers(data).items():
                with self.subTest(data=data, who=who):
                    self.assertEqual(left, data)

    def test_the_directory_of_the_scenarios_is_one_too(self) -> None:
        for text in ("/r/holdout", "see /r/holdout now", "'~/x/holdouts'", "--dir=/r/holdout", "runs/shop/holdout"):
            self.assertEqual(set(readers(text).values()), {WITHHELD_BARRIER}, text)
        for text in ("acme/holdout", "origin/holdout", "https://h.test/o/holdout", "feat/holdout", "holdout-notes.md"):
            self.assertEqual(set(readers(text).values()), {text}, text)

    def test_forms_that_people_paste(self) -> None:
        for text in ("<password>sesame7</password>", "**password:** sesame7", "| password | sesame7 |", "machine a.test login ann password sesame7", "password\tsesame7",
                     "password=\\\nsesame7", "Your OTP is 482913.", '{"passwords": ["sesame7", "sesame8"]}', '{"auth": {"user": "ann", "pass": "sesame7"}}', "a senha é sesame7",
                     "Passwort: sesame7", "password: 482913", '{"x": {"credentials": {"user": ["sesame7"]}}}', "setx API_KEY x9KqT2mLw8ZrB4vNc7Yd"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertNotRegex(left, "sesame|482913|x9KqT2")
        for text in ("| password | required |", "| token | count |", "pass: 12 of 14", '{"pass": "12"}', "PASS: 1005-row finder", "tests pass: a2b3c4 (102)", "safe-1=pass | safe-2=pass | docs=fail", "no token: 0 of them", "<token>", "if token > limit", "The exit code is 4829", "password is required", "a key | b", "the key is test2026 ready",
                     '{"tokens": [3, 4]}', "API_KEY is set", "**Note:** the token expires"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertEqual(left, text)

    def test_what_two_reviewers_found(self) -> None:
        """Findings L1 to L6 and L10 of #983: each text, and what may not be left of it."""
        key, long = "Kx9f" + "Wq7mZtPv2", "aB3x" * 120
        for text, secret in ((f"DB_PASSWORD=${key}", key), ("password: Kx9f(Wq7mZtPv2", "Wq7m"), ("postgres://app:Kx9[Wq7mZtPv2" + "@db.internal/x", "Wq7m"),
                             ('{"log":"start\\ntoken=' + key + '"}', key), ('{"log":"start\\tcookie=' + key + 'aB4cD6e"}', key), ('"out\\n' + "gh" + "p_" + "a1B2" * 9 + '"', "a1B2"),
                             (f"DB_PASS={key}", key), (f"deploy --api-key {key}", key), (f"deploy --secret {key}", key), (f'"aws_session_token=\\n{long}"', "aB3x"),
                             ("htpasswd -b /etc/nginx/.htpasswd admin Sunny-Day-42x", "Sunny"), ("setx /M DB_PASSWORD swordfish", "swordfish"),
                             ('<input type="password" value="swordfish">', "swordfish"), ('{"a":' * 100_000 + '{"passwords":["swordfish blue"]}' + "}" * 100_000, "swordfish")):
            for who, left in readers(text).items():
                with self.subTest(text=text[:60], who=who):
                    self.assertNotIn(secret, left)
        for text in ('"FAIL\\nrefund-twice.md: 403"', "_refund-twice.md_", '"FAIL\\nholdout/a1-secret-case.md: 403"', "runs/data/holdout/a1.md", "see holdout/a1.md"):
            self.assertEqual(for_reader(text, NAMES), WITHHELD_BARRIER, text)

    def test_ordinary_words_reach_the_builder(self) -> None:
        """Finding M1 of #983: a plan, a request and a Build Card keep these word for word."""
        for text in ("Use the design token: blue-500 for the button", "Passwords: show/hide toggle", "credentials: 'include'", "Return 401 when token=abc",
                     "signature: sha256 over the body", "The pin is 1234", "data/holdout/labels.csv", "Keep split data/holdout/ apart", "Move the hold out/in toggle",
                     "the --token flag is required", "token = createHmacSha256(body)", "prerefund-twice.md"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertEqual(left, text)

    def test_a_rare_line_break_hides_nothing(self) -> None:
        for gap in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029":
            self.assertEqual(set(readers(f"0{gap}ho\x1b[31mldout/x").values()), {WITHHELD_BARRIER}, repr(gap))
            self.assertNotIn("sesame", repr(readers(f"x{gap}pass\x1b[31mword=sesame")))

    def test_a_path_glued_to_an_option_never_leaves(self) -> None:
        for text in ("-FILE://localhost/etc/p", "x=-file:///etc/p y", "cc -L/home/ann/lib -lx", "a -I/srv/ann/include"):
            self.assertNotRegex(for_outside(text, (), ()), "etc/p|ann", text)
            self.assertEqual(for_reader(text, ()), text)

    def test_factonios_own_records_stay_whole(self) -> None:
        """A landing's proof is stored as `authorization`, and a question has an id under `key`."""
        for data in ({"authorization": {"round": "x", "checks": ["test"]}}, *({"key": f"k{i:020x}"} for i in range(7 ** 20, 7 ** 20 + 9)),
                     {"key": "e_0123456789ab"}):
            for who, left in readers(data).items():
                with self.subTest(data=data, who=who):
                    self.assertEqual(left, data)
        for data in ({"Authorization": "Bearer abc.def.ghi"}, {"authorization": {"token": "abc.def.ghi"}}, {"password": {"value": "abc.def.ghi"}}):
            self.assertNotIn("abc", repr(for_record(data)))

    def test_asking_twice_changes_nothing_and_the_order_does_not_matter(self) -> None:
        for text in (*ORDINARY, *(t for t, _ in SECRETS), *(t for t, _ in PATHS), *(t for t, _ in HIDE)):
            with self.subTest(text=text):
                out = for_outside(text, NAMES, ROOTS)
                self.assertEqual(for_outside(out, NAMES, ROOTS), out)
                self.assertEqual(for_record(for_record(text)), for_record(text))
                self.assertEqual(for_outside(for_reader(for_record(text), NAMES), NAMES, ROOTS), out)

    def test_a_long_text_takes_no_longer_than_its_length(self) -> None:
        for part in ("/home/", "password=", "token: ", "a/b ", "ho\u200b", "%2F", '"', "'/home/a b", "eyJ", "-----BEGIN ", "://", "C:\\", "{", "x" * 50 + "@"):
            text = part * (300_000 // len(part))
            with self.subTest(part=part):
                start = time.perf_counter()
                readers(text)
                self.assertLess(time.perf_counter() - start, 8)


if __name__ == "__main__":
    unittest.main()
