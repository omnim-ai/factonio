import type { PluginContext } from '@hermes/plugin-sdk'
import { invalidateKeys, useAction } from '../../api/queries'
import { useQueryClient } from '../../api/runtime'
import { DiagStrip, ReevalButton, ReevalMessage, stripActs } from '../../components/DiagStrip'
import { Icon } from '../../components/Icons'
import { PrLink, VendorChip } from '../../components/PrLink'
import { SummaryText } from '../../components/SummaryText'
import type { ActionState } from '../../api/queries'
import { domSafe } from '../../pure/barrier'
import { WORKSTREAM_SLUG_RE } from '../../pure/constants'
import { PANEL_TONE, isCompactPanel, mixedPhases, panelSummary } from '../../pure/panels'
import type { computeWorkstreamPanels } from '../../pure/panels'
import { calloutKindLabel, verdictLabel } from '../../pure/sidebar'
import { currentPanelSummary } from '../../pure/summaries'
import type { AttentionLine } from '../../pure/summaries'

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
        <span key="k" className="fc-sb-kind">{calloutKindLabel('missing')}</span>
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

// A ready plain-English summary replaces the lead + quote (kept in the tooltip); it also explains a
// rejected / inconclusive consensus whose lanes agree.
function dissentText(p: StripPanel, showQuote: boolean) {
  return p.dissent ? [p.dissent.lead, dissentQuote(p.dissent.quote, showQuote)] : null
}

function panelDissentCallout(p: StripPanel, full: string, showQuote: boolean, summary: AttentionLine | null | undefined) {
  if (!summary && !(p.hasDisagreement && p.dissent)) return null
  return <div key="dis" className="fc-sb-callout" data-tone="warn" data-kind="disagree" data-quote={showQuote || summary ? undefined : 'above'} data-summary={summary ? 'true' : undefined} role="note">
    <Icon key="i" name="split" />
    <span key="b" className="fc-sb-callout-body" title={full || undefined}>
      <span key="k" className="fc-sb-kind">{calloutKindLabel('disagree')}</span>
      {summary ? <SummaryText key="s" headline={summary.headline} detail={summary.detail} /> : dissentText(p, showQuote)}
    </span>
  </div>
}

/** The unit's own PR, linked once from the flat inline footer. */
export interface UnitPrRef {
  url: string
  number: number
}

interface InlineFootProps {
  ctx: PluginContext
  panel: StripPanel
  summary: AttentionLine | null | undefined
  /** The deterministic `N of M lanes` footer line. */
  plain: string
  label: string
  unitPr: UnitPrRef | null | undefined
  action: ActionState<unknown>
  onRun: () => unknown
}

// Every lane card already renders above: a flat hairline footer (summary, Re-check, one `#N ↗` PR link)
// replaces the vendor chips and the nested strip. No raw vp_* IDs reach visible text.
// A ready plain-English panel summary sits above the footer row (the lane cards keep their raw reasons).
function InlinePanelFoot({ ctx, panel: p, label, summary, plain, unitPr, action, onRun }: InlineFootProps) {
  return <div className="fc-sb-panel-foot" role="group" data-panel={p.id} data-consensus={p.consensus} data-disagree={String(!!p.hasDisagreement)} data-inline="true" aria-label={label}>
    {summary ? panelDissentCallout(p, panelDissentTitle(p), true, summary) : null}
    <div key="row" className="fc-sb-panel-foot-row">
      <span key="l" className="fc-sb-panel-foot-l" data-tone={p.hasDisagreement ? 'warn' : PANEL_TONE[p.consensus]}>
        <Icon key="i" name={p.hasDisagreement ? 'split' : 'panel'} size={11} />
        <span key="s" className="fc-sb-panel-foot-sum">{plain}</span>
      </span>
      <span key="a" className="fc-sb-panel-foot-acts">
        {ctx ? <ReevalButton key="re" label="verification panel" state={action} onRun={onRun} /> : null}
        {unitPr ? <PrLink key="pr" ctx={ctx} pr={{ url: unitPr.url }} className="fc-sb-pr" title={`Open PR #${unitPr.number}`}>{`#${unitPr.number}`}<Icon key="ext" name="ext" size={10} /></PrLink> : null}
      </span>
    </div>
    {ctx ? <ReevalMessage key="msg" state={action} onRun={onRun} what="panel" /> : null}
  </div>
}

export interface PanelStripProps {
  ctx: PluginContext
  panel: StripPanel
  workstream: string
  showQuote?: boolean
  inline?: boolean
  unitPr?: UnitPrRef | null
  /** Ready plain-English panel disagreement summary (`panel_summaries[panel.id]`). */
  summary?: AttentionLine | null
}

export function PanelStrip({ ctx, panel: p, workstream, showQuote = true, inline = false, unitPr = null, summary: served }: PanelStripProps) {
  const summary = currentPanelSummary(p, served)
  const queryClient = useQueryClient()
  const [action, run] = useAction()
  const reeval = () => run(async () => {
    const body: Record<string, string> = { panel_id: p.id }
    if (typeof workstream === 'string' && WORKSTREAM_SLUG_RE.test(workstream)) body.workstream = workstream
    const res = await ctx.rest<unknown>('/panels/evaluate', { method: 'POST', body })
    invalidateKeys(queryClient, [['factonio', 'cards'], ['factonio', 'trail']])
    return res
  })
  const mixed = mixedPhases(p.lanes)
  const total = Math.max(p.lanes.length, p.expectedLaneCount || 0)
  const label = panelStripLabel(p, total)
  if (inline) return <InlinePanelFoot ctx={ctx} panel={p} label={label} summary={summary} plain={panelSummary(p, total)} unitPr={unitPr} action={action} onRun={reeval} />
  const full = panelDissentTitle(p)
  return <DiagStrip className="fc-sb-panel fc-sb-strip" label={label} data={{ 'data-panel': p.id, 'data-consensus': p.consensus, 'data-disagree': String(!!p.hasDisagreement) }} tone={p.consensus === 'reject' || p.hasDisagreement ? 'reject' : undefined} compact={isCompactPanel(p)} bodyId={`fc-sb-vp-${domSafe(p.id)}`} kind={<span key="k" className="fc-sb-strip-k" title="Multi-vendor verification panel">
      <Icon key="i" name="panel" size={11} />
      {'Panel'}
    </span>} summary={panelSummary(p, total)} tag={<span key="t" className="fc-sb-tag" data-tone={PANEL_TONE[p.consensus]} data-consensus={p.consensus}>
      {verdictLabel(p.consensus)}
    </span>}>
    <div key="v" className="fc-sb-vendors" aria-label="Panel lanes">
      {p.lanes.map((l) => <VendorChip key={l.cardId} lane={l} mixed={mixed} />)}
    </div>
    {panelMissingCallout(p)}
    {panelDissentCallout(p, full, showQuote, summary)}
    {stripActs(ctx ? <ReevalButton key="re" label="verification panel" state={action} onRun={reeval} /> : null)}
    {ctx ? <ReevalMessage key="msg" state={action} onRun={reeval} what="panel" /> : null}
  </DiagStrip>
}
