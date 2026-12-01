import { Icon } from '../../components/Icons'
import { InlineSpans } from '../../components/InlineCode'
import { AUDIT_KIND_LABEL } from '../../pure/constants'
import { inlineTextSpans } from '../../pure/labels'
import type { summarizeTrailAudit } from '../../pure/trail'

/** GET /trail/audit view model (`summarizeTrailAudit`). */
export type TrailAuditView = ReturnType<typeof summarizeTrailAudit>
export type TrailAuditFindingView = TrailAuditView['findings'][number]

// Attention banner for GET /trail/audit findings; each "Show decision ›" deep-jumps to its row.
export function TrailAuditBanner({ audit, hasData, open, onToggle, onShow }: { audit: TrailAuditView; hasData: boolean; open: boolean; onToggle: () => void; onShow: (id: string) => unknown }) {
  if (!hasData || !audit.available || audit.clean) return null
  return <div className="fc-dh-audit" role="region" aria-label="Decision Trail audit findings">
    <button key="h" type="button" className="fc-dh-audit-head" data-action="toggle-audit" aria-expanded={`${open}`} aria-controls="fc-dh-audit-list" onClick={onToggle}>
      <Icon key="i" name="attention" size={13} />
      <b key="t">{`Audit findings · ${audit.findings.length}`}</b>
      <span key="c" className="fc-dh-audit-cats">
        {audit.counts.map(([k, n]) => <span key={k} className="fc-chip" data-tone={k === 'gate_loosening' ? 'bad' : 'warn'} data-kind={k}>
              {`${AUDIT_KIND_LABEL[k]} ${n}`}
            </span>)}
      </span>
      <span key="m" className="fc-m-note">
        {audit.inspected != null ? `${audit.inspected.toLocaleString('en-US')} inspected` : ''}
      </span>
      <Icon key="chev" name="chev" size={12} className="fc-dh-audit-chev" />
    </button>
    {open
        ? <ul key="l" className="fc-dh-audit-list" id="fc-dh-audit-list">
          {audit.findings.map((f: TrailAuditFindingView, i: number) => <li key={`${f.decisionId}:${f.kind}:${i}`} className="fc-dh-audit-item" data-id={f.decisionId}>
              <span className="fc-chip" data-tone={f.severity === 'high' ? 'bad' : 'warn'}>{f.severity}</span>
              <div><p><InlineSpans spans={inlineTextSpans(f.message)} /></p><small>{`${f.label} · `}<code>{f.decisionId}</code></small></div>
              <button type="button" className="fc-btn fc-btn--s" data-action="show-decision" data-id={f.decisionId} onClick={() => onShow(f.decisionId)}>
                {'Show decision'}
                <Icon key="c" name="chev" size={10} />
              </button>
            </li>)}
        </ul>
        : null}
  </div>
}
