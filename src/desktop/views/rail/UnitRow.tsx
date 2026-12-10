import type { PluginContext } from '@hermes/plugin-sdk'
import { useCardClock } from '../../api/clock'
import { pageHref, useRoute } from '../../api/routes'
import { useState } from '../../api/runtime'
import { taxonomyLabel } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { Glyph } from '../../components/Glyph'
import type { ScreenQuery } from '../../components/ScreenState'
import { ScreenState } from '../../components/ScreenState'
import { Spine } from '../../components/Spine'
import { fmtDur } from '../../pure/formatters'
import { byPhase, isPass, phaseWord, tally } from '../../pure/unitView'
import type { InboxItemV2, TaxonomyResponse, UnitDetailV2, UnitSummaryV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { NavLink } from './NavLink'
import { kindLabel, liveSeconds, stageLabels } from './railData'
import { checksOf, domId, isBuild, isVerify, newestCards, UnitSpine } from './UnitSpine'
import type { StageCode } from './UnitSpine'

const CHEVRON = <svg className="fc2-chev" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m6 3.5 4.5 4.5L6 12.5" /></svg>

/** Queued and merged rows are one line: the spine appears only where it carries information. */
const isQuiet = (u: UnitSummaryV2) => u.state === 'queued' || u.state === 'merged'

function UnitTime({ unit }: { unit: UnitDetailV2 }) {
  const text = fmtDur(liveSeconds(unit, useCardClock(unit.live_anchors_ms.length > 0)))
  return <span className="fc2-urow-time" title="Active time">{text}</span>
}

/** Running: the spinner and the live active time (once the detail loads); queued or merged: the served badge. */
function RightSlot({ unit, live }: { unit: UnitSummaryV2; live: UnitDetailV2 | undefined }) {
  if (unit.state === 'running') {
    return <span className="fc2-urow-run">
      <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="spin" label="Running" /></span>
      {live === undefined ? null : <UnitTime key="t" unit={live} />}
    </span>
  }
  return isQuiet(unit) ? <span className="fc2-urow-muted">{unit.badge}</span> : null
}

const checkTally = (name: string, rows: readonly { state: string }[]) => (rows.length > 0 ? `${name} ${tally(rows, isPass)}` : null)

/** The served tally of the stage the unit is at: the Build model, `Harness n/m`, `Code n/m · …` or `CI n/m`. */
function featuredTally(u: UnitDetailV2, taxonomy: TaxonomyResponse | null): string | null {
  const cards = newestCards(u)
  if (u.featured_stage === 'build') return cards.find(isBuild)?.model_short ?? null
  if (u.featured_stage === 'mechanical_verification') return checkTally('Harness', checksOf(u, 'harness'))
  if (u.featured_stage === 'merge_gate') return checkTally('CI', checksOf(u, 'ci'))
  if (u.featured_stage !== 'ai_verification') return null
  const phases = byPhase(cards.filter(isVerify)).map(([p, cs]) => `${phaseWord(p, taxonomy?.card_phases)} ${tally(cs, c => c.verdict !== null)}`)
  return phases.length > 0 ? phases.join(' · ') : null
}

interface LineProps { unit: UnitSummaryV2; live: UnitDetailV2 | undefined; item: InboxItemV2 | undefined; taxonomy: TaxonomyResponse | null }

/** The phase line: the need-you verb; else the stage it is at (running) or its served badge, then the context or tally. */
function PhaseLine({ unit, live, item, taxonomy }: LineProps) {
  if (item?.needs_you === true) return <Badge tone="warn">{kindLabel(taxonomy, item.kind)}</Badge>
  const lead = unit.state === 'running' ? taxonomyLabel(taxonomy, 'stages', unit.featured_stage) : <span className="fc2-tone" data-tone={unit.tone ?? 'muted'}>{unit.badge}</span>
  const detail = item?.context ?? (live === undefined ? null : featuredTally(live, taxonomy))
  return <span className="fc2-urow-phase">
    {lead}
    {detail === null ? null : ` · ${detail}`}
  </span>
}

/** Line 2: the four-stage spine, the phase line and the change number. */
function Line2(p: LineProps) {
  return <span className="fc2-urow-sub">
    <Spine key="s" states={p.unit.spine} labels={stageLabels(p.taxonomy)} />
    <PhaseLine key="p" {...p} />
    {p.unit.change ? <span key="c" className="fc2-mono fc2-urow-pr">{`#${p.unit.change.change_id}`}</span> : null}
  </span>
}

/** The unit's served detail; a payload without a `units` array (outside the contract) finds none rather than throwing. */
function servedUnit(detail: WorkstreamDetailResponse | undefined, key: string): UnitDetailV2 | undefined {
  const units: unknown = detail?.units
  return Array.isArray(units) ? (units as readonly UnitDetailV2[]).find(u => u.key === key) : undefined
}

export interface UnitRowProps {
  ctx: PluginContext
  workstream: string
  unit: UnitSummaryV2
  /** The section's one workstream detail query (never one per row). */
  detail: ScreenQuery<WorkstreamDetailResponse>
  paused: boolean
  item: InboxItemV2 | undefined
  taxonomy: TaxonomyResponse | null
  open: boolean
  onToggle: () => void
  wide: boolean
}

/**
 * A unit disclosure row: a click opens or closes its Signal Spine in place and never navigates, at any width. Only
 * the `↗` (and "Open in Inspector ↗" inside the spine) changes the main canvas, always naming ws, unit and stage.
 */
export function UnitRow(p: UnitRowProps) {
  const [stage, setStage] = useState<StageCode | null>(null)
  const route = useRoute()
  const key = p.unit.key
  const live = servedUnit(p.detail.data, key)
  const bodyId = domId('ub', p.workstream, key)
  const shown = route.tab === 'workstreams' && route.ws === p.workstream && route.unit === key
  return <li className="fc2-u" data-unit={key} data-state={p.unit.state} data-open={p.open ? 'true' : 'false'}>
    <div key="top" className="fc2-u-top">
      <button key="row" type="button" className="fc2-urow" data-action="toggle-unit" data-unit={key} data-state={p.unit.state}
        aria-expanded={p.open ? 'true' : 'false'} aria-controls={p.open ? bodyId : undefined} onClick={p.onToggle}>
        {CHEVRON}
        <span key="t" className="fc2-urow-title">{p.unit.title}</span>
        <RightSlot key="r" unit={p.unit} live={live} />
        {isQuiet(p.unit) ? null : <Line2 key="l2" unit={p.unit} live={live} item={p.item} taxonomy={p.taxonomy} />}
      </button>
      <NavLink key="open" className="fc2-u-open" href={pageHref({ tab: 'workstreams', ws: p.workstream, unit: key, stage: stage ?? p.unit.featured_stage })}
        label={`Open ${p.unit.title} in the Inspector`} current={shown}>{null}</NavLink>
    </div>
    {p.open ? <ScreenState key="body" query={p.detail} paused={p.paused}>
      {() => (live === undefined ? <p className="fc2-rail-calm">{'That unit is not in this workstream.'}</p>
        : <UnitSpine ctx={p.ctx} workstream={p.workstream} unit={live} item={p.item} taxonomy={p.taxonomy} wide={p.wide} stage={stage} onStage={setStage} bodyId={bodyId} />)}
    </ScreenState> : null}
  </li>
}
