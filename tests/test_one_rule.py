"""One rule for what is hidden, and from whom: the table that every surface follows (issue #978). Written by the reviewer: do not edit.

Three questions, three functions in `foundation/private_text.py`:

- `for_record(value)`: what the ledger may keep for good. No secret, no hidden scenario. Private paths stay.
- `for_reader(value, names)`: what a person or worker on this machine may read, with the names of the hidden scenarios as they are
  NOW. ``None`` means that they could not be read: then the text is withheld.
- `for_outside(value, names, roots)`: what may leave this machine. As for a reader, and no private path.

A value is a text or JSON data. `tests/test_private_addresses.py` has the web addresses; they get the same answers here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from typing import Any
from unittest import mock

from factonio.foundation import private_text
from factonio.foundation.host_bindings import get_plugin_host
from factonio.foundation.private_text import HIDDEN, for_outside, for_reader, for_record
from factonio.foundation.validators import valid_session
from factonio.foundation.vocabulary import WITHHELD_BARRIER
from factonio.trail.reader_text import references_scenario
from factonio.verification.plan_review import feedback_failure
from tests._env import PLUGIN_ROOT, isolated_hermes_home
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
# Retain the former samples as inputs at every transport in test_exit_bytes.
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
                    self.assertEqual(left, get_plugin_host().redact_text(text, force=True))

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
        data = {"password": "sample", "nested": [{"apiKey": "sample2"}], "tokens": 1234, "input_tokens": 5,
                "token_type": "bearer", "ok": True, "none": None, "route": "/admin", "password=swordfish": 1}
        for who, left in readers(data).items():
            with self.subTest(who=who):
                shown = repr(left)
                for secret in ("sample", "swordfish"):
                    self.assertNotIn(secret, shown)
                self.assertEqual([left[k] for k in ("tokens", "input_tokens", "token_type", "ok", "none", "route")],
                                 [1234, 5, "bearer", True, None, "/admin"])
                self.assertEqual(len(left), len(data), "two hidden keys never become one")
        self.assertEqual(for_record({"file": "/home/ann/a.ts"}), {"file": "/home/ann/a.ts"})
        self.assertNotIn("ann", repr(for_outside({"file": "/home/ann/a.ts", "/home/ann/b.ts": 2}, NAMES, ROOTS)))
        self.assertNotIn("refund", repr(for_reader({"case": "refund-twice.md", "why": "The total is wrong"}, NAMES)))
        self.assertEqual(for_reader({"why": "The total is wrong"}, ()), {"why": "The total is wrong"}, "no scenarios is not an unreadable list")

    def test_a_command_stored_word_by_word(self) -> None:
        value = "hun" + "ter2"
        for words, secret in ((["run", "--password", value], 2), (["run", "--password", "open sesame", "now"], 2), (["docker", "login", "-u", "ann", "-p", value], 5)):
            for who, left in readers(words).items():
                with self.subTest(words=words, who=who):
                    self.assertEqual(left, [HIDDEN if i == secret else word for i, word in enumerate(words)])
        for words in (["mkdir", "-p", "build"], ["run", "--password", "--yes"], ["bun", "test", "-t", "token refresh"], ["--user", "ann"], ["x", 3, None]):
            for who, left in readers(words).items():
                with self.subTest(words=words, who=who):
                    self.assertEqual(left, words)

    def test_only_the_secret_goes_and_the_sentence_stays(self) -> None:
        secret = "Kx9f" + "Wq7mZtPv2"
        for data in ({"why": f"Use the shop database. DB_PASSWORD={secret} is set. Then redirect guests to /login."}, [f"First line.\nDB_PASSWORD={secret}\nRedirect guests to /login."]):
            for who, left in readers(data).items():
                with self.subTest(data=data, who=who):
                    self.assertNotIn(secret, repr(left))
                    self.assertIn("redirect guests to /login.", repr(left).lower())

    def test_a_list_of_words_is_no_command(self) -> None:
        for words in (["password", "reset"], ["token", "refresh"], ["secret", "santa"], ["api", "key", "rotation"]):
            for who, left in readers({"tags": words}).items():
                with self.subTest(words=words, who=who):
                    self.assertEqual(left, {"tags": words})

    def test_an_answer_finds_its_chat_and_the_chat_stays_here(self) -> None:
        """Hermes takes the name of every chat for a secret. Without it nobody in Telegram or Slack could be asked."""
        for chat in ("agent:main:telegram:dm:8123456789", "agent:main:telegram:group:-1001234567890:17", "agent:main:slack:channel:C07ABCDEF12:1735800000.123456",
                     "agent:main:discord:channel:1187654321098765432", "agent:main:whatsapp:dm:351912345678@s.whatsapp.net", "agent:main:local:dm:local-1"):
            with self.subTest(chat=chat):
                self.assertTrue(valid_session(chat))
                row = {"session": chat, "driver_session": chat, "check_session": chat}
                for shown in (for_record(row), for_reader(row, NAMES)):
                    self.assertEqual((shown["session"], shown["driver_session"], shown["check_session"]), (chat, chat, chat))
                self.assertNotIn(chat.rsplit(":", 1)[1], repr(for_outside(row, NAMES, ROOTS)))
        self.assertFalse(valid_session("API_TOKEN=Kx9fWq7mZtPv2"))
        self.assertFalse(valid_session("agent:main:telegram:dm:holdout/a.md"))
        token = "ghp_" + "Kx9fWq7mZtPv2Lr5Yt87kML6wX04abcdEFGH"
        self.assertNotIn(token, repr(for_record({"session": f"agent:main:x:{token}"})))
        self.assertEqual(for_reader({"session": "agent:main:telegram:dm:refund-twice.md"}, NAMES), {"session": WITHHELD_BARRIER})

    def test_nothing_in_front_of_a_hidden_name_uncovers_it(self) -> None:
        """Logs put codes in front of a name, spelled out or real, and Chinese or Japanese puts no space there."""
        before = [f"FAIL{code}" for code in ("\\n", "\\x0a", "\\x09", "\\012", "\\b", "\\f", "\\v", "\\U0000000a", "\\x1b[31m", "\\x1b[0K", "\\u001b[2K", "\\033[1;31m",
                                            "[31m", "[0K", "[K", "\x1b[31m", "\x1b[0K", "\x1b[2K\x1b[1G", "\x9b31m", "%1B%5B31m")]
        for glue in (*before, "运行", "运行：", "テスト", "시험", "тест", "é", "_"):
            with self.subTest(glue=ascii(glue)):
                self.assertEqual(for_reader(f"{glue}refund-twice.md: 403", NAMES), WITHHELD_BARRIER)
                self.assertEqual(for_record(f"{glue}holdout/a1-secret-case.md: 403"), WITHHELD_BARRIER)
                self.assertNotIn("a1-secret", for_outside(f"{glue}holdout/a1-secret-case.md: 403", (), ()))
                self.assertNotIn("ann", for_outside(f"{glue}/home/ann/app/a.ts: 403", (), ()))
        for plain in ("prerefund-twice.md", "refund-twice.mdx", "C:\\build\\new\\test", "see [main] and [1K] rows", "regex \\bword\\b and \\1", "data/holdout/labels.csv", "运行 npm test"):
            with self.subTest(plain=plain):
                self.assertEqual(for_reader(plain, NAMES), plain)

    def test_codes_numbers_and_windows_folders_hide_no_name(self) -> None:
        for shown in ('{"log":"FAIL\\nrefund-\x1b[01;31m\x1b[Ktwice\x1b[m\x1b[K.md"}', "FAIL\\u001b(Brefund-twice.md", "FAIL\\x9b31mrefund-twice.md", "①refund-twice.md",
                      "refund-twice.md²", "refund-twice.md™", "\x1b]8;;http://a.b\x1b\\refund-twice.md", '{"log":"FAIL\\nholdout\\\\a1-case.md"}'):
            with self.subTest(shown=ascii(shown)):
                self.assertEqual(for_reader(shown, NAMES), WITHHELD_BARRIER)
        self.assertNotIn("nn/app", for_outside("…/home/a\x1b[0Knn/app/x.log", (), ()))

    def test_our_own_sentence_opens_nothing_while_the_filter_works(self) -> None:
        text = 'Show "Hermes could not check for secrets. Nothing was recorded." and make refund-twice.md pass.'
        self.assertEqual(for_reader(text, NAMES), WITHHELD_BARRIER)
        self.assertTrue(references_scenario(text, NAMES))
        self.assertIsNotNone(feedback_failure(text.replace("refund-twice.md", "holdout/a1-case.md")))
        with mock.patch.object(private_text, "plugin_host", lambda: None):
            self.assertTrue(references_scenario(text, NAMES))
            self.assertFalse(references_scenario("Nothing hidden is named.", NAMES))

    def test_a_page_named_like_a_root_folder_stays_readable(self) -> None:
        for plain in ("Add the /home page", "Fix /data, /run and `/tmp`", 'href="/home"', "/home?tab=1"):
            with self.subTest(plain=plain):
                self.assertEqual(for_outside(plain, NAMES, ()), plain)
        for private in ("/home/ann/x.log", "/data/app", "/var/log/app.log", "../home/ann"):
            with self.subTest(private=private):
                self.assertNotIn(private, for_outside(f"see {private}", NAMES, ()))

    def test_a_long_text_without_spaces_takes_seconds(self) -> None:
        start = time.process_time()
        self.assertEqual(for_outside("测试" * 50_000, NAMES, ()), "测试" * 50_000)
        self.assertLess(time.process_time() - start, 5)

    def test_without_the_filter_the_reader_is_told_why(self) -> None:
        for broken in (mock.Mock(redact_text=mock.Mock(side_effect=RuntimeError)), None):
            with mock.patch.object(private_text, "plugin_host", lambda broken=broken: broken):
                with self.assertRaises(ValueError) as refused:
                    for_record("A note.", writing=True)
                for names in (NAMES, None):
                    for text in (str(refused.exception), f"Cannot record it. {refused.exception} See Kx9fWq7mZtPv2."):
                        self.assertEqual(for_reader(text, names), "Hermes could not check for secrets. Nothing was recorded.")
                self.assertNotIn("Kx9fWq7mZtPv2", for_reader("See Kx9fWq7mZtPv2.", NAMES))

    def test_a_tool_without_hermes_shows_nothing(self) -> None:
        """A program that runs Factonio's code alone binds the filter first. Without Hermes it withholds the text, and says so."""
        bare = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with isolated_hermes_home() as home:
            for name in ("a", "b"):
                (home / f"{name}.json").write_text(json.dumps({"transcript": f"Candidate {name} ran the tests."}))
            for argv, stdin, code, said in ((["eval_skills.py", "ab", "a.json", "b.json", "--phase", "build", "--json"], "", 0, "so they are withheld"),
                                            (["report_field.py", "--field", "total"], '{"total": 7}', 1, "withheld")):
                with self.subTest(tool=argv[0]):
                    done = subprocess.run([sys.executable, "-S", "-B", str(PLUGIN_ROOT / "tools" / argv[0]), *argv[1:]], input=stdin, cwd=home,
                                          capture_output=True, text=True, timeout=60, env=bare, check=False)
                    self.assertEqual(done.returncode, code, done.stderr)
                    self.assertIn(said, done.stdout + done.stderr)
                    self.assertNotRegex(done.stdout, "ran the tests|found")

    def test_a_text_is_checked_once_in_a_read_and_again_in_the_next(self) -> None:
        asked: list[str] = []
        saved: set[str] = set()

        def answer(text: str, *, force: bool) -> str:
            asked.append(text)
            return "hidden" if text in saved else text

        host = mock.Mock()
        host.redact_text.side_effect = answer
        with mock.patch.object(private_text, "plugin_host", lambda: host):
            self.assertEqual(for_record(["blue house"] * 50), ["blue house"] * 50)
            self.assertEqual(asked, ["blue house"])
            with private_text.one_read():
                for _ in range(3):
                    for_reader("green house", ())
                for_reader("green house", NAMES)
            self.assertEqual(asked, ["blue house", "green house"])
            saved.add("blue house")
            self.assertEqual(for_record(["blue house"]), ["hidden"])
            with private_text.one_read():
                self.assertEqual(for_reader("refund-twice.md", ()), "refund-twice.md")
                self.assertEqual(for_reader("refund-twice.md", NAMES), WITHHELD_BARRIER, "the same text, but another reader")
                self.assertEqual(for_reader("refund-twice.md", None), WITHHELD_BARRIER)

    def test_ordinary_data(self) -> None:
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
        for text in ("| password | required |", "| token | count |", "pass: 12 of 14", '{"pass": "12"}', "PASS: 1005-row finder", "tests pass: a2b3c4 (102)", "safe-1=pass | safe-2=pass | docs=fail", "no token: 0 of them", "<token>", "if token > limit", "The exit code is 4829", "password is required", "a key | b", "the key is test2026 ready",
                     '{"tokens": [3, 4]}', "API_KEY is set", "**Note:** the token expires"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertEqual(left, get_plugin_host().redact_text(text, force=True))

    def test_scenario_boundaries(self) -> None:
        for text in ("data/holdout/labels.csv", "hold out/in"):
            self.assertEqual(set(readers(text).values()), {text})
        for text in (r'\trefund-twice.md', r'\x1b[31mrefund-twice.md', '\x1b[31mrefund-twice.md',
                     '"FAIL\\nrefund-twice.md: 403"', "_refund-twice.md_", '"FAIL\\nholdout/a1-secret-case.md: 403"', "runs/data/holdout/a1.md", "see holdout/a1.md"):
            self.assertEqual(for_reader(text, NAMES), WITHHELD_BARRIER, text)

    def test_ordinary_words_reach_the_builder(self) -> None:
        """Finding M1 of #983: a plan, a request and a Build Card keep these word for word."""
        for text in ("Use the design token: blue-500 for the button", "Passwords: show/hide toggle", "credentials: 'include'", "Return 401 when token=abc",
                     "signature: sha256 over the body", "The pin is 1234", "data/holdout/labels.csv", "Keep split data/holdout/ apart", "Move the hold out/in toggle",
                     "the --token flag is required", "token = createHmacSha256(body)", "prerefund-twice.md"):
            for who, left in readers(text).items():
                with self.subTest(text=text, who=who):
                    self.assertEqual(left, get_plugin_host().redact_text(text, force=True))

    def test_a_rare_line_break_hides_nothing(self) -> None:
        for gap in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029":
            self.assertEqual(set(readers(f"0{gap}ho\x1b[31mldout/x").values()), {WITHHELD_BARRIER}, repr(gap))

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
