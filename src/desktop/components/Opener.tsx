import { actionId } from '../api/actions'
import { ErrorLine, ProgressLine, btn, density } from './actionParts'
import type { FocusRef, Shared } from './actionParts'
import { marked } from './Marked'

/** The closed button of a form: any copy shows what is outstanding on its decision (and then opens nothing)
 * and why its last post failed; what the form itself found missing stays in the form. */
export function Opener({ p, busy, own, progress, failed, inputRef, onOpen }: { p: Shared; busy: boolean; own: boolean; progress: string | null; failed: string | null; inputRef: FocusRef; onOpen: () => void }) {
  return <div ref={p.rootRef} className="fc2-act" data-kind={p.action.kind} data-offer={actionId(p.action)} data-state="closed" data-confirmation={p.action.confirmation} data-density={density(p.compact)}>
    <button key="b" ref={inputRef} type="button" className={btn(p.compact)} data-action="open-confirm" aria-label={p.name} aria-expanded="false" aria-disabled={busy ? 'true' : undefined} aria-busy={own ? 'true' : undefined}
      onClick={() => { if (!busy) onOpen() }}>{marked(p.action.label)}</button>
    <ProgressLine key="p" text={progress} />
    <ErrorLine key="e" error={failed} />
  </div>
}
