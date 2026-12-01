import type { UseQueryResult } from '@hermes/plugin-sdk'
import { Icon } from '../../components/Icons'
import { panelMemberVendorPill, plural } from '../../pure/formatters'
import type { ModelsStatusPayload, VerifyPanelStatusConfig, VerifyPanelStatusEntry } from '../../types/domain'

type VpState = 'ready' | 'incomplete' | 'unconfigured'

function vpReadyBadge(state: VpState, p: VerifyPanelStatusConfig) {
  return {
    ready: <span className="fc-ready" data-tone="ok">
      <Icon name="check" size={11} />
      {`Ready · ${plural(p.distinct_vendor_count ?? 0, 'vendor', 'vendors')}`}
    </span>,
    incomplete: <span className="fc-ready" data-tone="warn"><Icon name="attention" size={11} />{'Incomplete'}</span>,
    unconfigured: <span className="fc-ready" data-tone="muted"><Icon name="dot" size={11} />{'Unconfigured'}</span>
  }[state]
}

// 1-based member position: the server's `index` when it is an integer, else the list position.
function vpMemberIndex(e: VerifyPanelStatusEntry | null, i: number) {
  const idx = e?.index
  return (typeof idx === 'number' && Number.isInteger(idx) ? idx : i) + 1
}

function vpMember(e: VerifyPanelStatusEntry | null, i: number, dups: readonly string[]) {
  const pill = panelMemberVendorPill(e, dups)
  return <li key={`${i}:${e?.label}`} className="fc-vp-member" data-vendor={e?.vendor ? String(e.vendor) : 'unknown'}>
    <span key="i" className="fc-vp-idx">{String(vpMemberIndex(e, i))}</span>
    <span key="l" className="fc-mono" title={String(e?.label ?? '')}>{String(e?.label ?? '—')}</span>
    {pill ? <span key="v" className="fc-vendor" data-dup={String(pill.warn)}>{pill.text}</span> : null}
  </li>
}

function vpMembers(entries: readonly (VerifyPanelStatusEntry | null)[], dups: readonly string[]) {
  if (entries.length) {
    return <ul className="fc-vp-members" aria-label="Panel members">
      {entries.map((e, i) => vpMember(e, i, dups))}
    </ul>
  }
  return <p className="fc-vp-empty">
    {'No panel members. Add ≥2 models from different vendors to the '}
    <span className="fc-src-label" title="settings.verify_panel">{'panel config'}</span>
    {'.'}
  </p>
}

function vpWarning(p: VerifyPanelStatusConfig, advisories: readonly string[]) {
  if (!(!p.valid && p.warning)) return null
  return <div className="fc-vp-warn" role="status">
    <Icon name="attention" size={13} />
    <div>
      {String(p.warning)}
      {advisories.length ? <ul>{advisories.map(a => <li key={a}>{String(a)}</li>)}</ul> : null}
    </div>
  </div>
}

// The raw config key stays in the tooltip; visible copy says `Panel config`.
function vpSource(p: VerifyPanelStatusConfig) {
  return p.source && p.source !== 'unset'
    ? <span className="fc-vp-src fc-src-label" data-source={String(p.source)} title={`Config source: ${String(p.source)}`}>{'Panel config'}</span>
    : null
}

const VP_SCOPE = 'Standard rigor uses the Verify phase model below; high rigor runs this multi-vendor Verification Panel.'

function vpCard(p: VerifyPanelStatusConfig, defaultRigor: string | null | undefined) {
  const title = <span className="fc-vp-title">{'Verification Panel'}</span>
  const entries = Array.isArray(p.entries) ? p.entries : []
  const dups = Array.isArray(p.duplicate_vendors) ? p.duplicate_vendors : []
  const advisories = Array.isArray(p.advisories) ? p.advisories : []
  const rigor = defaultRigor ? String(defaultRigor) : null
  const state: VpState = p.valid ? 'ready' : entries.length ? 'incomplete' : 'unconfigured'
  return <div className="fc-card fc-vp" aria-label="Verification panel and rigor status" data-state={state}>
    <div className="fc-vp-bar">
      {title}
      <span className="fc-vp-lbl">{'Default rigor'}</span>
      <span className="fc-tag fc-rigor" data-rigor={rigor || ''}>{rigor || 'invalid'}</span>
      {vpReadyBadge(state, p)}
      {vpSource(p)}
    </div>
    {vpMembers(entries, dups)}
    {vpWarning(p, advisories)}
    <p className="fc-vp-scope">{VP_SCOPE}</p>
  </div>
}

// GET /models `verify_panel` (config.validate_verify_panel) + `default_rigor`.
export function VerifyPanelStatus({ query }: { query: UseQueryResult<ModelsStatusPayload> }) {
  const title = <span className="fc-vp-title">{'Verification Panel'}</span>
  if (query?.isError && query?.data == null) return null
  if (query?.data == null) {
    return <div className="fc-card fc-vp" aria-busy="true" data-state="loading">
      <div className="fc-vp-bar">{title}</div>
      <span className="fc-vp-skel" />
    </div>
  }
  const p = query.data.verify_panel
  if (!p || typeof p !== 'object') return null
  return vpCard(p, query.data.default_rigor)
}
