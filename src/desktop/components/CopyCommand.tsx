import type { PluginContext } from '@hermes/plugin-sdk'
import { copyText } from '../api/host'

/** A monospace command with a Copy button (host clipboard door, navigator fallback). */
export function CopyCommand({ ctx, command, what = 'command' }: { ctx: PluginContext; command: string; what?: string }) {
  return <span className="fc2-cmd">
    <code key="c">{command}</code>
    <button key="b" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost" data-action="copy" aria-label={`Copy ${what}`} onClick={() => { void copyText(ctx, command, what) }}>
      {'Copy'}
    </button>
  </span>
}
