"""Publish preview material (#473): the routing hint, the result manifest, live URLs, confined artifacts and what is
served of them. Filters: ``-k Routing | MaterialRules | Confinement | Served``."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from factonio.projections.preview_served import OMITTED, serve_artifact, serve_diagnostic
from factonio.repos import preview_files
from factonio.repos.build_records import recorded_preview_hint
from factonio.repos.preview_files import accept_artifact, read_artifact, read_result
from factonio.verification.preview import Artifact
from factonio.verification.preview_material import (
    DIAGNOSTIC_MAX_BYTES, DOWNLOAD, FILE_MAX_BYTES, IMAGE, PATH_MAX_CHARS, RESULT_MAX_BYTES, TEXT, TEXT_MAX_BYTES, VALUE_MAX_CHARS,
    MaterialRefused, artifact_path, check_payload, classify, download_name, live_url, parse_result, preview_hint,
    private_markers, size_limit,
)

PORT = 43127
HEAD, OTHER_HEAD, BRANCH = "a" * 40, "b" * 40, "feat/items"
ROOT = "/srv/Private Host/repo"
MARKERS = private_markers([ROOT])
# Ordinary words that would spell a hidden-scenario name if the line break between them were dropped.
TWO_LINES = ("We raised the threshold\noutput stayed the same.", "-threshold\n-output = 3", "on hold\r\nout of stock")
PNG, JPEG, WEBP = b"\x89PNG\r\n\x1a\n\0\0", b"\xff\xd8\xff\xe0\0\0", b"RIFF\x04\0\0\0WEBPVP8 "


def handoff(**over: Any) -> dict[str, Any]:
    return {"branch": BRANCH, "head_sha": HEAD, "preview_hint": "/items/42", **over}


class _Case(unittest.TestCase):
    def refused(self, call: Callable[[], Any], *leaks: str) -> str:
        with self.assertRaises(MaterialRefused) as caught:
            call()
        message = str(caught.exception)
        self.assertTrue(caught.exception.__suppress_context__ or caught.exception.__context__ is None)
        for leak in leaks:
            self.assertNotIn(leak, message)
        return message


class TestRouting(_Case):
    def test_safe_origin_relative_paths_are_kept_verbatim(self):
        for hint in ("/", "/items/42", "/items/", "/a/b.c/d_e~f-g/", "/...", "/" + "a" * (VALUE_MAX_CHARS - 1)):
            self.assertEqual(preview_hint(hint), hint)

    def test_every_other_hint_is_omitted(self):
        for hint in (None, 42, ["/x"], "", "items", "//host/x", "/a//b", "https://h/x", "/x?a=1", "/x#f", "/.", "/..",
                     "/a/../b", "/a/./b", "/a/..", "/%2e%2e", "/a%20b", "/a\\b", "/a b", "/a\n", "/a\x00", "/é", "/$HOME",
                     "/`id`", "/a:b", "/a@b", "/holdout/case", "/plugin-data/factonio/work", "/x/.hermes/y",
                     "/" + "a" * VALUE_MAX_CHARS):
            self.assertIsNone(preview_hint(hint), hint)

    def hint(self, *metadata: Any, branch: str = BRANCH, head_sha: str = HEAD) -> Optional[str]:
        runs = [{"metadata": m if m is None or isinstance(m, str) else json.dumps(m)} for m in metadata]
        return recorded_preview_hint(runs, branch=branch, head_sha=head_sha)

    def test_the_hint_comes_from_the_newest_handoff_at_the_exact_branch_and_head(self):
        self.assertEqual(self.hint(handoff()), "/items/42")
        self.assertEqual(self.hint(handoff(preview_hint="/old"), handoff()), "/items/42")
        self.assertEqual(self.hint(handoff(), None), "/items/42", "a run that recorded nothing is not a handoff")
        self.assertIsNone(self.hint(handoff(), branch="feat/item"))
        self.assertIsNone(self.hint(handoff(), head_sha=OTHER_HEAD))
        self.assertIsNone(self.hint(handoff(), head_sha=HEAD[:12]))
        self.assertIsNone(self.hint(handoff(head_sha=HEAD[:12])))
        self.assertIsNone(self.hint(handoff(branch=""), branch=""))
        self.assertIsNone(self.hint())

    def test_an_earlier_handoff_never_supplies_the_hint(self):
        for newer in (handoff(preview_hint=None), handoff(preview_hint="//evil"), handoff(head_sha=OTHER_HEAD),
                      {"branch": BRANCH, "head_sha": HEAD}, {"note": "blocked"}, "{broken", "[]"):
            self.assertIsNone(self.hint(handoff(), newer), newer)


class TestMaterialRules(_Case):
    def parse(self, raw: Any, kind: str = "live") -> str:
        data = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
        return parse_result(data, kind, port=PORT, markers=MARKERS)

    def url(self, value: str) -> str:
        return live_url(value, port=PORT, markers=MARKERS)

    def test_the_manifest_holds_exactly_the_declared_field(self):
        self.assertEqual(self.parse({"url": "https://review.example/items/42"}), "https://review.example/items/42")
        self.assertEqual(self.parse({"artifact": "out/report.md"}, "artifact"), "out/report.md")
        live = '{"url": "https://review.example/"}'
        for raw in ({}, [], "https://review.example/", None, {"url": None}, {"url": 1}, {"url": ["https://a.example"]},
                    {"artifact": "report.md"}, {"url": "https://a.example", "artifact": "report.md"},
                    {"url": "https://a.example", "note": 1}, b"", b"{", b"\xff\xfe", b"\xef\xbb\xbf" + live.encode(),
                    live.encode("utf-16"), (live + live).encode(), live.encode() + b"x",
                    b'{"url": "https://a.example", "url": "https://b.example"}',
                    b'{"url": "https://a.example", "\\u0075rl": "https://b.example"}',
                    b'{"url": NaN}', b'{"url": 1e999}', b'{"url": -Infinity}', b"[" * RESULT_MAX_BYTES):
            self.refused(lambda raw=raw: self.parse(raw))
        self.refused(lambda: self.parse({"url": "https://a.example"}, "artifact"))
        self.refused(lambda: self.parse({"url": "https://a.example"}, "other"))

    def test_the_manifest_is_bounded(self):
        live = b'{"url": "https://review.example/"}'
        self.assertTrue(self.parse(live.ljust(RESULT_MAX_BYTES)))
        self.assertIn("too large", self.refused(lambda: self.parse(live.ljust(RESULT_MAX_BYTES + 1))))

    def test_allowed_live_urls_are_returned_unchanged(self):
        for url in ("https://review.example", "https://Review.Example:8443/a?b[]=c&d=%20e#f", "https://a-b.xn--p1ai/",
                    "https://intranet/x", "https://203.0.113.7/", "https://[2001:db8::7]:65535/", "https://9to5.example/",
                    "https://review.example/home/items?next=%2Fitems%2F42", "https://app.hermes.example/a%252Fb",
                    f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}/x", f"http://[::1]:{PORT}/x?y#z",
                    f"https://localhost:{PORT}/", "https://a.example/" + "x" * (VALUE_MAX_CHARS - 18)):
            self.assertEqual(self.url(url), url)

    def test_a_host_name_has_at_most_253_characters(self):
        host = ("a" * 49 + ".") * 5
        self.assertTrue(self.url(f"https://{host}abc/"))
        self.refused(lambda: self.url(f"https://{host}abcd/"))

    def test_other_live_urls_are_refused(self):
        for url in ("", "review.example", "//review.example/", "/items", "https:/review.example", "https:review.example",
                    "https://", "https:///x", "HTTPS://review.example", "javascript:alert(1)", "file:///etc/hosts",
                    "ftp://review.example/", "data:text/html,x", "ws://localhost:1/",
                    "https://u@review.example/", "https://u:p@review.example/", "https://a.example@b.example/",
                    "https://a.example\\@b.example/", "https://a.example\\b", "https://a b.example/", " https://a.example",
                    "https://a.example/ ", "https://a.example/\n", "https://a.example/\t", "https://a.example/é",
                    "https://é.example/", "https://a%2eexample/", "https://a..example/", "https://a.example./",
                    "https://-a.example/", "https://a_b.example/", "https://" + "a" * 64 + ".example/",
                    "https://" + "a." * 127 + "example/", "https://a.example:/", "https://a.example:0/",
                    "https://a.example:080/", "https://a.example:65536/", "https://a.example:99999/", "https://a.example:x/",
                    "https://1.2.3/", "https://1.2.3.4.5/", "https://01.2.3.4/", "https://a.1/", "https://a.0x7f/",
                    "https://[::1/", "https://::1/", "https://[1.2.3.4]:80:1/", "https://[fe80::1%25eth0]/",
                    "https://a.example/%", "https://a.example/%zz", "https://a.example/%00", "https://a.example/?q=%0d%0aX",
                    "https://a.example/%250a", "https://a.example/%7f", "https://a.example/%c2%85", "https://a.example/%ff",
                    "https://a.example/<b>", 'https://a.example/"', "https://a.example/" + "x" * (VALUE_MAX_CHARS - 17)):
            self.refused(lambda url=url: self.url(url))

    def test_brackets_hold_only_an_ipv6_literal(self):
        for url in ("https://[1.2.3.4]/", "https://[10.0.0.5]:8443/x", "https://[a.example]/", "https://2001:db8::7/"):
            self.refused(lambda url=url: self.url(url))
        for url in ("https://[2001:db8::7]/", "https://1.2.3.4/", "https://10.0.0.5:8443/x"):
            self.assertEqual(self.url(url), url)

    def test_a_file_uri_in_a_live_url_is_refused_in_any_escaping(self):
        for uri in ("file:///home/alice/x", "file://localhost/home/alice/x", "FILE:/opt/x", "file:///data/x",
                    "sqlite:///home/alice/x.db", "file%3A%2F%2F%2Fhome%2Falice%2Fx", "%2566ile%253A///srv/x"):
            for rest in (f"/open?f={uri}", f"/open#{uri}", f"/open/{uri}"):
                self.assertIn("private", self.refused(lambda rest=rest: self.url(f"https://a.example{rest}"), "alice"))
        for url in ("https://a.example/open?f=https://b.example/home/x", "https://review.example/home/items",
                    "https://a.example/profile:/x", "https://a.example/file/home"):
            self.assertEqual(self.url(url), url)

    def test_a_root_is_matched_on_path_boundaries_and_never_in_the_authority(self):
        markers = private_markers(["/app"])
        for url in ("https://app.example/", "https://app/", "https://app:8443/items", "https://a.example/app.html",
                    "https://a.example/app-old/x", "https://a.example/apps"):
            self.assertEqual(live_url(url, port=PORT, markers=markers), url)
        for url in ("https://a.example/app", "https://a.example/app/x", "https://a.example/?f=%2Fapp%2Fx",
                    "https://a.example/x?f=/app&y=1", "https://app/app/x"):
            self.refused(lambda url=url: live_url(url, port=PORT, markers=markers))
        for path in ("dist/app.html", "dist/app-1/x", "app/x"):
            self.assertEqual(artifact_path(path, markers=markers), path)
        self.refused(lambda: artifact_path("dist/app/x", markers=markers))
        for text in ("<a href='dist/app.html'>", "/apple", "x/app_old"):
            check_payload(text.encode(), DOWNLOAD, "", markers=markers)
            check_payload(text.encode("utf-16"), DOWNLOAD, "", markers=markers)
        for text in ("/app/x", "cwd=/app\nnext", "cwd=/app", "in /app.", "/a\npp\nnext"):
            self.refused(lambda text=text: check_payload(text.encode(), DOWNLOAD, "", markers=markers))
            self.refused(lambda text=text: check_payload(text.encode("utf-16"), DOWNLOAD, "", markers=markers))
        self.refused(lambda: check_payload(b"/x/plugin-data/fact\nonio-2", DOWNLOAD, "", markers=markers))
        self.refused(lambda: check_payload(b"\x7fELF\xff\0/app\0GLIBC", DOWNLOAD, "", markers=markers))

    def test_loopback_needs_its_exact_spelling_and_the_assigned_port(self):
        for host in ("localhost", "127.0.0.1", "[::1]"):
            for scheme in ("http", "https"):
                for port in ("", ":80", f":{PORT + 1}", f":0{PORT}", f":{PORT}0"):
                    self.refused(lambda url=f"{scheme}://{host}{port}/": self.url(url))
        for host in ("LOCALHOST", "localhost.", "app.localhost", "localhost.localdomain", "127.0.0.2", "127.1",
                     "2130706433", "0x7f.0.0.1", "0x7f000001", "0177.0.0.1", ".".join("0000"), "0", "[::]", "[::ffff:127.0.0.1]",
                     "[::ffff:7f00:1]", "[::127.0.0.1]", "[0:0:0:0:0:0:0:1]", "[::0001]", "224.0.0.1", "[ff02::1]"):
            for scheme in ("http", "https"):
                self.refused(lambda url=f"{scheme}://{host}:{PORT}/": self.url(url))
        for host in ("review.example", "192.168.1.4", "[2001:db8::7]"):
            self.refused(lambda url=f"http://{host}:{PORT}/": self.url(url))

    def test_a_url_naming_private_data_is_refused_in_any_escaping(self):
        for rest in ("/srv/private%20host/repo/x", "/x?f=%2Fsrv%2FPrivate%2520Host%2Frepo", "/?f=/home/someone/x",
                     "/?f=C:%5CUsers%5Cx", "/holdout/case", "/hold%6fut/case", "/hol%E2%80%8Bdout/case",
                     "/plugin-data/factonio/work", "/#%2Ehermes/x"):
            self.assertIn("private", self.refused(lambda rest=rest: self.url(f"https://a.example{rest}"), rest))

    def test_artifact_paths_are_relative_and_plain(self):
        for path in ("report.md", "a/b/c.png", "my report.pdf", "données.txt", ".txt", "..."):
            self.assertEqual(artifact_path(path, markers=MARKERS), path)
        for path in ("", "/etc/hosts", "../x", "a/../b", "a/..", "./a", "a/./b", "a//b", "a/", ".", "..", "a\\b", "a\0b",
                     "a\nb", "a\u202eb", "a\ud800", "x" * (VALUE_MAX_CHARS + 1), None, 3, "~/x", "C:/x", "holdout/a.md",
                     "ho\u3000ldout", ".hermes/x", "srv/x/srv/private host/repo/a"):
            self.refused(lambda path=path: artifact_path(path, markers=MARKERS))

    def test_an_accepted_path_fits_the_stored_artifact(self):
        for path in ("x" * PATH_MAX_CHARS, "a/ b /c"):
            self.assertEqual(artifact_path(path, markers=MARKERS), path)
            Artifact(path, TEXT, 1, "0" * 64, ((1, 1),))
        for path in ("x" * (PATH_MAX_CHARS + 1), " a.md", "a.md "):
            self.refused(lambda path=path: artifact_path(path, markers=MARKERS))
            with self.assertRaises(ValueError):
                Artifact(path, TEXT, 1, "0" * 64, ((1, 1),))

    def test_the_file_name_alone_decides_the_display(self):
        for display, names in ((TEXT, ("a.txt", "a.md", "a.markdown", "a.json", "a.diff", "a.PATCH")),
                               (IMAGE, ("a.png", "a.jpg", "a.jpeg", "d/a.WEBP")),
                               (DOWNLOAD, ("a.pdf", "a.html", "a.svg", "a.js", "a.sh", "a.gif", "a", "a.txt.exe", "x.md/a"))):
            for name in names:
                self.assertEqual(classify(name)[0], display, name)
        self.assertEqual([classify(n)[1] for n in ("a.png", "a.jpg", "a.jpeg", "a.webp", "a.svg", "a.md")],
                         ["image/png", "image/jpeg", "image/jpeg", "image/webp", "application/octet-stream", "text/plain"])

        self.assertEqual([size_limit(d) for d in (TEXT, IMAGE, DOWNLOAD)], [262144, 8388608, 8388608])

    def test_download_names_are_generated(self):
        digest = "0123456789abcdef" * 4
        for path, name in (("x/My Report.PDF", "preview-0123456789ab.pdf"), ("noext", "preview-0123456789ab.bin"),
                           ("a.é", "preview-0123456789ab.bin"), ("a.x;y", "preview-0123456789ab.bin"),
                           ("a.abcdefghij", "preview-0123456789ab.abcdefghij"),
                           ("a.abcdefghijk", "preview-0123456789ab.bin")):
            self.assertEqual(download_name(path, digest), name)

    def check(self, name: str, data: bytes) -> None:
        check_payload(data, *classify(name), markers=MARKERS)

    def test_a_payload_matches_its_class(self):
        for name, data in (("a.png", PNG), ("a.jpg", JPEG), ("a.jpeg", JPEG), ("a.webp", WEBP), ("a.txt", b""),
                           ("a.html", b"<script>alert(1)</script>"), ("a.bin", bytes(range(256))),
                           ("a.md", f"{ROOT}: withheld when served, not refused".encode())):
            self.check(name, data)
        for name, data in (("a.png", JPEG), ("a.jpg", PNG), ("a.webp", b"RIFF\x04\0\0\0WAVE"), ("a.webp", WEBP[4:]),
                           ("a.png", b"<svg/>"), ("a.png", b""), ("a.png", b"\n" + PNG), ("a.txt", b"ok\xff"),
                           ("a.json", b"\xed\xa0\x80")):
            self.refused(lambda name=name, data=data: self.check(name, data))

    def test_an_opaque_payload_naming_private_data_is_refused(self):
        for text in (ROOT, ROOT.upper(), ROOT.replace("/", "\\/"), ROOT.replace("/", "\\\\"), "see holdout/case-1",
                     "/x/plugin-data/factonio/work", "/x/.hermes/y"):
            for name, data in (("a.html", text.encode()), ("a.bin", b"\xff\0" + text.encode("utf-16-le")),
                               ("a.png", PNG + text.encode())):
                self.refused(lambda name=name, data=data: self.check(name, data), text)
        self.refused(lambda: self.check("a.html", "see hold\u200bout/case-1".encode()))

    def test_words_on_two_lines_are_not_joined_into_a_private_name(self):
        for text in TWO_LINES:
            for name in ("a.html", "a.svg"):
                self.check(name, f"<p>{text}</p>".encode())
                self.check(name, f"<p>{text}</p>".encode("utf-16"))


class _Files(_Case):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "data"
        (self.data / "out").mkdir(parents=True)
        self.result = self.home / "result.json"
        self.result.write_text('{"artifact": "out/a.txt"}', encoding="utf-8")

    def put(self, rel: str, data: bytes) -> Path:
        path = self.data / rel
        path.write_bytes(data)
        return path

    def accept(self, rel: str = "out/a.txt") -> Any:
        return accept_artifact(self.data, rel, result_path=self.result, roots=[ROOT])

    def read(self, ref: Any) -> bytes:
        return read_artifact(self.data, ref, roots=[ROOT])


class TestConfinement(_Files):
    def test_an_accepted_artifact_is_read_back(self):
        self.put("out/a.txt", b"hello")
        ref = self.accept(read_result(self.result, "artifact", port=PORT, roots=[ROOT]))
        self.assertEqual((ref.path, ref.size_bytes, ref.display, len(ref.identity)), ("out/a.txt", 5, TEXT, 3))
        self.assertEqual(self.read(ref), b"hello")

    def test_links_and_special_files_are_refused_without_blocking(self):
        secret = self.home / "secret.txt"
        secret.write_text("secret", encoding="utf-8")
        (self.data / "out/a.txt").symlink_to(secret)
        (self.data / "linked").symlink_to(self.home, target_is_directory=True)
        os.link(secret, self.data / "hard.txt")
        os.mkfifo(self.data / "fifo.txt")
        (self.data / "dir.txt").mkdir()
        self.put("file", b"")
        for rel in ("out/a.txt", "linked/secret.txt", "hard.txt", "fifo.txt", "dir.txt", "missing.txt", "file/a.txt",
                    "../secret.txt", str(secret)):
            self.refused(lambda rel=rel: self.accept(rel), str(self.home))
        with socket.socket(socket.AF_UNIX) as server, contextlib.chdir(self.data):
            server.bind("s.txt")  # relative: a socket address holds about 100 bytes
        self.refused(lambda: self.accept("s.txt"))

    def test_the_data_directory_itself_is_no_symlink(self):
        self.put("out/a.txt", b"x")
        ref = self.accept()
        self.data.rename(self.home / "moved")
        self.data.symlink_to(self.home / "moved", target_is_directory=True)
        self.refused(self.accept)
        self.refused(lambda: self.read(ref))

    def test_sizes_are_bounded_per_class(self):
        for rel, start, limit in (("a.txt", b"", TEXT_MAX_BYTES), ("a.bin", b"", FILE_MAX_BYTES), ("a.png", PNG, FILE_MAX_BYTES)):
            self.put(rel, start.ljust(limit, b"x"))
            self.assertEqual(self.accept(rel).size_bytes, limit)
            self.put(rel, start.ljust(limit + 1, b"x"))
            self.assertIn("too large", self.refused(lambda rel=rel: self.accept(rel)))

    def test_changed_or_replaced_material_is_refused(self):
        def rewrite(path: Path) -> None:
            path.write_bytes(b"HELLO")

        def replace(path: Path) -> None:
            path.with_name("new").write_bytes(b"hello")
            path.with_name("new").replace(path)

        def replace_directory(path: Path) -> None:
            old = path.parent.rename(self.data / "old")
            path.parent.mkdir()
            (old / path.name).rename(path)

        def link(path: Path) -> None:
            os.link(path, self.home / "second")

        for change in (rewrite, replace, replace_directory, link, Path.unlink):
            with self.subTest(change.__name__):
                path = self.put("out/a.txt", b"hello")
                ref = self.accept()
                self.assertEqual(self.read(ref), b"hello")
                change(path)
                self.refused(lambda ref=ref: self.read(ref), str(self.home))
                (self.home / "second").unlink(missing_ok=True)

    def test_a_swap_or_write_during_the_read_is_refused(self):
        path = self.put("out/a.txt", b"hello")
        real = preview_files._read_file

        def grow(fd: int, limit: int) -> bytes:
            with mock.patch.object(preview_files.os, "fdopen", side_effect=appending):
                return real(fd, limit)

        def appending(fd: int, *args: Any, **kwargs: Any) -> Any:
            with path.open("ab") as fh:
                fh.write(b"!")
            return open(fd, *args, **kwargs)

        def swap_file(fd: int, limit: int) -> bytes:
            data = real(fd, limit)
            path.unlink()
            path.write_bytes(b"hello")
            return data

        def swap_directory(fd: int, limit: int) -> bytes:
            data = real(fd, limit)
            path.parent.rename(self.data / "old")
            path.parent.mkdir()
            return data

        for swap in (grow, swap_file, swap_directory):
            with self.subTest(swap.__name__), mock.patch.object(preview_files, "_read_file", swap):
                self.assertIn("changed", self.refused(self.accept))

    def test_every_bound_fact_is_checked_again(self):
        self.put("out/a.txt", b"hello")
        ref = self.accept()
        for change in ({"sha256": "0" * 64}, {"size_bytes": 4}, {"display": DOWNLOAD}, {"identity": ref.identity[1:]},
                       {"filename": "x.html"}, {"path": "../result.json"}):
            self.refused(lambda change=change: self.read(dataclasses.replace(ref, **change)))

    def test_the_result_manifest_is_no_artifact(self):
        self.result = self.put("result.json", b'{"artifact": "result.json"}')
        rel = read_result(self.result, "artifact", port=PORT, roots=[ROOT])
        self.refused(lambda: self.accept(rel))
        self.result.unlink()
        self.put("out/a.txt", b"x")
        self.refused(self.accept)

    def test_the_manifest_read_is_confined_and_bounded(self):
        def result() -> str:
            return read_result(self.result, "live", port=PORT, roots=[ROOT])

        self.result.write_text(json.dumps({"url": f"https://a.example{self.home}/x"}), encoding="utf-8")
        self.refused(result, str(self.home))
        self.result.write_bytes(b" " * (RESULT_MAX_BYTES + 1))
        self.assertIn("too large", self.refused(result))
        self.result.unlink()
        self.refused(result, str(self.home))
        real = self.home / "real.json"
        real.write_text('{"url": "https://a.example/"}', encoding="utf-8")
        self.result.symlink_to(real)
        self.refused(result)
        self.result.unlink()
        os.mkfifo(self.result)
        self.refused(result)
        self.result.unlink()
        real.rename(self.result)
        self.assertEqual(result(), "https://a.example/")

    def test_a_platform_without_the_safety_primitives_refuses(self):
        self.put("out/a.txt", b"x")
        for name, value in (("O_NOFOLLOW", 0), ("O_DIRECTORY", 0), ("O_NONBLOCK", 0), ("supports_dir_fd", set()),
                            ("supports_follow_symlinks", set())):
            with self.subTest(name), mock.patch.object(preview_files.os, name, value):
                self.refused(self.accept)

    def test_no_descriptor_is_left_open(self):
        self.put("out/a.txt", b"x")
        before = os.listdir("/dev/fd")
        self.accept()
        self.refused(lambda: self.accept("out/missing.txt"))
        self.refused(lambda: self.accept("out/a.txt/b"))
        self.assertEqual(len(os.listdir("/dev/fd")), len(before))


class TestServed(_Files):
    def serve(self, rel: str, data: bytes) -> Any:
        self.put(rel, data)
        return serve_artifact(self.data, self.accept(rel), roots=[ROOT])

    def test_text_is_served_inert_with_private_lines_withheld(self):
        served = self.serve("a.md", f"# <b>Hi</b>\nfrom {ROOT}/x\nin {self.data}/y\nat /home/someone/z\nend".encode())
        self.assertEqual(served.text, "# <b>Hi</b>\n[redacted]\n[redacted]\n[redacted]\nend")
        self.assertEqual((served.data, served.redacted, served.truncated), (None, True, False))
        plain = self.serve("a.diff", b"--- a\n+++ b\n")
        self.assertEqual((plain.text, plain.redacted, plain.truncated), ("--- a\n+++ b\n", False, False))

    def test_words_on_two_lines_are_served_verbatim(self):
        for text in TWO_LINES:
            for rel in ("a.md", "a.diff"):
                served = self.serve(rel, text.encode())
                self.assertEqual((served.text, served.redacted), (text, False))
            self.assertEqual(serve_diagnostic(text, roots=[ROOT]), (text, False, False))
        self.assertEqual(serve_diagnostic("a\nsee holdout/case-1\nb", roots=[]).text, "a\n[redacted]\nb")

    def test_a_file_uri_line_is_withheld(self):
        text = "Error\n    at file:///home/alice/.nvm/x.js:3\n-file://localhost/opt/x\nsee https://b.example/home/x"
        kept = "Error\n[redacted]\n[redacted]\nsee https://b.example/home/x"
        self.assertEqual(serve_diagnostic(text, roots=[]), (kept, True, False))
        self.assertEqual(self.serve("a.md", text.encode()).text, kept)

    def test_an_escaped_marker_withholds_the_whole_text(self):
        served = self.serve("a.json", ('{\n"p": "' + ROOT.replace("/", "\\/") + '"\n}').encode())
        self.assertEqual((served.text, served.redacted), ("[redacted]", True))

    def test_redaction_that_outgrows_the_limit_is_cut_and_said_so(self):
        served = self.serve("a.txt", b"\x01\n" * (TEXT_MAX_BYTES // 2))
        self.assertLessEqual(len(served.text.encode()), TEXT_MAX_BYTES)
        self.assertEqual((served.redacted, served.truncated), (True, True))

    def test_binary_material_is_served_as_its_verified_bytes(self):
        for rel, data, display in (("a.webp", WEBP, IMAGE), ("a.html", b"<script>1</script>", DOWNLOAD)):
            served = self.serve(rel, data)
            self.assertEqual((served.ref.display, served.text, served.data), (display, None, data))

    def test_diagnostics_are_redacted_before_the_cut(self):
        short = serve_diagnostic(f"npm ERR!\n{ROOT}/x failed\nexit 1\n", roots=[ROOT])
        self.assertEqual(short, ("npm ERR!\n[redacted]\nexit 1", True, False))
        whole = serve_diagnostic("x" * DIAGNOSTIC_MAX_BYTES, roots=[])
        self.assertEqual((len(whole.text), whole.omitted), (DIAGNOSTIC_MAX_BYTES, False))
        long = serve_diagnostic("start\n" + "é line\n" * 2000 + f"at {ROOT}/" + "y" * 9000 + "\nlast", roots=[ROOT])
        self.assertTrue(long.text.startswith(f"{OMITTED}é line\n") and long.text.endswith("é line\n[redacted]\nlast"))
        self.assertLessEqual(len(long.text.encode()), DIAGNOSTIC_MAX_BYTES)
        self.assertEqual((long.redacted, long.omitted), (True, True))
        one_line = serve_diagnostic("é" * 5000, roots=[])
        self.assertEqual(one_line.text, OMITTED + "é" * ((DIAGNOSTIC_MAX_BYTES - len(OMITTED)) // 2))

    def test_an_incomplete_diagnostic_withholds_the_line_it_was_cut_in(self):
        cut = serve_diagnostic(b"ok\nfrom /srv/Priv", roots=[ROOT], complete=False)
        self.assertEqual(cut, (f"{OMITTED}ok\n[redacted]", True, True))
        self.assertEqual(serve_diagnostic(b"bad \xff byte", roots=[]).text, "bad \ufffd byte")


if __name__ == "__main__":
    unittest.main()
