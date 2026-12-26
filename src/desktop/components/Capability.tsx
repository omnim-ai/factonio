import type { ReactNode } from 'react'
import { missingCapabilities } from '../api/v2'
import type { StatusResponse } from '../types/api.generated'
import { ScreenState } from './ScreenState'
import type { ScreenQuery } from './ScreenState'

/** "<surface> needs a newer Factonio backend": shown instead of a surface whose `/v2` capability is missing. */
export function CapabilityNotice({ surface, missing }: { surface: string; missing: readonly string[] }) {
  return <div className="fc2-state" data-state="unsupported" role="status" data-missing={missing.join(' ')}>
    <p key="t" className="fc2-state-msg">{`${surface} needs a newer Factonio backend.`}</p>
    <p key="h" className="fc2-help">{'Update Factonio, then reload Hermes. Nothing is shown until then.'}</p>
  </div>
}

/**
 * Renders `children` only when the loaded `GET /status` advertises every `requires` capability; otherwise the
 * per-surface notice (no v1 fallback, no route probing). Status loading / failure render as ScreenState.
 */
export function CapabilityGate({ status, requires, surface, onRetry, children }: {
  status: ScreenQuery<StatusResponse>; requires: readonly string[]; surface: string; onRetry?: () => void; children: () => ReactNode
}) {
  return <ScreenState query={status} onRetry={onRetry}>
    {data => {
      const missing = missingCapabilities(data, requires)
      return missing.length > 0 ? <CapabilityNotice surface={surface} missing={missing} /> : children()
    }}
  </ScreenState>
}
