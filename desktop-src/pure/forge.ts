import type { Card } from '../types/domain'
import { barrierStr, isPlainRecord, safeHttpsUrl } from './barrier'

/** A registered repository's forge (`GET /repos` `forge`). */
export type ForgeId = 'github' | 'gitlab' | 'local'

const FORGE_NAMES: Readonly<Record<ForgeId, string>> = { github: 'GitHub', gitlab: 'GitLab', local: 'Local' }

/** The wire `forge`, or null for anything else: an unknown forge is never guessed. */
export const forgeId = (v: unknown): ForgeId | null => (v === 'github' || v === 'gitlab' || v === 'local' ? v : null)

/** Display name of a wire `forge` (`GitLab`), or null when unknown. */
export function forgeName(v: unknown): string | null {
  const id = forgeId(v)
  return id && FORGE_NAMES[id]
}

/** A registered repository's forge as shown on Repositories: `GitLab · gitlab.internal:8443`, `Local`, or
 *  `Unknown forge` when the stored forge is invalid. */
export function repoForgeText(r: { forge?: unknown; host?: unknown } | null | undefined): string {
  const host = barrierStr(r?.host)
  return `${forgeName(r?.forge) ?? 'Unknown forge'}${host ? ` · ${host}` : ''}`
}

/** One remote-forge repository's link base: its forge-provided web `url` (`GET /repos`), never synthesized. */
export interface ForgeLinks {
  forge: 'github' | 'gitlab'
  repo: string
  base: string
}

const LINK_PATHS = { github: { change: 'pull', issue: 'issues' }, gitlab: { change: '-/merge_requests', issue: '-/issues' } } as const

/** The link base of a registered repository; null for the local forge, an unknown forge or a missing / unsafe `url`. */
export function forgeLinks(r: { forge?: unknown; repo?: unknown; url?: unknown } | null | undefined): ForgeLinks | null {
  const forge = forgeId(r?.forge)
  const repo = barrierStr(r?.repo)
  const url = safeHttpsUrl(r?.url)
  if (forge === null || forge === 'local' || !repo || !url) return null
  const base = url.replace(/(?:\.git)?\/*$/, '')
  // The web url must name this very repository, so a stale or foreign url never links its changes.
  return base.toLowerCase().endsWith(`/${repo.toLowerCase()}`) ? { forge, repo, base } : null
}

const isNumber = (n: unknown): n is number => Number.isSafeInteger(n) && (n as number) > 0

/** Link bases of registered repositories keyed by lower-cased slug and path (remote forges only). */
export function forgeLinksBySlug(repos: readonly ({ slug?: unknown; forge?: unknown; repo?: unknown; url?: unknown } | null | undefined)[]): Map<string, ForgeLinks> {
  const out = new Map<string, ForgeLinks>()
  for (const r of repos) {
    const links = forgeLinks(r)
    if (!links) continue
    out.set(links.repo.toLowerCase(), links)
    if (typeof r?.slug === 'string' && r.slug) out.set(r.slug.toLowerCase(), links)
  }
  return out
}

const linkTo = (links: ForgeLinks | null | undefined, kind: 'change' | 'issue', n: unknown) =>
  (links && isNumber(n) ? `${links.base}/${LINK_PATHS[links.forge][kind]}/${n}` : null)

/** Web URL of change `n` (PR / MR) on the repository's own forge, else null. */
export const changeUrl = (links: ForgeLinks | null | undefined, n: unknown) => linkTo(links, 'change', n)

/** Web URL of issue `n` on the repository's own forge, else null. */
export const issueUrl = (links: ForgeLinks | null | undefined, n: unknown) => linkTo(links, 'issue', n)

/** Visible name of change `n`: `MR !n` on GitLab, `PR #n` on GitHub, `Change #n` on an unknown forge. */
export function changeLabel(links: ForgeLinks | null | undefined, n: unknown): string {
  if (links?.forge === 'gitlab') return `MR !${n}`
  return links?.forge === 'github' ? `PR #${n}` : `Change #${n}`
}

// A forge change URL: GitHub `/pull/<n>` or GitLab `/-/merge_requests/<n>` on any host (nested group paths).
const CHANGE_URL_RE = /^https:\/\/[^/\s]+((?:\/[A-Za-z0-9_.-]+){2,}?)\/(?:pull|-\/merge_requests)\/\d+(?:[/?#]\S*)?$/i

/** The repository path a forge change URL names (`group/sub/repo`), else null. */
export function changeUrlRepo(url: unknown): string | null {
  const m = typeof url === 'string' ? CHANGE_URL_RE.exec(url.trim()) : null
  return m ? m[1]!.slice(1) : null
}

/** A card's Change link: `GET /cards` `change.url` (null on the local forge, never replaced), else its `pr.url`. */
export function cardChangeUrl(card: Pick<Card, 'change' | 'pr'> | null | undefined): string | null {
  const change = card?.change
  return safeHttpsUrl(isPlainRecord(change) ? change.url : card?.pr?.url)
}
