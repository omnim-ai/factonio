import { markStepDone } from '../../api/host'
import type { MarkStepDoneResult } from '../../api/host'
import { host, useState } from '../../api/runtime'

/** `::your-turn{do="…" where="…" cmd="…"}` directive attributes, as parsed by the transcript. */
export type YourTurnAttrs = Readonly<Record<string, string | undefined>>

/** Props the host passes to a TRANSCRIPT_DIRECTIVE_AREA renderer. */
export interface YourTurnCardProps {
  attrs?: YourTurnAttrs | null
  sessionId?: string | null
}

function yourTurnFields(attrs: YourTurnAttrs | null | undefined) {
  return {
    step: attrs?.do || 'Complete manual step',
    where: attrs?.where || '',
    cmd: attrs?.cmd || ''
  }
}

type MarkState = 'pending' | Exclude<MarkStepDoneResult, 'failed'>

const MARK_DONE_LABEL: Readonly<Record<MarkState, string>> = { pending: 'Mark Done', composer: 'Prefilled', clipboard: 'Copied', submitted: 'Done' }

export function YourTurnCard({ attrs, sessionId }: YourTurnCardProps) {
  const [mark, setMark] = useState<MarkState | null>(null)
  const { step, where, cmd } = yourTurnFields(attrs)

  const copyCmd = () => {
    if (!cmd) return
    navigator.clipboard.writeText(cmd).then(
      () => host.notify({ kind: 'info', message: 'Copied command' }),
      () => host.notify({ kind: 'error', message: 'Failed to copy command' })
    )
  }

  const markDone = async () => {
    setMark('pending')
    const result = await markStepDone(`Done: ${step}.`, sessionId)
    setMark(result === 'failed' ? null : result)
  }

  return <div className="fc-step">
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px' }}>
      <strong>{step}</strong>
      {where ? <span className="fc-badge">{where}</span> : null}
    </div>
    {cmd ? <pre className="fc-step-cmd">{cmd}</pre> : null}
    <div className="fc-step-actions">
      {cmd ? <button type="button" className="fc-btn" onClick={copyCmd}>{'Copy'}</button> : null}
      <button type="button" className="fc-btn" data-action="mark-done" data-state={mark || 'idle'} disabled={mark !== null} onClick={markDone}>{mark ? MARK_DONE_LABEL[mark] : 'Mark Done'}</button>
    </div>
  </div>
}
