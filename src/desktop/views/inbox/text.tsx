// Small presentation pieces of inbox items and the intervention card: a served time as an age, a state glyph in its
// tone, and a served file name made visually unambiguous.
import { Glyph } from '../../components/Glyph'
import type { GlyphKind } from '../../components/Glyph'
import { fmtAgo } from '../../pure/formatters'

/** A served `created_ms` as an age (`5m ago`); none when unknown. */
export const createdAgo = (ms: number | null | undefined): string | null => (ms == null ? null : fmtAgo(new Date(ms).toISOString()))

/** One state glyph in its tone (`warn`, `ok`, `muted`); decorative unless `label` names it. */
export const Tone = ({ tone, kind, label }: { tone: string; kind: GlyphKind; label?: string }) =>
  <span className="fc2-tone" data-tone={tone}><Glyph kind={kind} label={label} /></span>

// Bidi embeddings, overrides and isolates, the directional marks and the invisible joiners / word joiners: each one
// could make a name look like another, so it is shown as a marker instead of acting on the text.
const FORMAT_CHARS = /([\u200B-\u200F\u202A-\u202E\u2060-\u2069\uFEFF])/

const codePoint = (ch: string) => `U+${(ch.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, '0')}`

/**
 * A served file name (already escaped by the server) as text: monospace, spaces kept, wrapping anywhere, isolated from
 * the text around it; every bidi or invisible format character renders as a visible `U+XXXX` marker.
 */
export function FileName({ name }: { name: string }) {
  const parts = name.split(FORMAT_CHARS)
  return <code className="fc2-mono fc2-iv-file" data-part="file">
    {parts.map((p, i) => (i % 2 === 1
      ? <span key={i} className="fc2-iv-mark" data-mark={codePoint(p)} title={codePoint(p)}>{codePoint(p)}</span>
      : p))}
  </code>
}
