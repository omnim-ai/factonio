import type { ReactNode } from 'react'
import { taxonomyLabel } from '../../api/v2'
import { useEffect, useRef } from '../../api/runtime'
import { Badge } from '../../components/Badge'
import { KeyValue } from '../../components/KeyValue'
import { fmtTrailClock } from '../../pure/formatters'
import type { LedgerItem, TaxonomyResponse } from '../../types/api.generated'
import type { ComposerMode } from './draft'

export interface RowActions {
  /** Present only when the backend can record decisions (`v2_trail_decisions` + taxonomy). */
  readonly compose: ((mode: ComposerMode, target: LedgerItem | null) => void) | null
  /** A decision post is in flight: no other composer opens until it settles. */
  readonly busy: boolean
  /** Jump to a loaded row by id, or null when it is not in the list. */
  readonly jump: (id: string) => (() => void) | null
}

const rowDomId = (id: string) => `fc2-led-${id.replace(/[^A-Za-z0-9_-]+/g, '-')}`

function evidenceText(v: unknown): string {
  if (typeof v === 'string') return v
  try { return JSON.stringify(v) ?? String(v) } catch { return String(v) }
}

function Evidence({ evidence }: { evidence: LedgerItem['evidence'] }) {
  const entries = Object.entries(evidence)
  if (entries.length === 0) return <span className="fc2-help">{'None recorded'}</span>
  return <KeyValue rows={entries.map(([k, v]) => [k, <code key="v" className="fc2-mono">{evidenceText(v)}</code>] as const)} />
}

/** A decision id: a button that jumps to it when it is loaded, else the id as code. */
function IdRef({ id, jump }: { id: string; jump: RowActions['jump'] }) {
  const go = jump(id)
  if (go === null) return <code className="fc2-mono">{id}</code>
  return <button type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost fc2-mono" data-action="jump" data-target={id} onClick={go}>{id}</button>
}

function chainRows(item: LedgerItem, jump: RowActions['jump']): (readonly [ReactNode, ReactNode])[] {
  const rows: (readonly [ReactNode, ReactNode])[] = []
  if (item.supersedes_id) rows.push(['Supersedes', <IdRef key="s" id={item.supersedes_id} jump={jump} />])
  if (item.superseded_by.length > 0) rows.push(['Superseded by', item.superseded_by.map(id => <IdRef key={id} id={id} jump={jump} />)])
  return rows
}

function RepoCell({ item }: { item: LedgerItem }) {
  if (item.repo === null) return <span className="fc2-help">{'None'}</span>
  return [
    <span key="r">{item.repo}</span>,
    item.repo_registered ? null : <span key="n" className="fc2-help">{' (not registered)'}</span>,
  ]
}

const recorded = (item: LedgerItem): string =>
  item.ts_ms === null ? item.ts : new Date(item.ts_ms).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })

function detailRows(item: LedgerItem, taxonomy: TaxonomyResponse | null, jump: RowActions['jump']): (readonly [ReactNode, ReactNode])[] {
  const rows: (readonly [ReactNode, ReactNode])[] = [
    ['Recorded', recorded(item)],
    ['Category', taxonomyLabel(taxonomy, 'categories', item.category)],
    ['Type code', <code key="c" className="fc2-mono">{item.canonical_code}</code>],
    ['Result', [<Badge key="b" tone={item.result_tone}>{item.result_label}</Badge>, item.result ? <code key="c" className="fc2-mono">{` ${item.result}`}</code> : null]],
    ['Actor', item.actor],
    ['Repository', <RepoCell key="r" item={item} />],
  ]
  if (item.workstream) rows.push(['Workstream', item.workstream])
  if (item.card_id) rows.push(['Card', <code key="c" className="fc2-mono">{item.card_id}</code>])
  if (item.phase) rows.push(['Phase', taxonomyLabel(taxonomy, 'phases', item.phase)])
  rows.push(['Evidence', <Evidence key="e" evidence={item.evidence} />])
  return [...rows, ...chainRows(item, jump)]
}

function RowButtons({ item, compose, busy }: { item: LedgerItem; compose: RowActions['compose']; busy: boolean }) {
  if (compose === null) return null
  return <div className="fc2-act-row">
    <button key="n" type="button" className="fc2-btn fc2-btn--sm" data-action="note-row" disabled={busy} onClick={() => compose('note', item)}>{'Add note or correction'}</button>
    <button key="o" type="button" className="fc2-btn fc2-btn--sm" data-action="override-row" disabled={busy} onClick={() => compose('override', item)}>{'Issue override…'}</button>
  </div>
}

// Presentation labels keyed by the served `flag_kinds` code (like `taxonomyLabel`); the finding is the server's.
const FINDINGS: Readonly<Record<string, string>> = {
  missing_evidence: 'No evidence was recorded.',
  weak_evidence: 'The evidence names no verifiable artifact.',
  unclosed_escalation: 'This escalation was never closed.',
  gate_loosening: 'A harness gate was loosened.',
}
const UNKNOWN_FINDING = 'The audit flagged this row.'

/** The served closability; an older gateway serves none, and a correction closes the finding there. */
const noteOnly = (item: LedgerItem): boolean => item.finding_resolution === 'note_only'

export function findingText(item: LedgerItem): string {
  const kinds = item.flag_kinds.length > 0 ? item.flag_kinds.map(k => FINDINGS[k] ?? UNKNOWN_FINDING) : [UNKNOWN_FINDING]
  const close = noteOnly(item) ? 'A correction cannot close it; you can add a note.' : 'A correction with evidence closes it.'
  return [...new Set(kinds), close].join(' ')
}

/** A flagged row's finding in words, whether a correction closes it, and its one button (hidden while composing). */
function FindingLine({ item, actions, composing }: { item: LedgerItem; actions: RowActions; composing: boolean }) {
  const compose = actions.compose
  const note = noteOnly(item)
  return <div className="fc2-led-finding">
    <p key="t" className="fc2-led-finding-text">{findingText(item)}</p>
    {compose === null || composing
      ? null
      : <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action={note ? 'add-note' : 'add-evidence'} disabled={actions.busy}
          onClick={() => compose(note ? 'finding-note' : 'evidence', item)}>{note ? 'Add note' : 'Add evidence'}</button>}
  </div>
}

function RowBadges({ item }: { item: LedgerItem }) {
  return <span className="fc2-led-badges">
    {item.flagged ? <Badge key="f" tone="warn">{'Flagged'}</Badge> : null}
    {item.is_superseded ? <Badge key="s" tone="muted">{'Superseded'}</Badge> : null}
    <Badge key="r" tone={item.result_tone}>{item.result_label}</Badge>
  </span>
}

export interface LedgerRowProps {
  readonly item: LedgerItem
  readonly taxonomy: TaxonomyResponse | null
  readonly open: boolean
  readonly flash: boolean
  /** This row is a jump target: scroll it into view and focus it once. */
  readonly focus: boolean
  readonly actions: RowActions
  /** The composer opened from this row's finding line, mounted inside the row; else null. */
  readonly composer: ReactNode | null
  onToggle(): void
}

function useFocusTarget(focus: boolean) {
  const ref = useRef<HTMLButtonElement | null>(null)
  useEffect(() => {
    if (!focus) return
    try {
      ref.current?.scrollIntoView?.({ block: 'center' })
      ref.current?.focus?.()
    } catch { /* scrolling is best-effort */ }
  }, [focus])
  return ref
}

/** One decision: the clock, title, flag / result badges, actor and repo; expanding shows every recorded field. */
export function LedgerRow({ item, taxonomy, open, flash, focus, actions, composer, onToggle }: LedgerRowProps) {
  const ref = useFocusTarget(focus)
  const id = rowDomId(item.id)
  const composing = composer !== null
  return <li className="fc2-led-row" id={id} data-id={item.id} data-flash={flash ? 'true' : 'false'} data-superseded={item.is_superseded ? 'true' : 'false'}
    data-composing={composing ? 'true' : 'false'}>
    <button key="m" ref={ref} type="button" className="fc2-led-main" data-action="toggle-row" aria-expanded={open ? 'true' : 'false'} aria-controls={`${id}-d`} onClick={onToggle}>
      <time key="t" className="fc2-led-time" dateTime={item.ts}>{fmtTrailClock(item.ts)}</time>
      <span key="l" className="fc2-led-title">
        <b key="b">{item.label}</b>
        <span key="w" className="fc2-led-why">{` ${item.why}`}</span>
      </span>
      <RowBadges key="badges" item={item} />
      <span key="a" className="fc2-led-actor">{item.actor}</span>
      <span key="r" className="fc2-led-repo">{item.repo ?? ''}</span>
    </button>
    {item.flagged ? <FindingLine key="f" item={item} actions={actions} composing={composing} /> : null}
    {composer}
    {open
      ? <div key="d" id={`${id}-d`} className="fc2-led-detail">
          <KeyValue key="kv" rows={detailRows(item, taxonomy, actions.jump)} />
          <RowButtons key="b" item={item} compose={actions.compose} busy={actions.busy} />
        </div>
      : null}
  </li>
}
