"""One privacy policy. Inventory actual send sites, not just imports of the transport."""

import ast
import re
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RETIRED = set('''stored_text barrier_text SENSITIVE_TEXT_RE scrub_host_paths is_host_path_value is_host_path_token
redact_holdout_text private_location review_text withhold_addresses redact_host_paths redactor _without_host_paths
_SECRET_RE _OTHER_HOME_RE _HOME_RE _secret_redactor redact_text'''.split())
MARKER = re.compile(r'(?<!\?P)<(?:path|checkout|hermes-home)>|\[(?:redacted|withheld(?::[^\]]*)?)\]|«redacted»', re.I)
PRIVATE = re.compile(r'gh(?:[pousr]|\[[pousr]+\])_|glpat-|AKIA|xox[bpa]|sk-|token|passw|credential|cookie|api.?.?key|bearer|secret|/home/|/Users/|'
                     r'/root/|/tmp/|[~]/|hold.?out|scenario|private.?(key|path)', re.I)
SEND = set('''run_gh run_glab inject inject_message send send_message sendall sendmail notify_fn complete post urlopen
post_request plugin_llm_complete inject_session_notice write_export_file add_notify_sub send_message_to_session
send_notification publish_message'''.split())
WEB = re.compile(r'\b(fetch|send|sendBeacon|openExternal|window\.open|composer\.submit|injectMessage|sendMessage|WebSocket|https?\.request)\s*\(')
# path:function:transport -> required guard in that function. None means a named, reviewed delegation.
SITES = {
    'adapters/forges/github.py:_gh:run_gh': 'check_forge',
    'adapters/forges/gitlab.py:_glab:run_glab': 'check_forge',
    'foundation/git_cli.py:run_gh:gh': None, 'foundation/git_cli.py:run_glab:glab': None,
    'repos/push_messages.py:run_gh_default:run_gh': 'forge_operands',
    'repos/issues.py:_run_gh:run_gh': 'forge_operands',
    'repos/publish_remote.py:push_commit:push': 'push_problem',
    'repos/rebase_only.py:_push:push': 'push_problem',
    'repos/restack.py:_restack_publish:push': '_lease_problem',
    'foundation/kanban_subscribe.py:_subscriptions:add_notify_sub': None,  # route only; Hermes reads the Card later
    'orchestrator/actions.py:_say:inject_session_notice': None,
    'runtime/decision_host.py:_wake:inject_session_notice': None,
    'summaries/worker.py:inject_session_notice:inject': 'outgoing',
    'summaries/worker.py:plugin_llm_complete:complete': 'require_public',
    'summaries/worker.py:call_summary_llm:plugin_llm_complete': None,
    'runtime/watchdog.py:_triage:plugin_llm_complete': 'outgoing',
    'runtime/watchdog.py:run_watchdog_tick:emit': 'outgoing',
    'runtime/watchdog.py:run_watchdog_tick:notify_fn': 'outgoing',
    'dashboard/evidence_drafter.py:call:plugin_llm_complete': None,
    'entrypoints/commands_admin.py:collect_trail_export:write_export_file': None,
    'runtime/otlp_sinks.py:_deliver:post_request': '_wire',
    'runtime/otlp_sinks.py:post_request:request': '_wire',
    'src/desktop/api/host.ts:web:composer.submit': None,  # the owner presses Mark Done: a reply in their own chat on this computer
    # Interactive browser (served link), loopback fixture, in-process TestClient, and fixed release API.
    'src/desktop/api/host.ts:web:openExternal': None,
    'src/desktop/api/resourceEditor.ts:web:send': None,
    'dashboard/review.js:web:send': None,
    'tools/verify_fixture.py:fetch:request': None,
    'tools/rail_backend_probe.py:read:post': None,
    'tools/release_publish.py:request:request': None,
}
REQUIRED = {
    'summaries/worker.py': [('generate', 'outgoing')],
    'dashboard/evidence_drafter.py': [('_model_tier', 'outgoing')],
    'repos/publish_change.py': [('_create', 'forge_text')],
    'runtime/otlp_sinks.py': [('write_export_file', '_wire'), ('_wire', 'outgoing')],
    'summaries/outside.py': [('outgoing', 'for_outside')],
    'ledger/events.py': [('encode', 'recorded'), ('recorded', 'for_record')],
    'foundation/store_kanban.py': [('create_workstream_task', 'notice_text')],
    '__init__.py': [('_notice_text', 'outgoing')],
    'orchestrator/pause_resume.py': [('release_holds', 'notice_text')],
    'adapters/forges/github.py': [(method, 'outgoing') for method in ('create_change', '_land', '_close')],
    'adapters/forges/gitlab.py': [(method, 'outgoing') for method in ('create_change', '_create_cross_project', '_land', '_close')],
    'adapters/forges/local.py': [('_apply', 'outgoing')],
    'repos/push_messages.py': [('_inspect', 'outgoing'), ('run_git_default', 'require_public')],
    'repos/restack.py': [('_lease_problem', 'push_problem')],
    'adapters/forges/common.py': [('outgoing', 'project'), ('check_forge', 'check_arguments')],
}
# Command barrier and instruction-injection signal, not text filters.
EXCEPTIONS = {('evals/barrier.py', '<module>', 'holdout|git'), ('evals/barrier_argv.py', 'scratch_path', '/tmp/'),
              ('harness/work_root.py', 'work_root_spellings', '/var//tmp//etc/'),  # which folder a command may use
              ('repos/issue_text.py', '<module>', r'\b(token|secret|password'),
              ('foundation/private_text.py', '<module>', r'|(?:(?<![A-Za-z0-9:/.~-])[~/]|(?<![A-Za-z0-9/-])runs/')}


def suspect(value):
    return PRIVATE.search(value.replace('\\/', '/')) is not None


class Sweep(ast.NodeVisitor):
    def __init__(self, path):
        self.path, self.scope = path, '<module>'
        self.errors = set()
        self.calls = Counter()
        self.guards = set()

    def flag(self, category, detail):
        finding = f'{self.path}:{self.scope}:{category}:{detail}'
        self.errors.add(finding)

    def visit_Expr(self, node):
        if not isinstance(node.value, ast.Constant):  # docstrings describe checkout layouts
            self.generic_visit(node)

    def visit_FunctionDef(self, node):
        previous, self.scope = self.scope, node.name
        if node.name in RETIRED:
            self.flag('retired', node.name)
        self.generic_visit(node)
        self.scope = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Constant(self, node):
        if isinstance(node.value, str):
            value = re.sub(r'/\*\*.*?\*/', '', node.value, flags=re.S)
            if MARKER.search(value) and self.path != 'foundation/private_text.py':
                self.flag('marker', MARKER.search(value)[0])

    def visit_Call(self, node):
        target = ast.unparse(node.func)
        name = self.aliases.get(target, target.split('.')[-1])
        if name in {'compile', 'match', 'fullmatch', 'search', 'findall', 'finditer', 'sub', 'subn', 'split', 'replace',
                    'startswith', 'endswith'} and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Name):
                arg = self.patterns.get(arg.id, arg)
            pattern = ''.join(n.value for n in ast.walk(arg) if isinstance(n, ast.Constant) and isinstance(n.value, str))
            if suspect(pattern) and not any((path, scope) == (self.path, self.scope) and pattern.startswith(prefix)
                                            for path, scope, prefix in EXCEPTIONS):
                self.flag('pattern', pattern[:55])
        if name in SEND or target in {'ctx.emit', 'conn.request', 'requests.request', 'httpx.request'}:
            if target not in ('router.post', 'app.post', 'complete') and not (
                    self.path == 'tools/capture_readme_media_focus.py' and target in ('page.send', 'self.send')):
                self.calls[f'{self.path}:{self.scope}:{name}'] += 1
        self.guards.add((self.scope, name))
        self.generic_visit(node)

    def visit_List(self, node):
        values = [n.value for n in node.elts if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        if values and values[0] == '-c' and 'push' in values:
            values = ['push']
        if values and values[0] in {'push', 'send-pack', 'gh', 'glab', 'curl', 'wget', 'ssh', 'scp', 'nc'} and values != ['push', 'create']:
            self.calls[f'{self.path}:{self.scope}:{values[0]}'] += 1
        self.generic_visit(node)

    visit_Tuple = visit_List


def _web(scan, source):
    for line in re.sub(r'/\*.*?\*/', '', source, flags=re.S).splitlines():
        if MARKER.search(line):
            scan.flag('marker', MARKER.search(line)[0])
        for pattern in re.findall(r'(?:new RegExp\(|(?:=|\(|return)\s*/)(.+)[/)]', line):
            if suspect(pattern):
                scan.flag('pattern', pattern[:55])
        for name in RETIRED.intersection(re.findall(r'\w+', line)):
            scan.flag('retired', name)
    scan.calls.update(f'{scan.path}:web:{match}' for match in WEB.findall(source))


def check(path, source):
    scan = Sweep(path)
    if path.endswith('.py'):
        tree = ast.parse(source)
        scan.patterns = {t.id: n.value for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                         for t in n.targets if isinstance(t, ast.Name)}
        scan.aliases = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names if a.asname}
        scan.visit(tree)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Name, ast.Attribute, ast.alias)):
                name = getattr(node, 'id', None) or getattr(node, 'attr', None) or getattr(node, 'name', '')
                if name in RETIRED and not (path in ('foundation/private_text.py', 'tools/hermes_filter.py') and name == 'redact_text'):
                    scan.flag('retired', name)
    elif not path.endswith('.d.ts'):
        _web(scan, source)
    for scope, name in REQUIRED.get(path, []):
        if (scope, name) not in scan.guards:
            scan.errors.add(f'sender {path}:{scope} missing {name}')
    for key, count in scan.calls.items():
        guard = SITES.get(key)
        local_ui = {'src/desktop/api/resourceEditor.ts:web:send': 3, 'dashboard/review.js:web:send': 2}
        if key not in SITES or count != local_ui.get(key, 1) or (guard and (key.split(':')[1], guard) not in scan.guards):
            scan.errors.add(f'sender {key} x{count}')
    return sorted(scan.errors)


def inventory():
    for folder in ('src', 'dashboard', 'tools'):
        for path in sorted((ROOT / folder).rglob('*')):
            if path.suffix not in ('.py', '.ts', '.tsx', '.js', '.mjs') or 'test' in path.parts or '.test.' in path.name:
                continue
            name = path.relative_to(ROOT).as_posix().removeprefix('src/factonio/')
            yield from check(name, path.read_text())


class TestExitInventory(unittest.TestCase):
    def test_plants(self):
        for kind, source in [('marker', 'text = "<path>"'), ('retired', 'from other import stored_text'),
                             ('pattern', r're.compile(r"password=\S+")'), ('pattern', r're.sub("/home/.*", "", s)'),
                             ('pattern', r're.search("holdout/", s)'), ('sender', 'client.complete(raw)'),
                             ('pattern', r're.split("cookie=", s)'), ('pattern', 's.startswith("/home/")'), ('pattern', 'RULE = "passwd="\nre.search(RULE, s)'),
                             ('sender', 'from factonio.foundation.git_cli import run_gh as ask\nask(args)'), ('sender', 'run(["curl", url])'),
                             ('sender', 'run_gh(args)'), ('sender', 'requests.post(url, data)')]:
            with self.subTest(kind=kind, source=source):
                self.assertIn(kind, str(check('new.py', source)))
        self.assertIn('sender', str(check('new.ts', 'fetch(url, opts)')))
        self.assertIn('pattern', str(check('new.ts', r'const test = /token=\S+/;')))
        for path in ('foundation/private_text.py', 'dashboard/new.py'):
            self.assertIn('pattern', str(check(path, r're.compile(r"password=\S+")')))
            self.assertIn('pattern', str(check(path, 'rule = "gh[pousr]_[a-z]+"\nre.search(rule, value)')))

    def test_no_other_filter_or_sender(self):
        errors = list(inventory())
        self.assertFalse(errors, '\n' + '\n'.join(errors))
