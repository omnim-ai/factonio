import type { ChangeEvent } from 'react'
import { host } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { PHASE_FILTERS, PHASE_OPTIONS, ROUTE_PATH, STATUS_TILES } from '../../pure/constants'

function Seg({ label, items, value, onSelect, fit }: { label: string; items: readonly (readonly [string, string])[]; value: string; onSelect: (value: string) => void; fit?: boolean }) {
  return <div className={fit ? 'fc-sb-seg fc-sb-seg--fit' : 'fc-sb-seg'} role="group" aria-label={label}>
    {items.map(([v, l]) =>
      <button key={v} type="button" data-value={v} aria-pressed={value === v ? 'true' : 'false'} onClick={() => onSelect(v)}>
        {l}
      </button>
    )}
  </div>
}

// Three rows: title + Dashboard · Scope + Phase select · four disjoint status tiles.
export function SidebarHeader({ n, scope, setScope, status, setStatus, phase, setPhase }: { n: Readonly<Record<string, number>> | null; scope: string; setScope: (scope: string) => void; status: string; setStatus: (status: string) => void; phase: string; setPhase: (phase: string) => void }) {
  const stat = ([v = '', l, tip]: readonly string[]) => {
    const hot = v === 'attention' && !!n && Number(n.attention) > 0
    return <button key={v} type="button" className="fc-sb-stat" data-value={v} aria-pressed={status === v ? 'true' : 'false'} data-hot={hot ? 'true' : undefined} title={tip} onClick={() => setStatus(status === v ? 'all' : v)}>
      <span key="n" className="fc-sb-stat-n">{n ? String(n[v]) : '–'}</span>
      <span key="l" className="fc-sb-stat-l">{l}</span>
    </button>
  }
  return <div className="fc-sb-head">
    <div key="title" className="fc-sb-titlebar">
      <h2 key="h" className="fc-sb-title">{'Factonio'}</h2>
      <span key="sp" className="fc-sb-spacer" />
      <button key="dash" type="button" className="fc-sb-btn" data-action="dashboard" title="Open the Factonio dashboard" onClick={() => host.navigate(ROUTE_PATH)}>
        <Icon key="i" name="dash" />
        {'Dashboard'}
      </button>
    </div>
    <div key="filters" className="fc-sb-row2 fc-sb-filters">
      <Seg key="scope" label="Scope" items={[['thread', 'This thread'], ['all', 'All sessions']]} value={scope} onSelect={setScope} />
      <select key="phase" className="fc-sb-sel" data-filter="phase" aria-label="Filter by phase" title="Filter by phase" value={phase} onChange={(e: ChangeEvent<HTMLSelectElement>) => {
              const v = e?.target?.value
              if (PHASE_FILTERS.includes(v)) setPhase(v)
            }}>
        {PHASE_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </div>
    <div key="stats" className="fc-sb-stats" role="group" aria-label="Filter by status">{STATUS_TILES.map(stat)}</div>
  </div>
}

export function SidebarEmpty({ icon, title, text, cta, onCta }: { icon: string; title: string; text: string; cta?: string; onCta?: () => void }) {
  return <div className="fc-sb-empty">
    <span className="fc-sb-empty-ico"><Icon name={icon} size={16} /></span>
    <h3>{title}</h3>
    <p>{text}</p>
    {cta ? <button type="button" className="fc-sb-btn fc-sb-btn--primary" onClick={onCta}>{cta}</button> : null}
  </div>
}

export function SidebarSkeleton() {
  const one = (w: number, i: number) => <div key={i} className="fc-sb-skel" aria-hidden="true">
    <span style={{ width: `${w}%` }} />
    <span style={{ width: '90%', height: '3px' }} />
    <span style={{ width: '70%' }} />
    <span style={{ width: '45%' }} />
  </div>
  return [one(62, 0), one(48, 1), one(55, 2), <span key="sr" className="fc-sb-sr">{'Loading cards'}</span>]
}
