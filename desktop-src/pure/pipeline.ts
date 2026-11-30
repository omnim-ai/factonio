// Vertical Delivery Unit pipeline (`.fc-vf`) words: Build → Automated Checks [Harness · Formal Check · CI]
// → Code Check | Behavior Check → Merge Gate / Publish / Merged, with a Retry rail. GLOSSARY copy only.
import type { UnitChecks, UnitFlow, UnitGate } from '../types/domain'

export const VF_WORD: Readonly<Record<string, string>> = { done: 'passed', running: 'running', queued: 'queued', pending: 'queued', held: 'held', fast: 'Covered by Harness', attention: 'rejected', needs_input: 'inconclusive' }

export const VF_ICON: Readonly<Record<string, string>> = { done: 'check', queued: 'ring', pending: 'ring', held: 'dash', fast: 'bolt', attention: 'x', needs_input: 'ring' }

const BUILD_WORD: Readonly<Record<string, string>> = { done: 'done', running: 'running', attention: 'blocked', needs_input: 'waiting for your reply', queued: 'queued', pending: 'queued' }

export const CK_WORD: Readonly<Record<string, string>> = { pass: 'passed', fail: 'blocked', pending: 'waiting on CI', skipped: 'skipped' }

export const CK_ICON: Readonly<Record<string, string>> = { pass: 'check', fast: 'bolt', fail: 'x', pending: 'ring', skipped: 'dash' }

export const CK_SR: Readonly<Record<string, string>> = { pass: 'passed', fast: 'passed, fast-path', fail: 'failed', pending: 'waiting', skipped: 'skipped' }

export const CK_SHIELD_MARK: Readonly<Record<string, string>> = { pass: 'M4.2 6.1 5.5 7.4 7.9 4.8', fail: 'M4.6 4.6l2.8 2.8M7.4 4.6 4.6 7.4', pending: 'M6 4.2V6.3l1.3.8', skipped: 'M4.4 6h3.2', fast: 'M6.4 3.6 4.6 6.3h1.6L5.6 8.4l1.8-2.7H5.8z' }

const CI_WORD: Readonly<Record<string, string>> = { pass: 'pass', fail: 'fail', pending: 'waiting' }

export interface GateNodeView {
  label: string
  icon: string
  sub: string | null
}

export function gateNodeView(gate: UnitGate): GateNodeView {
  if (gate.state === 'merged') return { label: 'Merged', icon: 'merge', sub: null }
  if (gate.state === 'ready') return { label: gate.label, icon: 'publish', sub: 'ready' }
  return { label: gate.label, icon: 'ring', sub: 'waiting' }
}

const checksWord = (checks: UnitChecks | null) => (checks ? (checks.fastPath ? 'passed, fast-path' : CK_WORD[checks.status]) : null)

const retryWord = (r: UnitFlow['retry']) => (r ? `Retry ${r.n}${r.max ? ` of ${r.max}` : ''}` : null)

export function flowAria(flow: UnitFlow, checks: UnitChecks | null) {
  const ck = checksWord(checks)
  const g = gateNodeView(flow.gate)
  return [
    `Pipeline: Build ${BUILD_WORD[flow.impl] || flow.impl}`,
    ck ? `Automated Checks ${ck}` : null,
    `Code Check ${VF_WORD[flow.diff] || flow.diff}`,
    `Behavior Check ${VF_WORD[flow.bb] || flow.bb}`,
    g.sub ? `${g.label} ${g.sub}` : g.label,
    retryWord(flow.retry)
  ].filter(Boolean).join('; ')
}

// The receipt shown only when the flow carries Automated Checks; `held` names the Code / Behavior
// fork as blocked (`fail`) or waiting (`pending`) while either AI check is held.
export function pipelineChecks(flow: UnitFlow, checks: UnitChecks | null | undefined) {
  const ck = checks && flow.checks ? checks : null
  const aiHeld = flow.diff === 'held' || flow.bb === 'held'
  return { ck, held: ck?.blocked && aiHeld ? ck.status : undefined }
}

// Pillar values: Harness reads its `passed/total` ratio (or its state), CI its word plus ratio.
export function checkValues(c: UnitChecks) {
  const ciWord = CI_WORD[c.ci.state]
  const ci = c.ci.state === 'skipped' ? 'skipped' : `${ciWord}${c.ci.n ? ` ${c.ci.n}` : ''}`
  const harness = c.harness.state === 'skipped' ? 'skipped' : c.harness.n || (c.harness.state === 'fast' ? 'pass' : c.harness.state)
  return { ci, harness }
}

export const retryTitle = (r: NonNullable<UnitFlow['retry']>) =>
  `${retryWord(r)} · sent back by ${r.from === 'checks' ? 'Automated Checks' : 'Code Check or Behavior Check'}`

export const retryPill = (r: NonNullable<UnitFlow['retry']>) => `Retry ${r.n}${r.max ? `/${r.max}` : ''}`
