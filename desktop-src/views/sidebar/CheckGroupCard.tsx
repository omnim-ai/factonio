import type { MouseEvent, ReactNode } from 'react'
import { useEffect, useRef, useState } from '../../api/runtime'
import { ariaBool } from '../../components/DiagStrip'
import { Icon, RasterScan, SbIcon, SpineNode } from '../../components/Icons'
import { CK_ICON, CK_SR, wordOf } from '../../pure/pipeline'

// One check-group card anatomy (`.fc-vf-checks` header + `.fc-vf-ck-grid` cells) shared by Mechanical Verification
// `[Harness | Formal]` and the live Merge Gate `[CI | Reviews | Branch]`, plus their disclosure rows.

/** One grid cell: icon, label, value and an optional live / final duration. */
export interface CheckCellView {
  key: string
  label: string
  state: string
  value: string
  duration: string | null
  slow?: boolean
}

const slowAttr = (slow: boolean | undefined) => (slow ? 'true' : undefined)

// A pending cell scans only inside a running group (the Harness fallback); a quiet gate Waiting on CI stays static.
function CheckCellItem({ c, live }: { c: CheckCellView; live: boolean }) {
  return <li className="fc-vf-ck" data-check={c.key} data-state={c.state} data-slow={slowAttr(c.slow)}>
    <span key="k" className="fc-vf-ck-k">
      {c.state === 'running' || (live && c.state === 'pending') ? <RasterScan key="i" /> : <SbIcon key="i" name={wordOf(CK_ICON, c.state) ?? 'dash'} />}
      <span key="t" className="t">{c.label}</span>
    </span>
    <span key="v" className="v">{c.value}</span>
    {c.duration ? <span key="d" className="fc-vf-ck-dur">{c.duration}</span> : null}
    <span key="sr" className="fc-sr">{`: ${wordOf(CK_SR, c.state) ?? c.state}${c.slow ? ', slow' : ''}`}</span>
  </li>
}

export interface CheckGroupCardProps {
  node: string
  /** Extra stage class (`fc-vf-gate`). */
  className?: string
  cols: 2 | 3
  tone: string
  running: boolean
  /** The header stage button (label, timer, pill). */
  head: ReactNode
  /** The grid's accessible name. */
  label: string
  cells: readonly CheckCellView[]
  /** Extra `data-*` attributes of the stage. */
  data?: Readonly<Record<string, string | undefined>>
  /** A state summary announced politely to screen readers when it changes (never on mount or an unchanged poll). */
  announce?: string
}

// A visually hidden polite live region outside the cell list: empty on mount, it takes the summary only on a change.
function ChangeAnnouncer({ text }: { text: string }) {
  const lastRef = useRef(text)
  const [said, setSaid] = useState('')
  useEffect(() => {
    if (lastRef.current === text) return
    lastRef.current = text
    setSaid(text)
  }, [text])
  return <span className="fc-sr" role="status" aria-live="polite" aria-atomic="true">{said}</span>
}

export function CheckGroupCard(p: CheckGroupCardProps) {
  return <div className={p.className ? `fc-vf-stage fc-vf-checks ${p.className}` : 'fc-vf-stage fc-vf-checks'} data-node={p.node} data-tone={p.tone} data-running={p.running ? 'true' : undefined} {...p.data}>
    {p.head}
    <ul key="g" className="fc-vf-ck-grid" data-cols={String(p.cols)} aria-label={p.label}>
      {p.cells.map(c => <CheckCellItem key={c.key} c={c} live={p.running} />)}
    </ul>
    {p.announce === undefined ? null : <ChangeAnnouncer key="sr" text={p.announce} />}
    {p.running ? <SpineNode key="node" /> : null}
  </div>
}

/** One disclosure row of a check-group breakdown (`Harness`, `Formal Check`, `CI`, `Reviews`, `Branch`). */
export interface CheckGroupRowProps {
  id: string
  rowKey: string
  label: string
  state: string
  tone?: string
  value: ReactNode
  open: boolean
  onToggle: () => void
  slow?: boolean
  /** Shown beside the name (the `Slow` cue). */
  cue?: ReactNode
  /** The expanded body; its first element should carry `id={`${id}-${rowKey}`}`. */
  children?: ReactNode
}

export function CheckGroupRowView(p: CheckGroupRowProps) {
  const subId = `${p.id}-${p.rowKey}`
  return <li className="fc-vf-ck-row" data-check={p.rowKey} data-state={p.state} data-tone={p.tone} data-slow={slowAttr(p.slow)}>
    <button key="b" type="button" className="fc-vf-ck-row-btn" data-action="toggle-check-group" data-check={p.rowKey} aria-expanded={ariaBool(p.open)} aria-controls={p.open ? subId : undefined} onClick={(e: MouseEvent) => {
      e?.stopPropagation?.()
      p.onToggle()
    }}>
      <SbIcon key="i" name={wordOf(CK_ICON, p.state) ?? 'dash'} />
      <span key="m" className="fc-vf-ck-row-main">
        <span key="n" className="fc-vf-ck-row-name">{p.label}</span>
        {p.cue}
        {p.value}
      </span>
      <Icon key="c" name="chev" className="fc-sb-chev" />
    </button>
    {p.open ? p.children : null}
  </li>
}
