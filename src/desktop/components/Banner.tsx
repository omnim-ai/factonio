import type { ReactNode } from 'react'
import { Glyph } from './Glyph'

/** A one-line toned notice (`.fc2-note`). */
export function Banner({ tone, children }: { tone: 'ok' | 'bad' | 'warn' | 'info' | 'muted'; children: ReactNode }) {
  return <p className="fc2-note" data-tone={tone} role="status">
    <Glyph key="g" kind="dia" />
    {children}
  </p>
}
