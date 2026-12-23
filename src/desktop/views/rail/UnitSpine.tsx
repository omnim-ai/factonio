// The rail's Signal Spine: an open unit's need line, its four served stage rows (plus `Specialist reviews` while one
// is served) with flat stage details under their rows, in one column at every width. Build, Mechanical Verification
// and AI Verification share one grammar: current rows (live without a click while running or in trouble), then on
// open one hairline and the earlier rounds. Each stage row carries a 24×24 open-in-dashboard icon beside its chevron.
// A served `retry_limit` adds the `Retry assessment` row before the Merge Gate (closed by default; no decision control).
// Running stages, checks, lanes and reviewers carry the same mark.
// Renders served fields and served actions only (no client tally); full logs, models and the panel re-check stay in
// the Inspector.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent, ReactNode } from 'react'
import { actionId, rowActions } from '../../api/actions'
import { openExternalUrl } from '../../api/host'
import { laneOf } from '../../api/lanes'
import { RETRY_KIND, RETRY_STAGE, gateHref, inspectorHref, specialistsHref } from '../../api/routes'
import { useEffect, useRef, useState } from '../../api/runtime'
import { taxonomyLabel } from '../../api/v2'
import { ActionControl } from '../../components/ActionControl'
import { CiNote, LastChecked, STALE_GATE, ciDerived, gateHead, lastOf, useCiView } from '../../components/CiEvidence'
import type { CiShownAt, CiView } from '../../components/CiEvidence'
import { Cell, RunningGlyph, ToneGlyph } from '../../components/Cell'
import { CopyCommand } from '../../components/CopyCommand'
import { Glyph } from '../../components/Glyph'
import { GATE_SETTLED, StateGlyph, gateIdle, stageStateWord } from '../../components/Spine'
import { fmtAgo, fmtDur, plural, shortSha } from '../../pure/formatters'
import type { ActionV2, CheckV2, InboxItemV2, MergeGateV2, RetryLimitDetailV2, SpecialistReviewV2, StageV2, UnitDetailV2 } from '../../types/api.generated'
import { DashLink, NavLink } from './NavLink'
import { RETRY_NAME, RetryDetail, RetryLive, RetryMark, retryView, servedRetryDetail } from './RetryStage'
import { SPECIALISTS, SPECIALISTS_LABEL, SpecialistHistory, SpecialistRows, hasNonGreen, specialistView } from './Specialists'
import { LaneRow, aiLanes, cardLane, isBuild, isVerify, newestCards } from './SpineLanes'
import type { Tax } from './SpineLanes'
import { AiHistory, BuildHistory, MechHistory } from './StageHistory'
import { BuildRows, CheckRows, MechRows, Panel, WaitingLine, hasPanel, keyedChecks, stateWord, undecided, waitingPhases } from './StageRows'

export type StageCode = StageV2['stage']

const CHEVRON = <svg className="fc2-chev" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m6 3.5 4.5 4.5L6 12.5" /></svg>
const LIVE: ReadonlySet<string> = new Set(['running', 'fail', 'warn'])
/** A live strip lists at most this many checks that are not green. */
const LIVE_MAX = 3

const isPass = (c: CheckV2) => c.state === 'pass'
const checksOf = (u: UnitDetailV2, group: string) => u.checks.filter(c => c.group === group)
/** Mechanical Verification's checks: harness commands, then the Formal outcome (a failed checkout records only that). */
const mechChecks = (u: UnitDetailV2) => [...checksOf(u, 'harness'), ...checksOf(u, 'formal')]
const notGreen = (rows: readonly CheckV2[]) => rows.filter(c => c.state !== 'pass' && c.state !== 'skipped')
/** Served unit actions that render inside a stage detail rather than in the need strip; `null`: Inspector only. */
const STAGE_ACTIONS: Readonly<Record<string, StageCode | null>> = { recheck_panel: null, revoke_countersign: 'ai_verification', refresh_gate: 'merge_gate' }
const idPart = (part: string) => part.replace(/[^A-Za-z0-9]/gu, ch => `_${(ch.codePointAt(0) ?? 0).toString(16)}_`)
/** A collision-free DOM id from served parts: each part escapes anything outside `[A-Za-z0-9]` as `_<hex>_`. */
export const domId = (...parts: string[]) => ['fc2', ...parts.map(idPart)].join('-')

/** One served card as a lane row (Define / Design cards): glyph, model, its served word and its served timer. */
export const Lane = ({ card, taxonomy }: { card: Parameters<typeof cardLane>[0]; taxonomy: Tax }) =>
  <LaneRow lane={cardLane(card)} taxonomy={taxonomy} check={false} model />

/** CI rows of historical evidence (`last`) keep their word as `Last: …` beside a static ring, never a live glyph. */
function CheckList({ ctx, checks, last = null }: { ctx: PluginContext; checks: readonly CheckV2[]; last?: CiView | null }) {
  if (checks.length === 0) return null
  const old = last?.historical === true
  return <ul className="fc2-ck-list">
    {keyedChecks(checks).map(([key, c]) => <li key={key} className="fc2-ck" data-state={old ? 'pending' : c.state} data-name={c.name}>
      <StateGlyph key="g" state={old ? 'pending' : c.state} label={`${c.name} ${old ? lastOf(last, stateWord(c.state)) : stageStateWord(c.state)}`} />
      <code key="n" className="fc2-mono">{c.name}</code>
      <span key="x" className="fc2-ck-x">
        {c.duration_seconds == null ? null : <span key="d">{fmtDur(c.duration_seconds)}</span>}
        {c.url ? <button key="u" type="button" className="fc2-link" data-action="open-run" onClick={() => openExternalUrl(ctx, c.url ?? '')}>{'Open the run'}</button> : null}
      </span>
      {old ? <span key="l" className="fc2-ci-last">{lastOf(last, stateWord(c.state))}</span> : null}
    </li>)}
  </ul>
}

/** Up to three checks that are not green, then "and N more in the Inspector"; nothing when all are green. */
function OpenChecks({ ctx, checks, last = null }: { ctx: PluginContext; checks: readonly CheckV2[]; last?: CiView | null }) {
  const open = notGreen(checks)
  if (open.length === 0) return null
  return [
    <CheckList key="l" ctx={ctx} checks={open.slice(0, LIVE_MAX)} last={last} />,
    open.length > LIVE_MAX ? <p key="m" className="fc2-sp-more">{`and ${open.length - LIVE_MAX} more in the Inspector`}</p> : null,
  ]
}

interface StageProps { ctx: PluginContext; unit: UnitDetailV2; stage: StageV2; taxonomy: Tax; ci: CiShownAt }

function aiChips(unit: UnitDetailV2): string[] {
  const out = unit.panel === null ? [] : ['Panel']
  return unit.countersign === null ? out : [...out, 'Countersigned']
}

/** The served-flag chips of one stage row (Build has none: its rounds and retries live on the unit head). */
function chips(unit: UnitDetailV2, stage: StageV2): string[] {
  if (stage.stage === 'build') return []
  if (stage.stage === 'mechanical_verification') return unit.fast_path ? ['Fast path'] : []
  if (stage.stage === 'ai_verification') return aiChips(unit)
  return unit.merge_gate?.stale === true ? ['Stale'] : []
}

/** Served evidence for a stage, in this round or an earlier one (newest Build card; a receipt or harness / formal
 * rows; check cards or a panel; a Merge Gate snapshot): a pending stage with any reads `Waiting`, else `Not started`. */
function hasEvidence(unit: UnitDetailV2, code: StageCode): boolean {
  if (code === 'build') return newestCards(unit).some(isBuild)
  if (code === 'mechanical_verification') return mechChecks(unit).length > 0 || unit.rounds.some(r => r.mechanical != null)
  if (code === 'ai_verification') return unit.panel !== null || unit.rounds.some(r => r.cards.some(isVerify))
  return unit.merge_gate !== null
}

/** A stage's status word; a Build the dispatcher stopped after crashes is `Blocked` (nothing rejected it). */
const stageWord = (unit: UnitDetailV2, s: StageV2) =>
  (s.stage === 'build' && s.status === 'fail' && newestCards(unit).some(c => isBuild(c) && c.crash_stop != null) ? 'Blocked' : stateWord(s.status))

interface StateView { glyph: ReactNode; word: string; tone: string | undefined }

/** The Merge Gate's word: the served `merge_state` label (`Held`, `Ready to merge`, …). A backend without it: none for
 * a `pass` gate (it may be green yet unmerged), else `fallback`, the stage's own word. */
function gateWord(unit: UnitDetailV2, s: StageV2, taxonomy: Tax, fallback: string): string {
  if (typeof unit.merge_state === 'string') return taxonomyLabel(taxonomy, 'merge_states', unit.merge_state)
  return s.status === 'pass' ? '' : fallback
}

/** The stage's glyph and visible word from its served status (and, for `pending`, whether anything is served); the
 * Merge Gate's word is its served `merge_state` label. */
function stateView(unit: UnitDetailV2, s: StageV2, taxonomy: Tax, ci: CiView | null): StateView {
  const name = (word: string) => [s.label, word.toLowerCase()].filter(Boolean).join(' ')
  const say = (fallback: string) => (s.stage === 'merge_gate' ? gateWord(unit, s, taxonomy, fallback) : fallback)
  if (s.stage === 'merge_gate' && ci?.historical === true) {
    // Historical CI: a static ring, never a running or verdict glyph; CI-derived status reads the CI word.
    const word = ci.word !== null && ciDerived(unit) ? ci.word : say(stateWord(s.status))
    return { glyph: <span className="fc2-spine-step" data-tone="muted" data-state="pending"><Glyph kind="ring" label={name(word)} /></span>, word, tone: 'hold' }
  }
  if (s.status === 'pending') {
    const waiting = hasEvidence(unit, s.stage)
    const word = say(waiting ? 'Waiting' : 'Not started')
    return { glyph: <span className="fc2-spine-step" data-tone="muted" data-state="pending"><Glyph kind={waiting ? 'half' : 'ring'} label={name(word)} /></span>, word, tone: waiting ? 'hold' : 'idle' }
  }
  const word = say(stageWord(unit, s))
  return { glyph: <StateGlyph state={s.status} label={name(word)} />, word, tone: s.status }
}

/** CI, Reviews, Branch: an `info` cell gets the running mark. Historical evidence: `Last: <word>`, no glyph. */
function GateCells({ unit, ci }: { unit: UnitDetailV2; ci: CiView | null }) {
  if (ci?.historical === true) return (unit.merge_gate?.cells ?? []).map(c => <Cell key={c.key} glyph={null} label={c.label} value={c.value ? lastOf(ci, c.value) : null} tone="muted" />)
  return (unit.merge_gate?.cells ?? []).map(c => <Cell key={c.key} glyph={c.state === 'info' ? <RunningGlyph /> : <ToneGlyph tone={c.state} />} label={c.label} value={c.value} tone={c.state} />)
}

/** AI Verification's current rows: a panel's line and lanes (`all`, else the undecided ones), else each check's
 * current run with its counts line; with nothing in this round, what a Build retry is waiting to fix. */
function AiRows({ unit, taxonomy, all }: { unit: UnitDetailV2; taxonomy: Tax; all: boolean }) {
  if (hasPanel(unit)) return <Panel unit={unit} taxonomy={taxonomy} all={all} />
  return aiLanes(unit).length > 0 ? <CheckRows unit={unit} taxonomy={taxonomy} /> : <WaitingLine unit={unit} taxonomy={taxonomy} />
}

/** What a stage shows without a click: its current rows (a panel: its line and undecided lanes), the checks that are
 * not green, or what a waiting AI Verification answers. */
function StageLive({ ctx, unit, stage, taxonomy, ci }: StageProps) {
  if (stage.stage === 'build') return <BuildRows unit={unit} taxonomy={taxonomy} />
  if (stage.stage === 'ai_verification') return <AiRows unit={unit} taxonomy={taxonomy} all={false} />
  if (stage.stage === 'merge_gate') return <OpenChecks ctx={ctx} checks={checksOf(unit, 'ci')} last={ci.view} />
  return [<MechRows key="r" unit={unit} />, <OpenChecks key="c" ctx={ctx} checks={mechChecks(unit)} />]
}

/** A strip shows without a click: a running / failing / attention stage, a panel still holding undecided lanes or
 * disagreeing, or a waiting AI Verification during a Build retry. */
function showsLive(unit: UnitDetailV2, s: StageV2, taxonomy: Tax): boolean {
  if (LIVE.has(s.status)) return true
  if (s.stage !== 'ai_verification') return false
  if (unit.panel !== null) return undecided(aiLanes(unit)).length > 0 || unit.panel.has_disagreement
  return waitingPhases(unit, taxonomy).length > 0
}

const More = ({ children }: { children: string }) => <p className="fc2-sp-more">{children}</p>

function BuildDetail({ unit, taxonomy }: { unit: UnitDetailV2; taxonomy: Tax }) {
  const started = newestCards(unit).some(isBuild)
  return [
    started ? <BuildRows key="r" unit={unit} taxonomy={taxonomy} /> : <More key="n">{'Not started. Build begins when the unit is planned.'}</More>,
    <BuildHistory key="h" unit={unit} taxonomy={taxonomy} />,
  ]
}

function MechDetail({ ctx, unit }: { ctx: PluginContext; unit: UnitDetailV2 }) {
  const rows = mechChecks(unit)
  const current = unit.rounds.at(-1)?.mechanical != null || rows.length > 0
  const idle = unit.rounds.length > 1 ? 'Not started in this round yet.' : 'Not started. It runs the approved harness commands and the Formal Check when Build finishes.'
  const open = notGreen(rows)
  return [
    current ? <MechRows key="r" unit={unit} /> : <More key="n">{idle}</More>,
    <CheckList key="l" ctx={ctx} checks={open} />,
    ...keyedChecks(open.filter(c => c.repro_command)).map(([key, c]) => <CopyCommand key={`r/${key}`} ctx={ctx} command={c.repro_command ?? ''} what="repro command" />),
    unit.fast_path ? <More key="f">{'Fast path earned: Code Check runs in fast-path mode.'}</More> : null,
    <MechHistory key="h" unit={unit} />,
  ]
}

/** The served unit actions placed in `stage`'s detail (`Revoke countersign`, `Refresh gate`). */
function StageActions({ ctx, unit, stage }: { ctx: PluginContext; unit: UnitDetailV2; stage: StageCode }) {
  const mine = (unit.actions ?? []).filter(a => STAGE_ACTIONS[a.kind] === stage)
  if (mine.length === 0) return null
  return <div className="fc2-item-act">{mine.map(a => <ActionControl key={actionId(a)} ctx={ctx} action={a} density="compact" target={unit.title} />)}</div>
}

function AiDetail({ ctx, unit, taxonomy }: Omit<StageProps, 'stage'>) {
  const idle = unit.rounds.length > 1 ? 'Not started in this round yet.' : 'Not started. Code Check and Behavior Check run after Mechanical Verification.'
  const empty = unit.panel === null && aiLanes(unit).length === 0 && waitingPhases(unit, taxonomy).length === 0
  return [
    empty ? <More key="n">{idle}</More> : <AiRows key="r" unit={unit} taxonomy={taxonomy} all />,
    <StageActions key="a" ctx={ctx} unit={unit} stage="ai_verification" />,
    <AiHistory key="h" unit={unit} taxonomy={taxonomy} />,
  ]
}

const msAgo = (ms: number | null) => (ms === null ? '—' : fmtAgo(new Date(ms).toISOString()))

/** The not-green CI checks an open Merge Gate lists: all, or while its live strip shows the first three, the rest. */
const detailChecks = (open: readonly CheckV2[], live: boolean) => (live ? open.slice(LIVE_MAX) : open)

/** Method, the (observed) head and, without served freshness, its relative `Checked` time. */
function GateFacts({ gate, ci }: { gate: MergeGateV2; ci: CiView | null }) {
  const head = gateHead(gate, ci)
  return <p className="fc2-facts">
    <span key="m">{gate.method ?? 'No method'}</span>
    {head ? <span key="h">{ci?.historical === true ? 'Observed head ' : 'Head '}<code className="fc2-mono">{shortSha(head)}</code></span> : null}
    {gate.snapshot_ms === null || ci !== null ? null : <span key="c">{`Checked ${msAgo(gate.snapshot_ms)}`}</span>}
  </p>
}

function GateDetail({ ctx, unit, live, ci }: { ctx: PluginContext; unit: UnitDetailV2; live: boolean; ci: CiShownAt }) {
  const g = unit.merge_gate
  const v = ci.view
  const lead = [<CiNote key="ci" view={v} />, <LastChecked key="t" view={v} nowMs={ci.nowMs} />]
  if (g === null) return [...lead, <More key="n">{gateIdle(unit)}</More>, <StageActions key="a" ctx={ctx} unit={unit} stage="merge_gate" />]
  const rows = checksOf(unit, 'ci')
  const open = notGreen(rows)
  return [
    v === null && g.stale ? <p key="s" className="fc2-note" data-tone="warn" role="status">{STALE_GATE}</p> : null,
    ...lead,
    <CheckList key="l" ctx={ctx} checks={detailChecks(open, live)} last={v} />,
    rows.length > 0 ? <More key="n">{lastOf(v, `${rows.filter(isPass).length} of ${plural(rows.length, 'CI check', 'CI checks')} passed.`)}</More> : null,
    unit.state === 'merged' && g.cells.length === 0 ? <More key="m">{GATE_SETTLED}</More> : null,
    <GateFacts key="f" gate={g} ci={v} />,
    <StageActions key="a" ctx={ctx} unit={unit} stage="merge_gate" />,
  ]
}

function DetailBody(p: StageProps) {
  if (p.stage.stage === 'build') return <BuildDetail unit={p.unit} taxonomy={p.taxonomy} />
  if (p.stage.stage === 'mechanical_verification') return <MechDetail ctx={p.ctx} unit={p.unit} />
  if (p.stage.stage === 'ai_verification') return <AiDetail {...p} />
  return <GateDetail ctx={p.ctx} unit={p.unit} live={LIVE.has(p.stage.status)} ci={p.ci} />
}

/** Escape closes an open stage's detail (and stops there); other keys pass through to the host. */
const closeOnEscape = (onClose: () => void) => (e: KeyboardEvent) => {
  if (e.key !== 'Escape') return
  e.preventDefault()
  e.stopPropagation()
  onClose()
}

/** How one stage row is wired to its disclosure (`UnitSpine` builds it). */
interface Wiring {
  open: boolean; controls: string
  rowRef: (el: HTMLButtonElement | null) => void; onToggle: () => void; onClose: () => void
}

interface ShellProps extends Wiring {
  code: string; label: string; status: string; view: StateView; chips: readonly string[]; href: string
  live: ReactNode; detail: ReactNode; cells?: ReactNode; describedBy?: string | undefined
  /** The strip stays under an open row too (the Merge Gate's failing CI); else the open detail carries the rows. */
  keepLive?: boolean
}

/** One stage: its header (a disclosure row with glyph, label, chips, state word and chevron, then its dashboard icon
 * as a sibling), its live strip and the open stage's flat detail. Escape anywhere in an open stage closes only it. */
function StageShell(p: ShellProps) {
  const live = p.live !== null && (!p.open || p.keepLive === true)
  return <li className="fc2-sp-stage" data-stage={p.code} data-status={p.status} data-tone={p.view.tone} data-open={p.open ? 'true' : 'false'}
    onKeyDown={p.open ? closeOnEscape(p.onClose) : undefined}>
    <div key="h" className="fc2-sp-hd">
      <button key="r" ref={p.rowRef} type="button" className="fc2-sp-row" data-action="stage" data-stage={p.code}
        aria-label={[p.label, p.view.word].filter(Boolean).join(' ')} aria-describedby={p.describedBy}
        aria-expanded={p.open ? 'true' : 'false'} aria-controls={p.open ? p.controls : undefined} onClick={p.onToggle}>
        {p.view.glyph}
        <span key="n" className="fc2-sp-name">
          <span key="l">{p.label}</span>
          {p.chips.map(c => <span key={c} className="fc2-chip">{c}</span>)}
          <span key="w" className="fc2-sp-state">{p.view.word}</span>
        </span>
        {CHEVRON}
        {p.cells ?? null}
      </button>
      <DashLink key="d" href={p.href} label={`Open ${p.label} in dashboard`} />
    </div>
    {live ? <div key="live" className="fc2-sp-live">{p.live}</div> : null}
    {p.open ? <div key="d" className="fc2-sp-peek" id={p.controls} role="group" aria-label={`${p.label} detail`} data-stage={p.code}>{p.detail}</div> : null}
  </li>
}

type RowProps = StageProps & Wiring & { workstream: string }

/** A built-in stage: its row (the Merge Gate's served cells describe it), its live strip and its detail. */
function StageRow({ workstream, ...p }: RowProps) {
  const s = p.stage
  const gate = s.stage === 'merge_gate'
  const cellsId = `${p.controls}-cells`
  const cells = gate && (p.unit.merge_gate?.cells.length ?? 0) > 0
    ? <span key="c" className="fc2-sp-cells" id={cellsId} data-stage={s.stage}><GateCells unit={p.unit} ci={p.ci.view} /></span> : null
  return <StageShell {...p} code={s.stage} label={s.label} status={s.status} view={stateView(p.unit, s, p.taxonomy, p.ci.view)} chips={chips(p.unit, s)}
    href={inspectorHref(workstream, p.unit.key, s.stage)} live={showsLive(p.unit, s, p.taxonomy) ? <StageLive {...p} /> : null}
    detail={<DetailBody {...p} />} cells={cells} describedBy={cells === null ? undefined : cellsId} keepLive={gate} />
}

type SpecialistProps = Wiring & { workstream: string; unit: UnitDetailV2; review: SpecialistReviewV2 }

/** `Specialist reviews`: closed, only the reviewers that are not green (a countersigned review keeps its rejecting
 * reviewers); open, every reviewer and earlier rounds. */
function SpecialistStage({ workstream, unit, review, ...p }: SpecialistProps) {
  const v = specialistView(review)
  const published = typeof unit.change?.change_id === 'number'
  const glyph = <StateGlyph state={v.status} label={`${SPECIALISTS_LABEL} ${v.word.toLowerCase()}`} />
  const live = hasNonGreen(review) ? <SpecialistRows review={review} all={false} published={published} /> : null
  const detail = [<SpecialistRows key="r" review={review} all published={published} />, <SpecialistHistory key="h" history={review.history} />]
  return <StageShell {...p} code={SPECIALISTS} label={SPECIALISTS_LABEL} status={v.status} view={{ glyph, word: v.word, tone: v.status === 'pending' ? 'idle' : v.status }}
    chips={[]} href={specialistsHref(workstream, unit.key)} live={live} detail={detail} />
}

type RetryProps = Wiring & { workstream: string; unit: UnitDetailV2; retry: RetryLimitDetailV2; taxonomy: Tax }

/** `Retry assessment`: the served label as its word and the served sentence under it, open or closed; opened, the
 * rest of the step (`RetryDetail`). Its dashboard icon opens the Inspector's `Retry assessment` step. */
function RetryLimitStage({ workstream, unit, retry, taxonomy, ...p }: RetryProps) {
  const glyph = <RetryMark r={retry} label={`${RETRY_NAME} ${retry.label}`} />
  return <StageShell {...p} code={RETRY_STAGE} label={RETRY_NAME} status={retry.status} view={{ glyph, word: retry.label, tone: retryView(retry).tone }} chips={[]}
    href={inspectorHref(workstream, unit.key, RETRY_STAGE)} live={<RetryLive retry={retry} taxonomy={taxonomy} />}
    detail={<RetryDetail unit={unit} retry={retry} taxonomy={taxonomy} />} />
}

/** Enabled served unit actions that neither the need item nor a stage detail already renders. */
const strayActions = (unit: UnitDetailV2, item: InboxItemV2 | undefined): ActionV2[] => {
  const shown = new Set((item?.actions ?? []).map(a => a.kind))
  return rowActions(unit.actions ?? []).filter(a => a.enabled && STAGE_ACTIONS[a.kind] === undefined && !shown.has(a.kind))
}

interface NeedProps { ctx: PluginContext; unit: UnitDetailV2; item: InboxItemV2 | undefined }

/** The unit's need item when the scope's inbox holds it as needing you (its actions live in the pinned stack). */
const stackItem = (item: InboxItemV2 | undefined) => (item !== undefined && laneOf(item) === 'needs_you' ? item : undefined)

/**
 * The unit's served need when the pinned `Needs you` stack does not hold it (one action control per screen): one line,
 * `Action in dashboard ↗` to its gate; nothing without a need or while the stack holds it.
 */
function NeedLine({ unit, item, workstream }: Omit<NeedProps, 'ctx'> & { workstream: string }) {
  if (stackItem(item) !== undefined || !unit.need) return null
  // A Retry-limit decision is made in its Unit's Inspector step, never at a gate.
  const href = unit.need.kind === RETRY_KIND ? inspectorHref(workstream, unit.key, RETRY_STAGE) : gateHref(unit.need.item_id)
  return <p className="fc2-u-pointer" data-id={unit.need.item_id}><NavLink href={href}>{'Action in dashboard'}</NavLink></p>
}

/** Enabled served unit actions that neither the need item nor a stage detail renders, inline. */
export function NeedStrip({ ctx, unit, item }: NeedProps) {
  const stray = strayActions(unit, stackItem(item))
  if (stray.length === 0) return null
  return <div className="fc2-u-need" data-needs="true">
    <div className="fc2-item-act">{stray.map(a => <ActionControl key={actionId(a)} ctx={ctx} action={a} density="compact" target={unit.title} />)}</div>
  </div>
}

export interface SpineProps {
  ctx: PluginContext
  workstream: string
  unit: UnitDetailV2
  item: InboxItemV2 | undefined
  taxonomy: Tax
  /** Each stage detail's open state (served-status default plus the rail's override). */
  stages: StageDisclosure
  bodyId: string
}

/** Whether each stage's detail (`code`: a built-in stage or `specialist_reviews`) is open at its served `status`, and
 * a choice to open or close it. */
export interface StageDisclosure {
  isOpen(code: string, status: string): boolean
  set(code: string, status: string, open: boolean): void
  /** The key the choice is stored under (the Merge Gate's: its served revision, else the status). */
  key(code: string, status: string): string
}

/** The served review, when this backend serves the field and the unit has one. */
const reviewOf = (u: UnitDetailV2): SpecialistReviewV2 | null => (u as { specialist_review?: SpecialistReviewV2 | null }).specialist_review ?? null

/** An open unit: its need line, stray unit actions and its stage rows on a hairline (each open detail under its row);
 * `Specialist reviews` sits between AI Verification and the Merge Gate while a review is served. */
export function UnitSpine(p: SpineProps) {
  const rows = useRef<Partial<Record<string, HTMLButtonElement | null>>>({})
  // Escape hands focus back to the closed stage's row after the commit, so a host that rebuilds the row still focuses it.
  const [refocus, setRefocus] = useState<{ code: string } | null>(null)
  useEffect(() => { if (refocus !== null) rows.current[refocus.code]?.focus() }, [refocus])
  // Each stage's shown state at its override key while mounted: a served status change under the same key (a Merge Gate
  // recheck of one revision) keeps what is shown, even where only the default would flip.
  const shown = useRef(new Map<string, { key: string; open: boolean }>())
  const wiring = (code: string, status: string): Wiring => {
    const key = p.stages.key(code, status)
    const kept = shown.current.get(code)
    const open = kept !== undefined && kept.key === key ? kept.open : p.stages.isOpen(code, status)
    shown.current.set(code, { key, open })
    const choose = (next: boolean) => {
      shown.current.set(code, { key, open: next })
      p.stages.set(code, status, next)
    }
    const onClose = () => {
      setRefocus({ code })
      choose(false)
    }
    return { open, controls: `${p.bodyId}-${code}`, rowRef: el => { rows.current[code] = el }, onToggle: () => choose(!open), onClose }
  }
  const review = reviewOf(p.unit)
  const specialists = review === null ? null
    : <SpecialistStage key={SPECIALISTS} workstream={p.workstream} unit={p.unit} review={review} {...wiring(SPECIALISTS, review.state)} />
  const ci = useCiView(p.ctx, p.workstream, p.unit, false)
  const common = { ctx: p.ctx, unit: p.unit, taxonomy: p.taxonomy, workstream: p.workstream, ci }
  const retry = servedRetryDetail(p.unit)
  const retryRow = retry === null ? null
    : <RetryLimitStage key={RETRY_STAGE} workstream={p.workstream} unit={p.unit} retry={retry} taxonomy={p.taxonomy} {...wiring(RETRY_STAGE, retry.state)} />
  return <div className="fc2-u-body" id={p.bodyId}>
    <NeedLine key="p" unit={p.unit} item={p.item} workstream={p.workstream} />
    <NeedStrip key="n" ctx={p.ctx} unit={p.unit} item={p.item} />
    <ol key="sp" className="fc2-sp" aria-label="Stages, oldest to newest">
      {p.unit.stage_flow.flatMap(s => [
        s.stage === 'merge_gate' ? specialists : null,
        s.stage === 'merge_gate' ? retryRow : null,
        <StageRow key={s.stage} {...common} stage={s} {...wiring(s.stage, s.status)} />,
      ])}
    </ol>
  </div>
}
