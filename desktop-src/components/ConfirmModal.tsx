import type { KeyboardEvent, MouseEvent, ReactNode, RefObject } from 'react'
import { useEffect, useRef } from '../api/runtime'
import { Icon } from './Icons'

/** Duck-typed focus target: the focus helpers feature-detect every member at runtime. */
interface Focusable {
  focus?: () => void
  disabled?: boolean
  value?: unknown
  setSelectionRange?: (start: number, end: number) => void
  tagName?: string
}

export type FocusRef = RefObject<Focusable | null>

export interface ConfirmModalProps {
  id: string
  title: ReactNode
  sub?: ReactNode
  size?: string
  busy?: boolean
  onClose: () => void
  initialFocusRef?: FocusRef | null
  lastRef?: FocusRef | readonly FocusRef[] | null
  children?: ReactNode
  foot?: ReactNode | ((close: () => void) => ReactNode)
}

function focusAndCaretToEnd(el: Focusable | null) {
  try {
    el?.focus?.()
    if (el && typeof el.value === 'string' && typeof el.setSelectionRange === 'function' && el.tagName !== 'SELECT') el.setSelectionRange(el.value.length, el.value.length)
  } catch { /* focus is best-effort */ }
}

function focusSafely(el: Focusable | null | undefined) {
  try { el?.focus?.() } catch { /* focus is best-effort */ }
}

const isDialogTab = (e: KeyboardEvent<HTMLDivElement>, dialog: HTMLDivElement | null) => e?.key === 'Tab' && !!e.target && e.target === dialog

// Shared modal shell: role=dialog + aria-modal, Escape and × close (blocked while busy), focus guards
// keep Tab / Shift+Tab inside (no DOM queries), focus restored to the trigger on close.
// lastRef may be one ref or a list (preferred first); guards skip disabled controls because native
// focus() is a no-op on them, and fall back to the dialog itself (tabIndex -1) when all are disabled.
export function ConfirmModal({ id, title, sub, size, busy, onClose, initialFocusRef, lastRef, children, foot }: ConfirmModalProps) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeBtnRef = useRef<HTMLButtonElement>(null)
  const trigger = useRef<Focusable | null | undefined>(undefined)
  if (trigger.current === undefined) trigger.current = globalThis.document?.activeElement || null
  const close = () => {
    if (busy) return
    onClose()
    focusSafely(trigger.current)
  }
  // Mount-only: every caller passes a stable useRef object, so listing it never re-runs the effect.
  useEffect(() => {
    focusAndCaretToEnd(initialFocusRef?.current || dialogRef.current)
  }, [initialFocusRef])
  useEffect(() => {
    // Disabling the focused control drops focus to <body>; keep it on the dialog while in flight.
    if (busy) focusSafely(dialogRef.current)
  }, [busy])
  const noRefs: (FocusRef | null | undefined)[] = []
  const lastRefs = noRefs.concat(lastRef || [])
  const focusEnabled = (refs: readonly (FocusRef | null | undefined)[]) => {
    focusSafely(refs.map(r => r?.current).find(c => c && !c.disabled) || dialogRef.current)
  }
  const focusLast = () => focusEnabled([...lastRefs, closeBtnRef])
  const focusFirst = () => focusEnabled([closeBtnRef, initialFocusRef, ...lastRefs])
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (isDialogTab(e, dialogRef.current)) {
      e.preventDefault?.()
      if (e.shiftKey) focusLast()
      else focusFirst()
      return
    }
    if (e?.key !== 'Escape') return
    e.preventDefault?.()
    e.stopPropagation?.()
    close()
  }
  const guard = (edge: 'start' | 'end') => <span key={`guard-${edge}`} tabIndex={0} aria-hidden="true" data-focus-guard={edge} className="fc-m-guard" onFocus={edge === 'start' ? focusLast : focusFirst} />
  return <div className="fc-m-scrim" onClick={(e: MouseEvent<HTMLDivElement>) => { if (e?.target === e?.currentTarget) close() }}>
    <div className="fc-m" data-size={size || undefined} data-modal={id} role="dialog" aria-modal="true" aria-labelledby={`${id}-t`} aria-busy={busy ? 'true' : undefined} tabIndex={-1} ref={dialogRef} onKeyDown={onKeyDown} onClick={(e: MouseEvent<HTMLDivElement>) => e?.stopPropagation?.()}>
      {guard('start')}
      <div key="h" className="fc-m-h">
        <div className="fc-m-ht"><h2 id={`${id}-t`}>{title}</h2>{sub ? <p>{sub}</p> : null}</div>
        <button type="button" className="fc-m-x" ref={closeBtnRef} data-action="close-modal" aria-label="Close dialog" disabled={busy} onClick={close}>
          <Icon name="x" size={14} />
        </button>
      </div>
      <div key="b" className="fc-m-b">{children}</div>
      {foot ? <div key="f" className="fc-m-f">{typeof foot === 'function' ? foot(close) : foot}</div> : null}
      {guard('end')}
    </div>
  </div>
}
