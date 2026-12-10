import type { MouseEvent, ReactNode } from 'react'
import { host } from '../../api/runtime'

const ARROW = <svg className="fc2-nav-arrow" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3.5 8h9m-3.5-3.5L12.5 8 9 11.5" /></svg>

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
