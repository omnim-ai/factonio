// The Active list of `Work` (`GET /v2/work/active`): Needs you, then In progress, as two-line rows, then the quiet counted
// folds. Every Workstream is one row; a row selects it. Groups, order and words are served.
import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import { parseV2Error } from '../../api/v2'
import { Disclosure } from '../../components/Disclosure'
import type { GlyphKind } from '../../components/Glyph'
import { ScreenState } from '../../components/ScreenState'
import { plural } from '../../pure/formatters'
import type { WorkActiveResponse, WorkRowV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { Tone, shortAge } from '../inbox/text'
import { AuditLink } from '../rail/NavLink'
import type { ActiveIndex, Section } from './data'
import { rowDomId } from './panes'

/** The folds the owner opened or closed; one never touched is open only while it holds the picked row. */
export type Folds = Readonly<Record<string, boolean>>

const FOLDS = [['finished', 'Finished, not marked Done'], ['idle', 'No activity for 14 days'], ['maintenance', 'Maintenance']] as const

interface Look { readonly tone: string; readonly kind: GlyphKind }
const QUIET: Look = { tone: 'muted', kind: 'clock' }
const LOOKS: Readonly<Record<string, Look>> = {
  in_progress: { tone: 'info', kind: 'running' }, attention: { tone: 'bad', kind: 'x' }, done: { tone: 'muted', kind: 'check' },
}

function lookOf(row: WorkRowV2, one: boolean): Look {
  if (row.decision_count > 0) return { tone: 'warn', kind: 'dia' }
  if (one) return { tone: 'muted', kind: 'check' }
  if (row.paused === true) return { tone: 'muted', kind: 'pause' }
  return LOOKS[row.status ?? ''] ?? QUIET
}

const Age = ({ ms }: { ms: number | null }) => <span className="fc2-wrow-n">
  <span key="a" className="fc2-sr-only">{ms === null ? 'Age unknown' : 'Age '}</span>
  {ms === null ? null : shortAge(ms)}
</span>

const Progress = ({ of }: { of: WorkRowV2['progress'] }) => (of === null ? null
  : <span className="fc2-wrow-n">{`${of.done}/${of.total}`}<span className="fc2-sr-only">{' Units settled'}</span></span>)

/** The Repository's own name; the detail and the filter show its owner too. */
const repoName = (repo: string | null): string => repo?.split('/').at(-1) || 'No Repository'

interface RowsProps { readonly current: string | null; readonly onPick: (row: WorkRowV2) => void }

function Row({ row, current, onPick, one }: RowsProps & { row: WorkRowV2; one: boolean }) {
  const look = lookOf(row, one)
  return <li>
    <button type="button" id={rowDomId(row.id)} className="fc2-wrow" data-action="pick-row" data-row={row.id} data-one={one ? 'true' : undefined} title={row.title}
      aria-current={current === row.id ? 'true' : undefined} onClick={() => onPick(row)}>
      <Tone key="g" tone={look.tone} kind={look.kind} label={row.status_label} />
      <span key="t" className="fc2-wrow-title">{row.title}</span>
      {one ? <span key="s" className="fc2-wrow-sub">{row.summary}</span> : null}
      <Age key="a" ms={row.created_ms} />
      {one ? null : <span key="s" className="fc2-wrow-sub">{[repoName(row.repo), row.summary].join(' \u00b7 ')}</span>}
      {one ? null : <Progress key="p" of={row.progress} />}
    </button>
  </li>
}

const Rows = ({ rows, one = false, ...rest }: RowsProps & { rows: readonly WorkRowV2[]; one?: boolean }) =>
  <ul className="fc2-wrows">{rows.map(r => <Row key={r.id} row={r} one={one} {...rest} />)}</ul>

function Group({ id, title, note, rows, ...rest }: RowsProps & { id: string; title: string; note: string; rows: readonly WorkRowV2[] }) {
  if (rows.length === 0) return null
  return <section className="fc2-wgroup" aria-labelledby={`fc2-wk-${id}`} data-section={id}>
    <h3 key="h" id={`fc2-wk-${id}`} className="fc2-wgroup-head">{title}<span className="fc2-sec-note">{` ${note}`}</span></h3>
    <Rows key="r" rows={rows} {...rest} />
  </section>
}

const counted = (s: Section): string => `${s.rows.length} \u00b7 ${plural(s.decisions, 'decision', 'decisions')}`

function Calm({ index, repo }: { index: ActiveIndex; repo: string | null }) {
  const none = index.all === 0 && index.active === 0
  const moving = index.group('in_progress').rows.length
  return <div className="fc2-calm" data-empty="work" role="status">
    <h3 key="h" className="fc2-calm-title">{repo === null ? 'Nothing needs you' : 'Nothing needs you in this Repository'}</h3>
    <p key="p" className="fc2-help">{none ? 'There are no Workstreams here yet. Start one from a chat; it appears here at once.' : `${plural(moving, 'Workstream is', 'Workstreams are')} in progress.`}</p>
  </div>
}

interface ListProps extends RowsProps {
  readonly index: ActiveIndex
  readonly repo: string | null
  readonly folds: Folds
  readonly onFold: (kind: string, open: boolean) => void
  /** The current row was picked, not just shown by default. */
  readonly picked: boolean
}

function Fold({ kind, title, rows, folds, onFold, picked, ...rest }: Omit<ListProps, 'index' | 'repo'> & { kind: string; title: string; rows: readonly WorkRowV2[] }) {
  if (rows.length === 0) return null
  const open = folds[kind] ?? (picked && rows.some(r => r.id === rest.current))
  return <section className="fc2-wfold" data-section={kind}>
    <Disclosure id={`fc2-wk-${kind}`} open={open} onToggle={() => onFold(kind, !open)}
      summary={<><span key="t" className="fc2-wfold-title">{title}</span><span key="n" className="fc2-wrow-n">{String(rows.length)}</span></>}>
      {kind === 'finished' ? <p key="w" className="fc2-help fc2-wfold-why">{'Their Changes have settled. They stay open until marked Done.'}</p> : null}
      <Rows key="r" rows={rows} one={kind === 'finished'} {...rest} />
    </Disclosure>
  </section>
}

function Groups({ index, repo, folds, onFold, picked, ...rest }: ListProps) {
  const needs = index.group('needs_you')
  const moving = index.group('in_progress').rows
  return <>
    {index.partial ? <p key="partial" className="fc2-note" role="status" data-part="partial">{'Some facts could not be read. Work that may be finished or quiet stays under In progress.'}</p> : null}
    {needs.rows.length === 0 ? <Calm key="calm" index={index} repo={repo} /> : <Group key="need" id="needs-you" title="Needs you" note={counted(needs)} rows={needs.rows} {...rest} />}
    <Group key="outside" id="outside" title="Needs you, Repository unknown" note={`${counted(index.outside)}, outside this filter`} rows={index.outside.rows} {...rest} />
    <Group key="moving" id="in-progress" title="In progress" note={String(moving.length)} rows={moving} {...rest} />
    <div key="folds" className="fc2-wfolds">
      {FOLDS.map(([kind, title]) => <Fold key={kind} kind={kind} title={title} rows={index.group(kind).rows} folds={folds} onFold={onFold} picked={picked} {...rest} />)}
    </div>
  </>
}

/** Why the index cannot be shown, or be shown fresh, with the way to read it again. */
function ReadFailed({ query, repo, onAll }: { query: UseQueryResult<WorkActiveResponse>; repo: string | null; onAll: () => void }) {
  const { message } = parseV2Error(query.error)
  return <div className="fc2-state" data-state="error" role="alert" data-part="list-error">
    <p key="m" className="fc2-state-msg">{query.data === undefined ? message : `Could not refresh the list: ${message}`}</p>
    <button key="r" type="button" className="fc2-btn" data-action="retry-read" onClick={() => { void query.refetch() }}>{'Retry'}</button>
    {repo === null ? null : <button key="a" type="button" className="fc2-link" data-action="all-repositories" onClick={onAll}>{'Show all repositories'}</button>}
  </div>
}

export function ActiveList({ ctx, query, paused, index, onAll, ...rest }: Omit<ListProps, 'index'> & {
  ctx: PluginContext; query: UseQueryResult<WorkActiveResponse>; paused: boolean; index: ActiveIndex | null; onAll: () => void
}) {
  const audits = useGlobalInbox(ctx).inbox.data?.summary.audit_count
  return <>
    {query.isError ? <ReadFailed key="err" query={query} repo={rest.repo} onAll={onAll} /> : null}
    {query.isError && index === null ? null : <ScreenState key="s" query={{ data: index ?? undefined, isError: false, error: null }} paused={paused}>
      {shown => <Groups index={shown} {...rest} />}
    </ScreenState>}
    <AuditLink key="audit" count={audits} />
  </>
}
