import type { ReactNode } from 'react'

// State glyphs differ by SHAPE so state survives forced colours: ring, raster scan, dot, cross, diamond, half, dash.
export type GlyphKind = 'ring' | 'rs' | 'dot' | 'x' | 'dia' | 'half' | 'dash'

const RASTER = [0, 4, 8].flatMap(y => [0, 4, 8].map(x => <rect key={`${x}-${y}`} x={x} y={y} width={3} height={3} />))

const SHAPES: Readonly<Record<GlyphKind, ReactNode>> = {
  ring: <circle className="fc2-g-s" cx={5.5} cy={5.5} r={3.6} />,
  rs: RASTER,
  dot: <circle cx={5.5} cy={5.5} r={4.2} />,
  x: <path className="fc2-g-s" d="M2.2 2.2l6.6 6.6M8.8 2.2 2.2 8.8" />,
  dia: <path d="M5.5.6 10.4 5.5 5.5 10.4.6 5.5Z" />,
  half: [<circle key="c" className="fc2-g-s" cx={5.5} cy={5.5} r={3.6} />, <path key="p" d="M5.5 1.9a3.6 3.6 0 0 1 0 7.2Z" />],
  dash: <path className="fc2-g-s" d="M2.5 5.5h6" />,
}

/** One 11px state glyph; decorative unless `label` names it. The raster scan is the only running cue. */
export function Glyph({ kind, label }: { kind: GlyphKind; label?: string }) {
  return <svg className={kind === 'rs' ? 'fc2-g fc2-rs' : 'fc2-g'} data-glyph={kind} viewBox="0 0 11 11" focusable="false"
    role={label ? 'img' : undefined} aria-label={label || undefined} aria-hidden={label ? undefined : 'true'}>
    {SHAPES[kind]}
  </svg>
}
