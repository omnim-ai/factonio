import type { Card, JsonValue, PrRef } from '../types/domain'
import { PHASE_LABEL } from './constants'

export const GH_SLUG = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/

// --- untrusted JSON narrowing --------------------------------------------------

/** `v && typeof v === 'object' && !Array.isArray(v)`: a JSON object (not an array, not null). */
export const isPlainRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)

/** `v && typeof v === 'object' ? v : {}` (arrays included): the object to read wire fields from. */
export const recordOr = (v: unknown): Record<string, unknown> => (v && typeof v === 'object' ? (v as Record<string, unknown>) : {})

/** Exactly `v?.[k]`: a property read on any non-nullish value (primitives read their prototype). */
export const fieldOf = (v: unknown, k: string): unknown => (v == null ? undefined : (v as Record<string, unknown>)[k])

/** Presence-checked dual read of a renamed wire key: the own canonical `key` whenever present (even
 *  null or malformed: fail closed), else the historical `legacy` key. Never `key || legacy`. */
export const canonicalField = (v: unknown, key: string, legacy: string): unknown => {
  const r = recordOr(v)
  return Object.hasOwn(r, key) ? r[key] : Object.hasOwn(r, legacy) ? r[legacy] : undefined
}

/** `r` with the renamed wire key selected by `canonicalField` and stored under `key`, `legacy` dropped.
 *  Select before redaction: scrubbing a present canonical value must never resurrect the legacy one. */
export function withCanonicalKey<T>(r: Readonly<Record<string, T>>, key: string, legacy: string): Record<string, T> {
  const out: Record<string, T> = { ...r }
  delete out[legacy]
  if (Object.hasOwn(r, key) || Object.hasOwn(r, legacy)) out[key] = canonicalField(r, key, legacy) as T
  return out
}

/** `Array.isArray(v) ? v : []`. */
export const arrayOr = (v: unknown): readonly unknown[] => (Array.isArray(v) ? v : [])

// Information barrier, client side: drop anything that mentions holdout scenarios. Text is
// NFKC-folded and stripped of ANSI escapes and control/format characters first, so fullwidth,
// zero-width or escape-split spellings cannot slip past the match. Fails closed on nesting.
const HOLDOUT_RE = /holdout/i

export const ANSI_RE = /\x1b\[[0-9;?]*[ -/]*[@-~]/g

const barrierText = (s: unknown) => String(s).normalize('NFKC').replace(ANSI_RE, '').replace(/[\p{Cc}\p{Cf}]/gu, '')

export function mentionsHoldout(v: unknown, depth = 0): boolean {
  if (v == null || typeof v === 'boolean') return false
  if (typeof v === 'string' || typeof v === 'number' || typeof v === 'bigint') return HOLDOUT_RE.test(barrierText(v))
  if (depth > 6) return true
  if (Array.isArray(v)) return v.some((x: unknown) => mentionsHoldout(x, depth + 1))
  if (typeof v === 'object') return Object.entries(v).some(([k, x]: [string, unknown]) => mentionsHoldout(k, depth + 1) || mentionsHoldout(x, depth + 1))
  return false
}

export const safeEvidence = <T>(e: Readonly<Record<string, T>>): Record<string, T> => Object.fromEntries(Object.entries(e).filter(([k, v]) => !mentionsHoldout(k) && !mentionsHoldout(v)))

export const barrierStr = (v: unknown): string | null => (typeof v === 'string' && v.trim() && !mentionsHoldout(v) ? v : null)

// Basename only: a report path is never rendered with its directory.
export function safeBasename(p: unknown) {
  const s = barrierStr(p)
  if (!s) return null
  return barrierStr(s.split(/[\\/]/).filter(Boolean).pop() || '')
}

const isStripPassThrough = (v: unknown): v is null | undefined | boolean | number => v == null || typeof v === 'boolean' || typeof v === 'number'

function stripHoldoutArray(v: readonly unknown[], depth: number): JsonValue[] {
  return v.map(x => stripHoldout(x, depth + 1)).filter((x): x is JsonValue => x !== undefined)
}

function stripHoldoutObject(v: object, depth: number): { [key: string]: JsonValue } {
  const out: { [key: string]: JsonValue } = {}
  for (const [k, x] of Object.entries(v) as [string, unknown][]) {
    if (mentionsHoldout(k)) continue
    const y = stripHoldout(x, depth + 1)
    if (y !== undefined) out[k] = y
  }
  return out
}

// Recursively drop holdout-referencing keys and values (client-side information barrier).
export function stripHoldout(v: unknown, depth = 0): JsonValue | undefined {
  if (isStripPassThrough(v)) return v
  if (typeof v === 'string') return mentionsHoldout(v) ? undefined : v
  if (depth > 6) return undefined
  if (Array.isArray(v)) return stripHoldoutArray(v, depth)
  if (typeof v === 'object') return stripHoldoutObject(v, depth)
  return undefined
}

export const FULL_SHA_RE = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/

export const HEX_SHA = /^[0-9a-f]{7,40}$/i

export const stripTag = (t: unknown) => String(t || '').replace(/^\s*\[[^\]]+\]\s*/, '')

export const safePrUrl = (pr: PrRef | null | undefined) => (pr && typeof pr.url === 'string' && /^https:\/\//i.test(pr.url)) ? pr.url : null

export const GH_PR_URL = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/\d+/i

// Card text as displayed: `absent` when empty, WITHHELD when the information barrier drops it.
export const WITHHELD = 'Details withheld'

export const cardText = (v: unknown, absent: string | null = null) => (v == null || String(v).trim() === '' ? absent : barrierStr(String(v)) ?? WITHHELD)

export const domSafe = (s: unknown) => String(s || '').replace(/[^A-Za-z0-9_-]/g, '_')

// Injective id segment: every non-alphanumeric code point (including `_` and `-`) becomes
// `_<hex>_`, so output never contains `-` and segments can be joined with `-` unambiguously.
export const domToken = (s: unknown) => Array.from(String(s ?? ''), ch => (/^[A-Za-z0-9]$/.test(ch) ? ch : `_${ch.codePointAt(0)!.toString(16)}_`)).join('')

const REPLY_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/

export const needsInput = (c: Card | null | undefined) => c?.status === 'blocked' && c.block_kind === 'needs_input'

// Barrier-scrubbed reply prompt for a blocked (needs_input) card: holdout-tainted text is
// dropped rather than echoed into the user's composer.
export function formatReplyPrompt(card: unknown) {
  const c = recordOr(card)
  const id = typeof c.id === 'string' && REPLY_ID_RE.test(c.id) ? c.id : null
  const phase = barrierStr(PHASE_LABEL[String(c.phase)] || c.phase)
  const title = barrierStr(stripTag(c.title))
  const ask = barrierStr(c.block_reason)
  const head = `Re: Factonio ${phase ? `${phase} ` : ''}card${id ? ` ${id}` : ''}${title ? ` (${title.trim()})` : ''}`
  return `${head}\n${ask ? `> ${ask.trim().replace(/\s*\n\s*/g, ' ')}\n` : ''}\nMy answer: `
}
