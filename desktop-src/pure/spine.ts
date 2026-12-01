// Calm Signal Spine v2 view decisions: the running framing strip, the flat panel footer, unit-PR chip
// dedup, the running Merge Gate tone and the Title Case verdict / callout copy. Wire values
// (`data-verdict`, `data-kind`, `data-state`) never change; only their display text does.
import type { Card, PrRef, UnitGate, WorkstreamPanel } from '../types/domain'
import { posInt } from './cards'
import { gateTone as baseGateTone } from './sidebar'
import type { Phase1Item, StageTone } from './sidebar'

/** The framing strip runs (breathing dot + sweep) while any of its steps is running. */
export const isFramingRunning = (items: readonly Phase1Item[]): boolean => items.some(i => i.tone === 'run')

/** The spine's Merge Gate tone: a running gate reads blue; otherwise the A2 gate tone. */
export const gateTone = (gate: Pick<UnitGate, 'state'> | null | undefined): StageTone => (gate?.state === 'running' ? 'run' : baseGateTone(gate))

// The panel footer goes flat (no vendor chips, no nested strip) only when every lane card already
// renders above it and no expected lane is missing; anything else keeps the full diagnostic strip.
export function shouldInlinePanelFooter(panel: WorkstreamPanel | null | undefined, renderedCards: readonly Card[]): boolean {
  if (!panel || !panel.lanes.length || panel.reason || panel.missingLaneIds?.length) return false
  const ids = new Set(renderedCards.map(c => c.id))
  return panel.lanes.every(l => ids.has(l.cardId))
}

const lower = (v: unknown) => (typeof v === 'string' ? v.trim().toLowerCase() : '')

/** A spotlight card drops its PR chip when it points at the unit's own PR (shown once on the unit). */
export function shouldHideCardPrLink(cardPr: PrRef | null | undefined, unit: { kind?: unknown; repo?: unknown; number?: unknown } | null | undefined): boolean {
  if (unit?.kind !== 'pr' || !posInt(unit.number)) return false
  const n = cardPr?.number
  if (!posInt(n) || n !== unit.number) return false
  const a = lower(cardPr?.repo)
  const b = lower(unit.repo)
  return !a || !b || a === b
}

const own = (table: Readonly<Record<string, string>>, key: string) => (Object.hasOwn(table, key) ? table[key] : undefined)

const titleCase = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

// Only the wire words whose display differs from their capitalized form need an entry.
const VERDICT_LABEL: Readonly<Record<string, string>> = { pass: 'Passed', reject: 'Rejected', changes_requested: 'Rejected' }

/** A wire verdict as Title Case display copy (`reject` → `Rejected`); `data-verdict` keeps the wire value. */
export const verdictLabel = (verdict: unknown): string => own(VERDICT_LABEL, lower(verdict)) ?? titleCase(lower(verdict))

const KIND_LABEL: Readonly<Record<string, string>> = { 'needs input': 'Needs reply', needs_input: 'Needs reply' }

/** A callout's calm Sentence case prefix (`needs_input` → `Needs reply`); `data-kind` keeps the wire key. */
export const calloutKindLabel = (kind: unknown): string => own(KIND_LABEL, lower(kind)) ?? titleCase(lower(kind))
