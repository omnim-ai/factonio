import { Icon } from './Icons'

function staleAge(dataUpdatedAt: number) {
  const updated = Number(dataUpdatedAt) || 0
  const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
  if (mins == null) return 'earlier'
  return mins < 1 ? 'just now' : `${mins} min ago`
}

export interface RefreshAlertProps {
  /** What failed to refresh (`snapshots`, `KPIs`). */
  what: string
  /** The endpoint named when nothing is cached (`history`, `metrics`). */
  endpoint: string
  /** The Retry button's `data-action`. */
  action: string
  /** The alert's `data-alert`, if any. */
  alert?: string
  status: number | null
  hasData: boolean
  dataUpdatedAt: number
  onRetry: () => unknown
}

// A failed poll: nothing cached reads as unavailable; cached data stays visible beneath this stale notice.
export function refreshAlert({ what, endpoint, action, alert, status, hasData, dataUpdatedAt, onRetry }: RefreshAlertProps) {
  return <div key={alert || action} className="fc-alert fc-trail-alert" role="alert" data-alert={alert} data-stale={alert && hasData ? 'true' : undefined}>
    <Icon name="attention" />
    <div className="fc-trail-alert-body">
      <b>{status ? `Couldn’t refresh ${what} (HTTP ${status}).` : `Couldn’t refresh ${what}.`}</b>
      {hasData ? ` Showing data from ${staleAge(dataUpdatedAt)}.` : ` The ${endpoint} endpoint could not be loaded.`}
    </div>
    <button type="button" className="fc-btn" data-action={action} onClick={() => { onRetry() }}>
      <Icon name="retry" />
      {'Retry'}
    </button>
  </div>
}
