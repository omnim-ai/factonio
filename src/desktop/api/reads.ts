// The `/v2` reads of one plugin context, in the order they started: what each query last answered, and which answers came
// from a request started after a given moment. A write is confirmed by such a read (`settlement.ts`), never by the
// invalidation that asked for it: an invalidation can resolve before its reads do, and an older one can answer late.
import type { PluginContext, QueryKey } from '@hermes/plugin-sdk'

/** Answers kept (the most recent): enough for every query a page and a rail mount at once. */
const KEPT = 32

export interface ReadAnswer { readonly key: string; readonly started: number; readonly ok: boolean; readonly data: unknown }

type Listener = (answer: ReadAnswer) => void

export class ReadLog {
  /** The order of read starts and writes: a read numbered above a write started after it. */
  private clock = 0
  private readonly answers = new Map<string, { readonly started: number; readonly data: unknown }>()
  private readonly open = new Map<number, string>()
  private readonly listeners = new Set<Listener>()

  /** When the last read started. */
  lastStart = 0

  /** A new moment, later than every read started so far. */
  mark(): number { return ++this.clock }

  listen(listener: Listener): void { this.listeners.add(listener) }

  /** Whether a read started after `moment` has not answered yet. */
  pendingSince(moment: number): boolean { return [...this.open.keys()].some(started => started > moment) }

  /** When the query's current answer was asked for (0: never answered). */
  startedAt(key: QueryKey): number { return this.answers.get(JSON.stringify(key))?.started ?? 0 }

  /** Each query's last good answer. */
  latest(): readonly (readonly [string, unknown])[] { return [...this.answers].map(([key, a]) => [key, a.data] as const) }

  /** Run one read of `queryKey`, recording its answer. */
  async track<T>(queryKey: QueryKey, read: () => T | Promise<T>): Promise<T> {
    const key = JSON.stringify(queryKey)
    const started = this.mark()
    this.lastStart = started
    this.open.set(started, key)
    try {
      const data = await read()
      this.settle({ key, started, ok: true, data })
      return data
    } catch (err) {
      this.settle({ key, started, ok: false, data: undefined })
      throw err
    }
  }

  private settle(answer: ReadAnswer): void {
    this.open.delete(answer.started)
    if (answer.ok && answer.started > (this.answers.get(answer.key)?.started ?? 0)) this.keep(answer)
    for (const listener of [...this.listeners]) listener(answer)
  }

  private keep({ key, started, data }: ReadAnswer): void {
    this.answers.delete(key)
    this.answers.set(key, { started, data })
    const oldest = this.answers.size > KEPT ? this.answers.keys().next().value : undefined
    if (oldest !== undefined) this.answers.delete(oldest)
  }
}

const logs = new WeakMap<object, ReadLog>()

/** This context's read log, created on first use. */
export function readLogFor(ctx: Pick<PluginContext, 'rest'>): ReadLog {
  let log = logs.get(ctx)
  if (log === undefined) {
    log = new ReadLog()
    logs.set(ctx, log)
  }
  return log
}
