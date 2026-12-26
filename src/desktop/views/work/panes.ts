// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had.
import { useEffect, useRef } from '../../api/runtime'

const active = (): Element | null => globalThis.document?.activeElement ?? null
const holds = (el: HTMLElement | null): boolean => typeof el?.contains === 'function' && el.contains(active())
const isShown = (el: HTMLElement | null): boolean => typeof el?.getClientRects === 'function' && el.getClientRects().length > 0

function focusOn(el: HTMLElement | null): void {
  try {
    el?.scrollIntoView?.({ block: 'nearest' })
    el?.focus?.({ preventScroll: true })
  } catch { /* focus is best-effort */ }
}

/** The DOM id of the list row `id`. */
export const rowDomId = (id: string): string => `fc2-wrow-${encodeURIComponent(id)}`
const rowOn = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(rowDomId(id)) ?? null)

/** `selected`: what the detail shows; `row`: the list row it belongs to; `picked`: the owner chose it. */
export function usePanes(selected: string | null, row: string | null, picked: boolean) {
  const listRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const fromRef = useRef<{ readonly opener: HTMLElement | null; readonly row: string | null } | null>(null)
  const topRef = useRef(0)
  const rowRef = useRef(row)
  useEffect(() => { rowRef.current = row }, [row])
  useEffect(() => {
    const [list, detail] = [listRef.current, detailRef.current]
    if (detail !== null) detail.scrollTop = 0
    if (!picked || selected === null) return
    const inList = holds(list)
    // Picked from the detail or a link, it still returns to the row that opened the first one.
    fromRef.current = { opener: inList ? active() as HTMLElement : fromRef.current?.opener ?? null, row: rowRef.current }
    if (!(inList && isShown(list))) focusOn(detail)
  }, [selected, picked])
  useEffect(() => {
    const [list, was] = [listRef.current, fromRef.current]
    if (picked || was === null) return
    fromRef.current = null
    if (list === null || (holds(list) && isShown(list))) return
    list.scrollTop = topRef.current
    focusOn(was.opener?.isConnected === true ? was.opener : rowOn(was.row) ?? list)
  }, [picked])
  const onScroll = () => { if (isShown(listRef.current)) topRef.current = listRef.current?.scrollTop ?? 0 }
  return { listRef, detailRef, onScroll }
}
