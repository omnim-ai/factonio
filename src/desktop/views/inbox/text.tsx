// Small presentation pieces of inbox items and the intervention card: a served time as an age, a state glyph in its
// tone, and served text (prose, file names) with every invisible character made visible.
import type { ReactNode } from 'react'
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

/** A line break or tab inside multi-line prose: shown as itself, never as a marker. */
const LAYOUT = new Set(['\n', '\t'])

/**
 * Served text with every control, bidi, format or other invisible character as a visible `U+XXXX` marker (`lines`:
 * multi-line prose, whose line breaks and tabs stay as they are). Text without one stays a plain string.
 */
export function marked(text: string, lines = false): string | ReactNode[] {
  const parts = text.split(HIDDEN_CHARS)
  const shown = (p: string, i: number) => i % 2 === 0 || (lines && LAYOUT.has(p))
  if (parts.every(shown)) return text
  return parts.map((p, i) => (shown(p, i)
    ? p
    : <span key={i} className="fc2-iv-mark" data-mark={codePoint(p)} title={codePoint(p)}>{codePoint(p)}</span>))
}

/**
 * A served file name (already escaped by the server) as text: monospace, spaces kept, wrapping anywhere, isolated from
 * the text around it; every control, bidi, format or other invisible character renders as a visible `U+XXXX` marker.
 */
export function FileName({ name }: { name: string }) {
  return <code className="fc2-mono fc2-iv-file" data-part="file">{marked(name)}</code>
}
