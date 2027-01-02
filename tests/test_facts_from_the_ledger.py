"""Decisions move to the ledger and never back. Written by the reviewer.

A module that decides something may not start to read facts out of a Card's text or a run's report, or write another row that only the
old Trail keeps. Each number below may only go down. A number that is too high fails as well, so that what a change gained is kept.
All of them are gone when Builds, reviews and the remaining Cards are events.

It counts uses of the readers named here. Text that a module takes apart by itself is not seen: that is for the review of a change.
Screens, metrics, summaries and the Trail itself only show things. They move afterwards and are not counted.
"""

from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'tools'), *sys.path]):
    import check_text_decisions as guard

from tests import test_architecture_invariants as arch

SHOWS_ONLY = ("projections", "metrics", "summaries", "trail", "evals")
CARD_TEXT = frozenset({
    "card_header_block", "header_stamp", "header_once", "header_stamps", "classify_phase", "parse_arena_tag", "parse_workstream_mode",
    "parse_unit_slug", "parse_panel_tag", "parse_specialist_stamp", "parse_amendment_stamp", "parse_amendment_reason", "parse_promise_digest",
    "amendment_stamps", "parse_repeated_blockers", "parse_mandatory_findings", "stamped_parent",
    "declared_outputs", "define_card_from_row"})
RUN_RESULTS = frozenset({
    "load_runs_by_task", "non_review_verdict", "metadata_verdict",
    "local_target_from_metadata", "has_pr_metadata"})
OLD_RECORD = frozenset({"record_transition"})
READERS = CARD_TEXT | RUN_RESULTS | OLD_RECORD

# Module: how often it uses a reader. Only ever lower a number or remove a line.
LEFT: dict[str, int] = {
    "dashboard.evidence_drafter": 1,
    "entrypoints.agent_tools_intervention": 1,
    "entrypoints.agent_tools_verify_handoff": 1,
    "foundation.store_kanban": 1,
    "orchestrator.build": 1,
    "orchestrator.common": 1,
    "orchestrator.define_guardrails": 1,
    "orchestrator.pause": 1,  # running Card display only
    "orchestrator.specialists": 2,
    "repos.worktree_hooks": 1,
    "runtime.summary_hooks": 1,
    "runtime.watchdog": 1,
    "verification.define_outputs": 6,
    "verification.findings_ledger": 1,
    "verification.panel": 12,
    "verification.panel_parts.stamps": 4,
    "verification.pause": 1,  # classify unfinished Cards and check a newly created lane's head
    "verification.retry_assessment": 7,
    "verification.review_correction": 6,
}


def uses(source: str) -> int:
    """How often the code uses a reader: called, or passed on. Importing or defining one is not a use."""
    names = (node.id if isinstance(node, ast.Name) else node.attr for node in ast.walk(ast.parse(source))
             if isinstance(node, (ast.Name, ast.Attribute)))
    return sum(name.lstrip("_") in READERS for name in names)


class TestFactsComeFromTheLedger(unittest.TestCase):
    maxDiff = None

    def test_no_decision_reads_more_from_cards_or_reports_than_before(self) -> None:
        found = {mod: n for mod in arch.MODULES if mod.split(".")[0] not in SHOWS_ONLY and (n := uses(arch._source(mod)))}
        self.assertEqual({m: (n, LEFT.get(m, 0)) for m, n in found.items() if n > LEFT.get(m, 0)}, {},
                         "as (now, before): decide from the ledger instead")
        self.assertEqual({m: (found.get(m, 0), n) for m, n in LEFT.items() if found.get(m, 0) < n}, {},
                         "as (now, before): fewer than before, so lower the number or remove the line")

    def test_every_reader_named_here_still_exists(self) -> None:
        defined = {node.name.lstrip("_") for mod in arch.MODULES for node in ast.walk(ast.parse(arch._source(mod)))
                   if isinstance(node, ast.FunctionDef)}
        self.assertEqual(READERS - defined, set(), "it is gone: remove its name")

    def test_the_count_sees_a_call_an_alias_and_a_function_passed_on(self) -> None:
        self.assertEqual(uses("from x import classify_phase\n"), 0)
        self.assertEqual(uses("def classify_phase(task): ...\n"), 0)
        self.assertEqual(uses("phase = classify_phase(task)\n"), 1)
        self.assertEqual(uses("phase = stamps.classify_phase(task)\nrun(_classify_phase, key=non_review_verdict)\n"), 3)


class TestTextDecisions(unittest.TestCase):
    def test_both_languages_distinguish_decisions_from_reading(self):
        pairs = [
            ('phase', 'title.startswith("[build]")', 'title.startsWith("[build]")', 'kind == "build"'),
            ('owner', 'workstream.startswith(repo)', 'workstream.startsWith(repo)', 'repo_id == expected'),
            ('gate', '"sign" in check.name.lower()', 'check.name.toLowerCase().includes("sign")', 'check.name == expected'),
            ('status', 'reason.endswith("is pending")', 'reason.endsWith("is pending")', 'status == "PENDING"'),
            ('retry', 'str(exc) == "try again"', 'err.message === "try again"', 'exit_code == 4'),
            ('action', 're.search(pattern, comment)', '/apply/.test(comment)', 'confirmed == expected'),
            ('target', 'body.split(":")[1]', 'body.split(":")[1]', 'manifest.target'),
            ('duplicate', 'SequenceMatcher(None, title, other).ratio()', 'similarity(title, other)', 'issue.duplicateOf'),
            ('count', 'title.count(word)', 'title.match(/abc/g).length', 'report.count'),
            ('retry', 'json.loads(raw)["message"].find(word)', 'JSON.parse(raw).message.indexOf(word)', 'response.code == 429'),
            ('action', '"wait" in explanation', 'explanation.includes("wait")', 'fact.waiting'),
            ('repo_id', 'name.split("-")[0]', 'name.split("-")[0]', 'repo.id'),
            ('identity', 'check.name[:40]', 'check.name.slice(0, 40)', 'check.name'),
            ('identity', 'redact(check.name)', 'redact(check.name)', 'check.id'),
            ('repeat_key', 'hash(message)', 'hash(message)', 'hash(status)'),
        ]
        files = {}
        for i, (sink, py, js, good) in enumerate(pairs):
            for ext, expr in [('py', py), ('tsx', js)]:
                files[f'bad{i}.{ext}'] = f'{sink} = {expr}'
                files[f'good{i}.{ext}'] = f'{sink} = {good}'
        files.update({
            'bad.py': 'def probe(x): return "a" in x.casefold()\nraw = response.message\nretry = probe(raw)',
            'bad.js': 'const probe = x => x.toLowerCase().includes("a"); const raw = response.message; const retry = probe(raw)',
            'bad.ts': 'function extract(x:string) { return x.split(":")[1] }; const target = extract(card.body)',
            'bad2helper.py': 'def extract(x): return x.split(":")[1]\ntarget = extract(card.body)',
            'good.py': 'def search(title, q): return q in title.lower()\nprint(message)\nshown = scrub(message)\n'
                       'records = stdout.split(chr(0))\nstatus = porcelain[0]\nreport = ET.fromstring(body)\n'
                       'def validate(title): return TITLE.fullmatch(title)\nconfirmed = typed == required',
            'good.ts': 'const search = (title:string) => title.includes(query); console.log(message); '
                       'const display = redact(message); const status = JSON.parse(body).status; '
                       'const records = stdout.split(String.fromCharCode(0)); const ok = typed === required; '
                       'const validate = (title:string) => /^[a-z]+$/.test(title); const report = parser.parseFromString(body, mime)',
        })
        sites = guard.scan(files)
        self.assertEqual({k.partition(':')[0] for k, _ in sites}, {f for f in files if f.startswith('bad')})
        self.assertTrue(all(line > 0 for _, line in sites))

    def test_inventory_is_exact_and_deletion_only(self):
        def scan(expr):
            return guard.scan({'example.py': expr})

        original = 'retry = "busy" in message'
        found = scan(original)
        site, _ = found[0]
        parts = dict.fromkeys(guard.OWNERS, '')
        empty = guard.inventory(parts)
        def entry(site, reason='retry reads message'):
            return guard.inventory({**parts, 'forge-outcomes': f'{site}\t{reason}'})

        before = entry(site)
        self.assertFalse(guard.violations(scan('\n' + original), before, before))
        self.assertFalse(guard.violations([], empty, before))
        self.assertTrue(guard.violations([], before, before))
        self.assertTrue(guard.violations(found, before, empty))
        self.assertTrue(guard.violations(found * 2, before + before, before))
        self.assertTrue(guard.violations(found * 2, before, before))
        self.assertTrue(guard.violations(found, entry(site, 'changed'), before))
        swapped = scan('retry = "retry" in message')
        self.assertTrue(guard.violations(swapped, entry(swapped[0][0]), before))
        self.assertTrue(guard.violations(swapped, before, before))
        with self.assertRaises(ValueError):
            entry(site, ' ')
        with self.assertRaises(ValueError):
            guard.inventory({**parts, 'unknown': ''})

    def test_base_is_the_committed_inventory_not_a_local_ceiling(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            def git(*args):
                subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args],
                               cwd=root, check=True, capture_output=True)

            def check():
                return subprocess.run([sys.executable, guard.__file__, '--base', 'HEAD'], cwd=root,
                                      text=True, capture_output=True)

            git('init')
            directory = root / guard.DIRECTORY
            directory.mkdir(parents=True)
            for owner in guard.OWNERS:
                (directory / f'{owner}.tsv').touch()
            py = root / 'src/factonio/a new.py'
            ts = root / 'src/desktop/new.ts'
            for path in (py, ts):
                path.parent.mkdir(parents=True)
                path.touch()
            git('add', '.')
            git('commit', '-m', 'debt removed')
            clean = check()
            self.assertEqual(clean.returncode, 0, clean.stderr)
            py.write_text('retry = "busy" in message')
            ts.write_text('const phase = title.startsWith("[build]")')
            failed = check()
            self.assertNotEqual(failed.returncode, 0)
            for detail in ('a new.py:1', 'new.ts:1', 'recorded facts'):
                self.assertIn(detail, failed.stderr)
            sites = guard.scan({str(path.relative_to(root)): path.read_text() for path in (py, ts)})
            (directory / 'card-readers.tsv').write_text(''.join(f'{site}\trestored guess\n' for site, _ in sites))
            self.assertIn('only shrink', check().stderr)
            ts.unlink()
            self.assertIn('incomplete', check().stderr)

    def test_incomplete_scan_cannot_pass(self):
        with self.assertRaises(SyntaxError):
            guard.scan({'bad.py': 'if'})
        with self.assertRaises(subprocess.CalledProcessError):
            guard.scan({'bad.ts': 'const = ;'})
        with self.assertRaises(subprocess.CalledProcessError):
            guard.trusted('not-a-commit-for-this-test', guard.inventory(dict.fromkeys(guard.OWNERS, '')))


if __name__ == "__main__":
    unittest.main()