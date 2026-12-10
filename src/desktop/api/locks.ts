import { useEffect, useState } from './runtime'

/** In-flight mutations of one `register(ctx)` and one kind, keyed by target (workstream, repository slug): the
 *  lock outlives any row, drawer, editor or tab, so a remounted control shows the pending request and cannot
 *  post a second one until it settles. */
export class PendingLocks {
  private readonly pending = new Set<string>()
  private readonly listeners = new Set<() => void>()
  has(key: string): boolean { return this.pending.has(key) }
  /** Take the lock; false while a request for `key` is already in flight. */
  claim(key: string): boolean {
    if (this.pending.has(key)) return false
    this.pending.add(key)
    this.emit()
    return true
  }
  release(key: string): void {
    this.pending.delete(key)
    this.emit()
  }
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  private emit(): void {
    for (const listener of [...this.listeners]) listener()
  }
}

const registry = new WeakMap<object, Map<string, PendingLocks>>()

/** The locks of mutation `kind` for this plugin context, created on first use. */
export function pendingLocksFor(ctx: object, kind: string): PendingLocks {
  let kinds = registry.get(ctx)
  if (kinds === undefined) {
    kinds = new Map()
    registry.set(ctx, kinds)
  }
  let locks = kinds.get(kind)
  if (locks === undefined) {
    locks = new PendingLocks()
    kinds.set(kind, locks)
  }
  return locks
}

/** `pendingLocksFor`, re-rendering the caller whenever a lock of this kind is taken or released. */
export function usePendingLocks(ctx: object, kind: string): PendingLocks {
  const locks = pendingLocksFor(ctx, kind)
  const [, setVersion] = useState(0)
  useEffect(() => locks.subscribe(() => setVersion(v => v + 1)), [locks])
  return locks
}
