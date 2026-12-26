// Keyed in-memory state: created on first use, or bounded to its most recent entries.

interface Registry<K, V> { get(key: K): V | undefined; set(key: K, value: V): unknown }

/** The value at `key`, made and kept on first use. */
export function getOrCreate<K, V extends object>(registry: Registry<K, V>, key: K, make: () => V): V {
  const found = registry.get(key)
  if (found !== undefined) return found
  const made = make()
  registry.set(key, made)
  return made
}

/** Set `key` as the most recent entry of `map`, dropping the oldest one past `limit`. */
export function boundedSet<K, V>(map: Map<K, V>, key: K, value: V, limit: number): void {
  map.delete(key)
  map.set(key, value)
  if (map.size <= limit) return
  for (const oldest of map.keys()) {
    map.delete(oldest)
    return
  }
}
