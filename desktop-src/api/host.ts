import type { HostComposer, PluginContext } from '@hermes/plugin-sdk'
import { formatReplyPrompt } from '../pure/barrier'
import { PANE_ID, ROUTE_PATH } from '../pure/constants'
import type { Card } from '../types/domain'
import { host, useState } from './runtime'

export const prefersReducedMotion = () => {
  try { return !!globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches } catch { return false }
}

// `?tenant=` from the hash route (`#/factonio?tenant=…`) or the plain search string.
export function routeQueryParam(name: string) {
  try {
    const loc = globalThis.location
    const hash = String(loc?.hash || '')
    const q = hash.includes('?') ? hash.slice(hash.indexOf('?') + 1) : String(loc?.search || '').replace(/^\?/, '')
    return new URLSearchParams(q).get(name) || null
  } catch {
    return null
  }
}

// ---------------------------------------------------------------------------
// Factonio sidebar tab (right sidebar, docked in the Files tab strip).
// Pure derivation helpers are ported 1:1 from the approved Phase 1b design
// (design/preview.html) and reuse fmtDur / formatPhaseModelLabel above.
// ---------------------------------------------------------------------------

export function revealSidebar() {
  if (typeof host.revealPane === 'function') host.revealPane(PANE_ID)
  else host.navigate(ROUTE_PATH)
}

export function openExternalUrl(ctx: PluginContext, url: string) {
  const fallback = () => {
    try { globalThis.window?.open?.(url, '_blank', 'noopener,noreferrer') } catch { /* ignore */ }
  }
  if (typeof ctx?.os?.openExternal === 'function') {
    Promise.resolve()
      .then(() => ctx.os.openExternal(url))
      .then(ok => { if (ok === false) fallback() }, fallback)
  } else {
    fallback()
  }
}

// ctx.os clipboard door (feature-detected); a throw or an explicit `false` means not copied.
async function writeOsClipboard(ctx: PluginContext, text: string) {
  try {
    return typeof ctx?.os?.writeClipboard === 'function' ? (await ctx.os.writeClipboard(text)) !== false : false
  } catch { return false }
}

async function writeNavigatorClipboard(text: string) {
  try {
    const clip = globalThis.navigator?.clipboard
    if (typeof clip?.writeText === 'function') {
      await clip.writeText(text)
      return true
    }
  } catch { /* not copied */ }
  return false
}

export async function copyText(ctx: PluginContext, text: string, what: string) {
  const ok = (await writeOsClipboard(ctx, text)) || (await writeNavigatorClipboard(text))
  host.notify(ok ? { kind: 'info', message: `Copied ${what}` } : { kind: 'error', message: `Failed to copy ${what}` })
  return ok
}

export const copyCardId = (ctx: PluginContext, id: string) => copyText(ctx, id, 'card ID')

type MaybeComposer = Partial<HostComposer> | null | undefined

// insertText first, then setDraft; a throw from either leaves the prompt unplaced.
async function placeInComposer(composer: MaybeComposer, text: string) {
  let placed = false
  try {
    if (typeof composer?.insertText === 'function') placed = (await composer.insertText(null, text, { mode: 'block' })) === true
    if (!placed && typeof composer?.setDraft === 'function') placed = (await composer.setDraft(null, text)) === true
  } catch { placed = false }
  return placed
}

function focusComposer(composer: MaybeComposer) {
  try { if (typeof composer?.focus === 'function') composer.focus(null) } catch { /* focus is best-effort */ }
}

// Clipboard fallback for the reply prompt: ctx.os first, then navigator; any throw means not copied.
async function copyReplyPrompt(ctx: PluginContext, text: string) {
  try {
    let copied = typeof ctx?.os?.writeClipboard === 'function' ? (await ctx.os.writeClipboard(text)) !== false : false
    if (!copied && typeof globalThis.navigator?.clipboard?.writeText === 'function') {
      await globalThis.navigator.clipboard.writeText(text)
      copied = true
    }
    return copied
  } catch { return false }
}

// Prefill + focus the active composer (never submits). Falls back to the clipboard with a
// clear notice when this host has no composer draft API or no composer is mounted.
export async function replyInChat(ctx: PluginContext, card: Card) {
  const text = formatReplyPrompt(card)
  const composer: MaybeComposer = host.composer
  if (await placeInComposer(composer, text)) {
    focusComposer(composer)
    return 'composer'
  }
  const copied = await copyReplyPrompt(ctx, text)
  host.notify(copied
    ? { kind: 'info', message: 'No chat composer is open; copied the reply prompt. Paste it into the thread.' }
    : { kind: 'error', message: 'No chat composer is open and the reply prompt could not be copied.' })
  return copied ? 'clipboard' : 'failed'
}

const isAllowedChoice = (v: unknown, allowed: readonly string[]): v is string => typeof v === 'string' && allowed.includes(v)

// Scope + filters persist through the curated ctx.storage door (feature-detected).
export function usePersistedChoice<F extends string | null>(ctx: PluginContext, key: string, allowed: readonly string[], fallback: F) {
  const storage = ctx?.storage
  const [value, setValue] = useState<string | F>(() => {
    let v: unknown = fallback
    try {
      if (typeof storage?.get === 'function') v = storage.get<unknown>(key, fallback)
    } catch {
      v = fallback
    }
    if (v === fallback) return fallback
    return isAllowedChoice(v, allowed) ? v : fallback
  })
  const update = (next: string) => {
    setValue(next)
    try {
      if (typeof storage?.set === 'function') storage.set(key, next)
    } catch { /* storage is best-effort */ }
  }
  return [value, update] as const
}
