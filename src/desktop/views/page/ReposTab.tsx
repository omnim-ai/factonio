import { useStatusQuery } from '../../api/live'
import { navigatePage, readRoute } from '../../api/routes'
import { useEffect, useState } from '../../api/runtime'
import { CapabilityGate } from '../../components/Capability'
import { Seg } from '../../components/Seg'
import { PolicySection } from '../repos/PolicySection'
import { ReposList } from '../repos/ReposList'
import type { PageTabSpec, TabProps } from './tabSpec'

type Section = 'list' | 'policy'

const SECTIONS = [{ value: 'list', label: 'Repositories' }, { value: 'policy', label: 'Factory policy & Doctor' }] as const

/**
 * Repositories & policy: `?section=list|policy`; the list's harness drawer is `?repo=<slug>&harness=1`.
 * Route state seeds local state and re-applies on any route change; every change writes the route.
 */
export function ReposTab({ ctx }: TabProps) {
  const route = readRoute()
  const routeSection: Section = route.section ?? 'list'
  const routeDrawer = route.harness ? route.repo : null
  const [section, setSection] = useState<Section>(routeSection)
  const [drawer, setDrawer] = useState<string | null>(routeDrawer)
  useEffect(() => {
    setSection(routeSection)
    setDrawer(routeDrawer)
  }, [routeSection, routeDrawer])
  const { status } = useStatusQuery(ctx)
  const go = (next: Section) => {
    setSection(next)
    setDrawer(null)
    navigatePage({ tab: 'repos', section: next === 'policy' ? 'policy' : null })
  }
  const openDrawer = (slug: string | null) => {
    setDrawer(slug)
    navigatePage(slug === null ? { tab: 'repos' } : { tab: 'repos', repo: slug, harness: '1' })
  }
  return <div className="fc2-repos-tab" data-section={section}>
    <div key="nav" className="fc2-repos-nav">
      <Seg key="seg" label="Section" options={SECTIONS} value={section} onChange={v => go(v === 'policy' ? 'policy' : 'list')} />
      <p key="sub" className="fc2-sub">{section === 'list' ? 'Per-repository policy and harness trust.' : 'Global defaults, models, the Verification Panel, the watchdog and environment health in one place.'}</p>
    </div>
    {section === 'list'
      ? <CapabilityGate key="list" status={status} requires={['v2_repos']} surface="Repositories">
          {() => <ReposList ctx={ctx} drawer={drawer} onDrawer={openDrawer} onPolicy={() => go('policy')} />}
        </CapabilityGate>
      : <CapabilityGate key="policy" status={status} requires={['v2_policy']} surface="Factory policy & Doctor">
          {() => <PolicySection ctx={ctx} />}
        </CapabilityGate>}
  </div>
}

export const REPOS_TAB: PageTabSpec = { id: 'repos', label: 'Repositories & policy', shipped: true, Panel: ReposTab }
