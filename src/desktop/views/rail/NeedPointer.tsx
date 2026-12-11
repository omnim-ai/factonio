// One line under a rail block whose served need item already sits in the pinned `Needs you` stack: a pointer to that
// item instead of a second action control (one hold control per screen). `Jump to action` reveals the stack item in
// place (`revealItem`: unfold, scroll, focus its first action); nothing navigates.
import type { PluginContext } from '@hermes/plugin-sdk'
import { revealItem } from '../../api/host'
import type { RailScope } from '../../api/host'
import { Glyph } from '../../components/Glyph'
import type { InboxItemV2 } from '../../types/api.generated'

export function NeedPointer({ ctx, item, scope }: { ctx: PluginContext; item: InboxItemV2; scope: RailScope }) {
  const label = item.actions[0]?.label ?? item.title
  return <p className="fc2-u-pointer" data-id={item.id}>
    <span key="g" className="fc2-tone" data-tone="warn"><Glyph kind="dia" /></span>
    <span key="t">{'In Needs you above'}</span>
    <span key="s" aria-hidden="true">{'\u00b7'}</span>
    <button key="j" type="button" className="fc2-link" data-action="jump-to-need" aria-label={`Jump to ${label} in Needs you`}
      onClick={() => { revealItem(ctx, item.id, scope) }}>{'Jump to action'}</button>
  </p>
}
