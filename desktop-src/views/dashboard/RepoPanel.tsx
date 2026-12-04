import type { ReactNode } from 'react'

// A full-width Repositories panel (editor or harness audit) below the scrolling table. The landmark
// inside it (audit region / editor form) leads with RepoPanelHead so it names its target repository
// away from the row that opened it.
export function RepoPanel({ slug, panel, children }: { slug: string; panel: 'editor' | 'audit'; children: ReactNode }) {
  return <div className={panel === 'editor' ? 'fc-repo-panel fc-repo-ed' : 'fc-repo-panel fc-au-panel'} data-panel={panel} data-slug={slug} data-editing={panel === 'editor' ? 'true' : undefined}>
    {children}
  </div>
}

export function RepoPanelHead({ kind, label, forge }: { kind: string; label: string; forge?: string }) {
  return <div key="repo-h" className="fc-repo-panel-h">
    <span key="k" className="fc-repo-panel-k">{kind}</span>
    <span key="t" className="fc-repo-panel-t" data-field="panel-repo" title={label}>{label}</span>
    {forge ? <span key="f" className="fc-repo-forge" data-field="panel-forge">{forge}</span> : null}
  </div>
}
