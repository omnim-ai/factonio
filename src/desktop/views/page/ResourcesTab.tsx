import { ResourceBoard } from '../resources/ResourceBoard'
import type { PageTabSpec } from './tabSpec'

/** `?tab=resources`: the host's shared resource pools now, read-only. */
export const RESOURCES_TAB: PageTabSpec = { id: 'resources', label: 'Resources', shipped: true, Panel: ResourceBoard }
