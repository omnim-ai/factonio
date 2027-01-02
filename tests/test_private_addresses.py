"""Address samples for transport parity, and Factonio's own local path and scenario guarantees."""

from __future__ import annotations

import re
import time
import unittest

from factonio.foundation.private_text import for_outside, for_reader, for_record
from factonio.foundation.host_bindings import get_plugin_host
from factonio.foundation.vocabulary import WITHHELD_BARRIER

MIXED = "x9KqT2mLw8ZrB4vNc7Yd"  # made up: small letters, capitals and digits
HEX = "3f2a9c41d07be5583f2a9c41d07be558"
LOWER = "k3j9x7q2m5w8r4t6z1n0p9b2"
CHECKOUT = "/workspace/shop"

# Transport corpus: the second item identifies the part tested by the former filter.
HIDE = (
    # An address that is itself a key: with a port, without a scheme, in capitals, percent-encoded.
    (f"https://hooks.slack.com/services/T0AB/B0AB/{MIXED}", MIXED),
    ("https://hooks.slack.com/services/T0/B0/x9", "B0/x9"),
    (f"https://hooks.slack.com:443/services/T0AB/B0AB/{MIXED}", MIXED),
    ("https://hooks.slack.com/triggers/T0AB/456/0123456789abcdef0123456789abcdef", "0123456789abcdef"),
    ("https://a.test/reset/MQ/c5x1ab-0123456789abcdef0123456789abcdef/", "0123456789abcdef"), ("https://a.test/email/verify/5/0123456789abcdef0123456789abcdef", "0123456789abcdef"),
    ("https://mainnet.infura.io/v3/0123456789abcdef0123456789abcdef", "0123456789abcdef"), ("https://hc-ping.com/3f2a9c41-d07b-4e55-8a11-9c0d1e2f3a4b", "3f2a9c41"),
    ("https://events.pagerduty.com/integration/0123456789abcdef0123456789abcdef/enqueue", "0123456789abcdef"),
    (f"https://www.figma.com/file/x?token={MIXED}", MIXED), (f"https://figma.com.evil.test/file/{MIXED}", MIXED),
    (f"hooks.slack.com/services/T0AB/B0AB/{MIXED}", MIXED),
    (f"HTTPS://HOOKS.SLACK.COM/services/T0AB/B0AB/{MIXED}", MIXED),
    (f"https://hooks.slack.com/%73ervices/T0AB/B0AB/{MIXED}", MIXED),
    ("https://discord.com/api/webhooks/12/aB3", "12/aB3"),
    ("https://discord.com:443/api/webhooks/12/aB3", "12/aB3"),
    ("discord.com/api/webhooks/12/aB3", "12/aB3"),
    ("https://api.telegram.org/bot12:Hk3/sendMessage", "Hk3"),
    ("https://acme.webhook.office.com/webhookb2/a1/IncomingWebhook/f0", "IncomingWebhook/f0"),
    ("https://webhook.site/3f2504e0-4f89-11d3-9a0c-0305e82c3301", "3f2504e0"),
    (f"https://hook.eu1.make.com/{LOWER}", LOWER),
    # A random value after a word that says what it is for.
    (f"https://chat.acme.test/hooks/{LOWER}", LOWER),
    ("https://a.test/api/webhook/a1b2c3d4e5f6a7b8", "a1b2c3d4"),
    (f"https://a.test/reset/{HEX}", HEX),
    (f"https://a.test/invite/{HEX}/accept", HEX),
    (f"/reset-password/{HEX} answers 500", HEX),
    (f"https://a.test/share/{MIXED}", MIXED),
    ("https://mattermost.acme.test/hooks/atpalwsc928djb2jep63jf7uzd", "atpalwsc"),
    ("https://a.test/magic-link/iF2kTktdsx77lt6mtBgqyx7q", "iF2kTktd"),
    ("https://a.test/rocket/hooks/x2GEMkwBesJLqeJja/Q1lzm5DZpLUvqfMzmtthKjnw", "Q1lzm5DZ"),
    # A random value in a parameter whose name says nothing.
    ("https://a.test/unsubscribe?t=ujOeHwdFcAefAZhnM6Jy8c1r&u=1", "ujOeHwdF"),
    ("https://a.test/x?sessionid=laXkDSIuGIWgIprVFIV4BLFF", "laXkDSIu"),
    ("https://a.test/login/callback?code=iF2kTktdsx77lt6mtBgqyx7q", "iF2kTktd"),
    # A secret parameter: whole names, also encoded, nested in another address or after the fragment.
    ("https://a.test/?token=abc", "abc"),
    ("https://a.test/?%74oken=abc123", "abc123"),
    ("https://a.test/?access_token=abc&x=1", "abc"),
    ("https://a.test/?accessToken=abc&x=1", "abc"),
    ("https://a.test/?client_secret=abc", "abc"),
    ("https://a.test/?api_key=abc", "abc"),
    ("https://a.test/?apikey=abc", "abc"),
    ("https://x.test/a?X-Amz-Signature=abc&x=1", "abc"),
    ("https://a.test/?sig=abc", "abc"),
    ("https://a.test/?pwd=hunter2", "hunter2"),
    ("https://a.test/?password=hunter2", "hunter2"),
    ("/in?otp=482913&x=1", "482913"),
    ("https://a.test/in?jwt=a.b.c", "a.b.c"),
    ("/reset?code=9f8e fails", "9f8e"),
    ("/login?code=482913", "482913"),
    (f"https://a.test/?key={MIXED}", MIXED),
    (f"https://a.test/?auth={HEX}", HEX),
    ("https://a.test/login?next=https%3A%2F%2Fb.test%2F%3Ftoken%3Dabc123secret", "abc123secret"),
    ("https://a.test/#access_token=abc", "abc"),
    (f"https://a.test/#{MIXED}", MIXED),
    ('{"url": "https:\\/\\/hooks.slack.com\\/services\\/T0\\/B0\\/x9Kq"}', "x9Kq"),
    # A folder of this computer inside an address.
    ("http://localhost:5173/@fs/home/ann/app/a.ts", "ann/app"),
    ("http://localhost/@fs%2Fhome%2Fann%2Fa.ts", "ann"),
    ("http://localhost:5173/@fs/C%3A%5CUsers%5Cann%5Capp", "ann"),
    ("http://127.0.0.1:80/srv/app/a.ts", "srv/app"),
    ("https://a.test/files/home/ann/a.ts", "ann/a.ts"),
)
HIDE_FOLDER = (  # a registered checkout, wherever it is
    "http://localhost/@x?f=%2Fworkspace%2Fshop%2Fprice.py", f"Fails in {CHECKOUT}/price.py", f"http://localhost{CHECKOUT}/price.py")

KEEP = (
    # Public pages and ordinary ids (the last check of #977).
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf", "GET /orders/01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "https://dashboard.stripe.com/test/payments/pi_3MtwBwLkdIwHu7ix28a3tqPa", "https://github.com/acme/app/pull/3/files#diff-0123456789abcdef0123456789abcdef",
    "https://claude.ai/design/p/3f2a9c41-d07b-4e55-8a11-9c0d1e2f3a4b?file=x9KqT2mLw8ZrB4vNc7Yd.html", "https://claude.ai/share/x9KqT2mLw8ZrB4vNc7Yd",
    "GET /api/Users/42/orders", "https://app.test/api/Users/42/orders",
    # Documents that people share by link.
    "Use the layout at https://www.figma.com/design/x9KqT2mLw8ZrB4vNc7Ydxy/Shop?node-id=12-345", "https://figma.com/file/x9KqT2mLw8ZrB4vNc7Ydxy/Shop",
    "https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#heading=h.gjdgxs",
    "https://drive.google.com/file/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlb/view", "https://www.loom.com/share/0123456789abcdef0123456789abcdef",
    # Words that only contain `key`, `code`, `sig` or `auth`, and those names with an ordinary value.
    "GET /search?keyword=red", "/shop?country_code=PT", "https://a.test/?design=1&zipcode=90210", "/list?sort_key=name&monkey=1",
    "https://docs.stripe.com/api/errors?author=ann", "/items?key=name", "/errors?code=404", "/shop?code=PT", "/posts?authors=2&signal=on",
    "/login?next=/admin", "https://a.test/?next=https%3A%2F%2Fb.test%2Fsettings%3Ftab%3Dmodels",
    "https://a.test/?signature_required=true&has_password=false&token_type=bearer", "/login?session=expired", "https://a.test/?cookie_consent=yes",
    "https://a.test/articles?session=2026", "/errors?code=E1234", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    # Routes that are named like something private.
    "http://localhost:3000/webhooks/payment_intent_succeeded", "https://a.test/webhooks/list", "/api/webhooks/42",
    "http://localhost:3000/private/notes/1", "https://a.test/home/settings", "http://localhost:3000/home/settings",
    "/reset-password/confirm", "https://a.test/invite/team-members", "/hooks/useTodos.ts", "https://a.test/share/summer-sale-2026",
    "/tokens and /secrets/list", "Redirect /admin to /login and close </script>.",
    "/invite/12345 and /share/a1b2", "POST /webhooks/github",
    # Long, but not a secret: commits, hashed files, ids, slugs, versions.
    "Checked #961@8a76085b4d9d0b4378f730ab394e59135403db92.",
    "https://hub.docker.com/layers/library/node/22/images/sha256-8a76085b4d9d0b4378f730ab394e59135403db92ffaabbccddeeff0011223344",
    "https://github.com/acme/app/blob/8a76085b4d9d0b4378f730ab394e59135403db92/src/MyComponentV2Controller.java#L12",
    "https://github.com/acme/app/commit/8a76085b4d9d0b4378f730ab394e59135403db92", "https://a.test/assets/index-BkT9x2aL.js",
    "https://a.test/assets/index-BkT9x2aLq8WzR3vN5cYd.js", "/static/main.3f2a9c41d07be558.css",
    "(see https://a.test/u/3f2504e0-4f89-11d3-9a0c-0305e82c3301)", "https://a.test/posts/How-To-Fix-2-Things-In-Vue3-And-React",
    "https://docs.python.org/3/library/re.html#re.sub", "https://a.test/docs#how-to-reset-a-password",
    "http://localhost:5173/settings?tab=models", "/media/logo.png and /builds/12 are 404",
    # Long words and numbers.
    "https://a.test/settings/notificationpreferences", "https://a.test/orders/20270101123456789012", "https://a.test/?sort=alphabeticalbycustomername",
    # A folder with a dot in its name is no host.
    "src/my.project/private/x9KqT2mLw8ZrB4vNc7Yd.ts", "packages/ui.kit/hooks/useTodos.ts",
    # A sentence about such names.
    "The token parameter is missing; rename key to id.", "hooks.slack.com is down", "Use ?token=... here? No: a header.",
)


def readers(text: str) -> dict[str, str]:
    return {"record": for_record(text), "reader": for_reader(text, ()), "outside": for_outside(text, (), (CHECKOUT,))}


def is_folder(secret: str) -> bool:
    """Whether the hidden part is a place on this computer and no secret."""
    return bool(re.match(r"ann\b|srv/", secret))


class TestPrivateAddresses(unittest.TestCase):
    maxDiff = None

    def test_only_local_folders_require_additional_filtering(self) -> None:
        for text, secret in HIDE:
            for reader, left in readers(f"See {text}").items():
                with self.subTest(text=text, reader=reader):
                    if not is_folder(secret):
                        self.assertEqual(left, get_plugin_host().redact_text(f"See {text}", force=True))
                        continue
                    if reader != "outside":
                        self.assertEqual(left, f"See {text}")
                        continue
                    self.assertNotIn(secret, left)
                    self.assertTrue(left.startswith("See "), "only the address goes")
                    self.assertIn("[withheld", left)

    def test_a_registered_checkout_never_leaves(self) -> None:
        for text in HIDE_FOLDER:
            with self.subTest(text=text):
                self.assertNotIn("price.py", for_outside(text, (), (CHECKOUT,)))
                self.assertEqual(for_reader(text, ()), text)

    def test_what_must_stay(self) -> None:
        for text in KEEP:
            for reader, left in readers(text).items():
                with self.subTest(text=text, reader=reader):
                    self.assertEqual(left, get_plugin_host().redact_text(text, force=True))

    def test_only_the_secret_parameter_goes(self) -> None:
        for reader, left in readers("GET https://a.test/list?page=2&token=abc&sort=name fails").items():
            with self.subTest(reader=reader):
                self.assertTrue(left.startswith("GET https://a.test/list?page=2&") and left.endswith("&sort=name fails"), left)

    def test_a_hidden_scenario_is_found_however_it_is_written(self) -> None:
        for text in ("https://a.test/?f=holdout%2Fvalue.md", "https://a.test/?f=%68oldout/value.md", "https://a.test/?f=holdout%252Fvalue.md"):
            with self.subTest(text=text):
                self.assertEqual(set(readers(text).values()), {WITHHELD_BARRIER})

    def test_a_long_text_takes_no_longer_than_its_length(self) -> None:
        """Four times the text takes about four times as long, on any machine. With the square of the length it would be sixteen times."""
        def seconds(text: str) -> float:
            took = []
            for _ in range(3):
                start = time.perf_counter()
                readers(text)
                took.append(time.perf_counter() - start)
            return max(min(took), .005)

        for part in ("https://a.test/", "aB3", "%25", "?token=", "&key=", "hooks.slack.com/", "webhook/", "https%3A%2F%2F", "#", "a.b/", "key=", "code:",
                     "\u200b", "\x1b[1m", "\u2028x"):
            with self.subTest(part=part):
                self.assertLess(seconds(part * (80_000 // len(part))) / seconds(part * (20_000 // len(part))), 9)


if __name__ == "__main__":
    unittest.main()
