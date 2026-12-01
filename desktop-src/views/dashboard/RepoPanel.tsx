import type { ReactNode } from 'react'

// A full-width Repositories panel (editor or harness audit) below the scrolling table, headed by
// its target repository so it stays identifiable away from the row that opened it.
export function RepoPanel({ kind, label, slug, panel, children }: { kind: string; label: string; slug: string; panel: 'editor' | 'audit'; children: ReactNode }) {
  return <div className={panel === 'editor' ? 'fc-repo-panel fc-repo-ed' : 'fc-repo-panel fc-au-panel'} data-panel={panel} data-slug={slug} data-editing={panel === 'editor' ? 'true' : undefined}>
    <div key="h" className="fc-repo-panel-h">
      <span key="k" className="fc-repo-panel-k">{kind}</span>
      <span key="t" className="fc-repo-panel-t" data-field="panel-repo" title={label}>{label}</span>
    </div>
    {children}
  </div>
}
