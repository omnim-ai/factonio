// The `/factonio` URL scheme (spec "URL scheme"): `?tab=inbox|workstreams|insights|ledger|repos` plus each tab's
// documented parameters. Read through `useRoute` (the reactive `ROUTE` atom), written through `navigatePage`.
import type { InboxItemV2 } from '../types/api.generated'
import { ROUTE_PATH } from '../pure/constants'
import { ROUTE, routeQueryParam } from './host'
import { host, useValue } from './runtime'

export const PAGE_TABS = ['inbox', 'workstreams', 'insights', 'ledger', 'repos'] as const
export type PageTab = (typeof PAGE_TABS)[number]

/** Historical `?tab=` values keep opening their successor tab. */
export const TAB_ALIASES: Readonly<Record<string, PageTab>> = { overview: 'insights', decisions: 'ledger', repositories: 'repos' }

export const INSPECTOR_STAGES = ['framing', 'build', 'mechanical_verification', 'ai_verification', 'merge_gate'] as const
export const LEDGER_PRESETS = ['mine', 'human', 'merges', 'overrides', 'flagged', 'all'] as const
export const LEDGER_REPO_SCOPES = ['all', 'registered', 'other'] as const
export const INSIGHT_RANGES = ['7d', '30d', 'all'] as const
export const REPO_SECTIONS = ['list', 'policy'] as const

/** Every documented `/factonio` query parameter, in the order `pageHref` writes them. */
export const ROUTE_PARAMS = [
  'tab', 'item', 'status', 'ws', 'unit', 'stage', 'preset', 'q', 'repo', 'repo_scope', 'since', 'until', 'workstream',
  'range', 'section', 'harness',
] as const
export type RouteParam = (typeof ROUTE_PARAMS)[number]
export type RouteParams = Partial<Record<RouteParam, string | null | undefined>>

const tabOf = (raw: string | null): PageTab | null => {
  const t = (raw ?? '').trim().toLowerCase()
  if ((PAGE_TABS as readonly string[]).includes(t)) return t as PageTab
  return Object.hasOwn(TAB_ALIASES, t) ? TAB_ALIASES[t] ?? null : null
}

/**
 * The tab to show among the `visible` (shipped) tabs: a known `?tab=` (or alias); else `?workstream=` opens the
 * Ledger scoped to it; else the first visible tab. A tab that is not visible falls through the same way.
 */
export function resolveTab(tabParam: string | null, workstreamParam: string | null, visible: readonly PageTab[]): PageTab | null {
  const tab = tabOf(tabParam)
  if (tab !== null && visible.includes(tab)) return tab
  if ((workstreamParam ?? '').trim() !== '' && visible.includes('ledger')) return 'ledger'
  return visible[0] ?? null
}

const oneOf = <T extends string>(allowed: readonly T[], raw: string | null): T | null =>
  raw !== null && (allowed as readonly string[]).includes(raw) ? raw as T : null

/** The documented route state of the current location; invalid enumerated values read as absent. */
export function readRoute() {
  const p = (name: string, legacy?: string) => routeQueryParam(name, legacy)
  return {
    tab: p('tab'),
    workstream: p('workstream', 'tenant'),
    item: p('item'),
    status: p('status'),
    ws: p('ws'),
    unit: p('unit'),
    stage: oneOf(INSPECTOR_STAGES, p('stage')),
    preset: oneOf(LEDGER_PRESETS, p('preset')),
    q: p('q'),
    repo: p('repo'),
    repo_scope: oneOf(LEDGER_REPO_SCOPES, p('repo_scope')),
    since: p('since'),
    until: p('until'),
    range: oneOf(INSIGHT_RANGES, p('range')),
    section: oneOf(REPO_SECTIONS, p('section')),
    harness: p('harness') === '1',
  }
}
export type Route = ReturnType<typeof readRoute>

/** The documented route state, re-read whenever the route changes (hash change, Back, Forward). */
export function useRoute(): Route {
  useValue(ROUTE)
  return readRoute()
}

/** `/factonio?…` with only documented, non-blank parameters in canonical order. */
export function pageHref(params: RouteParams): string {
  const qs = new URLSearchParams()
  for (const key of ROUTE_PARAMS) {
    const v = params[key]
    if (typeof v === 'string' && v.trim() !== '') qs.set(key, v)
  }
  const s = qs.toString()
  return s ? `${ROUTE_PATH}?${s}` : ROUTE_PATH
}

export const navigatePage = (params: RouteParams): void => host.navigate(pageHref(params))

/**
 * Where an inbox item leads, from its fields alone: a workstream item opens the Inspector (on its unit),
 * `approve_harness` the repo's harness drawer, `audit_finding` the flagged Ledger; anything else its Inbox row.
 */
export function inboxItemHref(item: Pick<InboxItemV2, 'id' | 'kind' | 'workstream' | 'unit_key' | 'repo'>): string {
  if (item.workstream) return pageHref({ tab: 'workstreams', ws: item.workstream, unit: item.unit_key })
  if (item.kind === 'approve_harness' && item.repo) return pageHref({ tab: 'repos', repo: item.repo, harness: '1' })
  if (item.kind === 'audit_finding') return pageHref({ tab: 'ledger', preset: 'flagged' })
  return pageHref({ tab: 'inbox', item: item.id })
}

/** The link rule: an item that needs you opens its Inbox row; anything else opens where you watch it. */
export const itemHref = (item: Pick<InboxItemV2, 'id' | 'kind' | 'workstream' | 'unit_key' | 'repo' | 'needs_you'>): string =>
  (item.needs_you ? pageHref({ tab: 'inbox', item: item.id }) : inboxItemHref(item))
