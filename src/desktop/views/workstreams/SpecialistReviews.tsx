// The Unit Inspector's `Specialist reviews` section (`UnitDetailV2.specialist_review`): the served state and sentence, the
// governing round's facts (`SpecialistFacts`), one row per reviewer (served label and tone, Verdict, model, the attempt that
// counts, reason, findings, next action, Details, previous attempts and its Rerun), the countersign record, the served
// actions (countersign, revoke) and earlier rounds. It is kept apart from Code Check, Behavior Check and the Verification
// Panel, and decides nothing: every word is served.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useFocusWhen, useReviewLink } from '../../api/host'
import { useStatusQuery } from '../../api/live'
import { specialistsHref } from '../../api/routes'
import { RERUN_CAPABILITY, rerunUnit, useSpecialistReruns } from '../../api/specialistRerun'
import { hasCapability } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { ToneGlyph } from '../../components/Cell'
import { Disclosure } from '../../components/Disclosure'
import type { Keep } from '../../components/Disclosure'
import { Glyph } from '../../components/Glyph'
import { KeyValue } from '../../components/KeyValue'
import { shortSha } from '../../pure/formatters'
import type { InboxItemV2, SpecialistHistoryV2, SpecialistReviewV2, SpecialistReviewerV2, UnitDetailV2 } from '../../types/api.generated'
import { RejectionChoice, besideChoice, rejectionChoice } from '../inbox/RejectionChoice'
import { VendorChip } from './Rounds'
import { Controlling, PreviousAttempts, RerunWhy, attemptRows } from './SpecialistAttempts'
import { SpecialistFacts } from './SpecialistFacts'
import { RerunNotices, SpecialistRerun, useRerunWatch } from './SpecialistRerun'
import type { RerunHost } from './SpecialistRerun'
import { Actions } from './StagePanels'

export const SECTION_ID = 'fc2-sr'
const NOTE = 'separate from Code Check, Behavior Check and the Verification Panel'

const mono = (v: string | null) => (v === null ? 'None' : <code className="fc2-mono" title={v}>{shortSha(v)}</code>)

/** The served word names the state, so the reviewer's running mark is decorative. */
function Status({ r }: { r: SpecialistReviewerV2 }) {
  return <span className="fc2-card-status fc2-tone" data-tone={r.tone}>
    {r.state === 'pending' ? <Glyph key="g" kind="running" label={null} /> : <ToneGlyph key="g" tone={r.tone} />}
    <span key="t">{r.label}</span>
  </span>
}

/** `of`: the reviewer, and its round for an earlier one. */
function Details({ id, r, of, keep }: { keep: Keep; id: string; r: SpecialistReviewerV2; of: string }) {
  return <Disclosure id={`${id}-details`} keep={keep} summary={<span className="fc2-help">{'Details'}<span key="o" className="fc2-sr-only">{` of ${of}`}</span></span>}>
    <KeyValue rows={[['ID', <code key="id" className="fc2-mono">{r.id}</code>], ['Card', r.card_id === null ? 'None' : <code key="c" className="fc2-mono">{r.card_id}</code>],
      ...attemptRows(r), ['Head', mono(r.head_sha)], ['Brief digest', mono(r.brief_sha256)]]} />
  </Disclosure>
}

/** Where reviewers' rows stand: `round` names an earlier one; only current rows have a `host` for their Rerun. */
interface Place { readonly idBase: string; readonly round: string | null; readonly host: RerunHost | null; readonly keep: Keep }

function Head({ r, past }: { r: SpecialistReviewerV2; past: boolean }) {
  return <div className="fc2-card">
    <Status key="s" r={r} />
    <span key="n" className="fc2-card-title">{r.name}</span>
    <span key="r" className="fc2-help">{r.role}</span>
    {r.verdict !== null && r.verdict !== r.state ? <span key="v" className="fc2-chip" data-chip="verdict">{r.verdict}</span> : null}
    <VendorChip key="m" vendor={r.model?.provider ?? null} model={r.model?.model ?? null} />
    <Controlling key="c" r={r} past={past} />
  </div>
}

/** One reviewer: status, name, role, Verdict (when it says more than the status), model and the attempt that counts; then
 * its served text, its earlier attempts and, for a current reviewer, its Rerun. */
function ReviewerResult({ place, r }: { place: Place; r: SpecialistReviewerV2 }) {
  const id = `${place.idBase}-${r.id}`
  const of = place.round === null ? r.name : `${r.name}, ${place.round}`
  return <li className="fc2-sr" data-reviewer={r.id} data-state={r.state} data-role={r.role}>
    <Head key="h" r={r} past={place.round !== null} />
    <div key="b" className="fc2-sr-body">
      {r.reason === null ? null : <p key="r" className="fc2-sr-reason fc2-sr-text">{r.reason}</p>}
      {r.findings.length === 0 ? null : <ul key="f" className="fc2-sr-findings" aria-label={`Findings of ${of}`}>{r.findings.map((f, i) => <li key={String(i)} className="fc2-sr-text">{f}</li>)}</ul>}
      <RerunWhy key="w" r={r} />
      {r.action === null ? null : <p key="a" className="fc2-sr-next">{r.action}</p>}
      <Details key="d" keep={place.keep} id={id} r={r} of={of} />
      <PreviousAttempts key="p" keep={place.keep} id={id} r={r} of={of} />
      {place.host === null ? null : <SpecialistRerun key="x" host={place.host} r={r} id={`${id}-rerun`} />}
    </div>
  </li>
}

const ReviewerResults = ({ place, rows }: { place: Place; rows: readonly SpecialistReviewerV2[] }) =>
  <ul className="fc2-sr-list">{rows.map(r => <ReviewerResult key={r.id} place={place} r={r} />)}</ul>

/** An earlier round, under the round and head it reviewed (a late result never joins the current rows). */
function EarlierRound({ past, current, keep }: { keep: Keep; past: SpecialistHistoryV2; current: string | null }) {
  const head = past.head_sha === null ? 'unknown head' : `head ${shortSha(past.head_sha)}`
  const moved = past.head_sha !== current ? ' · not the current head' : ''
  const name = past.index === null ? 'Earlier round' : `Earlier round ${past.index}`
  const place = { idBase: `fc2-sr-${past.id}`, round: past.index === null ? `round ${past.id}` : `round ${past.index}`, host: null, keep }
  return <div className="fc2-sr-round" data-round={past.id}>
    <h4 key="h" className="fc2-stage-sub">{`${name} · ${head}${moved}`}</h4>
    <p key="i" className="fc2-help">{'Round ID '}<code key="c" className="fc2-mono">{past.id}</code></p>
    <ReviewerResults key="l" place={place} rows={past.reviewers} />
  </div>
}

/** Closed until asked for; nothing in it can be rerun. */
function EarlierRounds({ history, current, keep }: { keep: Keep; history: readonly SpecialistHistoryV2[]; current: string | null }) {
  if (history.length === 0) return null
  return <div className="fc2-sr-earlier"><Disclosure id="fc2-sr-earlier" keep={keep} summary={<span className="fc2-help">{`Earlier rounds (${history.length})`}</span>}>
    {history.map(h => <EarlierRound key={h.id} keep={keep} past={h} current={current} />)}
  </Disclosure></div>
}

/** Whose Retry limit counts: the reviewed Change's own Repository where a Rerun names it, else the Workstream's. */
function repoOf(review: SpecialistReviewV2, fallback: string | null): string | null {
  const pinned = review.reviewers.map(r => r.rerun_action?.pins['repo']).find(v => typeof v === 'string')
  return typeof pinned === 'string' ? pinned : fallback
}

/** The review-level choices, the round's owner choice (`item`) beside its Countersign. */
function ReviewActions({ ctx, review, item }: { ctx: PluginContext; review: SpecialistReviewV2; item: InboxItemV2 | undefined }) {
  const acts = besideChoice(item, review.actions)
  if (review.actions.length === 0) return null
  return <div className="fc2-sr-acts"><RejectionChoice ctx={ctx} item={item}>
    {acts.length === 0 ? null : <Actions ctx={ctx} actions={acts} emphasis={review.countersignable && rejectionChoice(item) === null} />}
  </RejectionChoice></div>
}

interface SectionProps {
  ctx: PluginContext; review: SpecialistReviewV2; unit: UnitDetailV2; workstream: string; keep: Keep
  /** The Workstream's Repository. */
  repo: string | null
  item?: InboxItemV2 | undefined; focus: unknown
  /** The link just followed, when it names this section. */
  link: object | null
}

/** The section, with the round's owner choice (`item`: its inbox item) beside its Countersign; `focus` (a changing truthy value) scrolls to and focuses it (`Go to Specialist reviews`), as does
 * `link` (a sidebar link to `?section=specialist_reviews`, once the section mounts) or that link followed again. */
export function SpecialistReviews({ ctx, review, unit, workstream, repo, item, keep, focus, link }: SectionProps) {
  const followed = useReviewLink(specialistsHref(workstream, unit.key))
  const ref = useFocusWhen<HTMLElement>(focus, followed || link)
  const capable = hasCapability(useStatusQuery(ctx).status.data, RERUN_CAPABILITY)
  const host: RerunHost = { ctx, reruns: useSpecialistReruns(ctx), unit: rerunUnit(workstream, unit.key), roundId: review.round?.id ?? null, capable }
  useRerunWatch(host, review)
  return <section ref={ref} id={SECTION_ID} className="fc2-sec" aria-labelledby="fc2-sr-h" data-section="specialist-reviews" data-state={review.state} tabIndex={-1}>
    <div key="h" className="fc2-sec-head">
      <h3 key="t" id="fc2-sr-h">{'Specialist reviews'}</h3>
      <span key="n" className="fc2-sec-note">{NOTE}</span>
    </div>
    <p key="s" className="fc2-sr-state"><Badge key="b" tone={review.tone} size="md">{review.label}</Badge><span key="r" className="fc2-sr-why">{review.reason}</span></p>
    <SpecialistFacts key="f" ctx={ctx} review={review} unit={unit} repo={repoOf(review, repo)} capable={capable} />
    <RerunNotices key="n" {...host} />
    {review.reviewers.length === 0 ? null : <ReviewerResults key="l" place={{ idBase: 'fc2-sr-current', round: null, host, keep }} rows={review.reviewers} />}
    {review.countersign_id === null ? null : <p key="cs" className="fc2-note" data-countersign={review.countersign_id}>{`Countersigned by the owner · record ${review.countersign_id}`}</p>}
    <ReviewActions key="a" ctx={ctx} review={review} item={item} />
    <EarlierRounds key="e" keep={keep} history={review.history} current={review.round?.head_sha ?? review.head_sha} />
  </section>
}
