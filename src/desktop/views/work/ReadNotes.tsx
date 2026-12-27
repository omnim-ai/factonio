// What `Work` says about its own reads: one warning per failed read with its reason and `Retry`, and the paused note. Each
// pane states the reads it shows; the content stays below, never remounted by a warning that comes or goes.
import type { UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { parseV2Error } from '../../api/v2'
import { PAUSED_NOTE } from '../../components/ScreenState'
import type { ScreenQuery } from '../../components/ScreenState'

type ReadQuery = Pick<UseQueryResult<unknown>, 'data' | 'isError' | 'error' | 'refetch'>

export interface Read {
  readonly id: string
  /** What the owner sees of it, as in `Could not refresh <what>`. */
  readonly what: string
  readonly query: ReadQuery
  /** The other pane states it too: said once where both show (CSS). */
  readonly twice?: boolean
  /** The pane is nothing without it: a failed first read stands in its place. */
  readonly whole?: boolean
  /** Another way on, after `Retry`. */
  readonly more?: ReactNode
}

const again = (reads: readonly Read[]) => () => { for (const r of reads) void r.query.refetch() }

/** `reads`: the ids of what it reads again. */
export const RetryRead = ({ reads, onRetry }: { reads: readonly string[]; onRetry: () => void }) =>
  <button type="button" className="fc2-btn" data-action="retry-read" data-reads={reads.join(' ')} onClick={onRetry}>{'Retry'}</button>

function Failed({ read }: { read: Read }) {
  const { message } = parseV2Error(read.query.error)
  const kept = read.query.data !== undefined
  const instead = !kept && read.whole === true
  return <div className={instead ? 'fc2-state' : 'fc2-note fc2-read-note'} data-state="error" role="alert" data-read={read.id} data-twice={read.twice === true ? 'true' : undefined}>
    <p key="m" className="fc2-state-msg" data-part="list-error">{instead ? message : `Could not ${kept ? 'refresh' : 'read'} ${read.what}: ${message}`}</p>
    <RetryRead key="r" reads={[read.id]} onRetry={again([read])} />
    {read.more ?? null}
  </div>
}

export function ReadNotes({ reads, paused }: { reads: readonly Read[]; paused: boolean }) {
  return <>
    {reads.filter(r => r.query.isError).map(r => <Failed key={r.id} read={r} />)}
    {paused && reads.some(r => r.query.data !== undefined)
      ? <div key="paused" className="fc2-note fc2-read-note" role="status" data-read="paused"><span key="t">{PAUSED_NOTE}</span><RetryRead key="r" reads={reads.map(r => r.id)} onRetry={again(reads)} /></div> : null}
  </>
}

/** `query` for the content below its `ReadNotes`, which already say that its refresh failed. */
export const heldQuery = <T,>(query: ScreenQuery<T>): ScreenQuery<T> => (query.data === undefined ? query : { data: query.data, isError: false, error: null })
