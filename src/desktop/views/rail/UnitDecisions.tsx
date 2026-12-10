// An open unit's `Decisions` disclosure: closed by default; opening it reads that unit's human Ledger rows from the
// server unit filter (`GET /v2/trail?workstream=&unit=`), newest first, keyset-paged with `Show more`.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery, useV2Query } from '../../api/live'
import { getTrail, v2Key } from '../../api/v2'
import type { TrailQuery } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { Disclosure } from '../../components/Disclosure'
import { ScreenState } from '../../components/ScreenState'
import { fmtAgo } from '../../pure/formatters'
import type { LedgerItem, LedgerResponse } from '../../types/api.generated'
import { useOlderPages } from '../workstreams/data'

/** Rows per page of the rail's unit Decisions. */
export const UNIT_DECISIONS_PAGE = 5

const unitQuery = (workstream: string, unit: string, before?: string): TrailQuery =>
  ({ workstream, unit, preset: 'human', limit: UNIT_DECISIONS_PAGE, ...(before === undefined ? {} : { before }) })

const Row = ({ d }: { d: LedgerItem }) => <li className="fc2-decision" data-id={d.id}>
  <span key="l" className="fc2-decision-label">{d.label}</span>
  <Badge key="r" tone={d.result_tone}>{d.result_label}</Badge>
  <span key="m" className="fc2-help">{`${d.actor} · ${fmtAgo(d.ts)}`}</span>
  {d.why ? <span key="y" className="fc2-decision-why">{d.why}</span> : null}
</li>

interface Props { ctx: PluginContext; workstream: string; unitKey: string }

function Pages({ ctx, workstream, unitKey }: Props) {
  const { query, paused } = useV2Query<LedgerResponse>(ctx, {
    queryKey: v2Key('trail', 'unit', workstream, unitKey),
    queryFn: () => getTrail(ctx, unitQuery(workstream, unitKey)),
  })
  const more = useOlderPages(`${workstream}\u0000${unitKey}`, query.data, before => getTrail(ctx, unitQuery(workstream, unitKey, before)))
  return <ScreenState query={query} paused={paused} isEmpty={d => d.items.length === 0} empty="No one has had to decide anything on this unit.">
    {() => <>
      <ul key="l" className="fc2-decisions">{more.pages.flatMap(p => p.items).map(d => <Row key={d.id} d={d} />)}</ul>
      {more.canLoad
        ? <button key="more" type="button" className="fc2-link" data-action="more-decisions" disabled={more.busy} aria-busy={more.busy ? 'true' : 'false'} onClick={() => { void more.load() }}>{'Show more'}</button>
        : null}
      {more.error ? <p key="e" className="fc2-err" role="alert">{more.error}</p> : null}
    </>}
  </ScreenState>
}

function Gated(p: Props) {
  const { status } = useStatusQuery(p.ctx)
  return <CapabilityGate status={status} requires={['v2_trail']} surface="Unit decisions">{() => <Pages {...p} />}</CapabilityGate>
}

/** `Decisions`: nothing is read until it opens (the disclosure mounts its body only while open). */
export function UnitDecisions({ id, ...p }: Props & { id: string }) {
  return <div className="fc2-u-dec" data-note="decisions">
    <Disclosure id={id} summary="Decisions"><Gated {...p} /></Disclosure>
  </div>
}
