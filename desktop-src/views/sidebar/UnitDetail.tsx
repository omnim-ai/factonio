import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactNode } from 'react'
import { Icon } from '../../components/Icons'
import { PrLink } from '../../components/PrLink'
import { CK_WORD, VF_WORD, gateNodeView, retryTitle } from '../../pure/pipeline'
import { checksTone, gateTone, shouldShowPanelQuote, stageTone } from '../../pure/sidebar'
import type { StageTone, UnitStage } from '../../pure/sidebar'
import type { computeWorkstreamArenas, computeWorkstreamPanels } from '../../pure/panels'
import { spotlightCardTitle } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import { ArenaStrip } from './ArenaStrip'
import { PanelStrip } from './PanelStrip'
import { RoundHistoryGroup } from './RoundHistoryGroup'
import type { RenderCard } from './RoundHistoryGroup'
import { BUILD_WORD } from './UnitPipeline'

type DetailUnit = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type DetailPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type DetailArena = ReturnType<typeof computeWorkstreamArenas>[number]

/** The slice of the sidebar state a delivery unit reads. */
export interface UnitUi {
  ctx: PluginContext
  tenant: string
  wsCards: Card[]
  cardOpen: Readonly<Record<string, boolean>>
}

/** Everything one contextual detail strip renders from. */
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
}

interface DetailView {
  title: string
  tone: StageTone
  body: ReactNode
}

const PHASE: Readonly<Record<'build' | 'code' | 'behavior', string>> = { build: 'implement', code: 'verify-diff', behavior: 'verify-blackbox' }

const note = (text: string) => <p key="note" className="fc-sb-detail-note">{text}</p>

function spotCards(a: DetailArgs, cards: readonly Card[]) {
  return cards.map((c: Card) => a.renderCard(c, a.roundOf.get(c.id) ?? 0, { calmRunning: true, hidePhaseTag: true, titleOverride: spotlightCardTitle(c, a.unit, cards) }))
}

const phaseCards = (a: DetailArgs, stage: 'build' | 'code' | 'behavior') => a.current.filter((c: Card) => c.phase === PHASE[stage])

function buildView(a: DetailArgs): DetailView {
  const cards = phaseCards(a, 'build')
  const body = [
    ...spotCards(a, cards),
    a.arena ? <ArenaStrip key={`arena:${a.arena.arena_id}`} ctx={a.ui.ctx} arena={a.arena} /> : null,
    cards.length || a.arena ? null : note('No Build card in this round yet.')
  ]
  return { title: `Build · ${BUILD_WORD[a.unit.flow.impl] || 'queued'}`, tone: stageTone(a.unit.flow.impl), body }
}

const checksWord = (c: DetailUnit['checks']) => (c?.fastPath ? 'passed, fast-path' : CK_WORD[String(c?.status)] || 'not run')

function checksView(a: DetailArgs): DetailView {
  const c = a.unit.checks
  const word = checksWord(c)
  const body = c?.lead
    ? <p key="why" className="fc-vf-why" role={c.blocked ? 'status' : undefined}><b key="b">{c.lead}</b>{c.reason ? ` · ${c.reason}` : null}</p>
    : note('Harness, Formal Check and CI ran on this exact commit.')
  return { title: `Automated Checks · ${word}`, tone: checksTone(c?.status, c?.fastPath), body }
}

function verifyView(a: DetailArgs, stage: 'code' | 'behavior'): DetailView {
  const cards = phaseCards(a, stage)
  const phase = PHASE[stage]
  const state = stage === 'code' ? a.unit.flow.diff : a.unit.flow.bb
  const panel = a.panel && a.panel.lanes.some(l => l.phase === phase) ? a.panel : null
  const body = [
    ...spotCards(a, cards),
    panel ? <PanelStrip key={`panel:${panel.id}`} ctx={a.ui.ctx} panel={panel} tenant={a.ui.tenant} showQuote={shouldShowPanelQuote(panel, cards)} /> : null,
    cards.length || panel ? null : note(state === 'fast' ? 'Covered by the Harness fast-path.' : 'Not started in this round yet.')
  ]
  return { title: `${stage === 'code' ? 'Code' : 'Behavior'} Check · ${VF_WORD[state] || state}`, tone: stageTone(state), body }
}

function gateNote(u: DetailUnit) {
  if (u.flow.gate.state === 'merged') return 'Squash-merged after the Merge Gate passed.'
  if (u.kind === 'local') return 'Publishes once Code Check and Behavior Check pass.'
  return 'Merges once Code Check, Behavior Check and CI pass on the exact head.'
}

function gateView(a: DetailArgs): DetailView {
  const u = a.unit
  const g = gateNodeView(u.flow.gate)
  const pub = u.cards.filter((c: Card) => u.publishIds.includes(c.id))
  const body = [
    pub.length ? spotCards(a, pub) : note(gateNote(u)),
    u.url ? <PrLink key="pr" ctx={a.ui.ctx} pr={{ url: u.url }} className="fc-sb-pr" title={`Open PR #${u.number}`}>{`#${u.number}`}<Icon key="ext" name="ext" size={10} /></PrLink> : null
  ]
  return { title: g.sub ? `${g.label} · ${g.sub}` : g.label, tone: gateTone(u.flow.gate), body }
}

function historyView(a: DetailArgs): DetailView {
  const r = a.unit.flow.retry
  const body = [
    r ? note(`${retryTitle(r)}.`) : null,
    a.hist.length
      ? <RoundHistoryGroup key="hist" wsKey={a.wsKey} unit={a.unit} cards={a.hist} open={a.histOpen} onToggle={a.onHist} renderCard={a.renderCard} cardOpen={a.ui.cardOpen} />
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

// One contextual strip beneath the spine for the selected stage: its current-round cards (with
// their Reply in chat / Publish PR actions), the panel strip, and `Full log ▸` into round history.
export function UnitDetail({ id, stage, args, onSelect }: { id: string; stage: UnitStage; args: DetailArgs; onSelect: (stage: UnitStage | '') => void }) {
  const v = VIEWS[stage](args)
  const stop = (e: MouseEvent, run: () => void) => {
    e?.stopPropagation?.()
    run()
  }
  return <div className="fc-sb-detail" id={id} data-stage={stage} data-tone={v.tone} role="region" aria-label={v.title}>
    <div key="h" className="fc-sb-detail-h">
      <span key="d" className="fc-sb-detail-dot" aria-hidden="true" />
      <span key="t" className="fc-sb-detail-t">{v.title}</span>
      <button key="x" type="button" className="fc-sb-iconbtn" data-action="close-detail" aria-label="Close details" onClick={(e: MouseEvent) => stop(e, () => onSelect(''))}>
        <Icon name="x" size={11} />
      </button>
    </div>
    <div key="b" className="fc-sb-detail-b">{v.body}</div>
    {stage !== 'history' && args.hist.length
      ? <div key="f" className="fc-sb-detail-f">
        <button type="button" className="fc-sb-linkbtn fc-sb-fulllog" data-action="open-history" onClick={(e: MouseEvent) => stop(e, () => onSelect('history'))}>{'Full log ▸'}</button>
      </div>
      : null}
  </div>
}
