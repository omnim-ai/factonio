import type { MouseEvent, ReactNode } from 'react'
import { pageHref } from '../../api/routes'
import { host } from '../../api/runtime'
import { plural } from '../../pure/formatters'

/** `↗`: the one in-app navigation glyph (the link changes the main canvas). */
const ARROW = <span className="fc2-nav-arrow" aria-hidden="true">{'\u2197'}</span>

/** An in-app link: a real `href` for the URL scheme, followed through `host.navigate` (then `onNavigate`). */
export function NavLink({ href, className = 'fc2-nav-link', arrow = true, label, current = false, onNavigate, children }: {
  href: string; className?: string; arrow?: boolean; label?: string; current?: boolean; onNavigate?: () => void; children: ReactNode
}) {
  const go = (e: MouseEvent) => {
    e.preventDefault()
    host.navigate(href)
    onNavigate?.()
  }
  return <a className={className} href={href} aria-label={label} title={label} aria-current={current ? 'page' : undefined} onClick={go}>
    {children}
    {arrow ? ARROW : null}
  </a>
}

/** The quiet "N audit findings ↗" link to Ledger → Flagged (scoped to `workstream` when given); nothing at zero. */
export function AuditLink({ count, workstream = null }: { count: number | undefined; workstream?: string | null }) {
  if (count === undefined || count <= 0) return null
  return <NavLink href={pageHref({ tab: 'ledger', preset: 'flagged', workstream })} className="fc2-nav-link fc2-audit-link">
    {plural(count, 'audit finding', 'audit findings')}
  </NavLink>
}
