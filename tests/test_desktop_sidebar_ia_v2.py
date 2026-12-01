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

// --- unit boundary: a pre-PR next unit never folds into the previous unit's PR ---------------
{
  const prev = card('u2', 'implement', { unit: 'unit-2', pr: pr(123), at: 1 })
  const next = card('u3', 'implement', { unit: 'unit-3', status: 'running', parents: ['u2'], at: 2 })
  const retry = card('r2', 'implement', { unit: ' Unit-2 ', status: 'running', parents: ['u2'], at: 3 })
  const legacy = card('l3', 'implement', { status: 'running', parents: ['l2'], at: 4 })
  const legacyPrev = card('l2', 'implement', { local_target: { branch: 'feat/2' }, at: 0 })
  const cards = [prev, next, retry, legacy, legacyPrev]
  const byId = new Map(cards.map(c => [c.id, c]))
  out.unitBoundary = Object.fromEntries(cards.map(c => [c.id, P.deliveryUnitKey(c, byId)]))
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

    def test_unit_slug_boundary_keeps_sequential_pre_pr_units_apart(self):
        self.assertEqual(
            self.r["unitBoundary"],
            {"u2": "pr:acme/api#123", "u3": "card:u3", "r2": "pr:acme/api#123", "l3": "card:l3", "l2": "local:feat/2"},
        )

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
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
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
  const seen = new Set()
  const stageCards = stage => { tree = selectStage(m, tree, 0, stage); const u = unitsOf(tree)[0]; u.cards.forEach(id => seen.add(id)); return [u.stage, u.cards] }
  R.spot = { initial: unitsOf(tree)[0].stage, flow: unitsOf(tree)[0].flow }
  R.spot.stages = Object.fromEntries(['build', 'code', 'behavior', 'gate'].map(s => [s, stageCards(s)]))
  tree = selectStage(m, tree, 0, 'history')
  tree = expandDisclosures(m, tree)
  const unit = find(tree, n => n.props.className === 'fc-sb-unit')
  R.spot.history = findAll(unit.node, n => n.props.className === 'fc-sb-rgroup').map(g => [normText(find(g.node, n => n.type === 'h4').node), findAll(g.node, isCardNode).map(r => r.node.props['data-id'])])
  R.spot.history.forEach(([, ids]) => ids.forEach(id => seen.add(id)))
  R.spot.parity = [...seen].sort()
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
  let tree = expandDisclosures(m, m.render())
  // Open a detail strip on every unit, so each unit's strip id is in the tree too.
  const n = findAll(tree, x => x.props.className === 'fc-sb-unit').length
  for (let i = 0; i < n; i++) tree = selectStage(m, tree, i, 'build')
  const ids = findAll(tree, n => typeof n.props.id === 'string').map(h => h.node.props.id)
  const dup = ids.filter((id, i) => ids.indexOf(id) !== i)
  const controls = []
  for (const s of findAll(tree, n => n.type === 'section')) {
    const own = findAll(s.node, n => typeof n.props.id === 'string').map(h => h.node.props.id)
    for (const h of findAll(s.node, n => (n.props['aria-expanded'] === 'true' || n.props['aria-pressed'] === 'true') && n.props['aria-controls'])) {
      const id = h.node.props['aria-controls']
      controls.push({ id, inSection: own.filter(x => x === id).length, global: ids.filter(x => x === id).length })
    }
  }
  R.ids = { count: ids.length, dup, controls, units: findAll(tree, n => n.props['data-action'] === 'toggle-unit').length, details: findAll(tree, n => n.props.className === 'fc-sb-detail').length }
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
  let tree = expandDisclosures(m, m.render())
  const nUnits = findAll(tree, x => x.props.className === 'fc-sb-unit').length
  for (let i = 0; i < nUnits; i++) tree = selectStage(m, tree, i, 'build')
  const ids = findAll(tree, n => typeof n.props.id === 'string').map(h => h.node.props.id)
  const count = id => ids.filter(x => x === id).length
  const buttons = findAll(tree, n => typeof n.props['aria-controls'] === 'string')
  R.inj = {
    dup: [...new Set(ids.filter((id, i) => ids.indexOf(id) !== i))],
    units: findAll(tree, n => n.props['data-action'] === 'toggle-unit').length,
    details: findAll(tree, n => n.props.className === 'fc-sb-detail').length,
    frames: findAll(tree, n => n.props['data-action'] === 'toggle-frame').length,
    collapsed: buttons.filter(h => DISCLOSURES.includes(h.node.props['data-action']) && h.node.props['aria-expanded'] === 'false').map(h => h.node.props['aria-controls']),
    controls: buttons.filter(h => h.node.props['aria-expanded'] === 'true' || h.node.props['aria-pressed'] === 'true').map(h => [h.node.props['aria-controls'], count(h.node.props['aria-controls'])]),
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
  const art = id => find(tree, n => n.type === 'article' && n.props['data-id'] === id)
  // One detail strip per unit: open each card's drawer and read it before revealing the next.
  const card = id => ({
    title: normText(find(art(id).node, n => n.type === 'h4').node),
    attr: find(art(id).node, n => n.type === 'h4').node.props.title,
    callouts: findAll(art(id).node, n => n.props.className === 'fc-sb-callout').map(h => normText(h.node)),
    summary: (() => { const s = find(art(id).node, n => n.props['data-field'] === 'summary'); return s ? normText(s.node) : null })(),
    why: findAll(art(id).node, n => n.props.className === 'fc-sb-trail-why').map(h => normText(h.node)),
    decisions: findAll(art(id).node, n => n.props.className === 'fc-sb-trail-title').map(h => normText(h.node)),
  })
  R.privacy.expanded = []
  R.privacy.drawers = []
  for (const [key, id] of [['leak', 't_leak'], ['rej', 't_rej'], ['clean', 't_clean']]) {
    tree = openDrawer(m, tree, id)
    R.privacy.expanded.push(...leaks(tree))
    R.privacy.drawers.push(!!find(art(id).node, n => n.type === 'dl'))
    R.privacy[key] = card(id)
  }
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
    const git = head && find(head.node, n => n.props.className === 'fc-sb-git')
    const unit = unitsOf(u.node)[0]
    return {
      tenant: s.tenant,
      wsState: s.state,
      wsExpanded: s.expanded,
      unit: head ? {
        expanded: head.node.props['aria-expanded'],
        badge: normText(find(head.node, n => n.props.className === 'fc-sb-badge').node),
        badgeTone: find(head.node, n => n.props.className === 'fc-sb-badge').node.props['data-tone'],
        git: git ? [git.node.props['data-git'], git.node.props['data-tone']] : null,
        state: find(u.node, n => n.props.className === 'fc-sb-unit').node.props['data-state'],
        flow: (unit || {}).flow || null,
        stage: (unit || {}).stage || null,
        marks: findAll(u.node, n => n.props.className === 'fc-vf-mark').map(h => [normText(h.node), h.node.props['data-tone']]),
      } : null,
    }
  })
  // The panel strip lives in the Code stage's detail strip: select it on every open unit and read it.
  const panels = (m, tree) => {
    const n = findAll(tree, x => x.props.className === 'fc-sb-unit').length
    for (let i = 0; i < n; i++) {
      if (unitNode(tree, i).node.props['data-open'] === 'true') tree = selectStage(m, tree, i, 'code')
    }
    return Object.fromEntries(findAll(tree, x => x.type === 'section').map(s => [s.node.props['data-tenant'], {
      // The full strip or, when every lane card renders above it, its flat inline footer.
      panelStrip: !!find(s.node, n => String(n.props.className || '').split(' ').some(c => c === 'fc-sb-panel' || c === 'fc-sb-panel-foot')),
      panelIds: findAll(s.node, n => typeof n.props['data-panel'] === 'string').map(h => h.node.props['data-panel']),
    }]))
  }
  // Opens only collapsed workstreams, so unit default (auto-collapse) state stays observable.
  const openWs = (m, tree) => { for (let i = 0; i < 20; i++) { const h = find(tree, n => n.props['data-action'] === 'toggle-ws' && n.props['aria-expanded'] === 'false'); if (!h) break; fire(h); tree = m.render() } return tree }
  const cases = { absent: () => [], unknown: (T, k) => [rec(T, k, 'maybe')], pass: (T, k) => [rec(T, k, 'pass')] }
  R.unitPanel = {}
  for (const [name, rows] of Object.entries(cases)) {
    const cards = [...unitWs(`acme-api-pr-${name}`, 'pr'), ...unitWs(`acme-api-local-${name}`, 'local')]
    const decisions = [...rows(`acme-api-pr-${name}`, 'pr'), ...rows(`acme-api-local-${name}`, 'local')]
    const m = mount(cards, decisions)
    const first = read(m.render())
    const opened = read(openWs(m, m.render()))
    R.unitPanel[name] = { initial: first, opened, panels: panels(m, m.render()) }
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
    R.successive[name] = { initial: first, opened, panel: panels(m, m.render())[T], newId: `vp_new${T.length}` }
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
  // Running cues: the tile's 1px sweep + breathing dot only; never a rotating spinner.
  const live = node => ({
    sweeps: findAll(node, n => n.props.className === 'fc-vf-sweep').length,
    spins: findAll(node, n => /(?:^|\s)fc-(?:sb-|vf-)?spin(?:\s|$)/.test(String(n.props.className || ''))).length,
    runTiles: findAll(node, n => n.props.className === 'fc-vf-tile' && n.props['data-tone'] === 'run').map(h => h.node.props['data-node']),
  })
  const unitView = tree => {
    const u = find(tree, n => n.props.className === 'fc-sb-unit').node
    const head = find(u, n => n.props.className === 'fc-sb-unit-head').node
    const git = find(head, n => n.props.className === 'fc-sb-git').node
    return { open: u.props['data-open'], unit: live(u), head: live(head), git: [git.props['data-git'], git.props['data-tone']], badge: normText(find(head, n => n.props.className === 'fc-sb-badge').node) }
  }
  let tree = m.render()
  R.spinner = { expanded: unitView(tree) }
  tree = selectStage(m, tree, 0, 'code')
  R.spinner.spotDots = findAll(find(tree, n => n.props.className === 'fc-sb-detail').node, n => n.props.className === 'fc-sb-dot').map(h => [h.node.props['data-status'], h.node.props['data-calm'] ?? null, h.node.props['aria-label']])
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
  const gitOf = node => { const g = find(node, n => n.props.className === 'fc-sb-git'); return g ? [g.node.props['data-git'], g.node.props['data-tone']] : null }
  const byUnit = n => find(tree, x => x.props.className === 'fc-sb-unit' && x.props['data-unit'] === `pr:acme/api#${n}`).node
  const flowOf = u => {
    const f = find(u, n => n.props.className === 'fc-vf').node
    const retry = find(f, n => n.props.className === 'fc-vf-retry')
    return {
      type: f.type, role: f.props.role, retry: f.props['data-retry'] ?? null, held: f.props['data-held'] ?? null,
      nodes: findAll(f, n => typeof n.props['data-node'] === 'string').map(h => [h.node.props['data-node'], h.node.props['data-state'], h.node.props['data-tone']]),
      chip: retry ? normText(retry.node) : null,
      grid: (Array.isArray(f.props.children) ? f.props.children : []).filter(Boolean).map(ch => ch.props['data-node'] || ch.props.className),
      split: findAll(find(f, n => n.props.className === 'fc-vf-split').node, n => typeof n.props['data-node'] === 'string').map(h => h.node.props['data-node']),
      checks: findAll(f, n => String(n.props.className || '').split(' ').includes('fc-vf-checks')).length,
      labels: findAll(f, n => n.props.className === 'fc-vf-l').map(h => normText(h.node)),
      subs: findAll(f, n => String(n.props.className || '').split(' ').includes('fc-vf-sub')).map(h => normText(h.node)),
      gate: gitOf(find(f, n => n.props['data-node'] === 'gate').node),
      svgs: findAll(f, n => n.type === 'svg').map(h => [h.node.props.className, h.node.props.viewBox]),
    }
  }
  const headGit = n => gitOf(find(byUnit(n), x => x.props.className === 'fc-sb-unit-head').node)
  const classes = findAll(tree, n => typeof n.props.className === 'string').flatMap(h => h.node.props.className.split(' '))
  R.icons = {
    merged: { head: headGit(90), flow: flowOf(byUnit(90)) }, passed: { head: headGit(91), flow: flowOf(byUnit(91)) },
    barrier: strings(tree).filter(s => /barrier/i.test(s)),
    roundPills: classes.filter(k => k === 'fc-sb-round' || k === 'fc-sb-prround'),
    heads: findAll(tree, n => n.props.className === 'fc-sb-unit-head').map(h => normText(h.node)),
  }
  const t2 = selectStage(m, tree, 'pr:acme/api#90', 'history')
  R.icons.hist = findAll(t2, n => n.props.className === 'fc-sb-detail').map(h => normText(find(h.node, x => x.props.className === 'fc-sb-detail-t').node))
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
  const m = mountPane({ storage, focused: 'sess_demo' })
  const tree = expandDisclosures(m, selectStage(m, expandDisclosures(m, m.render()), 0, 'build'))
  const unit = find(tree, n => n.props.className === 'fc-sb-unit').node
  const flow = find(unit, n => n.props.className === 'fc-vf').node
  const spot = find(unit, n => n.type === 'article' && n.props['data-id'] === 'bi2').node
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
    hist: findAll(find(expandDisclosures(m, selectStage(m, tree, 0, 'history')), n => n.props.className === 'fc-sb-unit').node, n => n.props.className === 'fc-sb-hrow').map(h => {
      const b = find(h.node, n => typeof n.props['aria-label'] === 'string').node
      return { id: h.node.props['data-id'], kind: normText(find(h.node, n => n.props.className === 'fc-sb-k').node), aria: b.props['aria-label'] }
    }),
    spotPhaseTags: findAll(spot, n => typeof n.props['data-phase'] === 'string').length,
    spotTitle: normText(find(spot, n => n.type === 'h4').node),
    // Raw Kanban card titles (`[implement] ...`) are backend prose and stay verbatim in tooltips.
    leaks: textNodes(tree).filter(t => !cards.some(k => k.title === t) && /\bimpl(ement(ing|ation|er)?)?\b/i.test(t)),
  }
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
  let tree = expandDisclosures(m, m.render(), { cards: true })
  const row = h => {
    const h4 = find(h.node, n => n.type === 'h4').node
    const tags = findAll(h.node, n => typeof n.props['data-phase'] === 'string').map(t => [t.node.props['data-phase'], normText(t.node)])
    return { id: h.node.props['data-id'], title: normText(h4), hover: h4.props.title, tags }
  }
  // Stage detail strips (the A2 spotlight): the Code and Behavior tiles' current-round cards.
  const detailRows = stage => {
    tree = selectStage(m, tree, 0, stage)
    const d = find(tree, n => n.props.className === 'fc-sb-detail').node
    return { rows: findAll(d, n => n.type === 'article').map(row), calm: findAll(d, n => n.props.className === 'fc-sb-dot').map(h => h.node.props['data-calm'] ?? null) }
  }
  const code = detailRows('code')
  const behavior = detailRows('behavior')
  tree = expandDisclosures(m, selectStage(m, tree, 0, 'history'), { cards: true })
  const spotIds = new Set([...code.rows, ...behavior.rows].map(r => r.id))
  R.gloss = {
    spot: [...code.rows, ...behavior.rows],
    spotCalm: [...code.calm, ...behavior.calm],
    outside: findAll(tree, n => n.type === 'article').filter(h => !spotIds.has(h.node.props['data-id'])).map(row),
    histKinds: findAll(tree, n => n.props.className === 'fc-sb-k').map(h => normText(h.node)),
  }
  const m2 = mount(cards)
  const collapsedHist = expandDisclosures(m2, selectStage(m2, expandDisclosures(m2, m2.render()), 0, 'history'))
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

    def test_stage_detail_strips_hold_only_current_round_cards(self):
        s = self.r["spot"]
        # A running unit stays calm: no detail strip opens by itself.
        self.assertIsNone(s["initial"])
        self.assertIn("Build Running; Code Check Queued; Behavior Check Queued", s["flow"])
        self.assertEqual(s["stages"], {"build": ["build", ["i2"]], "code": ["code", []], "behavior": ["behavior", []], "gate": ["gate", []]})
        # Earlier rounds live only in round history, grouped by round.
        self.assertEqual(s["history"], [["Round 1", ["i1", "d1", "b1"]]])
        self.assertEqual(s["parity"], ["b1", "d1", "i1", "i2"], "every card stays reachable from the spine")

    def test_flow_reports_panel_pass_only_with_recorded_consensus(self):
        p = self.r["panelFlow"]
        self.assertIn("Code Check Queued", p["unrecorded"])
        self.assertNotIn("Code Check Passed", p["unrecorded"])
        self.assertIn("Code Check Passed", p["recorded"])

    def test_disclosure_ids_are_unique_across_initiatives(self):
        ids = self.r["ids"]
        self.assertEqual(ids["dup"], [])
        self.assertEqual((ids["units"], ids["details"]), (4, 4))
        self.assertTrue(ids["controls"])
        for ctl in ids["controls"]:
            self.assertEqual((ctl["inSection"], ctl["global"]), (1, 1), ctl)

    def test_disclosure_ids_are_injective_for_lossy_branch_and_tenant_tuples(self):
        inj = self.r["inj"]
        self.assertEqual(inj["dup"], [])
        self.assertEqual((inj["units"], inj["details"], inj["frames"]), (12, 12, 3))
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
                    self.assertEqual(u["badge"], "Pending")
                    self.assertEqual(u["git"][1], "muted", "never the green done tone")
                    self.assertEqual(u["expanded"], "true")
                    self.assertIn("Code Check Queued", u["flow"])
                    self.assertNotIn("Code Check Passed", u["flow"])
                    gate = "Publish PR Waiting" if "-local-" in ws["tenant"] else "Merge Gate Waiting"
                    self.assertIn(gate, u["flow"])
                    # Lane glyphs on the Code tile; the panel strip opens in the Code detail strip.
                    self.assertEqual(u["marks"], [["anthropic ✓", "ok"], ["openai ✓", "ok"]])
                    self.assertTrue(up[case]["panels"][ws["tenant"]]["panelStrip"])

    def test_recorded_panel_pass_unit_header_passes_and_pr_unit_collapses(self):
        p = self.r["unitPanel"]["pass"]
        by = {ws["tenant"]: ws for ws in p["opened"]}
        pr = by["acme-api-pr-pass"]["unit"]
        self.assertEqual((pr["state"], pr["badge"], pr["git"], pr["expanded"]), ("done", "Passed", ["pr", "ok"], "false"))
        self.assertIsNone(pr["flow"])  # folded: the spine is not mounted
        init = {ws["tenant"]: ws for ws in p["initial"]}
        self.assertEqual(init["acme-api-pr-pass"]["wsExpanded"], "false")  # completed initiative collapses
        loc = by["acme-api-local-pass"]["unit"]
        # Ready to publish: the amber human-action tone on badge and branch icon, never green.
        self.assertEqual((loc["state"], loc["badge"], loc["badgeTone"], loc["git"], loc["expanded"]), ("human", "Ready to publish", "warn", ["branch", "warn"], "true"))
        self.assertIn("Code Check Passed", loc["flow"])
        self.assertIn("Publish PR Ready", loc["flow"])
        self.assertEqual(loc["stage"], "gate", "the Publish PR stage opens its detail strip by itself")

    def test_superseded_same_phase_panel_never_holds_rendered_unit(self):
        for case in ("reject-pass", "inconclusive-pass", "pending-pass"):
            r = self.r["successive"][case]
            with self.subTest(case=case):
                self.assertEqual((r["initial"]["wsState"], r["initial"]["wsExpanded"]), ("completed", "false"))
                u = r["opened"]["unit"]
                self.assertEqual((u["state"], u["badge"], u["git"], u["expanded"]), ("done", "Passed", ["pr", "ok"], "false"))

    def test_governing_same_phase_panel_fails_closed_rendered(self):
        for case, badge, tone, stage in (("reject-pending", "Pending", "muted", None), ("reject-reject", "Rejected", "bad", "code")):
            r = self.r["successive"][case]
            with self.subTest(case=case):
                self.assertNotEqual(r["initial"]["wsState"], "completed")
                self.assertEqual(r["initial"]["wsExpanded"], "true")
                u = r["initial"]["unit"]
                self.assertEqual((u["badge"], u["expanded"], u["git"][1]), (badge, "true", tone))
                self.assertNotEqual(u["state"], "done")
                # A rejected Code Check opens its own detail strip; a pending one stays calm.
                self.assertEqual(u["stage"], stage)
                self.assertEqual(r["panel"]["panelIds"], [r["newId"]])  # the strip shows the governing panel only

    def test_running_unit_uses_one_calm_sweep_and_no_spinner(self):
        e = self.r["spinner"]["expanded"]
        self.assertEqual(e["open"], "true")
        # Only the running Code tile animates (1px sweep + breathing dot); nothing rotates.
        self.assertEqual(e["unit"], {"sweeps": 1, "spins": 0, "runTiles": ["code"]})
        self.assertEqual((e["git"], e["badge"]), (["pr", "run"], "Verifying"))
        self.assertIn(["running", "true", "Status: running"], self.r["spinner"]["spotDots"], "calm detail-strip dot keeps its status label")

    def test_folded_running_unit_reads_running_from_its_git_icon_and_badge(self):
        c = self.r["spinner"]["collapsed"]
        self.assertEqual(c["open"], "false")
        self.assertEqual(c["unit"], {"sweeps": 0, "spins": 0, "runTiles": []})
        self.assertEqual((c["git"], c["badge"]), (["pr", "run"], "Verifying"))

    def test_merged_states_use_git_merge_icon_and_done_stages_stay_green(self):
        ic = self.r["icons"]
        self.assertEqual(ic["merged"]["head"], ["merge", "ok"])
        self.assertEqual(ic["passed"]["head"], ["pr", "ok"])
        self.assertEqual(ic["merged"]["flow"]["nodes"], [
            ["build", "done", "ok"], ["code", "done", "ok"], ["behavior", "done", "ok"], ["gate", "merged", "ok"],
        ], "rebase-only merged unit keeps its verified checks")
        self.assertEqual(ic["merged"]["flow"]["gate"], ["merge", "ok"])
        self.assertEqual(ic["passed"]["flow"]["nodes"][3], ["gate", "pending", "wait"])
        self.assertEqual(ic["passed"]["flow"]["gate"], ["pr", "muted"])

    def test_no_barrier_divider_and_retry_count_lives_only_on_the_build_chip(self):
        ic = self.r["icons"]
        self.assertEqual(ic["barrier"], [])
        self.assertEqual(ic["roundPills"], [])
        for head in ic["heads"]:
            self.assertNotRegex(head, r"\b\d+/\d+\b|\u21bb")
        self.assertEqual(ic["merged"]["flow"]["chip"], "↻ 2")
        self.assertEqual(ic["passed"]["flow"]["chip"], "↻ 1")
        self.assertEqual(ic["merged"]["flow"]["retry"], "muted")
        self.assertEqual(ic["hist"], ["Retry 2"])

    def test_spine_reads_build_then_parallel_split_then_gate(self):
        f = self.r["icons"]["passed"]["flow"]
        self.assertEqual((f["type"], f["role"], f["retry"], f["held"]), ("div", "group", "muted", None))
        self.assertEqual(f["grid"], ["build", "fc-vf-split", "gate"])
        self.assertEqual(f["split"], ["code", "behavior"])
        self.assertEqual(f["checks"], 0, "no Automated Checks stage without a deterministic_verify receipt")
        self.assertEqual(f["labels"], ["Build", "Code", "Behavior", "Merge Gate"])
        self.assertEqual(f["subs"], ["Waiting"])
        self.assertEqual(self.r["icons"]["merged"]["flow"]["labels"], ["Build", "Code", "Behavior", "Merged"])
        # The only SVG on the spine is the 16px semantic Git icon on the gate stage.
        self.assertEqual(f["svgs"], [["fc-sb-git", "0 0 16 16"]])

    def test_detail_rows_drop_phase_pills_and_name_parallel_verify_checks(self):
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
        # An untitled unit shows its ref once.
        self.assertEqual(v["head"], "#12 Building")
        self.assertEqual(v["unitAria"], ["PR #12, untitled, building, Retry 1"])
        self.assertEqual(v["flowAria"], "Pipeline: Build Running; Code Check Queued; Behavior Check Queued; Merge Gate Waiting; Retry 1")
        self.assertEqual(v["implNode"], {"state": "running", "text": "Build ↻ 1"})
        kinds = {h["id"]: h for h in v["hist"]}
        self.assertEqual(kinds["bi1"]["kind"], "BUILD")
        self.assertEqual(kinds["bi1"]["aria"], "BUILD · Build. Show details")
        self.assertEqual(v["spotPhaseTags"], 0, "detail rows drop the redundant phase pill")
        self.assertEqual(v["spotTitle"], "build")
        self.assertEqual(v["leaks"], [])

    def test_private_barrier_strings_never_render(self):
        p = self.r["privacy"]
        self.assertEqual(p["collapsed"], [])
        self.assertEqual(p["expanded"], [])
        self.assertEqual(p["drawers"], [True, True, True])
        leak = p["leak"]
        self.assertEqual((leak["title"], leak["attr"]), ("build", "build"))
        self.assertEqual(leak["callouts"], ["Needs reply Blocked", "Error Details withheld"])
        self.assertEqual(leak["summary"], "Details withheld")
        rej = p["rej"]
        self.assertEqual(rej["title"], "behavior check")
        self.assertEqual(rej["callouts"], ["Rejected Details withheld"])
        self.assertEqual(sorted(rej["why"]), ["Clean why"])
        self.assertIn("Details withheld", rej["decisions"])
        clean = p["clean"]
        self.assertEqual((clean["title"], clean["attr"]), ("Clean title", "[implement] Clean title"))
        self.assertEqual(clean["callouts"], ["Needs reply Clean question?"])
        self.assertEqual(clean["summary"], "Clean summary")
        self.assertEqual(clean["why"], ["Clean why"])


def _ia_css() -> str:
    src = PLUGIN_JS.read_text(encoding="utf-8")
    start = src.index("/* Sidebar A2 Calm Signal Spine (DESIGN.md")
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


def _container(css: str, query: str) -> str:
    """The body of one ``@container`` block (one level of nested rules)."""
    start = css.index(query)
    depth, i = 0, css.index("{", start)
    for j in range(i, len(css)):
        depth += {"{": 1, "}": -1}.get(css[j], 0)
        if depth == 0:
            return css[i + 1 : j]
    raise AssertionError(f"unterminated {query}")


class TestSidebarIaV2Styles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = PLUGIN_JS.read_text(encoding="utf-8")
        cls.css = _ia_css()
        cls.sheet = cls.src[cls.src.index("var STYLES = `") :]

    def test_ia_css_uses_theme_tokens_only(self):
        self.assertNotRegex(self.css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.css, r"\b(rgb|rgba|hsl|hsla)\(")
        self.assertIn("--fc-sb-accent-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary))", self.css)
        for tone, token in (("ok", "var(--ui-success)"), ("bad", "var(--dt-destructive)"), ("warn", "var(--fc-sb-warn)"), ("run", "var(--fc-sb-run)")):
            self.assertIn(f"--fc-tone: {token}", _rule(self.css, f'.fc-sb [data-tone="{tone}"]'))

    def test_spine_source_has_no_inline_paint_marker_ids_or_glyph_literals(self):
        # pure/pipeline.ts words + the UnitPipeline view, each delimited by Bun's module banners.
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
        # Retry chip and lane glyphs come from the pure core (retryChip / laneMarks), never inline.
        self.assertNotRegex(flow_src, r"[\u21bb\u2713\u2715\u2717\u25cb]")

    def test_reduced_motion_disables_every_sidebar_animation(self):
        animated = set(re.findall(r"([^{}]+?)\s*\{[^}]*\banimation:\s*fc-sb", self.css))
        self.assertTrue(animated, "expected spine animations")
        rm = self.css[self.css.index("@media (prefers-reduced-motion: reduce)"):]
        for sel in (".fc-sb .fc-vf-stage::before", ".fc-sb .fc-vf-tile::before", ".fc-sb .fc-vf-dot", ".fc-sb .fc-sb-sdot", ".fc-sb .fc-vf-sweep::after"):
            self.assertIn(sel, rm)
        self.assertRegex(rm, r"\.fc-sb \.fc-sb-dot\[data-status=\"running\"\] \{[^}]*animation: none")
        for sel in animated:
            for cls in re.findall(r"\.fc-(?:sb|vf)-[\w-]+", sel):
                if cls in (".fc-sb-sdot", ".fc-vf-dot", ".fc-vf-stage", ".fc-vf-split", ".fc-vf-tile", ".fc-vf-sweep", ".fc-sb-dot"):
                    self.assertIn(cls, rm, f"{sel.strip()} animates without a reduced-motion fallback")

    def test_spine_is_a_static_hairline_without_glow_or_pulse_rings(self):
        rail = _rule(self.css, ".fc-vf::before")
        self.assertIn("width: 1.5px", rail)
        self.assertNotIn("animation", rail)
        self.assertNotIn("box-shadow", rail)
        self.assertNotRegex(self.css, r"\.fc-vf[^{}]*\{[^}]*box-shadow: 0 0 \d", "no glow halos on the spine")
        dot = _rule(self.css, ".fc-vf-stage::before")
        self.assertIn("border-radius: 999px", dot)
        self.assertNotIn("box-shadow", dot)

    def test_code_behavior_tiles_and_running_sweep(self):
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr))", _rule(self.css, ".fc-vf-split"))
        tile = _rule(self.css, ".fc-vf-tile")
        self.assertIn("border-left: 2.5px solid var(--fc-tone, var(--ui-stroke-secondary))", tile)
        self.assertIn("height: 1px", _rule(self.css, ".fc-vf-sweep"))
        self.assertIn("animation: fc-sb-sweep", _rule(self.css, ".fc-vf-sweep::after"))
        self.assertIn("color: var(--fc-tone, var(--ui-text-secondary))", _rule(self.css, ".fc-vf-mark b"))

    def test_narrow_pane_stacks_tiles_with_a_spine_dot_per_tile(self):
        narrow = _container(self.css, "@container fc-sb (max-width: 270px)")
        self.assertIn("grid-template-columns: minmax(0, 1fr)", _rule(narrow, ".fc-vf-split"))
        self.assertIn("display: none", _rule(narrow, ".fc-vf-split::before"), "no floating dot in the gap")
        per_tile = _rule(narrow, ".fc-vf-tile::before")
        self.assertIn("top: 50%", per_tile)
        self.assertIn("border-radius: 999px", per_tile)

    def test_expanded_unit_header_stacks_a_two_line_title_at_380px(self):
        q = _container(self.css, "@container fc-sb (max-width: 380px)")
        self.assertIn("-webkit-line-clamp: 2", _rule(q, '.fc-sb-unit[data-open="true"] .fc-sb-unit-title'))
        self.assertIn("flex-direction: column", _rule(q, '.fc-sb-unit[data-open="true"] .fc-sb-unit-main'))

    def test_compact_header_hides_dashboard_label_at_270px(self):
        self.assertIn("@container fc-sb (max-width: 270px) { .fc-sb-dash-l { display: none; } }", self.sheet)
        self.assertIn("background: var(--fc-sb-warn, var(--fc-warn))", _rule(self.sheet, ".fc-sb-hot"))

    def test_retry_chip_is_amber_and_muted_once_resolved(self):
        chip = _rule(self.css, ".fc-vf-retry")
        self.assertIn("var(--fc-sb-warn-text)", chip)
        self.assertIn("var(--fc-sb-warn) 12%", chip)
        self.assertIn("var(--ui-text-secondary)", _rule(self.css, '.fc-vf-retry[data-state="muted"]'))

    def test_publish_cta_is_solid_accent_with_accent_free_disabled_state(self):
        pub = _rule(self.css, ".fc-sb .fc-sb-btn.fc-sb-btn--primary")
        self.assertIn("background: var(--ui-accent)", pub)
        self.assertIn("color: var(--ui-on-accent, var(--ui-bg-chrome))", pub)
        off = _rule(self.css, ".fc-sb .fc-sb-btn.fc-sb-btn--primary:disabled")
        self.assertNotIn("accent", off)
        self.assertIn("var(--ui-text-primary)", _rule(self.css, ".fc-sb-pub-note"))

    def test_removed_ia_v2_styles_stay_gone(self):
        for sel in (".fc-sb-flow-barrier", ".fc-sb-round", ".fc-sb-prround", ".fc-sb-stat", ".fc-sb-rdot", ".fc-vf-spin", ".fc-vf-rail", ".fc-sb-ws-labelrow", ".fc-sb-report"):
            self.assertNotIn(sel + " ", self.sheet)
            self.assertNotIn(sel + "{", self.sheet)
        self.assertNotIn("BARRIER", self.src)
        self.assertNotIn("loopWarn", self.src)

    def test_held_checks_use_status_tokens(self):
        self.assertIn("var(--dt-destructive) 65%", _rule(self.css, '.fc-vf[data-held="fail"] .fc-vf-split::before'))
        self.assertIn("var(--fc-sb-warn) 70%", _rule(self.css, '.fc-vf[data-held="pending"] .fc-vf-split::before'))
        self.assertIn("border-style: dashed", _rule(self.css, '.fc-vf-tile[data-state="held"]'))
        self.assertIn("var(--dt-destructive)", _rule(self.css, '.fc-vf-ck[data-state="fail"] .fc-sb-i'))
        self.assertIn("var(--fc-sb-accent-text)", _rule(self.css, '.fc-vf-ck[data-state="pending"] .fc-sb-i'))
        # Only failing and pending pillars are tinted; the card itself never washes red.
        self.assertIn("var(--dt-destructive) 8%", _rule(self.css, '.fc-vf-ck[data-state="fail"]'))
        self.assertIn("var(--fc-sb-run) 7%", _rule(self.css, '.fc-vf-ck[data-state="pending"]'))
        for sel in ('.fc-vf-checks', '.fc-vf-ck[data-state="pass"]', '.fc-vf-ck[data-state="skipped"]'):
            self.assertNotRegex(" ".join(b for s, b in re.findall(r"([^{}]+)\{([^{}]*)\}", self.css) if sel in (x.strip() for x in s.split(","))), r"background:")

    def test_calm_running_dots_breathe_instead_of_rotating(self):
        calm = _rule(self.css, '.fc-sb-dot[data-status="running"][data-calm="true"]')
        self.assertIn("animation: fc-sb-breath", calm)
        self.assertIn("background: var(--fc-sb-run)", calm)

    def test_git_icons_are_semantic_16px_stroke_svgs(self):
        self.assertIn("color: var(--fc-tone, var(--ui-text-tertiary))", _rule(self.css, ".fc-sb-git"))
        self.assertRegex(self.src, r"['\"]data-git['\"]: \w+")
        self.assertRegex(self.src, r"viewBox: ['\"]0 0 16 16['\"]")

    def test_superseded_history_rows_use_muted_x_icon(self):
        self.assertRegex(self.src, r"sup \? (?:/\* @__PURE__ \*/ )?jsx\d*\(SbIcon, \{\s*name: ['\"]x['\"],\s*className: ['\"]fc-sb-i--sup['\"]\s*\}")
        self.assertIn("var(--ui-text-tertiary)", _rule(self.css, ".fc-sb-i--sup"))
        self.assertRegex(self.src, r"return ['\"]Vendors disagree['\"]")


if __name__ == "__main__":
    unittest.main()
