import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery } from '../../api/live'
import { pageHref } from '../../api/routes'
import { CapabilityGate } from '../../components/Capability'
import { NavLink } from '../rail/NavLink'
import { PolicySection } from '../repos/PolicySection'
import { DesktopTest } from './DesktopTest'

/** Settings → Plugins → Factonio: the page `Settings` tab's Factory policy & Doctor section, plus `Repositories ↗`,
 * under the independent Desktop test. */
export function SettingsPage({ ctx }: { ctx: PluginContext }) {
  const { status } = useStatusQuery(ctx)
  return <div className="fc2-root fc2-settings">
    <DesktopTest key="desktop-test" ctx={ctx} />
    <div key="policy" className="fc2-repos-tab" data-section="policy">
      <div key="nav" className="fc2-repos-nav">
        <h2 key="t" className="fc2-view-title">{'Factory policy & Doctor'}</h2>
        <NavLink key="repos" href={pageHref({ tab: 'settings' })}>{'Repositories'}</NavLink>
      </div>
      <CapabilityGate key="policy" status={status} requires={['v2_policy']} surface="Factory policy & Doctor">
        {() => <PolicySection ctx={ctx} />}
      </CapabilityGate>
    </div>
  </div>
}
