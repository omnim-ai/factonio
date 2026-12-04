import type { EvidencePill, LocalVerification, TrailDecision, TrailFilters, TrailFold } from '../types/domain'
import { type InlineSpan, parseInlineCodeSpans } from './audit'
import { WITHHELD, barrierStr, cardText, mentionsHoldout } from './barrier'
import type { ForgeLinks } from './forge'
import { plural } from './formatters'
import { decisionMatchesQuery, evidencePills, foldText, humanDecision, scanEvidence, trailFilterPredicate } from './trail'

// Snapshot source codes in prose (DESIGN.md Feature Word List): `panel_consensus` -> `panel consensus`.
// Non-strings and blanks fail closed to `unknown`, matching the trend source bucket.
export function humanizeSnapshotSource(source: unknown): string {
  if (typeof source !== 'string') return 'unknown'
  return source.replace(/[_\s]+/g, ' ').trim() || 'unknown'
}

/** One PublishModal local-verification pill. */
export interface VerificationBadge {
  key: string
  text: string
}

const CHECK_BADGES: readonly VerificationBadge[] = [{ key: 'code', text: 'Code Check' }, { key: 'behavior', text: 'Behavior Check' }]

// Passing local verification as separate pills: Code Check and Behavior Check, plus the
// Verification Panel when one ran. Anything not verified yields no pills (nothing passed).
export function splitVerificationBadges(v: LocalVerification | null | undefined): VerificationBadge[] {
  if (!v || v.verified !== true) return []
  const badges = CHECK_BADGES.map(b => ({ ...b }))
  return v.mode === 'panel' ? [...badges, { key: 'panel', text: 'Verification Panel' }] : badges
}

// Glossary titles for canonical Decision Trail codes (DESIGN.md Feature Word List, GLOSSARY.md). The
// wire code stays `change_gate`; only the visible title says Merge Gate. Whole codes and `snake_case`
// phrases inside a label both read in glossary terms; everything else layers over trail.ts `humanDecision`.
const GLOSSARY_TITLES: Readonly<Record<string, string>> = {
  change_gate: 'Merge Gate check',
  pr_gate: 'Merge Gate check', // historical read-only pre-rename code
  panel_consensus: 'Panel consensus',
  ci_pre_gate: 'CI pre-gate',
  verify_diff_verdict: 'Code Check verdict',
  verify_blackbox_verdict: 'Behavior Check verdict',
  verify_diff: 'Code Check',
  verify_blackbox: 'Behavior Check',
  harness_drift: 'Harness drift'
}

// GLOSSARY.md Retry: visible `fix round(s)` copy reads `retry` / `retries`, keeping the leading
// letter's case. Word boundaries leave `prefix_round` / `fix_rounding` untouched.
export function rewriteFixRound(text: string): string {
  return text
    .replace(/\b([Ff])ix rounds\b/g, (_m, f: string) => (f === 'F' ? 'Retries' : 'retries'))
    .replace(/\b([Ff])ix round\b/g, (_m, f: string) => (f === 'F' ? 'Retry' : 'retry'))
}

// Card / decision IDs (`t_9e7cc799`, `d_9fe3796cb0cb`) stay verbatim inside humanized labels.
const ID_SPLIT = /((?<![A-Za-z0-9])[td]_[0-9a-f]{6,}(?![A-Za-z0-9]))/
const LEADING_ID = /^[td]_[0-9a-f]{6,}(?![A-Za-z0-9])/
// Longest phrase first, so `verify_diff_verdict` wins over `verify_diff`.
// Inside a longer label the gate reads as a noun (`change_gate_wait` -> `Merge Gate wait`).
const GLOSSARY_PHRASES: Readonly<Record<string, string>> = { ...GLOSSARY_TITLES, change_gate: 'Merge Gate', pr_gate: 'Merge Gate' }
const GLOSSARY_RE = new RegExp(`(?<![A-Za-z0-9])(${Object.keys(GLOSSARY_PHRASES).join('|')})(?![A-Za-z0-9])`, 'g')
const ACRONYM_RE = /(?<![A-Za-z0-9])(?:pr|ci|ui|api|sha|cli)(?![A-Za-z0-9])/gi

const humanizeWords = (s: string) => s.replace(GLOSSARY_RE, m => GLOSSARY_PHRASES[m]!).replace(/[_\s]+/g, ' ').replace(ACRONYM_RE, m => m.toUpperCase())

const humanizeLabel = (s: string) => rewriteFixRound(s.split(ID_SPLIT).map((p, i) => (i % 2 ? p : humanizeWords(p))).join(''))

// A table title from trail.ts `humanDecision`, or null when it would only humanize generically (a
// trailing space misses the table but humanizes to the same generic text).
function tableTitle(code: string): string | null {
  const t = humanDecision(code)
  return t === humanDecision(`${code} `) ? null : t
}

const prose = (text: string): InlineSpan[] => (text ? [{ code: false, text }] : [])

const spanText = (spans: readonly InlineSpan[]) => spans.map(s => s.text).join('')

// Dropping backticks can join `hold`out into a restricted word, so the barrier is rechecked on the
// rendered text as a whole (the word may straddle prose and code runs), never per span.
export const renderedMentionsHoldout = (v: unknown) => typeof v === 'string' && mentionsHoldout(spanText(parseInlineCodeSpans(v)))

// Trim the title's outer edges, drop prose emptied by trimming, and capitalize a leading word.
function finishTitle(spans: InlineSpan[]): InlineSpan[] {
  const out = spans.map((s, i) => (s.code ? s : { code: false, text: i === 0 ? s.text.trimStart() : s.text }))
  const last = out[out.length - 1]
  if (last && !last.code) last.text = last.text.trimEnd()
  const first = out[0]
  if (first && !first.code && !LEADING_ID.test(first.text)) first.text = first.text.charAt(0).toUpperCase() + first.text.slice(1)
  return out.filter(s => s.text)
}

/**
 * The visible decision title as prose / inline-code runs: glossary terms, `snake_case` humanized,
 * acronyms (`PR`, `CI`, `UI`, `API`, `SHA`, `CLI`) upper-cased, IDs and paired backtick spans kept
 * verbatim (an unpaired backtick is dropped). A holdout-mentioning code is withheld outright.
 */
export function decisionTitleSpans(code: unknown): InlineSpan[] {
  if (typeof code !== 'string') return prose(rewriteFixRound(humanDecision(code)))
  if (mentionsHoldout(code)) return prose(WITHHELD)
  const fixed = Object.hasOwn(GLOSSARY_TITLES, code) ? GLOSSARY_TITLES[code]! : tableTitle(code)
  if (fixed !== null) return prose(rewriteFixRound(fixed))
  const spans = finishTitle(parseInlineCodeSpans(code).map(s => (s.code ? s : { code: false, text: humanizeLabel(s.text) })))
  return mentionsHoldout(spanText(spans)) ? prose(WITHHELD) : spans
}

/** `decisionTitleSpans` as plain text (code spans without their backticks). */
export function decisionTitle(code: unknown): string {
  return spanText(decisionTitleSpans(code))
}

/**
 * Title tooltip: the canonical wire code (`spawn_fix_round`) with markdown backticks removed, so no
 * raw backtick shows; undefined for a blank or holdout-mentioning code (never a withheld stand-in).
 */
export function decisionTooltip(code: unknown): string | undefined {
  const tip = barrierStr(code)?.replace(/`/g, '').replace(/\s+/g, ' ').trim()
  return tip && !mentionsHoldout(tip) ? tip : undefined
}

/** Sidebar attention-flag tooltip: the flagged decisions' results, each barrier-scrubbed (`Details withheld`). */
export function attentionFlagTitle(ds: readonly TrailDecision[]): string {
  return `${plural(ds.length, 'active decision', 'active decisions')} need attention: ${ds.map(d => cardText(d.result, '—')).join(', ')}`
}

/** Barrier-safe inline runs of free text (`why`, results, findings): blank or holdout-tainted text yields none. */
export function inlineTextSpans(text: unknown): InlineSpan[] {
  if (barrierStr(text) === null) return []
  const spans = parseInlineCodeSpans(text)
  return mentionsHoldout(spanText(spans)) ? [] : spans
}

/** A copy of the pill with its visible label in glossary terms; key, text, title and href stay raw. */
export function humanizeEvidencePill(p: EvidencePill): EvidencePill {
  return p.label === undefined ? { ...p } : { ...p, label: rewriteFixRound(p.label) }
}

/** trail.ts `evidencePills` with glossary labels (`fix_round: 2` -> `retry 2`). */
export function trailEvidencePills(d: TrailDecision | null | undefined, links: ForgeLinks | null | undefined): EvidencePill[] {
  return evidencePills(d, links).map(humanizeEvidencePill)
}

/** trail.ts `scanEvidence` with glossary labels; `more` is unchanged. */
export function trailScanEvidence(d: TrailDecision | null | undefined, links: ForgeLinks | null | undefined, max = 3): { top: EvidencePill[]; more: number } {
  const scan = scanEvidence(d, links, max)
  return { top: scan.top.map(humanizeEvidencePill), more: scan.more }
}

// Visible pill phrases whose label the glossary rewrites, in both the legacy (`fix round 2`) and
// Retry (`retry 2`) wording, so either query finds evidence-only rows.
function retryPillPhrases(d: TrailDecision): string[] {
  const out: string[] = []
  for (const p of evidencePills(d, null)) {
    if (p.label === undefined) continue
    const label = rewriteFixRound(p.label)
    if (label !== p.label) out.push(`${p.label} ${p.text}`, `${label} ${p.text}`)
  }
  return out
}

// Fold caption noun: the decision title without its trailing ` check` (`change_gate` -> `Merge Gate`).
export const routineFoldLabel = (code: unknown) => decisionTitle(code).replace(/ check$/, '')

/** `foldText` with the routine caption in glossary terms: `4 routine Merge Gate checks`. */
export function routineFoldText(f: TrailFold) {
  return { ...foldText(f), lead: `${f.count} routine ${routineFoldLabel(f.decision)} checks` }
}

// Trail search over every canonical field plus the visible glossary title and Retry pill phrases,
// so `merge gate` finds change_gate rows and `retry 2` / `fix round 2` find fix_round evidence. Holdout-mentioning needles or titles never match,
// and a row whose decision, why or result renders as a restricted reference matches no non-blank query.
export function matchesTrailQuery(d: TrailDecision | null | undefined, q: unknown): boolean {
  if (d && [d.decision, d.why, d.result].some(renderedMentionsHoldout)) return !String(q ?? '').trim()
  if (decisionMatchesQuery(d, q)) return true
  // Nullish / blank queries already matched above.
  const needle = String(q).trim().toLowerCase()
  if (!d || mentionsHoldout(needle)) return false
  // Rows with a withheld title returned above, so the stand-in is never a search oracle.
  return [decisionTitle(d.decision), ...retryPillPhrases(d)].some(v => !mentionsHoldout(v) && v.toLowerCase().includes(needle))
}

/** `trailFilterPredicate` whose free-text query also matches glossary titles (`matchesTrailQuery`). */
export function trailRowPredicate(supersededIds: ReadonlySet<unknown>, auditIds: ReadonlySet<unknown> | null | undefined): (d: TrailDecision, f: TrailFilters) => boolean {
  const base = trailFilterPredicate(supersededIds, auditIds)
  return (d, f) => base(d, { ...f, q: '' }) && matchesTrailQuery(d, f.q)
}
