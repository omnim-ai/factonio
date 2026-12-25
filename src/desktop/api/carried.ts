// What the owner opened or typed in a sidebar control, handed over when a refresh moves that control to another place: React
// mounts it anew there, in the render that removes the old one. The value lives only while its control is mounted, so a
// closed review, changed terms or a removed question leave nothing to come back.
import { getOrCreate } from './registry'
import { useEffect, useState } from './runtime'
import { scopeOf } from './scope'

const carried = new WeakMap<object, Map<string, unknown>>()

/** `useState`, starting from the value the control named `key` has now, if it is still mounted elsewhere (null: never). */
export function useCarried<T extends string | boolean | object | null>(ctx: object, key: string | null, init: T) {
  const kept = getOrCreate(carried, scopeOf(ctx), () => new Map<string, unknown>())
  const [value, setValue] = useState<T>(() => (key !== null && kept.has(key) ? kept.get(key) as T : init))
  // The old control's cleanup runs before the new one's effect, and after the new one read the value above.
  useEffect(() => {
    if (key === null) return undefined
    kept.set(key, value)
    return () => { kept.delete(key) }
  }, [kept, key, value])
  return [value, setValue] as const
}
