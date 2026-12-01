"""Regression test for Factonio Desktop sidebar strict session scoping.

Exercises the public boundaries only:
1. Built `desktop/plugin.js` right sidebar pane (`plugin.register(ctx)` -> `pane.render()`)
   must never fall back to unscoped `GET /cards` when the focused session has 0 cards
   or when `host.state.focusedStoredSessionId` is null/unfocused.
2. Public HTTP `GET /api/plugins/factonio/cards` must never leak another session's live
   workstream via an archived task sharing a tenant slug, nor fall back to unscoped
   all-sessions when given an explicit empty `session_id=`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS

REPO_ROOT = PLUGIN_JS.resolve().parent.parent

NODE_REPRO_SCRIPT = r"""
import { registerHooks } from 'node:module'

const restCalls = []
const queries = []
let focusedSessionId = null
let cardsByPath = {}

const reactMod = {
  createElement(type, props, ...children) {
    const flat = children.length === 0 ? undefined : children.length === 1 ? children[0] : children
    return { type, props: { ...(props || {}), ...(flat !== undefined ? { children: flat } : {}) } }
  },
  Fragment({ children }) { return children },
  useState(init) {
    const h = globalThis.__fcHooks
    const i = h.i++
    if (!(i in h.s)) h.s[i] = typeof init === 'function' ? init() : init
    return [h.s[i], v => { h.s[i] = typeof v === 'function' ? v(h.s[i]) : v }]
  },
  useRef(init) {
    const h = globalThis.__fcHooks
    const i = h.i++
    if (!(i in h.s)) h.s[i] = { current: init }
    return h.s[i]
  },
  useEffect() {},
  useMemo(fn) { return fn() },
  useCallback(fn) { return fn },
}
const jsx = (type, props, key) => ({ type, props: { ...(props || {}), ...(key !== undefined ? { key } : {}) } })

const sdkMod = {
  ROUTES_AREA: 'routes',
  SIDEBAR_NAV_AREA: 'sidebar-nav',
  PALETTE_AREA: 'palette',
  PANES_AREA: 'panes',
  STATUSBAR_AREAS: { left: 'statusbar-left', right: 'statusbar-right' },
  TRANSCRIPT_DIRECTIVE_AREA: 'transcript-directive',
  EmptyState: ({ title, description }) => ({ type: 'EmptyState', props: { title, description } }),
  host: {
    navigate() {},
    notify() {},
    revealPane() {},
    composer: { submit() {}, insertText() {}, focus() {} },
    paneVisibility: () => ({ get: () => true }),
    state: { focusedStoredSessionId: { get: () => focusedSessionId } },
  },
  useValue(atom) {
    return atom && typeof atom === 'object' && typeof atom.get === 'function' ? atom.get() : atom
  },
  useQuery(opts) {
    const key = Array.isArray(opts.queryKey) ? opts.queryKey : []
    const enabled = opts.enabled !== false
    queries.push({ key, enabled, fn: opts.queryFn })
    if (!enabled) return { data: undefined, isLoading: false, isError: false, dataUpdatedAt: 0 }
    if (key[1] === 'cards') {
      const tag = String(key[2] ?? '')
      const path = tag === 'all' ? '/cards' : `/cards?session_id=${encodeURIComponent(tag)}`
      const payload = cardsByPath[path] ?? { cards: [], counts: {} }
      return { data: payload, isLoading: false, isError: false, dataUpdatedAt: Date.now() }
    }
    return { data: { decisions: [], summary: {} }, isLoading: false, isError: false, dataUpdatedAt: Date.now() }
  },
  useQueryClient: () => ({ invalidateQueries: () => Promise.resolve(), setQueryData: () => {} }),
}

globalThis.__fcMods = {
  react: { default: reactMod, ...reactMod },
  'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: reactMod.Fragment },
  '@hermes/plugin-sdk': sdkMod,
}

registerHooks({
  resolve(specifier, ctx, next) {
    if (specifier in globalThis.__fcMods) return { shortCircuit: true, url: `fc-stub:${specifier}` }
    return next(specifier, ctx)
  },
  load(url, ctx, next) {
    if (!url.startsWith('fc-stub:')) return next(url, ctx)
    const id = url.slice('fc-stub:'.length)
    const exports = Object.keys(globalThis.__fcMods[id])
    const body = exports.map(k => (
      k === 'default'
        ? `export default globalThis.__fcMods[${JSON.stringify(id)}].default;`
        : `export const ${k} = globalThis.__fcMods[${JSON.stringify(id)}][${JSON.stringify(k)}];`
    )).join('\n')
    return { shortCircuit: true, format: 'module', source: body }
  },
})

globalThis.document = {
  createElement: () => ({ textContent: '', remove() {} }),
  head: { appendChild() {} },
}

const mod = await import(process.env.FC_PLUGIN_URL)
const plugin = mod.default

function expand(node) {
  if (node == null || typeof node === 'boolean' || typeof node !== 'object') return node
  if (Array.isArray(node)) return node.map(expand)
  if (typeof node.type === 'function') return expand(node.type(node.props || {}))
  const next = { type: node.type, props: { ...(node.props || {}) } }
  if ('children' in next.props) next.props.children = expand(next.props.children)
  return next
}

function walk(node, visit) {
  if (node == null || typeof node !== 'object') return
  if (Array.isArray(node)) { node.forEach(n => walk(n, visit)); return }
  visit(node)
  walk(node.props?.children, visit)
}

function textOf(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node !== 'object') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  return textOf(node.props?.children)
}

const OTHER_SESSION_CARDS = [
  {
    id: 't_other_1', tenant: 'acme-api-other-session', session_id: 'sess_other',
    phase: 'implement', status: 'running', title: '[implement] Unrelated workstream',
    parents: [], created_at: 1_800_000_000, started_at: 1_800_000_010, completed_at: null,
    runs: 1, elapsed_seconds: 30, active_duration_seconds: 30,
  },
]

cardsByPath = {
  '/cards': { cards: OTHER_SESSION_CARDS, counts: { running: 1, total: 1 } },
  '/cards?session_id=sess_empty': { cards: [], counts: { total: 0 } },
  '/cards?session_id=sess_other': { cards: OTHER_SESSION_CARDS, counts: { running: 1, total: 1 } },
}

async function runCase(sessionId) {
  focusedSessionId = sessionId
  restCalls.length = 0
  queries.length = 0
  const regs = []
  const ctx = {
    rest: async p => { restCalls.push(p); return cardsByPath[p] ?? { cards: [], counts: {} } },
    onDispose: () => {},
    registerMany: items => regs.push(...items),
  }
  plugin.register(ctx)
  const pane = regs.find(r => r.id === 'pane')
  globalThis.__fcHooks = { i: 0, s: {} }
  const tree = expand(pane.render())
  for (const q of queries.filter(x => x.key[1] === 'cards' && x.enabled)) {
    await q.fn()
  }
  const sections = []
  const buttons = []
  let emptyTitle = null
  let emptyCta = null
  let hasSkeleton = false
  walk(tree, n => {
    if (n.type === 'section' && n.props?.['data-tenant']) sections.push(n.props['data-tenant'])
    if (n.type === 'button') buttons.push(textOf(n).replace(/\s+/g, ' ').trim())
    if (n.props?.className === 'fc-sb-empty') {
      walk(n, c => {
        if (c.type === 'h3') emptyTitle = textOf(c).trim()
        if (c.type === 'button') emptyCta = textOf(c).trim()
      })
    }
    if (n.props?.className === 'fc-sb-skel') hasSkeleton = true
  })
  return {
    cardQueries: queries.filter(x => x.key[1] === 'cards').map(x => ({ key: x.key, enabled: x.enabled })),
    restCalls: [...restCalls],
    sections,
    emptyTitle,
    emptyCta,
    hasSkeleton,
    buttons,
  }
}

const report = {
  emptyFocused: await runCase('sess_empty'),
  unfocused: await runCase(null),
  populatedFocused: await runCase('sess_other'),
}
console.log(JSON.stringify(report))
"""


def _load_plugin_api(mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, REPO_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSidebarStrictSessionScoping(unittest.TestCase):
    def test_sidebar_never_falls_back_to_unscoped_cards(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "repro.mjs"
            script.write_text(NODE_REPRO_SCRIPT, encoding="utf-8")
            env = {**os.environ, "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
            proc = subprocess.run([node, str(script)], capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)

        # 1. Focused session with 0 cards must never query unscoped `/cards` or show other sessions.
        empty_focused = report["emptyFocused"]
        self.assertEqual(empty_focused["restCalls"], ["/cards?session_id=sess_empty"])
        self.assertEqual(empty_focused["sections"], [])
        self.assertIsNotNone(empty_focused["emptyTitle"])
        self.assertIsNone(empty_focused["emptyCta"])
        self.assertFalse(empty_focused["hasSkeleton"])

        # 2. Unfocused / new draft session (null) must issue zero `/cards` requests and render empty state.
        unfocused = report["unfocused"]
        self.assertEqual(unfocused["restCalls"], [])
        self.assertEqual(unfocused["sections"], [])
        self.assertIsNotNone(unfocused["emptyTitle"])
        self.assertIsNone(unfocused["emptyCta"])
        self.assertFalse(unfocused["hasSkeleton"])
        for btn in empty_focused["buttons"] + unfocused["buttons"]:
            self.assertNotRegex(btn, r"(?i)all sessions|this session|this thread")

        # 3. Focused session with cards still renders its own workstream.
        populated = report["populatedFocused"]
        self.assertEqual(populated["restCalls"], ["/cards?session_id=sess_other"])
        self.assertEqual(populated["sections"], ["acme-api-other-session"])

    def test_cards_api_strict_session_isolation(self):
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT,
                    tenant TEXT, session_id TEXT, skills TEXT, model_override TEXT,
                    provider_override TEXT, block_kind TEXT, created_at REAL, started_at REAL,
                    completed_at REAL, result TEXT, body TEXT);
                CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT,
                    started_at REAL, ended_at REAL, outcome TEXT, metadata TEXT);
                CREATE TABLE kanban_notify_subs (task_id TEXT, chat_id TEXT);
                """
            )
            conn.execute(
                "INSERT INTO tasks VALUES ('t_arch','[define] old','factonio','archived',"
                "'acme-api-shared','sess_old','[]',NULL,NULL,NULL,100,100,110,'ok','')"
            )
            conn.execute(
                "INSERT INTO tasks VALUES ('t_live','[define] new','factonio','running',"
                "'acme-api-shared','sess_new','[]',NULL,NULL,NULL,200,200,NULL,NULL,'')"
            )
            conn.commit()
            conn.close()

            app = FastAPI()
            app.include_router(_load_plugin_api("factonio_test_strict_scope_api").router, prefix="/api/plugins/factonio")
            client = TestClient(app)

            r_old = client.get("/api/plugins/factonio/cards?session_id=sess_old")
            self.assertEqual(r_old.status_code, 200)
            self.assertEqual(r_old.json()["cards"], [], "archived card must not seed a reused tenant into sess_old")

            r_blank = client.get("/api/plugins/factonio/cards?session_id=")
            self.assertEqual(r_blank.status_code, 200)
            self.assertEqual(r_blank.json()["cards"], [], "explicit blank session_id= must fail closed to empty")


if __name__ == "__main__":
    unittest.main()
