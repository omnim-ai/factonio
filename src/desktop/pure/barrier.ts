import type { Card, JsonValue } from '../types/domain'
import { PHASE_LABEL } from './constants'

// A registered repository path: `owner/repo` or a nested GitLab `group/sub/.../repo`.
export const REPO_PATH = /^[A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)+$/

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

/** A row `canonicalWorkstreamRow` rewrites: it carries the historical `tenant` or a non-string own `workstream`. */
export const needsCanonicalWorkstream = (r: unknown): r is Record<string, unknown> =>
  isPlainRecord(r) && (Object.hasOwn(r, 'tenant') || (Object.hasOwn(r, 'workstream') && typeof r['workstream'] !== 'string'))

/** A wire row reading `workstream` across eras: the same object unless `needsCanonicalWorkstream`; then
 *  `withCanonicalKey` folds `tenant` in (a present canonical `workstream` wins, even null or malformed: fail
 *  closed) and any non-string result reads as `null` (ungrouped), so string-only grouping never sees it. */
export function canonicalWorkstreamRow<T>(r: T): T {
  if (!needsCanonicalWorkstream(r)) return r
  const out = withCanonicalKey(r, 'workstream', 'tenant')
  if (typeof out['workstream'] !== 'string') out['workstream'] = null
  return out as T
}

/** `Array.isArray(v) ? v : []`. */
export const arrayOr = (v: unknown): readonly unknown[] => (Array.isArray(v) ? v : [])

// Information barrier, client side (mirrors `vocabulary.has_holdout_reference`): drop anything that
// mentions holdout scenarios. Text is NFKC-folded and stripped of terminal escape sequences, control /
// format characters and invisible variation selectors first, so fullwidth, zero-width or escape-split
// spellings cannot slip past the match. Fails closed on nesting.
const HOLDOUT_RE = /hold[_./\\-]*outs?|h\s*o\s*l\s*d[\s_./\\-]*o\s*u\s*t\s*s?\s*[/\\]/i

export const ANSI_RE = /\x1b\[[0-9;?]*[ -/]*[@-~]/g

// Complete 7-bit / 8-bit CSI, OSC, DCS / SOS / PM / APC and other ESC sequences (`vocabulary._ANSI_ESCAPE_RE`).
const ANSI_SEQ_RE = /\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\x9d[^\x07\x9c]*(?:\x07|\x9c|$)|\x1b[PX^_][^\x1b]*(?:\x1b\\|$)|[\x90\x98\x9e\x9f][^\x9c]*(?:\x9c|$)|\x1b[ -/]*[0-~]/g
// Control / format characters and every Default_Ignorable_Code_Point (`\p{DI}`: variation selectors, Hangul
// fillers, Mongolian FVS, ...; a superset of `vocabulary._INVISIBLE`).
// Deleting `\t \n \r` too is stricter than the server (fails closed); the keep-syntax variant keeps the bytes
// that introduce or terminate escape sequences until those sequences are stripped.
const DROP_RE = /[\p{Cc}\p{Cf}\p{DI}]/gu
const DROP_KEEP_SYNTAX_RE = /(?![\x07\x1b\x90\x98\x9b-\x9f])[\p{Cc}\p{Cf}\p{DI}]/gu

// Repeat until stable: removing one sequence (or an interleaved control) can complete another.
function stripAnsi(s: string): string {
  let cur = ''
  let next = s
  while (next !== cur) {
    cur = next
    next = cur.replace(DROP_KEEP_SYNTAX_RE, '').replace(ANSI_SEQ_RE, '')
  }
  return cur
}

const foldText = (s: string) => stripAnsi(stripAnsi(s).normalize('NFKC')).replace(DROP_RE, '')
const foldPlain = (s: string) => s.normalize('NFKC').replace(DROP_RE, '')

// Fail closed if EITHER reading names holdout: stripping a sequence must never hide a marker.
const textMentionsHoldout = (s: string) => HOLDOUT_RE.test(foldText(s)) || HOLDOUT_RE.test(foldPlain(s))

export function mentionsHoldout(v: unknown, depth = 0): boolean {
  if (v == null || typeof v === 'boolean') return false
  if (typeof v === 'string' || typeof v === 'number' || typeof v === 'bigint') return textMentionsHoldout(String(v))
  if (depth > 6) return true
  if (Array.isArray(v)) return v.some((x: unknown) => mentionsHoldout(x, depth + 1))
  if (typeof v === 'object') return Object.entries(v).some(([k, x]: [string, unknown]) => mentionsHoldout(k, depth + 1) || mentionsHoldout(x, depth + 1))
  return false
}

// Host paths and Hermes markers in a public check name (`trail/gate_snapshots.py` `_HOST_PATH_RE`).
export const HOST_PATH_RE = /(?:^|[\s"'=([:,])(?:\/[\w.~-]|~\/|[A-Za-z]:[\\/])|\\|\.\.|\.hermes|hermes[_-]home|plugin-data/i

// A host-path evidence value (`vocabulary.is_host_path_value`): rooted at `/`, `~/`, `~\` or a drive, naming a
// Hermes marker, or holding a host-rooted token. Narrower than HOST_PATH_RE so `...`, `a..b` and `GET /cards` survive.
const HOST_ROOTED_START_RE = /^(?:\/|~\/|~\\|[A-Za-z]:[\\/])/
const HERMES_MARKER_RE = /\.hermes|hermes_home|hermes-home|plugin-data/i
const HOST_ROOTED_TOKEN_RE = /(?:^|[\s"'=([:,`])(?:\/(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes)\/|~\/|[A-Za-z]:\\)/

export const isHostPathValue = (v: unknown): boolean =>
  typeof v === 'string' && (HOST_ROOTED_START_RE.test(v.trim()) || HERMES_MARKER_RE.test(v) || HOST_ROOTED_TOKEN_RE.test(v))

/** `v` with every object entry / array element whose string value `isHostPathValue` omitted, at any depth
 *  (`vocabulary.scrub_host_paths`); every other value passes through. */
export function stripHostPaths(v: unknown): unknown {
  if (Array.isArray(v)) return v.filter(x => !isHostPathValue(x)).map(stripHostPaths)
  if (!isPlainRecord(v)) return v
  const out: Record<string, unknown> = {}
  // An own data property, as JSON.parse makes it: assigning an own `__proto__` key would replace the prototype.
  for (const [k, x] of Object.entries(v)) if (!isHostPathValue(x)) Object.defineProperty(out, k, { value: stripHostPaths(x), enumerable: true, writable: true, configurable: true })
  return out
}

// Evidence as displayed: holdout-tainted entries and host-path leaves dropped (dropping leaves keeps a JSON value JSON).
export const safeEvidence = <T>(e: Readonly<Record<string, T>>): Record<string, T> =>
  stripHostPaths(Object.fromEntries(Object.entries(e).filter(([k, v]) => !mentionsHoldout(k) && !mentionsHoldout(v)))) as Record<string, T>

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

export const stripTag = (t: unknown) => String(t || '').replace(/^(?:\s*\[[^\]]+\])+\s*/, '')

// An external link the Desktop may render or open: literally `https://` + non-whitespace, parsing as an `https:`
// URL with a host, no userinfo and no holdout reference (raw or canonical); returned as the parser's normalized href (else null).
const HTTPS_PREFIX_RE = /^https:\/\/\S+$/i

export function safeHttpsUrl(raw: unknown): string | null {
  if (typeof raw !== 'string' || !HTTPS_PREFIX_RE.test(raw) || mentionsHoldout(raw)) return null
  let url: URL
  try {
    url = new URL(raw)
  } catch {
    return null
  }
  const clean = url.protocol === 'https:' && url.username === '' && url.password === '' && url.hostname !== ''
  // Canonicalization can decode a hidden reference (`%68oldout` -> `holdout`), so the returned href is re-checked.
  return clean && !mentionsHoldout(url.href) ? url.href : null
}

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
