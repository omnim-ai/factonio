import type { PageTabSpec } from './tabSpec'

// Unit 3 (`v2-inbox-workstreams-inspector`) ships the Inbox here; hidden until then.
export function InboxTab(): null {
  return null
}

export const INBOX_TAB: PageTabSpec = { id: 'inbox', label: 'Inbox', shipped: false, Panel: InboxTab }
