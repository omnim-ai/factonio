// One move of the page that waits for its content: Back or Forward to a visit, a link to a section, the row after `Load more`.
// It is tried again as content arrives, until it is done or the owner scrolls, types, clicks or moves focus: from then on
// nothing that arrives moves focus or scroll.
import { spendGo } from '../../api/host'

export const active = (): Element | null => globalThis.document?.activeElement ?? null

const ACTS = ['wheel', 'pointerdown', 'click', 'keydown', 'input', 'focusin'] as const
/** Keys that do nothing by themselves; where Tab leads is told by the focus. */
const QUIET_KEYS: ReadonlySet<string> = new Set(['Tab', 'Shift', 'Control', 'Alt', 'Meta'])

const retryAt = (target: EventTarget | null): HTMLElement | null => (target as Element | null)?.closest?.<HTMLElement>('[data-action="retry-read"]') ?? null
/** Pressing a button, and what a press is made of: focus reaching it, the primary pointer button, Enter or Space. */
const isPress = ({ type, key, button }: Partial<KeyboardEvent & PointerEvent>): boolean =>
  type === 'click' || type === 'focusin' || (type === 'pointerdown' && button === 0) || (type === 'keydown' && (key === 'Enter' || key === ' '))

export class Pending {
  /** What the owner did meanwhile. After moving focus alone, `Retry` goes on: the keyboard reaches it no other way. */
  private act: 'none' | 'moved' | 'acted' = 'none'
  private isOver = false
  private isMoving = false
  private held = active()
  private readonly at = new Map<HTMLElement, readonly [number, number]>()
  private readonly observer: MutationObserver | null

  /** `step` moves the page as far as it can (`isOurs`: it still may) and says whether that was all; `aim`: the request a
   * section takes focus for by itself; `awaits`: whether a `Retry` is of a read this waits for. */
  constructor(private readonly panes: readonly HTMLElement[], private readonly aim: object | null, private readonly step: (isOurs: boolean) => boolean, private readonly awaits: (retry: HTMLElement) => boolean) {
    this.observer = typeof MutationObserver === 'function' ? new MutationObserver(() => { this.run() }) : null
    for (const pane of panes) this.observer?.observe(pane, { childList: true, subtree: true })
    for (const act of ACTS) globalThis.document?.addEventListener?.(act, this.on, { capture: true, passive: true })
    this.mark()
  }

  get isGiven(): boolean { return this.act !== 'none' }

  run(): void {
    if (this.isOver) return
    this.isMoving = true
    const isDone = this.step(!this.isGiven)
    this.isMoving = false
    this.mark()
    if (isDone) this.stop()
  }

  stop(): void {
    this.isOver = true
    this.observer?.disconnect()
    for (const act of ACTS) globalThis.document?.removeEventListener?.(act, this.on, { capture: true })
    this.anchor('')
  }

  /** `pane` scrolled: by the owner when its content is the same and this did not put it there. True: where it is now is its own. */
  scrolled(pane: HTMLElement): boolean {
    const [top, height] = this.at.get(pane) ?? []
    if (!this.isOver && pane.scrollTop !== top && pane.scrollHeight === height) this.give('acted')
    return this.isOver || this.isGiven
  }

  private mark(): void {
    this.held = active()
    if (this.isOver || this.isGiven) return
    this.anchor('none')
    for (const pane of this.panes) this.at.set(pane, [pane.scrollTop, pane.scrollHeight])
  }

  /** The browser's own correction as content arrives would be taken for the owner's scroll. */
  private anchor(value: string): void {
    for (const pane of this.panes) pane.style?.setProperty?.('overflow-anchor', value)
  }

  private give(act: 'moved' | 'acted'): void {
    if (this.act !== 'acted') this.act = act
    if (this.aim !== null) spendGo(this.aim)
    this.anchor('')
  }

  private toFocus(target: Element): void {
    if (this.aim !== null && target.matches('[data-section]')) this.mark() // The section a link named took focus as it appeared.
    else this.give('moved')
  }

  private readonly on = (e: Event): void => {
    if (this.isMoving) return
    const retry = retryAt(e.target)
    if (retry !== null && isPress(e) && this.awaits(retry)) {
      if (e.type === 'click' && this.act === 'moved') this.act = 'none'
      this.mark()
    } else if (e.type !== 'focusin') {
      if (!QUIET_KEYS.has((e as KeyboardEvent).key)) this.give('acted')
    } else if (e.target !== this.held) this.toFocus(e.target as Element)
  }
}
