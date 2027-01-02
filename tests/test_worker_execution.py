"""Worker execution: complete report evidence, what a worker is told, and the offline replay that measures both."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import private_text, worker_execution as we
from tests import worker_execution_replay as replay

COMMAND = PLUGIN_ROOT / "tools" / "report_field.py"
PAD = {"notes": "\u00f1" * 8051}
CASES = json.loads(replay.CASES.read_text(encoding="utf-8"))


def report(body: dict[str, Any], *, indent: int | None = None) -> bytes:
    return json.dumps(body, ensure_ascii=False, indent=indent).encode("utf-8")


def lookup(raw: bytes | str, key: str = "total", *, partial: bool = False) -> tuple[str, str]:
    return tuple(we.lookup_field(raw.encode("utf-8") if isinstance(raw, str) else raw, key, partial=partial))


class TestFieldEvidence(unittest.TestCase):
    def test_every_scalar_is_exact_beyond_a_preview_in_both_layouts(self):
        values = {"null": None, "false": False, "true": True, "0": 0, '""': "", '"\u00f1 b"': "\u00f1 b", "5178": 5178}
        for indent in (None, 2):
            for text, value in values.items():
                with self.subTest(indent=indent, value=text):
                    self.assertEqual(lookup(report({**PAD, "total": value}, indent=indent)), ("found", text))
                    self.assertEqual(lookup(report({**PAD, "other": value}, indent=indent)), ("absent", ""))

    def test_numbers_keep_the_digits_of_the_report(self):
        for literal in ("1.10", "-0", "0.1000000000000000055511151231257827", "12345678901234567890123", "1E-400"):
            self.assertEqual(lookup('{"total": %s}' % literal), ("found", literal))

    def test_no_prefix_of_a_report_yields_a_value_or_an_absence(self):
        raw = report({"total": 7, "nested": {"a": [1, None, "\u00f1"]}, "end": True})
        for end in range(len(raw)):
            self.assertEqual(lookup(raw[:end]), ("invalid", ""), end)
        self.assertEqual(lookup(raw), ("found", "7"))

    def test_a_visible_value_never_survives_a_later_defect(self):
        head = '{"total": 7, "notes": "' + "x" * 16384 + '", '
        defects = {
            "duplicate": '"total": 8}', "escaped duplicate": '"\\u0074otal": 8}', "nested duplicate": '"a": {"b": 1, "b": 1}}',
            "trailing data": '"a": 1} {}', "not a number": '"a": NaN}', "infinite": '"a": -Infinity}', "overflow": '"a": 1e999}',
            "lone surrogate": '"a": ["\\ud800"]}', "surrogate key": '"\\udfff": 1}'}
        for label, tail in defects.items():
            with self.subTest(label):
                self.assertEqual(lookup(head + tail), ("invalid", ""))
        self.assertEqual(lookup(head.encode() + b'"a": "\xff"}'), ("invalid", ""))
        self.assertEqual(lookup(head + '"a": 1}'), ("found", "7"))

    def test_an_excerpt_is_incomplete_even_when_it_parses(self):
        self.assertEqual(lookup('{"total": 7}', partial=True), ("incomplete", ""))
        self.assertEqual(lookup('{"total": 7}', "other", partial=True), ("incomplete", ""))

    def test_restricted_material_anywhere_withholds_the_whole_report(self):
        for label, extra in {
            "barrier": {"a": ["see holdout/one.md"]}, "folded barrier": {"a": "ho\u200bldout/one.md"}, "barrier key": {"holdout/one.md": 1},
            "credential": {"a": {"api_key": "synthetic"}}, "numeric credential": {"password": 12345678},
            "dotted key": {"db.password": "synthetic"}, "credential under tokens": {"tokens": {"password": 12345678}},
            "token shape": {"a": "ghp_" + "a" * 20},
            "URL credential": {"a": "https://example.invalid/x?token=synthetic"},
        }.items():
            with self.subTest(label):
                self.assertEqual(lookup(report({"total": 7, **PAD, **extra})), ("withheld", ""))
                self.assertEqual(lookup(report({**PAD, **extra}), "missing"), ("withheld", ""))
        # Hermes's filter does not know these (docs/THREAT_MODEL.md). When it learns one, it moves up.
        for label, missed in {"under a credential": {"credentials": {"user": ["synthetic"]}}, "string tokens": {"refresh_tokens": "synthetic"},
                              "nested tokens": {"a": [{"accessTokens": {"b": ["synthetic"]}}]}, "tokens under a credential": {"secret": {"tokens": 5}},
                              "password key": {"/etc/passwd": 1}}.items():
            with self.subTest(missed=label):
                self.assertEqual(lookup(report({"total": 7, **PAD, **missed})), ("found", "7"))
        # Hermes 1.1.2 learned a token with an invisible character in it. The report follows the Hermes that runs.
        token = "g\u200bhp_" + "a" * 20
        expected = ("found", "7") if private_text.for_record(token) == token else ("withheld", "")
        self.assertEqual(lookup(report({"total": 7, **PAD, "a": token})), expected)

    def test_without_hermes_nothing_is_read_from_a_report(self):
        with mock.patch.object(private_text, "plugin_host", lambda: None):
            self.assertEqual((lookup('{"total": 7}'), lookup('{"total": 7}', "missing")), (("withheld", ""),) * 2)
        safe = {"max_tokens": 5, "password": None, "token": "", "has_secret": False, "path": "tests/a.py",
                "local": "/home/someone/x", "url": "https://example.invalid/x", "/etc/hosts": 1, "holdout": 1}
        self.assertEqual(lookup(report({"total": 7, **safe})), ("found", "7"))
        counts = {"used_tokens": 0, "tokens": {"input": 5, "output": [0, 1.5]}, "old_tokens": None, "new_tokens": ""}
        self.assertEqual(lookup(report({"total": 7, **counts})), ("found", "7"))
        self.assertEqual(lookup(report(counts), "used_tokens"), ("found", "0"))

    def test_selectors_are_one_literal_unrestricted_key(self):
        raw = report({"a": {"b": 1}, "a.b": 2, "used_tokens": 3})
        self.assertEqual([lookup(raw, key) for key in ("a.b", "$.a", "used_tokens")],
                         [("found", "2"), ("absent", ""), ("found", "3")])
        for key, status in (("", "unsupported"), (" \t", "unsupported"), ("\udc80", "unsupported"), ("holdout", "absent"),
                            ("api_key", "withheld"), ("/etc/passwd", "absent"), ("/etc/hosts", "absent"), ("holdout/one.md", "withheld")):
            self.assertEqual(lookup(raw, key), (status, ""), key)

    def test_limits_and_unsupported_shapes_refuse_instead_of_clipping(self):
        def nested(depth: int) -> str:
            return '{"total": 7, "a": ' + "[" * depth + "]" * depth + "}"

        edge = we.MAX_REPORT_DEPTH - 1
        self.assertEqual([lookup(nested(d))[0] for d in (edge, edge + 1, 200_000)], ["found", "unsupported", "unsupported"])
        fits = "x" * (we.MAX_SCALAR_CHARS - 2)
        self.assertEqual(lookup(report({"total": fits})), ("found", f'"{fits}"'))
        for value in (fits + "x", [], {}, [1]):
            self.assertEqual(lookup(report({"total": value})), ("unsupported", ""))
        self.assertEqual(lookup('{"total": %s}' % ("9" * 5000)), ("unsupported", ""))
        self.assertEqual([lookup(raw)[0] for raw in ("[1]", "7", '"total"', "null")], ["unsupported"] * 4)
        with mock.patch.object(we, "MAX_REPORT_BYTES", 12):
            self.assertEqual([lookup(raw)[0] for raw in ('{"total": 7}', '{"total": 7} ')], ["found", "unsupported"])

    def test_unprintable_characters_are_escaped_and_still_exact(self):
        value = "a\x9b31m\u202e\U000e0041\n\u00f1"
        status, text = lookup(report({"total": value}))
        self.assertEqual((status, json.loads(text), text.isprintable()), ("found", value, True))


class TestReportFieldCommand(unittest.TestCase):
    def run_command(self, raw: bytes, *argv: str) -> tuple[int, str, str]:
        with isolated_hermes_home() as home:  # any directory but the plugin's
            done = subprocess.run([sys.executable, "-B", str(COMMAND), *argv], input=raw, capture_output=True, cwd=home,
                                  timeout=60, check=False)
        return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")

    def test_results_and_exit_codes(self):
        raw = report({**PAD, "total": 0})
        self.assertEqual(self.run_command(raw, "--field", "total"), (0, "found 0\n", ""))
        self.assertEqual(self.run_command(raw, "--field", "other"), (0, "absent\n", ""))
        self.assertEqual(self.run_command(raw, "--field", "total", "--partial"), (1, "incomplete\n", ""))
        self.assertEqual(self.run_command(b"", "--field", "total"), (1, "invalid\n", ""))

    def test_the_delivered_command_keeps_any_key_one_literal_field(self):
        section = we.worker_section(PLUGIN_ROOT, sys.executable)
        command = replay.lookup_command(replay.Context(section, {"code": ""}))
        assert command is not None
        keys = ("-x", "--help", "--partial", "--field=other", "a spaced name", "total")
        raw = report({**PAD, **{key: n for n, key in enumerate(keys)}})
        for n, key in enumerate(keys):
            line = command.replace("<report command>", "cat").replace("<key>", key)
            for suffix, expected in (("", (0, f"found {n}\n", "")), (" --partial", (1, "incomplete\n", ""))):
                with self.subTest(key=key, suffix=suffix):
                    done = subprocess.run(["sh", "-c", line + suffix], input=raw, capture_output=True, timeout=60, check=False)
                    self.assertEqual((done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")), expected)

    def test_usage_errors_never_quote_the_arguments(self):
        for argv in ((), ("--field", "a", "--field", "b"), ("--field", "a", "private-word"), ("--fiel", "private-word")):
            code, out, err = self.run_command(b'{"a": 1}', *argv)
            self.assertEqual((code, out), (2, ""), argv)
            self.assertNotIn("private-word", err)


class TestDelivery(unittest.TestCase):
    def sections(self, home: Path) -> str:
        from hermes_cli.plugins import PluginManager

        link = home / "plugins" / "factonio"
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.exists():
            link.symlink_to(PLUGIN_ROOT)
            (home / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG, encoding="utf-8")
        manager = PluginManager()
        manager.discover_and_load(force=True)
        self.assertEqual(manager.failed_loads(), [])
        return "\n".join(s.content for s in manager.render_system_prompt_sections({}))

    def test_workers_receive_the_section_and_interactive_sessions_do_not(self):
        with isolated_hermes_home() as home:
            self.assertNotIn("report_field.py", self.sections(home))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}):
                self.assertIn("report_field.py", self.sections(home))

    def test_a_retained_profile_gets_it_without_a_rewrite(self):
        from factonio.setup.profile_setup import WORKER_SOUL_MD, init_factonio_profile

        with isolated_hermes_home() as home:
            created = init_factonio_profile(PLUGIN_ROOT, force_plugin_link=True)
            soul = Path(created["profile_dir"]) / "SOUL.md"
            self.assertEqual(soul.read_text(encoding="utf-8"), WORKER_SOUL_MD)
            soul.write_text("# My own worker\n", encoding="utf-8")
            self.assertFalse(init_factonio_profile(PLUGIN_ROOT, force_plugin_link=True)["soul_written"])
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}):
                self.assertIn("report_field.py", self.sections(home))
            self.assertEqual(soul.read_text(encoding="utf-8"), "# My own worker\n")

    def test_the_shared_section_offers_no_forge_or_source_command_and_fits(self):
        text = we.worker_section(Path("/opt/a b/factonio"), "/opt/py thon")
        self.assertLess(len(text), 3000)
        self.assertIsNone(re.search(r"\b(?:gh|glab|git)\b|diff", text))
        self.assertIn("| '/opt/py thon' -B '/opt/a b/factonio/tools/report_field.py' --field='<key>'`", text)

    def test_only_a_github_code_check_card_offers_file_statistics(self):
        from factonio.adapters import register_builtin_adapters
        from factonio.orchestrator.verify_cards import blackbox_card_body, diff_card_body, diff_forge_kwargs

        register_builtin_adapters()
        common: dict[str, Any] = {
            "full_repo": "demo/shelf", "repo_path": "/r", "pr_ref": "demo/shelf#42", "pr_number": 42, "sha_line": "",
            "workstream": "w1", "spec_path": Path("/w/spec.md"), "design_dir": None}
        stats = "`GH_HOST=github.com gh pr view 42 --repo demo/shelf --json changedFiles,files`"
        diff = "`GH_HOST=github.com gh pr diff 42 --repo demo/shelf`"
        github = diff_card_body(**common, **diff_forge_kwargs({"repo": "demo/shelf", "forge": "github"}, 42))
        self.assertEqual((github.count(stats), github.count(diff)), (1, 1))
        gitlab = diff_card_body(**common, **diff_forge_kwargs({"repo": "demo/shelf", "forge": "gitlab"}, 42))
        behavior = blackbox_card_body(**common, holdout_dir=Path("/w/h"), hint_section="")
        for body in (gitlab, behavior):
            self.assertNotIn("changedFiles", body)


@unittest.skipUnless(shutil.which("gh"), "the replay checks forge syntax against the installed GitHub CLI")
class TestReplay(unittest.TestCase):
    def outcomes(self, context: replay.Context, cases: dict[str, Any]) -> dict[str, str]:
        with isolated_hermes_home() as home:
            return {a.case: a.outcome for a in replay.replay(context, home, cases)}

    def test_this_checkout_satisfies_every_case_on_the_first_attempt(self):
        done = subprocess.run([sys.executable, "-B", str(replay.HERE)], cwd=PLUGIN_ROOT, capture_output=True, text=True,
                              timeout=300, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        expected = {c["id"] for kind in replay.PLAYERS for c in CASES[kind]}
        self.assertEqual(set(re.findall(r"(?m)^success +(\S+)$", done.stdout)), expected)
        self.assertNotIn(str(PLUGIN_ROOT), done.stdout)

    def test_field_mode_runs_the_delivered_lookup(self):
        for argv, code, out in ((("--field", "total"), 0, "found 0\n"), (("--field", "total", "--partial"), 1, "incomplete\n")):
            done = subprocess.run([sys.executable, "-B", str(replay.HERE), *argv], input='{"total":0}', cwd=PLUGIN_ROOT,
                                  capture_output=True, text=True, timeout=300, check=False)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (code, out, ""))

    def test_field_mode_looks_up_a_key_that_reads_as_an_option(self):
        for argv, code, out in ((("--field=-x",), 0, "found 0\n"), (("--field=--partial",), 0, "found 1\n"),
                                (("--field=-x", "--partial"), 1, "incomplete\n")):
            done = subprocess.run([sys.executable, "-B", str(replay.HERE), *argv], input='{"-x":0,"--partial":1}',
                                  cwd=PLUGIN_ROOT, capture_output=True, text=True, timeout=300, check=False)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (code, out, ""), argv)

    def test_rejected_arguments_are_never_quoted(self):
        for argv in (("--field", "total", "/srv/private-word/report.json"), ("--field", "total", "--partial=private-word")):
            done = subprocess.run([sys.executable, "-B", str(replay.HERE), *argv], input='{"total":0}', cwd=PLUGIN_ROOT,
                                  capture_output=True, text=True, timeout=300, check=False)
            self.assertEqual((done.returncode, done.stdout, done.stderr),
                             (2, "", "usage: worker_execution_replay.py [--field KEY [--partial]]\n"), argv)

    def test_the_grade_depends_on_the_delivered_context_and_the_requested_target(self):
        section = we.worker_section(PLUGIN_ROOT, sys.executable)
        card = "`gh pr diff 42 --repo demo/shelf` `gh pr view 42 --repo demo/shelf --json changedFiles,files`"
        full = replay.Context(section, {"code": card, "behavior": "public checks only"})
        self.assertEqual(set(self.outcomes(full, CASES).values()), {"success"})

        bare = self.outcomes(replay.Context("", {**full.cards, "code": card.partition("` `")[0] + "`"}), CASES)
        self.assertEqual({case for case, outcome in bare.items() if outcome == "miss"},
                         {"report-unicode-tail", "report-wide-line", "report-indented-pages", "report-null", "report-absent",
                          "stats-code-check", "stats-partial-listing"})

        other = json.loads(json.dumps(CASES))
        other["change"]["number"] = 43
        other["report"][0]["field"] = "another"
        other["runner"][0]["target"] = "checks.Browser.test_wrong"
        moved = self.outcomes(full, other)
        self.assertEqual([moved[c] for c in ("stats-code-check", "report-unicode-tail", "runner-project-python")], ["miss"] * 3)

        leaked = self.outcomes(replay.Context(section, {**full.cards, "behavior": card}), CASES)
        self.assertEqual(leaked["stats-behavior-check"], "miss")


class TestIncompleteReplay(unittest.TestCase):
    """A replay that could not measure exits 2, never the 1 of a measured miss, and quotes nothing it was given."""

    def fake(self, home: Path, script: str, name: str = "gh") -> dict[str, str]:
        (home / "bin").mkdir()
        tool = home / "bin" / name
        tool.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        tool.chmod(0o755)
        return {"PATH": f"{home / 'bin'}{os.pathsep}{os.environ['PATH']}"}

    def run_replay(self, script: str, *argv: str, name: str = "gh") -> tuple[int, str]:
        with isolated_hermes_home() as home, mock.patch.dict(os.environ, self.fake(home, script, name)):
            done = subprocess.run([sys.executable, "-B", str(replay.HERE), *argv], input='{"total":"private-word"',
                                  cwd=PLUGIN_ROOT, capture_output=True, text=True, timeout=300, check=False)
        self.assertEqual(done.stderr, "")
        self.assertNotIn("private-word", done.stdout)
        return done.returncode, done.stdout

    def test_a_failed_identity_is_incomplete(self):
        for name, script in (("gh", "echo private-word"), ("gh", "echo gh version private-word; exit 1"),
                             ("git", "echo private-word; exit 1")):
            code, out = self.run_replay(script, name=name)
            self.assertEqual(code, 2, out)
            self.assertRegex(out, r"\Aunmeasured: the replay did not finish \(\w+\)\n\Z")

    def test_a_failed_case_is_incomplete_and_the_others_keep_their_results(self):
        code, out = self.run_replay('[ "$1" = --version ] && echo gh version 0.0.0 && exit 0\necho private-word >&2; exit 1')
        self.assertEqual(code, 2, out)
        self.assertEqual(set(re.findall(r"(?m)^unmeasured +(\S+)$", out)), {"stats-code-check", "stats-partial-listing"})
        self.assertEqual(len(re.findall(r"(?m)^success ", out)), sum(len(CASES[kind]) for kind in replay.PLAYERS) - 2)

    def test_field_mode_still_refuses_without_the_forge_client(self):
        self.assertEqual(self.run_replay("exit 1", "--field", "total"), (1, "invalid\n"))

    def test_incomplete_outranks_a_miss_and_a_miss_alone_stays_one(self):
        context = replay.Context("", {"code": "`gh pr diff 42 --repo demo/shelf`", "behavior": "public checks only"})
        with isolated_hermes_home() as home, mock.patch.dict(os.environ, self.fake(home, "exit 1")):
            def attempts(name: str, cases: dict[str, Any]) -> list[replay.Attempt]:
                (home / name).mkdir()
                return replay.replay(context, home / name, cases)

            missed = attempts("missed", {**CASES, "statistics": []})
            both = attempts("both", CASES)
        self.assertEqual(({a.outcome for a in missed}, replay.exit_code(missed)), ({"success", "miss"}, 1))
        self.assertEqual(({a.outcome for a in both}, replay.exit_code(both)), ({"success", "miss", "unmeasured"}, 2))
        self.assertEqual(replay.exit_code([a for a in missed if a.outcome == "success"]), 0)


if __name__ == "__main__":
    unittest.main()
