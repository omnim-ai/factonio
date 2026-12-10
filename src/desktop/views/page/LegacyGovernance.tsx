// The v1 page-level governance row (audit findings + cross-model warning) above the not-yet-replaced v1
// sections, unchanged until the cutover Unit removes it.
import type { PluginContext } from '@hermes/plugin-sdk'
import { host, useMemo, useQuery } from '../../api/runtime'
import { GovRow } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { AUDIT_KIND_LABEL, PLUGIN_SETTINGS_ROUTE } from '../../pure/constants'
import { plural } from '../../pure/formatters'
import { summarizeTrailAudit } from '../../pure/trail'
import type { TrailAuditPayload } from '../../types/domain'
import { useLegacyModels } from './legacyQueries'

type TrailAuditSummary = ReturnType<typeof summarizeTrailAudit>

/** The unscoped audit (same key as the unscoped Ledger audit query, no timer) and the `/models` warning. */
export function useLegacyGovernance(ctx: PluginContext) {
  const modelsQ = useLegacyModels(ctx)
  const auditQ = useQuery({
    queryKey: ['factonio', 'trail', 'audit', 'all'],
    queryFn: () => ctx.rest<TrailAuditPayload>('/trail/audit'),
    staleTime: 30000,
    retry: false
  })
  const auditData = auditQ?.data
  const auditErr = !!auditQ?.isError
  const audit = useMemo(() => summarizeTrailAudit(auditData, auditErr), [auditData, auditErr])
  const findings = audit.available && !audit.clean ? audit.findings.length : 0
  return { audit, findings, warning: modelsQ.data?.cross_model_warning }
}

// Above-the-fold amber rows for confirmed audit findings and cross-model routing warnings.
// `hideAudit` drops the audit row where the unscoped Ledger audit banner already shows the same
// global findings; a `?workstream=`-scoped Ledger keeps it as the way into the global audit.
export function GovernanceAlertBar({ audit, warning, hideAudit, onInspect }: { audit: TrailAuditSummary; warning: string | null | undefined; hideAudit: boolean; onInspect: () => void }) {
  const findings = !hideAudit && audit?.available && !audit.clean ? audit.findings.length : 0
  if (!findings && !warning) return null
  return <div className="fc-gov" aria-label="Governance alerts" role="region">
    {findings
        ? <GovRow key="audit" kind="audit" title={plural(findings, 'audit finding', 'audit findings')} chips={audit.counts.map(([k, n]) => <span key={k} className="fc-gov-chip" data-kind={k} data-tone={k === 'gate_loosening' ? 'bad' : 'warn'}>{`${AUDIT_KIND_LABEL[k]} ${n}`}</span>)} action={<button type="button" className="fc-btn fc-btn--s" data-action="inspect-audit" onClick={onInspect}>
              {'Inspect in Ledger'}
              <Icon key="i" name="chev" size={10} />
            </button>} />
        : null}
    {warning
        ? <GovRow key="model" kind="model" title="Same vendor" message={String(warning)} action={<button type="button" className="fc-btn fc-btn--s" data-action="open-settings" onClick={() => host.navigate(PLUGIN_SETTINGS_ROUTE)}>
              {'Factonio settings'}
              <Icon key="i" name="ext" size={10} />
            </button>} />
        : null}
  </div>
}
