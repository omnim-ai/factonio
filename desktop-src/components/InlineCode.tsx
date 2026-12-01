import type { InlineSpan } from '../pure/audit'

/** Prose / inline-code runs (`parseInlineCodeSpans`, `decisionTitleSpans`): code runs render as `<code>`, never with raw backticks. */
export function InlineSpans({ spans }: { spans: readonly InlineSpan[] }) {
  return spans.map((s, i) => (s.code ? <code key={i} className="fc-ic">{s.text}</code> : s.text))
}
