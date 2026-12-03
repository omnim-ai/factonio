// The one shared 1s clock behind every optimistic running-card timer: a single ref-counted
// `setInterval` that runs only while at least one ticking timer is mounted and stops at once when
// the last one unsubscribes.
import { LIVE_TICK_MS } from '../pure/constants'
import { useEffect, useState } from './runtime'

export interface SharedClock {
  /** Receive `Date.now()` on every tick; the returned unsubscribe is idempotent. */
  subscribe(listener: (nowMs: number) => void): () => void
  subscriberCount(): number
}

export function createSharedClock(intervalMs: number = LIVE_TICK_MS): SharedClock {
  const listeners = new Set<(nowMs: number) => void>()
  let timer: ReturnType<typeof setInterval> | null = null
  const tick = () => {
    const now = Date.now()
    for (const l of [...listeners]) l(now)
  }
  return {
    subscribe(listener) {
      const entry = (nowMs: number) => listener(nowMs)
      listeners.add(entry)
      if (timer === null) timer = setInterval(tick, intervalMs)
      let active = true
      return () => {
        if (!active) return
        active = false
        listeners.delete(entry)
        if (listeners.size === 0 && timer !== null) {
          clearInterval(timer)
          timer = null
        }
      }
    },
    subscriberCount: () => listeners.size
  }
}

/** The process-wide card clock every `useCardClock` subscribes to. */
export const cardClock: SharedClock = createSharedClock(LIVE_TICK_MS)

const sameSecond = (a: number, b: number) => Math.floor(a / 1000) === Math.floor(b / 1000)

/** The current time (ms), advancing every second only while `active`; frozen otherwise. */
export function useCardClock(active: boolean): number {
  const [nowMs, setNowMs] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return undefined
    const now = Date.now()
    // Catch up after a pause without a redundant same-second render on mount.
    setNowMs(prev => (sameSecond(prev, now) ? prev : now))
    return cardClock.subscribe(setNowMs)
  }, [active])
  return nowMs
}
