import type { PluginContext } from '@hermes/plugin-sdk'
import { inspectorHref, pageHref } from '../../api/routes'
import { useKept, useLastGood, useV2Query } from '../../api/live'
import { useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { getResources, parseV2Error, v2Key } from '../../api/v2'
import { Glyph } from '../../components/Glyph'
import { ScreenState } from '../../components/ScreenState'
import { fmtAgo } from '../../pure/formatters'
import type { ResourceBoardItemV2, ResourceUserV2, ResourcesBoardV2 } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'

export const RESOURCES_KEY = v2Key('resources')
const SETTINGS_HREF = pageHref({ tab: 'settings', section: 'policy' })

const ago = (since: number) => fmtAgo(new Date(since * 1000).toISOString())

/** The Card (linked to its Workstream when the board still has it), then hook, repository and how long. */
function User({ u }: { u: ResourceUserV2 }) {
  const name = u.title || u.card_id || 'A hook run outside a Card'
  return <span className="fc2-res-user">
    {u.workstream ? <NavLink key="c" href={inspectorHref(u.workstream)} arrow={false}>{name}</NavLink> : <span key="c">{name}</span>}
    <span key="m" className="fc2-help fc2-mono">{`${u.repo} · hook ${u.hook} · ${ago(u.since)}`}</span>
  </span>
}

/** A resource's use: of its slots, or why it has none: `Removed` only while removed slots are still held, else it is not
 * configured (never, or no longer) and listed only for its waiting requests. */
const slotUse = (r: ResourceBoardItemV2) =>
  r.slots.length > 0 ? `${r.in_use}/${r.slots.length} in use` : r.retiring.length > 0 ? `Removed · ${r.in_use} in use` : 'Not configured'

function ResourceList({ items, selected, onSelect }: { items: readonly ResourceBoardItemV2[]; selected: string; onSelect: (name: string) => void }) {
  return <div className="fc2-res-list" role="listbox" aria-label="Shared resources">
    {items.map(r => <button key={r.name} type="button" role="option" aria-selected={r.name === selected ? 'true' : 'false'} className="fc2-res-li" data-resource={r.name} onClick={() => onSelect(r.name)}>
      <span key="t" className="fc2-res-li-top"><code key="n" className="fc2-mono">{r.name}</code>
        <span key="c" className="fc2-help">{slotUse(r)}{r.queued > 0 ? <span key="q" className="fc2-tone" data-tone="warn">{`\u00a0· ${r.queued} waiting`}</span> : null}</span></span>
      <span key="b" className="fc2-res-bar"><span key="f" style={{ width: `${Math.min(1, r.in_use / Math.max(1, r.slots.length)) * 100}%` }} /></span>
    </button>)}
  </div>
}

function ResourceDetail({ r }: { r: ResourceBoardItemV2 }) {
  return <div className="fc2-res-detail" data-resource-detail={r.name}>
    <ul key="s" className="fc2-res-slots" aria-label={`${r.name} slots`}>
      {r.slots.map(s => <li key={s.label} className="fc2-res-slot" data-busy={s.holder === null ? 'false' : 'true'}>
        <code key="l" className="fc2-mono fc2-res-name">{s.label}</code>
        {s.holder === null ? <span key="f" className="fc2-help">{'Free'}</span> : <User key="u" u={s.holder} />}
      </li>)}
    </ul>
    {r.retiring.length === 0 ? null : [
      <h4 key="rh" className="fc2-label">{'Removed slots still in use'}</h4>,
      <ul key="r" className="fc2-res-slots" aria-label={`${r.name} removed slots`}>
        {r.retiring.map(s => <li key={s.label} className="fc2-res-slot" data-busy="retiring">
          <code key="l" className="fc2-mono fc2-res-name">{s.label}</code>
          {s.holder === null ? <span key="f" className="fc2-help">{'Finishing'}</span> : <User key="u" u={s.holder} />}
        </li>)}
      </ul>]}
    <h4 key="qh" className="fc2-label">{'Waiting, first in first served'}</h4>
    {r.queue.length === 0
      ? <p key="qn" className="fc2-help">{'Nobody is waiting.'}</p>
      : <ol key="q" className="fc2-res-queue">{r.queue.map((q, i) => <li key={`${q.card_id ?? ''}-${i}`}>
          <User key="u" u={q} />{q.needed > 1 ? <span key="n" className="fc2-help">{` needs ${q.needed} slots`}</span> : null}
        </li>)}</ol>}
  </div>
}

/** ``error``: the reading's own error; with ``stale`` the board shown is the last error-free reading instead of it. */
function Board({ data, error, stale, refreshError }: { data: ResourcesBoardV2; error: string | null; stale: boolean; refreshError: string | null }) {
  const [picked, setPicked] = useState<string | null>(null)
  const current = data.items.find(r => r.name === picked) ?? data.items[0]
  return <div className="fc2-res-board" data-stale={stale ? 'true' : 'false'}>
    {refreshError === null ? null : <p key="x" className="fc2-err" role="alert" data-refresh-error="true">{`Couldn't refresh: ${refreshError} Showing the last reading; retrying.`}</p>}
    {error === null ? null : <p key="w" className="fc2-note" data-tone="warn" role={stale ? 'alert' : undefined} data-reading-error="true"><Glyph kind="dia" />{` ${error}`}{stale ? <span key="s" className="fc2-help">{' Showing the last good reading; retrying.'}</span> : null}</p>}
    {current === undefined
      ? error === null ? <p key="none" className="fc2-help">{'No shared resources are configured. '}<NavLink key="l" href={SETTINGS_HREF}>{'Add one in Settings'}</NavLink></p> : null
      : <div key="split" className="fc2-res-split">
          <ResourceList key="l" items={data.items} selected={current.name} onSelect={setPicked} />
          <ResourceDetail key="d" r={current} />
        </div>}
    <p key="n" className="fc2-help">{'Live from this host. Change slots in '}<NavLink key="s" href={SETTINGS_HREF}>{'Settings → Shared resources'}</NavLink></p>
  </div>
}

/** Slot use is read live from `resources.db`, outside the change feed, so the open tab polls instead of waiting for an event. */
export const RESOURCES_POLL_MS = 3_000

/** The Resources tab (`GET /v2/resources`): who holds each slot and who waits, reloaded on open and polled while open.
 * A failed refresh keeps the last good reading (`useKept`) with the error shown, and polling goes on until it recovers.
 * So does a reading carrying its own `error` (no items): the last error-free board stays, marked stale, under it. */
export function ResourcesBoard({ ctx }: { ctx: PluginContext }) {
  const client = useQueryClient()
  const openedRef = useRef(false)
  // The page header keeps this query cached for the tab switch, so opening the tab would otherwise show old holders.
  // Once per mount: the query client's identity is not stable across renders.
  useEffect(() => {
    if (openedRef.current) return
    openedRef.current = true
    client.invalidateQueries({ queryKey: RESOURCES_KEY }).catch(() => undefined)
  }, [client])
  const { query, paused } = useV2Query<ResourcesBoardV2>(ctx, { queryKey: RESOURCES_KEY, queryFn: () => getResources(ctx) }, RESOURCES_POLL_MS)
  const kept = useKept(query)
  const good = useLastGood(kept.data)
  const refreshError = kept.isError && kept.data !== undefined ? parseV2Error(kept.error).message : null
  return <ScreenState query={kept} paused={paused}>{data => {
    const shown = data.error !== null && good !== null ? good : data
    return <Board data={shown} error={data.error} stale={shown !== data} refreshError={refreshError} />
  }}</ScreenState>
}
