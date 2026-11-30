"""Sidebar IA v2 pure core and style contracts (desktop/plugin.js).

Runs the exported derivation helpers (``deliveryUnitKey``, ``isSupersededVerdict``,
``isUnresolvedVerdict``, ``isUnitMerged``, ``computeUnitRounds``, ``computeUnitFlow``,
``partitionWorkstreamUnits``) under Node with the same in-memory SDK/React stubs as
``tests/test_desktop_plugin.py``, and lints the IA v2 CSS / SVG for the binding
DESIGN.md rules (token-only paint, reduced motion, approved polish tweaks).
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

CORE_SCRIPT = r"""
{
const P = mod
const NOW = 1_800_000_000
const pr = n => ({ repo: 'Acme/Api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const card = (id, phase, o = {}) => ({ id, phase, status: 'done', created_at: NOW - 1000 + (o.at ?? 0), title: `[${phase}] ${id}`, parents: [], ...o })
const out = {}

// --- partition: PR, local branch, parent inheritance, pre-PR, unlinked -------------------
{
  const cards = [
    card('def', 'define'),
    card('i1', 'implement', { pr: pr(7), at: 1 }),
    card('d1', 'verify-diff', { pr: { repo: 'acme/api', number: 7 }, at: 2 }),
    card('b1', 'verify-blackbox', { parents: ['i1'], at: 3 }),
    card('loc', 'implement', { local_target: { branch: 'feat/x' }, at: 4 }),
    card('pre', 'implement', { at: 5 }),
    card('prev', 'verify-diff', { parents: ['pre'], at: 6 }),
    card('orph', 'verify-blackbox', { at: 7 }),
    card('cyc1', 'verify-diff', { parents: ['cyc2'], at: 8 }),
    card('cyc2', 'verify-diff', { parents: ['cyc1'], at: 9 }),
  ]
  const byId = new Map(cards.map(c => [c.id, c]))
  out.keys = Object.fromEntries(cards.map(c => [c.id, P.deliveryUnitKey(c, byId)]))
  out.keysObjIndex = P.deliveryUnitKey(cards[3], Object.fromEntries(byId))
  const part = P.partitionWorkstreamUnits(cards, cards, {}, [], [])
  out.part = {
    shared: part.sharedCards.map(c => c.id),
    units: part.units.map(u => [u.key, u.cards.map(c => c.id)]),
    prs: part.prs.map(p => [p.number, p.state]),
    summary: part.summaryText,
    maxFixRounds: part.maxFixRounds,
  }
}

// --- unit-scoped supersession ----------------------------------------------------------
{
  const rej = card('r', 'verify-blackbox', { pr: pr(1), verdict: 'reject', at: 10 })
  const other = card('o', 'verify-blackbox', { pr: pr(2), verdict: 'pass', at: 20 })
  const otherImpl = card('oi', 'implement', { pr: pr(2), at: 30 })
  const ws = [card('i', 'implement', { pr: pr(1) }), rej, other, otherImpl]
  out.crossPr = { superseded: P.isSupersededVerdict(rej, P.partitionWorkstreamUnits(ws, ws, {}, [], []).units[0].cards), unresolved: P.isUnresolvedVerdict(rej, ws, 'reject'), bucket: P.statusBucket(rej, ws) }
  const fix = card('f', 'implement', { pr: pr(1), at: 40, status: 'running' })
  const ws2 = [...ws, fix]
  out.fixRound = { unresolved: P.isUnresolvedVerdict(rej, ws2, 'reject'), bucket: P.statusBucket(rej, ws2), counts: P.statusCounts(ws2, new Map([['', ws2]])) }
  const sameAt = card('s', 'implement', { pr: pr(1), at: 10 })
  out.notStrictlyNewer = P.isSupersededVerdict({ ...rej, id: 'zz' }, [{ ...sameAt, id: 'aa' }])
  const a = card('pa', 'verify-diff', { pr: pr(3), verdict: 'reject', panel_id: 'vp_1', at: 1 })
  const b = card('pb', 'verify-diff', { pr: pr(3), verdict: 'pass', panel_id: 'vp_1', at: 2 })
  const c2 = card('pc', 'verify-diff', { pr: pr(3), verdict: 'pass', panel_id: 'vp_2', at: 3 })
  out.panel = { peer: P.isSupersededVerdict(a, [a, b]), nextPanel: P.isSupersededVerdict(a, [a, b, c2]) }
  const inc = card('inc', 'verify-diff', { pr: pr(4), verdict: 'inconclusive', at: 1 })
  const bbLater = card('bbl', 'verify-blackbox', { pr: pr(4), verdict: 'pass', at: 2 })
  out.inconclusive = { otherPhase: P.isSupersededVerdict(inc, [inc, bbLater]), warnUnresolved: P.isUnresolvedVerdict(inc, [inc, bbLater], 'warn') }
  out.passNeverSuperseded = P.isSupersededVerdict(bbLater, [bbLater, card('later', 'implement', { pr: pr(4), at: 9 })])
  out.badInputs = [P.isSupersededVerdict(null, []), P.isSupersededVerdict(rej, null), P.isUnresolvedVerdict(rej, null, 'reject')]
}

// --- merged: merged_prs, /trail fallback, superseded rows, repo mismatch -----------------
{
  const u = { number: 7, repo: 'acme/api' }
  const row = o => ({ decision: 'merge_pr', result: 'merged', evidence: { pr_number: 7 }, ...o })
  out.merged = {
    metaObj: P.isUnitMerged(u, { merged_prs: [{ repo: 'Acme/API', number: 7 }] }, []),
    metaNum: P.isUnitMerged(u, { merged_prs: [7] }, []),
    metaOtherRepo: P.isUnitMerged(u, { merged_prs: [{ repo: 'acme/web', number: 7 }] }, []),
    trail: P.isUnitMerged(u, {}, [row({})]),
    trailNoMeta: P.isUnitMerged(u, undefined, [row({ evidence: { pr_number: '7' } })]),
    trailSuperseded: P.isUnitMerged(u, {}, [row({ is_superseded: true })]),
    trailFailed: P.isUnitMerged(u, {}, [row({ result: 'blocked' })]),
    trailOtherRepo: P.isUnitMerged(u, {}, [row({ evidence: { pr_number: 7, repo: 'acme/web' } })]),
    noNumber: P.isUnitMerged({ number: null }, { merged_prs: [7] }, []),
    neither: P.isUnitMerged(u, null, null),
  }
  // Rows written by repos/publish_merge.py name their repo via evidence.url and repo_slug.
  const web = { pr_number: 7, url: 'https://github.com/acme/web/pull/7' }
  out.mergedRepoFields = {
    urlOther: P.isUnitMerged(u, {}, [row({ evidence: web, repo_slug: 'acme-web' })]),
    urlOnlyOther: P.isUnitMerged(u, {}, [row({ evidence: web })]),
    slugOnlyOther: P.isUnitMerged(u, {}, [row({ repo_slug: 'acme-web' })]),
    slugPathOther: P.isUnitMerged(u, {}, [row({ repo_slug: 'acme/web' })]),
    urlSame: P.isUnitMerged(u, {}, [row({ evidence: { pr_number: 7, url: 'https://github.com/Acme/API/pull/7' }, repo_slug: 'acme-api' })]),
    slugSame: P.isUnitMerged(u, {}, [row({ repo_slug: 'Acme-Api' })]),
    slugPathSame: P.isUnitMerged(u, {}, [row({ repo_slug: 'acme/api' })]),
    conflicting: P.isUnitMerged(u, {}, [row({ evidence: { pr_number: 7, url: 'https://github.com/acme/api/pull/7' }, repo_slug: 'acme-web' })]),
    unknownUnitRepo: P.isUnitMerged({ number: 7, repo: '' }, {}, [row({ evidence: web })]),
  }
  // Same PR number in two repos: only the repo the merge row names is merged.
  const cr = [
    card('ai', 'implement', { pr: { repo: 'acme/api', number: 7 }, status: 'running', at: 1 }),
    card('wi', 'implement', { pr: { repo: 'acme/web', number: 7 }, at: 2 }),
    card('wd', 'verify-diff', { pr: { repo: 'acme/web', number: 7 }, verdict: 'pass', parents: ['wi'], at: 3 }),
    card('wb', 'verify-blackbox', { pr: { repo: 'acme/web', number: 7 }, verdict: 'pass', parents: ['wi'], at: 4 }),
  ]
  const crTrail = [row({ evidence: web, repo_slug: 'acme-web' })]
  const crPart = P.partitionWorkstreamUnits(cr, cr, {}, crTrail, [])
  out.crossRepo = {
    units: Object.fromEntries(crPart.units.map(x => [x.key, { merged: x.merged, state: x.state, complete: x.isComplete, gate: x.flow.gate.state }])),
    summary: crPart.summaryText,
  }
}

// --- rounds + flow -----------------------------------------------------------------------
{
  const i1 = card('i1', 'implement', { pr: pr(9), at: 1 })
  const d1 = card('d1', 'verify-diff', { pr: pr(9), verdict: 'pass', parents: ['i1'], at: 2 })
  const b1 = card('b1', 'verify-blackbox', { pr: pr(9), verdict: 'reject', parents: ['i1'], at: 3 })
  const i2 = card('i2', 'implement', { pr: pr(9), at: 4, status: 'running' })
  const rounds = P.computeUnitRounds([b1, i2, d1, i1])
  out.rounds = rounds.map(r => [r.label, r.implCard?.id, r.verifyCards.map(c => c.id)])
  out.roundsEmpty = [P.computeUnitRounds([]).length, P.computeUnitRounds(null).length]
  const unit = { cards: [i1, d1, b1, i2] }
  out.flowFreshRound = P.computeUnitFlow(unit, [], false, 3)
  const d2 = card('d2', 'verify-diff', { pr: pr(9), verdict: 'pass', parents: ['i2'], at: 6 })
  const b2 = card('b2', 'verify-blackbox', { pr: pr(9), status: 'running', parents: ['i2'], at: 6 })
  const i2d = { ...i2, status: 'done' }
  out.flowVerifying = P.computeUnitFlow({ cards: [i1, d1, b1, i2d, d2, b2] }, [], false, null)
  out.flowMerged = P.computeUnitFlow({ cards: [i1, d1, b1, i2d, d2, { ...b2, status: 'done', verdict: 'pass' }] }, [], true, 3)
  out.flowFirstPass = P.computeUnitFlow({ cards: [i1, d1] }, [], false, 3)
  out.flowLocal = P.computeUnitFlow({ kind: 'local', publishReady: true, cards: [i1] }, [], false, 0)
  out.flowNaN = P.computeUnitFlow({ cards: [i1, i2] }, [], false, NaN).fixLoop
}

// --- panel-tagged phases fail closed: done only on a recorded consensus pass --------------
{
  const pi = card('pi', 'implement', { pr: pr(11), at: 1 })
  const lane = (id, vendor, o = {}) => card(id, 'verify-diff', { pr: pr(11), verdict: 'pass', panel_id: 'vp_9', panel_vendor: vendor, parents: ['pi'], at: 2, ...o })
  const la = lane('la', 'anthropic')
  const lb = lane('lb', 'openai', { at: 3 })
  const cards = [pi, la, lb]
  const rec = result => ({ decision: 'verify_panel_consensus', result, ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_9', lanes: ['la', 'lb'] } })
  const flowWith = rows => { const panels = P.computeWorkstreamPanels(cards, rows); return { consensus: panels[0].consensus, diff: P.computeUnitFlow({ cards }, panels, false, 3).diff } }
  const local = panels => P.computeUnitFlow({ kind: 'local', publishReady: true, cards }, panels, false, 3).gate
  out.panelFlow = {
    unrecorded: flowWith([]),
    recordedPass: flowWith([rec('pass')]),
    recordedReject: flowWith([rec('reject')]),
    recordedInconclusive: flowWith([rec('inconclusive')]),
    noPanels: P.computeUnitFlow({ cards }, [], false, 3).diff,
    nullPanels: P.computeUnitFlow({ cards }, null, false, 3).diff,
    lookupMiss: P.computeUnitFlow({ cards }, [{ id: 'vp_other', consensus: 'pass' }], false, 3).diff,
    unknownConsensus: P.computeUnitFlow({ cards }, [{ id: 'vp_9', consensus: 'constructor' }], false, 3).diff,
    running: P.computeUnitFlow({ cards: [pi, la, { ...lb, status: 'running', verdict: null }] }, [], false, 3).diff,
    localGatePending: local(P.computeWorkstreamPanels(cards, [])),
    localGateRecorded: local(P.computeWorkstreamPanels(cards, [rec('pass')])),
  }
}

// --- workstream meta: max_fix_rounds / merged_prs fallbacks -------------------------------
{
  const ws = [card('i', 'implement', { pr: pr(5) }), card('d', 'verify-diff', { pr: pr(5), verdict: 'pass', at: 1 }), card('b', 'verify-blackbox', { pr: pr(5), verdict: 'pass', at: 2 })]
  const trail = [{ decision: 'merge_pr', result: 'merged', evidence: { pr_number: 5 } }]
  const legacy = P.partitionWorkstreamUnits(ws, ws, undefined, trail, [])
  out.legacy = { merged: legacy.units[0].merged, state: legacy.units[0].state, max: legacy.maxFixRounds, gate: legacy.units[0].flow.gate, chip: legacy.prs[0].state }
  const meta = P.partitionWorkstreamUnits(ws, ws, { max_fix_rounds: 4, merged_prs: [] }, [], [])
  out.meta = { merged: meta.units[0].merged, max: meta.maxFixRounds, complete: meta.units[0].isComplete, state: meta.units[0].state }
  const junk = P.partitionWorkstreamUnits(ws, ws, { max_fix_rounds: '3', merged_prs: 'x' }, null, null)
  out.junk = { max: junk.maxFixRounds, merged: junk.units[0].merged }
}
// --- unit status fails closed on unresolved panel consensus (PR and local units) ----------
{
  const lt = { repo: 'acme/api', branch: 'feat/panel', head_sha: 'a'.repeat(40) }
  const unitCards = kind => {
    const tgt = kind === 'pr' ? { pr: pr(21) } : { local_target: lt }
    const impl = card(`${kind}i`, 'implement', { ...tgt, at: 1 })
    const lane = (id, vendor, at) => card(id, 'verify-diff', { ...tgt, verdict: 'pass', panel_id: `vp_${kind}`, panel_vendor: vendor, parents: [impl.id], at })
    return [impl, lane(`${kind}a`, 'anthropic', 2), lane(`${kind}b`, 'openai', 3)]
  }
  const rec = (kind, result) => ({ decision: 'verify_panel_consensus', result, ts: '2026-11-30T00:00:00Z', evidence: { panel_id: `vp_${kind}`, lanes: [`${kind}a`, `${kind}b`] } })
  const view = (cards, panels, meta = {}) => {
    const part = P.partitionWorkstreamUnits(cards, cards, meta, [], panels)
    const u = part.units[0]
    return { state: u.state, badge: u.badge, complete: u.isComplete, hold: u.panelHold, diff: u.flow.diff, gate: u.flow.gate.state, chip: part.prs[0]?.state ?? null, summary: part.summaryText }
  }
  out.unitPanel = {}
  for (const kind of ['pr', 'local']) {
    const cards = unitCards(kind)
    const recorded = r => P.computeWorkstreamPanels(cards, [rec(kind, r)])
    out.unitPanel[kind] = {
      absent: view(cards, P.computeWorkstreamPanels(cards, [])),
      missingPanel: view(cards, []),
      nullPanels: view(cards, null),
      unknownConsensus: view(cards, [{ id: `vp_${kind}`, consensus: 'constructor', lanes: [] }]),
      pass: view(cards, recorded('pass')),
      reject: view(cards, recorded('reject')),
      inconclusive: view(cards, recorded('inconclusive')),
    }
  }
  const prCards = unitCards('pr')
  out.unitPanel.mergedPending = view(prCards, [], { merged_prs: [{ repo: 'acme/api', number: 21 }] })
  out.unitPanel.wsState = P.wsState(prCards)
}
// --- successive same-phase panels: only the governing (newest) one holds the unit ---------
{
  const tgtOf = kind => kind === 'pr' ? { pr: pr(51) } : { local_target: { repo: 'acme/api', branch: 'feat/re', head_sha: 'c'.repeat(40) } }
  const build = (kind, newKind = 'panel') => {
    const tgt = tgtOf(kind)
    const impl = card(`${kind}i`, 'implement', { ...tgt, at: 1 })
    const lane = (id, panel, verdict, at) => card(id, 'verify-diff', { ...tgt, verdict, panel_id: panel, panel_vendor: at % 2 ? 'anthropic' : 'openai', parents: [impl.id], at })
    const cards = [impl, lane(`${kind}oa`, 'vp_old', 'reject', 2), lane(`${kind}ob`, 'vp_old', 'pass', 3)]
    if (newKind === 'panel') cards.push(lane(`${kind}na`, 'vp_new', 'pass', 4), lane(`${kind}nb`, 'vp_new', 'pass', 5))
    else cards.push(card(`${kind}nd`, 'verify-diff', { ...tgt, verdict: 'pass', parents: [impl.id], at: 4 }))
    return cards
  }
  const rec = (kind, id, result) => ({ decision: 'verify_panel_consensus', result, ts: '2026-11-30T00:00:00Z', evidence: { panel_id: id, lanes: id === 'vp_old' ? [`${kind}oa`, `${kind}ob`] : [`${kind}na`, `${kind}nb`] } })
  const view = (cards, panels) => {
    const part = P.partitionWorkstreamUnits(cards, cards, {}, [], panels)
    const u = part.units[0]
    return { state: u.state, badge: u.badge, complete: u.isComplete, hold: u.panelHold, active: u.activePanelIds, diff: u.flow.diff, gate: u.flow.gate.state, chip: part.prs[0]?.state ?? null, buckets: [...new Set(cards.map(c => P.statusBucket(c, cards)))] }
  }
  out.successive = {}
  for (const kind of ['pr', 'local']) {
    const cards = build(kind)
    const r = {}
    for (const old of ['reject', 'inconclusive', 'pending']) {
      const oldRows = old === 'pending' ? [] : [rec(kind, 'vp_old', old)]
      r[`${old}->pass`] = view(cards, P.computeWorkstreamPanels(cards, [...oldRows, rec(kind, 'vp_new', 'pass')]))
    }
    const oldRej = [rec(kind, 'vp_old', 'reject')]
    r['reject->pending'] = view(cards, P.computeWorkstreamPanels(cards, oldRej))
    r['reject->reject'] = view(cards, P.computeWorkstreamPanels(cards, [...oldRej, rec(kind, 'vp_new', 'reject')]))
    r['reject->inconclusive'] = view(cards, P.computeWorkstreamPanels(cards, [...oldRej, rec(kind, 'vp_new', 'inconclusive')]))
    r['pass->missing'] = view(cards, P.computeWorkstreamPanels(cards, [rec(kind, 'vp_old', 'pass')]).filter(p => p.id !== 'vp_new'))
    const plain = build(kind, 'plain')
    r['panelReject->plainPass'] = view(plain, P.computeWorkstreamPanels(plain, [rec(kind, 'vp_old', 'reject')]))
    out.successive[kind] = r
  }
  // A newer panel supersedes an older non-panel card of the same phase (and still fails closed).
  const impl = card('vi', 'implement', { pr: pr(52), at: 1 })
  const plainRej = card('vd', 'verify-diff', { pr: pr(52), verdict: 'reject', parents: ['vi'], at: 2 })
  const pl = (id, at) => card(id, 'verify-diff', { pr: pr(52), verdict: 'pass', panel_id: 'vp_late', panel_vendor: id, parents: ['vi'], at })
  const vc = [impl, plainRej, pl('va', 3), pl('vb', 4)]
  const late = result => [{ decision: 'verify_panel_consensus', result, ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_late', lanes: ['va', 'vb'] } }]
  out.successive.plainThenPanel = { pass: view(vc, P.computeWorkstreamPanels(vc, late('pass'))), pending: view(vc, P.computeWorkstreamPanels(vc, [])) }
  const lanes = P.activeVerifyLanes(P.computeUnitRounds(vc)[0])
  out.successive.lanes = { diff: lanes['verify-diff'].map(c => c.id).sort(), bb: lanes['verify-blackbox'], bad: P.activeVerifyLanes(null) }
}
// --- merged unit: rebase-only final round falls back to the last verified round ---------
{
  const ri = (id, at, o = {}) => card(id, 'implement', { pr: pr(70), at, ...o })
  const rv = (id, phase, parent, at, o = {}) => card(id, phase, { pr: pr(70), verdict: 'pass', parents: [parent], at, ...o })
  const flow = (cards, merged, panels = []) => { const f = P.computeUnitFlow({ cards }, panels, merged, 3); return [f.diff, f.bb] }
  const passed = [ri('i1', 1), rv('d1', 'verify-diff', 'i1', 2), rv('b1', 'verify-blackbox', 'i1', 3)]
  const rebase = ri('i2', 10)
  const panelCards = [ri('pi', 1), rv('pa', 'verify-diff', 'pi', 2, { panel_id: 'vp_m', panel_vendor: 'anthropic' }), rv('pb', 'verify-diff', 'pi', 3, { panel_id: 'vp_m', panel_vendor: 'openai' }), rv('pbb', 'verify-blackbox', 'pi', 4), ri('pi2', 10)]
  out.mergedFallback = {
    rebaseMerged: flow([...passed, rebase], true),
    rebaseUnmerged: flow([...passed, rebase], false),
    rejectMerged: flow([ri('i1', 1), rv('d1', 'verify-diff', 'i1', 2, { verdict: 'reject' }), rv('b1', 'verify-blackbox', 'i1', 3, { verdict: 'inconclusive' }), rebase], true),
    unfinishedMerged: flow([ri('i1', 1), rv('d1', 'verify-diff', 'i1', 2, { status: 'running', verdict: null }), rv('b1', 'verify-blackbox', 'i1', 3, { verdict: null }), rebase], true),
    blockedMerged: flow([ri('i1', 1), rv('d1', 'verify-diff', 'i1', 2, { status: 'blocked', verdict: null }), rv('b1', 'verify-blackbox', 'i1', 3, { verdict: 'pass' }), rebase], true),
    sameRoundRetryMerged: flow([ri('i1', 1), rv('d0', 'verify-diff', 'i1', 2, { verdict: 'reject' }), rv('d1', 'verify-diff', 'i1', 3), rv('b1', 'verify-blackbox', 'i1', 4), rebase], true),
    latestVerifiedRoundWins: flow([...passed, ri('i2', 5), rv('d2', 'verify-diff', 'i2', 6, { verdict: 'reject' }), ri('i3', 10)], true),
    perPhaseWalkBack: flow([...passed, ri('i2', 5), rv('d2', 'verify-diff', 'i2', 6), ri('i3', 10)], true),
    currentRoundGoverns: flow([...passed, ri('i2', 5), rv('d2', 'verify-diff', 'i2', 6, { verdict: 'reject' })], true),
    onlyRound: flow([ri('i1', 1)], true),
    panelPass: flow(panelCards, true, [{ id: 'vp_m', consensus: 'pass' }]),
    panelPending: flow(panelCards, true, []),
    panelReject: flow(panelCards, true, [{ id: 'vp_m', consensus: 'reject' }]),
    direct: [P.mergedVerifyFallback(null, 'verify-diff', []), P.mergedVerifyFallback([{}], 'verify-diff', []), P.mergedVerifyFallback(P.computeUnitRounds([...passed, rebase]), 'verify-diff', null)],
  }
}
// --- build vocabulary: display-only mapping of the `implement` wire slug -----------------
{
  const row = { id: 'd_b1', decision: 'spawn_implement', phase: 'implement', why: 'w', result: 'spawned' }
  const q = needle => P.decisionMatchesQuery(row, needle)
  out.display = {
    labels: ['implement', 'define', 'verify-diff', 'verify-blackbox', 'build', 'Implement', 'verify', '__proto__', 'toString', '', null, undefined, 7, {}].map(P.phaseDisplayLabel),
    match: { build: q('build'), implement: q('implement'), spawnBuild: q('Spawn build'), spawnImpl: q('spawn_implement'), miss: q('deploy') },
    verifyMatch: Object.fromEntries([
      ['diff', { id: 'd_v1', decision: 'verify_diff_verdict', phase: 'verify-diff', why: 'w', result: 'pass' }],
      ['bb', { id: 'd_v2', decision: 'verify_blackbox_verdict', phase: 'verify-blackbox', why: 'w', result: 'reject' }],
    ].map(([k, r]) => [k, ['code check', 'behavior check', 'Code check verdict', 'Behavior check verdict', 'verify-diff', 'verify-blackbox', 'verify_diff_verdict', 'verify_blackbox_verdict', 'diff verdict', 'black-box'].filter(n => P.decisionMatchesQuery(r, n))])),
    defineMiss: P.decisionMatchesQuery({ ...row, decision: 'spawn_define', phase: 'define' }, 'build'),
    holdout: P.decisionMatchesQuery({ ...row, why: 'see holdout/s1.md' }, 'holdout'),
    reply: P.formatReplyPrompt({ id: 't_b1', phase: 'implement', title: '[implement]' }),
    replyVerify: ['verify-diff', 'verify-blackbox'].map(phase => P.formatReplyPrompt({ id: 't_v1', phase, title: `[${phase}]` })),
  }
  const tgt = { repo: 'acme/api', branch: 'feat/x', head_sha: 'a'.repeat(40) }
  const lv = (phase, o = {}) => ({ id: `l_${phase}`, phase, status: 'done', verdict: 'pass', local_target: { ...tgt }, ...o })
  out.display.local = {
    pass: P.localVerification(tgt, [lv('verify-diff'), lv('verify-blackbox')], []).label,
    half: (({ label, reason }) => [label, reason])(P.localVerification(tgt, [lv('verify-diff'), lv('verify-blackbox', { status: 'running', verdict: null })], [])),
  }
}
// --- spotlight titles: drop the phase pill, keep parallel verify rows distinguishable ---------
{
  const prU = { kind: 'pr', repo: 'omnim-ai/factonio', number: 76 }
  const locU = { kind: 'local', repo: '', branch: 'feat/x' }
  const v = (id, phase, title, o = {}) => ({ id, phase, title, ...o })
  const d76 = v('d', 'verify-diff', '[verify:diff] omnim-ai/factonio#76')
  const b76 = v('b', 'verify-blackbox', '[verify:blackbox] Omnim-AI/Factonio#76 [panel:openai]')
  const same = [v('sd', 'verify-diff', '[verify-diff] Acceptance run'), v('sb', 'verify-blackbox', '[verify-blackbox] acceptance RUN')]
  const t = (c, u = prU, spot = [c]) => P.spotlightCardTitle(c, u, spot)
  out.spot = {
    prRef: [t(d76, prU, [d76, b76]), t(b76, prU, [d76, b76])],
    shortRefs: ['#76', 'PR #76', 'omnim-ai/factonio#76 [panel:google]'].map(r => t(v('x', 'verify-diff', `[verify:diff] ${r}`))),
    otherPr: t(v('x', 'verify-diff', '[verify:diff] omnim-ai/factonio#77')),
    cardPr: t(v('x', 'verify-blackbox', '[verify:blackbox] acme/api#9', { pr: { repo: 'acme/api', number: 9 } }), { kind: 'unlinked' }),
    local: ['feat/x', '@feat/x', 'omnim-ai/factonio@feat/x'].map(r => t(v('x', 'verify-blackbox', `[verify:blackbox] ${r}`, { local_target: { repo: 'omnim-ai/factonio', branch: 'feat/x' } }), locU)),
    twins: same.map(c => t(c, prU, same)),
    samePhase: t(same[0], prU, [same[0], { ...same[0], id: 'sd2' }]),
    distinct: [v('dd', 'verify-diff', '[verify-diff] Diff review'), v('db', 'verify-blackbox', '[verify-blackbox] Keyboard run')].map((c, _, all) => t(c, prU, all)),
    implRef: t(v('i', 'implement', '[implement] omnim-ai/factonio#76')),
    withheld: [v('w1', 'verify-diff', '[verify-diff] see holdout/s1.md'), v('w2', 'verify-blackbox', '[verify-blackbox] '), v('w3', 'implement', null), v('w4', '__proto__', null), null].map(c => t(c, prU, [c, same[0]])),
    holdoutTwin: t(same[0], prU, [same[0], v('h', 'verify-blackbox', '[verify-blackbox] holdout/acceptance run')]),
  }
}
console.log(JSON.stringify(out))
}
"""


def run_core() -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + CORE_SCRIPT, capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node core script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestSidebarIaV2Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_core()

    def test_delivery_unit_keys_are_structural(self):
        k = self.r["keys"]
        self.assertIsNone(k["def"])  # shared framing phase
        self.assertEqual(k["i1"], "pr:acme/api#7")  # repo lower-cased
        self.assertEqual(k["d1"], "pr:acme/api#7")
        self.assertEqual(k["b1"], "pr:acme/api#7")  # targetless verify inherits via parents
        self.assertEqual(k["loc"], "local:feat/x")
        self.assertEqual(k["pre"], "card:pre")
        self.assertEqual(k["prev"], "card:pre")
        self.assertEqual(k["orph"], "unlinked")
        self.assertEqual((k["cyc1"], k["cyc2"]), ("unlinked", "unlinked"))  # parent cycles terminate
        self.assertEqual(self.r["keysObjIndex"], "pr:acme/api#7")

    def test_partition_groups_units_chronologically(self):
        p = self.r["part"]
        self.assertEqual(p["shared"], ["def"])
        self.assertEqual(p["units"], [
            ["pr:acme/api#7", ["i1", "d1", "b1"]],
            ["local:feat/x", ["loc"]],
            ["card:pre", ["pre", "prev"]],
            ["unlinked", ["orph", "cyc1", "cyc2"]],
        ])
        self.assertEqual(p["prs"], [[7, "open"]])
        self.assertIsNone(p["maxFixRounds"])
        self.assertTrue(p["summary"].startswith("1 PR · 1 local · 2 pre-PR"), p["summary"])

    def test_supersession_is_unit_scoped(self):
        self.assertEqual(self.r["crossPr"], {"superseded": False, "unresolved": True, "bucket": "attention"})
        fx = self.r["fixRound"]
        self.assertEqual((fx["unresolved"], fx["bucket"]), (False, "done"))
        counts = fx["counts"]
        self.assertEqual(counts["active"] + counts["attention"] + counts["done"], counts["all"])
        self.assertFalse(self.r["notStrictlyNewer"])

    def test_panel_peers_never_supersede_each_other(self):
        self.assertEqual(self.r["panel"], {"peer": False, "nextPanel": True})

    def test_inconclusive_needs_same_phase_or_fix_round(self):
        self.assertEqual(self.r["inconclusive"], {"otherPhase": False, "warnUnresolved": True})
        self.assertFalse(self.r["passNeverSuperseded"])
        self.assertEqual(self.r["badInputs"], [False, False, True])

    def test_is_unit_merged_prefers_meta_and_falls_back_to_trail(self):
        m = self.r["merged"]
        self.assertTrue(m["metaObj"])
        self.assertTrue(m["metaNum"])
        self.assertFalse(m["metaOtherRepo"])
        self.assertTrue(m["trail"])
        self.assertTrue(m["trailNoMeta"])
        self.assertFalse(m["trailSuperseded"])
        self.assertFalse(m["trailFailed"])
        self.assertFalse(m["trailOtherRepo"])
        self.assertFalse(m["noNumber"])
        self.assertFalse(m["neither"])

    def test_trail_merge_fallback_requires_the_named_repository(self):
        f = self.r["mergedRepoFields"]
        for k in ("urlOther", "urlOnlyOther", "slugOnlyOther", "slugPathOther", "conflicting", "unknownUnitRepo"):
            self.assertFalse(f[k], k)
        for k in ("urlSame", "slugSame", "slugPathSame"):
            self.assertTrue(f[k], k)

    def test_same_number_cross_repo_merge_marks_only_the_named_repo(self):
        cr = self.r["crossRepo"]
        self.assertEqual(cr["units"]["pr:acme/web#7"], {"merged": True, "state": "merged", "complete": True, "gate": "merged"})
        self.assertEqual(cr["units"]["pr:acme/api#7"], {"merged": False, "state": "running", "complete": False, "gate": "pending"})
        self.assertEqual(cr["summary"], "2 PRs · 1 merged · 1 active")

    def test_compute_unit_rounds(self):
        self.assertEqual(self.r["rounds"], [["Round 1", "i1", ["d1", "b1"]], ["Retry 1", "i2", []]])
        self.assertEqual(self.r["roundsEmpty"], [0, 0])

    def test_compute_unit_flow_resets_checks_on_new_fix_round(self):
        f = self.r["flowFreshRound"]
        self.assertEqual((f["impl"], f["diff"], f["bb"]), ("running", "pending", "pending"))
        self.assertEqual(f["fixLoop"], {"count": 1, "max": 3, "state": "active"})
        self.assertEqual(f["gate"], {"label": "Merge Gate", "state": "pending"})
        v = self.r["flowVerifying"]
        self.assertEqual((v["impl"], v["diff"], v["bb"]), ("done", "done", "running"))
        self.assertEqual(v["fixLoop"], {"count": 1, "max": None, "state": "active"})  # no /N without max_fix_rounds
        m = self.r["flowMerged"]
        self.assertEqual(m["gate"], {"label": "Merged", "state": "merged"})
        self.assertEqual(m["fixLoop"]["state"], "muted")
        self.assertEqual(self.r["flowFirstPass"]["fixLoop"]["state"], "hidden")
        self.assertEqual(self.r["flowLocal"]["gate"], {"label": "Publish", "state": "ready"})
        self.assertEqual(self.r["flowNaN"], {"count": 1, "max": None, "state": "active"})

    def test_panel_phase_without_recorded_consensus_fails_closed(self):
        p = self.r["panelFlow"]
        self.assertEqual(p["unrecorded"], {"consensus": "pending", "diff": "pending"})
        self.assertEqual(p["recordedPass"], {"consensus": "pass", "diff": "done"})
        self.assertEqual(p["recordedReject"], {"consensus": "reject", "diff": "attention"})
        self.assertEqual(p["recordedInconclusive"], {"consensus": "inconclusive", "diff": "needs_input"})
        for k in ("noPanels", "nullPanels", "lookupMiss", "unknownConsensus"):
            self.assertEqual(p[k], "pending", k)
        self.assertEqual(p["running"], "running")
        self.assertEqual(p["localGatePending"], {"label": "Publish", "state": "pending"})
        self.assertEqual(p["localGateRecorded"], {"label": "Publish", "state": "ready"})

    def test_unresolved_panel_consensus_never_reads_passed_or_complete(self):
        up = self.r["unitPanel"]
        for kind in ("pr", "local"):
            for case in ("absent", "missingPanel", "nullPanels", "unknownConsensus"):
                v = up[kind][case]
                with self.subTest(kind=kind, case=case):
                    self.assertNotEqual(v["state"], "done")
                    self.assertNotEqual(v["badge"], "Passed")
                    self.assertFalse(v["complete"])
                    self.assertEqual((v["state"], v["badge"], v["hold"]), ("queued", "Pending", "pending"))
                    self.assertEqual((v["diff"], v["gate"]), ("pending", "pending"))
                    self.assertIn("1 active", v["summary"])
        for kind in ("pr", "local"):
            self.assertEqual({k: up[kind]["reject"][k] for k in ("state", "badge", "complete", "hold")},
                             {"state": "attention", "badge": "Rejected", "complete": False, "hold": "reject"})
            self.assertEqual({k: up[kind]["inconclusive"][k] for k in ("state", "badge", "complete", "hold")},
                             {"state": "attention", "badge": "Inconclusive", "complete": False, "hold": "inconclusive"})
            self.assertIn("1 need action", up[kind]["reject"]["summary"])
        self.assertEqual(up["pr"]["reject"]["chip"], "reject")
        self.assertEqual(up["pr"]["absent"]["chip"], "open")

    def test_recorded_panel_pass_releases_unit_status(self):
        up = self.r["unitPanel"]
        pr = up["pr"]["pass"]
        self.assertEqual((pr["state"], pr["badge"], pr["complete"], pr["hold"], pr["diff"], pr["gate"]),
                         ("done", "Passed", True, None, "done", "pending"))
        loc = up["local"]["pass"]
        self.assertEqual((loc["state"], loc["badge"], loc["complete"], loc["hold"], loc["diff"], loc["gate"]),
                         ("human", "Ready", False, None, "done", "ready"))
        merged = up["mergedPending"]
        self.assertEqual((merged["state"], merged["complete"], merged["hold"]), ("merged", True, None))
        self.assertEqual(up["wsState"], "completed")  # card buckets alone stay done; the initiative overrides

    def test_superseded_same_phase_panel_never_holds_the_unit(self):
        for kind in ("pr", "local"):
            r = self.r["successive"][kind]
            for case in ("reject->pass", "inconclusive->pass", "pending->pass", "panelReject->plainPass"):
                v = r[case]
                with self.subTest(kind=kind, case=case):
                    self.assertEqual(v["buckets"], ["done"])
                    self.assertIsNone(v["hold"])
                    self.assertEqual(v["diff"], "done")
                    if kind == "pr":
                        self.assertEqual((v["state"], v["badge"], v["complete"], v["chip"]), ("done", "Passed", True, "open"))
                    elif case == "panelReject->plainPass":
                        # Standard (non-panel) local publish still needs a Behavior Check pass too.
                        self.assertEqual((v["state"], v["badge"], v["gate"]), ("done", "Passed", "pending"))
                    else:
                        self.assertEqual((v["state"], v["badge"], v["gate"]), ("human", "Ready", "ready"))
            self.assertEqual(r["reject->pass"]["active"], ["vp_new"])
            self.assertEqual(r["panelReject->plainPass"]["active"], [])

    def test_governing_same_phase_panel_still_fails_closed(self):
        want = {"reject->pending": ("queued", "Pending", "pending", "pending"),
                "pass->missing": ("queued", "Pending", "pending", "pending"),
                "reject->reject": ("attention", "Rejected", "reject", "attention"),
                "reject->inconclusive": ("attention", "Inconclusive", "inconclusive", "needs_input")}
        for kind in ("pr", "local"):
            for case, (state, badge, hold, diff) in want.items():
                v = self.r["successive"][kind][case]
                with self.subTest(kind=kind, case=case):
                    self.assertEqual((v["state"], v["badge"], v["hold"], v["diff"]), (state, badge, hold, diff))
                    self.assertFalse(v["complete"])
                    self.assertEqual(v["gate"], "pending")
                    self.assertEqual(v["active"], ["vp_new"])
        self.assertEqual(self.r["successive"]["pr"]["reject->reject"]["chip"], "reject")

    def test_newer_panel_supersedes_older_plain_verify_card(self):
        s = self.r["successive"]
        self.assertEqual({k: s["plainThenPanel"]["pass"][k] for k in ("state", "complete", "hold", "diff")},
                         {"state": "done", "complete": True, "hold": None, "diff": "done"})
        self.assertEqual({k: s["plainThenPanel"]["pending"][k] for k in ("state", "complete", "hold", "diff")},
                         {"state": "queued", "complete": False, "hold": "pending", "diff": "pending"})
        self.assertEqual(s["lanes"], {"diff": ["va", "vb"], "bb": [], "bad": {"verify-diff": [], "verify-blackbox": []}})

    def test_merged_rebase_only_round_falls_back_to_last_verified_round(self):
        m = self.r["mergedFallback"]
        self.assertEqual(m["rebaseMerged"], ["done", "done"])
        self.assertEqual(m["rebaseUnmerged"], ["pending", "pending"], "unmerged fix rounds still reset")
        self.assertEqual(m["sameRoundRetryMerged"], ["done", "done"])
        self.assertEqual(m["perPhaseWalkBack"], ["done", "done"])
        self.assertEqual(m["panelPass"], ["done", "done"])

    def test_merged_fallback_fails_closed_without_a_real_pass(self):
        m = self.r["mergedFallback"]
        # A later implement card would supersede these on whole-unit cards; round-local cards never do.
        self.assertEqual(m["rejectMerged"], ["pending", "pending"])
        self.assertEqual(m["unfinishedMerged"], ["pending", "pending"])
        self.assertEqual(m["blockedMerged"], ["pending", "done"])
        self.assertEqual(m["latestVerifiedRoundWins"], ["pending", "done"])
        self.assertEqual(m["currentRoundGoverns"], ["attention", "done"])
        self.assertEqual(m["onlyRound"], ["pending", "pending"])
        self.assertEqual(m["panelPending"], ["pending", "done"])
        self.assertEqual(m["panelReject"], ["pending", "done"])
        self.assertEqual(m["direct"], ["pending", "pending", "done"])

    def test_older_backend_meta_fallbacks(self):
        self.assertEqual(self.r["legacy"], {"merged": True, "state": "merged", "max": None, "gate": {"label": "Merged", "state": "merged"}, "chip": "merged"})
        self.assertEqual(self.r["meta"], {"merged": False, "max": 4, "complete": True, "state": "done"})
        self.assertEqual(self.r["junk"], {"max": None, "merged": False})

    def test_spotlight_card_title_names_verify_checks_without_leaking(self):
        s = self.r["spot"]
        self.assertEqual(s["prRef"], ["Code Check", "Behavior Check"])
        self.assertEqual(s["shortRefs"], ["Code Check", "Code Check", "Code Check"])
        self.assertEqual(s["otherPr"], "omnim-ai/factonio#77")
        self.assertEqual(s["cardPr"], "Behavior Check")
        self.assertEqual(s["local"], ["Behavior Check", "Behavior Check", "Behavior Check"])
        self.assertEqual(s["twins"], ["Code Check · Acceptance run", "Behavior Check · acceptance RUN"])
        self.assertEqual(s["samePhase"], "Acceptance run")
        self.assertEqual(s["distinct"], ["Diff review", "Keyboard run"])
        self.assertEqual(s["implRef"], "omnim-ai/factonio#76")
        self.assertEqual(s["withheld"], ["code check", "behavior check", "build", "task", "task"])
        self.assertEqual(s["holdoutTwin"], "Acceptance run")

    def test_phase_display_label_maps_the_build_and_check_glossary(self):
        d = self.r["display"]
        self.assertEqual(d["labels"], ["build", "define", "code check", "behavior check", "build", "Implement", "verify", "__proto__", "toString", "", "", "", "", ""])
        self.assertEqual(d["verifyMatch"]["diff"], ["code check", "Code check verdict", "verify-diff", "verify_diff_verdict"])
        self.assertEqual(d["verifyMatch"]["bb"], ["behavior check", "Behavior check verdict", "verify-blackbox", "verify_blackbox_verdict"])
        self.assertEqual(d["local"]["pass"], "Code Check PASS · Behavior Check PASS")
        self.assertEqual(d["local"]["half"], ["verifying", "Code Check and Behavior Check must both pass at this head."])
        self.assertEqual(d["replyVerify"], ["Re: Factonio code check card t_v1\n\nMy answer: ", "Re: Factonio behavior check card t_v1\n\nMy answer: "])
        self.assertEqual(d["match"], {"build": True, "implement": True, "spawnBuild": True, "spawnImpl": True, "miss": False})
        self.assertFalse(d["defineMiss"])
        self.assertFalse(d["holdout"])
        self.assertEqual(d["reply"], "Re: Factonio build card t_b1\n\nMy answer: ")


RENDER_SCRIPT = r"""
const plugin = mod.default
{
const R = {}
const at = s => 1_800_000_000 + s
const c = o => ({ ...base, created_at: at(o.at ?? 0), ...o })
const mount = (cards, decisions = []) => {
  cardsState = { data: { cards }, isLoading: false, isError: false }
  trailState = { data: { decisions }, isLoading: false, isError: false }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: null })
}
// Every string a DOM serializer would emit: text nodes and string/number attributes.
const strings = (node, out = []) => {
  if (node == null || typeof node === 'boolean') return out
  if (typeof node !== 'object') { out.push(String(node)); return out }
  if (Array.isArray(node)) { node.forEach(n => strings(n, out)); return out }
  for (const [k, v] of Object.entries(node.props || {})) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(`${k}=${v}`)
  }
  return out
}

// --- spotlight: only current-round cards ---------------------------------------------
{
  const T = 'acme-api-spot'
  const pr = { repo: 'acme/api', number: 7, url: 'https://github.com/acme/api/pull/7' }
  const m = mount([
    c({ id: 'i1', tenant: T, phase: 'implement', status: 'done', title: '[implement] i1', pr, at: 1 }),
    c({ id: 'd1', tenant: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] d1', pr, parents: ['i1'], at: 2 }),
    c({ id: 'b1', tenant: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] b1', pr, parents: ['i1'], at: 3 }),
    c({ id: 'i2', tenant: T, phase: 'implement', status: 'running', title: '[implement] i2', pr, at: 4 }),
  ])
  let tree = m.render()
  const unit = () => find(tree, n => n.props.className === 'fc-sb-unit')
  const spotIds = () => { const s = find(unit().node, n => n.props.className === 'fc-sb-spot'); return s ? findAll(s.node, n => n.type === 'article').map(a => a.node.props['data-id']) : [] }
  R.spot = { ids: spotIds(), flow: unitsOf(tree)[0].flow }
  fire(find(unit().node, byAttr('data-action', 'toggle-history'))); tree = m.render()
  R.spot.history = findAll(unit().node, n => n.props.className === 'fc-sb-rgroup').map(g => [normText(find(g.node, n => n.type === 'h4').node), findAll(g.node, isCardNode).map(r => r.node.props['data-id'])])
  R.spot.idsAfter = spotIds()
  const all = sectionsOf(tree)[0].cards
  R.spot.parity = { rendered: [...new Set(all)].sort(), all: headerOf(tree).tiles.all.n }
}

// --- disclosure ids are unique across initiatives ---------------------------------------
{
  const pr = { repo: 'acme/api', number: 7, url: 'https://github.com/acme/api/pull/7' }
  const ws = T => [
    c({ id: `${T}-i`, tenant: T, phase: 'implement', status: 'done', title: '[implement] i', pr, at: 1 }),
    c({ id: `${T}-d`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', pr, parents: [`${T}-i`], at: 2 }),
    c({ id: `${T}-b`, tenant: T, phase: 'verify-blackbox', status: 'running', title: '[verify-blackbox] b', pr, parents: [`${T}-i`], at: 3 }),
    c({ id: `${T}-l`, tenant: T, phase: 'implement', status: 'running', title: '[implement] l', local_target: { branch: 'feat/x' }, at: 4 }),
    c({ id: `${T}-ld`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] ld', parents: [`${T}-l`], at: 5 }),
  ]
  const m = mount([...ws('acme-api-one'), ...ws('acme-api-two')])
  const tree = expandDisclosures(m, m.render())
  const ids = findAll(tree, n => typeof n.props.id === 'string').map(h => h.node.props.id)
  const dup = ids.filter((id, i) => ids.indexOf(id) !== i)
  const controls = []
  for (const s of findAll(tree, n => n.type === 'section')) {
    const own = findAll(s.node, n => typeof n.props.id === 'string').map(h => h.node.props.id)
    for (const h of findAll(s.node, n => n.props['aria-expanded'] === 'true' && n.props['aria-controls'])) {
      const id = h.node.props['aria-controls']
      controls.push({ id, inSection: own.filter(x => x === id).length, global: ids.filter(x => x === id).length })
    }
  }
  R.ids = { count: ids.length, dup, controls, units: findAll(tree, n => n.props['data-action'] === 'toggle-unit').length, hist: findAll(tree, n => n.props['data-action'] === 'toggle-history').length }
}

// --- disclosure ids stay injective for lossy-looking branch / tenant tuples --------------
{
  const unitCards = (T, branch, n) => [
    c({ id: `inj${n}-l`, tenant: T, phase: 'implement', status: 'running', title: '[implement] l', local_target: { branch }, at: 2 * n }),
    c({ id: `inj${n}-d`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', parents: [`inj${n}-l`], at: 2 * n + 1 }),
  ]
  const framed = (T, n) => [c({ id: `inj${n}-def`, tenant: T, phase: 'define', status: 'done', title: '[define] Scope', at: 2 * n }), ...unitCards(T, 'feat/f', n + 50)]
  const units = [
    ['acme-same', 'feat/a'], ['acme-same', 'feat_a'], ['acme-same', 'feat-a'],
    ['acme-uni', 'feat/ü'], ['acme-uni', 'feat/é'], ['acme-uni', 'feat/😀'], ['acme-uni', 'feat/_fc_'],
    ['w', 'a-local:b'], ['w-local_a', 'b'],
  ]
  const cards = [...units.flatMap(([T, b], i) => unitCards(T, b, i + 1)), ...framed('fr.x', 20), ...framed('fr_x', 21), ...framed('fr-x', 22)]
  const m = mount(cards)
  const tree = expandDisclosures(m, m.render())
  const ids = findAll(tree, n => typeof n.props.id === 'string').map(h => h.node.props.id)
  const count = id => ids.filter(x => x === id).length
  const buttons = findAll(tree, n => typeof n.props['aria-controls'] === 'string')
  R.inj = {
    dup: [...new Set(ids.filter((id, i) => ids.indexOf(id) !== i))],
    units: findAll(tree, n => n.props['data-action'] === 'toggle-unit').length,
    hist: findAll(tree, n => n.props['data-action'] === 'toggle-history').length,
    frames: findAll(tree, n => n.props['data-action'] === 'toggle-frame').length,
    collapsed: buttons.filter(h => DISCLOSURES.includes(h.node.props['data-action']) && h.node.props['aria-expanded'] === 'false').map(h => h.node.props['aria-controls']),
    controls: buttons.filter(h => h.node.props['aria-expanded'] === 'true').map(h => [h.node.props['aria-controls'], count(h.node.props['aria-controls'])]),
    idChars: ids.filter(id => !/^[A-Za-z0-9_-]+$/.test(id)),
  }
}

// --- private-barrier scrubbing in cards, callouts and drawers ---------------------------
{
  const T = 'acme-api-privacy'
  const m = mount([
    c({ id: 't_leak', tenant: T, phase: 'implement', status: 'blocked', block_kind: 'needs_input', title: '[implement] Port HOLDOUT/scenario-3 fixtures', block_reason: 'Should I read holdout/s3.md?', summary: 'Summary cites holdout/s3.md', last_error: 'Traceback: holdout/s3.md missing', local_target: { branch: 'feat/holdout-s3' }, verdict: 'holdout', last_outcome: 'holdout', at: 1 }),
    c({ id: 't_rej', tenant: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] holdout run', summary: 'Failed holdout scenario 2', parents: ['t_leak'], at: 2 }),
    c({ id: 't_clean', tenant: T, phase: 'implement', status: 'blocked', block_kind: 'needs_input', title: '[implement] Clean title', block_reason: 'Clean question?', summary: 'Clean summary', at: 3 }),
  ], [
    { id: 'dl1', tenant: T, card_id: 't_rej', decision: 'verify_blackbox', phase: 'verify', result: 'reject', why: 'All 4 holdout checks failed', ts: '2026-11-29T23:00:00Z', evidence: {} },
    { id: 'dl2', tenant: T, card_id: 't_rej', decision: 'holdout_probe', phase: 'holdout', result: 'holdout', why: 'Clean why', ts: '2026-11-29T23:01:00Z', evidence: {} },
    { id: 'dl3', tenant: T, card_id: 't_clean', decision: 'verify_diff', phase: 'verify', result: 'pass', why: 'Clean why', ts: '2026-11-29T23:02:00Z', evidence: {} },
  ])
  const leaks = t => strings(t).filter(s => /holdout/i.test(s))
  let tree = m.render()
  R.privacy = { collapsed: leaks(tree) }
  tree = expandDisclosures(m, tree, { cards: true })
  tree = openDrawer(m, tree, 't_leak')
  tree = openDrawer(m, tree, 't_rej')
  tree = openDrawer(m, tree, 't_clean')
  const art = id => find(tree, n => n.type === 'article' && n.props['data-id'] === id)
  R.privacy.expanded = leaks(tree)
  R.privacy.drawers = ['t_leak', 't_rej', 't_clean'].map(id => !!find(art(id).node, n => n.type === 'dl'))
  const card = id => ({
    title: normText(find(art(id).node, n => n.type === 'h4').node),
    attr: find(art(id).node, n => n.type === 'h4').node.props.title,
    callouts: findAll(art(id).node, n => n.props.className === 'fc-sb-callout').map(h => normText(h.node)),
    summary: (() => { const s = find(art(id).node, n => n.props['data-field'] === 'summary'); return s ? normText(s.node) : null })(),
    why: findAll(art(id).node, n => n.props.className === 'fc-sb-trail-why').map(h => normText(h.node)),
    decisions: findAll(art(id).node, n => n.props.className === 'fc-sb-trail-title').map(h => normText(h.node)),
  })
  R.privacy.leak = card('t_leak')
  R.privacy.rej = card('t_rej')
  R.privacy.clean = card('t_clean')
}
// --- rendered flow: a panel phase reads passed only with recorded consensus ---------------
{
  const T = 'acme-api-panel'
  const pr = { repo: 'acme/api', number: 12, url: 'https://github.com/acme/api/pull/12' }
  const cards = [
    c({ id: 'pi', tenant: T, phase: 'implement', status: 'done', title: '[implement] pi', pr, at: 1 }),
    c({ id: 'pa', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_r', panel_vendor: 'anthropic', title: '[verify-diff] pa', pr, parents: ['pi'], at: 2 }),
    c({ id: 'pb', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_r', panel_vendor: 'openai', title: '[verify-diff] pb', pr, parents: ['pi'], at: 3 }),
  ]
  const rec = { id: 'pc1', tenant: T, decision: 'verify_panel_consensus', phase: 'verify', result: 'pass', why: 'Unanimous', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_r', lanes: ['pa', 'pb'] } }
  const flowLabel = tree => unitsOf(tree).map(u => u.flow).join(' | ')
  const open = m => expandDisclosures(m, m.render())
  R.panelFlow = { unrecorded: flowLabel(open(mount(cards))), recorded: flowLabel(open(mount(cards, [rec]))) }
}
// --- rendered unit header / collapse fail closed on unresolved panel consensus ------------
{
  const lt = { repo: 'acme/api', branch: 'feat/panel', head_sha: 'b'.repeat(40) }
  const unitWs = (T, kind) => {
    const tgt = kind === 'pr' ? { pr: { repo: 'acme/api', number: 31, url: 'https://github.com/acme/api/pull/31' } } : { local_target: lt }
    return [
      c({ id: `${T}-i`, tenant: T, phase: 'implement', status: 'done', title: '[implement] unit', ...tgt, at: 1 }),
      c({ id: `${T}-a`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: `vp_${kind}31`, panel_vendor: 'anthropic', title: '[verify-diff] a', ...tgt, parents: [`${T}-i`], at: 2 }),
      c({ id: `${T}-b`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: `vp_${kind}31`, panel_vendor: 'openai', title: '[verify-diff] b', ...tgt, parents: [`${T}-i`], at: 3 }),
    ]
  }
  const rec = (T, kind, result) => ({ id: `pc-${T}`, tenant: T, decision: 'verify_panel_consensus', phase: 'verify', result, why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: `vp_${kind}31`, lanes: [`${T}-a`, `${T}-b`] } })
  const read = tree => sectionsOf(tree).map(s => {
    const u = find(tree, n => n.type === 'section' && n.props['data-tenant'] === s.tenant)
    const head = find(u.node, n => n.props.className === 'fc-sb-unit-head')
    return {
      tenant: s.tenant,
      wsState: s.state,
      wsExpanded: s.expanded,
      unit: head ? {
        expanded: head.node.props['aria-expanded'],
        badge: normText(find(head.node, n => n.props.className === 'fc-sb-badge').node),
        okIcon: !!find(head.node, n => String(n.props.className || '').includes('fc-sb-i--ok')),
        state: find(u.node, n => n.props.className === 'fc-sb-unit').node.props['data-state'],
        flow: (unitsOf(u.node)[0] || {}).flow || null,
        panelStrip: !!find(u.node, n => String(n.props.className || '').includes('fc-sb-panel')),
        panelIds: findAll(u.node, n => typeof n.props['data-panel'] === 'string').map(h => h.node.props['data-panel']),
      } : null,
    }
  })
  // Opens only collapsed workstreams, so unit default (auto-collapse) state stays observable.
  const openWs = (m, tree) => { for (let i = 0; i < 20; i++) { const h = find(tree, n => n.props['data-action'] === 'toggle-ws' && n.props['aria-expanded'] === 'false'); if (!h) break; fire(h); tree = m.render() } return tree }
  const cases = { absent: () => [], unknown: (T, k) => [rec(T, k, 'maybe')], pass: (T, k) => [rec(T, k, 'pass')] }
  R.unitPanel = {}
  for (const [name, rows] of Object.entries(cases)) {
    const cards = [...unitWs(`acme-api-pr-${name}`, 'pr'), ...unitWs(`acme-api-local-${name}`, 'local')]
    const decisions = [...rows(`acme-api-pr-${name}`, 'pr'), ...rows(`acme-api-local-${name}`, 'local')]
    const m = mount(cards, decisions)
    const first = read(m.render())
    R.unitPanel[name] = { initial: first, opened: read(openWs(m, m.render())) }
  }
  // Successive same-phase panels in one round: only the newest (governing) panel counts.
  const succWs = T => {
    const pr = { repo: 'acme/api', number: 61, url: 'https://github.com/acme/api/pull/61' }
    const lane = (id, panel, verdict, vendor, at) => c({ id: `${T}-${id}`, tenant: T, phase: 'verify-diff', status: 'done', verdict, panel_id: panel, panel_vendor: vendor, title: `[verify-diff] ${id}`, pr, parents: [`${T}-i`], at })
    return [
      c({ id: `${T}-i`, tenant: T, phase: 'implement', status: 'done', title: '[implement] unit', pr, at: 1 }),
      lane('oa', `vp_old${T.length}`, 'reject', 'anthropic', 2), lane('ob', `vp_old${T.length}`, 'pass', 'openai', 3),
      lane('na', `vp_new${T.length}`, 'pass', 'anthropic', 4), lane('nb', `vp_new${T.length}`, 'pass', 'openai', 5),
    ]
  }
  const succRec = (T, which, result) => ({ id: `pc-${T}-${which}`, tenant: T, decision: 'verify_panel_consensus', phase: 'verify', result, why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: `vp_${which}${T.length}`, lanes: which === 'old' ? [`${T}-oa`, `${T}-ob`] : [`${T}-na`, `${T}-nb`] } })
  const succCases = {
    'reject-pass': T => [succRec(T, 'old', 'reject'), succRec(T, 'new', 'pass')],
    'inconclusive-pass': T => [succRec(T, 'old', 'inconclusive'), succRec(T, 'new', 'pass')],
    'pending-pass': T => [succRec(T, 'new', 'pass')],
    'reject-pending': T => [succRec(T, 'old', 'reject')],
    'reject-reject': T => [succRec(T, 'old', 'reject'), succRec(T, 'new', 'reject')],
  }
  R.successive = {}
  for (const [name, rows] of Object.entries(succCases)) {
    const T = `acme-api-succ-${name}`
    const m = mount(succWs(T), rows(T))
    const first = read(m.render())[0]
    const opened = read(openWs(m, m.render()))[0]
    const tree = m.render()
    R.successive[name] = { initial: first, opened, chip: (find(tree, n => n.props.className === 'fc-sb-prs') ? findAll(find(tree, n => n.props.className === 'fc-sb-prs').node, n => typeof n.props['data-state'] === 'string').map(h => h.node.props['data-state']) : []), newId: `vp_new${T.length}` }
  }
}

// --- zero raw t_* / vp_* / ar_* IDs outside an open card drawer ----------------------------
{
  const T = 'acme-api-ids'
  const pr = { repo: 'acme/api', number: 41, url: 'https://github.com/acme/api/pull/41' }
  const cards = [
    c({ id: 't_def01', tenant: T, phase: 'define', status: 'done', title: '[define] Scope', at: 1 }),
    c({ id: 't_arc01', tenant: T, phase: 'design', status: 'done', title: '[design] Candidate', arena_id: 'ar_5c0ffee1', arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', arena_target: 'design', at: 2 }),
    c({ id: 't_arc02', tenant: T, phase: 'design', status: 'done', title: '[design] Candidate', arena_id: 'ar_5c0ffee1', arena_role: 'candidate', arena_slot: 'c2-openai', arena_vendor: 'openai', arena_target: 'design', at: 3 }),
    c({ id: 't_arj01', tenant: T, phase: 'design', status: 'running', title: '[design] Judge', arena_id: 'ar_5c0ffee1', arena_role: 'judge', arena_vendor: 'google', arena_target: 'design', at: 4 }),
    c({ id: 't_imp01', tenant: T, phase: 'implement', status: 'done', title: '[implement] Feature', pr, parents: ['t_def01'], at: 5 }),
    c({ id: 't_vpa01', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'reject', panel_id: 'vp_9d1e2f', panel_vendor: 'google', title: '[verify-diff] lane google', summary: 'Drops an index', pr, parents: ['t_imp01'], at: 6 }),
    c({ id: 't_vpb01', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_9d1e2f', panel_vendor: 'openai', title: '[verify-diff] lane openai', pr, parents: ['t_imp01'], at: 7 }),
  ]
  const m = mount(cards)
  const ID = /\b(?:vp|ar|t)_[a-z0-9_]+\b/gi
  // Visible text (textContent) plus hover / assistive labels, skipping open card drawers.
  const visible = (node, out = []) => {
    if (node == null || typeof node === 'boolean') return out
    if (typeof node !== 'object') { out.push(String(node)); return out }
    if (Array.isArray(node)) { node.forEach(n => visible(n, out)); return out }
    const p = node.props || {}
    if (String(p.className || '').split(' ').includes('fc-sb-drawer')) return out
    for (const k of ['title', 'aria-label']) if (typeof p[k] === 'string') out.push(p[k])
    visible(p.children, out)
    return out
  }
  const leaks = tree => [...new Set(visible(tree).join(' ').match(ID) || [])]
  let tree = expandDisclosures(m, m.render())
  for (let i = 0; i < 20; i++) { const h = find(tree, n => n.props['data-action'] === 'toggle-strip' && n.props['aria-expanded'] === 'false'); if (!h) break; fire(h); tree = m.render() }
  R.ids2 = {
    strips: findAll(tree, n => n.props['data-action'] === 'toggle-strip').map(h => h.node.props['aria-expanded']),
    drawersOpen: findAll(tree, n => String(n.props.className || '').split(' ').includes('fc-sb-drawer')).length,
    closed: leaks(tree),
  }
  for (const id of ['t_vpa01', 't_arc01']) tree = openDrawer(m, tree, id)
  const drawerText = findAll(tree, n => String(n.props.className || '').split(' ').includes('fc-sb-drawer')).map(d => text(d.node)).join(' ')
  R.ids2.drawer = [...new Set(drawerText.match(ID) || [])].sort()
  R.ids2.openOutside = leaks(tree)
}
// --- single live spinner on an expanded running unit; header spinner when collapsed ---------
{
  const T = 'acme-api-spin'
  const pr = { repo: 'acme/api', number: 81, url: 'https://github.com/acme/api/pull/81' }
  const m = mount([
    c({ id: 'si', tenant: T, phase: 'implement', status: 'done', title: '[implement] spin', pr, at: 1 }),
    c({ id: 'sd', tenant: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] sd', pr, parents: ['si'], at: 2 }),
    c({ id: 'sb', tenant: T, phase: 'verify-blackbox', status: 'ready', title: '[verify-blackbox] sb', pr, parents: ['si'], at: 3 }),
  ])
  const live = node => {
    const spins = findAll(node, n => String(n.props.className || '').split(' ').includes('fc-sb-spin')).length
    const flowSpins = findAll(node, n => n.props.className === 'fc-vf-spin').length
    const liveDots = findAll(node, n => n.props.className === 'fc-sb-dot' && n.props['data-status'] === 'running' && n.props['data-calm'] !== 'true').length
    return { spins, flowSpins, liveDots, total: spins + flowSpins + liveDots }
  }
  const unitView = tree => {
    const u = find(tree, n => n.props.className === 'fc-sb-unit').node
    const head = find(u, n => n.props.className === 'fc-sb-unit-head').node
    const ico = find(head, n => n.props.className === 'fc-sb-unit-ico').node
    return {
      open: u.props['data-open'],
      unit: live(u),
      head: live(head),
      calmHead: !!find(ico, n => n.props.className === 'fc-sb-rdot'),
      spotDots: findAll(u, n => n.props.className === 'fc-sb-dot').map(h => [h.node.props['data-status'], h.node.props['data-calm'] ?? null, h.node.props['aria-label']]),
    }
  }
  let tree = m.render()
  R.spinner = { expanded: unitView(tree) }
  fire(find(tree, n => n.props['data-action'] === 'toggle-unit')); tree = m.render()
  R.spinner.collapsed = unitView(tree)
}
// --- merged / done iconography, no BARRIER, no fix-round pills, flow structure ------------------
{
  const T = 'acme-api-icons'
  const pr = n => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
  const unit = (n, at) => [
    c({ id: `m${n}i`, tenant: T, phase: 'implement', status: 'done', title: `[implement] u${n}`, pr: pr(n), at }),
    c({ id: `m${n}d`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', pr: pr(n), parents: [`m${n}i`], at: at + 1 }),
    c({ id: `m${n}b`, tenant: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] b', pr: pr(n), parents: [`m${n}i`], at: at + 2 }),
    c({ id: `m${n}f`, tenant: T, phase: 'implement', status: 'done', title: '[implement] fix', pr: pr(n), at: at + 3 }),
    c({ id: `m${n}d2`, tenant: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d2', pr: pr(n), parents: [`m${n}f`], at: at + 4 }),
    c({ id: `m${n}b2`, tenant: T, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] b2', pr: pr(n), parents: [`m${n}f`], at: at + 5 }),
  ]
  // PR #90 merged after a rebase-only implement card; PR #91 passed but unmerged.
  const cards = [...unit(90, 1), c({ id: 'm90r', tenant: T, phase: 'implement', status: 'done', title: '[implement] rebase', pr: pr(90), at: 9 }), ...unit(91, 20)]
  const merged = [{ id: 'mm90', tenant: T, decision: 'merge_pr', phase: 'merge', result: 'merged', why: 'PR #90 merged', ts: '2026-11-30T00:00:00Z', evidence: { pr_number: 90, url: 'https://github.com/acme/api/pull/90' }, repo_slug: 'acme-api' }]
  const m = mount(cards, merged)
  const tree = expandDisclosures(m, m.render())
  const icons = node => findAll(node, n => n.type === 'svg' && typeof n.props['data-icon'] === 'string').map(h => h.node.props['data-icon'])
  const byUnit = n => find(tree, x => x.props.className === 'fc-sb-unit' && x.props['data-unit'] === `pr:acme/api#${n}`).node
  const flowOf = u => {
    const f = find(u, n => n.props.className === 'fc-vf').node
    const rail = find(f, n => n.props.className === 'fc-vf-rail')
    return {
      type: f.type, role: f.props.role, retry: f.props['data-retry'] ?? null, held: f.props['data-held'] ?? null,
      nodes: findAll(f, n => typeof n.props['data-node'] === 'string').map(h => [h.node.props['data-node'], h.node.props['data-state'], icons(h.node)]),
      pill: normText(find(f, n => n.props.className === 'fc-vf-pill').node),
      rail: rail ? rail.node.props['data-from'] : null,
      stretch: findAll(f, n => n.type === 'svg' && n.props.preserveAspectRatio === 'none').map(h => h.node.props.viewBox),
      fixed: findAll(f, n => n.type === 'svg' && n.props.preserveAspectRatio !== 'none').map(h => [h.node.props.className, h.node.props.viewBox]),
      grid: (Array.isArray(f.props.children) ? f.props.children : []).filter(Boolean).map(ch => ch.props['data-node'] || ch.props.className),
      ai: findAll(find(f, n => n.props.className === 'fc-vf-ai').node, n => typeof n.props['data-node'] === 'string').map(h => h.node.props['data-node']),
      checks: findAll(f, n => n.props.className === 'fc-vf-checks').length,
      labels: findAll(f, n => n.props.className === 'fc-vf-l').map(h => normText(h.node)),
      subs: findAll(f, n => n.props.className === 'fc-vf-sub').map(h => normText(h.node)),
    }
  }
  const headIcons = n => icons(find(byUnit(n), x => x.props.className === 'fc-sb-unit-head').node)
  const chips = findAll(tree, n => n.props.className === 'fc-sb-prchip').map(h => [h.node.props['data-pr'], h.node.props['data-state'], normText(h.node), icons(h.node)])
  const classes = findAll(tree, n => typeof n.props.className === 'string').flatMap(h => h.node.props.className.split(' '))
  R.icons = {
    chips, merged: { head: headIcons(90), flow: flowOf(byUnit(90)) }, passed: { head: headIcons(91), flow: flowOf(byUnit(91)) },
    barrier: strings(tree).filter(s => /barrier/i.test(s)),
    roundPills: classes.filter(k => k === 'fc-sb-round' || k === 'fc-sb-prround'),
    heads: findAll(tree, n => n.props.className === 'fc-sb-unit-head').map(h => normText(h.node)),
    hist: findAll(tree, n => n.props['data-action'] === 'toggle-history').map(h => normText(h.node)),
  }
}
// --- build vocabulary: display copy says build, wire slugs stay implement -----------------
{
  const T = 'acme-api-build'
  const pr = { repo: 'acme/api', number: 12, url: 'https://github.com/acme/api/pull/12' }
  const cards = [
    c({ id: 'bi1', tenant: T, phase: 'implement', status: 'done', title: '[implement]', pr, at: 1 }),
    c({ id: 'bd1', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify-diff] Diff check', pr, parents: ['bi1'], at: 2 }),
    c({ id: 'bb1', tenant: T, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] BB', pr, parents: ['bi1'], at: 3 }),
    c({ id: 'bi2', tenant: T, phase: 'implement', status: 'running', title: '[implement]', pr, at: 4 }),
  ]
  cardsState = { data: { cards }, isLoading: false, isError: false }
  trailState = { data: { decisions: [] }, isLoading: false, isError: false }
  const storage = makeStorage({ 'sidebar.scope': 'all' })
  const m = mountPane({ storage, focused: null })
  let tree = expandDisclosures(m, m.render())
  const unit = find(tree, n => n.props.className === 'fc-sb-unit').node
  const flow = find(unit, n => n.props.className === 'fc-vf').node
  const spot = find(unit, n => n.type === 'article' && n.props['data-id'] === 'bi2').node
  const sel = find(tree, n => n.type === 'select' && n.props['data-filter'] === 'phase').node
  const textNodes = (node, out = []) => {
    if (node == null || typeof node === 'boolean') return out
    if (typeof node !== 'object') { out.push(String(node)); return out }
    if (Array.isArray(node)) { node.forEach(n => textNodes(n, out)); return out }
    for (const k of ['children', 'title', 'aria-label', 'placeholder']) {
      const v = node.props?.[k]
      if (k === 'children') textNodes(v, out)
      else if (typeof v === 'string') out.push(v)
    }
    return out
  }
  R.vocab = {
    head: normText(find(unit, n => n.props.className === 'fc-sb-unit-head').node),
    unitAria: findAll(unit, n => typeof n.props['aria-label'] === 'string' && n.props['aria-label'].startsWith('PR #12')).map(h => h.node.props['aria-label']),
    flowAria: flow.props['aria-label'],
    implNode: (() => { const h = find(flow, n => n.props['data-node'] === 'build').node; return { state: h.props['data-state'], text: normText(h) } })(),
    hist: findAll(unit, n => n.props.className === 'fc-sb-hrow').map(h => {
      const b = find(h.node, n => typeof n.props['aria-label'] === 'string').node
      return { id: h.node.props['data-id'], kind: normText(find(h.node, n => n.props.className === 'fc-sb-k').node), aria: b.props['aria-label'] }
    }),
    spotPhaseTags: findAll(spot, n => typeof n.props['data-phase'] === 'string').length,
    spotTitle: normText(find(spot, n => n.type === 'h4').node),
    options: findAll(sel, n => n.type === 'option').map(h => [h.node.props.value, normText(h.node)]),
    // Raw Kanban card titles (`[implement] ...`) are backend prose and stay verbatim in tooltips.
    leaks: textNodes(tree).filter(t => !cards.some(k => k.title === t) && /\bimpl(ement(ing|ation|er)?)?\b/i.test(t)),
  }
  sel.props.onChange({ target: { value: 'implement' } })
  tree = m.render()
  R.vocab.filtered = { stored: storage.data['sidebar.phase'], value: find(tree, n => n.type === 'select' && n.props['data-filter'] === 'phase').node.props.value, cards: findAll(tree, isCardNode).map(h => h.node.props['data-id']).sort() }
  const m2 = mountPane({ storage, focused: null })
  R.vocab.restored = find(m2.render(), n => n.type === 'select' && n.props['data-filter'] === 'phase').node.props.value
}
// --- glossary spotlight: no phase pills, parallel verify rows read Code Check / Behavior Check ---
{
  const T = 'omnim-ai-factonio-glossary'
  const pr = { repo: 'omnim-ai/factonio', number: 76, url: 'https://github.com/omnim-ai/factonio/pull/76' }
  const cards = [
    c({ id: 'gdef', tenant: T, phase: 'define', status: 'done', title: '[define] Glossary', at: 1 }),
    c({ id: 'gi1', tenant: T, phase: 'implement', status: 'done', title: '[implement] Glossary unit', pr, at: 2 }),
    c({ id: 'gd1', tenant: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify:diff] omnim-ai/factonio#76', pr, parents: ['gi1'], at: 3 }),
    c({ id: 'gi2', tenant: T, phase: 'implement', status: 'done', title: '[implement] Glossary unit', pr, at: 4 }),
    c({ id: 'gd2', tenant: T, phase: 'verify-diff', status: 'running', title: '[verify:diff] omnim-ai/factonio#76', pr, parents: ['gi2'], at: 5 }),
    c({ id: 'gb2', tenant: T, phase: 'verify-blackbox', status: 'running', title: '[verify:blackbox] omnim-ai/factonio#76', pr, parents: ['gi2'], at: 6 }),
  ]
  const m = mount(cards)
  const tree = expandDisclosures(m, m.render(), { cards: true })
  const unit = find(tree, n => n.props.className === 'fc-sb-unit').node
  const spot = find(unit, n => n.props.className === 'fc-sb-spot').node
  const row = h => {
    const h4 = find(h.node, n => n.type === 'h4').node
    const tags = findAll(h.node, n => typeof n.props['data-phase'] === 'string').map(t => [t.node.props['data-phase'], normText(t.node)])
    return { id: h.node.props['data-id'], title: normText(h4), hover: h4.props.title, tags }
  }
  const articles = findAll(tree, n => n.type === 'article')
  const spotIds = new Set(findAll(spot, n => n.type === 'article').map(h => h.node.props['data-id']))
  R.gloss = {
    spot: findAll(spot, n => n.type === 'article').map(row),
    spotCalm: findAll(spot, n => n.props.className === 'fc-sb-dot').map(h => h.node.props['data-calm'] ?? null),
    outside: articles.filter(h => !spotIds.has(h.node.props['data-id'])).map(row),
    histKinds: findAll(tree, n => n.props.className === 'fc-sb-k').map(h => normText(h.node)),
  }
  const m2 = mount(cards)
  const collapsedHist = expandDisclosures(m2, m2.render())
  R.gloss.hist = findAll(collapsedHist, n => n.props.className === 'fc-sb-hrow').map(h => [h.node.props['data-id'], normText(find(h.node, n => n.props.className === 'fc-sb-k').node), find(h.node, n => typeof n.props['aria-label'] === 'string').node.props['aria-label']])
}
console.log(JSON.stringify(R))
}
"""


def run_render() -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + RENDER_SCRIPT, capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node render script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestSidebarIaV2Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_render()

    def test_spotlight_holds_only_current_round_cards(self):
        s = self.r["spot"]
        self.assertEqual(s["ids"], ["i2"])
        self.assertEqual(s["idsAfter"], ["i2"])
        self.assertIn("Build running; Code Check queued; Behavior Check queued", s["flow"])
        self.assertEqual(s["history"], [["Round 1", ["i1", "d1", "b1"]]])
        self.assertEqual(s["parity"], {"rendered": ["b1", "d1", "i1", "i2"], "all": "4"})

    def test_flow_reports_panel_pass_only_with_recorded_consensus(self):
        p = self.r["panelFlow"]
        self.assertIn("Code Check queued", p["unrecorded"])
        self.assertNotIn("Code Check passed", p["unrecorded"])
        self.assertIn("Code Check passed", p["recorded"])

    def test_disclosure_ids_are_unique_across_initiatives(self):
        ids = self.r["ids"]
        self.assertEqual(ids["dup"], [])
        self.assertEqual((ids["units"], ids["hist"]), (4, 4))
        self.assertTrue(ids["controls"])
        for ctl in ids["controls"]:
            self.assertEqual((ctl["inSection"], ctl["global"]), (1, 1), ctl)

    def test_disclosure_ids_are_injective_for_lossy_branch_and_tenant_tuples(self):
        inj = self.r["inj"]
        self.assertEqual(inj["dup"], [])
        self.assertEqual((inj["units"], inj["hist"], inj["frames"]), (12, 12, 3))
        self.assertEqual(inj["collapsed"], [])
        self.assertGreaterEqual(len(inj["controls"]), 12 + 12 + 3)
        for ctl, n in inj["controls"]:
            self.assertEqual(n, 1, ctl)
        self.assertEqual(inj["idChars"], [])

    def test_unresolved_panel_unit_header_never_reads_passed_and_stays_open(self):
        up = self.r["unitPanel"]
        for case in ("absent", "unknown"):
            for ws in up[case]["initial"]:
                u = ws["unit"]
                with self.subTest(case=case, tenant=ws["tenant"]):
                    self.assertEqual((ws["wsState"], ws["wsExpanded"]), ("active", "true"))
                    self.assertIsNotNone(u)
                    self.assertNotEqual(u["state"], "done")
                    self.assertNotEqual(u["badge"], "Passed")
                    self.assertEqual(u["badge"], "Pending")
                    self.assertFalse(u["okIcon"])
                    self.assertEqual(u["expanded"], "true")
                    self.assertTrue(u["panelStrip"])
                    self.assertIn("Code Check queued", u["flow"])
                    self.assertNotIn("Code Check passed", u["flow"])
                    gate = "Publish waiting" if "-local-" in ws["tenant"] else "Merge Gate waiting"
                    self.assertIn(gate, u["flow"])

    def test_recorded_panel_pass_unit_header_passes_and_pr_unit_collapses(self):
        p = self.r["unitPanel"]["pass"]
        by = {ws["tenant"]: ws for ws in p["opened"]}
        pr = by["acme-api-pr-pass"]["unit"]
        self.assertEqual((pr["state"], pr["badge"], pr["okIcon"], pr["expanded"]), ("done", "Passed", True, "false"))
        self.assertIsNone(pr["flow"])  # collapsed: the flow chart is not mounted
        init = {ws["tenant"]: ws for ws in p["initial"]}
        self.assertEqual(init["acme-api-pr-pass"]["wsExpanded"], "false")  # completed initiative collapses
        loc = by["acme-api-local-pass"]["unit"]
        self.assertEqual((loc["state"], loc["badge"], loc["okIcon"], loc["expanded"]), ("human", "Ready", False, "true"))
        self.assertIn("Code Check passed", loc["flow"])
        self.assertIn("Publish ready", loc["flow"])

    def test_superseded_same_phase_panel_never_holds_rendered_unit(self):
        for case in ("reject-pass", "inconclusive-pass", "pending-pass"):
            r = self.r["successive"][case]
            with self.subTest(case=case):
                self.assertEqual((r["initial"]["wsState"], r["initial"]["wsExpanded"]), ("completed", "false"))
                u = r["opened"]["unit"]
                self.assertEqual((u["state"], u["badge"], u["okIcon"], u["expanded"]), ("done", "Passed", True, "false"))
                self.assertEqual(r["chip"], ["open"])

    def test_governing_same_phase_panel_fails_closed_rendered(self):
        for case, badge in (("reject-pending", "Pending"), ("reject-reject", "Rejected")):
            r = self.r["successive"][case]
            with self.subTest(case=case):
                self.assertNotEqual(r["initial"]["wsState"], "completed")
                self.assertEqual(r["initial"]["wsExpanded"], "true")
                u = r["initial"]["unit"]
                self.assertEqual((u["badge"], u["expanded"], u["okIcon"]), (badge, "true", False))
                self.assertNotEqual(u["state"], "done")
                self.assertEqual(u["panelIds"], [r["newId"]])  # the strip shows the governing panel only
        self.assertEqual(self.r["successive"]["reject-reject"]["chip"], ["reject"])
        self.assertEqual(self.r["successive"]["reject-pending"]["chip"], ["open"])

    def test_expanded_running_unit_has_exactly_one_live_spinner(self):
        e = self.r["spinner"]["expanded"]
        self.assertEqual(e["open"], "true")
        self.assertEqual(e["unit"], {"spins": 0, "flowSpins": 1, "liveDots": 0, "total": 1}, "only the pipeline's active node spins")
        self.assertTrue(e["calmHead"])
        self.assertIn(["running", "true", "Status: running"], e["spotDots"], "calm spotlight dot keeps its status label")

    def test_collapsed_running_unit_keeps_its_header_spinner(self):
        c = self.r["spinner"]["collapsed"]
        self.assertEqual(c["open"], "false")
        self.assertEqual(c["head"]["spins"], 1)
        self.assertFalse(c["calmHead"])
        self.assertEqual(c["unit"]["total"], 1)

    def test_merged_states_use_git_merge_icon_and_done_steps_keep_check(self):
        ic = self.r["icons"]
        self.assertIn(["90", "merged", "#90", ["merge"]], ic["chips"])
        self.assertIn(["91", "open", "#91", []], ic["chips"])
        self.assertEqual(ic["merged"]["head"], ["merge"])
        self.assertEqual(ic["passed"]["head"], ["check"])
        self.assertEqual(ic["merged"]["flow"]["nodes"], [
            ["build", "done", ["check"]], ["code", "done", ["check"]], ["behavior", "done", ["check"]], ["gate", "merged", ["merge"]],
        ], "rebase-only merged unit keeps its verified checks")
        self.assertEqual(ic["passed"]["flow"]["nodes"][3], ["gate", "pending", ["ring"]])

    def test_no_barrier_divider_and_no_fix_round_pills_outside_the_flow(self):
        ic = self.r["icons"]
        self.assertEqual(ic["barrier"], [])
        self.assertEqual(ic["roundPills"], [])
        for head in ic["heads"]:
            self.assertNotRegex(head, r"\b\d+/\d+\b|\u21bb")
        self.assertEqual(ic["merged"]["flow"]["pill"], "Retry 2")
        self.assertEqual((ic["merged"]["flow"]["retry"], ic["merged"]["flow"]["rail"]), ("muted", "verify"))
        self.assertEqual((ic["passed"]["flow"]["retry"], ic["passed"]["flow"]["rail"]), ("muted", "verify"))
        self.assertIn("Round history · 2 retries", ic["hist"])

    def test_flow_chart_is_a_vertical_grid_with_fixed_size_icons(self):
        f = self.r["icons"]["passed"]["flow"]
        self.assertEqual((f["type"], f["role"], f["retry"], f["held"]), ("div", "group", "muted", None))
        self.assertEqual([n[0] for n in f["nodes"]], ["build", "code", "behavior", "gate"])
        self.assertEqual(f["stretch"], ["0 0 10 100"], "only the Retry rail stretches")
        for cls, box in f["fixed"]:
            self.assertEqual(box, "0 0 12 12", cls)

    def test_flow_chart_reads_build_then_parallel_checks_then_gate(self):
        f = self.r["icons"]["passed"]["flow"]
        self.assertEqual(f["grid"], ["fc-vf-rail", "fc-vf-pill", "build", "fc-vf-link", "fc-vf-fork", "fc-vf-ai", "fc-vf-join", "gate"])
        self.assertEqual(f["ai"], ["code", "behavior"])
        self.assertEqual(f["checks"], 0, "no Automated Checks card without a deterministic_verify receipt")
        self.assertEqual(f["labels"], ["Build", "Code Check", "Behavior Check", "Merge Gate"])
        self.assertEqual(f["subs"], ["passed", "passed", "waiting"])
        self.assertEqual(self.r["icons"]["merged"]["flow"]["labels"], ["Build", "Code Check", "Behavior Check", "Merged"])

    def test_spotlight_rows_drop_phase_pills_and_name_parallel_verify_checks(self):
        g = self.r["gloss"]
        self.assertEqual(g["spot"], [
            {"id": "gd2", "title": "Code Check", "hover": "[verify:diff] omnim-ai/factonio#76", "tags": []},
            {"id": "gb2", "title": "Behavior Check", "hover": "[verify:blackbox] omnim-ai/factonio#76", "tags": []},
        ])
        self.assertEqual(g["spotCalm"], ["true", "true"])
        outside = {r["id"]: r for r in g["outside"]}
        # Framing-strip and expanded round-history cards keep the phase pill and the raw title.
        self.assertEqual(outside["gdef"]["tags"], [["define", "define"]])
        self.assertEqual(outside["gd1"]["tags"], [["verify-diff", "code check"]])
        self.assertEqual(outside["gd1"]["title"], "omnim-ai/factonio#76")
        self.assertEqual(outside["gi1"]["tags"], [["implement", "build"]])
        hist = {h[0]: h for h in g["hist"]}
        self.assertEqual(hist["gd1"][1], "CODE")
        self.assertEqual(hist["gd1"][2], "CODE · omnim-ai/factonio#76 · reject · superseded. Show details")
        self.assertEqual(hist["gi1"][1], "BUILD")

    def test_no_raw_ids_outside_an_open_card_drawer(self):
        ids = self.r["ids2"]
        self.assertTrue(ids["strips"])
        self.assertEqual(set(ids["strips"]), {"true"})
        self.assertEqual(ids["drawersOpen"], 0)
        self.assertEqual(ids["closed"], [])
        self.assertEqual(ids["openOutside"], [])
        for want in ("t_vpa01", "t_arc01", "vp_9d1e2f", "ar_5c0ffee1"):
            self.assertIn(want, ids["drawer"])

    def test_build_vocabulary_on_sidebar_surfaces_keeps_implement_wire_slugs(self):
        v = self.r["vocab"]
        self.assertEqual(v["head"], "#12 Building")
        self.assertEqual(v["unitAria"], ["PR #12, untitled, building, Retry 1"])
        self.assertEqual(v["flowAria"], "Pipeline: Build running; Code Check queued; Behavior Check queued; Merge Gate waiting; Retry 1")
        self.assertEqual(v["implNode"]["state"], "running")
        self.assertEqual(v["implNode"]["text"], "Build")
        kinds = {h["id"]: h for h in v["hist"]}
        self.assertEqual(kinds["bi1"]["kind"], "BUILD")
        self.assertEqual(kinds["bi1"]["aria"], "BUILD · Build. Show details")
        self.assertEqual(v["spotPhaseTags"], 0, "spotlight rows drop the redundant phase pill")
        self.assertEqual(v["spotTitle"], "build")
        self.assertEqual(v["options"], [["all", "All phases"], ["define", "Define"], ["design", "Design"], ["implement", "Build"], ["verify", "Verify"]])
        self.assertEqual(v["leaks"], [])
        self.assertEqual(v["filtered"]["stored"], "implement")
        self.assertEqual(v["filtered"]["value"], "implement")
        self.assertEqual(v["filtered"]["cards"], ["bi1", "bi2"])
        self.assertEqual(v["restored"], "implement")

    def test_private_barrier_strings_never_render(self):
        p = self.r["privacy"]
        self.assertEqual(p["collapsed"], [])
        self.assertEqual(p["expanded"], [])
        self.assertEqual(p["drawers"], [True, True, True])
        leak = p["leak"]
        self.assertEqual((leak["title"], leak["attr"]), ("build", "build"))
        self.assertEqual(leak["callouts"], ["needs input Blocked", "error Details withheld"])
        self.assertEqual(leak["summary"], "Details withheld")
        rej = p["rej"]
        self.assertEqual(rej["title"], "behavior check")
        self.assertEqual(rej["callouts"], ["rejected Details withheld"])
        self.assertEqual(sorted(rej["why"]), ["Clean why"])
        self.assertIn("Details withheld", rej["decisions"])
        clean = p["clean"]
        self.assertEqual((clean["title"], clean["attr"]), ("Clean title", "[implement] Clean title"))
        self.assertEqual(clean["callouts"], ["needs input Clean question?"])
        self.assertEqual(clean["summary"], "Clean summary")
        self.assertEqual(clean["why"], ["Clean why"])


def _ia_css() -> str:
    src = PLUGIN_JS.read_text(encoding="utf-8")
    start = src.index("/* Sidebar IA v2 (DESIGN.md")
    end = src.index("\n`", start)
    return src[start:end]


def _rule(css: str, selector: str) -> str:
    """All declarations of every rule whose selector list contains exactly ``selector``."""
    bodies = [
        body for sels, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
        if selector in (s.strip() for s in sels.split(","))
    ]
    if not bodies:
        raise AssertionError(f"missing rule {selector}")
    return " ".join(bodies)


class TestSidebarIaV2Styles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = PLUGIN_JS.read_text(encoding="utf-8")
        cls.css = _ia_css()

    def test_ia_css_uses_theme_tokens_only(self):
        self.assertNotRegex(self.css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.css, r"\b(rgb|rgba|hsl|hsla)\(")
        self.assertIn("--fc-sb-accent-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary))", self.css)

    def test_flow_svg_has_no_inline_paint_or_marker_ids(self):
        # The vertical pipeline block: the bundled pure/pipeline.ts words (VF_WORD .. flowAria) and the
        # UnitPipeline view module, each delimited by Bun's per-module `// desktop-src/...` banners.
        def module(path):
            start = self.src.index(f"// desktop-src/{path}\n")
            return self.src[start:self.src.index("\n// desktop-src/", start + 1)]
        words_src = module("pure/pipeline.ts")
        self.assertRegex(words_src, r"(?:const|var) VF_WORD\b")
        self.assertIn("function flowAria(", words_src)
        flow_src = words_src + module("views/sidebar/UnitPipeline.tsx")
        self.assertIn("function UnitPipeline(", flow_src)
        self.assertNotRegex(flow_src, r"\b(fill|stroke)\s*:\s*['\"]")
        self.assertNotIn("marker", flow_src)
        self.assertNotRegex(flow_src, r"\bid\s*:")
        self.assertNotRegex(flow_src, r"[\u21bb\u2713\u2715\u2717\u25cb]")

    def test_reduced_motion_disables_every_ia_animation(self):
        animated = set(re.findall(r"([.\w\-\[\]=\"\s]+?)\s*\{[^}]*\banimation:\s*fc-sb", self.css))
        self.assertTrue(animated, "expected IA v2 animations")
        rm = self.css[self.css.index("@media (prefers-reduced-motion: reduce)"):]
        for sel in (".fc-sb-spin", ".fc-vf-spin", '.fc-vf[data-retry="active"] .fc-vf-rail path'):
            self.assertRegex(rm, re.escape(sel) + r"\s*\{[^}]*animation:\s*none")
        for sel in animated:
            cls = re.findall(r"\.fc-(?:sb|vf)-[\w-]+", sel)[0]
            self.assertIn(cls, rm, f"{sel.strip()} animates without a reduced-motion fallback")

    def test_polish_retry_cues_are_amber(self):
        self.assertIn("var(--fc-sb-warn-text)", _rule(self.css, '.fc-vf[data-retry="active"] .fc-vf-pill'))
        self.assertRegex(self.src, r"['\"]fc-sb-tag fc-sb-fixtag['\"],\s*['\"]data-tone['\"]: ['\"]warn['\"]")
        self.assertIn("var(--fc-sb-warn)", _rule(self.css, '.fc-vf[data-retry="active"]'))
        self.assertIn("stroke: var(--rail-c)", _rule(self.css, '.fc-vf[data-retry="active"] .fc-vf-rail path'))

    def test_polish_publish_cta_is_solid_accent(self):
        pub = _rule(self.css, ".fc-sb .fc-sb-pub")
        self.assertIn("background: var(--ui-accent)", pub)
        self.assertIn("var(--ui-text-primary)", _rule(self.css, ".fc-sb-pub-note"))

    def test_removed_barrier_and_round_pill_styles_stay_gone(self):
        for sel in (".fc-sb-flow-barrier", ".fc-sb-round", ".fc-sb-prround"):
            self.assertNotIn(sel, self.css)
            self.assertNotIn(sel.lstrip("."), self.src)
        self.assertNotIn("BARRIER", self.src)
        self.assertNotIn("loopWarn", self.src)

    def test_vertical_flow_caps_wide_panes_without_scaling_type_or_icons(self):
        flow = _rule(self.css, ".fc-vf")
        for want in ("display: grid", "grid-template-columns: minmax(0, 1fr)", "max-width: 420px", "min-width: 0"):
            self.assertIn(want, flow)
        self.assertIn("grid-template-columns: 10px minmax(0, 1fr)", _rule(self.css, ".fc-vf[data-retry]"))
        self.assertIn("font-size: 11.5px", _rule(self.css, ".fc-vf-node"))
        self.assertIn("white-space: nowrap", _rule(self.css, ".fc-vf-l"))
        self.assertNotIn("ellipsis", _rule(self.css, ".fc-vf-l"), "Merged / Behavior Check never truncate")
        self.assertIn("width: 12px; height: 12px", _rule(self.css, ".fc-vf-node .fc-sb-i"))
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", _rule(self.css, ".fc-vf-ai"))
        self.assertIn("vector-effect: non-scaling-stroke", _rule(self.css, ".fc-vf-rail path"))
        self.assertIn("container: fc-unit / inline-size", _rule(self.css, ".fc-sb-unit-body"))
        self.assertIn("@container fc-unit (min-width: 400px)", self.css)

    def test_held_fork_and_automated_checks_card_use_status_tokens(self):
        self.assertIn("var(--dt-destructive) 65%", _rule(self.css, '.fc-vf[data-held="fail"] > .fc-vf-fork'))
        self.assertIn("var(--fc-sb-warn) 70%", _rule(self.css, '.fc-vf[data-held="pending"] > .fc-vf-fork'))
        self.assertIn("display: none", _rule(self.css, ".fc-vf[data-held] > .fc-vf-fork .fc-vf-head"))
        self.assertIn("border-style: dashed", _rule(self.css, '.fc-vf-node[data-state="held"]'))
        self.assertIn("var(--fc-sb-success-text)", _rule(self.css, '.fc-vf-node[data-state="fast"] .fc-vf-sub'))
        self.assertIn("var(--dt-destructive) 50%", _rule(self.css, '.fc-vf-checks[data-status="fail"]'))
        self.assertIn("var(--fc-sb-warn) 52%", _rule(self.css, '.fc-vf-checks[data-status="pending"]'))
        self.assertIn("border-style: dashed", _rule(self.css, '.fc-vf-checks[data-status="skipped"]'))
        for state in ("attention", "needs_input", "human"):
            self.assertIn("--fc-sb-unit-bg: color-mix(in srgb,", _rule(self.css, f'.fc-sb-unit[data-state="{state}"]'))
        self.assertIn("min-width: 48px", _rule(self.css, ".fc-sb-hrow .fc-sb-k"))
        self.assertNotIn(".fc-sb-flow", self.css)

    def test_calm_running_cues_never_animate(self):
        calm = _rule(self.css, '.fc-sb-dot[data-status="running"][data-calm="true"]')
        self.assertIn("animation: none", calm)
        self.assertIn("background: var(--ui-accent)", calm)
        self.assertIn("animation: none", _rule(self.css, '.fc-sb-unit[data-open="true"] .fc-sb-spot .fc-sb-dot[data-status="running"]'))
        self.assertIn("animation: none", _rule(self.css, ".fc-sb-rdot"))

    def test_git_merge_icon_is_a_12px_stroke_svg(self):
        self.assertRegex(self.src, r"merge: ['\"]M3 10\.5V4\.5a4\.5 4\.5 0 0 0 4\.5 4\.5")
        self.assertRegex(self.src, r"['\"]data-icon['\"]: name\b")
        self.assertIn("width: 12px; height: 12px", _rule(self.css, 'svg.fc-sb-i[data-icon="merge"]'))

    def test_polish_narrow_pane_branch_cap_and_short_panel_summary(self):
        self.assertIn("max-width: 38%", _rule(self.css, ".fc-sb-branch"))
        self.assertIn("text-overflow: ellipsis", _rule(self.css, ".fc-sb-branch"))
        self.assertRegex(self.src, r"return ['\"]Vendors disagree['\"]")
        self.assertNotIn("Diff check · Vendors disagree", self.src)

    def test_polish_superseded_history_rows_use_muted_x_icon(self):
        self.assertRegex(self.src, r"sup \? (?:/\* @__PURE__ \*/ )?jsx\d*\(SbIcon, \{\s*name: ['\"]x['\"],\s*className: ['\"]fc-sb-i--sup['\"]\s*\}")
        self.assertIn("var(--ui-text-tertiary)", _rule(self.css, ".fc-sb-i--sup"))


if __name__ == "__main__":
    unittest.main()
