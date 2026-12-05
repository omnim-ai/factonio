import { host } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { ROUTE_PATH } from '../../pure/constants'

/** `All` / `Active` pill counts (workstreams) and the unresolved attention behind the hot dot. */
export interface HeaderCounts {
  all: number
  active: number
  hot: number
}

function pill(value: string, label: string, status: string, setStatus: (status: string) => void, n: number | null, hot = 0) {
  const tip = hot ? `${hot} unresolved ${hot === 1 ? 'item needs' : 'items need'} attention` : undefined
  return <button key={value} type="button" className="fc-sb-pill" data-value={value} aria-pressed={status === value ? 'true' : 'false'} data-hot={hot ? 'true' : undefined} title={tip} onClick={() => setStatus(value)}>
    {label}
    {hot ? <span key="h" className="fc-sb-hot" role="img" aria-label={tip} /> : null}
    <span key="n" className="fc-sb-pill-n">{n == null ? '–' : String(n)}</span>
  </button>
}

// One compact bar: `All` / `Active` workstream filters (an amber dot beside Active while attention is
// unresolved, orthogonal to selection) and `Dashboard ↗` (label hidden at <= 270px, never clipped).
export function SidebarHeader({ n, status, setStatus }: { n: HeaderCounts | null; status: string; setStatus: (status: string) => void }) {
  return <div className="fc-sb-head">
    <div key="f" className="fc-sb-filters" role="group" aria-label="Filter workstreams">
      {pill('all', 'All', status, setStatus, n ? n.all : null)}
      {pill('open', 'Active', status, setStatus, n ? n.active : null, n ? n.hot : 0)}
    </div>
    <button key="dash" type="button" className="fc-sb-btn fc-sb-dash" data-action="dashboard" aria-label="Open the Factonio dashboard" title="Open the Factonio dashboard" onClick={() => host.navigate(ROUTE_PATH)}>
      <span key="l" className="fc-sb-dash-l">{'Dashboard'}</span>
      <span key="a" aria-hidden="true">{'↗'}</span>
    </button>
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
