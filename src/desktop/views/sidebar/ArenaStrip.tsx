import type { PluginContext } from '@hermes/plugin-sdk'
import { invalidateKeys, useAction } from '../../api/queries'
import { useQueryClient } from '../../api/runtime'
import { DiagStrip, ReevalButton, ReevalMessage, stripActs } from '../../components/DiagStrip'
import { Icon } from '../../components/Icons'
import { domSafe } from '../../pure/barrier'
import { WORKSTREAM_SLUG_RE } from '../../pure/constants'
import { ARENA_RUN_ICON, arenaCallout, arenaCounts, arenaRunState, arenaStatusInfo, computeWorkstreamArenas, isCompactArena } from '../../pure/panels'
import { calloutKindLabel } from '../../pure/sidebar'

/** One arena of a workstream, as derived by `computeWorkstreamArenas`. */
type ArenaView = ReturnType<typeof computeWorkstreamArenas>[number]

/** A candidate chip's input (`computeWorkstreamArenas` candidates). */
export interface ArenaCandidateInfo {
  slot?: string | null
  vendor?: string | null
  model?: string | null
  task_id?: string | null
  status?: string | null
  artifact_ready?: boolean | null
}

/** The judge chip's input (`computeWorkstreamArenas` judge). */
export interface ArenaJudgeInfo {
  task_id?: string | null
  status?: string | null
  vendor?: string | null
  model?: string | null
  cross_vendor?: boolean | null
}

/** `POST /arenas/evaluate` body. */
interface ArenaEvaluateBody {
  arena_id: ArenaView['arena_id']
  workstream?: string
}

export function ArenaCandidateChip({ cand }: { cand: ArenaCandidateInfo }) {
  const run = arenaRunState(cand.status, cand.artifact_ready)
  const label = [cand.slot, cand.model].filter(Boolean).join(' · ') || 'candidate'
  return <span className="fc-sb-vendor" data-run={run || undefined} title={`${label}: ${cand.status || 'queued'}${cand.artifact_ready === true ? ', artifact ready' : ''}`}>
    <Icon key="i" name={ARENA_RUN_ICON[String(run)] || 'queued'} size={10} />
    {cand.vendor || 'unknown'}
  </span>
}

const arenaCrossText = (cross: boolean | null | undefined) => (cross === true ? ', cross-vendor' : cross === false ? ', same vendor as a candidate' : '')

function arenaJudgeGlyph(judge: ArenaJudgeInfo | null | undefined, run: string | null) {
  const glyph = judge?.task_id ? (run === 'done' ? 'check' : ARENA_RUN_ICON[String(run)] || 'queued') : 'pending'
  return judge?.cross_vendor === false ? 'attention' : glyph
}

function arenaJudgeTitle(judge: ArenaJudgeInfo | null | undefined) {
  return `Judge${judge?.model ? ` · ${judge.model}` : ''}: ${judge?.task_id ? judge.status || 'queued' : 'not spawned yet'}${arenaCrossText(judge?.cross_vendor)}`
}

export function ArenaJudgeChip({ judge }: { judge: ArenaJudgeInfo | null | undefined }) {
  const run = judge?.task_id ? arenaRunState(judge.status, null) : null
  const cross = judge?.cross_vendor
  return <span className="fc-sb-vendor" data-role="judge" data-cross={cross == null ? undefined : String(cross)} data-run={run || undefined} title={arenaJudgeTitle(judge)}>
    <Icon key="i" name={arenaJudgeGlyph(judge, run)} size={10} />
    {judge?.vendor ? `judge · ${judge.vendor}` : 'judge'}
  </span>
}

function arenaEvaluateBody(a: Pick<ArenaView, 'arena_id' | 'workstream'>) {
  const body: ArenaEvaluateBody = { arena_id: a.arena_id }
  if (typeof a.workstream === 'string' && WORKSTREAM_SLUG_RE.test(a.workstream)) body.workstream = a.workstream
  return body
}

function arenaJudgeLabel(judge: ArenaJudgeInfo | null | undefined) {
  return judge
    ? ` Judge ${judge.vendor || 'unknown'} ${judge.task_id ? judge.status || 'queued' : 'not spawned'}${arenaCrossText(judge.cross_vendor)}.`
    : ' No judge yet.'
}

// Screen-reader label for the whole strip.
export function arenaStripLabel(a: ArenaView) {
  const st = arenaStatusInfo(a)
  const cnt = arenaCounts(a)
  const judgeLabel = arenaJudgeLabel(a.judge)
  const on = a.target ? ` on ${a.target}` : ''
  return a.legacy
    ? `Arena${on}: rebuilt from cards. ${cnt.k} of ${cnt.n} candidate cards done.${judgeLabel}`
    : `Arena${on}: ${st.label}. ${cnt.k} of ${cnt.n} candidate artifacts ready.${judgeLabel}`
}

function arenaStripSummary(a: ArenaView) {
  const cnt = arenaCounts(a)
  const judge = a.judge
  return [a.target, `${cnt.n} ${cnt.n === 1 ? 'candidate' : 'candidates'}`, cnt.text, judge?.vendor ? `judge ${judge.vendor}` : null].filter(Boolean).join(' · ')
}

function arenaCalloutRow(a: ArenaView) {
  const co = arenaCallout(a)
  return co
    ? <div key="co" className="fc-sb-callout" data-tone={co.tone} data-kind={co.kind} role="note">
      <Icon key="i" name="attention" />
      <span key="b" className="fc-sb-callout-body" title={co.title}>
        <span key="k" className="fc-sb-kind">{calloutKindLabel(co.kind)}</span>
        {co.text}
      </span>
    </div>
    : null
}

/** The single-flight `POST /arenas/evaluate` of one arena; `canEval` only for a well-formed `ar_*` id. */
export function useArenaRecheck(ctx: PluginContext, a: Pick<ArenaView, 'arena_id' | 'workstream'>) {
  const queryClient = useQueryClient()
  const [action, run] = useAction()
  const canEval = !!ctx && /^ar_[0-9a-f]+$/i.test(String(a.arena_id || ''))
  const reeval = () => run(async () => {
    const body = arenaEvaluateBody(a)
    const res = await ctx.rest<unknown>('/arenas/evaluate', { method: 'POST', body })
    invalidateKeys(queryClient, [['factonio', 'cards']])
    return res
  })
  return { action, reeval, canEval }
}

export function ArenaStrip({ ctx, arena: a }: { ctx: PluginContext; arena: ArenaView }) {
  const { action, reeval, canEval } = useArenaRecheck(ctx, a)
  const st = arenaStatusInfo(a)
  const judge = a.judge
  const label = arenaStripLabel(a)
  const summary = arenaStripSummary(a)
  return <DiagStrip className="fc-sb-panel fc-sb-strip fc-sb-arena" label={label} data={{ 'data-arena': a.arena_id, 'data-status': a.status || (a.legacy ? 'legacy' : '') }} tone={st.tone === 'reject' ? 'reject' : undefined} compact={isCompactArena(a)} bodyId={`fc-sb-ar-${domSafe(a.arena_id)}`} kind={<span key="k" className="fc-sb-strip-k fc-sb-arena-k" title={a.title ? `Arena · ${a.title}` : 'Arena'}>
      <Icon key="i" name="arena" size={11} />
      <span key="w" className="fc-sb-arena-word">{'Arena'}</span>
    </span>} summary={summary} tag={<span key="s" className="fc-sb-tag" data-tone={st.tone} title={st.title}>{st.label}</span>}>
    <div key="v" className="fc-sb-vendors" aria-label="Candidates and judge">
      {[
          ...a.candidates.map((c: ArenaCandidateInfo, i: number) => <ArenaCandidateChip key={c.task_id || `c${i}`} cand={c} />),
          <ArenaJudgeChip key="judge" judge={judge} />
        ]}
    </div>
    {arenaCalloutRow(a)}
    {stripActs(canEval ? <ReevalButton key="re" label="arena" state={action} onRun={reeval} /> : null)}
    {canEval ? <ReevalMessage key="msg" state={action} onRun={reeval} what="arena" /> : null}
  </DiagStrip>
}
