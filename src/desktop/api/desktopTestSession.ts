// One mounted Desktop test review: its view and transitions. An answer counts only for the view that asked, while requests
// still reach the profile and connection it was asked of; everything else is dropped.
import type { PluginContext } from '@hermes/plugin-sdk'
import { expiresInMs, heldOutcome, isTestId, readTest, submitChoice } from './desktopTest'
import type { Choice, Outcome, Phase } from './desktopTest'
import { onRequestScope, requestScope } from './host'

/** The lookup (with an optional notice), or one test in one request scope: in flight, or the outcome of its last answer. */
export type View =
  | { readonly phase: 'entry'; readonly notice: string }
  | (Omit<Outcome, 'phase'> & { readonly phase: Phase | 'loading' | 'checking' | 'sending'; readonly id: string; readonly scope: string | null })
export type TestView = Exclude<View, { phase: 'entry' }>

export const ENTRY: View = { phase: 'entry', notice: '' }

export class DesktopTestSession {
  private view: View = ENTRY
  /** Bumped by every transition: an answer to an earlier one is obsolete. */
  private turn = 0
  private expiry: ReturnType<typeof setTimeout> | undefined
  private listener: (view: View) => void = () => undefined

  constructor(private readonly ctx: Pick<PluginContext, 'rest'>) {}

  /** Report every view to `listener` until the returned stop, which drops the review and
   * stops a click that has not sent its choice yet. */
  start(listener: (view: View) => void): () => void {
    this.listener = listener
    listener(this.view)
    const stop = onRequestScope(() => { this.inScope() })
    return () => {
      stop()
      this.listener = () => undefined
      this.show(ENTRY)
    }
  }

  private show(next: View): void {
    this.turn++
    this.view = next
    clearTimeout(this.expiry)
    if (next.phase === 'ready' && next.review !== null) {
      this.expiry = setTimeout(() => { this.show({ ...next, phase: 'expired' }) }, Math.max(0, expiresInMs(next.review)))
    }
    this.listener(next)
  }

  /** False, and back to the lookup, once requests reach another profile or connection than the shown test's. */
  private inScope(): boolean {
    if (this.view.phase === 'entry' || this.view.scope === requestScope()) return true
    this.show({ phase: 'entry', notice: 'Profile changed. Review a test in this profile.' })
    return false
  }

  /** Show `pending`, then the outcome of `ask`. `live` tells it whether this same view is still waiting, in scope. */
  private async follow(pending: TestView, ask: (live: () => boolean) => Promise<Outcome>): Promise<void> {
    this.show(pending)
    const asked = this.turn
    const live = () => asked === this.turn && this.inScope()
    const outcome = await ask(live)
    if (live()) this.show({ ...pending, ...outcome })
  }

  /** Read the test named by `raw` once. A host that does not say which profile a request reaches cannot be fenced. */
  review(raw: string): void {
    const id = raw.trim()
    const scope = requestScope()
    const base = { id, scope, review: null, attempt: null, reason: '' }
    if (scope === null || !isTestId(id)) this.show({ ...base, phase: 'unavailable' })
    else void this.follow({ ...base, phase: 'loading' }, () => readTest(this.ctx, scope, id, null, null))
  }

  /** Read the same test again; never reserves or submits. */
  check(): void {
    const at = this.view
    if (!this.inScope() || at.phase === 'entry' || at.scope === null) return
    const { scope, id, review, attempt } = at
    void this.follow({ ...at, phase: 'checking' }, () => readTest(this.ctx, scope, id, review, attempt))
  }

  /** Reserve the test and send `choice` on the shown terms, once: only from a ready, unexpired and unheld review. */
  choose(choice: Choice): void {
    const at = this.view
    if (!this.inScope() || at.phase !== 'ready' || at.review === null || at.scope === null) return
    const { scope, review } = at
    const held = heldOutcome(this.ctx, scope, review)
    if (expiresInMs(review) <= 0) this.show({ ...at, phase: 'expired' })
    else if (held !== null) this.show({ ...at, ...held })
    else void this.follow({ ...at, phase: 'sending', attempt: { choice, sent: false, refused: false } }, live => submitChoice(this.ctx, scope, review, choice, live))
  }

  changeId(): void {
    this.show(ENTRY)
  }
}
