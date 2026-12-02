// Vertical Delivery Unit pipeline (`.fc-vf`) words: Build → Mechanical Verification [Harness · Formal Check · CI]
// → AI Verification [Code Check | Behavior Check] → Merge Gate / Publish / Merged, with a Retry rail. GLOSSARY copy only,
// in one Title Case vocabulary (`Done`, `Passed`, `Rejected`, `Blocked`, `Running`, `Waiting`, ...).
import type { UnitChecks, UnitFlow, UnitGate } from '../types/domain'

export const VF_WORD: Readonly<Record<string, string>> = { done: 'Passed', running: 'Running', queued: 'Queued', pending: 'Queued', held: 'Held', fast: 'Covered by Harness', attention: 'Rejected', needs_input: 'Inconclusive' }

export const VF_ICON: Readonly<Record<string, string>> = { done: 'check', queued: 'ring', pending: 'ring', held: 'dash', fast: 'bolt', attention: 'x', needs_input: 'ring', running: 'ring' }

export const BUILD_WORD: Readonly<Record<string, string>> = { done: 'Done', running: 'Running', attention: 'Blocked', needs_input: 'Needs reply', queued: 'Queued', pending: 'Queued' }

export const CK_WORD: Readonly<Record<string, string>> = { pass: 'Passed', fail: 'Blocked', pending: 'Running', skipped: 'Skipped', queued: 'Queued', running: 'Running' }

export const CHECK_GROUP_WORD: Readonly<Record<string, string>> = { pass: 'Passed', fast: 'Fast-path', fail: 'Failed', pending: 'Waiting', skipped: 'Skipped', queued: 'Queued', running: 'Running' }

export const CK_ICON: Readonly<Record<string, string>> = { pass: 'check', fast: 'bolt', fail: 'x', pending: 'ring', skipped: 'dash', queued: 'ring', running: 'ring' }

export const CK_SR: Readonly<Record<string, string>> = { pass: 'passed', fast: 'passed, fast-path', fail: 'failed', pending: 'waiting', skipped: 'skipped', queued: 'queued', running: 'running' }

export const CK_SHIELD_MARK: Readonly<Record<string, string>> = { pass: 'M4.2 6.1 5.5 7.4 7.9 4.8', fail: 'M4.6 4.6l2.8 2.8M7.4 4.6 4.6 7.4', pending: 'M6 4.2V6.3l1.3.8', skipped: 'M4.4 6h3.2', fast: 'M6.4 3.6 4.6 6.3h1.6L5.6 8.4l1.8-2.7H5.8z' }

/** An own-property word lookup (never an inherited `toString`); undefined when unmapped. */
export const wordOf = (table: Readonly<Record<string, string>>, key: unknown): string | undefined => (typeof key === 'string' && Object.hasOwn(table, key) ? table[key] : undefined)

const CI_WORD: Readonly<Record<string, string>> = { pass: 'Passed', fail: 'Failed', pending: 'Waiting', queued: 'Queued', running: 'Running' }

const GATE_SUB: Readonly<Record<string, string>> = { ready: 'Ready', running: 'Running' }

export interface GateNodeView {
  label: string
  icon: string
  sub: string | null
}

export function gateNodeView(gate: UnitGate): GateNodeView {
  if (gate.state === 'merged') return { label: 'Merged', icon: 'merge', sub: null }
  if (gate.state === 'ready') return { label: gate.label, icon: 'publish', sub: 'Ready' }
  return { label: gate.label, icon: 'ring', sub: wordOf(GATE_SUB, gate.state) ?? 'Waiting' }
}

/** The Mechanical Verification status pill: `Queued` / `Running` / `Blocked` / `Passed` / `Fast-path` / `Skipped`. */
export const checksWord = (checks: Pick<UnitChecks, 'status' | 'fastPath'> | null | undefined): string | null =>
  (checks ? (checks.fastPath ? 'Fast-path' : wordOf(CK_WORD, checks.status) ?? null) : null)

const VERIFY_PRIORITY: readonly (readonly [string, string])[] = [['attention', 'Rejected'], ['needs_input', 'Inconclusive'], ['running', 'Running'], ['held', 'Held']]

const passed = (state: unknown) => state === 'done' || state === 'fast'

/**
 * The unified Verify pill over Code | Behavior, symmetric and fail-closed: the more urgent lane wins
 * (`Rejected` > `Inconclusive` > `Running` > `Held`), `Passed` only when both lanes passed or were
 * covered by Harness, else `Queued`.
 */
export function verifyWord(diff: unknown, bb: unknown): string {
  for (const [state, word] of VERIFY_PRIORITY) if (diff === state || bb === state) return word
  return passed(diff) && passed(bb) ? 'Passed' : 'Queued'
}

const retryWord = (r: UnitFlow['retry']) => (r ? `Retry ${r.n}${r.max ? ` of ${r.max}` : ''}` : null)

// The Mechanical Verification stage is always on the spine: no receipt reads `Queued`.
export function flowAria(flow: UnitFlow, checks: UnitChecks | null) {
  const ck = checksWord(checks) ?? 'Queued'
  const g = gateNodeView(flow.gate)
  return [
    `Pipeline: Build ${wordOf(BUILD_WORD, flow.impl) ?? flow.impl}`,
    `Mechanical Verification ${ck}`,
    `Code Check ${wordOf(VF_WORD, flow.diff) ?? flow.diff}`,
    `Behavior Check ${wordOf(VF_WORD, flow.bb) ?? flow.bb}`,
    g.sub ? `${g.label} ${g.sub}` : g.label,
    retryWord(flow.retry)
  ].filter(Boolean).join('; ')
}

// The receipt shown only when the flow carries Mechanical Verification; `held` names the Code / Behavior
// fork as blocked (`fail`) or waiting (`pending`) while either AI check is held.
export function pipelineChecks(flow: UnitFlow, checks: UnitChecks | null | undefined) {
  const ck = checks && flow.checks ? checks : null
  const aiHeld = flow.diff === 'held' || flow.bb === 'held'
  return { ck, held: ck?.blocked && aiHeld ? ck.status : undefined }
}

const checkGroupWord = (state: string) => wordOf(CHECK_GROUP_WORD, state) ?? state

const RATIO = /^(\d+)\/(\d+)$/

/** A `passed/total` check group ratio as two integers; null when absent or malformed. */
export function parseRatio(n: unknown): [number, number] | null {
  const m = typeof n === 'string' ? RATIO.exec(n) : null
  return m ? [Number(m[1]), Number(m[2])] : null
}

/** True only for a well-formed ratio with fewer passed than total (`2/3`, never `19/19`). */
export function isFailingRatio(n: unknown): n is string {
  const r = parseRatio(n)
  return r !== null && r[0] < r[1]
}

// A failing Harness shows its ratio only when hooks actually failed: an all-passed `N/N` reads `Failed`.
function harnessValue(h: UnitChecks['harness']) {
  if (h.state === 'skipped' || h.state === 'queued') return checkGroupWord(h.state)
  if (h.state === 'fail') return isFailingRatio(h.n) ? h.n : 'Failed'
  return h.n || (h.state === 'fast' ? 'Passed' : checkGroupWord(h.state))
}

function ciValue(ci: UnitChecks['ci']) {
  if (ci.state === 'skipped') return 'Skipped'
  const word = wordOf(CI_WORD, ci.state) ?? ci.state
  return ci.n ? `${word} ${ci.n}` : word
}

// Check group values in Title Case: Harness reads its `passed/total` ratio (or its state word), Formal its
// state word, CI its state word plus ratio (`Passed 6/6`, `Waiting 4/6`).
export function checkValues(c: UnitChecks) {
  return { harness: harnessValue(c.harness), formal: checkGroupWord(c.formal.state), ci: ciValue(c.ci) }
}

// A running stage wears the breathing dot and the bottom sweep. Fast-path checks never run; queued
// checks have not started.
const RUNNING: Readonly<Record<string, (flow: UnitFlow, checks: UnitChecks | null | undefined) => boolean>> = {
  build: f => f.impl === 'running',
  checks: (_f, c) => (c?.status === 'running' || c?.status === 'pending') && !c.fastPath,
  code: f => f.diff === 'running',
  behavior: f => f.bb === 'running',
  verify: f => f.diff === 'running' || f.bb === 'running',
  gate: f => f.gate.state === 'running'
}

export function isStageRunning(stage: string, flow: UnitFlow, checks: UnitChecks | null | undefined): boolean {
  return Object.hasOwn(RUNNING, stage) ? RUNNING[stage]!(flow, checks) : false
}

/** Where the inline detail opens on the spine: directly beneath its stage (`split` for Code | Behavior). */
export type DetailAnchor = 'build' | 'checks' | 'split' | 'gate'

const ANCHOR: Readonly<Record<string, DetailAnchor>> = { build: 'build', history: 'build', checks: 'checks', code: 'split', behavior: 'split', gate: 'gate' }

// `checks` without a Mechanical Verification stage falls back to the end of the spine (after the gate).
export function detailAnchor(sel: unknown, hasChecks: boolean): DetailAnchor | null {
  const a = typeof sel === 'string' && Object.hasOwn(ANCHOR, sel) ? ANCHOR[sel]! : null
  return a === 'checks' && !hasChecks ? 'gate' : a
}

export const retryTitle = (r: NonNullable<UnitFlow['retry']>) =>
  `${retryWord(r)} · sent back by ${r.from === 'checks' ? 'Mechanical Verification' : 'Code Check or Behavior Check'}`

export const retryPill = (r: NonNullable<UnitFlow['retry']>) => `Retry ${r.n}${r.max ? `/${r.max}` : ''}`
