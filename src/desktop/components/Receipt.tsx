// A recorded decision in place of its offer: what was recorded, then whether a fresh read agrees. Never a second submit.
import { useActionExecutor } from '../api/actions'
import { useEffect, useQueryClient } from '../api/runtime'
import type { Doubt, Settled } from '../api/settlement'
import { btn, density, domId } from './actionParts'
import type { Shared } from './actionParts'
import { marked } from './Marked'

const DOUBT: Readonly<Record<Doubt, string>> = {
  failed: 'but the refresh failed, so what is shown here may be out of date.',
  offered: 'but Factonio still offers this decision. It was not sent again.',
  unseen: 'but no fresh read has confirmed it yet.',
}

/** `Recorded; refreshing…`, `Recorded.`, or the receipt qualified by why it is not confirmed. */
export const receiptLine = ({ receipt, phase, doubt }: Settled): string => {
  if (phase === 'refreshing') return `${receipt}; refreshing\u2026`
  return doubt === null ? `${receipt}.` : `${receipt}, ${DOUBT[doubt]}`
}

type Props = Shared & { settled: Settled }

const focusIsFree = (): boolean => {
  const doc = globalThis.document as Partial<Document> | undefined
  return doc?.activeElement == null || doc.activeElement === doc.body
}

/** The receipt takes the focus its own control held when it was answered, unless the owner moved it meanwhile. */
export function Receipt({ ctx, action, compact, rootRef, handoffRef, settled }: Props) {
  const executor = useActionExecutor(ctx)
  const client = useQueryClient()
  useEffect(() => {
    if (!handoffRef.current) return
    handoffRef.current = false
    if (focusIsFree()) rootRef.current?.focus?.()
  }, [rootRef, handoffRef])
  return <div ref={rootRef} tabIndex={-1} className="fc2-act fc2-receipt" data-kind={action.kind} data-state={settled.phase} data-density={density(compact)} role="group" aria-label={action.label} aria-describedby={domId(action, 'receipt')}>
    <p key="s" id={domId(action, 'receipt')} className="fc2-receipt-line" data-tone={settled.doubt === null ? 'ok' : 'warn'} role="status">{marked(receiptLine(settled))}</p>
    {settled.phase === 'unconfirmed' ? <button key="r" type="button" className={btn(compact)} data-action="recheck-recorded" onClick={() => { void executor.recheck(action, client) }}>{'Refresh'}</button> : null}
  </div>
}

/** Another choice of a recorded decision: inert, with why. */
export function Spent({ action, compact, name, rootRef, settled }: Props) {
  const why = domId(action, 'reason')
  return <div ref={rootRef} className="fc2-act" data-kind={action.kind} data-state="disabled" data-density={density(compact)}>
    <button key="b" type="button" className={btn(compact)} disabled aria-label={name} aria-describedby={why}>{marked(action.label)}</button>
    <p key="r" id={why} className="fc2-act-reason">{marked(`\u201c${settled.label}\u201d was recorded for this decision.`)}</p>
  </div>
}
