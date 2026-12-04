import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent as ReactMouseEvent } from 'react'
import { copyText, openExternalUrl } from '../../api/host'
import { Icon } from '../../components/Icons'
import { InlineSpans } from '../../components/InlineCode'
import { barrierStr, cardText, domSafe, stripHoldout } from '../../pure/barrier'
import { isMechanicalVerifyDecision } from '../../pure/checks'
import { ATTENTION_IMPORTANCE_RESULTS, BADGED_MODES } from '../../pure/constants'
import { type InspectorRow, inspectorRows } from '../../pure/decisions'
import type { ForgeLinks } from '../../pure/forge'
import { fmtAgo, fmtTrailClock, low, phaseDisplayLabel, plural } from '../../pure/formatters'
import { decisionTitle, decisionTitleSpans, decisionTooltip, inlineTextSpans, trailScanEvidence } from '../../pure/labels'
import { ROW_TONE, type buildSupersessionChains } from '../../pure/trail'
import type { TrailDecision, TrailImportance } from '../../types/domain'
import type { TrailAuditFindingView } from './TrailAuditBanner'

type EvidencePill = ReturnType<typeof trailScanEvidence>['top'][number]
type EvidenceScan = ReturnType<typeof trailScanEvidence>
/** `{ priors, missing }` supersession chain of one correction (`buildSupersessionChains`). */
export type SupersessionChainView = ReturnType<typeof buildSupersessionChains>[string]
type ClickEvent = ReactMouseEvent<HTMLElement>

/** Workstream modes that get a badge (refactor / perf / investigate); anything else, incl. null, does not. */
export const isBadgedMode = (kind: unknown): kind is string => typeof kind === 'string' && BADGED_MODES.has(kind)

const stopClick = (e?: ClickEvent) => e?.stopPropagation?.()

// A wire result as shown: `—` when absent, withheld when the information barrier drops it.
const resultText = (r: unknown) => cardText(r, '—') ?? '—'

function DhPill({ ctx, pill }: { ctx: PluginContext; pill: EvidencePill }) {
  const kids = [pill.label ? <span key="k" className="fc-chip-k">{pill.label}</span> : null, pill.text]
  if (pill.href) {
    const href = pill.href
    return <a className="fc-chip" href={href} target="_blank" rel="noopener noreferrer" title={pill.title} data-ev={pill.key} data-action="open-pr" onClick={(e?: ClickEvent) => {
        e?.preventDefault?.()
        e?.stopPropagation?.()
        openExternalUrl(ctx, href)
      }}>
      {[...kids, <Icon key="ext" name="ext" size={10} />]}
    </a>
  }
  return <span className="fc-chip" data-ev={pill.key} data-tone={pill.tone || undefined} title={pill.title}>{kids}</span>
}

const INSPECTOR_VIEWS = [['fields', 'Fields'], ['json', 'JSON']] as const

// `sep` draws the hairline above the first row of a group.
const kvRows = (rows: InspectorRow[], sep: boolean) => rows.flatMap((r, i) => {
  const cls = sep && i === 0 ? 'fc-dh-kv-sep' : undefined
  return [
    <dt key={`${r.key}-t`} className={cls}>{r.label}</dt>,
    <dd key={`${r.key}-d`} className={cls} data-k={r.key}>{r.value}</dd>
  ]
})

// A ready human Workstream name leads the `Workstream` field; the raw slug stays beside it.
const withWsName = (rows: InspectorRow[], wsName: string | null): InspectorRow[] =>
  wsName ? rows.map(r => (r.key === 'workstream' ? { ...r, value: `${wsName} · ${r.value}` } : r)) : rows

// Fields view: evidence first, a hairline, then the labelled record fields.
function inspectorKv(d: TrailDecision, wsName: string | null) {
  const { evidence, meta } = inspectorRows(d)
  return <dl key="kv" className="fc-dh-kv">
    {[...kvRows(evidence, false), ...kvRows(withWsName(meta, wsName), evidence.length > 0)]}
  </dl>
}

function EvidenceInspector({ ctx, d, tab, onTab, onSupersede, superseded, wsName }: { ctx: PluginContext; d: TrailDecision; tab: string; onTab: (tab: string) => void; onSupersede: (d: TrailDecision) => void; superseded: boolean; wsName: string | null }) {
  const json = JSON.stringify(stripHoldout({ ...d }), null, 2)
  return <div className="fc-dh-insp" id={`insp-${domSafe(d.id)}`} role="region" aria-label="Evidence inspector" onClick={stopClick}>
    <div key="tabs" className="fc-dh-insp-tabs">
      <span className="fc-seg" role="group" aria-label="Evidence view">
        {INSPECTOR_VIEWS.map(([v, l]) => <button key={v} type="button" data-tab={v} aria-pressed={`${tab === v}`} onClick={() => onTab(v)}>
              {l}
            </button>)}
      </span>
      <span className="fc-spacer" />
      <button type="button" className="fc-btn fc-btn--s" data-action="copy-decision-id" onClick={() => copyText(ctx, d.id, 'decision ID')}>
        <Icon name="copy" size={11} />
        {'Copy ID'}
      </button>
      {superseded
            ? null
            : <button type="button" className="fc-btn fc-btn--s" data-action="supersede" onClick={() => onSupersede(d)}>
              <Icon name="link" size={11} />
              {'Supersede…'}
            </button>}
    </div>
    {tab === 'json'
        ? <pre key="json" className="fc-dh-json">{json}</pre>
        : inspectorKv(d, wsName)}
  </div>
}

// First 7 chars of the correction's evidence head_sha, when it is a safe string.
function correctionSha(d: TrailDecision) {
  return d.evidence && typeof d.evidence === 'object' && barrierStr(String(d.evidence.head_sha ?? '')) ? String(d.evidence.head_sha).slice(0, 7) : null
}

function SupersessionChain({ d, chain, open, loading, failed, onToggle }: { d: TrailDecision; chain: SupersessionChainView; open: boolean; loading: boolean; failed: boolean; onToggle: () => unknown }) {
  const n = chain.priors.length + chain.missing.length
  const listId = `chain-${domSafe(d.id)}`
  const sha = correctionSha(d)
  return <div className="fc-dh-chain" onClick={stopClick}>
    <button key="b" type="button" className="fc-dh-chain-btn" data-action="toggle-chain" aria-expanded={`${!!open}`} aria-controls={listId} onClick={onToggle}>
      <Icon name="link" size={11} />
      {`Supersedes ${plural(n, 'prior decision', 'prior decisions')} · original → corrected`}
    </button>
    {open
        ? <ul key="l" className="fc-dh-chain-list" id={listId}>
          {[
              ...chain.priors.map((p: TrailDecision) => <li key={p.id} className="fc-dh-chain-item" data-id={p.id}>
                <span className="fc-mono">{fmtTrailClock(p.ts)}</span>
                {' · '}
                <s>
                  <InlineSpans spans={decisionTitleSpans(p.decision)} />
                  {` — ${resultText(p.result)}`}
                </s>
                <span className="fc-trail-sr">{' (superseded)'}</span>
                {barrierStr(p.why) ? <span className="fc-dh-chain-why"><InlineSpans spans={inlineTextSpans(p.why)} /></span> : null}
                <span className="fc-dh-chain-fix">
                  <span className="fc-dh-arrow">{'→ corrected:'}</span>
                  {` ${resultText(d.result)}`}
                  {sha ? [' at ', <code key="s">{sha}</code>] : null}
                  {' · '}
                  <code>{p.id}</code>
                </span>
              </li>),
              ...chain.missing.map((id: string) => <li key={`m:${id}`} className="fc-dh-chain-item" data-missing={id}>
                {loading ? 'Loading prior decision ' : 'Prior decision '}
                <code>{id}</code>
                {loading ? '…' : failed ? ' could not be loaded.' : ' is outside the loaded window.'}
              </li>)
            ]}
        </ul>
        : null}
  </div>
}

export interface DecisionRowProps {
  ctx: PluginContext
  d: TrailDecision
  links: ForgeLinks | null
  importance: TrailImportance
  findings: TrailAuditFindingView[]
  open: boolean
  tab: string
  flash: boolean
  superseded: boolean
  chain: SupersessionChainView | null
  chainOpen: boolean
  chainLoading: boolean
  chainFailed: boolean
  showWs: boolean
  wsLabel: string
  /** `wsLabel` is the workstream's human-readable name (the raw slug stays in the chip tooltip). */
  wsHuman?: boolean
  wsMode: string | null
  onToggle: (id: string) => void
  onTab: (id: string, tab: string) => void
  onSupersede: (d: TrailDecision) => void
  onChain: (id: string) => Promise<void> | null
  onJump: (id: string) => Promise<void>
  rowRef: (el: HTMLLIElement | null) => void
  chevRef: (el: HTMLButtonElement | null) => void
}

// Attention rows get a red accent for hard failures / gate loosening, amber otherwise; other rows none.
// A Mechanical Verification receipt waiting on GitHub CI stays amber outside Attention too.
const waitingOnCi = (d: TrailDecision) => isMechanicalVerifyDecision(d.decision) && low(d.result) === 'pending'

function decisionAccent(d: TrailDecision, importance: TrailImportance, findings: TrailAuditFindingView[]) {
  if (importance !== 'attention') return waitingOnCi(d) ? 'warn' : undefined
  const hardFail = ['escape', 'watchdog'].includes(low(d.phase)) || ATTENTION_IMPORTANCE_RESULTS.has(low(d.result)) || /override|policy/.test(low(d.decision))
  return hardFail || findings.some(f => f.kind === 'gate_loosening') ? 'bad' : 'warn'
}

function supersededByOf(d: TrailDecision, superseded: boolean) {
  const by: unknown = d.superseded_by
  return superseded && Array.isArray(by) && by.length ? String(by[0]) : null
}

// Collapsed rows stay scannable: 2 evidence pills after an audit / superseded badge, else 3.
function rowEvidenceScan(d: TrailDecision, links: ForgeLinks | null, importance: TrailImportance, findingsN: number, supBy: string | null): EvidenceScan {
  return importance === 'routine' ? { top: [], more: 0 } : trailScanEvidence(d, links, findingsN || supBy ? 2 : 3)
}

function renderRowTitle(d: TrailDecision, superseded: boolean, human: boolean) {
  return <h3 className="fc-dh-title" title={decisionTooltip(d.decision)}>
    <InlineSpans spans={decisionTitleSpans(d.decision)} />
    {superseded ? <span key="sr" className="fc-trail-sr">{' (superseded)'}</span> : null}
    <span key="sep" className="fc-dh-actor-sep" aria-hidden="true" />
    <span key="a" className="fc-dh-actor" data-actor={d.actor || ''}>
      <span key="sr" className="fc-trail-sr">{' · by '}</span>
      {human ? <Icon key="i" name="person" size={11} /> : null}
      {d.actor || 'unknown'}
    </span>
  </h3>
}

function renderSupersededByChip(supBy: string | null, onJump: (id: string) => Promise<void>) {
  if (!supBy) return null
  return <button key="sb" type="button" className="fc-chip fc-chip--btn" data-tone="info" data-ev="superseded-by" data-action="jump-correction" data-jump={supBy} aria-label={`Superseded by ${supBy}, jump to it`} onClick={(e?: ClickEvent) => {
      e?.stopPropagation?.()
      return onJump(supBy)
    }}>
    <Icon key="i" name="link" size={10} />
    {'superseded by '}
    <code key="c">{supBy}</code>
  </button>
}

function renderMoreEvidenceChip(more: number, inspId: string, onOpen: () => void) {
  if (!(more > 0)) return null
  return <button key="more" type="button" className="fc-chip fc-chip--muted" data-ev="more" data-action="show-more" aria-controls={inspId} aria-label={`${plural(more, 'more evidence field', 'more evidence fields')}, open the inspector`} onClick={(e?: ClickEvent) => {
      e?.stopPropagation?.()
      onOpen()
    }}>
    {`+${more} more`}
  </button>
}

function renderWorkstreamChip(d: TrailDecision, showWs: boolean, wsLabel: string, wsMode: string | null, wsHuman: boolean) {
  if (!(showWs && d.workstream)) return null
  return <span key="ws" className="fc-chip" data-ev="workstream" data-human-name={wsHuman ? 'true' : undefined} title={d.workstream}>
    <span key="k" className="fc-chip-k">{'ws'}</span>
    {wsHuman ? <span key="t" className="fc-chip-t">{wsLabel}</span> : wsLabel}
    {isBadgedMode(wsMode) && d.decision !== 'start_workstream' ? <span key="m" className="fc-dh-mode">{wsMode}</span> : null}
  </span>
}

interface RowEvidenceArgs {
  ctx: PluginContext
  d: TrailDecision
  findings: TrailAuditFindingView[]
  supBy: string | null
  scan: EvidenceScan
  showWs: boolean
  wsLabel: string
  wsMode: string | null
  wsHuman: boolean
  inspId: string
  onJump: (id: string) => Promise<void>
  onOpen: () => void
}

function renderRowEvidence({ ctx, d, findings, supBy, scan, showWs, wsLabel, wsMode, wsHuman, inspId, onJump, onOpen }: RowEvidenceArgs) {
  if (!(findings.length || supBy || scan.top.length || showWs)) return null
  // The ws chip already names this row's Workstream, so an evidence `workstream` (historical `tenant`) pill would repeat it.
  const wsShown = showWs && !!d.workstream
  return <div className="fc-dh-ev">
    {[
        ...findings.map(f => <span key={`a:${f.kind}`} className="fc-chip" data-tone={f.kind === 'gate_loosening' ? 'bad' : 'warn'} data-ev="audit">
          <Icon name="attention" size={10} />
          {`audit · ${f.label}`}
        </span>),
        renderSupersededByChip(supBy, onJump),
        ...scan.top.filter(p => !(wsShown && (p.key === 'workstream' || p.key === 'tenant'))).map((p: EvidencePill) => <DhPill key={p.key} ctx={ctx} pill={p} />),
        renderMoreEvidenceChip(scan.more, inspId, onOpen),
        renderWorkstreamChip(d, showWs, wsLabel, wsMode, wsHuman)
      ]}
  </div>
}

function renderRowPhase(d: TrailDecision) {
  return <span key="p" className="fc-dh-phase" data-phase={d.phase || ''} title={phaseDisplayLabel(d.phase) || ''}>
    {phaseDisplayLabel(d.phase) || '—'}
  </span>
}

function renderRowEnd(d: TrailDecision, open: boolean, inspId: string, title: string, chevRef: DecisionRowProps['chevRef'], toggle: (e?: ClickEvent) => void) {
  return <div key="e" className="fc-dh-end">
    <span className="fc-chip fc-dh-result" data-tone={ROW_TONE(d.result)}>{resultText(d.result)}</span>
    <button type="button" className="fc-dh-chev" ref={chevRef} data-action="toggle-row" aria-expanded={`${!!open}`} aria-controls={inspId} aria-label={`${open ? 'Collapse' : 'Expand'} evidence for ${title}`} onClick={toggle}>
      <Icon name="chev" size={12} />
    </button>
  </div>
}

function renderRowChain(p: DecisionRowProps) {
  const { d, chain } = p
  if (!(chain && (chain.priors.length || chain.missing.length))) return null
  return <SupersessionChain key="chain" d={d} chain={chain} open={p.chainOpen} loading={p.chainLoading} failed={p.chainFailed} onToggle={() => p.onChain(d.id)} />
}

export function DecisionRow(props: DecisionRowProps) {
  const { ctx, d, links, importance, findings, open, tab, flash, superseded, showWs, wsLabel, wsMode, wsHuman = false, onToggle, onTab, onSupersede, onJump, rowRef, chevRef } = props
  const human = low(d.actor) === 'human'
  const accent = decisionAccent(d, importance, findings)
  const title = decisionTitle(d.decision)
  const supBy = supersededByOf(d, superseded)
  const scan = rowEvidenceScan(d, links, importance, findings.length, supBy)
  const why = barrierStr(d.why)
  const inspId = `insp-${domSafe(d.id)}`
  const toggle = (e?: ClickEvent) => {
    const sel = globalThis.getSelection?.()
    if (sel && String(sel.toString?.() || '')) return
    e?.stopPropagation?.()
    onToggle(d.id)
  }
  const onOpen = () => {
    if (!open) onToggle(d.id)
  }
  return <li className="fc-dh-row" id={`trail-${domSafe(d.id)}`} ref={rowRef} data-id={d.id} data-importance={importance} data-accent={accent} data-human={human && importance !== 'attention' ? 'true' : undefined} data-superseded={String(!!superseded)} data-flash={String(!!flash)} aria-expanded={`${!!open}`}>
    <div key="main" className="fc-dh-main" onClick={toggle}>
      <div key="t" className="fc-dh-time">
        <time dateTime={d.ts ?? undefined} title={d.ts ?? undefined}>{fmtTrailClock(d.ts)}</time>
        <small>{fmtAgo(d.ts)}</small>
      </div>
      {renderRowPhase(d)}
      <div key="b" className="fc-dh-body">
        {renderRowTitle(d, superseded, human)}
        {why ? <p className="fc-dh-why"><InlineSpans spans={inlineTextSpans(why)} /></p> : null}
        {renderRowEvidence({ ctx, d, findings, supBy, scan, showWs, wsLabel, wsMode, wsHuman, inspId, onJump, onOpen })}
      </div>
      {renderRowEnd(d, open, inspId, title, chevRef, toggle)}
    </div>
    {renderRowChain(props)}
    {open ? <EvidenceInspector key="insp" ctx={ctx} d={d} tab={tab} onTab={(v: string) => onTab(d.id, v)} onSupersede={onSupersede} superseded={superseded} wsName={wsHuman ? wsLabel : null} /> : null}
  </li>
}
