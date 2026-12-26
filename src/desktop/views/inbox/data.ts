// The global Inbox read (`GET /v2/inbox?scope=global`) shared by the Inbox tab, its need-you badge and the
// Inspector's action bar: one query key, so every reader sees the same snapshot.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useCapabilityQuery, useKept } from '../../api/live'
import { v2Key } from '../../api/v2'
import { readInbox } from '../../api/workerAnswer'
import type { InboxResponse } from '../../types/api.generated'

export const INBOX_KEY = v2Key('inbox', 'global')

/** `GET /status` plus the global inbox, fetched only when `v2_inbox` is advertised; a failed or loading refresh keeps
 * the last good list (with its error). */
export function useGlobalInbox(ctx: PluginContext) {
  const { status, enabled, query, paused } = useCapabilityQuery<InboxResponse>(ctx, 'v2_inbox', { queryKey: INBOX_KEY, queryFn: () => readInbox(ctx, { scope: 'global' }) })
  return { status, inbox: useKept(query), paused, enabled }
}
