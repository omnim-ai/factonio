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

export function YourTurnCard({ attrs, sessionId }: YourTurnCardProps) {
  const [done, setDone] = useState(false)
  const { step, where, cmd } = yourTurnFields(attrs)

  const copyCmd = () => {
    if (!cmd) return
    navigator.clipboard.writeText(cmd).then(
      () => host.notify({ kind: 'info', message: 'Copied command' }),
      () => host.notify({ kind: 'error', message: 'Failed to copy command' })
    )
  }

  const markDone = () => {
    setDone(true)
    const msg = `Done: ${step}.`
    if (sessionId !== undefined) host.composer.submit(sessionId, msg)
    else host.composer.submit(null, msg)
  }

  return <div className="fc-step">
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px' }}>
      <strong>{step}</strong>
      {where ? <span className="fc-badge">{where}</span> : null}
    </div>
    {cmd ? <pre className="fc-step-cmd">{cmd}</pre> : null}
    <div className="fc-step-actions">
      {cmd ? <button type="button" className="fc-btn" onClick={copyCmd}>{'Copy'}</button> : null}
      <button type="button" className="fc-btn" disabled={done} onClick={markDone}>{done ? 'Done' : 'Mark Done'}</button>
    </div>
  </div>
}
