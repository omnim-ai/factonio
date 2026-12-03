import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactElement, ReactNode } from 'react'
import type { sidebarTrail } from '../../api/queries'
import { copyCardId } from '../../api/host'
import { useEffect } from '../../api/runtime'
import { CardDuration } from '../../components/CardTimer'
import { Icon } from '../../components/Icons'
import { ModePill, VendorChip } from '../../components/PrLink'
import { barrierStr, cardText } from '../../pure/barrier'
import { BADGED_MODES } from '../../pure/constants'
import { isCardRunning } from '../../pure/cardTimers'
import { fmtTime, formatPhaseModelLabel, verdictTone } from '../../pure/formatters'
import { PANEL_TONE, arenaStatusInfo, mixedPhases } from '../../pure/panels'
import type { computeWorkstreamArenas, computeWorkstreamPanels, workstreamMode } from '../../pure/panels'
import type { publishEligibility } from '../../pure/publish'
import { stageOfPhase } from '../../pure/sidebar'
import { rawDiagnostics } from '../../pure/summaries'
import type { RawDiagnostics } from '../../pure/summaries'
import type { Card } from '../../types/domain'
import { ArenaCandidateChip, ArenaJudgeChip } from './ArenaStrip'
import { CardDecisions } from './TrailStrip'

type DrawerPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type DrawerLane = DrawerPanel['lanes'][number]
type DrawerArena = ReturnType<typeof computeWorkstreamArenas>[number]
type DrawerMode = ReturnType<typeof workstreamMode>
type DrawerPublish = ReturnType<typeof publishEligibility>

/** One `<dt>`/`<dd>` pair of the card drawer. */
type DrawerRow = (k: string, label: string, value: ReactNode, extra?: { full?: boolean; className?: string }) => ReactElement[]

function panelRows(c: Card, panel: DrawerPanel, row: DrawerRow) {
  const lane = panel.lanes.find((l: DrawerLane) => l.cardId === c.id)
  const peers = panel.lanes.filter((l: DrawerLane) => l.cardId !== c.id)
  const mixed = mixedPhases(panel.lanes)
  const pos = lane ? panel.lanes.indexOf(lane) + 1 : null
  return [
    ...row('panel', 'Panel', [
      <span key="id" className="fc-sb-mono">{panel.id}</span>,
      <span key="c" className="fc-sb-tag" data-tone={PANEL_TONE[panel.consensus]} title={panel.reason || undefined}>
        {panel.consensus}
      </span>
    ]),
    ...(lane
      ? row('lane', 'Lane', [
          <VendorChip key="v" lane={lane} mixed={mixed} />,
          <span key="n" className="fc-sb-lane">{`lane ${pos}/${panel.lanes.length}`}</span>
        ])
      : []),
    ...(peers.length ? row('peers', 'Peers', peers.map((l: DrawerLane) => <VendorChip key={l.cardId} lane={l} mixed={mixed} />)) : []),
    ...(panel.reason ? row('missing', 'Missing', panel.reason, { className: 'fc-sb-mono' }) : [])
  ]
}

function modeReadOnlyTag(mode: DrawerMode) {
  return mode.readOnly ? <span key="ro" className="fc-sb-tag" data-tone="warn">{'read-only'}</span> : null
}

function reportRows(mode: DrawerMode, row: DrawerRow, onReport: (() => void) | null) {
  return row('report', 'Report', [
    <span key="s" className="fc-sb-tag" data-tone={mode.reportExists ? 'pass' : undefined}>
      {mode.reportExists ? 'ready' : 'pending'}
    </span>,
    mode.reportExists && onReport
      ? <button key="n" type="button" className="fc-sb-linkbtn fc-sb-mono" data-action="open-report" aria-haspopup="dialog" title="Open investigation.md (read-only)" onClick={(e: MouseEvent) => { e?.stopPropagation?.(); onReport() }}>
        {'investigation.md'}
      </button>
      : mode.reportName ? <span key="n" className="fc-sb-mono" title={mode.reportName}>{mode.reportName}</span> : null
  ])
}

function modeRows(mode: DrawerMode | null, row: DrawerRow, onReport: (() => void) | null) {
  if (!mode?.mode) return []
  const out = row('mode', 'Mode', BADGED_MODES.has(mode.mode)
    ? [<ModePill key="p" mode={mode} />, modeReadOnlyTag(mode)]
    : [<span key="k" className="fc-sb-mono">{mode.mode}</span>, modeReadOnlyTag(mode)])
  if (mode.mode !== 'investigate') return out
  return [...out, ...reportRows(mode, row, onReport)]
}

function arenaIdentityRows(c: Card, arena: DrawerArena | null, row: DrawerRow, id: string) {
  const target = arena?.target || barrierStr(c.arena_target)
  const st = arena && !arena.legacy ? arenaStatusInfo(arena) : null
  const slot = barrierStr(c.arena_slot)
  return [
    ...row('arena', 'Arena', [
      <span key="id" className="fc-sb-mono" title={id}>{id}</span>,
      target ? <span key="t" className="fc-sb-arena-target" title="Arena target">{target}</span> : null,
      st ? <span key="s" className="fc-sb-tag" data-tone={st.tone} title={st.title}>{st.label}</span> : null
    ]),
    ...row('role', 'Role', c.arena_role === 'judge' ? 'judge' : `candidate${slot ? ` · ${slot}` : ''}`, { className: 'fc-sb-mono' })
  ]
}

function arenaMemberRows(arena: DrawerArena, row: DrawerRow) {
  return [
    ...(arena.candidates.length ? row('candidates', 'Candidates', arena.candidates.map((x: DrawerArena['candidates'][number], i: number) => <ArenaCandidateChip key={x.task_id || `c${i}`} cand={x} />)) : []),
    ...row('judge', 'Judge', <ArenaJudgeChip judge={arena.judge} />)
  ]
}

function arenaRows(c: Card, arena: DrawerArena | null, row: DrawerRow) {
  const id = barrierStr(c.arena_id)
  if (!id || (c.arena_role !== 'candidate' && c.arena_role !== 'judge')) return []
  const out = arenaIdentityRows(c, arena, row, id)
  if (!arena || arena.legacy) return out
  return [...out, ...arenaMemberRows(arena, row)]
}

// Verify cards never show the local target they check; a malformed target shows nothing.
function drawerLocalTarget(c: Card) {
  const t = c.local_target
  if (!t || typeof t !== 'object' || stageOfPhase(c.phase) === 'code' || stageOfPhase(c.phase) === 'behavior') return null
  return t
}

function localVerifyValue(v: DrawerPublish['verification'] | undefined) {
  return v ? <span className="fc-sb-tag" data-tone={v.verified ? 'pass' : undefined} title={v.reason || undefined}>
    {v.label}
  </span> : 'unknown'
}

function localTargetRows(c: Card, publish: DrawerPublish | null, row: DrawerRow) {
  const t = drawerLocalTarget(c)
  if (!t) return []
  const branch = barrierStr(t.branch)
  if (!branch) return []
  const base = barrierStr(t.base_branch)
  const sha = barrierStr(String(t.head_sha ?? ''))
  const v = publish?.verification
  return [
    ...row('branch', 'Branch', `${branch}${base ? ` → ${base}` : ''}`, { className: 'fc-sb-mono' }),
    ...(sha ? row('head', 'Head', <span className="fc-sb-mono" title={sha}>{sha.slice(0, 7)}</span>) : []),
    ...row('verify', 'Verify', localVerifyValue(v)),
    ...row('pr', 'PR', 'local only', { className: 'fc-sb-mono' })
  ]
}

function cardOutcomeRows(c: Card, row: DrawerRow) {
  const tone = verdictTone(c.verdict)
  return [
    ...(Array.isArray(c.parents) && c.parents.length
      ? row('parents', 'Parents', c.parents.map((p: string) => <span key={p} className="fc-sb-chip">{cardText(p, '—')}</span>))
      : []),
    ...(c.verdict ? row('verdict', 'Verdict', <span className="fc-sb-tag" data-tone={tone || undefined}>{cardText(c.verdict)}</span>) : []),
    ...(c.last_outcome ? row('outcome', 'Outcome', cardText(String(c.last_outcome).replace(/_/g, ' ')), { className: 'fc-sb-mono' }) : [])
  ]
}

// Raw details & diagnostics: a native disclosure, collapsed by default, holding the raw text a
// plain-English summary replaced (barrier-checked like every drawer field).
function rawRows(raw: RawDiagnostics) {
  if (!raw.fields.length) return []
  return [<dd key="raw" className="fc-sb-full" data-field="raw-diagnostics">
    <details className="fc-sb-raw">
      <summary key="s" className="fc-sb-raw-sum"><Icon key="c" name="chev" className="fc-sb-chev" size={10} />{'Raw details & diagnostics'}</summary>
      <dl key="l" className="fc-sb-raw-dl">
        {raw.fields.flatMap(([k, label, v]) => [<dt key={`${k}-t`}>{label}</dt>, <dd key={`${k}-d`} data-raw={k}>{cardText(v)}</dd>])}
      </dl>
    </details>
  </dd>]
}

export function CardDrawer({ ctx, card: c, id, trail, panel, mode, arena, publish, onReport, cardAnchorMs = null }: { ctx: PluginContext; card: Card; id: string; trail: ReturnType<typeof sidebarTrail> | null; panel: DrawerPanel | null; mode: DrawerMode | null; arena: DrawerArena | null; publish: DrawerPublish | null; onReport: (() => void) | null; cardAnchorMs?: number | null }) {
  const shown = trail?.drawerShown
  useEffect(() => shown?.(), [shown])
  const running = isCardRunning(c)
  const rework = stageOfPhase(c.phase) === 'build' && Number(c.runs) > 1
  const raw = rawDiagnostics(c)
  const row: DrawerRow = (k, label, value, extra) => [
    <dt key={`${k}-t`} className={extra?.full ? 'fc-sb-full' : undefined}>{label}</dt>,
    <dd key={`${k}-d`} data-field={k} className={extra?.className}>{value}</dd>
  ]
  // Clicks inside the drawer never toggle the card, so its text stays selectable.
  return <dl className="fc-sb-drawer" id={id} onClick={(e: MouseEvent) => e?.stopPropagation?.()}>
    {[
      ...modeRows(mode, row, onReport),
      ...row('model', 'Model', cardText(formatPhaseModelLabel(c), '—'), { className: 'fc-sb-mono' }),
      ...localTargetRows(c, publish, row),
      ...arenaRows(c, arena, row),
      ...(panel ? panelRows(c, panel, row) : []),
      ...row('runs', 'Runs', [
        <span key="n" className="fc-sb-mono">{String(c.runs ?? 1)}</span>,
        rework ? <span key="rw" className="fc-sb-tag" data-tone="warn">{`Retried · ${c.runs} runs`}</span> : null
      ]),
      ...row('active', 'Active', <CardDuration baseSeconds={c.active_duration_seconds} running={running} anchorMs={cardAnchorMs} fallback="—" />, { className: 'fc-sb-mono' }),
      ...row('wall', 'Wall', <CardDuration baseSeconds={c.elapsed_seconds} running={running} anchorMs={cardAnchorMs} fallback="—" />, { className: 'fc-sb-mono' }),
      ...row('created', 'Created', fmtTime(c.created_at), { className: 'fc-sb-mono' }),
      ...row('started', 'Started', fmtTime(c.started_at), { className: 'fc-sb-mono' }),
      ...row('completed', 'Completed', fmtTime(c.completed_at), { className: 'fc-sb-mono' }),
      ...cardOutcomeRows(c, row),
      ...row('card-id', 'Card ID', [
        <span key="id" className="fc-sb-mono">{c.id}</span>,
        <button key="copy" type="button" className="fc-sb-idbtn" data-action="copy-id" aria-label={`Copy card ID ${c.id}`} title="Copy card ID" onClick={(e: MouseEvent) => {
            e?.stopPropagation?.()
            return copyCardId(ctx, c.id)
          }}>
          <Icon key="i" name="copy" size={11} />
          {'Copy'}
        </button>
      ]),
      ...(trail ? CardDecisions({ card: c, trail }) : []),
      ...(c.summary && !raw.failure ? row('summary', 'Worker summary', cardText(c.summary), { full: true, className: 'fc-sb-full fc-sb-summary' }) : []),
      ...rawRows(raw)
    ]}
  </dl>
}
