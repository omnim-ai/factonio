import { TrailSection } from '../dashboard/TrailSection'
import { useLegacyRepos } from './legacyQueries'
import type { PageTabSpec, TabProps } from './tabSpec'

// Ledger renders the v1 Decisions section unchanged until Unit 4 (`v2-ledger-insights`) replaces it.
export function LedgerTab({ ctx, legacy }: TabProps) {
  const reposQ = useLegacyRepos(ctx)
  return <TrailSection ctx={ctx} reposQ={reposQ} openAuditTick={legacy.openAuditTick} routeWorkstream={legacy.routeWorkstream} />
}

export const LEDGER_TAB: PageTabSpec = { id: 'ledger', label: 'Ledger', shipped: true, Panel: LedgerTab }
