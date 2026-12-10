import type { MouseEvent, ReactNode } from 'react'
import { host } from '../../api/runtime'

/** `↗`: the one in-app navigation glyph (the link changes the main canvas). */
const ARROW = <span className="fc2-nav-arrow" aria-hidden="true">{'\u2197'}</span>

/** An in-app link: a real `href` for the URL scheme, followed through `host.navigate` (then `onNavigate`). */
export function NavLink({ href, className = 'fc2-nav-link', arrow = true, onNavigate, children }: { href: string; className?: string; arrow?: boolean; onNavigate?: () => void; children: ReactNode }) {
  const go = (e: MouseEvent) => {
    e.preventDefault()
    host.navigate(href)
    onNavigate?.()
  }
  return <a className={className} href={href} onClick={go}>
    {children}
    {arrow ? ARROW : null}
  </a>
}
