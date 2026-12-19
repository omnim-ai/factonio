import type { PluginContext } from '@hermes/plugin-sdk'
import { actionId } from '../../api/actions'
import { postHarnessAudit } from '../../api/repos'
import type { HarnessAuditResult } from '../../api/repos'
import { usePendingLocks } from '../../api/locks'
import { useQueryClient, useState } from '../../api/runtime'
import { parseV2Error, v2Key } from '../../api/v2'
import { ActionControl } from '../../components/ActionControl'
import { Glyph } from '../../components/Glyph'
import { KeyValue } from '../../components/KeyValue'
import { fmtAgo, plural } from '../../pure/formatters'
import type { RepoHarnessV2, RepoV2 } from '../../types/api.generated'

export const AUDIT_NOTE = 'Opening this drawer changes nothing. Run audit re-checks the commands now and adds one Harness audit row to the Ledger.'

const DIGEST_SHOWN = 12

function Digest({ value }: { value: string | null }) {
  if (value === null) return <span className="fc2-help">{'None'}</span>
  return <code className="fc2-mono" title={value}>{value.length > DIGEST_SHOWN ? `${value.slice(0, DIGEST_SHOWN)}…` : value}</code>
}

function approvalText(h: RepoHarnessV2): string {
  if (h.approved_by === null && h.approved_at === null) return 'No approval recorded'
  const ago = fmtAgo(h.approved_at)
  return ['Approved', h.approved_by === null ? '' : `by ${h.approved_by}`, ago].filter(Boolean).join(' ')
}

/** The served approved digests, sorted (null: an older backend serves none, so only the singular detail shows). */
function servedDigests(h: RepoHarnessV2): readonly string[] | null {
  const served: unknown = h.approved_digests
  return Array.isArray(served) ? served.filter((d): d is string => typeof d === 'string') : null
}

/** Every approved digest, each in full on hover, apart from the live digest (marked where they are equal). */
function ApprovedDigests({ harness }: { harness: RepoHarnessV2 }) {
  const digests = servedDigests(harness)
  if (digests === null) return null
  return <div className="fc2-drawer-sec" data-part="approved-digests">
    <h5 key="h" className="fc2-drawer-sub">{`Approved digests · ${digests.length}`}</h5>
    {digests.length === 0
      ? <p key="n" className="fc2-help">{'No approved digests.'}</p>
      : <ul key="l" className="fc2-digests" aria-label="Approved digests">
          {digests.map(d => <li key={d} data-live={d === harness.live_digest ? 'true' : 'false'}>
            <Digest key="d" value={d} />{d === harness.live_digest ? ' · live' : ''}
          </li>)}
        </ul>}
  </div>
}

function CommandList({ commands }: { commands: readonly string[] }) {
  if (commands.length === 0) return <p className="fc2-help">{'No harness commands.'}</p>
  return <ul className="fc2-cmds">{commands.map(c => <li key={c}><code className="fc2-mono">{c}</code></li>)}</ul>
}

/** The live commands that differ from the approved set: `+` added, `−` removed. */
function CommandDiff({ harness }: { harness: RepoHarnessV2 }) {
  const rows = [
    ...harness.added_commands.map(c => ({ op: 'added', sign: '+', c })),
    ...harness.removed_commands.map(c => ({ op: 'removed', sign: '−', c })),
  ]
  if (rows.length === 0) return null
  return <div className="fc2-diff" role="group" aria-label="Harness command diff">
    <p key="h" className="fc2-diff-h">{`${plural(rows.length, 'command change', 'command changes')} since the approval`}</p>
    <ul key="l" className="fc2-diff-l">
      {rows.map(r => <li key={`${r.op}:${r.c}`} data-op={r.op}>
        <span key="s" className="fc2-diff-sign" aria-label={r.op}>{r.sign}</span>
        <code key="c" className="fc2-mono">{r.c}</code>
      </li>)}
    </ul>
  </div>
}

type AuditState = { s: 'idle' } | { s: 'done'; result: HarnessAuditResult } | { s: 'error'; message: string }

function auditLine(state: AuditState) {
  if (state.s === 'done') {
    const text = state.result.drifted === true ? 'Audit recorded in the Ledger: the harness has drifted.' : 'Audit recorded in the Ledger: no drift found.'
    return <p className="fc2-help" role="status" data-audit="done">{text}</p>
  }
  if (state.s === 'error') return <p className="fc2-err" role="alert" data-audit="error">{state.message}</p>
  return null
}

/** "Run audit": the only request this drawer makes, single-flight per repository across drawer close / reopen and tabs. */
function RunAudit({ ctx, slug }: { ctx: PluginContext; slug: string }) {
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, 'harness-audit')
  const [state, setState] = useState<AuditState>({ s: 'idle' })
  const run = async () => {
    if (!locks.claim(slug)) return
    setState({ s: 'idle' })
    try {
      const result = await postHarnessAudit(ctx, slug)
      setState({ s: 'done', result: result ?? {} })
      client.invalidateQueries({ queryKey: v2Key('trail') }).catch(() => undefined)
    } catch (err) {
      setState({ s: 'error', message: parseV2Error(err).message })
    } finally {
      locks.release(slug)
    }
  }
  const busy = locks.has(slug)
  return <div className="fc2-audit">
    <div key="row" className="fc2-audit-row">
      <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="run-audit" disabled={busy} aria-busy={busy ? 'true' : 'false'} onClick={() => { void run() }}>
        {busy ? 'Auditing…' : 'Run audit'}
      </button>
      <span key="n" className="fc2-help">{AUDIT_NOTE}</span>
    </div>
    {auditLine(state)}
  </div>
}

/**
 * Read-only harness status from the already-loaded `GET /v2/repos` snapshot: opening it sends nothing.
 * Approve / revoke are the served `harness.actions[]`; "Run audit" is a separate explicit control.
 */
export function HarnessDrawer({ ctx, repo, name, onClose }: { ctx: PluginContext; repo: RepoV2; name: string; onClose: () => void }) {
  const h = repo.harness
  return <section className="fc2-drawer" data-drawer="harness" aria-label={`Harness status for ${name}`}>
    <div key="head" className="fc2-drawer-head">
      <h4 key="t" className="fc2-drawer-t">{'Harness status · read-only'}</h4>
      <button key="x" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost" data-action="close-harness" onClick={onClose}>{'Close'}</button>
    </div>
    {h.approved || h.reason === null ? null : <p key="why" className="fc2-note" data-tone="warn"><Glyph kind="dia" />{` ${h.reason}`}</p>}
    <KeyValue key="kv" rows={[
      ['Approval', approvalText(h)],
      ['Live digest', <Digest key="l" value={h.live_digest} />],
      ['Approved digest', <Digest key="a" value={h.approved_digest} />],
    ]} />
    <ApprovedDigests key="digests" harness={h} />
    <div key="cmds" className="fc2-drawer-sec">
      <h5 key="h" className="fc2-drawer-sub">{`Commands · ${h.commands.length}`}</h5>
      <CommandList key="l" commands={h.commands} />
    </div>
    <CommandDiff key="diff" harness={h} />
    {h.actions.length === 0 ? null : <div key="acts" className="fc2-drawer-acts">
        {h.actions.map(a => <ActionControl key={actionId(a)} ctx={ctx} action={a} />)}
      </div>}
    <RunAudit key="audit" ctx={ctx} slug={repo.slug} />
  </section>
}
