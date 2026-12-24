// Pieces shared by the Resources board and the Shared Resources editor.
import type { MouseEvent, ReactNode } from 'react'
import { readFailure } from '../../api/resources'
import type { ResourceFeed } from '../../api/resources'
import { useEffect, useRef } from '../../api/runtime'
import { Glyph } from '../../components/Glyph'
import { plural } from '../../pure/formatters'
import type { ResourceLimitV2 } from '../../types/api.generated'

export const slots = (n: number): string => plural(n, 'slot', 'slots')

/**
 * The click handler of every editor action and Retry. One action can put another under the pointer, so a click that
 * continues a double-click (`detail` 2 or more) does nothing; a keyboard activation has `detail` 0.
 */
export const singleClick = (act: () => void) => (e: MouseEvent): void => { if (e.detail <= 1) act() }

type Refs = Record<string, HTMLElement | null>
export type RegisterRef = (key: string) => (el: HTMLElement | null) => void

/** A control outside the resource surface holds focus, wherever it was when the request started. */
function heldElsewhere(doc: Partial<Document> | undefined): boolean {
  const held = doc?.activeElement ?? null
  return held !== null && held !== doc?.body && held.closest('.fc2-res') === null
}

/**
 * Keyed focus targets of one surface. Each commit focuses the key `take` returns (a user action asked for it); else,
 * when the control that held focus was removed or disabled, the first present `fallbacks` key. Focus held elsewhere on
 * the page is never taken: a key asked for meanwhile is dropped.
 */
export function useFocusKeys(take: () => string | null, fallbacks: readonly string[]) {
  const targetsRef = useRef<Refs>({})
  const insideRef = useRef(false)
  useEffect(() => {
    const doc = (globalThis as { document?: Partial<Document> }).document
    const asked = take()
    const key = heldElsewhere(doc) ? null : asked
    const lost = insideRef.current && doc?.body !== undefined && doc.activeElement === doc.body
    const keys = key === null ? [] : [key]
    const target = [...keys, ...(lost || key !== null ? fallbacks : [])].map(k => targetsRef.current[k]).find(el => el !== null && el !== undefined)
    target?.focus()
  })
  const register: RegisterRef = key => el => { targetsRef.current[key] = el }
  const within = { onFocus: () => { insideRef.current = true }, onBlur: () => { insideRef.current = false } }
  return { register, within }
}

/** A warning box with a shape cue; `label` leads it in bold. */
export function Warning({ state, label, children, action }: { state: string; label?: string; children: ReactNode; action?: ReactNode }) {
  return <div className="fc2-res-warn" role="alert" data-state={state}>
    <Glyph key="g" kind="dia" />
    <div key="b" className="fc2-res-warn-b">
      {label === undefined ? null : <strong key="l">{`${label} `}</strong>}
      {children}
      {action}
    </div>
  </div>
}

export function RetryButton({ register, onRetry }: { register: RegisterRef; onRetry: () => void }) {
  return <div className="fc2-act-row"><button type="button" ref={register('retry')} className="fc2-btn" data-action="retry" onClick={singleClick(onRetry)}>{'Retry'}</button></div>
}

/** Name and capacity pairs of one list. */
export function PoolPairs({ pools, label }: { pools: readonly ResourceLimitV2[]; label: string }) {
  if (pools.length === 0) return <p className="fc2-res-pairs" data-empty="true">{'No pools'}</p>
  return <ul className="fc2-res-pairs" aria-label={label}>
    {pools.map(p => <li key={p.name} data-pool={p.name}><code key="n">{p.name}</code><span key="c">{slots(p.capacity)}</span></li>)}
  </ul>
}

export function Unsupported({ children }: { children: string }) {
  return <div className="fc2-res-warn" role="status" data-state="unsupported"><Glyph key="g" kind="dia" /><div key="b" className="fc2-res-warn-b">{children}</div></div>
}

/** Before any good reading: loading, an older server, or a failed first read with Retry. */
export function FirstRead({ feed, unsupported, register, onRetry }: { feed: ResourceFeed; unsupported: string; register: RegisterRef; onRetry: () => void }) {
  if (feed.error === null) return <p className="fc2-res-line" role="status" data-state="loading">{'Loading resources…'}</p>
  if (feed.error.status === 404) return <Unsupported>{unsupported}</Unsupported>
  return <Warning state="error" action={<RetryButton key="r" register={register} onRetry={onRetry} />}>{`Could not load resources. ${feed.error.message}`}</Warning>
}

/** The last good reading is still shown, but its refresh failed. */
export function StaleWarning({ feed, register, onRetry }: { feed: ResourceFeed; register: RegisterRef; onRetry: () => void }) {
  if (feed.error === null) return null
  return <Warning state="stale" label="Stale reading." action={<RetryButton key="r" register={register} onRetry={onRetry} />}>
    {`Refresh failed. ${readFailure(feed.error)} Showing the last successful reading.`}
  </Warning>
}
