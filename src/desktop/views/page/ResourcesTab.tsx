import type { PluginContext } from '@hermes/plugin-sdk'
import { useKept } from '../../api/live'
import { useQuery } from '../../api/runtime'
import { getResources } from '../../api/v2'
import { RESOURCES_KEY, ResourcesBoard } from '../resources/ResourcesBoard'
import type { PageTabSpec, TabProps } from './tabSpec'

export function ResourcesTab({ ctx }: TabProps) {
  return <ResourcesBoard ctx={ctx} />
}

/** The owner's ``settings.resources_tab``: the tab stays hidden until the board says it is on, and stays (with its
 * last good reading, `useKept`) through a failed refresh, so an open tab keeps polling and recovers in place. An older
 * server without the route never had a good reading, so the tab never shows there. */
export function useResourcesTabShown(ctx: PluginContext): boolean {
  return useKept(useQuery({ queryKey: RESOURCES_KEY, queryFn: () => getResources(ctx) })).data?.tab === true
}

export const RESOURCES_TAB: PageTabSpec = { id: 'resources', label: 'Resources', shipped: true, Panel: ResourcesTab }
