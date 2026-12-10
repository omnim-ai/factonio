// The Ledger composer's state, one per `register(ctx)` so it outlives the Ledger tab panel: leaving the tab
// mid-post and coming back keeps the single-flight lock, the open composer, its kept drafts, errors and keys.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import { newIdempotencyKey } from '../../api/actions'
import { V2_KEY, parseV2Error, postTrailDecision } from '../../api/v2'
import type { LedgerItem, TrailDecisionResponseV2 } from '../../types/api.generated'
import { draftKey, isDirty } from './draft'
import type { ComposerMode, Draft, PostAttempt } from './draft'

export interface OpenComposer {
  /** Bumped on every open: a closed composer's late callbacks never touch a newer one. */
  readonly token: number
  readonly mode: ComposerMode
  readonly target: LedgerItem | null
  /** The `?workstream=` scope when it opened: a header draft posts there even after the list filter moves. */
  readonly scope: string
  readonly key: string
  readonly restored: boolean
}

const NO_DECISION = 'Factonio answered without the recorded decision; refresh the Ledger to check it.'

export class LedgerComposerStore {
  private readonly listeners = new Set<() => void>()
  private readonly drafts = new Map<string, Draft>()
  /** Kept with its draft: a retry of the unchanged body reuses the key of an ambiguous post. */
  private readonly attempts = new Map<string, PostAttempt>()
  private readonly errors = new Map<string, string>()
  private tokens = 0
  /** Bumped on every change, so a subscriber can tell it missed one. */
  version = 0
  /** A post is in flight: no composer opens or posts until it settles. */
  pending = false
  current: OpenComposer | null = null

  constructor(private readonly ctx: Pick<PluginContext, 'rest'>) {}

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }

  private emit(): void {
    this.version += 1
    for (const listener of [...this.listeners]) listener()
  }

  private forget(key: string): void {
    this.drafts.delete(key)
    this.attempts.delete(key)
    this.errors.delete(key)
  }

  private live(token: number): OpenComposer | null {
    return this.current?.token === token ? this.current : null
  }

  draft(key: string): Draft | undefined {
    return this.drafts.get(key)
  }

  error(key: string): string | null {
    return this.errors.get(key) ?? null
  }

  /** Open a composer from the header or a row (`target`), restoring its kept draft; refused while a post is in flight. */
  open(mode: ComposerMode, target: LedgerItem | null, scope: string, base: Draft): void {
    if (this.pending) return
    const key = draftKey(mode, target, scope)
    const kept = this.drafts.get(key)
    const restored = kept !== undefined && isDirty(kept, base)
    if (!restored) this.drafts.delete(key)
    this.errors.delete(key)
    this.tokens += 1
    this.current = { token: this.tokens, mode, target, scope, key, restored }
    this.emit()
  }

  keep(token: number, draft: Draft): void {
    const c = this.live(token)
    if (c !== null) this.drafts.set(c.key, draft)
  }

  /** Close; `keep` false drops the kept draft and its key. Refused while a post is in flight. */
  close(token: number, keep: boolean): void {
    const c = this.live(token)
    if (c === null || this.pending) return
    if (!keep) this.forget(c.key)
    this.current = null
    this.emit()
  }

  /** The idempotent single-flight post: one key per unchanged body (a retry), rotated on any edit. */
  async post(token: number, body: Record<string, unknown>, client: Pick<QueryClient, 'invalidateQueries'>): Promise<LedgerItem | null> {
    const c = this.live(token)
    if (c === null || this.pending) return null
    this.pending = true
    const sig = JSON.stringify(body)
    const prev = this.attempts.get(c.key)
    const key = prev?.sig === sig ? prev.key : newIdempotencyKey()
    this.attempts.set(c.key, { sig, key })
    this.errors.delete(c.key)
    this.emit()
    try {
      const res: Partial<TrailDecisionResponseV2> | null = await postTrailDecision(this.ctx, { ...body, idempotency_key: key })
      client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
      if (typeof res?.decision?.id !== 'string') {
        this.errors.set(c.key, NO_DECISION)
        return null
      }
      this.forget(c.key)
      if (this.current === c) this.current = null
      return res.decision
    } catch (err) {
      this.errors.set(c.key, parseV2Error(err).message)
      return null
    } finally {
      this.pending = false
      this.emit()
    }
  }
}

const stores = new WeakMap<object, LedgerComposerStore>()

/** The one composer store of this `register(ctx)`. */
export function ledgerComposerFor(ctx: Pick<PluginContext, 'rest'>): LedgerComposerStore {
  let store = stores.get(ctx)
  if (store === undefined) {
    store = new LedgerComposerStore(ctx)
    stores.set(ctx, store)
  }
  return store
}
