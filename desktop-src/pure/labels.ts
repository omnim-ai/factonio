import type { EvidencePill, LocalVerification, TrailDecision, TrailFilters, TrailFold } from '../types/domain'
import { mentionsHoldout } from './barrier'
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

// Glossary titles for canonical Decision Trail codes (DESIGN.md Feature Word List). The wire code
// stays `pr_gate`; only the visible title says Merge Gate. Layered over trail.ts `humanDecision`.
const GLOSSARY_TITLES: Readonly<Record<string, string>> = { pr_gate: 'Merge Gate check' }

// GLOSSARY.md Retry: visible `fix round(s)` copy reads `retry` / `retries`, keeping the leading
// letter's case. Word boundaries leave `prefix_round` / `fix_rounding` untouched.
export function rewriteFixRound(text: string): string {
  return text
    .replace(/\b([Ff])ix rounds\b/g, (_m, f: string) => (f === 'F' ? 'Retries' : 'retries'))
    .replace(/\b([Ff])ix round\b/g, (_m, f: string) => (f === 'F' ? 'Retry' : 'retry'))
}

export function decisionTitle(code: unknown): string {
  const key = String(code)
  return rewriteFixRound(Object.hasOwn(GLOSSARY_TITLES, key) ? GLOSSARY_TITLES[key]! : humanDecision(code))
}

/** A copy of the pill with its visible label in glossary terms; key, text, title and href stay raw. */
export function humanizeEvidencePill(p: EvidencePill): EvidencePill {
  return p.label === undefined ? { ...p } : { ...p, label: rewriteFixRound(p.label) }
}

/** trail.ts `evidencePills` with glossary labels (`fix_round: 2` -> `retry 2`). */
export function trailEvidencePills(d: TrailDecision | null | undefined, gh: string | null | undefined): EvidencePill[] {
  return evidencePills(d, gh).map(humanizeEvidencePill)
}

/** trail.ts `scanEvidence` with glossary labels; `more` is unchanged. */
export function trailScanEvidence(d: TrailDecision | null | undefined, gh: string | null | undefined, max = 3): { top: EvidencePill[]; more: number } {
  const scan = scanEvidence(d, gh, max)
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

// Fold caption noun: the decision title without its trailing ` check` (`pr_gate` -> `Merge Gate`).
export const routineFoldLabel = (code: unknown) => decisionTitle(code).replace(/ check$/, '')

/** `foldText` with the routine caption in glossary terms: `4 routine Merge Gate checks`. */
export function routineFoldText(f: TrailFold) {
  return { ...foldText(f), lead: `${f.count} routine ${routineFoldLabel(f.decision)} checks` }
}

// Trail search over every canonical field plus the visible glossary title and Retry pill phrases,
// so `merge gate` finds pr_gate rows and `retry 2` / `fix round 2` find fix_round evidence. Holdout-mentioning needles or titles never match.
export function matchesTrailQuery(d: TrailDecision | null | undefined, q: unknown): boolean {
  if (decisionMatchesQuery(d, q)) return true
  // Nullish / blank queries already matched above.
  const needle = String(q).trim().toLowerCase()
  if (!d || mentionsHoldout(needle)) return false
  return [decisionTitle(d.decision), ...retryPillPhrases(d)].some(v => !mentionsHoldout(v) && v.toLowerCase().includes(needle))
}

/** `trailFilterPredicate` whose free-text query also matches glossary titles (`matchesTrailQuery`). */
export function trailRowPredicate(supersededIds: ReadonlySet<unknown>, auditIds: ReadonlySet<unknown> | null | undefined): (d: TrailDecision, f: TrailFilters) => boolean {
  const base = trailFilterPredicate(supersededIds, auditIds)
  return (d, f) => base(d, { ...f, q: '' }) && matchesTrailQuery(d, f.q)
}
