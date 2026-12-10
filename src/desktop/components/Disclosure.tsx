import type { ReactNode } from 'react'
import { useState } from '../api/runtime'

export const CHEVRON = <svg className="fc2-chev" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m6 3.5 4.5 4.5L6 12.5" /></svg>

/** A button that shows or hides `children` (rendered only while open); `id` names the controlled region. */
export function Disclosure({ id, summary, defaultOpen = false, children }: { id: string; summary: ReactNode; defaultOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen)
  return <div className="fc2-disc" data-open={open ? 'true' : 'false'}>
    <button key="b" type="button" className="fc2-disc-btn" aria-expanded={open ? 'true' : 'false'} aria-controls={id} onClick={() => setOpen(o => !o)}>
      {CHEVRON}
      {summary}
    </button>
    <div key="c" id={id} className="fc2-disc-body" hidden={!open}>{open ? children : null}</div>
  </div>
}
