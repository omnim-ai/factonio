import type { ReactNode } from 'react'

// State glyphs differ by shape so state survives forced colours. Disclosure controls use a single chevron.
export type GlyphKind = 'ring' | 'running' | 'check' | 'dot' | 'x' | 'dia' | 'clock' | 'dash' | 'pause'

const SHAPES: Readonly<Record<GlyphKind, ReactNode>> = {
  ring: <circle className="fc2-g-s" cx={5.5} cy={5.5} r={3.6} />,
  running: <path className="fc2-g-s" strokeLinejoin="round" d="M1.5 2.25 4.75 5.5 1.5 8.75M6 2.25 9.25 5.5 6 8.75" />,
  check: <path className="fc2-g-s" strokeLinejoin="round" d="M1.5 5.75 4.25 8.5 9.5 2.5" />,
  // Availability and health are current conditions, not completed work.
  dot: <circle cx={5.5} cy={5.5} r={4.2} />,
  x: <path className="fc2-g-s" d="M2.2 2.2l6.6 6.6M8.8 2.2 2.2 8.8" />,
  dia: <path d="M5.5.6 10.4 5.5 5.5 10.4.6 5.5Z" />,
  /** A passive wait: hands inside a slightly larger, thinner circle than `ring`, so both read apart at 9px. */
  clock: [<circle key="c" className="fc2-g-s" cx={5.5} cy={5.5} r={4.1} style={{ strokeWidth: 1.45 }} />,
    <path key="p" className="fc2-g-s" strokeLinejoin="round" d="M5.5 3.1V5.65L7.4 6.75" style={{ strokeWidth: 1.35 }} />],
  dash: <path className="fc2-g-s" d="M2.5 5.5h6" />,
  /** A paused workstream (served `paused`): two bars. */
  pause: <path d="M2.3 1.5h2.3v8H2.3zM6.4 1.5h2.3v8H6.4z" />,
}

const a11y = (label: string | null | undefined) => ({ role: label ? 'img' : undefined, 'aria-label': label || undefined, 'aria-hidden': label ? undefined : 'true' as const })

/** Running defaults to a named image. Pass null when visible text or the parent already names the state. */
export function Glyph({ kind, label }: { kind: GlyphKind; label?: string | null | undefined }) {
  const name = kind === 'running' && label !== null ? label || 'Running' : label
  return <svg className="fc2-g" data-glyph={kind} viewBox="0 0 11 11" focusable="false" {...a11y(name)}>
    {SHAPES[kind]}
  </svg>
}
