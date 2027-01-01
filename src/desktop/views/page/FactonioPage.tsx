import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { useStatusQuery } from '../../api/live'
import { navigatePage, resolveTab, useRoute } from '../../api/routes'
import type { PageTab } from '../../api/routes'
import { useRef } from '../../api/runtime'
import { INSIGHTS_TAB } from './InsightsTab'
import { LEDGER_TAB } from './LedgerTab'
import { RESOURCES_TAB } from './ResourcesTab'
import { SETTINGS_TAB } from './SettingsTab'
import type { PageTabSpec } from './tabSpec'
import { WORK_TAB } from './WorkTab'

/** Tab order Work · Ledger · Insights · Resources · Settings; unshipped tabs are hidden. */
export const TABS: readonly PageTabSpec[] = [WORK_TAB, LEDGER_TAB, INSIGHTS_TAB, RESOURCES_TAB, SETTINGS_TAB]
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
  const warning = useStatusQuery(ctx).status.data?.warning
  const route = useRoute()
  const tab = resolveTab(route.tab, route.workstream, VISIBLE_IDS)
  const select = (next: PageTab) => navigatePage({ tab: next })
  const active = VISIBLE.find(t => t.id === tab)
  return <div className="fc2-page">
    <div className="fc2-wrap" data-tab={tab ?? undefined}>
      <header key="head" className="fc2-page-head">
        <h1 key="t" className="fc2-title">{'Factonio'}</h1>
        <p key="s" className="fc2-sub">{'Every chat and repository: act, audit, measure, tune.'}</p>
        {warning === undefined ? null : <p key="warning" className="fc2-note" role="status">{warning}</p>}
        {tab === null ? null : <PageTabs key="tabs" ctx={ctx} tab={tab} onSelect={select} />}
      </header>
      {active === undefined ? null : <section key={`panel-${active.id}`} className="fc2-panel" role="tabpanel" id={`fc2-panel-${active.id}`} aria-labelledby={`fc2-tab-${active.id}`} data-tab={active.id}>
          <active.Panel ctx={ctx} />
        </section>}
    </div>
  </div>
}
