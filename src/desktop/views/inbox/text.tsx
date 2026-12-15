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

// Every character that does not show as itself: controls, format characters (bidi marks, embeddings, overrides and
// isolates, soft hyphen, joiners, tags), line / paragraph separators and the other default-ignorable code points
// (fillers, variation selectors). Any of them could make a name look like another, so each one shows as a marker.
const HIDDEN_CHARS = /([\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}])/u

const codePoint = (ch: string) => `U+${(ch.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, '0')}`

/**
 * A served file name (already escaped by the server) as text: monospace, spaces kept, wrapping anywhere, isolated from
 * the text around it; every control, bidi, format or other invisible character renders as a visible `U+XXXX` marker.
 */
export function FileName({ name }: { name: string }) {
  const parts = name.split(HIDDEN_CHARS)
  return <code className="fc2-mono fc2-iv-file" data-part="file">
    {parts.map((p, i) => (i % 2 === 1
      ? <span key={i} className="fc2-iv-mark" data-mark={codePoint(p)} title={codePoint(p)}>{codePoint(p)}</span>
      : p))}
  </code>
}
