import type { PluginContext } from '@hermes/plugin-sdk'
import { invalidateKeys, useAction } from '../../api/queries'
import { useQueryClient } from '../../api/runtime'
import { DiagStrip, ReevalButton, ReevalMessage, stripActs } from '../../components/DiagStrip'
import { Icon } from '../../components/Icons'
import { VendorChip } from '../../components/PrLink'
import { domSafe } from '../../pure/barrier'
import { TENANT_SLUG_RE } from '../../pure/constants'
import { PANEL_TONE, isCompactPanel, mixedPhases, panelSummary } from '../../pure/panels'
import type { computeWorkstreamPanels } from '../../pure/panels'

type StripPanel = ReturnType<typeof computeWorkstreamPanels>[number]

function panelStripLabel(p: StripPanel, total: number) {
  return `Verification panel: ${p.consensus}, ${p.decided} of ${total} lanes${p.hasDisagreement ? ', lanes disagree' : ''}${p.reason ? ', expected lanes missing' : ''}`
}

function panelDissentTitle(p: StripPanel) {
  return p.dissent ? `${p.dissent.lead}${p.dissent.quote ? `: “${p.dissent.quote}”` : ''}` : ''
}

function panelMissingCallout(p: StripPanel) {
  return p.reason
    ? <div key="miss" className="fc-sb-callout" data-tone="warn" data-kind="missing" role="note">
      <Icon key="i" name="attention" />
      <span key="b" className="fc-sb-callout-body" title={`${p.reason}; the panel cannot pass without every lane`}>
        <span key="k" className="fc-sb-kind">{'missing'}</span>
        {p.reason}
      </span>
    </div>
    : null
}

// With `showQuote` false a rejected lane card beside the strip already quotes the same reason.
function dissentQuote(quote: string | null, showQuote: boolean) {
  if (!quote) return null
  return showQuote ? [': ', <q key="q">{quote}</q>] : <span key="above" className="fc-sb-quote-above">{' · reason above'}</span>
}

function panelDissentCallout(p: StripPanel, full: string, showQuote: boolean) {
  return p.hasDisagreement && p.dissent
    ? <div key="dis" className="fc-sb-callout" data-tone="warn" data-kind="disagree" data-quote={showQuote ? undefined : 'above'} role="note">
      <Icon key="i" name="split" />
      <span key="b" className="fc-sb-callout-body" title={full}>
        <span key="k" className="fc-sb-kind">{'disagree'}</span>
        {p.dissent.lead}
        {dissentQuote(p.dissent.quote, showQuote)}
      </span>
    </div>
    : null
}

export function PanelStrip({ ctx, panel: p, tenant, showQuote = true }: { ctx: PluginContext; panel: StripPanel; tenant: string; showQuote?: boolean }) {
  const queryClient = useQueryClient()
  const [action, run] = useAction()
  const reeval = () => run(async () => {
    const body: Record<string, string> = { panel_id: p.id }
    if (typeof tenant === 'string' && TENANT_SLUG_RE.test(tenant)) body.tenant = tenant
    const res = await ctx.rest<unknown>('/panels/evaluate', { method: 'POST', body })
    invalidateKeys(queryClient, [['factonio', 'cards'], ['factonio', 'trail']])
    return res
  })
  const mixed = mixedPhases(p.lanes)
  const total = Math.max(p.lanes.length, p.expectedLaneCount || 0)
  const label = panelStripLabel(p, total)
  const full = panelDissentTitle(p)
  return <DiagStrip className="fc-sb-panel fc-sb-strip" label={label} data={{ 'data-panel': p.id, 'data-consensus': p.consensus, 'data-disagree': String(!!p.hasDisagreement) }} tone={p.consensus === 'reject' || p.hasDisagreement ? 'reject' : undefined} compact={isCompactPanel(p)} bodyId={`fc-sb-vp-${domSafe(p.id)}`} kind={<span key="k" className="fc-sb-strip-k" title="Multi-vendor verification panel">
      <Icon key="i" name="panel" size={11} />
      {'Panel'}
    </span>} summary={panelSummary(p, total)} tag={<span key="t" className="fc-sb-tag" data-tone={PANEL_TONE[p.consensus]} data-consensus={p.consensus}>
      {p.consensus}
    </span>}>
    <div key="v" className="fc-sb-vendors" aria-label="Lanes by vendor">
      {p.lanes.map((l) => <VendorChip key={l.cardId} lane={l} mixed={mixed} />)}
    </div>
    {panelMissingCallout(p)}
    {panelDissentCallout(p, full, showQuote)}
    {stripActs(ctx ? <ReevalButton key="re" label="verification panel" state={action} onRun={reeval} /> : null)}
    {ctx ? <ReevalMessage key="msg" state={action} onRun={reeval} what="panel" /> : null}
  </DiagStrip>
}
