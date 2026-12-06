import type { HarnessAuditView } from '../types/domain'

// Harness audit codes in prose (DESIGN.md Feature Word List); unknown codes are humanized generically.
const AUDIT_CODE_LABELS: Readonly<Record<string, string>> = {
  doc_drift: 'Doc drift',
  harness_gap: 'Harness gap',
  product_regression: 'Product regression',
  harness_audit: 'Harness audit',
  verify_md_only: 'Verify notes only',
  markdown_only: 'Verify notes only',
  gate_loosening: 'Gate loosening'
}

// `doc_drift` -> `Doc drift`; non-strings and blanks fail closed to `Unknown`.
export function humanizeAuditCode(code: unknown): string {
  if (typeof code !== 'string') return 'Unknown'
  const s = code.trim()
  if (Object.hasOwn(AUDIT_CODE_LABELS, s)) return AUDIT_CODE_LABELS[s]!
  const words = s.replace(/[_\s]+/g, ' ').trim()
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Unknown'
}

/** One run of recommendation text: plain prose, or an inline `` `cmd` `` rendered as `<code>`. */
export interface InlineSpan {
  code: boolean
  text: string
}

function pushSpan(out: InlineSpan[], code: boolean, text: string) {
  if (code ? !text.trim() : !text) return
  const last = out[out.length - 1]
  if (!code && last && !last.code) last.text += text
  else out.push({ code, text: code ? text.trim() : text })
}

// Backtick pairs become code spans; an unpaired backtick is dropped, never shown raw. Blank code
// spans vanish and adjacent prose merges, so the result alternates prose and code.
export function parseInlineCodeSpans(text: unknown): InlineSpan[] {
  const parts = typeof text === 'string' ? text.split('`') : []
  const lastClosed = parts.length % 2 === 1 ? parts.length : parts.length - 1
  const out: InlineSpan[] = []
  parts.forEach((part, i) => pushSpan(out, i % 2 === 1 && i < lastClosed, part))
  return out
}

/** A non-empty audit finding category, rendered as its own section card. */
export interface AuditSection {
  key: string
  title: string
  items: string[]
}

const AUDIT_CATEGORIES: ReadonlyArray<readonly [string, string, 'driftedFiles' | 'staleInvariants' | 'gateLoosening' | 'manifestErrors']> = [
  ['drifted', 'drifted files', 'driftedFiles'],
  ['stale', 'stale invariants', 'staleInvariants'],
  ['gate', 'gate loosening', 'gateLoosening'],
  ['manifest', 'manifest errors', 'manifestErrors']
]

const capitalize = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

// Zero-count categories collapse into the one-line pass strip (`No gate loosening`); the rest, then
// non-empty recommendations, keep their section cards.
export function auditSections(view: Pick<HarnessAuditView, 'driftedFiles' | 'staleInvariants' | 'gateLoosening' | 'manifestErrors' | 'recommendations'>): { passed: string[]; sections: AuditSection[] } {
  const passed: string[] = []
  const sections: AuditSection[] = []
  for (const [key, name, field] of AUDIT_CATEGORIES) {
    const items = view[field]
    if (items.length) sections.push({ key, title: capitalize(name), items })
    else passed.push(`No ${name}`)
  }
  if (view.recommendations.length) sections.push({ key: 'recs', title: 'Recommendations', items: view.recommendations })
  return { passed, sections }
}
