import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent } from 'react'
import { navigatePage, pageHref } from '../../api/routes'

const POLICY_ROUTE = { tab: 'repos', section: 'policy' } as const

function openPolicy(e: MouseEvent<HTMLAnchorElement>) {
  e.preventDefault()
  navigatePage(POLICY_ROUTE)
}

/** Settings → Plugins → Factonio: one card pointing at the single home of every Factonio setting. */
export function SettingsPage(_props: { ctx: PluginContext }) {
  return <div className="fc2-root fc2-settings">
    <section className="fc2-card fc2-settings-card" aria-labelledby="fc2-settings-h">
      <h3 key="t" id="fc2-settings-h" className="fc2-card-t">{'Factonio is configured in one place'}</h3>
      <p key="p" className="fc2-sub">{'Global defaults, phase models, the Verification Panel, watchdog timings and environment health live on the Factory policy page, beside each repository’s own policy.'}</p>
      <a key="a" className="fc2-btn fc2-btn--pri" href={pageHref(POLICY_ROUTE)} data-action="open-policy" onClick={openPolicy}>{'Open Factory policy & Doctor'}</a>
    </section>
  </div>
}
