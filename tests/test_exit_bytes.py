"""Exercise the shared table at the transport, not at a redactor mock."""

from __future__ import annotations

import json
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_one_rule import HIDE, KEEP, NAMES, ORDINARY, PATHS, ROOTS, SCENARIOS, SECRETS
from factonio.adapters.forges import GitHubForgeAdapter, GitLabForgeAdapter, LocalForgeAdapter
from factonio.config import config
from factonio.foundation import git_cli
from factonio.foundation.ports import CloseChangeReq, CreateChangeReq, ForgeError, LandReq
from factonio.foundation.private_text import for_outside
from factonio.metrics.otlp import encode_line
from factonio.repos.publish_remote import push_commit
from factonio.runtime import otlp_sinks, watchdog
from factonio.summaries import core, worker

ROWS = [*ORDINARY, *KEEP, *(s for s, _ in (*SECRETS, *PATHS, *HIDE)), *SCENARIOS]
EXPECTED = for_outside(ROWS, NAMES, ROOTS)
SHA = 'ab' * 20


class TestExitBytes(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(isolated_hermes_home())
        self.scenarios = config.holdout_dir_path('project')
        self.scenarios.mkdir(parents=True, exist_ok=True)
        for name in NAMES:
            (self.scenarios / name).touch()
        repos = {str(i): {'path': root} for i, root in enumerate(ROOTS)}
        self.enterContext(mock.patch.object(config, 'list_repos', return_value=repos))

    def test_create_close_and_merge(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs.get('input')))
            return subprocess.CompletedProcess(argv, 1, '', 'not sent')

        for adapter, cli in ((GitHubForgeAdapter(), 'gh'), (GitLabForgeAdapter(), 'glab')):
            repo = adapter.parse_spec('acme/app')
            view = {'state': 'OPEN', 'headRefOid': SHA} if cli == 'gh' else {'state': 'opened', 'sha': SHA, 'iid': 7}
            with git_cli.use_runner(run), mock.patch.object(adapter, '_pr_view' if cli == 'gh' else '_mr', return_value=view):
                for i, (row, want) in enumerate(zip(ROWS, EXPECTED, strict=True)):
                    calls.clear()
                    with self.assertRaises(ForgeError):
                        adapter.create_change(CreateChangeReq(repo, 'fix', 'main', SHA, row, row))
                    (argv, stdin), = calls
                    title, body = for_outside([row, row], NAMES, ROOTS)
                    self.assertEqual((argv[0], argv[argv.index('--title') + 1], stdin), (cli, title, body), i)
                    adapter.close_change(CloseChangeReq(repo, 7, 'superseded', comment=row))
                    adapter.land_change(LandReq(repo, 7, SHA, 'squash', commit_title=row))
                    (_, _), (close, _), (merge, _) = calls
                    self.assertIn(want if cli == 'gh' else 'body=' + want, close, i)
                    self.assertIn(want if cli == 'gh' else 'squash_commit_message=' + want, merge, i)
                calls.clear()
                with self.assertRaisesRegex(ValueError, 'forge_arguments'):
                    adapter.create_change(CreateChangeReq(repo, NAMES[0], 'main', SHA, 'ok'))
                self.assertEqual(calls, [])

    def test_chat_rereads_names_and_refuses_unsafe_route(self):
        host = mock.Mock()
        host.inject_message.return_value = True
        with mock.patch.object(worker, 'get_plugin_host', return_value=host):
            def send(key='session'):
                return worker.inject_session_notice(lambda: key, lambda: ('notice ', {'rows': ROWS}))

            self.assertTrue(send())
            host.inject_message.assert_called_once_with('notice ' + json.dumps({'rows': EXPECTED}, ensure_ascii=False),
                                                        role='user', session_key='session')
            self.assertFalse(send(NAMES[0]))
            self.assertEqual(host.inject_message.call_count, 1)
            (self.scenarios / NAMES[0]).unlink()
            self.assertTrue(send())
            self.assertIn(NAMES[0], host.inject_message.call_args.args[0])
            self.scenarios.rename(self.scenarios.with_name('moved'))
            self.scenarios.symlink_to('moved')
            self.assertFalse(send())
            self.assertEqual(host.inject_message.call_count, 2)

    def test_unknown_registry_is_not_an_empty_installation(self):
        host = mock.Mock()
        host.inject_message.return_value = True
        with mock.patch.object(worker, 'get_plugin_host', return_value=host), \
                mock.patch.object(config, 'read_plugin_settings_strict', return_value=None):
            value = {'note': 'See /unregistered/folder/x', 'password': 'sample', 'nested': [{'apiKey': 'sample2'}]}
            self.assertTrue(worker.inject_session_notice(lambda: 'owner', lambda: ('', value)))
            sent = json.loads(host.inject_message.call_args.args[0])
            self.assertEqual(sent, for_outside(value, NAMES, None))
            self.assertNotRegex(str(sent), 'unregistered|sample')

    def test_export_warning_does_not_log_the_damaged_name(self):
        with mock.patch.object(otlp_sinks, 'logger') as logger:
            otlp_sinks._warn_damaged({NAMES[0], SECRETS[0][0]})
            logger.warning.assert_called_once()
            self.assertIn('ledger', str(logger.warning.call_args))
            for private in (NAMES[0], SECRETS[0][1]):
                self.assertNotIn(private, str(logger.warning.call_args))

    def test_export_file_and_http(self):
        bodies = []

        class Collector(BaseHTTPRequestHandler):
            def do_POST(self):
                bodies.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        def request(rows):
            attrs = [{'key': f'text{i}', 'value': {'stringValue': row}} for i, row in enumerate(rows)]
            return {'resourceSpans': [{'resource': {'attributes': attrs}, 'scopeSpans': [{'spans': [
                {'name': 'work', 'attributes': attrs}]}]}]}

        server = self.enterContext(HTTPServer(('127.0.0.1', 0), Collector))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/v1/traces'
        line = encode_line(request(ROWS))
        path = self.home / 'export.jsonl'
        otlp_sinks.write_export_file(str(path), line + '\n')
        with mock.patch.object(otlp_sinks, '_env_headers', return_value=((), ())), \
                mock.patch.object(otlp_sinks, '_env_compression', return_value='none'):
            otlp_sinks.post_request(url, line.encode(), timeout=3)
            otlp_sinks.post_request(url + '/' + NAMES[0], line.encode(), timeout=3)
        self.assertEqual(bodies, [encode_line(for_outside(request(ROWS), NAMES, ROOTS)).encode()])
        self.assertEqual(path.read_bytes(), bodies[0] + b'\n')

    def test_model_clients(self):
        from dashboard import evidence_drafter as draft
        llm = mock.Mock()
        llm.complete.return_value = SimpleNamespace(text='{}')
        triage = watchdog._llm_triage_fn({}, 5, llm)
        triage({'rows': ROWS})
        self.assertEqual(json.loads(llm.complete.call_args.args[0][-1]['content']), {'rows': EXPECTED})
        with mock.patch.object(worker, 'get_plugin_llm', return_value=llm):
            prepared = {'kind': 'unit_name', 'fields': {str(i): row for i, row in enumerate(ROWS)}}
            worker._generate('unit_name', prepared, {}, worker.call_summary_llm, 5, worker.DRAIN_SLOTS)
        self.assertEqual(llm.complete.call_args.args[0], core.build_summary_messages(
            core.bounded_input(for_outside(prepared, NAMES, ROOTS))))
        for row in ROWS:
            llm.reset_mock()
            draft._model_tier({'label': row}, [draft._core.Excerpt('Card', row, row)], llm, {})
            label, excerpt = for_outside([{'label': row}, ['Card', row, row]], NAMES, ROOTS)
            expected, _ = draft._core.model_input(label, [draft._core.Excerpt(*excerpt)])
            self.assertEqual(llm.complete.call_args.args[0], expected)

    def test_new_messages_and_unpublished_history_on_bare_remote(self):
        cwd, bare = self.home / 'source', self.home / 'remote.git'
        cwd.mkdir()

        def git(*args):
            return subprocess.check_output(['git', *args], cwd=cwd, env=git_cli.clean_git_env(), text=True).strip()

        git('init', '-q', '--bare', str(bare))
        git('init', '-q')
        git('config', 'user.email', 'test@example.org')
        git('config', 'user.name', 'test')
        git('commit', '--allow-empty', '-qm', 'base')
        adapter = LocalForgeAdapter()
        for i, row in enumerate(ROWS):
            (cwd / 'n').write_text(str(i))
            git('add', 'n')
            tree = git('write-tree')
            tip = git('commit-tree', tree, '-p', 'HEAD', '-m', 'source')
            git('reset', '--hard', '-q')
            adapter._apply(cwd, SimpleNamespace(method='squash', commit_title=row), 'fix', tip, 'HEAD')
        head = git('rev-parse', 'HEAD')
        self.assertEqual(push_commit(cwd, str(bare), 'origin', head, 'fix'), (None, False))
        messages = git('--git-dir', str(bare), 'log', '--reverse', '--format=%B%x00', 'fix').split('\0')
        self.assertEqual([msg.strip() for msg in messages[1:-1]], EXPECTED)
        git('commit', '--allow-empty', '-qm', SECRETS[0][0])
        bad = git('rev-parse', 'HEAD')
        git('commit', '--allow-empty', '-qm', 'verified tip')
        tip = git('rev-parse', 'HEAD')
        problem, refused = push_commit(cwd, str(bare), 'origin', tip, 'fix')
        self.assertTrue(refused)
        self.assertIn(bad[:12], problem)
        self.assertNotIn(SECRETS[0][1], problem)
        self.assertEqual(git('rev-parse', 'HEAD'), tip)
        self.assertEqual(git('--git-dir', str(bare), 'rev-parse', 'fix'), head)
