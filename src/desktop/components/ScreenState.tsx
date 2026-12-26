import type { UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { parseV2Error } from '../api/v2'

export const PAUSED_NOTE = 'Live updates paused · retrying'

export type ScreenQuery<T> = Pick<UseQueryResult<T>, 'data' | 'isError' | 'error'>

export interface ScreenStateProps<T> {
  query: ScreenQuery<T>
  /** The live feed is paused: cached content stays, with the paused note. */
  paused?: boolean
  isEmpty?: (data: T) => boolean
  /** Empty-state copy (from the prototype). */
  empty?: ReactNode
  children: (data: T) => ReactNode
  /** Reads again after a failed first read. */
  onRetry?: (() => void) | undefined
}

/**
 * The four distinct states of every data surface: loading, error (the server `detail.message`), empty and
 * content. A failed refresh over cached data keeps the content and adds a non-alert paused note.
 */
export function ScreenState<T>({ query, paused = false, isEmpty, empty, children, onRetry }: ScreenStateProps<T>) {
  const data = query.data
  if (data === undefined) {
    if (query.isError) {
      return <div className="fc2-state" data-state="error" role="alert">
        <p key="m" className="fc2-state-msg">{parseV2Error(query.error).message}</p>
        {onRetry === undefined ? null : <button key="r" type="button" className="fc2-btn" data-action="retry-read" onClick={onRetry}>{'Retry'}</button>}
      </div>
    }
    return <div className="fc2-state" data-state="loading" role="status" aria-busy="true">{'Loading…'}</div>
  }
  const note = query.isError || paused ? <p key="note" className="fc2-note" role="status">{PAUSED_NOTE}</p> : null
  if (isEmpty?.(data) === true) {
    return <div className="fc2-state" data-state="empty">
      {note}
      <div key="e" className="fc2-empty">{empty ?? 'Nothing here yet'}</div>
    </div>
  }
  return <div className="fc2-content" data-state="content">
    {note}
    {children(data)}
  </div>
}
