import type { ReactNode } from 'react'
import { useMemo } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { domSafe } from '../../pure/barrier'
import { DH_MAX_LIMIT } from '../../pure/constants'
import { dayKeyOfMs, phaseDisplayLabel, plural } from '../../pure/formatters'
import { routineFoldText } from '../../pure/labels'
import { groupTrailRows } from '../../pure/trail'
import type { TrailDecision } from '../../types/domain'
import { type DecisionRowProps, DecisionRow } from './DecisionRow'

export type TrailLedgerState = 'loading' | 'empty' | 'filtered' | 'populated'
/** One active-filter chip of the "No decisions match" state: `[key, label]`. */
export type TrailLedgerChip = readonly [string, ReactNode]
type TrailDayGroup = ReturnType<typeof groupTrailRows>[number]
type TrailDayItem = TrailDayGroup['items'][number]
type TrailRowItem = Extract<TrailDayItem, { d: unknown }>
/** A folded run of routine rows (`foldRoutineDecisions`). */
export type TrailFoldItem = Exclude<TrailDayItem, { d: unknown }>

const isTrailRowItem = (item: TrailDayItem): item is TrailRowItem => item.kind === 'row'

// Local noon of a `YYYY-MM-DD` day key: a timestamp inside that calendar day (and, minus 24h, inside
// the previous one), so day labels computed from it stay "Today" / "Yesterday" for the whole day.
function dayKeyNoonMs(dayKey: string) {
  const [y, m, d] = dayKey.split('-').map(Number)
  return new Date(Number(y), Number(m) - 1, Number(d), 12).getTime()
}

function FoldChip({ fold, open, onToggle, children }: { fold: TrailFoldItem; open: boolean; onToggle: () => void; children: ReactNode }) {
  const t = routineFoldText(fold)
  const id = `fold-${domSafe(fold.key)}`
  return <li className="fc-dh-foldwrap" data-fold={fold.key}>
    <button key="b" type="button" className="fc-dh-fold" data-action="toggle-fold" aria-expanded={`${!!open}`} aria-controls={id} onClick={onToggle}>
      <span key="i" className="fc-dh-fold-ico"><Icon name="chev" size={12} className="fc-dh-fold-chev" /></span>
      <span key="p" className="fc-dh-phase" data-phase={fold.phase}>{phaseDisplayLabel(fold.phase) || '—'}</span>
      <span key="l" className="fc-dh-fold-l">
        <b>{t.lead}</b>
        {` · ${t.detail} · `}
        <span className="fc-mono">{t.span}</span>
      </span>
      <span key="x" className="fc-dh-fold-x">{open ? 'Collapse' : 'Expand'}</span>
    </button>
    {open ? <ul key="rows" className="fc-dh-list fc-dh-foldrows" id={id}>{children}</ul> : null}
  </li>
}

function DhSkeleton() {
  const row = (i: number, a: number, b: number) => <div key={i} className="fc-dh-skel" aria-hidden="true">
    <span style={{ width: '80%' }} />
    <span style={{ width: '100%' }} />
    <div><span style={{ width: `${a}%` }} /><span style={{ width: `${b}%` }} /></div>
  </div>
  return [row(0, 40, 82), row(1, 34, 70), row(2, 46, 88), row(3, 30, 64), row(4, 38, 76), <span key="sr" className="fc-trail-sr">{'Loading the Decision Trail…'}</span>]
}

interface TrailLedgerProps {
  state: TrailLedgerState
  visible: TrailDecision[]
  shown: number
  limit: number
  total: number
  loadedN: number
  allN: number
  folds: Record<string, boolean>
  reveal: string | null
  chips: TrailLedgerChip[]
  rowProps: (d: TrailDecision) => DecisionRowProps
  onFold: (item: TrailFoldItem) => void
  onMore: (moreServer: boolean) => void
  onClear: () => void
}

// Contents of the .fc-dh-scroll ledger: skeleton, empty / filtered states, or sticky day blocks of
// folded routine rows and decision rows (inspector + supersession chain) with "Load 50 older".
export function TrailLedger({ state, visible, shown, limit, total, loadedN, allN, folds, reveal, chips, rowProps, onFold, onMore, onClear }: TrailLedgerProps) {
  const page = useMemo(() => visible.slice(0, shown), [visible, shown])
  // `today` re-labels the day blocks at midnight ("Today" / "Yesterday") even when the page is unchanged.
  const today = dayKeyOfMs(Date.now())
  const days = useMemo(() => (state === 'populated' ? groupTrailRows(page, dayKeyNoonMs(today)) : []), [state, page, today])
  if (state === 'loading') return <DhSkeleton />
  if (state === 'empty') {
    return <div className="fc-trail-state" data-state="empty">
      <span className="fc-trail-state-ico"><Icon name="trail" size={16} /></span>
      <h3>{'No decisions yet'}</h3>
      <p>
        {'Gates, pivots and overrides are appended to the Decision Trail as workstreams run. You can log a human decision now, or inspect it from a terminal:'}
      </p>
      <div className="fc-step-cmd">{'hermes factonio trail --limit 20'}</div>
    </div>
  }
  if (state === 'filtered') {
    return <div className="fc-trail-state" data-state="filtered">
      <span className="fc-trail-state-ico"><Icon name="filter" size={16} /></span>
      <h3>{'No decisions match'}</h3>
      <div className="fc-trail-active">{chips.map(([k, t]) => <span key={k} className="fc-chip">{t}</span>)}</div>
      <p>{`${plural(allN, 'decision is', 'decisions are')} loaded outside this view.`}</p>
      <button type="button" className="fc-btn fc-btn--primary" data-action="clear" onClick={onClear}>
        {'Clear filters'}
      </button>
    </div>
  }
  const moreLocal = visible.length > shown
  const moreServer = !moreLocal && total > loadedN && limit < DH_MAX_LIMIT
  const renderRow = (d: TrailDecision) => <DecisionRow key={d.id} {...rowProps(d)} />
  return [
    ...days.map(day => <section key={day.key} className="fc-dh-dayblock" aria-label={day.label}>
      <div key="h" className="fc-dh-day" role="heading" aria-level={3}>
        <span>{day.label}</span>
        <span>{plural(day.count, 'decision', 'decisions')}</span>
      </div>
      <ol key="l" className="fc-dh-list" aria-label="Decisions, newest first">
        {day.items.map((item: TrailDayItem) => (isTrailRowItem(item)
            ? renderRow(item.d)
            : <FoldChip key={item.key} fold={item} open={!!folds[item.key] || item.rows.some((r: TrailDecision) => r.id === reveal)} onToggle={() => onFold(item)}>
              {item.rows.map(renderRow)}
            </FoldChip>))}
      </ol>
    </section>),
    <div key="more" className="fc-dh-more">
      {moreLocal || moreServer
        ? <button type="button" className="fc-btn" data-action="load-more" onClick={() => onMore(moreServer)}>
          {'Load 50 older'}
        </button>
        : <span className="fc-m-note">{`Start of loaded window · server limit ${limit}`}</span>}
    </div>
  ]
}
