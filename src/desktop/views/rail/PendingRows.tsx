// The pending questions where they belong: compact warning-diamond rows under a unit, a stage or a workstream, one
// labelled group per workstream or repository that is not on show, the folded cue, and the header's count with `Next`.
import type { FocusEvent } from 'react'
import { Glyph } from '../../components/Glyph'
import { slot } from '../../pure/cards'
import type { InboxItemV2, WorkstreamListResponse } from '../../types/api.generated'
import { InboxItem } from '../inbox/InboxItem'
import { PENDING_ID } from '../inbox/WorkerAnswer'
import type { Asks, Pending } from './usePending'

function Row({ asks, item }: { asks: Asks; item: InboxItemV2 }) {
  const { pending } = asks
  const revealed = pending.revealed?.itemId === item.id ? { focus: pending.revealed.at, rowRef: pending.refs.row, headRef: pending.refs.head } : {}
  // `Show unit` only where that unit is on show.
  const listed = item.workstream !== null && item.unit_key !== null && pending.placed.has(slot('unit', item.workstream, item.unit_key))
  return <InboxItem ctx={asks.ctx} item={item} variant="rail" open={pending.openId === item.id} onToggle={() => pending.toggle(item.id)} taxonomy={asks.taxonomy ?? undefined}
    go={pending.going?.id === item.id ? pending.going : undefined} {...(listed ? { onShowUnit: asks.onShowUnit } : {})} {...revealed} />
}

/** The questions of one slot, in inbox order; nothing without any. `label` names where they sit. */
export function PendingRows({ asks, at, label }: { asks: Asks; at: string; label: string }) {
  const rows = asks.pending.placed.get(at) ?? []
  if (rows.length === 0) return null
  const onFocus = (e: FocusEvent) => {
    const el = e.target as HTMLElement
    asks.pending.keepFocus(el.closest<HTMLElement>('.fc2-item')?.dataset['id'] ?? null, el)
  }
  return <ul className="fc2-items fc2-asks" aria-label={`Pending: ${label}`} onFocus={onFocus} onBlur={() => asks.pending.keepFocus(null, null)}>
    {rows.map(i => <Row key={i.id} asks={asks} item={i} />)}
  </ul>
}

/** `◆ N pending` on a fold that hides questions; nothing at zero. With an `id` it can be given the focus. */
export function PendingCue({ count, id }: { count: number; id?: string }) {
  return count === 0 ? null : <span id={id} tabIndex={id === undefined ? undefined : -1} className="fc2-cue" data-tone="warn"><Glyph key="g" kind="dia" label={null} />{`${count} pending`}</span>
}

/** The header's pending count and `Next`: the questions of this scope that still ask; nothing at zero. The
 * count takes the focus of an answered question that left (`WorkerAnswer`). */
export function PendingNav({ pending }: { pending: Pending }) {
  if (pending.order.length === 0) return null
  return <div className="fc2-rail-pending">
    <PendingCue key="n" id={PENDING_ID} count={pending.order.length} />
    <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="next-pending" aria-label="Next pending question" onClick={pending.next}>{'Next'}</button>
  </div>
}

interface OutsideLabel { readonly title: string; readonly note: string }

/** What names a group outside the workstreams on show, and why it is there. */
function outsideLabel(at: string, titles: ReadonlyMap<string, string>): OutsideLabel | null {
  const [kind, name = ''] = JSON.parse(at) as string[]
  if (kind === 'repo') return { title: name, note: 'Repository' }
  if (kind === 'unlinked') return { title: 'Other questions', note: 'No workstream or repository' }
  if (kind !== 'away') return null
  return { title: titles.get(name) ?? name, note: 'Workstream' }
}

/** The questions no workstream on show holds: one group per workstream (filtered out, on a later page or not read), per
 * repository (its shared Harness, once) and one for the rest. None is ever dropped. */
export function OutsideAsks({ asks, data }: { asks: Asks; data: WorkstreamListResponse | undefined }) {
  const titles = new Map(data?.workstreams.map(w => [w.workstream, w.title]))
  return [...asks.pending.placed.keys()].map(at => {
    const label = outsideLabel(at, titles)
    if (label === null) return null
    return <section key={at} className="fc2-outside" aria-label={`${label.note}: ${label.title}`}>
      <h3 key="h" className="fc2-outside-h"><span key="t">{label.title}</span><span key="n" className="fc2-outside-note">{label.note}</span></h3>
      <PendingRows key="r" asks={asks} at={at} label={label.title} />
    </section>
  })
}

/** `Shared Harness`: goes to the one repository question a served need of this workstream names; nothing without one. */
export function SharedHarness({ asks, named }: { asks: Asks; named: readonly string[] }) {
  const item = named.map(id => asks.pending.byId.get(id)).find(i => i?.kind === 'approve_harness')
  if (item === undefined || asks.pending.slots.get(item.id) !== slot('repo', item.repo ?? '')) return null
  return <button type="button" className="fc2-link fc2-shared" data-action="shared-harness" onClick={() => asks.pending.go(item.id)}>{'Shared Harness'}</button>
}
