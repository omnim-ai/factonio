"""What the filters before the one rule hid may not be shown again (#983).

`fixtures/hidden_before_978.txt` holds the answers of the old filters, as they ran at a416b686f, for the texts that `texts()` makes: one
hexadecimal digit for four texts, a set bit for "hidden in the record". The list of texts is fixed: whoever changes it needs the old
code to make the answers again. Every value is made up.
"""

from __future__ import annotations

import itertools
import re
import unittest
from collections.abc import Iterator
from pathlib import Path

from factonio.foundation.private_text import for_outside, for_record

ANSWERS = Path(__file__).with_name("fixtures") / "hidden_before_978.txt"
A, B = "Kx9f", "Wq7mZtPv2"
VALUES = (*(A + sign + B for sign in ",;:()<>[]{}$&#@!?*~+=/\\|%."), *(sign + A + B for sign in "$<{([#&"), A + B + ")", A + B + "!",
          "swordfish", "hunter2", "P@ssw0rd", "demo1234", "9f3a" * 8, "482913", "x9KqT2mLw8ZrB4vNc7Yd", "$2b$12$" + B * 3, "Sunny-Day-42x", "a1b2c3")
NAMES = ("password", "DB_PASSWORD", "token", "API_TOKEN", "apiKey", "secret", "client-secret", "pwd", "PGPASSWORD", "aws_secret_access_key", "otp")
SHAPES = ("{n}={v}", "{n}: {v}", "{n} = '{v}'", '"{n}": "{v}"', "export {n}={v}", "--{n} {v}", "env {n}={v} npm test", "see {n}={v}, then go", "({n}={v})",
          '{{"log":"start\\n{n}={v}"}}', "a\n{n}={v}\nb", "- {n}: {v}", "https://a.test/x?{n}={v}&b=1", "use {n}: {v} here", "_{n}={v}_", "FAIL {n}={v}: 403",
          "curl -H '{n}: {v}' x")
WHOLE = ("postgres://app:{v}@db.internal/x", "redis://:{v}@h:6379", "curl -u ann:{v} https://a.test", "mysql -u root -p{v} db", "docker login -u ann -p {v}",
         "htpasswd -b /etc/nginx/.htpasswd admin {v}", "Authorization: Basic {v}", "Bearer {v}", "sshpass -p {v} ssh a@b", "setx /M DB_PASSWORD {v}")


def texts() -> Iterator[tuple[str, str, str]]:
    """The shape, the value and the text."""
    for shape, name, value in itertools.product(SHAPES, NAMES, VALUES):
        yield shape, value, shape.replace("{{", "\x01").replace("}}", "\x02").replace("{n}", name).replace("{v}", value).replace("\x01", "{").replace("\x02", "}")
    for shape, value in itertools.product(WHOLE, VALUES):
        yield shape, value, shape.replace("{v}", value)


def shown(text: str, value: str) -> bool:
    return (B if B in value else value) in text


def hidden_before() -> list[bool]:
    return [bool(int(digit, 16) >> bit & 1) for digit in ANSWERS.read_text(encoding="ascii").strip() for bit in range(4)]


def may_show(shape: str, value: str) -> bool:
    """The exceptions, each for a reason."""
    if shape == "use {n}: {v} here":  # a sentence, as in `use the design token: blue-500 here`: the value has to look like a secret
        return bool(re.fullmatch(r"[a-z]+\d*|\d+", value))
    if "?" in shape:  # these signs end a parameter in an address; inside a value they are written as `%26` and so on
        return value != value.strip("&#<") or bool(re.search(r"[&#<>]", value))
    return shape == "Bearer {v}" and value.isalnum() and (value.isalpha() or value.isdigit() or len(value) < 8)


class TestNothingIsShownAgain(unittest.TestCase):
    def test_what_was_hidden_before_stays_hidden(self) -> None:
        before, lost = hidden_before(), []
        rows = list(texts())
        self.assertIn(len(before) - len(rows), range(4), "one answer for every text")
        self.assertGreater(sum(before), 5000, "the answers of the old filters are there")
        for (shape, value, text), was_hidden in zip(rows, before, strict=False):
            if was_hidden and not may_show(shape, value) and shown(for_record(text), value):
                lost.append(text)
        self.assertEqual(lost, [])

    def test_what_leaves_this_computer_shows_no_more_than_the_record(self) -> None:
        for _, value, text in itertools.islice(texts(), 0, None, 7):
            if not shown(for_record(text), value):
                self.assertFalse(shown(for_outside(text, (), ()), value), text)


if __name__ == "__main__":
    unittest.main()
