import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactNode } from 'react'
import { useState } from '../../api/runtime'
import { Icon, SbIcon } from '../../components/Icons'
import { PrLink } from '../../components/PrLink'
import { SummaryText } from '../../components/SummaryText'
import { domToken } from '../../pure/barrier'
import { posInt } from '../../pure/cards'
import { formatFreshness, unitChangeRef } from '../../pure/ci'
import { blockingCheckGroup, checkGroupRows, displayUnitChecks, localChecksView } from '../../pure/checks'
import { checkTimer } from '../../pure/checkTimers'
import { countersignNamesCard } from '../../pure/countersign'
import { countersignCovers } from '../../pure/countersignRequest'
import type { CountersignRequest } from '../../pure/countersignRequest'
import type { CheckTimerView } from '../../pure/checkTimers'
import { fmtDur } from '../../pure/formatters'
import { BUILD_WORD, CK_ICON, CK_SR, VF_WORD, checksWord, gateNodeView, retryTitle, wordOf } from '../../pure/pipeline'
import { calloutKindLabel, cardsOfStage, checksTone, gateTone, shouldHideCardPrLink, shouldInlinePanelFooter, shouldShowPanelQuote, stageOfPhase, stageTone } from '../../pure/sidebar'
import type { StageTone, UnitStage } from '../../pure/sidebar'
import type { computeWorkstreamArenas, computeWorkstreamPanels } from '../../pure/panels'
import { newestFirst } from '../../pure/panels'
import { panelAttentionSummary, unitGateSummary } from '../../pure/summaries'
import { spotlightCardTitle } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card, CheckHook, CheckGroupRow, GateCell, GateCheckRow, UnitChecks, UnitMergeGate, WorkstreamMeta } from '../../types/domain'
import { ArenaStrip } from './ArenaStrip'
import { CheckGroupRowView } from './CheckGroupCard'
import { CountersignAction, CountersignRecord } from './CountersignAction'
import { PanelStrip } from './PanelStrip'
import { RoundHistoryGroup } from './RoundHistoryGroup'
import type { RenderCard } from './RoundHistoryGroup'

type DetailUnit = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type DetailPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type DetailArena = ReturnType<typeof computeWorkstreamArenas>[number]

/** The slice of the sidebar state a delivery unit reads. */
export interface UnitUi {
  ctx: PluginContext
  workstream: string
  wsCards: Card[]
  cardOpen: Readonly<Record<string, boolean>>
  /** The workstream's `GET /cards` meta (opt-in panel / gate summaries, unit names). */
  meta: WorkstreamMeta | null
  /** The 1s live-timer clock (ms since epoch). */
  nowMs: number
  /** The `/cards` snapshot anchor (ms) running-card timers tick from; null freezes them. */
  cardAnchorMs: number | null
}

/** Everything one contextual detail popover renders from. */
export interface DetailArgs {
  wsKey: string
  unit: DetailUnit
  ui: UnitUi
  current: Card[]
  hist: Card[]
  roundOf: ReadonlyMap<string, number>
  panel: DetailPanel | null
  arena: DetailArena | null
  renderCard: RenderCard
  histOpen: boolean
  onHist: () => void
  /** The live Merge Gate (with any applied manual refresh) and its Refresh control; null on one-line gates. */
  gate?: UnitMergeGate | null
  refresh?: GateRefreshUi | null
  /** The owner countersign target of the Unit's open failing set (`countersignRequest`), else null. */
  csRequest?: CountersignRequest | null
  /** Pins an auto-opened stage so its drawer stays open while the Unit settles. */
  pin?: ((stage: UnitStage) => void) | undefined
}

/** The single-flight `[↻ Refresh]` of a live Merge Gate (`unavailable`: an older gateway without the route). */
export interface GateRefreshUi {
  busy: boolean
  error: 'unavailable' | 'failed' | null
  onRefresh: () => void
}

interface DetailView {
  title: string
  tone: StageTone
  body: ReactNode
  /** The body already links the unit's PR (Gate, inline panel footer): the footer skips it. */
  prInBody?: boolean
}

const note = (text: string) => <p key="note" className="fc-sb-detail-note">{text}</p>

const stop = (e: MouseEvent, run: () => void) => {
  e?.stopPropagation?.()
  run()
}

const unitPrOf = (u: DetailUnit) => (u.url && posInt(u.number) ? { url: u.url, number: u.number } : null)

function unitPrLink(a: DetailArgs) {
  const pr = unitPrOf(a.unit)
  return pr ? <PrLink key="pr" ctx={a.ui.ctx} pr={{ url: pr.url }} className="fc-sb-pr" title={`Open PR #${pr.number}`}>{`#${pr.number}`}<Icon key="ext" name="ext" size={10} /></PrLink> : null
}

// A card the Unit's owner countersign covers renders settled: its findings stay, calm and muted.
function spotCards(a: DetailArgs, cards: readonly Card[]) {
  return [...cards].sort(newestFirst).map((c: Card) => a.renderCard(c, a.roundOf.get(c.id) ?? 0, { calmRunning: true, hidePhaseTag: true, hidePrLink: shouldHideCardPrLink(c.pr, a.unit), titleOverride: spotlightCardTitle(c, a.unit, cards), settled: countersignNamesCard(a.unit.countersign, c) }))
}

const phaseCards = (a: DetailArgs, stage: 'build' | 'code' | 'behavior') => cardsOfStage(a.current, stage)

function buildView(a: DetailArgs): DetailView {
  const cards = phaseCards(a, 'build')
  const body = [
    ...spotCards(a, cards),
    a.arena ? <ArenaStrip key={`arena:${a.arena.arena_id}`} ctx={a.ui.ctx} arena={a.arena} /> : null,
    cards.length || a.arena ? null : note('No Build card in this round yet.')
  ]
  return { title: `Build · ${wordOf(BUILD_WORD, a.unit.flow.impl) ?? 'Queued'}`, tone: stageTone(a.unit.flow.impl), body }
}

// The inline left-accented `Held` callout: red while checks fail, amber while they wait on CI.
function heldCallout(key: string, c: UnitChecks, lead: string, reason: string | null, id?: string) {
  return <div key={key} id={id} className="fc-sb-callout fc-vf-ck-held" data-tone={c.status === 'fail' ? 'bad' : 'warn'} data-kind="held" role={c.blocked ? 'status' : undefined}>
    <Icon key="i" name="attention" />
    <span key="b" className="fc-sb-callout-body"><span key="k" className="fc-sb-kind">{calloutKindLabel('held')}</span>{reason ? `${lead} · ${reason}` : lead}</span>
  </div>
}

// An expanded check group shows its `Held` callout when it blocks the checks, else its one-line summary.
const checkGroupBody = (row: CheckGroupRow, c: UnitChecks, id: string) =>
  row.heldLead ? heldCallout('held', c, row.heldLead, row.heldReason, id) : <p key="s" className="fc-vf-ck-row-sub" id={id}>{row.detail}</p>

const slowAttr = (t: CheckTimerView) => (t.slow ? 'true' : undefined)

const slowCue = (t: CheckTimerView) => (t.slow ? <span key="slow" className="fc-vf-slow-cue">{'Slow'}</span> : null)

// `5/7 · 2m 18s`: the check group value and, when timed, its live / final duration.
function rowValue(row: CheckGroupRow, t: CheckTimerView) {
  return <span key="v" className="fc-vf-ck-row-val">
    {row.value}
    {t.text ? [<span key="sep" className="fc-vf-ck-sep" aria-hidden="true">{' · '}</span>, <span key="d" className="fc-vf-ck-dur">{t.text}</span>] : null}
  </span>
}

function CheckGroupRow({ id, row, c, open, onToggle, nowMs }: { id: string; row: CheckGroupRow; c: UnitChecks; open: boolean; onToggle: () => void; nowMs: number }) {
  const t = checkTimer(c[row.key], row.state, nowMs)
  return <CheckGroupRowView id={id} rowKey={row.key} label={row.label} state={row.state} tone={row.tone} value={rowValue(row, t)} cue={slowCue(t)} slow={t.slow} open={open} onToggle={onToggle}>
    {checkGroupBody(row, c, `${id}-${row.key}`)}
  </CheckGroupRowView>
}

// One read-only hook row: status icon, public name, `Slow` cue and live / final timer.
function HookRow({ h, nowMs }: { h: CheckHook; nowMs: number }) {
  const t = checkTimer(h, h.status, nowMs, h.timeoutS)
  return <li className="fc-vf-hook" data-state={h.status} data-slow={slowAttr(t)}>
    <SbIcon key="i" name={wordOf(CK_ICON, h.status) ?? 'dash'} />
    <span key="n" className="fc-vf-hook-name" title={h.name}>{h.name}</span>
    {slowCue(t)}
    {t.text ? <span key="d" className="fc-vf-hook-dur">{t.text}</span> : null}
    <span key="sr" className="fc-sr">{`: ${wordOf(CK_SR, h.status) ?? h.status}`}</span>
  </li>
}

function hookList(c: UnitChecks, nowMs: number) {
  if (!c.hooks.length) return null
  return <div key="hooks" className="fc-vf-hooks-sec">
    <h4 key="h" className="fc-vf-hooks-h">{'Hooks'}</h4>
    <ul key="l" className="fc-vf-hooks" aria-label="Mechanical Verification hooks">
      {c.hooks.map((h, i) => <HookRow key={`${i}:${h.name}`} h={h} nowMs={nowMs} />)}
    </ul>
  </div>
}

// Harness · Formal Check disclosure rows; the blocking check group starts expanded and carries the
// `Held` callout. Blocked checks with no single blocking check group fall back to one stage-level callout.
// The per-hook list follows whenever the run reported hooks.
function ChecksBreakdown({ id, c, nowMs }: { id: string; c: UnitChecks; nowMs: number }) {
  const [choice, setChoice] = useState<Readonly<Record<string, boolean>>>({})
  const blocking = blockingCheckGroup(c)
  const rows = checkGroupRows(c)
  const stageHeld = c.blocked && !blocking ? heldCallout('stage-held', c, c.lead || 'AI checks held', c.reason) : null
  const why = !c.blocked && c.lead ? <p key="why" className="fc-vf-why"><b key="b">{c.lead}</b>{c.reason ? ` · ${c.reason}` : null}</p> : null
  return <div key="ck" className="fc-vf-ck-detail">
    <ul key="rows" className="fc-vf-ck-rows" aria-label="Mechanical Verification breakdown">
      {rows.map(row => {
        const open = choice[row.key] ?? row.key === blocking
        return <CheckGroupRow key={row.key} id={id} row={row} c={c} open={open} onToggle={() => setChoice({ ...choice, [row.key]: !open })} nowMs={nowMs} />
      })}
    </ul>
    {stageHeld}
    {why}
    {hookList(c, nowMs)}
  </div>
}

function checksView(a: DetailArgs): DetailView {
  const c = localChecksView(displayUnitChecks(a.unit.checks))
  const body = <ChecksBreakdown key={`ck:${domToken(a.unit.key)}`} id={`fc-sb-ck-${domToken(a.wsKey)}-${domToken(a.unit.key)}`} c={c} nowMs={a.ui.nowMs} />
  return { title: `Mechanical Verification · ${checksWord(c) || c.status}`, tone: checksTone(c.status, c.fastPath), body }
}

const stagePanel = (a: DetailArgs, stage: 'code' | 'behavior') => (a.panel && a.panel.lanes.some(l => stageOfPhase(l.phase) === stage) ? a.panel : null)

const COUNTERSIGNABLE: ReadonlySet<string> = new Set(['attention', 'needs_input', 'countersigned'])

// One Unit / round-level owner action in a rejected / inconclusive check drawer (it keeps its success banner as the
// check settles), and the read-only Countersign record once a countersign covers this check.
function countersignBlock(a: DetailArgs, stage: 'code' | 'behavior', state: string) {
  const req = a.csRequest ?? null
  const row = state === 'countersigned' ? a.unit.countersign : null
  const pin = a.pin
  return [
    COUNTERSIGNABLE.has(state) ? <CountersignAction key="cs" ctx={a.ui.ctx} request={req} changeRef={unitChangeRef(a.unit)} covers={req ? countersignCovers(req, a.unit.cards) : []} onEngage={pin ? () => pin(stage) : undefined} /> : null,
    row ? <CountersignRecord key="cs-rec" row={row} merged={!!a.unit.merged} /> : null
  ]
}

const emptyVerifyNote = (state: string) => note(state === 'fast' ? 'Covered by the Harness fast-path.' : 'Not started in this round yet.')

function verifyView(a: DetailArgs, stage: 'code' | 'behavior'): DetailView {
  const cards = phaseCards(a, stage)
  const state = stage === 'code' ? a.unit.flow.diff : a.unit.flow.bb
  const panel = stagePanel(a, stage)
  const inline = shouldInlinePanelFooter(panel, cards)
  const unitPr = unitPrOf(a.unit)
  const body = [
    ...spotCards(a, cards),
    panel ? <PanelStrip key={`panel:${panel.id}`} ctx={a.ui.ctx} panel={panel} workstream={a.ui.workstream} showQuote={shouldShowPanelQuote(panel, cards)} inline={inline} unitPr={unitPr} summary={panelAttentionSummary(a.ui.meta?.panel_summaries, panel)} /> : null,
    cards.length || panel ? null : emptyVerifyNote(state),
    ...countersignBlock(a, stage, state)
  ]
  return { title: `${stage === 'code' ? 'Code' : 'Behavior'} Check · ${wordOf(VF_WORD, state) ?? state}`, tone: stageTone(state), body, prInBody: inline && !!unitPr }
}

function gateNote(u: DetailUnit) {
  if (u.flow.gate.state === 'merged') return 'Squash-merged after the Merge Gate passed.'
  if (u.kind === 'local') return 'Publishes once Code Check and Behavior Check pass.'
  return 'Merges once Code Check, Behavior Check and CI pass on the exact head.'
}

// A ready plain-English Merge Gate / CI hold of an unmerged PR unit: red while the unit is blocked, else amber.
function gateHoldCallout(a: DetailArgs) {
  const s = unitGateSummary(a.ui.meta?.gate_summaries, a.unit)
  return s
    ? <div key="gate-hold" className="fc-sb-callout" data-tone={a.unit.state === 'attention' ? undefined : 'warn'} data-kind="gate" role="note">
      <Icon key="i" name="attention" />
      <span key="b" className="fc-sb-callout-body"><span key="k" className="fc-sb-kind">{'Merge Gate'}</span><SummaryText headline={s.headline} detail={s.detail} /></span>
    </div>
    : null
}

// One read-only CI check: status icon, public name, `Optional`, duration. Never a URL or log.
function GateCheckItem({ c }: { c: GateCheckRow }) {
  return <li className="fc-vf-hook" data-state={c.status}>
    <SbIcon key="i" name={wordOf(CK_ICON, c.status) ?? 'dash'} />
    <span key="n" className="fc-vf-hook-name" title={c.name}>{c.name}</span>
    {c.optional ? <span key="o" className="fc-vf-hook-opt">{'Optional'}</span> : null}
    {c.durationS !== null ? <span key="d" className="fc-vf-hook-dur">{fmtDur(c.durationS)}</span> : null}
    <span key="sr" className="fc-sr">{`: ${wordOf(CK_SR, c.status) ?? c.status}${c.optional ? ', optional' : ''}`}</span>
  </li>
}

function gateRowBody(g: UnitMergeGate, cell: GateCell, id: string) {
  const rows = cell.key === 'ci' ? g.checks : []
  const sub = cell.key === 'ci' && g.truncated ? `${cell.sub ?? cell.detail} · Showing the first ${rows.length} checks.` : cell.sub ?? (rows.length ? null : cell.detail)
  return [
    sub ? <p key="s" className="fc-vf-ck-row-sub" id={id}>{sub}</p> : null,
    rows.length ? <ul key="l" id={sub ? undefined : id} className="fc-vf-hooks fc-vf-ci-checks" aria-label="CI checks">{rows.map((c, i) => <GateCheckItem key={`${i}:${c.name}`} c={c} />)}</ul> : null
  ]
}

const gateRowValue = (cell: GateCell) => <span key="v" className="fc-vf-ck-row-val">
  {cell.detail}
  {cell.durationS !== null ? [<span key="sep" className="fc-vf-ck-sep" aria-hidden="true">{' · '}</span>, <span key="d" className="fc-vf-ck-dur">{fmtDur(cell.durationS)}</span>] : null}
</span>

// CI · Reviews · Branch disclosure rows; CI starts open unless it passed.
function GateBreakdown({ id, g }: { id: string; g: UnitMergeGate }) {
  const [choice, setChoice] = useState<Readonly<Record<string, boolean>>>({})
  return <ul className="fc-vf-ck-rows" aria-label="Merge Gate breakdown">
    {[g.ci, g.reviews, g.branch].map(cell => {
      const open = choice[cell.key] ?? (cell.key === 'ci' && cell.state !== 'pass')
      return <CheckGroupRowView key={cell.key} id={id} rowKey={cell.key} label={cell.label} state={cell.state} value={gateRowValue(cell)} open={open} onToggle={() => setChoice({ ...choice, [cell.key]: !open })}>
        {gateRowBody(g, cell, `${id}-${cell.key}`)}
      </CheckGroupRowView>
    })}
  </ul>
}

const gateCallout = (key: string, text: string) => <div key={key} className="fc-sb-callout" data-tone="warn" data-kind="gate" role="note">
  <Icon key="i" name="attention" />
  <span key="b" className="fc-sb-callout-body"><span key="k" className="fc-sb-kind">{'Merge Gate'}</span>{text}</span>
</div>

function refreshNotice(r: GateRefreshUi | null | undefined) {
  if (r?.error === 'unavailable') return note('Refresh is not available on this gateway; the gate updates on the next poll.')
  return r?.error === 'failed' ? gateCallout('refresh-failed', "Couldn't refresh the Merge Gate. Showing the last result.") : null
}

function liveGateView(a: DetailArgs, g: UnitMergeGate): DetailView {
  const head = g.head ? ` for head ${g.head.slice(0, 7)}` : ''
  const body = [
    g.unreachable ? gateCallout('gate-error', `Couldn't reach ${g.forgeLabel}. The gate stays closed until CI is confirmed${head}.`) : gateHoldCallout(a),
    refreshNotice(a.refresh),
    <GateBreakdown key={`gate:${domToken(a.unit.key)}`} id={`fc-sb-gate-${domToken(a.wsKey)}-${domToken(a.unit.key)}`} g={g} />
  ]
  return { title: `Merge Gate · ${g.pill}`, tone: g.tone as StageTone, body, prInBody: true }
}

function gateView(a: DetailArgs): DetailView {
  if (a.gate) return liveGateView(a, a.gate)
  const u = a.unit
  const g = gateNodeView(u.flow.gate)
  const pub = u.cards.filter((c: Card) => u.publishIds.includes(c.id))
  const body = [gateHoldCallout(a), pub.length ? spotCards(a, pub) : note(gateNote(u)), unitPrLink(a)]
  return { title: g.sub ? `${g.label} · ${g.sub}` : g.label, tone: gateTone(u.flow.gate), body, prInBody: true }
}

function historyView(a: DetailArgs): DetailView {
  const r = a.unit.flow.retry
  const body = [
    r ? note(`${retryTitle(r)}.`) : null,
    a.hist.length
      ? <RoundHistoryGroup key="hist" wsKey={a.wsKey} unit={a.unit} cards={a.hist} open={a.histOpen} onToggle={a.onHist} renderCard={a.renderCard} cardOpen={a.ui.cardOpen} cardAnchorMs={a.ui.cardAnchorMs} />
      : note('No earlier rounds.')
  ]
  return { title: r ? `Retry ${r.n}${r.max ? ` of ${r.max}` : ''}` : 'Round history', tone: r?.state === 'active' ? 'warn' : 'wait', body }
}

const VIEWS: Readonly<Record<UnitStage, (a: DetailArgs) => DetailView>> = {
  build: buildView,
  checks: checksView,
  code: a => verifyView(a, 'code'),
  behavior: a => verifyView(a, 'behavior'),
  gate: gateView,
  history: historyView
}

// The footer: one `#N ↗` unit PR link (unless the body already links it), the 7-char head commit of
// the Mechanical Verification receipt, and `Full log ▸` into round history.
const footSha = (stage: UnitStage, args: DetailArgs) => (stage === 'checks' ? args.unit.checks?.headSha ?? null : null)

// Both labels share one grid cell (`.fc-sb-swap`), so the slot keeps one width while busy (zero footer shift).
function swapLabel(busy: boolean, rest: string, active: string, className = '') {
  return <span key="l" className={`fc-sb-swap ${className}`.trim()}>
    <span key="r" aria-hidden={busy ? 'true' : undefined}>{rest}</span>
    <span key="b" aria-hidden={busy ? undefined : 'true'}>{active}</span>
  </span>
}

// The live Merge Gate footer: one change link (`#N ↗` / `!N ↗`), `Head`, freshness and a single-flight Refresh.
function gateFoot(a: DetailArgs, g: UnitMergeGate) {
  const r = a.refresh
  const busy = !!r?.busy
  const fresh = formatFreshness(g, a.ui.nowMs, r?.error === 'failed')
  return <div key="f" className="fc-sb-detail-f">
    {g.url ? <PrLink key="pr" ctx={a.ui.ctx} pr={{ url: g.url }} className="fc-sb-pr" title={`Open ${g.changeRef}`}>{g.changeRef}<Icon key="ext" name="ext" size={10} /></PrLink> : null}
    {g.head ? <span key="sha" className="fc-sb-detail-sha" title="Exact head commit">{'Head '}<code>{g.head.slice(0, 7)}</code></span> : null}
    <span key="fr" className="fc-sb-detail-fresh" data-tone={fresh.tone ?? undefined} aria-live="polite">{swapLabel(busy, fresh.text, 'Checking…')}</span>
    {r ? <button key="rf" type="button" className="fc-sb-btn fc-sb-refresh" data-action="refresh-gate" disabled={busy || r.error === 'unavailable'} aria-busy={busy ? 'true' : undefined} aria-label="Refresh the Merge Gate from the forge" onClick={(e: MouseEvent) => stop(e, r.onRefresh)}><Icon key="i" name="retry" size={11} />{swapLabel(busy, 'Refresh', 'Refreshing…', 'fc-sb-refresh-l')}</button> : null}
  </div>
}

function detailFoot(stage: UnitStage, v: DetailView, args: DetailArgs, onSelect: (stage: UnitStage | '') => void) {
  if (stage === 'gate' && args.gate) return gateFoot(args, args.gate)
  const pr = v.prInBody ? null : unitPrLink(args)
  const sha = footSha(stage, args)
  const log = stage !== 'history' && args.hist.length > 0
  if (!(pr || sha || log)) return null
  return <div key="f" className="fc-sb-detail-f">
    {pr}
    {sha ? <span key="sha" className="fc-sb-detail-sha" title="Exact head commit">{'Head '}<code>{sha.slice(0, 7)}</code></span> : null}
    {log ? <button key="log" type="button" className="fc-sb-linkbtn fc-sb-fulllog" data-action="open-history" onClick={(e: MouseEvent) => stop(e, () => onSelect('history'))}>{'Full log ▸'}</button> : null}
  </div>
}

// One contextual popover, inline beneath the selected spine stage: its current-round cards (with
// their Reply in chat / Publish PR actions), the panel footer, and `Full log ▸` into round history.
export function UnitDetail({ id, stage, args, onSelect }: { id: string; stage: UnitStage; args: DetailArgs; onSelect: (stage: UnitStage | '') => void }) {
  const v = VIEWS[stage](args)
  return <div className="fc-sb-detail" id={id} data-stage={stage} data-tone={v.tone} role="region" aria-label={v.title}>
    <div key="h" className="fc-sb-detail-h">
      <span key="d" className="fc-sb-detail-dot" aria-hidden="true" />
      <span key="t" className="fc-sb-detail-t">{v.title}</span>
      <button key="x" type="button" className="fc-sb-iconbtn" data-action="close-detail" aria-label="Close details" onClick={(e: MouseEvent) => stop(e, () => onSelect(''))}>
        <Icon name="x" size={11} />
      </button>
    </div>
    <div key="b" className="fc-sb-detail-b">{v.body}</div>
    {detailFoot(stage, v, args, onSelect)}
  </div>
}
