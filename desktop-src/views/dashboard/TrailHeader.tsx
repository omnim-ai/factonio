import type { RefObject } from 'react'
import { Icon } from '../../components/Icons'
import type { TrailAuditView } from './TrailAuditBanner'

export function TrailHeader({ headingRef, hasData, loading, audit, total, onLog }: { headingRef: RefObject<HTMLHeadingElement | null>; hasData: boolean; loading: boolean; audit: TrailAuditView; total: number; onLog: () => void }) {
  return <div className="fc-sec-head">
    <div className="fc-trail-head-l">
      <h2 id="fc-trail-h" ref={headingRef}>{'Decision Trail'}</h2>
      <p className="fc-sec-sub">
        {'Append-only decision ledger. Key Decisions hides routine gate ticks; All folds consecutive runs.'}
      </p>
    </div>
    <div className="fc-dh-status">
      {hasData && audit.available && audit.clean
            ? <span key="clean" className="fc-chip" data-tone="ok" data-field="audit-clean" title="Decision Trail audit: 0 findings">
              <Icon name="shieldOk" size={12} />
              {'Audit clean'}
            </span>
            : null}
      <span key="n" className="fc-chip" data-field="total">
        <b className="fc-mono">{hasData ? String(total) : '–'}</b>
        {' decisions'}
      </span>
      <button key="log" type="button" className="fc-btn fc-btn--primary" data-action="log-decision" disabled={loading} onClick={onLog}>
        <Icon name="plus" size={12} />
        {'Log decision'}
      </button>
    </div>
  </div>
}
