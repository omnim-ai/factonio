"""Desktop sidebar one-click workstream Archive control (desktop/plugin.js).

Runs the exported ``canArchiveWorkstream`` / ``archiveErrorText`` helpers and the
rendered sidebar pane under Node with the same in-memory SDK/React stubs as
``tests/test_desktop_plugin.py``: Archive trigger visibility, click isolation from
the workstream toggle, the inline confirmation strip (Cancel / Escape send nothing),
``POST /workstreams/{tenant}/archive`` with ``{"confirmed": true}``, query
invalidation on success / 409, and inline barrier-scrubbed errors.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS, SMOKE_SCRIPT

_CUT = "const mod = await import(process.env.FC_PLUGIN_URL)"
PRELUDE = SMOKE_SCRIPT[: SMOKE_SCRIPT.index(_CUT)] + _CUT + "\n"

SCRIPT = r"""
{
const plugin = mod.default
const P = mod
const R = {}
const J = v => JSON.parse(JSON.stringify(v))
const norm = n => text(n).replace(/\s+/g, ' ').trim()

// --- pure eligibility -------------------------------------------------------------------
{
  const cs = (...st) => st.map((status, i) => ({ id: `c${i}`, status }))
  R.eligible = {
    done: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: cs('done', 'done') }),
    rejected: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: [{ id: 'a', status: 'done', verdict: 'reject' }] }),
    blocked: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: cs('blocked', 'triage', 'ready', 'todo', 'review') }),
    countOnly: P.canArchiveWorkstream({ tenant: 'acme-api', running: 0 }),
    missingCards: P.canArchiveWorkstream({ tenant: 'acme-api' }),
    undefCards: P.canArchiveWorkstream({ tenant: 'acme-api', running: 0, wsCards: undefined }),
    nullCards: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: null }),
    objCards: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: { length: 1, 0: { status: 'done' } } }),
    running: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: cs('done', 'running') }),
    runningCount: P.canArchiveWorkstream({ tenant: 'acme-api', running: 1 }),
    runningCountStr: P.canArchiveWorkstream({ tenant: 'acme-api', running: '2', wsCards: cs('done') }),
    noCards: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: [] }),
    badCards: P.canArchiveWorkstream({ tenant: 'acme-api', wsCards: 'x' }),
    emptyTenant: P.canArchiveWorkstream({ tenant: '', wsCards: cs('done') }),
    blankTenant: P.canArchiveWorkstream({ tenant: '   ', wsCards: cs('done') }),
    nulTenant: P.canArchiveWorkstream({ tenant: 'acme\u0000x', wsCards: cs('done') }),
    nullTenant: P.canArchiveWorkstream({ tenant: null, wsCards: cs('done') }),
    numTenant: P.canArchiveWorkstream({ tenant: 7, wsCards: cs('done') }),
    missingTenant: P.canArchiveWorkstream({ wsCards: cs('done') }),
    nullWs: P.canArchiveWorkstream(null),
    undef: P.canArchiveWorkstream(undefined),
  }
  R.errors = {
    network: P.archiveErrorText({ status: null, detail: '' }),
    conflict: P.archiveErrorText({ status: 409, detail: 'running' }),
    missing: P.archiveErrorText({ status: 404, detail: 'x' }),
    plain: P.archiveErrorText({ status: 422, detail: 'confirmed must be true' }),
    leak: P.archiveErrorText({ status: 500, detail: 'failed reading holdout/s1.md' }),
    long: P.archiveErrorText({ status: 503, detail: 'y'.repeat(400) }).length,
  }
}

// --- rendered sidebar -------------------------------------------------------------------
const DONE_T = 'acme-api-archive-me'
const RUN_T = 'acme-api-still-running'
const base2 = { provider: 'anthropic', model: 'm', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const mk = o => ({ ...base2, ...o })
const pr = { repo: 'acme/api', number: 5, url: 'https://github.com/acme/api/pull/5' }
const CARDS = [
  mk({ id: 't_a1', tenant: DONE_T, phase: 'implement', status: 'done', title: '[implement] a', pr, created_at: 100 }),
  mk({ id: 't_a2', tenant: DONE_T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] a', pr, parents: ['t_a1'], created_at: 110 }),
  mk({ id: 't_a3', tenant: DONE_T, phase: 'implement', status: 'blocked', block_kind: 'capability', block_reason: 'no access', title: '[implement] fix', pr, created_at: 120 }),
  mk({ id: 't_r1', tenant: RUN_T, phase: 'implement', status: 'running', title: '[implement] r', created_at: 200 }),
  mk({ id: 't_r2', tenant: RUN_T, phase: 'define', status: 'done', title: '[define] r', created_at: 150 }),
  mk({ id: 't_u1', tenant: null, phase: 'other', status: 'done', title: 'Loose card', created_at: 90 }),
]
const CLEAN_T = 'acme-api-all-done'
const CLEAN = [
  mk({ id: 't_c1', tenant: CLEAN_T, phase: 'define', status: 'done', title: '[define] c', created_at: 10 }),
  mk({ id: 't_c2', tenant: CLEAN_T, phase: 'implement', status: 'done', title: '[implement] c', created_at: 20 }),
]

const mountArchive = (rest, cards) => {
  cardsState = { data: { cards: cards || [...CARDS, ...CLEAN] }, isLoading: false, isError: false }
  trailState = { data: { decisions: [] }, isLoading: false, isError: false }
  notifications.length = 0
  host.state.focusedStoredSessionId = 'sess_demo'
  const regs = []
  const rests = []
  const ctx = { rest: async (p, opts) => { rests.push({ path: p, opts: opts ? J(opts) : null }); return rest(p, opts) }, onDispose: () => {}, registerMany: items => regs.push(...items), storage: makeStorage({ 'sidebar.scope': 'all' }) }
  plugin.register(ctx)
  const pane = regs.find(x => x.id === 'pane')
  const hooks = makeHooks()
  const focusLog = []
  const client = { invalidated: [], invalidateQueries(o) { this.invalidated.push(o.queryKey.join('/')); return Promise.resolve() } }
  const render = () => {
    globalThis.__fcHooks = hooks
    globalThis.__fcQueryClient = client
    cardsQueries.length = 0
    const tree = expand(pane.render())
    hooks.gc()
    attachRefs(tree, focusLog)
    hooks.flush()
    return tree
  }
  const posts = () => rests.filter(r => r.opts && r.opts.method === 'POST')
  return { rests, posts, render, focusLog, client }
}
const sec = (tree, t) => find(tree, n => n.type === 'section' && n.props['data-tenant'] === t)
const archBtn = (tree, t) => { const s = sec(tree, t); return s ? find(s.node, byAttr('data-action', 'archive-ws')) : null }
const strip = (tree, t) => { const s = sec(tree, t); return s ? find(s.node, byAttr('data-role', 'archive-ws-confirm')) : null }
const readStrip = (tree, t) => {
  const st = strip(tree, t)
  if (!st) return null
  const btn = a => { const b = find(st.node, byAttr('data-action', a)); return b ? { text: norm(b.node), disabled: !!b.node.props.disabled, cls: b.node.props.className } : null }
  return {
    text: norm(st.node), role: st.node.props.role, busy: st.node.props['aria-busy'] ?? null, id: st.node.props.id,
    confirm: btn('archive-ws-confirm'), cancel: btn('archive-ws-cancel'),
    banners: findAll(st.node, n => n.props.className === 'fc-banner').map(h => ({ tone: h.node.props['data-tone'], role: h.node.props.role, text: norm(h.node) })),
  }
}
const headKids = (tree, t) => {
  const s = sec(tree, t).node
  return (Array.isArray(s.props.children) ? s.props.children : [s.props.children]).filter(Boolean).map(c => c.props['data-role'] || c.props.className)
}
const toggleExpanded = (tree, t) => find(sec(tree, t).node, byAttr('data-action', 'toggle-ws')).node.props['aria-expanded']
const keydown = (tree, t, key) => {
  const ev = { key, stopped: false, prevented: false, stopPropagation() { this.stopped = true }, preventDefault() { this.prevented = true } }
  strip(tree, t).node.props.onKeyDown(ev)
  return { stopped: ev.stopped, prevented: ev.prevented }
}

// Visibility: only non-running named workstreams (collapsed or expanded) get the trigger.
{
  const m = mountArchive(async () => ({ ok: true }))
  const tree = m.render()
  const b = archBtn(tree, DONE_T)
  R.visible = {
    sections: findAll(tree, n => n.type === 'section').map(h => h.node.props['data-tenant']),
    done: !!b, running: !!archBtn(tree, RUN_T), ungrouped: !!archBtn(tree, ''), clean: !!archBtn(tree, CLEAN_T),
    cleanExpanded: toggleExpanded(tree, CLEAN_T),
    attrs: b ? { label: b.node.props['aria-label'], title: b.node.props.title, expanded: b.node.props['aria-expanded'], cls: b.node.props.className, type: b.node.props.type, icon: !!find(b.node, n => n.type === 'svg') } : null,
    inHead: b ? b.anc.some(a => a.props.className === 'fc-sb-ws-head') : null,
    rests: m.posts().length,
  }
}

// Click isolation, Cancel and Escape: zero POSTs.
{
  const m = mountArchive(async () => ({ ok: true }))
  let tree = m.render()
  const before = toggleExpanded(tree, DONE_T)
  const clicked = fire(archBtn(tree, DONE_T)); tree = m.render()
  R.open = {
    stopped: clicked.stopped, toggleBefore: before, toggleAfter: toggleExpanded(tree, DONE_T),
    strip: readStrip(tree, DONE_T), triggerExpanded: archBtn(tree, DONE_T).node.props['aria-expanded'],
    controls: archBtn(tree, DONE_T).node.props['aria-controls'], order: headKids(tree, DONE_T),
    focus: [...m.focusLog], otherStrips: findAll(tree, byAttr('data-role', 'archive-ws-confirm')).length,
  }
  const cancel = fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-cancel'))); tree = m.render()
  R.cancel = { stopped: cancel.stopped, strip: !!strip(tree, DONE_T), toggle: toggleExpanded(tree, DONE_T), posts: m.posts().length, focus: m.focusLog.slice(-1) }
  fire(archBtn(tree, DONE_T)); tree = m.render()
  const other = keydown(tree, DONE_T, 'Enter'); tree = m.render()
  const stillOpen = !!strip(tree, DONE_T)
  const esc = keydown(tree, DONE_T, 'Escape'); tree = m.render()
  R.escape = { other, stillOpen, esc, strip: !!strip(tree, DONE_T), posts: m.posts().length }
  // Toggling the trigger closes the strip too.
  fire(archBtn(tree, DONE_T)); tree = m.render()
  fire(archBtn(tree, DONE_T)); tree = m.render()
  R.retoggle = { strip: !!strip(tree, DONE_T), posts: m.posts().length }
  // A collapsed (completed) workstream opens the strip without expanding.
  fire(archBtn(tree, CLEAN_T)); tree = m.render()
  R.collapsed = { strip: readStrip(tree, CLEAN_T), toggle: toggleExpanded(tree, CLEAN_T) }
}

// Confirm -> in flight -> HTTP 200: workstream disappears, caches invalidated.
{
  const d = deferred()
  const m = mountArchive(() => d.promise)
  let tree = m.render()
  fire(archBtn(tree, DONE_T)); tree = m.render()
  const p = fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-confirm')))
  tree = m.render()
  const busy = readStrip(tree, DONE_T)
  // A second click while in flight must not send another request.
  fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-confirm')))
  const inflightPosts = m.posts().length
  d.resolve({ ok: true, archived: true, tenant: DONE_T, archived_count: 3 })
  await Promise.all(p.results); await tick()
  tree = m.render()
  R.success = {
    stopped: p.stopped, busy, inflightPosts, posts: m.posts(), invalidated: [...m.client.invalidated],
    gone: !sec(tree, DONE_T), others: findAll(tree, n => n.type === 'section').map(h => h.node.props['data-tenant']),
    notify: notifications.map(n => n.message),
  }
  // A brand-new card for the same tenant brings the workstream back.
  cardsState = { data: { cards: [...CARDS, ...CLEAN, mk({ id: 't_a9', tenant: DONE_T, phase: 'define', status: 'todo', title: '[define] new', created_at: 300 })] }, isLoading: false, isError: false }
  tree = m.render()
  R.success.returns = !!sec(tree, DONE_T)
}

// HTTP 409 / 422 / network error: stays visible, inline error, buttons re-enabled.
const failCase = async (err, tenant = DONE_T) => {
  const m = mountArchive(async () => { throw err })
  let tree = m.render()
  fire(archBtn(tree, tenant)); tree = m.render()
  const p = fire(find(strip(tree, tenant).node, byAttr('data-action', 'archive-ws-confirm')))
  await Promise.all(p.results); await tick()
  tree = m.render()
  return { visible: !!sec(tree, tenant), strip: readStrip(tree, tenant), invalidated: [...m.client.invalidated], posts: m.posts().length, notify: notifications.length }
}
R.conflict = await failCase(new Error('409: ' + JSON.stringify({ detail: { ok: false, archived: false, refused: true, running_card_ids: ['t_a3'], error: 'workstream has running cards' } })))
R.invalid = await failCase(new Error('422: {"detail":"see holdout/s2.md for the reason"}'))
R.server = await failCase(new Error('503: {"detail":"kanban.db is unreadable"}'))
R.network = await failCase(new TypeError('Failed to fetch'))

// HTTP 409, then the invalidated /cards refetch returns the newly running card.
{
  const m = mountArchive(async () => { throw new Error('409: ' + JSON.stringify({ detail: { refused: true, running_card_ids: ['t_a3'] } })) })
  let tree = m.render()
  fire(archBtn(tree, DONE_T)); tree = m.render()
  const p = fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-confirm')))
  await Promise.all(p.results); await tick()
  tree = m.render()
  cardsState = { data: { cards: [...CARDS.map(c => (c.id === 't_a3' ? { ...c, status: 'running' } : c)), ...CLEAN] }, isLoading: false, isError: false }
  tree = m.render(); tree = m.render()
  const after = readStrip(tree, DONE_T)
  const trigger = !!archBtn(tree, DONE_T)
  if (after) fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-confirm')))
  await tick(); tree = m.render()
  const retryPosts = m.posts().length
  if (strip(tree, DONE_T)) fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-cancel')))
  tree = m.render()
  const dismissed = { strip: !!strip(tree, DONE_T), visible: !!sec(tree, DONE_T), trigger: !!archBtn(tree, DONE_T) }
  // An untried confirmation simply closes when a card starts running.
  cardsState = { data: { cards: [...CARDS, ...CLEAN] }, isLoading: false, isError: false }
  tree = m.render()
  fire(archBtn(tree, DONE_T)); tree = m.render()
  const reopened = !!strip(tree, DONE_T)
  cardsState = { data: { cards: [...CARDS.map(c => (c.id === 't_a3' ? { ...c, status: 'running' } : c)), ...CLEAN] }, isLoading: false, isError: false }
  tree = m.render(); tree = m.render()
  R.conflictRefetch = { after, trigger, retryPosts, dismissed, untried: { reopened, strip: !!strip(tree, DONE_T) }, posts: m.posts().length }
}

// While the POST is pending, no dismissal / re-toggle path unmounts the strip or allows a 2nd POST.
{
  const d = deferred()
  const m = mountArchive(() => d.promise)
  let tree = m.render()
  fire(archBtn(tree, DONE_T)); tree = m.render()
  const p = fire(find(strip(tree, DONE_T).node, byAttr('data-action', 'archive-ws-confirm')))
  tree = m.render()
  const trig = archBtn(tree, DONE_T)
  const trigger = trig ? { disabled: !!trig.node.props.disabled, expanded: trig.node.props['aria-expanded'] } : null
  const steps = []
  const snap = label => { tree = m.render(); const s = readStrip(tree, DONE_T); steps.push({ label, mounted: !!s, busy: s ? s.busy : null, posts: m.posts().length }) }
  const inStrip = a => { const st = strip(tree, DONE_T); return st ? find(st.node, byAttr('data-action', a)) : null }
  const extra = []
  const tryFire = hit => { if (hit) extra.push(...fire(hit).results) }
  tryFire(archBtn(tree, DONE_T)); snap('header')
  tryFire(archBtn(tree, DONE_T)); snap('header-again')
  if (strip(tree, DONE_T)) keydown(tree, DONE_T, 'Escape'); snap('escape')
  tryFire(inStrip('archive-ws-cancel')); snap('cancel')
  tryFire(inStrip('archive-ws-confirm')); snap('confirm-again')
  d.reject(new Error('409: ' + JSON.stringify({ detail: { refused: true, running_card_ids: ['t_a3'] } })))
  await Promise.all([...p.results, ...extra].map(x => Promise.resolve(x).catch(() => null))); await tick()
  tree = m.render()
  const settled = readStrip(tree, DONE_T)
  const after = archBtn(tree, DONE_T)
  R.pendingGuard = { trigger, steps, settled, triggerAfter: after ? { disabled: !!after.node.props.disabled } : null, posts: m.posts().length, notify: notifications.length }
}
console.log(JSON.stringify(R))
}
"""


_CACHE: dict = {}


def run_script() -> dict:
    if "r" not in _CACHE:
        _CACHE["r"] = _run_script()
    return _CACHE["r"]


def _run_script() -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + SCRIPT, capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node archive script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


DONE_T = "acme-api-archive-me"
RUN_T = "acme-api-still-running"
CLEAN_T = "acme-api-all-done"
CACHES = ["factonio/cards", "factonio/trail", "factonio/status"]


class TestArchiveEligibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_script()

    def test_non_running_named_workstreams_are_eligible(self):
        e = self.r["eligible"]
        for k in ("done", "rejected", "blocked"):
            self.assertIs(e[k], True, k)

    def test_running_missing_or_invalid_tenant_and_empty_rows_are_not(self):
        e = self.r["eligible"]
        for k in ("running", "runningCount", "runningCountStr", "noCards", "badCards", "emptyTenant", "blankTenant",
                  "countOnly", "missingCards", "undefCards", "nullCards", "objCards",
                  "nulTenant", "nullTenant", "numTenant", "missingTenant", "nullWs", "undef"):
            self.assertIs(e[k], False, k)

    def test_error_text_is_concise_and_barrier_scrubbed(self):
        er = self.r["errors"]
        self.assertIn("Network error", er["network"])
        self.assertIn("started running", er["conflict"])
        self.assertIn("No Factonio cards", er["missing"])
        self.assertEqual(er["plain"], "422: confirmed must be true")
        self.assertNotIn("holdout", er["leak"].lower())
        self.assertLessEqual(er["long"], 170)


class TestArchiveRendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_script()

    def test_trigger_only_on_non_running_named_workstreams(self):
        v = self.r["visible"]
        self.assertIn("", v["sections"])
        self.assertTrue(v["done"])
        self.assertTrue(v["clean"], "collapsed completed workstreams can be archived")
        self.assertEqual(v["cleanExpanded"], "false")
        self.assertFalse(v["running"])
        self.assertFalse(v["ungrouped"])
        self.assertEqual(v["attrs"], {"label": "Archive workstream", "title": "Archive workstream", "expanded": "false",
                                      "cls": "fc-sb-iconbtn fc-sb-ws-archive", "type": "button", "icon": True})
        self.assertTrue(v["inHead"])
        self.assertEqual(v["rests"], 0)

    def test_trigger_stops_propagation_and_opens_inline_strip(self):
        o = self.r["open"]
        self.assertTrue(o["stopped"])
        self.assertEqual(o["toggleBefore"], o["toggleAfter"])
        s = o["strip"]
        self.assertIsNotNone(s)
        self.assertIn("Archive workstream?", s["text"])
        self.assertIn("3 cards", s["text"])
        self.assertEqual(s["confirm"], {"text": "Archive", "disabled": False, "cls": "fc-sb-btn fc-sb-btn--warn"})
        self.assertEqual(s["cancel"]["text"], "Cancel")
        self.assertEqual(s["banners"], [])
        self.assertEqual(o["triggerExpanded"], "true")
        self.assertEqual(o["controls"], s["id"])
        self.assertEqual(o["order"][:2], ["fc-sb-ws-head", "archive-ws-confirm"], "strip sits right below the head")
        self.assertEqual(o["focus"], ["Cancel"])
        self.assertEqual(o["otherStrips"], 1)

    def test_cancel_escape_and_retoggle_send_nothing(self):
        c = self.r["cancel"]
        self.assertTrue(c["stopped"])
        self.assertFalse(c["strip"])
        self.assertEqual(c["posts"], 0)
        self.assertEqual(c["focus"], ["Archive workstream"])
        e = self.r["escape"]
        self.assertTrue(e["stillOpen"])
        self.assertEqual(e["other"], {"stopped": False, "prevented": False})
        self.assertEqual(e["esc"], {"stopped": True, "prevented": True})
        self.assertFalse(e["strip"])
        self.assertEqual(e["posts"], 0)
        self.assertEqual(self.r["retoggle"], {"strip": False, "posts": 0})

    def test_collapsed_workstream_opens_strip_without_expanding(self):
        col = self.r["collapsed"]
        self.assertIsNotNone(col["strip"])
        self.assertIn("2 cards", col["strip"]["text"])
        self.assertEqual(col["toggle"], "false")

    def test_confirm_posts_once_and_success_removes_workstream(self):
        s = self.r["success"]
        self.assertTrue(s["stopped"])
        self.assertEqual(s["busy"]["busy"], "true")
        self.assertEqual(s["busy"]["confirm"]["text"], "Archiving…")
        self.assertTrue(s["busy"]["confirm"]["disabled"])
        self.assertTrue(s["busy"]["cancel"]["disabled"])
        self.assertEqual(s["inflightPosts"], 1)
        self.assertEqual(s["posts"], [{"path": f"/workstreams/{DONE_T}/archive", "opts": {"method": "POST", "body": {"confirmed": True}}}])
        for k in CACHES:
            self.assertIn(k, s["invalidated"])
        self.assertTrue(s["gone"])
        self.assertNotIn(DONE_T, s["others"])
        self.assertIn(RUN_T, s["others"])
        self.assertEqual(s["notify"], ["Workstream archived"])
        self.assertTrue(s["returns"], "a later card for the tenant shows the workstream again")

    def test_conflict_keeps_workstream_and_refreshes_live_state(self):
        c = self.r["conflict"]
        self.assertTrue(c["visible"])
        self.assertEqual(c["posts"], 1)
        for k in CACHES:
            self.assertIn(k, c["invalidated"])
        st = c["strip"]
        self.assertIsNone(st["busy"])
        self.assertFalse(st["confirm"]["disabled"])
        self.assertFalse(st["cancel"]["disabled"])
        self.assertEqual(len(st["banners"]), 1)
        self.assertEqual(st["banners"][0]["tone"], "bad")
        self.assertEqual(st["banners"][0]["role"], "alert")
        self.assertIn("started running", st["banners"][0]["text"])
        self.assertEqual(c["notify"], 0)

    def test_conflict_error_survives_running_refetch_until_dismissed(self):
        c = self.r["conflictRefetch"]
        st = c["after"]
        self.assertIsNotNone(st, "409 refusal strip must survive the running-card refetch")
        self.assertEqual(len(st["banners"]), 1)
        self.assertEqual(st["banners"][0]["role"], "alert")
        self.assertIn("started running", st["banners"][0]["text"])
        self.assertFalse(c["trigger"], "header Archive trigger hidden while running")
        self.assertTrue(st["confirm"]["disabled"])
        self.assertFalse(st["cancel"]["disabled"])
        self.assertEqual(c["retryPosts"], 1, "Confirm cannot POST again while running")
        self.assertEqual(c["dismissed"], {"strip": False, "visible": True, "trigger": False})
        self.assertEqual(c["untried"], {"reopened": True, "strip": False})
        self.assertEqual(c["posts"], 1)

    def test_pending_archive_cannot_be_dismissed_retoggled_or_reposted(self):
        g = self.r["pendingGuard"]
        self.assertEqual(g["trigger"], {"disabled": True, "expanded": "true"}, "header trigger disabled while pending")
        self.assertEqual([s["label"] for s in g["steps"]], ["header", "header-again", "escape", "cancel", "confirm-again"])
        for s in g["steps"]:
            self.assertEqual({k: s[k] for k in ("mounted", "busy", "posts")}, {"mounted": True, "busy": "true", "posts": 1}, s["label"])
        st = g["settled"]
        self.assertIsNotNone(st, "the rejected request's error lands in the still-mounted strip")
        self.assertIsNone(st["busy"])
        self.assertEqual(len(st["banners"]), 1)
        self.assertEqual(st["banners"][0]["role"], "alert")
        self.assertIn("started running", st["banners"][0]["text"])
        self.assertFalse(st["cancel"]["disabled"])
        self.assertEqual(g["triggerAfter"], {"disabled": False})
        self.assertEqual(g["posts"], 1)
        self.assertEqual(g["notify"], 0)

    def test_other_failures_show_inline_error_without_invalidating(self):
        for name, needle in (("invalid", "422:"), ("server", "503: kanban.db is unreadable"), ("network", "Network error")):
            c = self.r[name]
            self.assertTrue(c["visible"], name)
            self.assertEqual(c["invalidated"], [], name)
            self.assertFalse(c["strip"]["confirm"]["disabled"], name)
            self.assertEqual(len(c["strip"]["banners"]), 1, name)
            self.assertIn(needle, c["strip"]["banners"][0]["text"], name)
            self.assertNotIn("holdout", c["strip"]["text"].lower(), name)


class TestArchiveStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = PLUGIN_JS.read_text(encoding="utf-8")

    def test_plugin_has_no_hardcoded_colors(self):
        self.assertNotRegex(self.src, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.src, r"\b(rgb|rgba|hsl|hsla)\(")

    def test_archive_styles_use_theme_tokens(self):
        rules = re.findall(r"^\.fc-sb-(?:ws-head > \.fc-sb-ws-archive|ws-archive-confirm)[^{]*\{[^}]*\}", self.src, flags=re.M)
        self.assertGreaterEqual(len(rules), 3)
        for rule in rules:
            self.assertNotRegex(rule, r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(")
        self.assertIn("var(--ui-text-tertiary)", " ".join(rules))

    def test_trail_vocabulary_for_close_and_archive(self):
        q = r"['\"]"
        self.assertRegex(self.src, rf"close_pr: {q}PR closed{q}")
        self.assertRegex(self.src, rf"archive_workstream: {q}Workstream archived{q}")
        self.assertRegex(self.src, rf"superseded: {q}info{q},\s+abandoned: {q}warn{q},\s+archived: {q}info{q}")

    def test_sidebar_never_polls_github(self):
        self.assertNotRegex(self.src, r"api\.github\.com")

    def test_plugin_is_valid_esm(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        proc = subprocess.run([node, "--check", str(PLUGIN_JS)], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
