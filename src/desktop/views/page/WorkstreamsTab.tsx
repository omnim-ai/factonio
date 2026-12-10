import type { PageTabSpec } from './tabSpec'

// Unit 3 (`v2-inbox-workstreams-inspector`) ships Workstreams and the Unit Inspector here; hidden until then.
export function WorkstreamsTab(): null {
  return null
}

export const WORKSTREAMS_TAB: PageTabSpec = { id: 'workstreams', label: 'Workstreams', shipped: false, Panel: WorkstreamsTab }
