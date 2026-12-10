import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { isStaleState, refreshStale } from '../../api/actions'
import { usePendingLocks } from '../../api/locks'
import { pageHref } from '../../api/routes'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import { V2_KEY, parseV2Error } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { FramingV2, WorkstreamDetailResponse, WorkstreamSummaryV2 } from '../../types/api.generated'

/** A summary (list, rail) or detail (Inspector) workstream; the menu reads only its id and title. */
export type WorkstreamRef = Pick<WorkstreamSummaryV2 | WorkstreamDetailResponse, 'workstream' | 'title'>

/** The zero-unit copy: units only appear after design approval while that approval is awaited (served framing). */
export const noUnitsCopy = (framing: FramingV2): string =>
  framing.design === 'awaiting' ? 'Units appear when the design is approved.' : 'No delivery units yet.'

type MenuState = 'closed' | 'open' | 'confirm'

const MENU_ICON = <svg className="fc2-g" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><circle cx={3} cy={8} r={1.4} /><circle cx={8} cy={8} r={1.4} /><circle cx={13} cy={8} r={1.4} /></svg>

const archivePath = (workstream: string) => `/workstreams/${encodeURIComponent(workstream)}/archive`

/** The owner `POST /workstreams/{ws}/archive` (explicit confirmation); the server refuses while a card runs. */
function useArchive(ctx: PluginContext, workstream: string) {
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, 'archive')
  const [error, setError] = useState<string | null>(null)
  const run = async (): Promise<boolean> => {
    if (!locks.claim(workstream)) return false
    setError(null)
    try {
      await ctx.rest(archivePath(workstream), { method: 'POST', body: { confirmed: true } })
      host.notify({ kind: 'success', message: 'Workstream archived' })
      client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
      return true
    } catch (err) {
      const error = parseV2Error(err)
      setError(error.message)
      if (isStaleState(error)) refreshStale(client, error.message)
      return false
    } finally {
      locks.release(workstream)
    }
  }
  return { busy: locks.has(workstream), error, run, reset: () => setError(null) }
}

type Archive = ReturnType<typeof useArchive>

function ArchiveConfirm({ archive, ws, onDone }: { archive: Archive; ws: WorkstreamRef; onDone: () => void }) {
  const confirm = async () => { if (await archive.run()) onDone() }
  return <div className="fc2-confirm fc2-rws-confirm" role="group" aria-label={`Archive ${ws.title}`}>
    <p key="c" className="fc2-act-consequence">{'Archive this workstream? Its cards leave the board; Changes and branches are untouched.'}</p>
    <div key="row" className="fc2-act-row">
      <button key="ok" type="button" className="fc2-btn fc2-btn--sm fc2-btn--pri" data-action="confirm-archive" disabled={archive.busy} onClick={() => { void confirm() }}>{archive.busy ? 'Archiving…' : 'Archive'}</button>
      <button key="no" type="button" className="fc2-btn fc2-btn--sm" data-action="cancel-archive" onClick={onDone}>{'Cancel'}</button>
    </div>
    {archive.error ? <p key="e" className="fc2-err" role="alert">{archive.error}</p> : null}
  </div>
}

type MenuProps = { ctx: PluginContext; ws: WorkstreamRef & { mode?: string | null }; inWorkstreams?: boolean }

/** Per-workstream overflow menu: `Open in page ↗` and, for an investigation (served `mode`), `Open report ↗` (unless
 * `inWorkstreams`: already there), Archive (inline confirmation).
 * Keyed by workstream so an open confirmation or error never survives a switch to another workstream. */
export const WorkstreamMenu = (p: MenuProps) => <Menu key={p.ws.workstream} {...p} />

function Menu({ ctx, ws, inWorkstreams = false }: MenuProps) {
  const [menu, setMenu] = useState<MenuState>('closed')
  const archive = useArchive(ctx, ws.workstream)
  const button = useRef<HTMLButtonElement | null>(null)
  const close = () => {
    setMenu('closed')
    try { button.current?.focus() } catch { /* focus is best-effort */ }
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape') return
    e.preventDefault()
    close()
  }
  const open = () => {
    setMenu('closed')
    host.navigate(pageHref({ tab: 'workstreams', ws: ws.workstream }))
  }
  return <div className="fc2-rws-menu-wrap" onKeyDown={onKeyDown}>
    <button key="b" ref={button} type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost fc2-rws-menu-btn" data-action="ws-menu" aria-haspopup="menu"
      aria-expanded={menu === 'open' ? 'true' : 'false'} aria-label={`Actions for ${ws.title}`} onClick={() => setMenu(m => (m === 'open' ? 'closed' : 'open'))}>
      {MENU_ICON}
    </button>
    {menu === 'open' ? <div key="m" className="fc2-rws-menu" role="menu" aria-label={`Actions for ${ws.title}`}>
        {inWorkstreams ? null : <button key="o" type="button" role="menuitem" className="fc2-rws-menu-item" data-action="ws-open" onClick={open}>
            {'Open in page'}
            <span key="a" className="fc2-nav-arrow" aria-hidden="true">{'\u2197'}</span>
          </button>}
        {inWorkstreams || ws.mode !== 'investigate' ? null : <button key="r" type="button" role="menuitem" className="fc2-rws-menu-item" data-action="ws-report" onClick={open}>
            {'Open report'}
            <span key="a" className="fc2-nav-arrow" aria-hidden="true">{'\u2197'}</span>
          </button>}
        <button key="a" type="button" role="menuitem" className="fc2-rws-menu-item" data-action="ws-archive"
          disabled={archive.busy} onClick={() => { if (archive.busy) return; archive.reset(); setMenu('confirm') }}>{archive.busy ? 'Archiving…' : 'Archive'}</button>
      </div> : null}
    {menu === 'confirm' ? <ArchiveConfirm key="c" archive={archive} ws={ws} onDone={close} /> : null}
  </div>
}

type ArchiveProps = { ctx: PluginContext; ws: WorkstreamRef }

/** A quiet "Archive workstream…" (expanded Inbox items) opening the same inline confirmation as the menu, keyed by workstream. */
export const ArchiveWorkstream = (p: ArchiveProps) => <ArchiveLink key={p.ws.workstream} {...p} />

function ArchiveLink({ ctx, ws }: ArchiveProps) {
  const [confirming, setConfirming] = useState(false)
  const archive = useArchive(ctx, ws.workstream)
  if (confirming) return <ArchiveConfirm archive={archive} ws={ws} onDone={() => setConfirming(false)} />
  return <button type="button" className="fc2-link" data-action="ws-archive" disabled={archive.busy} onClick={() => { archive.reset(); setConfirming(true) }}>{'Archive workstream…'}</button>
}

const FRAMING_WORD: Readonly<Record<string, string>> = {
  done: 'done', running: 'running', queued: 'queued', attention: 'needs attention', awaiting: 'awaiting your approval', skipped: 'skipped',
}

/** "Define · done → Design · awaiting your approval → 3 units": the served framing steps, oldest first. */
export function FramingLine({ ws }: { ws: WorkstreamSummaryV2 }) {
  const steps: string[] = []
  const word = (code: string) => FRAMING_WORD[code] ?? code
  if (ws.framing.define !== null) steps.push(`Define · ${word(ws.framing.define)}`)
  if (ws.framing.design !== null) steps.push(`Design · ${word(ws.framing.design)}`)
  const units = ws.planned_units ?? ws.units.length
  if (units > 0) steps.push(plural(units, 'unit', 'units'))
  return <ol className="fc2-frame" aria-label="Stages, oldest to newest">
    {steps.map(s => <li key={s}>{s}</li>)}
  </ol>
}
