import { ReposSection } from '../dashboard/ReposSection'
import { useLegacyRepos } from './legacyQueries'
import type { PageTabSpec, TabProps } from './tabSpec'

// Repositories & policy renders the v1 Repositories section unchanged until Unit 5 (`v2-repos-policy-settings`).
export function ReposTab({ ctx }: TabProps) {
  const reposQ = useLegacyRepos(ctx)
  return <ReposSection ctx={ctx} reposQ={reposQ} />
}

export const REPOS_TAB: PageTabSpec = { id: 'repos', label: 'Repositories & policy', shipped: true, Panel: ReposTab }
