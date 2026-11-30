import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent as ReactMouseEvent } from 'react'
import { copyText, openExternalUrl } from '../../api/host'
import { Icon } from '../../components/Icons'
import { barrierStr, domSafe, mentionsHoldout, safeEvidence, stripHoldout } from '../../pure/barrier'
import { BADGED_MODES, TIER1_RESULTS } from '../../pure/constants'
import { fmtAgo, fmtTrailClock, low, phaseDisplayLabel, plural } from '../../pure/formatters'
import { ROW_TONE, type buildSupersessionChains, humanDecision, scanEvidence } from '../../pure/trail'
import type { TrailDecision } from '../../types/domain'
import type { TrailAuditFindingView } from './TrailAuditBanner'

type EvidencePill = ReturnType<typeof scanEvidence>['top'][number]
type EvidenceScan = ReturnType<typeof scanEvidence>
/** `{ priors, missing }` supersession chain of one correction (`buildSupersessionChains`). */
export type SupersessionChainView = ReturnType<typeof buildSupersessionChains>[string]
type ClickEvent = ReactMouseEvent<HTMLElement>

/** Workstream modes that get a badge (refactor / perf / investigate); anything else, incl. null, does not. */
export const isBadgedMode = (kind: unknown): kind is string => typeof kind === 'string' && BADGED_MODES.has(kind)

const stopClick = (e?: ClickEvent) => e?.stopPropagation?.()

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

function inspectorFields(d: TrailDecision): Array<[string, string, boolean?]> {
  const ev = d.evidence && typeof d.evidence === 'object' && !Array.isArray(d.evidence) ? safeEvidence(d.evidence) : {}
  const val = (v: unknown) => (v == null || v === '' ? '—' : typeof v === 'object' ? JSON.stringify(stripHoldout(v)) : String(v))
  const field = (v: unknown): string => (barrierStr(v) ?? (v == null || v === '' ? '—' : mentionsHoldout(v) ? '[redacted]' : String(v)))
  return [
    ['why', field(d.why), true],
    ['id', d.id],
    ['decision', field(d.decision)],
    ['actor', field(d.actor)],
    ['card_id', field(d.card_id)],
    ['tenant', field(d.tenant)],
    ['repo_slug', field(d.repo_slug)],
    ['ts', field(d.ts)],
    ...(d.supersedes_id ? [['supersedes_id', String(d.supersedes_id)] as [string, string]] : []),
    ...Object.entries(ev).map(([k, v]): [string, string] => [`evidence.${k}`, val(v)])
  ]
}

function EvidenceInspector({ ctx, d, tab, onTab, onSupersede, superseded }: { ctx: PluginContext; d: TrailDecision; tab: string; onTab: (tab: string) => void; onSupersede: (d: TrailDecision) => void; superseded: boolean }) {
  const fields = inspectorFields(d)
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
        {'Copy id'}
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
        : <dl key="kv" className="fc-dh-kv">
          {fields.flatMap(([k, v, prose]) => [
              <dt key={`${k}-t`}>{k}</dt>,
              <dd key={`${k}-d`} className={prose ? 'fc-dh-prose' : undefined} data-k={k}>{v}</dd>
            ])}
        </dl>}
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
                <s>{`${humanDecision(p.decision)} — ${p.result || '—'}`}</s>
                <span className="fc-trail-sr">{' (superseded)'}</span>
                {barrierStr(p.why) ? <span className="fc-dh-chain-why">{p.why}</span> : null}
                <span className="fc-dh-chain-fix">
                  <span className="fc-dh-arrow">{'→ corrected:'}</span>
                  {` ${d.result || '—'}`}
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
  gh: string | null
  tier: number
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
  wsKind: string | null
  onToggle: (id: string) => void
  onTab: (id: string, tab: string) => void
  onSupersede: (d: TrailDecision) => void
  onChain: (id: string) => Promise<void> | null
  onJump: (id: string) => Promise<void>
  rowRef: (el: HTMLLIElement | null) => void
  chevRef: (el: HTMLButtonElement | null) => void
}

// Tier-1 rows get a red accent for hard failures / gate loosening, amber otherwise; other tiers none.
// An Automated Checks receipt waiting on GitHub CI stays amber outside the Attention tier too.
const waitingOnCi = (d: TrailDecision) => d.decision === 'deterministic_verify' && low(d.result) === 'pending'

function decisionAccent(d: TrailDecision, tier: number, findings: TrailAuditFindingView[]) {
  if (tier !== 1) return waitingOnCi(d) ? 'warn' : undefined
  const hardFail = ['escape', 'watchdog'].includes(low(d.phase)) || TIER1_RESULTS.has(low(d.result)) || /override|policy/.test(low(d.decision))
  return hardFail || findings.some(f => f.kind === 'gate_loosening') ? 'bad' : 'warn'
}

function supersededByOf(d: TrailDecision, superseded: boolean) {
  const by: unknown = d.superseded_by
  return superseded && Array.isArray(by) && by.length ? String(by[0]) : null
}

// Collapsed rows stay scannable: 2 evidence pills after an audit / superseded badge, else 3.
function rowEvidenceScan(d: TrailDecision, gh: string | null, tier: number, findingsN: number, supBy: string | null): EvidenceScan {
  return tier === 3 ? { top: [], more: 0 } : scanEvidence(d, gh, findingsN || supBy ? 2 : 3)
}

function renderRowTitle(d: TrailDecision, title: string, superseded: boolean, human: boolean) {
  return <h3 className="fc-dh-title" title={d.decision ?? undefined}>
    {title}
    {superseded ? <span key="sr" className="fc-trail-sr">{' (superseded)'}</span> : null}
    <span key="a" className="fc-dh-actor" data-actor={d.actor || ''}>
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

function renderWorkstreamChip(d: TrailDecision, showWs: boolean, wsLabel: string, wsKind: string | null) {
  if (!(showWs && d.tenant)) return null
  return <span key="ws" className="fc-chip" data-ev="tenant" title={d.tenant}>
    <span key="k" className="fc-chip-k">{'ws'}</span>
    {wsLabel}
    {isBadgedMode(wsKind) && d.decision !== 'start_workstream' ? <span key="m" className="fc-dh-mode">{wsKind}</span> : null}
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
  wsKind: string | null
  inspId: string
  onJump: (id: string) => Promise<void>
  onOpen: () => void
}

function renderRowEvidence({ ctx, d, findings, supBy, scan, showWs, wsLabel, wsKind, inspId, onJump, onOpen }: RowEvidenceArgs) {
  if (!(findings.length || supBy || scan.top.length || showWs)) return null
  return <div className="fc-dh-ev">
    {[
        ...findings.map(f => <span key={`a:${f.kind}`} className="fc-chip" data-tone={f.kind === 'gate_loosening' ? 'bad' : 'warn'} data-ev="audit">
          <Icon name="attention" size={10} />
          {`audit · ${f.label}`}
        </span>),
        renderSupersededByChip(supBy, onJump),
        ...scan.top.map((p: EvidencePill) => <DhPill key={p.key} ctx={ctx} pill={p} />),
        renderMoreEvidenceChip(scan.more, inspId, onOpen),
        renderWorkstreamChip(d, showWs, wsLabel, wsKind)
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
    <span className="fc-chip fc-dh-result" data-tone={ROW_TONE(d.result)}>{d.result || '—'}</span>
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
  const { ctx, d, gh, tier, findings, open, tab, flash, superseded, showWs, wsLabel, wsKind, onToggle, onTab, onSupersede, onJump, rowRef, chevRef } = props
  const human = low(d.actor) === 'human'
  const accent = decisionAccent(d, tier, findings)
  const title = humanDecision(d.decision)
  const supBy = supersededByOf(d, superseded)
  const scan = rowEvidenceScan(d, gh, tier, findings.length, supBy)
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
  return <li className="fc-dh-row" id={`trail-${domSafe(d.id)}`} ref={rowRef} data-id={d.id} data-tier={String(tier)} data-accent={accent} data-human={human && tier !== 1 ? 'true' : undefined} data-superseded={String(!!superseded)} data-flash={String(!!flash)} aria-expanded={`${!!open}`}>
    <div key="main" className="fc-dh-main" onClick={toggle}>
      <div key="t" className="fc-dh-time">
        <time dateTime={d.ts ?? undefined} title={d.ts ?? undefined}>{fmtTrailClock(d.ts)}</time>
        <small>{fmtAgo(d.ts)}</small>
      </div>
      {renderRowPhase(d)}
      <div key="b" className="fc-dh-body">
        {renderRowTitle(d, title, superseded, human)}
        {why ? <p className="fc-dh-why">{why}</p> : null}
        {renderRowEvidence({ ctx, d, findings, supBy, scan, showWs, wsLabel, wsKind, inspId, onJump, onOpen })}
      </div>
      {renderRowEnd(d, open, inspId, title, chevRef, toggle)}
    </div>
    {renderRowChain(props)}
    {open ? <EvidenceInspector key="insp" ctx={ctx} d={d} tab={tab} onTab={(v: string) => onTab(d.id, v)} onSupersede={onSupersede} superseded={superseded} /> : null}
  </li>
}
