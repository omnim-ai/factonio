"""Failing regression test for residual `Spawn fix round` and `fix round N` Decision Trail labels.

Exercises the built public ESM bundle (`desktop/plugin.js`) via Node's `node:module`
`registerHooks` loader (matching `tests/test_desktop_plugin.py`) without importing
private modules or reading implementation source files.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path


def _plugin_js_path() -> Path:
    cwd_candidate = Path.cwd() / "desktop" / "plugin.js"
    if cwd_candidate.is_file():
        return cwd_candidate
    return Path(__file__).resolve().parents[1] / "desktop" / "plugin.js"


NODE_PROBE = r"""
import { registerHooks } from 'node:module'
import { pathToFileURL } from 'node:url'

const STUBS = {
  '@hermes/plugin-sdk': `
    export const ROUTES_AREA = 'routes'
    export const SIDEBAR_NAV_AREA = 'sidebar-nav'
    export const PALETTE_AREA = 'palette'
    export const PANES_AREA = 'panes'
    export const STATUSBAR_AREAS = { left: 'statusbar-left', right: 'statusbar-right' }
    export const TRANSCRIPT_DIRECTIVE_AREA = 'transcript-directive'
    export function EmptyState(props) { return { type: 'div', props: { children: [props.title, props.description] } } }
    export const host = globalThis.__fcHost
    export function useQuery(opts) { return globalThis.__fcUseQuery(opts) }
    export function useQueryClient() { return globalThis.__fcQueryClient }
    export function useValue(v) { return v && typeof v === 'object' && typeof v.get === 'function' ? v.get() : v }
  `,
  'react': `
    export function useState(init) { return globalThis.__fcHooks.useState(init) }
    export function useRef(init) { return globalThis.__fcHooks.useRef(init) }
    export function useEffect(fn, deps) { return globalThis.__fcHooks.useEffect(fn, deps) }
    export function useMemo(fn, deps) { return globalThis.__fcHooks.useMemo(fn, deps) }
    export default { useState, useRef, useEffect, useMemo }
  `,
  'react/jsx-runtime': `
    export function jsx(type, props, key) { return { type, props: props || {}, key } }
    export const jsxs = jsx
    export const Fragment = 'fragment'
  `
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (Object.hasOwn(STUBS, specifier)) return { url: 'stub:' + specifier, shortCircuit: true, format: 'module' }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url.startsWith('stub:')) return { source: STUBS[url.slice(5)], shortCircuit: true, format: 'module' }
    return nextLoad(url, context)
  }
})

globalThis.document = {
  head: { appendChild() {} },
  createElement: () => ({ textContent: '', remove() {} })
}

let hookPath = 'root'
let hookIdx = 0
const stateMap = new Map()
const refMap = new Map()
globalThis.__fcHooks = {
  useState(init) {
    const k = `${hookPath}#s${hookIdx++}`
    if (!stateMap.has(k)) stateMap.set(k, typeof init === 'function' ? init() : init)
    return [stateMap.get(k), v => stateMap.set(k, typeof v === 'function' ? v(stateMap.get(k)) : v)]
  },
  useRef(init) {
    const k = `${hookPath}#r${hookIdx++}`
    if (!refMap.has(k)) refMap.set(k, { current: init })
    return refMap.get(k)
  },
  useEffect() {},
  useMemo(fn) { return fn() }
}
globalThis.__fcHost = {
  navigate() {},
  notify() {},
  composer: { submit() {} },
  state: { focusedStoredSessionId: { get: () => 'sess_1' } },
  revealPane() {},
  paneVisibility: () => ({ get: () => true })
}
globalThis.__fcQueryClient = { invalidateQueries() {}, refetchQueries() {} }

const mod = await import(pathToFileURL(process.argv[1]).href)

function render(node, path = 'root') {
  if (node == null || typeof node === 'boolean' || typeof node === 'string' || typeof node === 'number') return node
  if (Array.isArray(node)) return node.map((c, i) => render(c, `${path}/${i}`))
  if (typeof node.type === 'function') {
    const prevPath = hookPath
    const prevIdx = hookIdx
    hookPath = `${path}/${node.type.name || 'Fn'}${node.key != null ? ':' + node.key : ''}`
    hookIdx = 0
    const out = node.type(node.props || {})
    const built = render(out, hookPath)
    hookPath = prevPath
    hookIdx = prevIdx
    return built
  }
  return { type: node.type, props: { ...(node.props || {}), children: render(node.props?.children, `${path}/${node.type}`) } }
}

function textOf(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).filter(Boolean).join(' ')
  return textOf(node.props?.children)
}

function findAll(node, pred, acc = []) {
  if (!node || typeof node !== 'object') return acc
  if (Array.isArray(node)) { node.forEach(x => findAll(x, pred, acc)); return acc }
  if (pred(node)) acc.push(node)
  findAll(node.props?.children, pred, acc)
  return acc
}

// 1. Public pure helper surface
const spawnRow = { id: 'd_1', decision: 'spawn_fix_round', phase: 'implement', why: 'Token-only arc stroke.', evidence: { pr_number: 65, fix_round: 2 }, result: 'spawned', ts: '2026-12-01T07:00:00Z' }
const evOnlyRow = { id: 'd_2', decision: 'pr_gate', phase: 'gate', why: 'All checks clear.', evidence: { pr_number: 65, fix_round: 2, max_fix_rounds: 3 }, result: 'ready', ts: '2026-12-01T07:05:00Z' }
const rawEvidenceSnapshot = JSON.stringify(spawnRow.evidence)

const fold = mod.routineFoldText({
  kind: 'fold', key: 'fold:retry', decision: 'fix_round', phase: 'implement',
  rows: [], count: 2, passed: 2, blocked: 0, other: 0, from: '10:00', to: '10:05'
})

// 2. Mounted sidebar TrailStrip render
const regs = {}
mod.default.register({
  rest: async () => ({}),
  storage: { get: () => undefined, set() {} },
  os: { openExternal: async () => {}, writeClipboard: async () => true },
  onDispose() {},
  registerMany(items) { for (const it of items) regs[it.id] = it },
  registerSettingsPage() {}
})

const WS = 'omnim-ai-factonio-sidebar-ia-v2'
globalThis.__fcUseQuery = (opts) => {
  const key = JSON.stringify(opts.queryKey)
  if (key.includes('"cards"')) {
    return {
      isLoading: false, isError: false,
      data: {
        cards: [{ id: 't_65f2i', tenant: WS, session_id: 'sess_1', phase: 'implement', status: 'running', title: '[implement] Retry 2', created_at: 100, pr: { repo: 'omnim-ai/factonio', number: 65 } }],
        counts: { total: 1, running: 1, blocked: 0, done: 0, unresolved_attention: 0 },
        workstreams: { [WS]: { kind: 'feature', read_only: false, max_fix_rounds: 3, merged_prs: [] } }
      }
    }
  }
  if (key.includes('"trail"')) {
    return {
      isLoading: false, isError: false,
      data: { decisions: [{ ...spawnRow, tenant: WS, repo_slug: 'omnim-ai-factonio', card_id: 't_65f2i' }], summary: { total: 1 }, filters: {} }
    }
  }
  return { isLoading: false, isError: false, data: {} }
}

let tree = render(regs.pane.render())
const toggle = findAll(tree, n => n.props?.['data-action'] === 'toggle-trail')[0]
toggle.props.onClick()
tree = render(regs.pane.render())

const sbTitle = findAll(tree, n => n.props?.className === 'fc-sb-trail-title')[0]
const sbChips = findAll(tree, n => n.props?.className === 'fc-sb-chip').map(n => ({
  ev: n.props['data-ev'], text: textOf(n).replace(/\s+/g, ' ').trim(), title: n.props.title
}))

console.log(JSON.stringify({
  titles: {
    spawn_fix_round: mod.decisionTitle('spawn_fix_round'),
    fix_round: mod.decisionTitle('fix_round'),
    fix_rounds: mod.decisionTitle('fix_rounds'),
    fix_round_check: mod.decisionTitle('fix_round_check'),
    max_fix_rounds_reached: mod.decisionTitle('max_fix_rounds_reached'),
    pr_gate: mod.decisionTitle('pr_gate'),
    prefix_round: mod.decisionTitle('prefix_round'),
    fix_rounding: mod.decisionTitle('fix_rounding'),
    PR_GATE: mod.decisionTitle('PR_GATE')
  },
  foldLead: fold.lead,
  pills: mod.evidencePills(spawnRow, 'omnim-ai/factonio'),
  evOnlyPills: mod.evidencePills(evOnlyRow, 'omnim-ai/factonio'),
  scan: mod.scanEvidence(spawnRow, 'omnim-ai/factonio'),
  evidenceUnmutated: JSON.stringify(spawnRow.evidence) === rawEvidenceSnapshot,
  search: {
    spawnRetry: mod.decisionMatchesQuery(spawnRow, 'retry'),
    spawnRetryTitle: mod.decisionMatchesQuery(spawnRow, 'spawn retry'),
    spawnFixRound: mod.decisionMatchesQuery(spawnRow, 'fix round'),
    spawnWire: mod.decisionMatchesQuery(spawnRow, 'spawn_fix_round'),
    evOnlyRetry: mod.decisionMatchesQuery(evOnlyRow, 'retry 2'),
    evOnlyFixRound: mod.decisionMatchesQuery(evOnlyRow, 'fix round 2'),
    evOnlyMaxRetries: mod.decisionMatchesQuery(evOnlyRow, 'max retries'),
    evOnlyWire: mod.decisionMatchesQuery(evOnlyRow, 'fix_round'),
    holdoutBlocked: mod.decisionMatchesQuery(spawnRow, 'holdout')
  },
  sidebar: {
    titleText: textOf(sbTitle).trim(),
    titleAttr: sbTitle?.props?.title ?? null,
    chips: sbChips
  }
}))
"""


class TestRetryTrailLabels(unittest.TestCase):
    def test_retry_decision_titles_chips_and_search(self) -> None:
        plugin_js = _plugin_js_path()
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", NODE_PROBE, str(plugin_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node probe failed:\n{proc.stderr}")
        data = json.loads(proc.stdout)

        # 1. Decision titles & fold captions use Retry / Retries while preserving boundaries.
        self.assertEqual(data["titles"]["spawn_fix_round"], "Spawn retry")
        self.assertEqual(data["titles"]["fix_round"], "Retry")
        self.assertEqual(data["titles"]["fix_rounds"], "Retries")
        self.assertEqual(data["titles"]["fix_round_check"], "Retry check")
        self.assertEqual(data["titles"]["max_fix_rounds_reached"], "Max retries reached")
        self.assertEqual(data["titles"]["pr_gate"], "Merge Gate check")
        self.assertEqual(data["titles"]["prefix_round"], "Prefix round")
        self.assertEqual(data["titles"]["fix_rounding"], "Fix rounding")
        self.assertEqual(data["titles"]["PR_GATE"], "PR GATE")
        self.assertEqual(data["foldLead"], "2 routine Retry checks")

        # 2. Evidence pills and scanEvidence humanize fix_round labels while keeping raw wire keys.
        fix_pill = next(p for p in data["pills"] if p["key"] == "fix_round")
        self.assertEqual(fix_pill["label"], "retry")
        self.assertEqual(fix_pill["text"], "2")
        max_pill = next(p for p in data["evOnlyPills"] if p["key"] == "max_fix_rounds")
        self.assertEqual(max_pill["label"], "max retries")
        self.assertEqual(max_pill["text"], "3")
        scan_fix = next(p for p in data["scan"]["top"] if p["key"] == "fix_round")
        self.assertEqual(scan_fix["label"], "retry")
        self.assertTrue(data["evidenceUnmutated"])

        # 3. Search matches both Retry and legacy fix round queries; holdout stays blocked.
        for key in (
            "spawnRetry",
            "spawnRetryTitle",
            "spawnFixRound",
            "spawnWire",
            "evOnlyRetry",
            "evOnlyFixRound",
            "evOnlyMaxRetries",
            "evOnlyWire",
        ):
            self.assertTrue(data["search"][key], f"Expected search.{key} to match")
        self.assertFalse(data["search"]["holdoutBlocked"])

        # 4. Sidebar TrailStrip renders Retry title & chip while keeping canonical attributes.
        self.assertEqual(data["sidebar"]["titleText"], "Spawn retry")
        self.assertEqual(data["sidebar"]["titleAttr"], "spawn_fix_round")
        fix_chip = next(c for c in data["sidebar"]["chips"] if c["ev"] == "fix_round")
        self.assertEqual(fix_chip["text"], "retry 2")


if __name__ == "__main__":
    unittest.main()
