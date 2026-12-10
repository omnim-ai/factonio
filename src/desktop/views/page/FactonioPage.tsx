import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { routeQueryParam } from '../../api/host'
import { navigatePage, resolveTab } from '../../api/routes'
import type { PageTab } from '../../api/routes'
import { useEffect, useRef, useState } from '../../api/runtime'
import { INBOX_TAB } from './InboxTab'
import { INSIGHTS_TAB } from './InsightsTab'
import { LEDGER_TAB } from './LedgerTab'
import { REPOS_TAB } from './ReposTab'
import type { PageTabSpec } from './tabSpec'
import { WORKSTREAMS_TAB } from './WorkstreamsTab'

/** Tab order Inbox · Workstreams · Insights · Ledger · Repositories & policy; unshipped tabs are hidden. */
export const TABS: readonly PageTabSpec[] = [INBOX_TAB, WORKSTREAMS_TAB, INSIGHTS_TAB, LEDGER_TAB, REPOS_TAB]
const VISIBLE: readonly PageTabSpec[] = TABS.filter(t => t.shipped)
const VISIBLE_IDS: readonly PageTab[] = VISIBLE.map(t => t.id)

const KEY_STEP: Readonly<Record<string, (i: number, n: number) => number>> = {
  ArrowLeft: (i, n) => (i + n - 1) % n, ArrowRight: (i, n) => (i + 1) % n, Home: () => 0, End: (_i, n) => n - 1,
}

// APG tabs with roving tabindex; selection follows focus (ArrowLeft/Right wrap, Home/End jump).
function PageTabs({ ctx, tab, onSelect }: { ctx: PluginContext; tab: PageTab; onSelect: (tab: PageTab) => void }) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({})
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const step = Object.hasOwn(KEY_STEP, e.key) ? KEY_STEP[e.key] : undefined
    const next = step === undefined ? undefined : VISIBLE_IDS[step(VISIBLE_IDS.indexOf(tab), VISIBLE_IDS.length)]
    if (next === undefined) return
    e.preventDefault()
    onSelect(next)
    try { refs.current[next]?.focus() } catch { /* focus is best-effort */ }
  }
  return <div className="fc2-tabs" role="tablist" aria-label="Factonio" onKeyDown={onKeyDown}>
    {VISIBLE.map(t => <button key={t.id} type="button" role="tab" id={`fc2-tab-${t.id}`} ref={(el: HTMLButtonElement | null) => { refs.current[t.id] = el }} data-tab={t.id} aria-selected={tab === t.id ? 'true' : 'false'} aria-controls={`fc2-panel-${t.id}`} tabIndex={tab === t.id ? 0 : -1} className="fc2-tab" onClick={() => onSelect(t.id)}>
      {t.label}
      {t.Badge === undefined ? null : <t.Badge key="badge" ctx={ctx} />}
    </button>)}
  </div>
}

/** The `/factonio` page shell: header, tabs and the active tab's panel (route state in `?tab=`). */
export function FactonioPage({ ctx }: { ctx: PluginContext }) {
  const tabParam = routeQueryParam('tab')
  const workstreamParam = routeQueryParam('workstream', 'tenant')
  const [tab, setTab] = useState(() => resolveTab(tabParam, workstreamParam, VISIBLE_IDS))
  useEffect(() => {
    setTab(resolveTab(tabParam, workstreamParam, VISIBLE_IDS))
  }, [tabParam, workstreamParam])
  const select = (next: PageTab) => {
    setTab(next)
    navigatePage({ tab: next })
  }
  const active = VISIBLE.find(t => t.id === tab)
  return <div className="fc2-page">
    <div className="fc2-wrap">
      <header key="head" className="fc2-page-head">
        <h1 key="t" className="fc2-title">{'Factonio'}</h1>
        <p key="s" className="fc2-sub">{'One factory, three jobs: act, watch, audit and tune.'}</p>
        {tab === null ? null : <PageTabs key="tabs" ctx={ctx} tab={tab} onSelect={select} />}
      </header>
      {active === undefined ? null : <section key={`panel-${active.id}`} className="fc2-panel" role="tabpanel" id={`fc2-panel-${active.id}`} aria-labelledby={`fc2-tab-${active.id}`} data-tab={active.id}>
          <active.Panel ctx={ctx} />
        </section>}
    </div>
  </div>
}
