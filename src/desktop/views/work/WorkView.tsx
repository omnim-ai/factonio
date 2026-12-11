// The `Work` tab (`?tab=work`, aliases `inbox` and `workstreams`): the list (Needs you, Being handled, workstreams with
// status and repository filters) beside the selected gate (`item`) or the Inspector (`ws` [+ `unit`, `stage`]). From a
// 1100 px container the two sit side by side; below it the list shows alone until something is picked, then the detail
// alone with `Back to Work` (CSS, `data-picked`).
import type { PluginContext } from '@hermes/plugin-sdk'
import { useFocusWhen } from '../../api/host'
import { laneOf } from '../../api/lanes'
import { navigatePage, useRoute } from '../../api/routes'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import type { InboxItemV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { ItemActions, ItemDetail, LaneGlyph } from '../inbox/InboxItem'
import { GateList } from '../inbox/InboxView'
import { Inspector } from '../workstreams/Inspector'
import { useWorkstreamsRoute } from '../workstreams/route'
import type { Go, WsRoute } from '../workstreams/route'
import { WorkstreamsList } from '../workstreams/WorkstreamsList'

type Selection = { readonly item: string } | { readonly ws: string; readonly unit: string | null } | null

const BackToWork = ({ onBack }: { onBack: () => void }) =>
  <button type="button" className="fc2-link fc2-work-back" data-action="back-to-work" onClick={onBack}>{'Back to Work'}</button>

/**
 * A gate: title, served sentence, context, facts, its actions and the ways out. A blocker's first action is the
 * page's one filled button; a maintenance item says why nothing waits on it (served `lane_reason`) and keeps its
 * served actions as ordinary buttons; a being-handled item has none.
 */
function GateDetail({ ctx, item }: { ctx: PluginContext; item: InboxItemV2 }) {
  const lane = laneOf(item)
  return <article className="fc2-work-item" data-needs={item.needs_you ? 'true' : 'false'} data-lane={lane} data-id={item.id} data-kind={item.kind}>
    <header key="h">
      <h2 key="t" className="fc2-view-title">{item.title}</h2>
      <p key="s" className="fc2-sub">{item.sentence}</p>
      {lane === 'maintenance' && item.lane_reason ? <p key="r" className="fc2-lane-reason"><LaneGlyph key="g" item={item} /><span key="t">{item.lane_reason}</span></p> : null}
    </header>
    <ItemDetail key="d" ctx={ctx} item={item}>
      {lane === 'handled' ? null : <ItemActions ctx={ctx} item={item} rail={false} focus={undefined} emphasis={lane === 'needs_you'} />}
    </ItemDetail>
  </article>
}

function Calm({ title, help }: { title: string; help: string }) {
  return <div className="fc2-calm" data-empty="not-found" role="status">
    <h3 key="h" className="fc2-calm-title">{title}</h3>
    <p key="p" className="fc2-help">{help}</p>
  </div>
}

/**
 * The routed (or default) gate from the global inbox; a link to a gate that has since closed says so. `Back to Work`
 * sits outside the capability and load states, so a failing fetch never strands a narrow page on the detail.
 */
function SelectedGate({ ctx, id, onBack }: { ctx: PluginContext; id: string; onBack: () => void }) {
  const { status, inbox, paused } = useGlobalInbox(ctx)
  return [
    <BackToWork key="back" onBack={onBack} />,
    <CapabilityGate key="gate" status={status} requires={['v2_inbox']} surface="This gate">
      {() => <ScreenState query={inbox} paused={paused}>
        {data => {
          const item = data.items.find(i => i.id === id)
          // Keyed by gate: switching gates resets gate-local state (e.g. the `Reply in chat` notice).
          return item === undefined
            ? <Calm title="That gate is closed" help="It was handled since this link was made." />
            : <GateDetail key={item.id} ctx={ctx} item={item} />
        }}
      </ScreenState>}
    </CapabilityGate>,
  ]
}

function Detail({ ctx, sel, route, go, onBack }: { ctx: PluginContext; sel: Selection; route: WsRoute; go: Go; onBack: () => void }) {
  if (sel === null) return <Calm title="Nothing is selected" help="Pick a gate or a workstream on the left." />
  if ('item' in sel) return <SelectedGate ctx={ctx} id={sel.item} onBack={onBack} />
  return <Inspector ctx={ctx} ws={sel.ws} route={route} go={go} />
}

/** `item`, else `ws` [+ `unit`]; with neither, the first needs-you gate is the default detail (wide layouts only). */
function useSelection(ctx: PluginContext): { sel: Selection; picked: boolean } {
  const { item, ws, unit } = useRoute()
  const first = useGlobalInbox(ctx).inbox.data?.items.find(i => laneOf(i) === 'needs_you')?.id
  if (item !== null) return { sel: { item }, picked: true }
  if (ws !== null) return { sel: { ws, unit }, picked: true }
  return { sel: first === undefined ? null : { item: first }, picked: false }
}

export function WorkView({ ctx }: { ctx: PluginContext }) {
  const [route, go] = useWorkstreamsRoute()
  const { status } = useGlobalInbox(ctx)
  const { sel, picked } = useSelection(ctx)
  const filters = { status: route.status, repo: route.repo }
  const pick = (item: string) => navigatePage({ tab: 'work', ...filters, item })
  const back = () => navigatePage({ tab: 'work', ...filters })
  // A pick moves focus to the detail (on a narrow page the list it was made in is hidden).
  const detail = useFocusWhen<HTMLDivElement>(picked ? JSON.stringify(sel) : null)
  return <div className="fc2-work" data-picked={picked ? 'true' : 'false'}>
    <div key="list" className="fc2-work-list">
      <CapabilityGate key="gates" status={status} requires={['v2_inbox']} surface="Needs you">
        {() => <GateList ctx={ctx} current={sel !== null && 'item' in sel ? sel.item : null} onPick={pick} />}
      </CapabilityGate>
      <WorkstreamsList key="ws" ctx={ctx} route={route} go={go} current={sel !== null && 'ws' in sel ? sel : { ws: null, unit: null }} />
    </div>
    <div key="detail" ref={detail} className="fc2-work-detail" tabIndex={-1} role="region" aria-label="Selected work">
      <Detail ctx={ctx} sel={sel} route={route} go={go} onBack={back} />
    </div>
  </div>
}
