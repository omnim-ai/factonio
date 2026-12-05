import type { MouseEvent, ReactNode } from 'react'
import type { ActionError, ActionState } from '../api/queries'
import { useState } from '../api/runtime'
import { Icon } from './Icons'

/** `aria-expanded` / `aria-pressed` as the literal 'true' / 'false' strings the DOM carries. */
export const ariaBool = (v: boolean): 'true' | 'false' => (v ? 'true' : 'false')

function reevalLabel(busy: boolean, ghost: boolean) {
  return ghost
    ? busy ? 'Checking' : 'Re-check'
    : [<span key="l" className="fc-sb-reeval-l">{busy ? 'Evaluating' : 'Re-evaluate'}</span>, <span key="s" className="fc-sb-reeval-s" aria-hidden="true">{busy ? 'Checking' : 'Re-check'}</span>]
}

// `ghost`: the Arena ledger header's quiet action, always the short `Re-check` / `Checking` text (never icon-only).
export function ReevalButton({ label, state, onRun, ghost = false }: { label: string; state: ActionState<unknown>; onRun: () => unknown; ghost?: boolean }) {
  const busy = state.status === 'busy'
  const verb = ghost ? 'Re-check' : 'Re-evaluate'
  return <button type="button" className={ghost ? 'fc-sb-btn fc-sb-ghost' : 'fc-sb-btn fc-sb-reeval'} data-action="re-evaluate" aria-label={`${verb} ${label}`} title={`Re-evaluate ${label}`} aria-busy={busy ? 'true' : undefined} disabled={busy} onClick={(e: MouseEvent<HTMLButtonElement>) => {
      e?.stopPropagation?.()
      return onRun()
    }}>
    {busy ? <span key="i" className="fc-spin" aria-hidden="true" /> : <Icon key="i" name="retry" size={11} />}
    {reevalLabel(busy, ghost)}
  </button>
}

export function ReevalMessage({ state, onRun, what }: { state: ActionState<unknown>; onRun: () => unknown; what: string }) {
  if (state.status === 'ok') return <div className="fc-sb-strip-msg" data-tone="ok" role="status">
    <Icon name="check" size={10} />
    {'Updated just now'}
  </div>
  if (state.status !== 'error') return null
  const e: Partial<ActionError> = state.error || {}
  return <div className="fc-sb-strip-msg" data-tone="bad" role="alert">
    <Icon name="attention" size={10} />
    <span>
      {`Evaluate failed (${e.status ? `${e.status}: ${e.status === 404 ? `${what} not found` : e.detail}` : 'network error'}).`}
    </span>
    <button type="button" className="fc-sb-linkbtn" data-action="re-evaluate-retry" onClick={(e2: MouseEvent<HTMLButtonElement>) => { e2?.stopPropagation?.(); return onRun() }}>
      {'Retry'}
    </button>
  </div>
}

export interface DiagStripProps {
  className: string
  label: string
  data: Readonly<Record<string, string | null | undefined>>
  tone?: string | undefined
  compact: boolean
  bodyId: string
  kind: ReactNode
  summary: string
  tag: ReactNode
  children?: ReactNode
}

// Shared collapsible strip shell for PanelStrip / ArenaStrip: neither the bar nor the body
// carries raw ar_* / vp_* IDs (those live in the card drawer), and clean outcomes start folded.
export function DiagStrip({ className, label, data, tone, compact, bodyId, kind, summary, tag, children }: DiagStripProps) {
  const [choice, setChoice] = useState<boolean | null>(null)
  const open = choice ?? !compact
  return <div {...data} className={className} role="group" aria-label={label} data-tone={tone} data-compact={String(!!compact)} data-open={String(open)}>
    <button key="bar" type="button" className="fc-sb-strip-bar" data-action="toggle-strip" aria-expanded={ariaBool(open)} aria-controls={bodyId} title={summary} onClick={(e: MouseEvent<HTMLButtonElement>) => {
          e?.stopPropagation?.()
          setChoice(!open)
        }}>
      <Icon key="c" name="chev" className="fc-sb-chev" />
      {kind}
      <span key="s" className="fc-sb-strip-sum">{summary}</span>
      {tag}
    </button>
    {open ? <div key="body" className="fc-sb-strip-body" id={bodyId}>{children}</div> : null}
  </div>
}

// Raw vp_* / ar_* IDs stay in the card drawer (DESIGN.md §§0, 5.6), never on the strip.
export function stripActs(reevalBtn: ReactNode) {
  return reevalBtn ? <div key="acts" className="fc-sb-strip-acts">{[reevalBtn]}</div> : null
}
