import { InboxCount, InboxView } from '../inbox/InboxView'
import type { PageTabSpec, TabProps } from './tabSpec'

/** The landing tab: every human-only gate, with the global need-you count on the tab. */
export function InboxTab({ ctx }: TabProps) {
  return <InboxView ctx={ctx} />
}

export const INBOX_TAB: PageTabSpec = { id: 'inbox', label: 'Inbox', shipped: true, Panel: InboxTab, Badge: InboxCount }
