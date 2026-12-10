import type { ReactNode } from 'react'

/** A definition list of `[term, value]` rows. */
export function KeyValue({ rows }: { rows: readonly (readonly [ReactNode, ReactNode])[] }) {
  return <dl className="fc2-kv">
    {rows.flatMap(([k, v], i) => [<dt key={`k${i}`}>{k}</dt>, <dd key={`v${i}`}>{v}</dd>])}
  </dl>
}
