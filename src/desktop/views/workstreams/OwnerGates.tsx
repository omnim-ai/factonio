// The owner's Plan, Promise and Merge-only decisions in the Inspector: one card per waiting inbox item with that item's
// own served actions, above the action block, so each stays decidable beside any other need (a Design approval, a reply).
import type { PluginContext } from '@hermes/plugin-sdk'
import { actionId, isOwnerGate } from '../../api/actions'
import type { ActionV2, InboxItemV2 } from '../../types/api.generated'
import type { Keep } from '../../components/Disclosure'
import { InterventionCard } from '../inbox/InterventionCard'
import { Actions } from './StagePanels'
import { hasFollowUp } from '../../api/lanes'

export const isGateItem = (item: InboxItemV2): boolean => (item.needs_you && item.actions.some(isOwnerGate)) || hasFollowUp(item)

/** The cards of `items` (`isGateItem`), then the served gate `actions` no item offers (the inbox is not read yet). */
export function OwnerGates({ ctx, items, actions, keep }: { keep?: Keep; ctx: PluginContext; items: readonly InboxItemV2[]; actions: readonly ActionV2[] }) {
  const offered = new Set(items.flatMap(i => i.actions.map(actionId)))
  const rest = actions.filter(a => isOwnerGate(a) && !offered.has(actionId(a)))
  return <>
    {items.map(item => <div key={item.id} className="fc2-insp-act" data-id={item.id} data-lane={item.lane} data-gate={item.kind} role="region" aria-label={`Owner decision: ${item.title}`}>
      <InterventionCard ctx={ctx} item={item} variant="insp" keep={keep} />
    </div>)}
    {rest.length === 0 ? null : <div key="rest" className="fc2-insp-act" data-lane="needs_you" role="region" aria-label="Owner decision"><Actions ctx={ctx} actions={rest} /></div>}
  </>
}
