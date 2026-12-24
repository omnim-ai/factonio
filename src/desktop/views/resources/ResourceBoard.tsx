import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { useStatusQuery } from '../../api/live'
import { useResourceFeed } from '../../api/resources'
import type { ResourceFeed } from '../../api/resources'
import { hasCapability, parseV2Error } from '../../api/v2'
import type { ResourcePoolV2 } from '../../types/api.generated'
import { FirstRead, RetryButton, StaleWarning, Unsupported, Warning, slots, useFocusKeys } from './parts'
import type { RegisterRef } from './parts'

const REASON: Readonly<Record<string, string>> = { capacity: 'Waiting for capacity', fifo: 'Waiting behind earlier requests', ready: 'Ready to claim slots' }
const reasonText = (reason: string): string => (Object.hasOwn(REASON, reason) ? REASON[reason] ?? 'Waiting' : 'Waiting')

const UNSUPPORTED = 'This server does not support Resources. Update Factonio to see host pools.'

function Requests({ label, children }: { label: string; children: ReactNode }) {
  return <div className="fc2-res-col">
    <span key="l" className="fc2-res-label" aria-hidden="true">{label}</span>
    {children}
  </div>
}

/** One pool now: usage, one line per active request, and the queue oldest first. */
function Pool({ pool }: { pool: ResourcePoolV2 }) {
  const id = `fc2-res-pool-${pool.name}`
  const idle = pool.holders.length === 0 && pool.waiting.length === 0
  const share = pool.capacity > 0 ? Math.min(100, (100 * pool.in_use) / pool.capacity) : 0
  return <div className="fc2-res-pool" role="group" aria-labelledby={id} data-pool={pool.name}>
    <div key="u" className="fc2-res-col">
      <code key="n" id={id} className="fc2-res-name">{pool.name}</code>
      <div key="m" className="fc2-res-meter" aria-hidden="true"><div style={{ width: `${share}%` }} /></div>
      <span key="t" data-field="usage">{`${pool.in_use} of ${slots(pool.capacity)} in use${idle ? ' · Idle' : ''}`}</span>
    </div>
    <Requests key="a" label="Active requests">
      {pool.holders.length === 0
        ? <span key="n" className="fc2-help"><span className="fc2-sr-only">{'Active requests: '}</span>{'None'}</span>
        : <ul key="l" aria-label="Active requests">{pool.holders.map((h, i) => <li key={i}>{slots(h.slots)}</li>)}</ul>}
    </Requests>
    <Requests key="w" label="Waiting · oldest first">
      {pool.waiting.length === 0
        ? <span key="n" className="fc2-help"><span className="fc2-sr-only">{'Waiting: '}</span>{'None'}</span>
        : <ol key="l" aria-label="Waiting, oldest first">{pool.waiting.map((w, i) => <li key={i} data-reason={w.reason}>{`${slots(w.slots)} · ${reasonText(w.reason)}`}</li>)}</ol>}
    </Requests>
  </div>
}

function Pools({ pools }: { pools: readonly ResourcePoolV2[] }) {
  if (pools.length === 0) return <p className="fc2-res-line" data-state="empty">{'No resource pools configured on this host.'}</p>
  return <div className="fc2-res-board" data-state="content">
    <div key="head" className="fc2-res-head" aria-hidden="true"><span key="p">{'Pool · slot usage'}</span><span key="a">{'Active requests'}</span><span key="w">{'Waiting · oldest first'}</span></div>
    {pools.map(p => <Pool key={p.name} pool={p} />)}
  </div>
}

function BoardBody({ feed, register }: { feed: ResourceFeed; register: RegisterRef }) {
  const retry = () => feed.refresh()
  if (feed.reading === null) return <FirstRead feed={feed} unsupported={UNSUPPORTED} register={register} onRetry={retry} />
  return [<StaleWarning key="stale" feed={feed} register={register} onRetry={retry} />, <Pools key="pools" pools={feed.reading.data.resources} />]
}

/** The Resources tab: one shared reading, refreshed while the tab is visible. Nothing is edited here. */
export function ResourceBoard({ ctx }: { ctx: PluginContext }) {
  const { status } = useStatusQuery(ctx)
  const supported = hasCapability(status.data, 'v2_resources')
  const feed = useResourceFeed(ctx, supported)
  const { register, within } = useFocusKeys(() => null, ['retry', 'refresh', 'title'])
  const reading = supported ? feed.reading : null
  const editable = reading?.data.can_edit === true && hasCapability(status.data, 'v2_resources_write')
  return <section className="fc2-res" aria-labelledby="fc2-res-h" {...within}>
    <div key="bar" className="fc2-res-bar">
      <div key="t">
        <h2 key="h" id="fc2-res-h" className="fc2-view-title" ref={register('title')} tabIndex={-1}>{'Resources'}</h2>
        <p key="s" className="fc2-sub">{`Shared across this host${reading !== null && !editable ? ' · Read only' : ''}`}</p>
      </div>
      {reading === null ? null : <button key="r" type="button" ref={register('refresh')} className="fc2-btn" data-action="refresh-resources" onClick={() => feed.refresh()}>{'Refresh'}</button>}
    </div>
    <p key="live" className="fc2-sr-only" role="status">{supported ? feed.announce : ''}</p>
    {supported
      ? <BoardBody key="body" feed={feed} register={register} />
      : <Unread key="body" status={status} register={register} />}
  </section>
}

/** No served support: the status is still loading, could not be read, or belongs to an older server. */
function Unread({ status, register }: { status: ReturnType<typeof useStatusQuery>['status']; register: RegisterRef }) {
  if (status.data !== undefined) return <Unsupported>{UNSUPPORTED}</Unsupported>
  if (!status.isError) return <p className="fc2-res-line" role="status" data-state="loading">{'Loading resources…'}</p>
  const retry = () => { void status.refetch() }
  return <Warning state="error" action={<RetryButton key="r" register={register} onRetry={retry} />}>{`Could not load resources. ${parseV2Error(status.error).message}`}</Warning>
}
